#!/usr/bin/env bash
# Verify that the REAL `claude` CLI actually emits OTLP telemetry that reaches S3.
#
# Unlike `just verify-ingest` (which sends a synthetic log), this runs a real
# one-shot `claude -p` invocation with the OTEL_* vars passed explicitly via a
# temporary `--settings` file -- so the result doesn't depend on what
# `just env-install` wrote to ~/.claude/settings.json. (Plain env vars on the
# command line are NOT enough: the "env" key of ~/.claude/settings.json
# overrides the process environment.) The file is 0600 and deleted on exit,
# so the token never appears on a command line.
#
# Exception: Claude Code's managed settings win over `--settings`. On a machine set
# up with `just env-install managed`, this checks the values installed there instead.
#
# The run gets its own session ID, and S3 is searched for exactly that session. Where S3
# cannot be read (no AWS credentials or no bucket name), only the client side (Claude
# Code's own "logs export: SUCCESS") is checked.
#
# Uses `claude --debug-file` to capture Claude Code's OWN internal telemetry
# log (the "[3P telemetry]" lines), because S3 holding nothing is ambiguous by
# itself -- it doesn't tell you whether the client never tried, tried and got
# rejected (auth), or crashed during init (e.g. a token containing `%` breaks
# the header parsing before any network call: "Telemetry init failed: URI error").
#
# Usage: just verify-client   (reads INGEST_ENDPOINT / INGEST_TOKEN from .env)
set -euo pipefail
cd "$(dirname "$0")/.."

umask 077
WORK=$(mktemp -d)
DEBUG_LOG="$WORK/debug.log"
SETTINGS="$WORK/settings.json"
trap 'rm -rf "$WORK"' EXIT

case "$(uname -s)" in
Darwin) MANAGED="/Library/Application Support/ClaudeCode/managed-settings.d/ai-logs.json" ;;
Linux) MANAGED="/etc/claude-code/managed-settings.d/ai-logs.json" ;;
*) MANAGED="/c/Program Files/ClaudeCode/managed-settings.d/ai-logs.json" ;;
esac

py() {
    uv run --quiet --no-project --python '>=3.11' "$@"
}

for command in claude jq; do
    if ! command -v "$command" >/dev/null 2>&1; then
        echo "error: '$command' not found on PATH" >&2
        exit 1
    fi
done

SESSION=$(py python -c 'import uuid; print(uuid.uuid4())' | tr -d '\r')
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)

echo "[1/3] running a real 'claude -p' (session $SESSION) ..."
if [ -f "$MANAGED" ]; then
    echo "      using the managed settings already installed: $MANAGED"
    echo '{}' > "$SETTINGS"
else
    echo "      OTEL_* from .env are passed via a temporary --settings file"
    # client_env.py builds the values, as for env-install. The token goes through the
    # environment, not argv.
    VARS=$(py python scripts/client_env.py emit --shell bash)
    (
        eval "$VARS"
        jq -n '{env: (env | with_entries(select(.key | IN(
            "CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER", "OTEL_EXPORTER_OTLP_PROTOCOL",
            "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_HEADERS"))))}'
    ) > "$SETTINGS"
fi
# CLAUDE_CODE_CHILD_SESSION is unset so this looks like a top-level run even from inside Claude Code.
env -u CLAUDE_CODE_CHILD_SESSION claude --settings "$SETTINGS" --session-id "$SESSION" \
    --debug-file "$DEBUG_LOG" -p --model haiku "reply with exactly the word: pong" < /dev/null

echo
echo "[2/3] Claude Code's own internal telemetry log ([3P telemetry] lines from --debug-file):"
grep -i "3P telemetry\|OTEL diag" "$DEBUG_LOG" | sed 's/^/  /' || echo "  (no [3P telemetry] lines found at all -- telemetry code path may not have run)"

echo
echo "[3/3] looking for the session in S3 ..."
FOUND=""
S3_READABLE=1
for _ in 1 2 3 4 5; do
    if ! FOUND=$(py --with boto3 python scripts/logs.py search --since "$SINCE" \
        --service claude-code --label "session_id=$SESSION" 2> "$WORK/search.err"); then
        S3_READABLE=0
        sed 's/^/  /' "$WORK/search.err"
        echo "  S3 cannot be read from this machine; judging from the debug log only"
        break
    fi
    [ -z "$FOUND" ] || break
    sleep 2
done

echo
if [ -n "$FOUND" ]; then
    echo "$FOUND"
    echo "SUCCESS: $(echo "$FOUND" | wc -l | tr -d ' ') events of this run are in S3."
    exit 0
fi
if [ "$S3_READABLE" = 0 ] && grep -q "logs export: SUCCESS" "$DEBUG_LOG"; then
    echo "SUCCESS: the client exported logs (\"logs export: SUCCESS\" in the debug log). S3 was not checked."
    exit 0
fi
if grep -qi "URI error\|Telemetry init failed" "$DEBUG_LOG"; then
    echo "FAIL: telemetry init crashed before any network call was made -- see the lines above."
    echo "Likely cause: a character in INGEST_TOKEN (e.g. a literal '%') that breaks the header parsing."
elif grep -qi "Unauthorized\|401" "$DEBUG_LOG"; then
    echo "FAIL: the receiver rejected the token. Compare INGEST_TOKEN in .env with a device that works."
else
    echo "FAIL: nothing of this run reached S3. Inspect the lines above."
fi
exit 1
