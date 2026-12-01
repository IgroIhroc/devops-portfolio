#!/usr/bin/env bash
set -euo pipefail

export LC_ALL=C
source_arg=''
dest_arg=''
keep=5
dry_run=false
action=backup
lock_dir=''
partial=''
created_entries=0
removed=0
archive_bytes=0
result='unexpected error'

journal() {
    printf '%s action=%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$action" "$*" >&2
}

finish() {
    local code=$?
    if [[ -n $partial ]]; then rm -f -- "$partial" || true; fi
    if [[ -n $lock_dir ]]; then rmdir -- "$lock_dir" || true; fi
    journal "exit=$code entries=$created_entries removed=$removed bytes=$archive_bytes result=$result"
}
trap finish EXIT

fail() {
    local code=$1
    shift
    result=$*
    exit "$code"
}

usage() {
    cat <<'EOF'
Usage: backup.sh --source DIR --dest DIR [--keep N] [--dry-run]
Create a tar.gz archive and keep the N newest archives of this source.

  --source DIR  Readable source directory (required)
  --dest DIR    Archive directory, created if necessary (required)
  --keep N      Number of archives to retain, a positive integer (default: 5)
  --dry-run     Print the complete plan without creating or deleting files
  --help        Show this help

Example: ./lab-03/backup.sh --source "./my project" --dest "./copies" --keep 3
EOF
}

while (($#)); do
    case $1 in
        --source|--dest|--keep)
            if (($# < 2)) || [[ -z $2 || $2 == --* ]]; then
                fail 2 "missing value for $1"
            fi
            case $1 in
                --source) source_arg=$2 ;;
                --dest) dest_arg=$2 ;;
                --keep) keep=$2 ;;
            esac
            shift 2
            ;;
        --dry-run) dry_run=true; action=dry-run; shift ;;
        --help) action=help; usage; result='help shown'; exit 0 ;;
        *) fail 2 "unknown argument: $1 (see --help)" ;;
    esac
done

[[ -n $source_arg && -n $dest_arg ]] || fail 2 '--source and --dest are required (see --help)'
[[ $keep =~ ^[1-9][0-9]*$ ]] || fail 2 '--keep must be a positive integer without leading zeros'
if [[ $OSTYPE == msys* || $OSTYPE == cygwin* ]]; then
    source_arg=$(cygpath -au -- "$source_arg") || fail 3 'cannot normalize the source path'
    dest_arg=$(cygpath -au -- "$dest_arg") || fail 4 'cannot normalize the destination path'
fi
[[ -d $source_arg && -r $source_arg && -x $source_arg ]] ||
    fail 3 "source directory does not exist or is not readable: $source_arg"
source_path=$(realpath -e -- "$source_arg") || fail 3 'cannot resolve the source directory'
dest_path=$(realpath -m -- "$dest_arg") || fail 4 'cannot resolve the destination directory'
if [[ $dest_path == "$source_path" || $dest_path == "${source_path%/}/"* ]]; then
    fail 4 'destination must be outside the source directory'
fi

if [[ -e $dest_path && ! -d $dest_path ]]; then
    fail 4 "destination is not a directory: $dest_path"
fi

source_name=$(basename -- "$source_path")
source_hash=$(printf '%s' "$source_path" | sha256sum) || fail 3 'cannot identify the source directory'
prefix="$source_name-${source_hash:0:16}-"

if [[ -d $dest_path ]]; then
    [[ -r $dest_path && -x $dest_path ]] || fail 4 "cannot list the destination: $dest_path"
elif "$dry_run"; then
    printf 'Would create directory %q\n' "$dest_path"
else
    mkdir -p -- "$dest_path" || fail 4 "cannot create destination: $dest_path"
fi

if ! "$dry_run"; then
    pending_lock="$dest_path/.${source_hash:0:16}.backup.lock"
    mkdir -- "$pending_lock" 2>/dev/null ||
        fail 4 'cannot lock the destination for this source (check permissions or another backup)'
    lock_dir=$pending_lock
fi

stamp=$(date -u +%Y-%m-%d-%H%M%S-%N) || fail 5 'cannot read the clock'
archive="$dest_path/$prefix$stamp.tar.gz"
[[ ! -e $archive && ! -L $archive ]] || fail 5 'archive name already exists'

# Bash expands glob results in name order. Match only regular archives with our naming scheme.
shopt -s nullglob
archives=()
inserted=false
for candidate in "$dest_path/$prefix"*.tar.gz; do
    suffix=${candidate##*/}
    suffix=${suffix#"$prefix"}
    [[ -f $candidate && ! -L $candidate &&
        $suffix =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}-[0-9]{9}\.tar\.gz$ ]] || continue
    if ! "$inserted" && [[ $archive < $candidate ]]; then
        archives+=("$archive")
        inserted=true
    fi
    archives+=("$candidate")
done
if ! "$inserted"; then archives+=("$archive"); fi

count=${#archives[@]}
remove_count=0
# A limit with more digits than the actual count cannot require rotation.
if ((${#keep} <= ${#count} && count > 10#$keep)); then
    remove_count=$((count - 10#$keep))
fi

if "$dry_run"; then
    printf 'Would archive %q to %q\n' "$source_path" "$archive"
    for ((i = 0; i < remove_count; i++)); do
        printf 'Would delete %q\n' "${archives[i]}"
    done
    printf 'Would keep %d archive(s)\n' "$((count - remove_count))"
    result="plan only planned_removals=$remove_count"
    exit 0
fi

partial=$(mktemp -- "$dest_path/.backup-XXXXXXXX") || fail 5 'cannot create temporary archive'
tar -czf - -C "$(dirname -- "$source_path")" -- "$source_name" > "$partial" ||
    fail 5 'tar could not create the archive'
entry_count=$(tar --quoting-style=escape -tzf - < "$partial" | wc -l) ||
    fail 5 'cannot verify the archive or count its entries'
size=$(wc -c < "$partial") || fail 5 'cannot measure the archive'
mv -- "$partial" "$archive" || fail 5 'cannot publish the archive'
partial=''
created_entries=$((entry_count))
archive_bytes=$((size))
printf 'Created %q\n' "$archive"

for ((i = 0; i < remove_count; i++)); do
    rm -- "${archives[i]}" || fail 6 "cannot remove old archive: ${archives[i]}"
    removed=$((removed + 1))
    printf 'Deleted %q\n' "${archives[i]}"
done
result=ok
