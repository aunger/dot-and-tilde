#!/usr/bin/env bash
# .claude/install-plugins.sh: install every plugin a Claude Code marketplace lists,
# at local scope, for the checkout that holds the marketplace, or move them to the
# commit it pins.
#
# Usage: install-plugins.sh <marketplace-dir>
#
# <marketplace-dir> holds .claude-plugin/marketplace.json. It is one of:
#
# - A consumer's pinned marketplace, such as .claude/gb4pc-tools in
#   aunger/gallery-button-for-pixel-camera: every entry is a git-subdir source in
#   aunger/dot-and-tilde, and all of them pin the same `sha`. Claude Code fetches
#   each pinned folder itself and caches it.
# - This repository's own directory marketplace, whose directory is the repository
#   root: the entries are paths, with no `sha`, and each plugin loads in place from
#   the checkout, so an edit under plugins/ takes effect at the next session start
#   or /reload-plugins.
#
# Any other marketplace is refused: one that lists no plugins, mixes the two
# kinds, has a git-subdir entry with no full 40-character `sha`, has git-subdir
# entries that name more than one `url` or `sha`, or has any other kind of source
# (such as a github source at a ref), which the script could not move to a pin.
#
# The repository root is the top level of the git work tree that holds
# <marketplace-dir>, not the directory of this script: a consumer's SessionStart
# hook fetches this script at the commit its marketplace pins and runs it with
# `bash -c`, from no file in the checkout (the orchestrate plugin's README,
# "Installing from a `SessionStart` hook").
# The script runs its commands from that root, so that is the project they are
# recorded for wherever it is started from.
#
# The marketplace and the installs are at local scope: Claude Code records them in
# the root's .claude/settings.local.json (gitignored), so the plugins and their
# hooks are enabled in that checkout only, not in the user's other projects.
#
# `claude plugin marketplace add` comes first and names this checkout's copy of the
# marketplace. Claude Code keeps one source per marketplace name for the whole user,
# and the add re-points it here when another checkout (a second clone, a worktree, a
# moved repository) added it first; `plugin install --marketplace <path>` would
# instead refuse a name that is already added from a different path.
#
# With a pin, installing a plugin that is already installed and enabled does
# nothing, whatever the pin now says, so after the installs the script runs the
# update pair: `claude plugin marketplace update` re-reads the marketplace, and
# `claude plugin update` moves the one plugin it names to the new pin. A dependency
# is not updated with its dependent, so every plugin is named, github-supplement
# included. Without a pin there is nothing to move, so the pair is skipped and an
# enabled plugin counts as current.
#
# If .claude/settings.local.json turns off any plugin the marketplace lists (sets
# it to false), the script changes nothing and says so: `claude plugin install`
# turns a plugin's turned-off dependencies back on, and orchestrate depends on
# github-supplement. Its one line names the plugins and the `claude plugin enable`
# command for each. The state can outlast a session through a cloud environment's
# cache, and while it holds, a new pin does not reach this checkout. Only that file
# is read: a plugin turned off in another settings file counts as missing and is
# installed. A file that is not valid JSON, or whose enabledPlugins is not a JSON
# object, is ignored, and the output says so.
#
# All of the installing is skipped when one `claude plugin list --json` already
# shows every plugin enabled for this checkout, at the pinned commit when there is
# one (its version starts with the pin's first 12 hex digits). That is the usual
# case: a SessionStart hook runs this on every SessionStart, including resume,
# /clear and compaction. An install whose entry in settings.local.json is gone
# (after a re-clone or `git clean -fdx`) lists as not enabled, so it is installed
# again.
#
# A cloud session with more than one repository attached has their parent
# directory as its project, so the plugins this installs for one checkout do not
# load there. A cloud environment's Setup script can also run it before Claude Code
# launches, which then loads the plugins at startup (aunger/dot-and-tilde#1). A
# plugin installed while Claude Code is running loads only after the user runs
# /reload-skills; one that `plugin update` moved to a new pin takes effect only
# after Claude Code restarts, as that command itself says.
#
# Output: the claude commands' own output goes to stderr. Stdout is one line, which
# a SessionStart hook passes into the session's context: whether the run changed
# anything, and so what to ask the user for. That advice is for a running session,
# so the line gives it only inside Claude Code, which sets CLAUDECODE=1 in its Bash
# tool and its hooks. Run anywhere else, such as from a cloud environment's Setup
# script or from a terminal, the line says instead that Claude Code loads the
# plugins when it next starts in the checkout.
#
# Exit status: 0 when every plugin is current or the run changed nothing because
# one is turned off; 1 for a marketplace that is refused (see above) or cannot be
# read, or when the commands succeed but a plugin is still not current; 2 for a
# wrong number of arguments; otherwise the status of the first command that fails,
# such as git's 128 for a marketplace directory outside a git checkout.

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: $0 <marketplace-dir>" >&2
    exit 2
fi
# CDPATH would send a relative <marketplace-dir> elsewhere, and cd prints the
# directory it finds there.
MARKETPLACE_DIR="$(CDPATH= cd -- "$1" && pwd -P)"
REPO_ROOT="$(git -C "$MARKETPLACE_DIR" rev-parse --show-toplevel)"
cd "$REPO_ROOT"

# The marketplace's name, its pin (empty for a directory marketplace), then one
# plugin name per line. Exits 1 with the reason on stderr for a marketplace it
# refuses.
config=$(python3 -c '
import json, re, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
    marketplace = json.load(handle)
plugins = marketplace.get("plugins") or []
sources = [plugin.get("source") for plugin in plugins]
if not plugins:
    sys.exit(path + ": refused: it lists no plugins")
if all(isinstance(source, str) and source.startswith("./") for source in sources):
    pin = ""
elif all(isinstance(source, dict) and source.get("source") == "git-subdir" for source in sources):
    pairs = {(source.get("url"), source.get("sha")) for source in sources}
    if len(pairs) > 1:
        sys.exit(path + ": refused: the git-subdir entries must all name one url and one sha, not " + repr(sorted(pairs, key=repr)))
    [(url, pin)] = pairs
    if not isinstance(pin, str) or not re.fullmatch("[0-9a-f]{40}", pin):
        sys.exit(path + ": refused: the git-subdir entries must pin a full 40-character commit sha, not " + repr(pin))
else:
    sys.exit(path + ": refused: every entry must be a relative path (\"./...\", a directory marketplace) or every entry a git-subdir source with a sha (a pinned one), not " + repr(sources))
print(marketplace["name"])
print(pin)
for plugin in plugins:
    print(plugin["name"])
' "$MARKETPLACE_DIR/.claude-plugin/marketplace.json")
MARKETPLACE=$(sed -n 1p <<< "$config")
PIN=$(sed -n 2p <<< "$config")
# A while-read loop rather than mapfile, which bash 3.2 (macOS's /bin/bash) lacks.
PLUGINS=()
while IFS= read -r name; do
    PLUGINS+=("$name")
done < <(sed 1,2d <<< "$config")

if [[ -n "$PIN" ]]; then
    where="at the commit the $MARKETPLACE marketplace pins"
else
    where="from the $MARKETPLACE marketplace"
fi

# Prints the plugins that .claude/settings.local.json sets to false, one per line.
# When the file is not valid JSON, or its enabledPlugins is not a JSON object, the
# file is ignored, so none is printed, and the first line is "settings:ignored:"
# and why.
turned_off_plugins() {
    python3 -c '
import json, sys
marketplace, path = sys.argv[1], sys.argv[2]
ignored = ""
try:
    with open(path, encoding="utf-8") as handle:
        settings = json.load(handle)
except OSError:
    settings = {}
except ValueError:
    settings, ignored = {}, "it is not valid JSON"
if not isinstance(settings, dict):
    settings, ignored = {}, "it is not a JSON object"
enabled_plugins = settings.get("enabledPlugins", {})
if not isinstance(enabled_plugins, dict):
    enabled_plugins, ignored = {}, "its enabledPlugins is not a JSON object"
if ignored:
    print("settings:ignored:" + ignored)
for name in sys.argv[3:]:
    if enabled_plugins.get(name + "@" + marketplace) is False:
        print(name)
' "$MARKETPLACE" "$REPO_ROOT/.claude/settings.local.json" "${PLUGINS[@]}"
}

# Reads `claude plugin list --json` on stdin. Prints the plugins (one per line)
# that are current: installed and enabled for this checkout, at the pin when there
# is one. Each that is not has "moved:" before it when it is enabled at another
# version, and "missing:" otherwise. Only local-scope entries recorded for this
# repository root count: the list also shows other checkouts' installs, and marks
# them enabled when this checkout's settings enable the same plugin id.
plugin_states() {
    python3 -c '
import json, os, sys
marketplace, pin, root = sys.argv[1], sys.argv[2][:12], os.path.realpath(sys.argv[3])
listed = json.load(sys.stdin)
for name in sys.argv[4:]:
    versions = [
        str(entry.get("version", ""))
        for entry in listed
        if entry.get("id") == name + "@" + marketplace
        and entry.get("scope") == "local"
        and entry.get("enabled")
        and os.path.realpath(str(entry.get("projectPath", ""))) == root
    ]
    # With no pin, "" starts every version, so any enabled install is current.
    if any(version.startswith(pin) for version in versions):
        print(name)
    elif versions:
        print("moved:" + name)
    else:
        print("missing:" + name)
' "$MARKETPLACE" "$PIN" "$REPO_ROOT" "${PLUGINS[@]}"
}

settings=$(turned_off_plugins)

# Appended to the one line of output when the settings file was ignored, since a
# plugin turned off there may then have been installed and turned on.
settings_warning=""
ignored_because=$(sed -n 's/^settings:ignored://p' <<< "$settings")
if [[ -n "$ignored_because" ]]; then
    settings_warning=" Warning: ignored $REPO_ROOT/.claude/settings.local.json because $ignored_because, so no plugin counted as turned off; one the user turned off there may have been installed and turned on. Tell the user."
fi

off=$(grep -v '^settings:' <<< "$settings" | paste -sd ' ' - || true)
if [[ -n "$off" ]]; then
    commands=""
    for plugin in $off; do
        commands+="${commands:+; }\`claude plugin enable $plugin@$MARKETPLACE --scope local\`"
    done
    echo "[install-plugins] Changed nothing, because $REPO_ROOT/.claude/settings.local.json turns off $off. Tell the user, who can turn each back on by running, in $REPO_ROOT, $commands; the next session start then installs the plugins."
    exit 0
fi

# Whether a running Claude Code session reads stdout: see "Output" above.
in_session=false
[[ "${CLAUDECODE:-}" == "1" ]] && in_session=true
next_start="Claude Code loads them when it next starts in $REPO_ROOT."

before=$(claude plugin list --json | plugin_states)

# The plugins to work on: those missing or at another version.
PENDING=()
while IFS= read -r line; do
    case "$line" in
        missing:* | moved:*) PENDING+=("${line#*:}") ;;
    esac
done <<< "$before"

if [[ ${#PENDING[@]} -eq 0 ]]; then
    if $in_session; then
        advice=" If /orchestrate or another plugin skill is missing from this session, ask the user to run /reload-skills."
    else
        advice=""
    fi
    echo "[install-plugins] Already installed $where: ${PLUGINS[*]}.$advice$settings_warning"
    exit 0
fi

claude plugin marketplace add "$MARKETPLACE_DIR" --scope local >&2
for plugin in "${PENDING[@]}"; do
    claude plugin install "$plugin@$MARKETPLACE" --scope local >&2
done
if [[ -n "$PIN" ]]; then
    claude plugin marketplace update "$MARKETPLACE" >&2
    for plugin in "${PENDING[@]}"; do
        claude plugin update "$plugin@$MARKETPLACE" --scope local >&2
    done
fi

after=$(claude plugin list --json | plugin_states)
failed=""
for plugin in "${PENDING[@]}"; do
    grep -Fqx "$plugin" <<< "$after" || failed+="$(grep -E "(^|:)$plugin\$" <<< "$after") "
done
if [[ -n "$failed" ]]; then
    echo "[install-plugins] warning: after installing, these are still not current $where: $failed" >&2
    exit 1
fi

# Name what changed: plugins at another version were moved, and plugins with no
# install for this checkout (a plugin newly listed, say) were installed.
moved=$(sed -n 's/^moved://p' <<< "$before" | paste -sd ' ' -)
added=$(sed -n 's/^missing://p' <<< "$before" | paste -sd ' ' -)
if [[ -n "$moved" ]]; then
    changed="Moved $moved to the commit the $MARKETPLACE marketplace pins"
    if [[ -n "$added" ]]; then
        changed+=" and installed $added there"
    fi
    if $in_session; then
        echo "[install-plugins] $changed. A plugin that was already loaded keeps its earlier version until Claude Code restarts: ask the user to restart the session, or to run /reload-skills if /orchestrate or another plugin skill is missing.$settings_warning"
    else
        echo "[install-plugins] $changed. $next_start A session already running there keeps the earlier version until it restarts.$settings_warning"
    fi
elif $in_session; then
    if [[ $(wc -w <<< "$added") -gt 1 ]]; then
        they="They load"
    else
        they="It loads"
    fi
    echo "[install-plugins] Installed $added $where. $they in this session only after /reload-skills: ask the user to run /reload-skills.$settings_warning"
else
    echo "[install-plugins] Installed $added $where. $next_start$settings_warning"
fi
