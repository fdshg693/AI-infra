#!/bin/sh
# automation の時刻トリガー（automation timer）から macOS・Linux（WSL を含む）で呼ばれるラッパー。upload.ps1 と同じ働き。
# アンブレラのルート（.umbrella-root）へ移ってから、アップロードと取り込みを同じロックのあいだに 1 回実行し、その終了コードを返す。
# systemd --user と launchd の最小限の PATH には依存しない。検索は呼ばない。
set -eu

here=$(cd "$(dirname "$0")" && pwd -P)

root=""
dir=$here
while :; do
    if [ -e "$dir/.umbrella-root" ]; then
        root=$dir
        break
    fi
    parent=$(dirname "$dir")
    [ "$parent" = "$dir" ] && break
    dir=$parent
done
if [ -z "$root" ]; then
    echo "umbrella root (.umbrella-root) was not found" >&2
    exit 1
fi
cd "$root"

find_mise() {
    if command -v mise >/dev/null 2>&1; then
        command -v mise
        return 0
    fi
    for candidate in "$HOME/.local/bin/mise" /opt/homebrew/bin/mise /usr/local/bin/mise; do
        if [ -x "$candidate" ]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
        if [ -x "$candidate" ]; then
            echo "$candidate"
            return 0
        fi
    done
    mise=$(find_mise) || return 1
    found=$("$mise" which uv 2>/dev/null) || return 1
    [ -n "$found" ] || return 1
    echo "$found"
}

if ! uv=$(find_uv); then
    echo "uv was not found on PATH, in the usual install folders, or via mise" >&2
    exit 1
fi
# upload.py runs `uv` again by name (agent-logs export), so put it on PATH.
PATH="$(dirname "$uv"):$PATH"
export PATH

archive="$root/infra/agent-log-archive"
exec "$uv" run --with-requirements "$archive/requirements.txt" python "$archive/scripts/upload.py" daily
