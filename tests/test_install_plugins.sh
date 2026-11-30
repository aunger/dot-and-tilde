#!/usr/bin/env bash
# test_install_plugins.sh: unit tests for .claude/install-plugins.sh, which installs
# the plugins a marketplace lists for the checkout that holds it, and for this
# repository's SessionStart hook's call to it.
#
# Ported from aunger/gallery-button-for-pixel-camera's scripts/test_install_plugins.sh
# (at e180c65) when the script moved here.
#
# The behavioral cases run a copy of the real script from outside the fixture
# checkout, as a consumer's hook runs one fetched into a temporary file, against a
# fixture marketplace inside a git checkout: either a pinned one (git-subdir
# sources, one `sha`) or a directory one (path sources, no `sha`). A stub `claude`
# first on PATH records every invocation and answers `claude plugin list --json`
# from a state file. They check the commands the script runs and their order, the
# early exits, its one line of stdout, and its failure handling, without the
# network or a real Claude Code configuration.
#
# The wiring case reads .claude/settings.json.
#
# Always exits 0 on success, non-zero on failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_SH="$REPO_ROOT/.claude/install-plugins.sh"
SETTINGS="$REPO_ROOT/.claude/settings.json"

PASS=0
FAIL=0
pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }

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

# Runs the case's copy of the script, which is outside the checkout, from / (it
# must not depend on the working directory or on where the script is), with the
# marketplace directory as its argument and the stub first on PATH. Stdout and
# stderr go to separate files. CLAUDECODE=1 is what Claude Code sets in its Bash
# tool and its hooks, so the run is the one a session's hook or Bash tool makes,
# wherever this test itself runs.
run_case() {
    local case_dir="$1"
    (cd / && CLAUDECODE=1 PATH="$case_dir/bin:$PATH" bash "$case_dir/install-plugins.sh" "$(cat "$case_dir/marketplace-dir")" \
        > "$case_dir/stdout" 2> "$case_dir/stderr")
}

# The same as from a cloud environment's Setup script before Claude Code launches,
# or from a terminal: no CLAUDECODE, so no advice addressed to a running session.
run_case_outside() {
    local case_dir="$1"
    (cd / && env -u CLAUDECODE PATH="$case_dir/bin:$PATH" bash "$case_dir/install-plugins.sh" "$(cat "$case_dir/marketplace-dir")" \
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

echo "=== (a) installs, then updates, every plugin a pinned marketplace lists ==="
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

echo ""
echo "=== (b) stdout is one line asking for /reload-skills after an install ==="
if [[ "$(wc -l < "$CASE_A/stdout")" -eq 1 ]]; then
    pass "stdout is one line"
else
    fail "stdout should be one line, got:
$(cat "$CASE_A/stdout")"
fi
check_stdout "$CASE_A" "[install-plugins] Installed alpha beta at the commit the fixture-tools marketplace pins. They load "*"ask the user to run /reload-skills." \
    "it names the plugins and asks for /reload-skills"
if grep -q 'stub claude output: plugin install alpha' "$CASE_A/stderr"; then
    pass "the claude commands' own output goes to stderr"
else
    fail "the claude commands' output should go to stderr"
fi

echo ""
echo "=== (c) plugins already at the pin: one list, nothing else ==="
CASE_C="$TMP/c"
make_case "$CASE_C" "" "$(installed_state "$CASE_C/repo" "$PIN")"
check_exit "$CASE_C"
check_commands "$CASE_C" "plugin list --json" "only plugin list --json runs"
check_stdout "$CASE_C" "[install-plugins] Already installed at the commit the fixture-tools marketplace pins: alpha beta. If /orchestrate or another plugin skill is missing from this session, ask the user to run /reload-skills." \
    "it reports that the plugins were already installed"

echo ""
echo "=== (c2) another checkout's install at the pin does not count ==="
CASE_C2="$TMP/c2"
make_case "$CASE_C2" changes "$(installed_state "$TMP/elsewhere" "$PIN")"
run_case "$CASE_C2"
check_commands "$CASE_C2" "$(sequence "$CASE_C2" pinned alpha beta)" "the full sequence runs"

echo ""
echo "=== (c3) plugins at an earlier pin are moved, and stdout asks for a restart ==="
CASE_C3="$TMP/c3"
make_case "$CASE_C3" changes "$(installed_state "$CASE_C3/repo" "$OLD_PIN")"
check_exit "$CASE_C3"
check_commands "$CASE_C3" "$(sequence "$CASE_C3" pinned alpha beta)" "the full sequence runs"
check_stdout "$CASE_C3" "[install-plugins] Moved alpha beta to the commit the fixture-tools marketplace pins. "*"until Claude Code restarts"* \
    "it says the moved plugins take effect after a restart"
check_stdout "$CASE_C3" "*/orchestrate or another plugin skill is missing*" \
    "its /reload-skills advice covers any missing skill, not only /orchestrate"
if [[ "$(cat "$CASE_C3/stdout")" != *" and installed "* ]]; then
    pass "it names no plugin as installed when every plugin was moved"
else
    fail "a run that only moved plugins should report nothing else: $(cat "$CASE_C3/stdout")"
fi

echo ""
echo "=== (c4) a plugin newly listed beside one at an earlier pin is reported as installed ==="
CASE_C4="$TMP/c4"
make_case "$CASE_C4" changes "[$(entry alpha "$OLD_PIN" "$CASE_C4/repo")]"
check_exit "$CASE_C4"
check_commands "$CASE_C4" "$(sequence "$CASE_C4" pinned alpha beta)" "the full sequence runs"
check_stdout "$CASE_C4" "[install-plugins] Moved alpha to the commit the fixture-tools marketplace pins and installed beta there. "*"until Claude Code restarts"* \
    "it names alpha as moved and beta as installed"

echo ""
echo "=== (c5) one plugin newly listed beside one at the pin: stdout names it alone, singular ==="
CASE_C5="$TMP/c5"
make_case "$CASE_C5" changes "[$(entry alpha "$PIN" "$CASE_C5/repo")]"
run_case "$CASE_C5"
check_commands "$CASE_C5" "$(sequence "$CASE_C5" pinned beta)" "only beta is installed and updated, not alpha at the pin"
check_stdout "$CASE_C5" "[install-plugins] Installed beta at the commit the fixture-tools marketplace pins. It loads in this session only after /reload-skills: ask the user to run /reload-skills." \
    "it names only beta as installed, and says it loads after /reload-skills"

echo ""
echo "=== (c6) a plugin turned off: no claude command runs, and stdout names it with the command to turn it on ==="
CASE_C6="$TMP/c6"
make_case "$CASE_C6" changes "[$(entry alpha "$PIN" "$CASE_C6/repo"), $(entry beta "$PIN" "$CASE_C6/repo" false)]"
turn_off "$CASE_C6" beta
check_exit "$CASE_C6"
check_commands "$CASE_C6" "" "no claude command runs"
check_stdout "$CASE_C6" "[install-plugins] Changed nothing, because $CASE_C6/repo/.claude/settings.local.json turns off beta. Tell the user, who can turn each back on by running, in $CASE_C6/repo, \`claude plugin enable beta@fixture-tools --scope local\`; the next run of this script then installs the plugins." \
    "it names beta and the command that turns it on"
if [[ "$(wc -l < "$CASE_C6/stdout")" -eq 1 ]]; then
    pass "stdout is one line"
else
    fail "stdout should be one line, got: $(cat "$CASE_C6/stdout")"
fi

echo ""
echo "=== (c7) a plugin turned off: one that is missing beside it is not installed either ==="
CASE_C7="$TMP/c7"
make_case "$CASE_C7" changes "[$(entry beta "$OLD_PIN" "$CASE_C7/repo" false)]"
turn_off "$CASE_C7" beta
check_exit "$CASE_C7"
check_commands "$CASE_C7" "" "no claude command runs"
check_stdout "$CASE_C7" "[install-plugins] Changed nothing, because "*" turns off beta. "* \
    "it names only beta as turned off"

echo ""
echo "=== (c8) an install whose settings entry is gone counts as missing, not turned off ==="
CASE_C8="$TMP/c8"
make_case "$CASE_C8" changes "[$(entry alpha "$PIN" "$CASE_C8/repo"), $(entry beta "$PIN" "$CASE_C8/repo" false)]"
run_case "$CASE_C8"
check_commands "$CASE_C8" "$(sequence "$CASE_C8" pinned beta)" "beta is installed again"
check_stdout "$CASE_C8" "[install-plugins] Installed beta at the commit the fixture-tools marketplace pins. It loads"* \
    "it reports beta as installed"
if [[ "$(cat "$CASE_C8/stdout")" != *"Warning"* ]]; then
    pass "with no warning"
else
    fail "unexpected warning: $(cat "$CASE_C8/stdout")"
fi

echo ""
echo "=== (c9) every plugin turned off: the line names both, with a command for each ==="
CASE_C9="$TMP/c9"
make_case "$CASE_C9" changes "[$(entry alpha "$PIN" "$CASE_C9/repo" false), $(entry beta "$OLD_PIN" "$CASE_C9/repo" false)]"
turn_off "$CASE_C9" alpha beta
run_case "$CASE_C9"
check_commands "$CASE_C9" "" "no claude command runs, even for beta at an earlier pin"
check_stdout "$CASE_C9" "[install-plugins] Changed nothing, because $CASE_C9/repo/.claude/settings.local.json turns off alpha beta. Tell the user, who can turn each back on by running, in $CASE_C9/repo, \`claude plugin enable alpha@fixture-tools --scope local\`; \`claude plugin enable beta@fixture-tools --scope local\`; the next run of this script then installs the plugins." \
    "it names both, with a command for each"

echo ""
echo "=== (c10) a plugin set to false with no install for this checkout counts as turned off ==="
# A moved checkout: settings.local.json moved with it, and the list still records
# beta's install under the old path.
CASE_C10="$TMP/c10"
make_case "$CASE_C10" changes "[$(entry alpha "$PIN" "$CASE_C10/repo"), $(entry beta "$PIN" "$CASE_C10/old-path" false)]"
turn_off "$CASE_C10" beta
check_exit "$CASE_C10"
check_commands "$CASE_C10" "" "beta is not installed again"
check_stdout "$CASE_C10" "[install-plugins] Changed nothing, because "*" turns off beta. "* "it names beta as turned off"

echo ""
echo "=== (c10b) false for a plugin the marketplace does not list, or from another marketplace, does not count ==="
CASE_C10B="$TMP/c10b"
make_case "$CASE_C10B" changes
printf '{"enabledPlugins": {"gamma@fixture-tools": false, "alpha@other-tools": false}}\n' > "$CASE_C10B/repo/.claude/settings.local.json"
check_exit "$CASE_C10B"
check_commands "$CASE_C10B" "$(sequence "$CASE_C10B" pinned alpha beta)" "the full sequence runs"

echo ""
echo "=== (c13) a settings file whose enabledPlugins is not an object is ignored, and stdout says so once ==="
C13_SHAPES=('{"enabledPlugins": null}' '[]' '{"enabledPlugins": ["beta@fixture-tools"]}' 'not json')
C13_REASONS=("its enabledPlugins is not a JSON object" "it is not a JSON object" "its enabledPlugins is not a JSON object" "it is not valid JSON")
for i in "${!C13_SHAPES[@]}"; do
    shape="${C13_SHAPES[$i]}"
    CASE_C13="$TMP/c13-$i"
    # beta is listed but not enabled, the state in which a false would count.
    make_case "$CASE_C13" changes "[$(entry alpha "$PIN" "$CASE_C13/repo"), $(entry beta "$PIN" "$CASE_C13/repo" false)]"
    printf '%s\n' "$shape" > "$CASE_C13/repo/.claude/settings.local.json"
    if run_case "$CASE_C13"; then
        pass "$shape: the script exits 0"
    else
        fail "$shape: the script should exit 0: $(cat "$CASE_C13/stderr")"
    fi
    if [[ "$(cat "$CASE_C13/stdout")" == "[install-plugins] Installed beta at the commit "* ]]; then
        pass "$shape: the missing plugin is installed"
    else
        fail "$shape: unexpected stdout: $(cat "$CASE_C13/stdout")"
    fi
    if [[ "$(grep -oF "Warning: ignored $CASE_C13/repo/.claude/settings.local.json because ${C13_REASONS[$i]}," "$CASE_C13/stdout" | wc -l)" -eq 1 ]]; then
        pass "$shape: stdout warns once that the file was ignored, and why"
    else
        fail "$shape: expected one warning on stdout: $(cat "$CASE_C13/stdout")"
    fi
done

echo ""
echo "=== (c15) an ignored settings file is reported when nothing needs installing too ==="
CASE_C15="$TMP/c15"
make_case "$CASE_C15" changes "$(installed_state "$CASE_C15/repo" "$PIN")"
printf '{"enabledPlugins": {"alpha@fixture-tools": true,}}\n' > "$CASE_C15/repo/.claude/settings.local.json"
run_case "$CASE_C15"
check_commands "$CASE_C15" "plugin list --json" "only plugin list --json runs"
check_stdout "$CASE_C15" "[install-plugins] Already installed at the commit "*"Warning: ignored $CASE_C15/repo/.claude/settings.local.json because it is not valid JSON,"* \
    "stdout warns that the file was ignored"

echo ""
echo "=== (d) a failing command stops the script with a non-zero exit ==="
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

echo ""
echo "=== (d2) commands that succeed but leave a plugin off the pin fail the run ==="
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

echo ""
echo "=== (d3) a marketplace the script does not support is refused, before any claude command ==="
# Each row: what the marketplace is, its "plugins" array, and what stderr must say.
GIT_SUBDIR='"source": "git-subdir", "url": "fixture/tools"'
D3_CASES=(
    "entries pinning two commits"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"$PIN\"}}, {\"name\": \"beta\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/beta\", \"sha\": \"$OLD_PIN\"}}]"
    "must all name one url and one sha"

    "entries naming two urls"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"$PIN\"}}, {\"name\": \"beta\", \"source\": {\"source\": \"git-subdir\", \"url\": \"fork/tools\", \"path\": \"plugins/beta\", \"sha\": \"$PIN\"}}]"
    "must all name one url and one sha"

    "one entry pinned and one a path"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"$PIN\"}}, {\"name\": \"beta\", \"source\": \"./plugins/beta\"}]"
    "every entry must be a relative path"

    "one entry pinned and one git-subdir with no sha"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"$PIN\"}}, {\"name\": \"beta\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/beta\"}}]"
    "must all name one url and one sha"

    "git-subdir entries with no sha"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\"}}, {\"name\": \"beta\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/beta\"}}]"
    "must pin a full 40-character commit sha, not None"

    "git-subdir entries with an abbreviated sha"
    "[{\"name\": \"alpha\", \"source\": {$GIT_SUBDIR, \"path\": \"plugins/alpha\", \"sha\": \"${PIN:0:12}\"}}]"
    "must pin a full 40-character commit sha"

    "a github source at a ref"
    "[{\"name\": \"alpha\", \"source\": {\"source\": \"github\", \"repo\": \"fixture/alpha\", \"ref\": \"main\"}}]"
    "every entry must be a relative path"

    "no plugins"
    "[]"
    "it lists no plugins"
)
for ((i = 0; i < ${#D3_CASES[@]}; i += 3)); do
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
    if grep -qF "refused: " "$CASE_D3/stderr" && grep -qF "${D3_CASES[$((i + 2))]}" "$CASE_D3/stderr" && [[ ! -s "$CASE_D3/stdout" ]]; then
        pass "$what: stderr says why, and stdout is empty"
    else
        fail "$what: stderr should say '${D3_CASES[$((i + 2))]}', got: $(cat "$CASE_D3/stderr"); stdout: $(cat "$CASE_D3/stdout")"
    fi
done

echo ""
echo "=== (d5) a marketplace directory outside any git checkout fails with git's status ==="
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

echo ""
echo "=== (d4) without exactly one argument, the script prints its usage and exits 2 ==="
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

echo ""
echo "=== (e) this repository's SessionStart hook runs the script on its own marketplace ==="
if python3 - "$SETTINGS" << 'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    hooks = json.load(handle)["hooks"]["SessionStart"]
commands = [hook["command"] for group in hooks for hook in group["hooks"]]
expected = (
    'if [ "${CLAUDE_CODE_REMOTE:-}" = true ]; then '
    '"$CLAUDE_PROJECT_DIR/.claude/install-plugins.sh" "$CLAUDE_PROJECT_DIR"; fi'
)
sys.exit(0 if commands == [expected] else 1)
PY
then
    pass "the hook runs .claude/install-plugins.sh \"\$CLAUDE_PROJECT_DIR\" in cloud sessions"
else
    fail "the SessionStart hook in .claude/settings.json should run .claude/install-plugins.sh \"\$CLAUDE_PROJECT_DIR\" under the CLAUDE_CODE_REMOTE guard"
fi

echo ""
echo "=== (f) outside Claude Code, stdout says the plugins load at its next start ==="
CASE_F="$TMP/f"
make_case "$CASE_F" changes
run_case_outside "$CASE_F"
check_commands "$CASE_F" "$(sequence "$CASE_F" pinned alpha beta)" "a fresh install runs the full sequence"
check_stdout "$CASE_F" "[install-plugins] Installed alpha beta at the commit the fixture-tools marketplace pins. Claude Code loads them when it next starts in $CASE_F/repo." \
    "after an install, it says Claude Code loads them at its next start in the checkout"
CASE_F2="$TMP/f2"
make_case "$CASE_F2" changes "$(installed_state "$CASE_F2/repo" "$OLD_PIN")"
run_case_outside "$CASE_F2"
check_stdout "$CASE_F2" "[install-plugins] Moved alpha beta to the commit the fixture-tools marketplace pins. Claude Code loads them when it next starts in $CASE_F2/repo. A session already running there keeps the earlier version until it restarts." \
    "after a move, it says the same, and that a running session keeps the earlier version"
CASE_F3="$TMP/f3"
make_case "$CASE_F3" "" "$(installed_state "$CASE_F3/repo" "$PIN")"
run_case_outside "$CASE_F3"
check_stdout "$CASE_F3" "[install-plugins] Already installed at the commit the fixture-tools marketplace pins: alpha beta." \
    "with nothing to do, it lists the plugins without session advice"
addressed=""
for case_dir in "$CASE_F" "$CASE_F2" "$CASE_F3"; do
    stdout="$(cat "$case_dir/stdout")"
    if [[ "$stdout" == *"/reload-skills"* || "$stdout" == *"ask the user"* ]]; then
        addressed+="$stdout"$'\n'
    fi
done
if [[ -z "$addressed" ]]; then
    pass "none of the three asks for /reload-skills or addresses the user"
else
    fail "outside Claude Code, stdout should not ask for /reload-skills or address the user:
$addressed"
fi

echo ""
echo "=== (g) a directory marketplace: install, with no update pair ==="
CASE_G="$TMP/g"
make_case "$CASE_G" changes "[]" "" directory
check_exit "$CASE_G"
check_commands "$CASE_G" "$(sequence "$CASE_G" directory alpha beta)" \
    "list, add the checkout's root as the marketplace, install each, list"
check_stdout "$CASE_G" "[install-plugins] Installed alpha beta from the fixture-tools marketplace. They load in this session only after /reload-skills: ask the user to run /reload-skills." \
    "it names the plugins and the marketplace, with no pin"

echo ""
echo "=== (g2) a directory marketplace: every plugin enabled, whatever its version, is current ==="
CASE_G2="$TMP/g2"
make_case "$CASE_G2" changes "$(installed_state "$CASE_G2/repo" "$OLD_PIN")" "" directory
check_exit "$CASE_G2"
check_commands "$CASE_G2" "plugin list --json" "only plugin list --json runs"
check_stdout "$CASE_G2" "[install-plugins] Already installed from the fixture-tools marketplace: alpha beta. "* \
    "it reports them as already installed, not moved"

echo ""
echo "=== (g3) a directory marketplace: one missing beside one enabled is installed, and nothing is moved ==="
CASE_G3="$TMP/g3"
make_case "$CASE_G3" changes "[$(entry alpha "$OLD_PIN" "$CASE_G3/repo")]" "" directory
check_exit "$CASE_G3"
check_commands "$CASE_G3" "$(sequence "$CASE_G3" directory beta)" "only beta is installed"
check_stdout "$CASE_G3" "[install-plugins] Installed beta from the fixture-tools marketplace. It loads in this session only after /reload-skills: ask the user to run /reload-skills." \
    "it names beta as installed"

echo ""
echo "=== (g4) a directory marketplace: a plugin turned off changes nothing ==="
CASE_G4="$TMP/g4"
make_case "$CASE_G4" changes "[]" "" directory
turn_off "$CASE_G4" alpha
check_exit "$CASE_G4"
check_commands "$CASE_G4" "" "no claude command runs"
check_stdout "$CASE_G4" "[install-plugins] Changed nothing, because "*" turns off alpha. "* "it names alpha as turned off"

echo ""
echo "=== (h) the root is the checkout that holds the marketplace, given as a relative path ==="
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

echo ""
echo "=== (h2) CDPATH does not redirect a relative marketplace directory ==="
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
