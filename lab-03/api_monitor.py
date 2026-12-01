#!/usr/bin/env python3
"""Check configured HTTP endpoints and report distinct failure types."""

import argparse
import http.client
import json
import math
import os
import socket
import ssl
import sys
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import SplitResult, urlsplit


@dataclass(frozen=True)
class Target:
    url: str
    endpoint: SplitResult
    expected_status: int
    timeout: float
    threshold: float


@dataclass(frozen=True)
class Result:
    time: str
    target: str
    status: str
    response_ms: float | None
    http_status: int | None
    failure: str | None
    detail: str
    attempts: int


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def journal(action, detail):
    print(f"{now()} action={action} {detail}", file=sys.stderr, flush=True)


def parse_url(value):
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("URL must be an ASCII HTTP(S) address")
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("URL must not contain spaces or control characters")
    try:
        endpoint = urlsplit(value)
        port = endpoint.port
    except ValueError as error:
        raise ValueError("URL is malformed or has an invalid port") from error
    if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or port == 0:
        raise ValueError("URL must contain an HTTP(S) scheme, host and valid port")
    if endpoint.username is not None or endpoint.password is not None or "#" in value:
        raise ValueError("URL must not contain credentials or a fragment")
    return endpoint


def positive_seconds(value, field):
    if type(value) in {int, float}:
        try:
            seconds = float(value)
            if 0 < seconds and math.isfinite(seconds):
                return seconds
        except OverflowError:
            pass
    raise ValueError(f"{field} must be a finite positive number of seconds")


def load_targets(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict) or not isinstance(config.get("targets"), list):
        raise TypeError("configuration must contain a targets array")
    if not config["targets"]:
        raise ValueError("targets array must contain at least one endpoint")

    targets = []
    for index, entry in enumerate(config["targets"], start=1):
        try:
            if not isinstance(entry, dict):
                raise TypeError("each target must be an object")
            url = entry["url"]
            endpoint = parse_url(url)
            status = entry["expected_status"]
            if type(status) is not int or not 100 <= status <= 599:
                raise ValueError("expected_status must be an integer from 100 to 599")
            timeout = positive_seconds(entry["timeout_seconds"], "timeout_seconds")
            threshold = positive_seconds(entry["threshold_seconds"], "threshold_seconds")
        except KeyError as error:
            raise ValueError(f"target {index}: missing {error.args[0]}") from error
        except (TypeError, ValueError) as error:
            raise ValueError(f"target {index}: {error}") from error
        targets.append(Target(url, endpoint, status, timeout, threshold))
    return targets


def request_status(endpoint, timeout, method="GET", body=None, headers=None):
    connection_type = (
        http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
    )
    path = endpoint.path or "/"
    if endpoint.query:
        path += "?" + endpoint.query
    with closing(connection_type(endpoint.hostname, endpoint.port, timeout=timeout)) as connection:
        connection.request(method, path, body, headers or {})
        with connection.getresponse() as response:
            return response.status


def check_target(target):
    started_at = now()
    for attempt in (1, 2):
        start = time.perf_counter()
        try:
            http_status = request_status(target.endpoint, target.timeout)
        except socket.gaierror:
            failure, detail = "dns", "DNS lookup failed"
        except ConnectionRefusedError:
            failure, detail = "connection_refused", "TCP connection was refused"
        except TimeoutError:
            failure, detail = "timeout", "Timed out waiting for a connection or response"
        except ssl.SSLCertVerificationError as error:
            failure = "certificate"
            detail = f"TLS certificate verification failed ({error.verify_message})"
        except ssl.SSLError:
            failure, detail = "tls", "TLS handshake failed"
        except (OSError, http.client.HTTPException, OverflowError) as error:
            failure, detail = "network", f"Network or HTTP protocol error ({type(error).__name__})"
        else:
            duration = time.perf_counter() - start
            if http_status != target.expected_status:
                failure = "unexpected_status"
                detail = f"Expected HTTP {target.expected_status}, received {http_status}"
            elif duration > target.threshold:
                failure = "slow_response"
                detail = f"Response took {duration:.3f}s, threshold {target.threshold:g}s"
            else:
                failure, detail = None, f"HTTP {http_status} in {duration:.3f}s"
            return Result(
                started_at, target.url, "problem" if failure else "healthy",
                round(duration * 1000, 3), http_status, failure, detail, attempt,
            )

        if attempt == 1:
            journal("retry", f"target={target.url} type={failure} detail={detail}")

    return Result(started_at, target.url, "problem", None, None, failure, detail, attempt)


def send_discord(webhook, result):
    endpoint = parse_url(webhook)
    if endpoint.scheme != "https" and endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("HTTPS required")
    payload = {
        "content": f"API monitor [{result.failure}] {result.detail}\n{result.target}"[:2000],
        "allowed_mentions": {"parse": []},
    }
    status = request_status(
        endpoint, 5, "POST", json.dumps(payload).encode("utf-8"),
        {"Content-Type": "application/json", "User-Agent": "DevOpsPortfolio-API-Monitor/1.0"},
    )
    if not 200 <= status <= 299:
        raise ValueError(f"webhook returned HTTP {status}")


def run(args):
    try:
        targets = load_targets(args.config)
    except (OSError, TypeError, ValueError) as error:
        journal("config", f"error={error}")
        return 2

    problems = 0
    notification_errors = 0
    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    try:
        same_path = args.results.resolve() == args.config.resolve()
        if same_path or (args.results.exists() and args.results.samefile(args.config)):
            journal("results", "error=results must be a different file from the configuration")
            return 2
        args.results.parent.mkdir(parents=True, exist_ok=True)
        with args.results.open("a", encoding="utf-8") as output:
            for target in targets:
                result = check_target(target)
                output.write(json.dumps(asdict(result), ensure_ascii=False) + "\n")
                output.flush()
                journal(
                    "check", f"target={target.url} status={result.status} "
                    f"type={result.failure or '-'} attempts={result.attempts} detail={result.detail}",
                )
                if result.failure is None:
                    continue
                problems += 1
                if args.no_notify:
                    continue
                if not webhook:
                    journal("notify", f"target={target.url} error=DISCORD_WEBHOOK_URL is missing")
                    notification_errors += 1
                    continue
                try:
                    send_discord(webhook, result)
                except (OSError, ValueError, http.client.HTTPException) as error:
                    # Exception text from a transport can include the secret URL.
                    journal("notify", f"target={target.url} status=failed error={type(error).__name__}")
                    notification_errors += 1
                else:
                    journal("notify", f"target={target.url} status=sent")
    except OSError as error:
        journal("results", f"error={error}")
        return 3

    journal("summary", f"targets={len(targets)} problems={problems} notify_errors={notification_errors}")
    if notification_errors:
        return 4
    return 1 if problems else 0


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Example: python lab-03/api_monitor.py --config lab-03/config/demo.json --no-notify",
    )
    parser.add_argument("--config", required=True, type=Path, help="JSON file with the target list")
    parser.add_argument(
        "--results", type=Path, default=Path("logs/api_monitor.jsonl"),
        help="append results to this JSON Lines file (default: logs/api_monitor.jsonl)",
    )
    parser.add_argument("--no-notify", action="store_true", help="skip Discord notifications")
    code = 3
    try:
        args = parser.parse_args()
        code = run(args)
    except SystemExit as error:
        code = error.code
    finally:
        status = "ok" if code == 0 else "error"
        journal("api_monitor", f"status={status} exit={code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
