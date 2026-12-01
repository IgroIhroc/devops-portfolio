import contextlib
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import api_monitor


class DemoHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path in {"/slow", "/timeout"}:
            time.sleep(0.20)
        try:
            self.send_response(404 if self.path == "/unexpected" else 200)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        payload = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.notifications.append(json.loads(payload))
        self.send_response(204)
        self.end_headers()


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
        self.server.notifications = []
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True,
        )
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def check(self, url, *, timeout=2, threshold=1, expected=200):
        target = api_monitor.Target(url, api_monitor.parse_url(url), expected, timeout, threshold)
        with contextlib.redirect_stderr(io.StringIO()):
            return api_monitor.check_target(target)

    def run_monitor(self, *args, webhook=None):
        env = os.environ.copy()
        env.pop("DISCORD_WEBHOOK_URL", None)
        if webhook is not None:
            env["DISCORD_WEBHOOK_URL"] = webhook
        return subprocess.run(
            [sys.executable, str(LAB / "api_monitor.py"), *args],
            capture_output=True, text=True, check=False, env=env, timeout=20,
        )

    def test_http_status_threshold_and_timeout(self):
        for path, failure, attempts in (
            ("/healthy", None, 1),
            ("/unexpected", "unexpected_status", 1),
            ("/slow", "slow_response", 1),
            ("/timeout", "timeout", 2),
        ):
            with self.subTest(path=path):
                result = self.check(
                    self.base_url + path, timeout=0.06 if path == "/timeout" else 2,
                    threshold=0.05 if path == "/slow" else 1,
                )
                self.assertEqual((result.failure, result.attempts), (failure, attempts))
        result = self.check(self.base_url + "/unexpected", expected=404)
        self.assertEqual(result.status, "healthy")

    def test_connection_refused_is_retried(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
        result = self.check(f"http://127.0.0.1:{port}/", timeout=5)
        self.assertEqual((result.failure, result.attempts), ("connection_refused", 2))

    def test_dns_and_certificate_error_are_distinct(self):
        certificate = ssl.SSLCertVerificationError("certificate has expired")
        certificate.verify_message = "certificate has expired"
        for error, failure in ((socket.gaierror(), "dns"), (certificate, "certificate")):
            with self.subTest(failure=failure):
                with patch.object(api_monitor, "request_status", side_effect=error) as request:
                    result = self.check(self.base_url)
                self.assertEqual(request.call_count, 2)
                self.assertEqual((result.failure, result.response_ms), (failure, None))
        with patch.object(api_monitor, "request_status", side_effect=[socket.gaierror(), 200]):
            result = self.check(self.base_url)
        self.assertEqual((result.status, result.attempts), ("healthy", 2))

    def test_results_and_discord_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "targets.json"
            output = Path(directory) / "logs" / "results.jsonl"
            config.write_text(json.dumps({"targets": [
                {"url": self.base_url + path, "expected_status": 200,
                 "timeout_seconds": 2, "threshold_seconds": 1}
                for path in ("/unexpected", "/healthy")
            ]}), encoding="utf-8")
            args = ("--config", str(config), "--results", str(output))
            run = self.run_monitor(*args, webhook=self.base_url + "/webhook")
            self.assertEqual(run.returncode, 1, run.stderr)
            rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["status"] for row in rows], ["problem", "healthy"])
            self.assertEqual(rows[0]["http_status"], 404)
            self.assertIsInstance(rows[0]["response_ms"], float)
            self.assertIn("time", rows[0])
            self.assertEqual(len(self.server.notifications), 1)
            self.assertIn("[unexpected_status]", self.server.notifications[0]["content"])
            self.assertEqual(self.server.notifications[0]["allowed_mentions"], {"parse": []})

            run = self.run_monitor(*args)
            self.assertEqual(run.returncode, 4, run.stderr)
            self.assertIn("DISCORD_WEBHOOK_URL is missing", run.stderr)
            self.assertEqual(len(output.read_text(encoding="utf-8").splitlines()), 4)

    def test_invalid_configuration_is_reported_before_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "targets.json"
            output = Path(directory) / "results.jsonl"
            args = ("--config", str(config), "--results", str(output))
            run = self.run_monitor(*args)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertNotIn("Traceback", run.stderr)
            config.write_text('{"targets": [{"url": "http://localhost/"}]}', encoding="utf-8")
            run = self.run_monitor(*args)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn("missing expected_status", run.stderr)
            self.assertFalse(output.exists())


class BackupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="lab 03 ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "my project"
        self.source.mkdir()
        (self.source / "example.txt").write_text("test contents", encoding="utf-8")
        self.dest = self.root / "my backups"

    def run_backup(self, *options, source=None):
        source = self.source if source is None else source
        return subprocess.run(
            ["bash", "lab-03/backup.sh", "--source", source.as_posix(),
             "--dest", self.dest.as_posix(), *options],
            cwd=LAB.parent, capture_output=True, text=True, check=False, timeout=30,
        )

    def test_six_backups_keep_only_three_and_preserve_other_sources(self):
        other = self.root / "other" / self.source.name
        other.mkdir(parents=True)
        run = self.run_backup(source=other)
        self.assertEqual(run.returncode, 0, run.stderr)
        separate_archive, = self.dest.glob("*.tar.gz")
        foreign_file = self.dest / "my project-manual.tar.gz"
        foreign_file.write_text("keep me", encoding="utf-8")

        for _ in range(6):
            run = self.run_backup("--keep", "3")
            self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("entries=2 removed=1", run.stderr)
        archives = set(self.dest.glob("*.tar.gz")) - {foreign_file, separate_archive}
        self.assertEqual(len(archives), 3)
        self.assertTrue(separate_archive.exists())
        self.assertEqual(foreign_file.read_text(encoding="utf-8"), "keep me")
        newest = max(archives)
        with tarfile.open(newest) as archive:
            entry = archive.extractfile("my project/example.txt")
            self.assertIsNotNone(entry)
            with entry:
                self.assertEqual(entry.read(), b"test contents")

    def test_dry_run_reports_complete_plan_without_writing(self):
        run = self.run_backup("--dry-run")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Would create directory", run.stdout)
        self.assertFalse(self.dest.exists())
        for _ in range(5):
            run = self.run_backup()
            self.assertEqual(run.returncode, 0, run.stderr)
        before = {path.name: path.read_bytes() for path in self.dest.iterdir()}
        run = self.run_backup("--keep", "3", "--dry-run")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.count("Would delete "), 3)
        self.assertIn("Would keep 3 archive(s)", run.stdout)
        self.assertEqual({path.name: path.read_bytes() for path in self.dest.iterdir()}, before)

    def test_missing_source_and_invalid_keep(self):
        run = self.run_backup(source=self.root / "missing")
        self.assertEqual(run.returncode, 3, run.stderr)
        self.assertIn("source directory does not exist", run.stderr)
        run = self.run_backup("--keep", "0")
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("--keep must be a positive integer", run.stderr)
        self.assertFalse(self.dest.exists())
