#!/usr/bin/env bash
# test_install_plugins.sh: tests for .claude/install-plugins.sh and this
# repository's SessionStart hook's call to it. Ported from
# aunger/gallery-button-for-pixel-camera's scripts/test_install_plugins.sh (e180c65).
#
# Each case runs a copy of the script from outside a fixture git checkout, as a
# consumer's hook runs a fetched one, on a pinned or a directory marketplace, with
# a stub `claude` that records its commands and answers `plugin list --json` from
# a state file. Exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_SH="$REPO_ROOT/.claude/install-plugins.sh"
SETTINGS="$REPO_ROOT/.claude/settings.json"

PASS=0
FAIL=0
pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }
section() { echo ""; echo "=== $1 ==="; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/install-plugins-test-XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
trap 'rm -rf "$TMP"' EXIT

PIN=0123456789abcdef0123456789abcdef01234567
OLD_PIN=fedcba9876543210fedcba9876543210fedcba98

# A case directory holds a copy of the script, a git checkout repo/ holding a
# fixture marketplace named fixture-tools that lists alpha and beta, and a stub
# claude. $1 is the case directory; $5, the kind of marketplace, is one of:
#   pinned     (default) repo/.claude/fixture-tools, both entries at $PIN;
#   directory  repo/ itself, with path sources and no sha.
# The stub answers `plugin list --json` from a JSON state file, which starts as $3
# (default []). With $2 = "changes", each `plugin install` or `plugin update` of a
# plugin records it in the state, enabled, at local scope, for the directory the
# stub ran in, at $PIN for a pinned marketplace, standing in for an install that
# changed something. The stub fails, exit 3, on any invocation that starts with $4
# (when given).
make_case() {
    local case_dir="$1" changes="${2:-}" state="${3:-[]}" fail_on="${4:-}" kind="${5:-pinned}"
    local marketplace_dir alpha_source beta_source version
    mkdir -p "$case_dir/bin"
    git init -q "$case_dir/repo"
    cp "$INSTALL_SH" "$case_dir/install-plugins.sh"
    case "$kind" in
        directory)
            marketplace_dir="$case_dir/repo"
            alpha_source='"./plugins/alpha"'
            beta_source='"./plugins/beta"'
            version="unversioned"
            ;;
        *)
            marketplace_dir="$case_dir/repo/.claude/fixture-tools"
            alpha_source="{ \"source\": \"git-subdir\", \"url\": \"fixture/tools\", \"path\": \"plugins/alpha\", \"sha\": \"$PIN\" }"
            beta_source="{ \"source\": \"git-subdir\", \"url\": \"fixture/tools\", \"path\": \"plugins/beta\", \"sha\": \"$PIN\" }"
            version="${PIN:0:12}-0000"
            ;;
    esac
    printf '%s\n' "$marketplace_dir" > "$case_dir/marketplace-dir"
    mkdir -p "$marketplace_dir/.claude-plugin" "$case_dir/repo/.claude"
    cat > "$marketplace_dir/.claude-plugin/marketplace.json" << EOF
{
  "name": "fixture-tools",
  "owner": { "name": "fixture" },
  "plugins": [
    { "name": "alpha", "source": $alpha_source },
    { "name": "beta", "source": $beta_source }
  ]
}
EOF
    printf '%s\n' "$state" > "$case_dir/state"
    cat > "$case_dir/bin/claude" << EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$case_dir/claude-args.log"
if [[ "\$*" == "plugin list --json" ]]; then
    cat "$case_dir/state"
else
    echo "stub claude output: \$*"
fi
if [[ "$changes" == "changes" && ( "\$1 \$2" == "plugin install" || "\$1 \$2" == "plugin update" ) ]]; then
    python3 - "$case_dir/state" "\$3" "\$PWD" "$version" << 'PY'
import json, sys
path, plugin_id, cwd, version = sys.argv[1:]
with open(path, encoding="utf-8") as handle:
    state = [entry for entry in json.load(handle) if entry["id"] != plugin_id or entry.get("projectPath") != cwd]
state.append({"id": plugin_id, "version": version, "scope": "local", "enabled": True, "projectPath": cwd})
with open(path, "w", encoding="utf-8") as handle:
    json.dump(state, handle)
PY
fi
if [[ -n "$fail_on" && "\$*" == "$fail_on"* ]]; then
    exit 3
fi
exit 0
EOF
    chmod +x "$case_dir/bin/claude"
}

# One state entry: plugin $1 at the 12-digit version prefix $2, for the checkout
# at $3, enabled unless $4 is "false".
entry() {
    printf '{"id": "%s@fixture-tools", "version": "%s-0000", "scope": "local", "enabled": %s, "projectPath": "%s"}' \
        "$1" "${2:0:12}" "${4:-true}" "$3"
}

# The state of a checkout at $1 with alpha and beta installed at the 12-digit
# version prefix $2.
installed_state() {
    printf '[%s, %s]' "$(entry alpha "$2" "$1")" "$(entry beta "$2" "$1")"
}

# Turns plugins $2... off for the case at $1, as `claude plugin disable --scope
# local` does: by setting each to false in .claude/settings.local.json.
turn_off() {
    local case_dir="$1" plugin entries=""
    shift
    for plugin in "$@"; do
        entries+="${entries:+, }\"$plugin@fixture-tools\": false"
    done
    printf '{"enabledPlugins": {%s}}\n' "$entries" > "$case_dir/repo/.claude/settings.local.json"
}

# Runs the case's copy of the script from / on its marketplace directory, with
# the stub first on PATH and CLAUDECODE set to $2 (default 1, as Claude Code's
# hooks and Bash tool set it; "" for a run outside Claude Code).
run_case() {
    local case_dir="$1"
    (cd / && CLAUDECODE="${2-1}" PATH="$case_dir/bin:$PATH" bash "$case_dir/install-plugins.sh" "$(cat "$case_dir/marketplace-dir")" \
        > "$case_dir/stdout" 2> "$case_dir/stderr")
}

# The claude commands for a case's repository: the list, the add, an install of
# each plugin named, the update pair for each unless $2 is "directory", and the
# list again.
sequence() {
    local case_dir="$1" kind="$2" plugin
    shift 2
    echo "plugin list --json"
    echo "plugin marketplace add $(cat "$case_dir/marketplace-dir") --scope local"
    for plugin in "$@"; do
        echo "plugin install $plugin@fixture-tools --scope local"
    done
    if [[ "$kind" != directory ]]; then
        echo "plugin marketplace update fixture-tools"
        for plugin in "$@"; do
            echo "plugin update $plugin@fixture-tools --scope local"
        done
    fi
    echo "plugin list --json"
}

check_commands() {
    local case_dir="$1" expected="$2" what="$3"
    local actual
    actual="$(cat "$case_dir/claude-args.log" 2> /dev/null)"
    if [[ "$actual" == "${expected%$'\n'}" ]]; then
        pass "$what"
    else
        fail "unexpected claude commands:
--- expected
$expected
--- actual
$actual"
    fi
}

# Checks the case's stdout against $2, a glob whose only special character is *:
# a [ in it is escaped, so "[install-plugins]" is literal.
check_stdout() {
    local case_dir="$1" pattern="${2//\[/\\[}" what="$3"
    # shellcheck disable=SC2053 # $pattern is a glob on purpose.
    if [[ "$(cat "$case_dir/stdout")" == $pattern ]]; then
        pass "$what"
    else
        fail "unexpected stdout: $(cat "$case_dir/stdout")"
    fi
}

check_exit() {
    local case_dir="$1" runner="${2:-run_case}"
    if "$runner" "$case_dir"; then
        pass "the script exits 0"
    else
        fail "the script should exit 0: $(cat "$case_dir/stderr")"
    fi
}

section "(a) installs, then updates, every plugin a pinned marketplace lists"
CASE_A="$TMP/a"
make_case "$CASE_A" changes
check_exit "$CASE_A"
check_commands "$CASE_A" "$(sequence "$CASE_A" pinned alpha beta)" \
    "the claude commands, in order, at local scope, adding the marketplace by its absolute path"
if python3 -c '
import json, sys
state = json.load(open(sys.argv[1]))
sys.exit(0 if state and all(entry["projectPath"] == sys.argv[2] for entry in state) else 1)
' "$CASE_A/state" "$CASE_A/repo"; then
    pass "the commands run from the checkout's root, so the installs are recorded for it"
else
    fail "the installs should run from the checkout's root, got state: $(cat "$CASE_A/state")"
fi

section "(b) stdout is one line naming the plugins and asking for /reload-skills"
if [[ "$(wc -l < "$CASE_A/stdout")" -eq 1 ]]; then
    pass "stdout is one line"
else
    fail "stdout should be one line, got:
$(cat "$CASE_A/stdout")"
fi
check_stdout "$CASE_A" "[install-plugins] fixture-tools marketplace, pinned commit: installed alpha beta. Ask the user to run /reload-skills, or to restart the session if a plugin moved." \
    "it names the plugins and asks for /reload-skills"
if grep -q 'stub claude output: plugin install alpha' "$CASE_A/stderr"; then
    pass "the claude commands' own output goes to stderr"
else
    fail "the claude commands' output should go to stderr"
fi

section "(c) plugins already at the pin: one list, nothing else"
CASE_C="$TMP/c"
make_case "$CASE_C" "" "$(installed_state "$CASE_C/repo" "$PIN")"
check_exit "$CASE_C"
check_commands "$CASE_C" "plugin list --json" "only plugin list --json runs"
check_stdout "$CASE_C" "[install-plugins] fixture-tools marketplace, pinned commit: already installed alpha beta. If a plugin skill is missing from this session, ask the user to run /reload-skills." \
    "it reports that the plugins were already installed"

section "(c2) another checkout's install at the pin does not count"
CASE_C2="$TMP/c2"
make_case "$CASE_C2" changes "$(installed_state "$TMP/elsewhere" "$PIN")"
run_case "$CASE_C2"
check_commands "$CASE_C2" "$(sequence "$CASE_C2" pinned alpha beta)" "the full sequence runs"

section "(c3) plugins at an earlier pin are moved, and stdout asks for a restart"
CASE_C3="$TMP/c3"
make_case "$CASE_C3" changes "$(installed_state "$CASE_C3/repo" "$OLD_PIN")"
check_exit "$CASE_C3"
check_commands "$CASE_C3" "$(sequence "$CASE_C3" pinned alpha beta)" "the full sequence runs"
check_stdout "$CASE_C3" "[install-plugins] fixture-tools marketplace, pinned commit: moved alpha beta. Ask the user to run /reload-skills, or to restart the session if a plugin moved." \
    "it names both as moved, and asks for a restart"

section "(c4) a plugin newly listed beside one at an earlier pin is reported as installed"
CASE_C4="$TMP/c4"
make_case "$CASE_C4" changes "[$(entry alpha "$OLD_PIN" "$CASE_C4/repo")]"
check_exit "$CASE_C4"
check_commands "$CASE_C4" "$(sequence "$CASE_C4" pinned alpha beta)" "the full sequence runs"
check_stdout "$CASE_C4" "[install-plugins] fixture-tools marketplace, pinned commit: installed beta; moved alpha. Ask the user to run /reload-skills, or to restart the session if a plugin moved." \
    "it names alpha as moved and beta as installed"

section "(c5) one plugin newly listed beside one at the pin: only it is installed"
CASE_C5="$TMP/c5"
make_case "$CASE_C5" changes "[$(entry alpha "$PIN" "$CASE_C5/repo")]"
run_case "$CASE_C5"
check_commands "$CASE_C5" "$(sequence "$CASE_C5" pinned beta)" "only beta is installed and updated, not alpha at the pin"
check_stdout "$CASE_C5" "[install-plugins] fixture-tools marketplace, pinned commit: installed beta. "* "it names only beta"

section "(c6) a plugin turned off: no claude command runs, and stdout names it with the command to turn it on"
CASE_C6="$TMP/c6"
make_case "$CASE_C6" changes "[$(entry alpha "$PIN" "$CASE_C6/repo"), $(entry beta "$PIN" "$CASE_C6/repo" false)]"
turn_off "$CASE_C6" beta
check_exit "$CASE_C6"
check_commands "$CASE_C6" "" "no claude command runs"
check_stdout "$CASE_C6" "[install-plugins] Changed nothing, because $CASE_C6/repo/.claude/settings.local.json turns off beta. Tell the user, who can turn each back on by running, in $CASE_C6/repo, \`claude plugin enable beta@fixture-tools --scope local\`; the next session start then installs the plugins." \
    "it names beta and the command that turns it on"
if [[ "$(wc -l < "$CASE_C6/stdout")" -eq 1 ]]; then
    pass "stdout is one line"
else
    fail "stdout should be one line, got: $(cat "$CASE_C6/stdout")"
fi

section "(c7) a plugin turned off: one that is missing beside it is not installed either"
CASE_C7="$TMP/c7"
make_case "$CASE_C7" changes "[$(entry beta "$OLD_PIN" "$CASE_C7/repo" false)]"
turn_off "$CASE_C7" beta
check_exit "$CASE_C7"
check_commands "$CASE_C7" "" "no claude command runs"
check_stdout "$CASE_C7" "[install-plugins] Changed nothing, because "*" turns off beta. "* \
    "it names only beta as turned off"

section "(c8) an install whose settings entry is gone counts as missing, not turned off"
CASE_C8="$TMP/c8"
make_case "$CASE_C8" changes "[$(entry alpha "$PIN" "$CASE_C8/repo"), $(entry beta "$PIN" "$CASE_C8/repo" false)]"
run_case "$CASE_C8"
check_commands "$CASE_C8" "$(sequence "$CASE_C8" pinned beta)" "beta is installed again"
check_stdout "$CASE_C8" "[install-plugins] fixture-tools marketplace, pinned commit: installed beta. "* "it reports beta as installed"

section "(c9) every plugin turned off: the line names both, with a command for each"
CASE_C9="$TMP/c9"
make_case "$CASE_C9" changes "[$(entry alpha "$PIN" "$CASE_C9/repo" false), $(entry beta "$OLD_PIN" "$CASE_C9/repo" false)]"
turn_off "$CASE_C9" alpha beta
run_case "$CASE_C9"
check_commands "$CASE_C9" "" "no claude command runs, even for beta at an earlier pin"
check_stdout "$CASE_C9" "[install-plugins] Changed nothing, because $CASE_C9/repo/.claude/settings.local.json turns off alpha beta. Tell the user, who can turn each back on by running, in $CASE_C9/repo, \`claude plugin enable alpha@fixture-tools --scope local\`; \`claude plugin enable beta@fixture-tools --scope local\`; the next session start then installs the plugins." \
    "it names both, with a command for each"

section "(c10) a plugin set to false with no install for this checkout counts as turned off"
# A moved checkout: settings.local.json moved with it, and the list still records
# beta's install under the old path.
CASE_C10="$TMP/c10"
make_case "$CASE_C10" changes "[$(entry alpha "$PIN" "$CASE_C10/repo"), $(entry beta "$PIN" "$CASE_C10/old-path" false)]"
turn_off "$CASE_C10" beta
check_exit "$CASE_C10"
check_commands "$CASE_C10" "" "beta is not installed again"
check_stdout "$CASE_C10" "[install-plugins] Changed nothing, because "*" turns off beta. "* "it names beta as turned off"

section "(c10b) false for a plugin the marketplace does not list, or from another marketplace, does not count"
CASE_C10B="$TMP/c10b"
make_case "$CASE_C10B" changes
printf '{"enabledPlugins": {"gamma@fixture-tools": false, "alpha@other-tools": false}}\n' > "$CASE_C10B/repo/.claude/settings.local.json"
check_exit "$CASE_C10B"
check_commands "$CASE_C10B" "$(sequence "$CASE_C10B" pinned alpha beta)" "the full sequence runs"

section "(c13) a settings.local.json that is not valid JSON fails the run"
CASE_C13="$TMP/c13"
make_case "$CASE_C13" changes
echo 'not json' > "$CASE_C13/repo/.claude/settings.local.json"
if run_case "$CASE_C13"; then
    fail "the script should exit non-zero"
else
    pass "the script exits non-zero"
fi
check_commands "$CASE_C13" "" "no claude command runs"
check_stdout "$CASE_C13" "" "stdout is empty"

section "(d) a failing command stops the script with a non-zero exit"
CASE_D="$TMP/d"
make_case "$CASE_D" changes "[]" "plugin marketplace update"
if run_case "$CASE_D"; then
    fail "the script should exit non-zero when a claude command fails"
else
    pass "the script exits non-zero"
fi
if grep -q '^plugin update ' "$CASE_D/claude-args.log"; then
    fail "no plugin update should run after the marketplace update failed"
else
    pass "nothing runs after the failed command"
fi
if [[ -s "$CASE_D/stdout" ]]; then
    fail "a failed run should print nothing on stdout, got: $(cat "$CASE_D/stdout")"
else
    pass "a failed run prints nothing on stdout"
fi

section "(d2) commands that succeed but leave a plugin off the pin fail the run"
CASE_D2="$TMP/d2"
make_case "$CASE_D2"
run_case "$CASE_D2"
rc=$?
if [[ "$rc" -eq 1 ]]; then
    pass "the script exits 1"
else
    fail "the script should exit 1 when a plugin is still missing afterwards, got $rc"
fi
if [[ -s "$CASE_D2/stdout" ]]; then
    fail "that run should print nothing on stdout, got: $(cat "$CASE_D2/stdout")"
else
    pass "that run prints nothing on stdout"
fi
if grep -q 'missing:alpha' "$CASE_D2/stderr"; then
    pass "stderr names the missing plugin"
else
    fail "stderr should name the missing plugin, got: $(cat "$CASE_D2/stderr")"
fi

section "(d3) a marketplace the script does not support is refused, before any claude command"
# Each row: what the marketplace is, then its "plugins" array.
GIT_SUBDIR='"source": "git-subdir", "url": "fixture/tools"'
D3_CASES=(
    "entries pinning two commits"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"$PIN\"}}, {\"name\": \"beta\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/beta\", \"sha\": \"$OLD_PIN\"}}]"

    "one entry pinned and one a path"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"$PIN\"}}, {\"name\": \"beta\", \"source\": \"./plugins/beta\"}]"

    "a git-subdir entry with an abbreviated sha"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"${PIN:0:12}\"}}]"

    "a github source at a ref"
    "[{\"name\": \"alpha\", \"source\": {\"source\": \"github\", \"repo\": \"fixture/alpha\", \"ref\": \"main\"}}]"

    "no plugins"
    "[]"
)
for ((i = 0; i < ${#D3_CASES[@]}; i += 2)); do
    what="${D3_CASES[$i]}"
    CASE_D3="$TMP/d3-$i"
    make_case "$CASE_D3" changes
    printf '{"name": "fixture-tools", "owner": {"name": "fixture"}, "plugins": %s}\n' "${D3_CASES[$((i + 1))]}" \
        > "$(cat "$CASE_D3/marketplace-dir")/.claude-plugin/marketplace.json"
    run_case "$CASE_D3"
    rc=$?
    if [[ "$rc" -eq 1 ]]; then
        pass "$what: the script exits 1"
    else
        fail "$what: the script should exit 1, got $rc: $(cat "$CASE_D3/stderr")"
    fi
    check_commands "$CASE_D3" "" "$what: no claude command runs"
    if grep -qF 'refused: entries must be all "./" paths, or all git-subdir sources at one url and one full sha, not [' "$CASE_D3/stderr" \
        && [[ ! -s "$CASE_D3/stdout" ]]; then
        pass "$what: stderr says why, and stdout is empty"
    else
        fail "$what: unexpected stderr: $(cat "$CASE_D3/stderr"); stdout: $(cat "$CASE_D3/stdout")"
    fi
done

section "(d5) a marketplace directory outside any git checkout fails with git's status"
CASE_D5="$TMP/d5"
make_case "$CASE_D5" changes
rm -rf "$CASE_D5/repo/.git"
# GIT_CEILING_DIRECTORIES stops git looking above $TMP, in case TMPDIR is inside
# a checkout.
(cd / && GIT_CEILING_DIRECTORIES="$TMP" CLAUDECODE=1 PATH="$CASE_D5/bin:$PATH" bash "$CASE_D5/install-plugins.sh" "$(cat "$CASE_D5/marketplace-dir")" \
    > "$CASE_D5/stdout" 2> "$CASE_D5/stderr")
rc=$?
if [[ "$rc" -eq 128 ]]; then
    pass "the script exits 128, git's status"
else
    fail "the script should exit 128, got $rc: $(cat "$CASE_D5/stderr")"
fi
check_commands "$CASE_D5" "" "no claude command runs"
if grep -qi 'not a git repository' "$CASE_D5/stderr" && [[ ! -s "$CASE_D5/stdout" ]]; then
    pass "stderr has git's reason, and stdout is empty"
else
    fail "stderr should say it is not a git repository, got: $(cat "$CASE_D5/stderr"); stdout: $(cat "$CASE_D5/stdout")"
fi

section "(d4) without exactly one argument, the script prints its usage and exits 2"
for args in "" "one two"; do
    # shellcheck disable=SC2086 # $args is split on purpose.
    (cd / && bash "$INSTALL_SH" $args > "$TMP/d4-stdout" 2> "$TMP/d4-stderr")
    rc=$?
    if [[ "$rc" -eq 2 && ! -s "$TMP/d4-stdout" ]] && grep -q '^usage: .* <marketplace-dir>$' "$TMP/d4-stderr"; then
        pass "with arguments '$args', usage on stderr and exit 2"
    else
        fail "with arguments '$args': exit $rc, stdout '$(cat "$TMP/d4-stdout")', stderr '$(cat "$TMP/d4-stderr")'"
    fi
done

section "(e) this repository's SessionStart hook runs the script on its own marketplace, then on .claude/ersatz-pinned"
# One command, so the two runs are in sequence: Claude Code runs the hooks
# matching an event in parallel, and both runs rewrite the same plugin settings.
HOOK_COMMAND=$(python3 - "$SETTINGS" << 'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    hooks = json.load(handle)["hooks"]["SessionStart"]
commands = [hook["command"] for group in hooks for hook in group["hooks"]]
if len(commands) == 1:
    print(commands[0])
PY
)
if [[ -n "$HOOK_COMMAND" ]]; then
    pass ".claude/settings.json has one SessionStart command"
else
    fail ".claude/settings.json should have exactly one SessionStart command"
fi
# The command runs from a fixture project whose install-plugins.sh is a stand-in
# that records each argument and exits with the code in the file the argument names.
CASE_E="$TMP/e"
mkdir -p "$CASE_E/.claude/ersatz-pinned"
cat > "$CASE_E/.claude/install-plugins.sh" << EOF
#!/usr/bin/env bash
echo "\$1" >> "$CASE_E/runs"
echo "[install-plugins] stand-in for \$1"
exit "\$(cat "\$1/exit-code")"
EOF
chmod +x "$CASE_E/.claude/install-plugins.sh"
# Runs the hook command with the stand-in exiting $1 for the project and $2 for
# .claude/ersatz-pinned; the rest of the arguments are variables to set.
run_hook_command() {
    : > "$CASE_E/runs"
    printf '%s\n' "$1" > "$CASE_E/exit-code"
    printf '%s\n' "$2" > "$CASE_E/.claude/ersatz-pinned/exit-code"
    shift 2
    (cd / && env -u CLAUDE_CODE_REMOTE CLAUDE_PROJECT_DIR="$CASE_E" "$@" sh -c "$HOOK_COMMAND" \
        > "$CASE_E/stdout" 2> "$CASE_E/stderr")
}
if run_hook_command 0 0 && [[ ! -s "$CASE_E/runs" && ! -s "$CASE_E/stdout" ]]; then
    pass "outside a cloud session, the hook command runs nothing"
else
    fail "outside a cloud session, the hook command should run nothing; stdout: $(cat "$CASE_E/stdout")"
fi
if run_hook_command 0 0 CLAUDE_CODE_REMOTE=true \
        && [[ "$(cat "$CASE_E/runs")" == "$(printf '%s\n%s' "$CASE_E" "$CASE_E/.claude/ersatz-pinned")" ]] \
        && [[ "$(cat "$CASE_E/stdout")" == "$(printf '%s\n%s' "[install-plugins] stand-in for $CASE_E" "[install-plugins] stand-in for $CASE_E/.claude/ersatz-pinned")" ]]; then
    pass "in a cloud session, it runs the script on the project, then on .claude/ersatz-pinned, and passes on both lines"
else
    fail "in a cloud session, it should run the script on the project, then on .claude/ersatz-pinned; runs: $(cat "$CASE_E/runs"); stdout: $(cat "$CASE_E/stdout")"
fi
for failing in first second; do
    if [[ "$failing" == first ]]; then
        codes=(3 0) dir="$CASE_E"
    else
        codes=(0 3) dir="$CASE_E/.claude/ersatz-pinned"
    fi
    if run_hook_command "${codes[@]}" CLAUDE_CODE_REMOTE=true \
            && [[ "$(wc -l < "$CASE_E/runs")" -eq 2 ]] \
            && grep -Fq "[session-start] warning: installing the plugins of $dir failed (exit 3)" "$CASE_E/stdout"; then
        pass "when the $failing run fails, both still run, its failure is reported on stdout, and the command exits 0"
    else
        fail "when the $failing run fails, both should run and its failure be reported on stdout; runs: $(cat "$CASE_E/runs"); stdout: $(cat "$CASE_E/stdout")"
    fi
done

section "(f) outside Claude Code, the line gives no advice for a running session"
CASE_F="$TMP/f"
make_case "$CASE_F" changes
run_case "$CASE_F" ""
check_commands "$CASE_F" "$(sequence "$CASE_F" pinned alpha beta)" "a fresh install runs the full sequence"
check_stdout "$CASE_F" "[install-plugins] fixture-tools marketplace, pinned commit: installed alpha beta." "it names the plugins, and nothing more"

section "(g) a directory marketplace: install, with no update pair"
CASE_G="$TMP/g"
make_case "$CASE_G" changes "[]" "" directory
check_exit "$CASE_G"
check_commands "$CASE_G" "$(sequence "$CASE_G" directory alpha beta)" \
    "list, add the checkout's root as the marketplace, install each, list"
check_stdout "$CASE_G" "[install-plugins] fixture-tools marketplace: installed alpha beta. Ask the user to run /reload-skills, or to restart the session if a plugin moved." \
    "it names the plugins and the marketplace, with no pin"

section "(g2) a directory marketplace: every plugin enabled, whatever its version, is current"
CASE_G2="$TMP/g2"
make_case "$CASE_G2" changes "$(installed_state "$CASE_G2/repo" "$OLD_PIN")" "" directory
check_exit "$CASE_G2"
check_commands "$CASE_G2" "plugin list --json" "only plugin list --json runs"
check_stdout "$CASE_G2" "[install-plugins] fixture-tools marketplace: already installed alpha beta. "* \
    "it reports them as already installed, not moved"

section "(g3) a directory marketplace: one missing beside one enabled is installed, and nothing is moved"
CASE_G3="$TMP/g3"
make_case "$CASE_G3" changes "[$(entry alpha "$OLD_PIN" "$CASE_G3/repo")]" "" directory
check_exit "$CASE_G3"
check_commands "$CASE_G3" "$(sequence "$CASE_G3" directory beta)" "only beta is installed"
check_stdout "$CASE_G3" "[install-plugins] fixture-tools marketplace: installed beta. Ask the user to run /reload-skills, or to restart the session if a plugin moved." \
    "it names beta as installed"

section "(g4) a directory marketplace: a plugin turned off changes nothing"
CASE_G4="$TMP/g4"
make_case "$CASE_G4" changes "[]" "" directory
turn_off "$CASE_G4" alpha
check_exit "$CASE_G4"
check_commands "$CASE_G4" "" "no claude command runs"
check_stdout "$CASE_G4" "[install-plugins] Changed nothing, because "*" turns off alpha. "* "it names alpha as turned off"

section "(h) the root is the checkout that holds the marketplace, given as a relative path"
CASE_H="$TMP/h"
make_case "$CASE_H" changes
(cd "$CASE_H/repo/.claude" && CLAUDECODE=1 PATH="$CASE_H/bin:$PATH" bash "$CASE_H/install-plugins.sh" fixture-tools \
    > "$CASE_H/stdout" 2> "$CASE_H/stderr")
check_commands "$CASE_H" "$(sequence "$CASE_H" pinned alpha beta)" \
    "the marketplace is added by its absolute path"
if python3 -c '
import json, sys
state = json.load(open(sys.argv[1]))
sys.exit(0 if state and all(entry["projectPath"] == sys.argv[2] for entry in state) else 1)
' "$CASE_H/state" "$CASE_H/repo"; then
    pass "the installs are recorded for the checkout's root, not the working directory"
else
    fail "the installs should be recorded for $CASE_H/repo, got state: $(cat "$CASE_H/state")"
fi

section "(h2) CDPATH does not redirect a relative marketplace directory"
CASE_H2="$TMP/h2"
make_case "$CASE_H2" changes
mkdir -p "$CASE_H2/decoy/fixture-tools"
(cd "$CASE_H2/repo/.claude" && CDPATH="$CASE_H2/decoy" CLAUDECODE=1 PATH="$CASE_H2/bin:$PATH" bash "$CASE_H2/install-plugins.sh" fixture-tools \
    > "$CASE_H2/stdout" 2> "$CASE_H2/stderr")
check_commands "$CASE_H2" "$(sequence "$CASE_H2" pinned alpha beta)" \
    "the marketplace in the working directory is added, not the one CDPATH finds"

# Summary
echo ""
echo "test_install_plugins.sh: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]] && exit 0
exit 1
