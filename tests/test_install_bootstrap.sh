#!/usr/bin/env bash
# test_install_bootstrap.sh: runs the bash block under "Installing from a
# `SessionStart` hook" in the orchestrate plugin's README, verbatim, so the lines
# consuming projects copy cannot drift from the script they fetch.
#
# The block runs under set -e against a fixture consumer whose marketplace pins
# fixture/tools. GIT_CONFIG_COUNT sets url.<file-url>.insteadOf, so the fetch goes
# to a local upstream holding this checkout's working-tree install-plugins.sh. A
# stub `claude` lists both plugins as current, and TMPDIR is the case's own.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PASS=0
FAIL=0
pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/install-bootstrap-test-XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT

echo "=== (a) the README's subsection holds one bash block ==="
BLOCK="$TMP/bootstrap.sh"
if python3 - "$REPO_ROOT/plugins/orchestrate/README.md" "$BLOCK" << 'PY'
import re, sys
section = open(sys.argv[1], encoding="utf-8").read().split("### Installing from a `SessionStart` hook\n")[1]
section = re.split(r"^#{1,3} ", section, flags=re.M)[0]
blocks = re.findall(r"^```bash\n(.*?)^```$", section, flags=re.S | re.M)
if len(blocks) != 1:
    sys.exit("expected one bash block, found %d" % len(blocks))
open(sys.argv[2], "w", encoding="utf-8").write(blocks[0])
PY
then
    pass "extracted the block"
else
    fail "could not extract the block"
fi

UPSTREAM="$TMP/upstream"
git init -q "$UPSTREAM"
mkdir -p "$UPSTREAM/.claude"
cp "$REPO_ROOT/.claude/install-plugins.sh" "$UPSTREAM/.claude/"
git -C "$UPSTREAM" add .claude
git -C "$UPSTREAM" -c user.name=fixture -c user.email=fixture@example.invalid \
    -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -q -m fixture
UPSTREAM_SHA="$(git -C "$UPSTREAM" rev-parse HEAD)"

# Runs the block for a consumer at $1 whose marketplace (at the .claude/gb4pc-tools
# the block names) pins alpha and beta at $2, with both listed as current.
run_case() {
    local case_dir="$1" pin="$2" plugin entries="" plugins=""
    mkdir -p "$case_dir/bin" "$case_dir/tmp" "$case_dir/consumer/.claude/gb4pc-tools/.claude-plugin"
    git init -q "$case_dir/consumer"
    for plugin in alpha beta; do
        plugins+="${plugins:+, }{\"name\": \"$plugin\", \"source\": {\"source\": \"git-subdir\", \"url\": \"fixture/tools\", \"path\": \"plugins/$plugin\", \"sha\": \"$pin\"}}"
        entries+="${entries:+, }{\"id\": \"$plugin@fixture-tools\", \"version\": \"${pin:0:12}\", \"scope\": \"local\", \"enabled\": true, \"projectPath\": \"$case_dir/consumer\"}"
    done
    printf '{"name": "fixture-tools", "plugins": [%s]}\n' "$plugins" \
        > "$case_dir/consumer/.claude/gb4pc-tools/.claude-plugin/marketplace.json"
    printf '#!/usr/bin/env bash\necho "$*" >> "%s/claude-args.log"\necho %q\n' "$case_dir" "[$entries]" \
        > "$case_dir/bin/claude"
    chmod +x "$case_dir/bin/claude"
    (cd / && env CLAUDECODE=1 CLAUDE_PROJECT_DIR="$case_dir/consumer" TMPDIR="$case_dir/tmp" \
        PATH="$case_dir/bin:$PATH" GIT_CONFIG_COUNT=1 \
        GIT_CONFIG_KEY_0="url.file://$UPSTREAM.insteadOf" GIT_CONFIG_VALUE_0="https://github.com/fixture/tools" \
        bash -e "$BLOCK" > "$case_dir/stdout" 2> "$case_dir/stderr")
}

# Checks the case at $1: exit status $2 is 0, stdout is one line matching the glob
# $3 (a [ in it is literal), and TMPDIR is empty.
check_case() {
    local case_dir="$1" rc="$2" pattern="${3//\[/\\[}"
    [[ "$rc" -eq 0 ]] && pass "the block exits 0 under set -e" || fail "the block exited $rc"
    # shellcheck disable=SC2053 # $pattern is a glob on purpose.
    if [[ "$(wc -l < "$case_dir/stdout")" -eq 1 && "$(cat "$case_dir/stdout")" == $pattern ]]; then
        pass "stdout is the expected line"
    else
        fail "stdout should be one line matching '$3', got: $(cat "$case_dir/stdout"); stderr: $(cat "$case_dir/stderr")"
    fi
    [[ -z "$(ls -A "$case_dir/tmp")" ]] && pass "no temporary directory is left" \
        || fail "left in TMPDIR: $(ls -A "$case_dir/tmp")"
}

echo ""
echo "=== (b) the block fetches the pinned script and runs it on the marketplace ==="
run_case "$TMP/b" "$UPSTREAM_SHA"
check_case "$TMP/b" $? "[install-plugins] fixture-tools marketplace, pinned commit: already installed alpha beta. *"

echo ""
echo "=== (c) a pin the upstream lacks: the warning line, and no claude command ==="
run_case "$TMP/c" 0000000000000000000000000000000000000001
check_case "$TMP/c" $? "[session-start] warning: installing the plugins failed (exit *); any it installed load after /reload-skills, any it moved after a restart. To retry, rerun this hook from the Bash tool with CLAUDE_PROJECT_DIR=$TMP/c/consumer."
[[ ! -e "$TMP/c/claude-args.log" ]] && pass "no claude command runs" || fail "claude ran: $(cat "$TMP/c/claude-args.log")"

echo ""
echo "test_install_bootstrap.sh: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
