#!/usr/bin/env bash
# test_delete_gh_comment.sh: Shell-based tests for delete_gh_comment.sh.
#
# Runs the script against a fake `curl` on PATH instead of the real one, so no
# live GitHub token or network is needed. The fake curl records the method and
# URL it was invoked with, and the Authorization header if one was passed,
# writes a controllable body to the file named by
# -o, and prints a controllable status code to stdout (mirroring how the real
# `curl -w '%{http_code}'` behaves once -o diverts the response body away).
#
# Covers:
#   (a) Wrong argument count -> usage error, exit 1, curl not invoked
#   (b) -h/--help prints usage, exit 1
#   (c) GITHUB_TOKEN unset -> error, exit 1, curl not invoked
#   (d) Non-numeric comment_id -> error, exit 1, curl not invoked
#   (e) 204 response -> success message, exit 0, correct DELETE URL used
#   (f) 404 response -> "not found" error, exit 1
#   (g) 403 response -> "forbidden" error with response body, exit 1
#   (h) 401 response -> "unauthorized" error, exit 1
#   (i) Unexpected status (500) -> generic error with response body, exit 1
#   (j) In a Claude Code session, GITHUB_TOKEN unset or empty -> runs, and
#       sends no Authorization header
#   (k) In a session, GITHUB_TOKEN set -> still sent
#   (l) CLAUDE_CODE_REMOTE=true with no proxy variable -> not a session, so a
#       missing GITHUB_TOKEN is still an error
#   (m) In a session, a 403 whose documentation_url is on docs.anthropic.com
#       -> the proxy refused, no token change helps; body surfaced
#   (n) In a session, a 401 or 403 from GitHub -> GitHub refused the proxy's
#       credential, names the github-api-in-session skill, not GITHUB_TOKEN
#   (o) Outside a session, the same proxy body -> the token wording, unchanged
#
# Every case runs outside a Claude Code session unless it says otherwise,
# whatever session the tests themselves run in.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DELETE="$SCRIPT_DIR/../bin/delete_gh_comment.sh"

PASS=0
FAIL=0

pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ── Fake curl ──────────────────────────────────────────────────────────────
# Records "<method> <url>" lines to $CURL_LOG, then "AUTH: <header>" when an
# Authorization header was passed, writes $MOCK_BODY to the file
# named by -o (if any), and prints $MOCK_HTTP_STATUS (default 204) to stdout
# with no trailing newline, matching `curl -w '%{http_code}'`.
FAKE_BIN="$TMP/bin"
mkdir -p "$FAKE_BIN"
cat > "$FAKE_BIN/curl" <<'FAKE'
#!/usr/bin/env bash
method="GET"; url=""; outfile=""; prev=""
auth=""
for a in "$@"; do
  case "$prev" in
    -X) method="$a" ;;
    -o) outfile="$a" ;;
    -H) case "$a" in Authorization:*) auth="$a" ;; esac ;;
  esac
  case "$a" in
    https://*) url="$a" ;;
  esac
  prev="$a"
done
echo "$method $url" >> "$CURL_LOG"
if [[ -n "$auth" ]]; then echo "AUTH: $auth" >> "$CURL_LOG"; fi
if [[ -n "$outfile" ]]; then
  printf '%s' "${MOCK_BODY:-}" > "$outfile"
fi
printf '%s' "${MOCK_HTTP_STATUS:-204}"
FAKE
chmod +x "$FAKE_BIN/curl"

CURL_LOG="$TMP/curl.log"

# The `env` arguments each case runs the script under: outside a Claude Code
# session, with a token, unless the case sets RUN_ENV itself. `env` takes its
# -u options before any assignment.
OUTSIDE_SESSION=(-u CLAUDE_CODE_REMOTE -u HTTPS_PROXY -u https_proxy)
IN_SESSION=(-u https_proxy CLAUDE_CODE_REMOTE=true HTTPS_PROXY=http://proxy.invalid:3128)
DEFAULT_ENV=("${OUTSIDE_SESSION[@]}" GITHUB_TOKEN=fake-token)
RUN_ENV=("${DEFAULT_ENV[@]}")

# Run DELETE with the fake curl on PATH, under RUN_ENV, which it then resets.
# Args: <status> <body> <script-args...>
# Sets RC to the exit code and OUT/ERR to captured stdout/stderr.
run() {
  local status="$1" body="$2"
  shift 2
  : > "$CURL_LOG"
  local out_file="$TMP/out.txt" err_file="$TMP/err.txt"
  env "${RUN_ENV[@]}" PATH="$FAKE_BIN:$PATH" \
    CURL_LOG="$CURL_LOG" MOCK_HTTP_STATUS="$status" MOCK_BODY="$body" \
    bash "$DELETE" "$@" > "$out_file" 2> "$err_file"
  RC=$?
  OUT="$(cat "$out_file")"
  ERR="$(cat "$err_file")"
  RUN_ENV=("${DEFAULT_ENV[@]}")
}

# ── (a) Wrong argument count -> usage error, exit 1, curl not invoked ────────
echo ""
echo "=== (a) wrong argument count -> usage error ==="
run 204 "" aunger gallery-button-for-pixel-camera
if [[ "$RC" -eq 1 ]]; then pass "missing comment_id exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "Usage:"; then pass "usage message printed on stderr"; else fail "expected usage message, got: $ERR"; fi
if [[ ! -s "$CURL_LOG" ]]; then pass "curl not invoked for bad argument count"; else fail "curl was unexpectedly invoked: $(cat "$CURL_LOG")"; fi

# ── (b) -h/--help prints usage, exit 1 ───────────────────────────────────────
echo ""
echo "=== (b) -h/--help prints usage ==="
run 204 "" -h
if [[ "$RC" -eq 1 ]]; then pass "-h exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$OUT" | grep -q "Usage:"; then pass "-h prints usage text"; else fail "expected usage text, got: $OUT"; fi

# ── (c) GITHUB_TOKEN unset -> error, exit 1, curl not invoked ───────────────
echo ""
echo "=== (c) GITHUB_TOKEN unset -> error ==="
RUN_ENV=("${OUTSIDE_SESSION[@]}" -u GITHUB_TOKEN)
run 204 "" aunger gallery-button-for-pixel-camera 123
if [[ "$RC" -eq 1 ]]; then pass "missing GITHUB_TOKEN exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "GITHUB_TOKEN"; then pass "error mentions GITHUB_TOKEN"; else fail "expected GITHUB_TOKEN error, got: $ERR"; fi
if [[ ! -s "$CURL_LOG" ]]; then pass "curl not invoked without GITHUB_TOKEN"; else fail "curl was unexpectedly invoked: $(cat "$CURL_LOG")"; fi

# ── (d) Non-numeric comment_id -> error, exit 1, curl not invoked ──────────────
echo ""
echo "=== (d) non-numeric comment_id -> error ==="
run 204 "" aunger gallery-button-for-pixel-camera abc123
if [[ "$RC" -eq 1 ]]; then pass "non-numeric comment_id exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "numeric"; then pass "error mentions comment_id must be numeric"; else fail "expected numeric error, got: $ERR"; fi
if [[ ! -s "$CURL_LOG" ]]; then pass "curl not invoked for non-numeric comment_id"; else fail "curl was unexpectedly invoked: $(cat "$CURL_LOG")"; fi

# ── (e) 204 response -> success, exit 0, correct URL ─────────────────────────
echo ""
echo "=== (e) 204 response -> success ==="
run 204 "" aunger gallery-button-for-pixel-camera 4940940270
if [[ "$RC" -eq 0 ]]; then pass "204 response exits 0"; else fail "expected exit 0, got $RC: $ERR"; fi
if echo "$OUT" | grep -q "Deleted comment 4940940270"; then
  pass "success message names the deleted comment"
else
  fail "expected success message, got: $OUT"
fi
if grep -q "^DELETE https://api.github.com/repos/aunger/gallery-button-for-pixel-camera/issues/comments/4940940270$" "$CURL_LOG"; then
  pass "DELETE issued against the correct issues/comments URL"
else
  fail "unexpected curl invocation: $(cat "$CURL_LOG")"
fi
if grep -q "^AUTH: Authorization: Bearer fake-token$" "$CURL_LOG"; then
  pass "GITHUB_TOKEN sent as a bearer credential"
else
  fail "expected the token in an Authorization header: $(cat "$CURL_LOG")"
fi

# ── (f) 404 response -> "not found" error, exit 1 ────────────────────────────
echo ""
echo "=== (f) 404 response -> not found error ==="
run 404 "" aunger gallery-button-for-pixel-camera 999
if [[ "$RC" -eq 1 ]]; then pass "404 response exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "not found"; then pass "error message mentions not found"; else fail "expected not-found error, got: $ERR"; fi

# ── (g) 403 response -> "forbidden" error with body, exit 1 ──────────────────
echo ""
echo "=== (g) 403 response -> forbidden error with body ==="
run 403 '{"message":"Resource not accessible"}' aunger gallery-button-for-pixel-camera 999
if [[ "$RC" -eq 1 ]]; then pass "403 response exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "forbidden"; then pass "error message mentions forbidden"; else fail "expected forbidden error, got: $ERR"; fi
if echo "$ERR" | grep -q "Resource not accessible"; then
  pass "response body surfaced on stderr"
else
  fail "expected response body in stderr, got: $ERR"
fi

# ── (h) 401 response -> "unauthorized" error, exit 1 ─────────────────────────
echo ""
echo "=== (h) 401 response -> unauthorized error ==="
run 401 "" aunger gallery-button-for-pixel-camera 999
if [[ "$RC" -eq 1 ]]; then pass "401 response exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "unauthorized"; then pass "error message mentions unauthorized"; else fail "expected unauthorized error, got: $ERR"; fi

# ── (i) Unexpected status -> generic error with body, exit 1 ─────────────────
echo ""
echo "=== (i) unexpected status (500) -> generic error with body ==="
run 500 '{"message":"Internal Server Error"}' aunger gallery-button-for-pixel-camera 999
if [[ "$RC" -eq 1 ]]; then pass "500 response exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "unexpected HTTP status 500"; then
  pass "error message reports the unexpected status code"
else
  fail "expected unexpected-status error, got: $ERR"
fi
if echo "$ERR" | grep -q "Internal Server Error"; then
  pass "response body surfaced on stderr for unexpected status"
else
  fail "expected response body in stderr, got: $ERR"
fi

# ── (j) In a session, no token -> runs, no Authorization header ─────────────
echo ""
echo "=== (j) in a session, GITHUB_TOKEN unset or empty -> runs without one ==="
# check_tokenless <label>: the last run succeeded and sent no Authorization header.
check_tokenless() {
  if [[ "$RC" -eq 0 ]]; then pass "$1: exits 0"; else fail "$1: expected exit 0, got $RC: $ERR"; fi
  if grep -q "^DELETE " "$CURL_LOG"; then pass "$1: DELETE issued"; else fail "$1: curl not invoked"; fi
  if ! grep -q "^AUTH: " "$CURL_LOG"; then
    pass "$1: no Authorization header sent"
  else
    fail "$1: unexpected Authorization header: $(cat "$CURL_LOG")"
  fi
}
RUN_ENV=(-u GITHUB_TOKEN "${IN_SESSION[@]}")
run 204 "" aunger gallery-button-for-pixel-camera 4940940270
check_tokenless "GITHUB_TOKEN unset"
RUN_ENV=("${IN_SESSION[@]}" GITHUB_TOKEN=)
run 204 "" aunger gallery-button-for-pixel-camera 4940940270
check_tokenless "GITHUB_TOKEN empty"
RUN_ENV=(-u GITHUB_TOKEN -u HTTPS_PROXY CLAUDE_CODE_REMOTE=true https_proxy=http://proxy.invalid:3128)
run 204 "" aunger gallery-button-for-pixel-camera 4940940270
check_tokenless "lowercase https_proxy"

# ── (k) In a session, a token that is set is still sent ─────────────────────
echo ""
echo "=== (k) in a session, GITHUB_TOKEN set -> still sent ==="
RUN_ENV=("${IN_SESSION[@]}" GITHUB_TOKEN=fake-token)
run 204 "" aunger gallery-button-for-pixel-camera 4940940270
if [[ "$RC" -eq 0 ]]; then pass "exits 0"; else fail "expected exit 0, got $RC: $ERR"; fi
if grep -q "^AUTH: Authorization: Bearer fake-token$" "$CURL_LOG"; then
  pass "GITHUB_TOKEN sent as a bearer credential"
else
  fail "expected the token in an Authorization header: $(cat "$CURL_LOG")"
fi

# ── (l) CLAUDE_CODE_REMOTE without a proxy variable is not a session ────────
echo ""
echo "=== (l) CLAUDE_CODE_REMOTE=true, no proxy, no token -> error ==="
RUN_ENV=("${OUTSIDE_SESSION[@]}" -u GITHUB_TOKEN CLAUDE_CODE_REMOTE=true)
run 204 "" aunger gallery-button-for-pixel-camera 123
if [[ "$RC" -eq 1 ]]; then pass "missing GITHUB_TOKEN exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "GITHUB_TOKEN"; then pass "error mentions GITHUB_TOKEN"; else fail "expected GITHUB_TOKEN error, got: $ERR"; fi
if [[ ! -s "$CURL_LOG" ]]; then pass "curl not invoked"; else fail "curl was unexpectedly invoked: $(cat "$CURL_LOG")"; fi

# ── (m) In a session, the proxy's own 403 -> no token change helps ─────────
echo ""
echo "=== (m) in a session, proxy 403 -> the proxy refused ==="
RUN_ENV=("${IN_SESSION[@]}" GITHUB_TOKEN=fake-token)
run 403 '{"message":"Access to this GitHub API path is not permitted through this proxy.","documentation_url":"https://docs.anthropic.com/en/docs/claude-code"}' aunger gallery-button-for-pixel-camera 999
if [[ "$RC" -eq 1 ]]; then pass "exits 1"; else fail "expected exit 1, got $RC"; fi
if echo "$ERR" | grep -q "session's proxy refused the request, so no change to GITHUB_TOKEN helps"; then
  pass "says the proxy refused and no token change helps"
else
  fail "expected the proxy-refused message, got: $ERR"
fi
if ! echo "$ERR" | grep -q "token lacks permission"; then pass "does not blame the token"; else fail "blamed the token: $ERR"; fi
if echo "$ERR" | grep -q "not permitted through this proxy"; then pass "response body surfaced"; else fail "expected the body, got: $ERR"; fi

# ── (n) In a session, GitHub's 401 or 403 -> the proxy's credential ─────────
echo ""
echo "=== (n) in a session, GitHub 401/403 -> GitHub refused the proxy's credential ==="
for status in 401 403; do
  RUN_ENV=("${IN_SESSION[@]}" GITHUB_TOKEN=)
  run "$status" '{"message":"Bad credentials","documentation_url":"https://docs.github.com/rest"}' aunger gallery-button-for-pixel-camera 999
  if [[ "$RC" -eq 1 ]]; then pass "$status: exits 1"; else fail "$status: expected exit 1, got $RC"; fi
  if echo "$ERR" | grep -q "GitHub refused the request with the credential the Claude Code session's proxy supplied, not GITHUB_TOKEN"; then
    pass "$status: names the proxy's credential"
  else
    fail "$status: expected the GitHub-refused message, got: $ERR"
  fi
  if echo "$ERR" | grep -q "github-supplement:github-api-in-session"; then pass "$status: names the skill"; else fail "$status: expected the skill, got: $ERR"; fi
  if ! echo "$ERR" | grep -qE "token lacks permission|check that GITHUB_TOKEN"; then
    pass "$status: does not blame the token"
  else
    fail "$status: blamed the token: $ERR"
  fi
done

# ── (o) Outside a session, the proxy body changes nothing ──────────────────
echo ""
echo "=== (o) outside a session, proxy-shaped 403 -> token wording ==="
run 403 '{"message":"Access to this GitHub API path is not permitted through this proxy.","documentation_url":"https://docs.anthropic.com/en/docs/claude-code"}' aunger gallery-button-for-pixel-camera 999
if echo "$ERR" | grep -q "forbidden -- token lacks permission to delete comment 999"; then
  pass "keeps the token wording"
else
  fail "expected the token wording, got: $ERR"
fi
if ! echo "$ERR" | grep -q "session's proxy"; then pass "does not mention the session's proxy"; else fail "mentioned the proxy: $ERR"; fi

# ── Summary ──────────────────────────────────────────────────────────────────
echo ""
echo "Results: $PASS passed, $FAIL failed."
if [[ $FAIL -gt 0 ]]; then
  exit 1
fi
