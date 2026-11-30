#!/usr/bin/env bash
# test_install_bootstrap.sh: runs the SessionStart lines in the orchestrate plugin's
# README ("Installing from a `SessionStart` hook") as written, so the lines every
# consuming project copies cannot drift from the script they fetch.
#
# The test takes the README's one bash block in that subsection verbatim and runs
# it, under set -e as a hook may, against a fixture consumer: a git checkout whose
# marketplace pins a fixture upstream at https://github.com/fixture/tools. The
# upstream is a local repository holding one commit with this checkout's
# .claude/install-plugins.sh (as it is in the working tree), and a
# url.<file-url>.insteadOf setting, passed through GIT_CONFIG_COUNT so no git
# config file changes, sends the fetch there. A stub `claude` first on PATH
# answers `claude plugin list --json` from a state file and records each install.
# TMPDIR is a directory of the case's own, so the test can see that the lines
# leave no temporary directory behind.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
README="$REPO_ROOT/plugins/orchestrate/README.md"

PASS=0
FAIL=0
pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/install-bootstrap-test-XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT

echo "=== (a) the README's subsection holds one bash block ==="
BLOCK="$TMP/bootstrap.sh"
if python3 - "$README" "$BLOCK" << 'PY'
import re
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    text = handle.read()
heading = "### Installing from a `SessionStart` hook\n"
if text.count(heading) != 1:
    sys.exit("the README should have one heading " + heading.strip())
section = text.split(heading)[1]
section = re.split(r"^#{1,3} ", section, flags=re.M)[0]
blocks = re.findall(r"^```bash\n(.*?)^```$", section, flags=re.S | re.M)
if len(blocks) != 1:
    sys.exit("the subsection should hold one bash block, not %d" % len(blocks))
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    handle.write(blocks[0])
PY
then
    pass "extracted the bash block under \"Installing from a \`SessionStart\` hook\""
else
    fail "could not extract the bash block from $README"
fi

# The fixture upstream: one commit holding this checkout's install-plugins.sh.
UPSTREAM="$TMP/upstream"
git init -q "$UPSTREAM"
mkdir -p "$UPSTREAM/.claude"
cp "$REPO_ROOT/.claude/install-plugins.sh" "$UPSTREAM/.claude/install-plugins.sh"
git -C "$UPSTREAM" add .claude/install-plugins.sh
git -C "$UPSTREAM" -c user.name=fixture -c user.email=fixture@example.invalid \
    -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -q -m fixture
UPSTREAM_SHA="$(git -C "$UPSTREAM" rev-parse HEAD)"

# A case directory holds a consumer checkout whose marketplace, fixture-tools, at
# .claude/gb4pc-tools (the directory the README's lines name), lists alpha and
# beta as git-subdir sources in fixture/tools pinned to $2; a stub claude; and an
# empty tmp/ for TMPDIR.
make_case() {
    local case_dir="$1" pin="$2" plugin
    mkdir -p "$case_dir/bin" "$case_dir/tmp"
    git init -q "$case_dir/consumer"
    mkdir -p "$case_dir/consumer/.claude/gb4pc-tools/.claude-plugin"
    {
        printf '{"name": "fixture-tools", "owner": {"name": "fixture"}, "plugins": ['
        for plugin in alpha beta; do
            [[ "$plugin" == beta ]] && printf ', '
            printf '{"name": "%s", "source": {"source": "git-subdir", "url": "fixture/tools", "path": "plugins/%s", "sha": "%s"}}' \
                "$plugin" "$plugin" "$pin"
        done
        printf ']}\n'
    } > "$case_dir/consumer/.claude/gb4pc-tools/.claude-plugin/marketplace.json"
    echo '[]' > "$case_dir/state"
    cat > "$case_dir/bin/claude" << EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$case_dir/claude-args.log"
if [[ "\$*" == "plugin list --json" ]]; then
    cat "$case_dir/state"
    exit 0
fi
echo "stub claude output: \$*"
if [[ "\$1 \$2" == "plugin install" || "\$1 \$2" == "plugin update" ]]; then
    python3 - "$case_dir/state" "\$3" "\$PWD" "${pin:0:12}-0000" << 'PY'
import json, sys
path, plugin_id, cwd, version = sys.argv[1:]
with open(path, encoding="utf-8") as handle:
    state = [entry for entry in json.load(handle) if entry["id"] != plugin_id]
state.append({"id": plugin_id, "version": version, "scope": "local", "enabled": True, "projectPath": cwd})
with open(path, "w", encoding="utf-8") as handle:
    json.dump(state, handle)
PY
fi
EOF
    chmod +x "$case_dir/bin/claude"
}

# Runs the README's lines for the case at $1 under set -e, as a SessionStart hook
# does in a session (CLAUDECODE=1), from /, with the fetch sent to the fixture
# upstream.
run_bootstrap() {
    local case_dir="$1"
    (cd / && env CLAUDECODE=1 CLAUDE_PROJECT_DIR="$case_dir/consumer" TMPDIR="$case_dir/tmp" \
        PATH="$case_dir/bin:$PATH" \
        GIT_CONFIG_COUNT=1 \
        GIT_CONFIG_KEY_0="url.file://$UPSTREAM.insteadOf" \
        GIT_CONFIG_VALUE_0="https://github.com/fixture/tools" \
        bash -e "$BLOCK" > "$case_dir/stdout" 2> "$case_dir/stderr")
}

check_one_line() {
    local case_dir="$1" pattern="${2//\[/\\[}" what="$3"
    local stdout
    stdout="$(cat "$case_dir/stdout")"
    # shellcheck disable=SC2053 # $pattern is a glob on purpose.
    if [[ "$(wc -l < "$case_dir/stdout")" -eq 1 && "$stdout" == $pattern ]]; then
        pass "$what"
    else
        fail "stdout should be one line matching '$2', got:
$stdout
stderr:
$(cat "$case_dir/stderr")"
    fi
}

check_tmp_empty() {
    local case_dir="$1"
    if [[ -z "$(ls -A "$case_dir/tmp")" ]]; then
        pass "no temporary directory is left behind"
    else
        fail "the lines left these in TMPDIR: $(ls -A "$case_dir/tmp")"
    fi
}

echo ""
echo "=== (b) the lines fetch the pinned script and run it on the marketplace ==="
CASE_B="$TMP/b"
make_case "$CASE_B" "$UPSTREAM_SHA"
if run_bootstrap "$CASE_B"; then
    pass "the lines exit 0 under set -e"
else
    fail "the lines should exit 0: $(cat "$CASE_B/stderr")"
fi
check_one_line "$CASE_B" "[install-plugins] Installed alpha beta at the commit the fixture-tools marketplace pins. They load in this session only after /reload-skills: ask the user to run /reload-skills." \
    "stdout is the script's one line, naming the installed plugins"
if grep -qx "plugin marketplace add $CASE_B/consumer/.claude/gb4pc-tools --scope local" "$CASE_B/claude-args.log"; then
    pass "the script added the consumer's marketplace"
else
    fail "the script should add $CASE_B/consumer/.claude/gb4pc-tools, got: $(cat "$CASE_B/claude-args.log")"
fi
check_tmp_empty "$CASE_B"

echo ""
echo "=== (c) a pin the upstream does not have: one warning line, and the hook goes on ==="
CASE_C="$TMP/c"
make_case "$CASE_C" 0000000000000000000000000000000000000001
if run_bootstrap "$CASE_C"; then
    pass "the lines exit 0 under set -e"
else
    fail "the lines should exit 0 after reporting the failure: $(cat "$CASE_C/stderr")"
fi
check_one_line "$CASE_C" "[session-start] warning: could not install or update the plugins (exit "*"). Plugins installed before this run still load; "*"CLAUDE_PROJECT_DIR=$CASE_C/consumer set." \
    "stdout is the warning, with how to rerun"
if grep -q "0000000000000000000000000000000000000001" "$CASE_C/stderr"; then
    pass "it is the fetch of the pin that failed"
else
    fail "stderr should show the fetch of the pin failing, got: $(cat "$CASE_C/stderr")"
fi
if [[ ! -s "$CASE_C/claude-args.log" ]]; then
    pass "no claude command runs"
else
    fail "no claude command should run, got: $(cat "$CASE_C/claude-args.log")"
fi
check_tmp_empty "$CASE_C"

# Summary
echo ""
echo "test_install_bootstrap.sh: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]] && exit 0
exit 1
