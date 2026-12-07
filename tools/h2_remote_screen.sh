#!/bin/sh
# h2_remote_screen.sh: the OSS rubric H2 measurement. "The remote pane view returns non-zero
# bytes for a live remote session."
#
# Run on the CI machine (the conductor side, where `gb` and stemd run), against a worker
# runner. It:
#   1. requests a gb session on the worker running a full-screen TUI that draws with cursor
#      moves and writes NO newline (so `top -b` and friends do not count);
#   2. waits for stemd's /api/federation to list it live on that runner;
#   3. GETs the session's rendered screen THROUGH stemd (/api/screen/<name>@<runner>, which
#      proxies to the worker gbd's /api/sessions/<name>/screen) and expects 200, non-zero bytes,
#      and the marker the TUI drew;
#   4. optionally reads the same session's /stream straight from the worker's gbd, to show the
#      contrast: the byte stream has nothing newline-framed to serve, the screen does.
#
# Environment (no fleet names are baked in here):
#   H2_RUNNER     the worker's runner name, as stemd's /api/federation lists it   (required)
#   H2_SELECT     space-separated k=v labels that place the session on that worker (required)
#   STEMD_URL     stemd's base URL, e.g. http://127.0.0.1:7431                     (required)
#   STEMD_TOKEN   bearer for stemd, if the URL is not loopback                      (optional)
#   H2_GBD_URL    the worker gbd's base URL, for the /stream contrast               (optional)
#   H2_GBD_TOKEN  a per-node conductor credential for that gbd                      (optional)
#   GB            the gb command (default: gb)
#   H2_WAIT       seconds to wait for placement (default 120)
#
# Exit 0 = H2 PASS. Anything else prints the step that failed.
#
# Cleanup: `gb session end` acts on the machine it runs on only (there is no remote end, by
# design), so this script prints the command to run ON THE WORKER when it is done.
set -u

die() { printf 'H2 FAIL: %s\n' "$*" >&2; exit 1; }
: "${H2_RUNNER:?set H2_RUNNER to the worker runner name}"
: "${H2_SELECT:?set H2_SELECT to the k=v labels that place a session on that worker}"
: "${STEMD_URL:?set STEMD_URL to stemd base URL}"
GB=${GB:-gb}
H2_WAIT=${H2_WAIT:-120}
command -v python3 >/dev/null 2>&1 || die "python3 is required"
command -v curl >/dev/null 2>&1 || die "curl is required"

tag=$(python3 -c 'import secrets; print(secrets.token_hex(4))')
name="h2-screen-$tag"
# The marker is assembled by the TUI at run time, so the literal never appears in the argv
# (stemd's federation view carries the launch command; a match there would prove nothing).
marker="H2-MARK-$tag"
tui='printf "\033[?1049h\033[?25l"; while :; do printf "\033[H\033[2J\033[5;10H%s-%s-%s \033[1;32m%s\033[0m\033[12;1H(h2 tui, no newline)" H2 MARK "$1" "$(date +%s)"; sleep 1; done'

sel_args=""
for kv in $H2_SELECT; do sel_args="$sel_args --select $kv"; done

echo "H2: requesting session $name on $H2_RUNNER"
# shellcheck disable=SC2086
$GB session request --kind pinned $sel_args "$name" -- sh -c "$tui" h2tui "$tag" \
    || die "gb session request failed"
echo "H2: when done, on the worker: $GB session end --reason h2-measured $name"

auth() {
    if [ -n "${STEMD_TOKEN:-}" ]; then printf 'Authorization: Bearer %s' "$STEMD_TOKEN"
    else printf 'X-H2: 1'; fi
}

# 2. placement: wait until stemd's federation view lists it live on that runner.
deadline=$(( $(date +%s) + H2_WAIT ))
while :; do
    live=$(curl -s --max-time 6 -H "$(auth)" "$STEMD_URL/api/federation" | python3 -c '
import json, sys
name, runner = sys.argv[1], sys.argv[2]
try:
    body = json.load(sys.stdin)
except ValueError:
    print("no"); sys.exit(0)
for r in body.get("runners") or []:
    if r.get("runner") == runner:
        for s in r.get("sessions") or []:
            if s.get("session") == name and s.get("live") is True:
                print("yes"); sys.exit(0)
print("no")' "$name" "$H2_RUNNER")
    [ "$live" = yes ] && break
    [ "$(date +%s)" -ge "$deadline" ] && die "$name never showed live on $H2_RUNNER in stemd /api/federation (${H2_WAIT}s)"
    sleep 3
done
echo "H2: $name is live on $H2_RUNNER"

# 3. the screen, through stemd. 429 (rate) and 409 (pane not up yet) are retried.
out=$(mktemp "${TMPDIR:-/tmp}/h2-screen.XXXXXX") || die "mktemp failed"
trap 'rm -f "$out"' EXIT INT TERM
deadline=$(( $(date +%s) + 30 ))
while :; do
    code=$(curl -s -o "$out" -w '%{http_code}' --max-time 8 -H "$(auth)" \
        "$STEMD_URL/api/screen/$name%40$H2_RUNNER")
    case "$code" in
        200) python3 - "$out" "$marker" <<'PY' && break
import json, sys
body = json.load(open(sys.argv[1], encoding="utf-8"))
text = body.get("text") or ""
if sys.argv[2] not in text:
    print("H2: 200 with %d bytes but no marker yet" % len(text.encode("utf-8")))
    sys.exit(1)
PY
            ;;
        409|429|503) ;;
        *) die "GET /api/screen through stemd answered HTTP $code: $(head -c 300 "$out")" ;;
    esac
    [ "$(date +%s)" -ge "$deadline" ] && die "no screen with the marker within 30s (last HTTP $code: $(head -c 300 "$out"))"
    sleep 1.2
done
python3 - "$out" "$marker" <<'PY'
import json, sys
body = json.load(open(sys.argv[1], encoding="utf-8"))
text = body.get("text") or ""
n = len(text.encode("utf-8"))
print("H2 screen: HTTP 200, %d bytes, %sx%s, marker %s present, via %s"
      % (n, body.get("cols"), body.get("rows"), sys.argv[2], body.get("via", "stemd")))
assert n > 0
PY
[ $? -eq 0 ] || die "screen body did not parse"

# 4. the contrast: /stream from the worker gbd, same session.
if [ -n "${H2_GBD_URL:-}" ] && [ -n "${H2_GBD_TOKEN:-}" ]; then
    curl -s --max-time 4 -o "$out" -H "Authorization: Bearer $H2_GBD_TOKEN" \
        "$H2_GBD_URL/api/sessions/$name/stream?from=0"
    python3 - "$out" "$marker" <<'PY'
import sys
raw = open(sys.argv[1], "rb").read()
lines = raw.count(b"\n")
print("H2 contrast /stream: %d bytes, %d newline-terminated lines, marker as plain text: %s"
      % (len(raw), lines, sys.argv[2].encode() in raw))
PY
else
    echo "H2 contrast /stream: SKIPPED (set H2_GBD_URL and H2_GBD_TOKEN to read it)"
fi
echo "H2 PASS"
