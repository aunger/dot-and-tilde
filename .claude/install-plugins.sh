#!/usr/bin/env bash
# .claude/install-plugins.sh: install every plugin a Claude Code marketplace lists,
# at local scope, for the git checkout that holds the marketplace, or move them to
# the commit it pins. A consumer's SessionStart hook fetches and runs it: see the
# orchestrate plugin's README, "Installing from a `SessionStart` hook".
#
# Usage: install-plugins.sh <marketplace-dir>
#
# <marketplace-dir> holds .claude-plugin/marketplace.json, one of:
# - a pinned marketplace (a consumer's .claude/<name>): git-subdir entries at one
#   url and one full sha. Plugins missing or at another commit are installed, then
#   moved to the pin with `claude plugin marketplace update` and `plugin update`.
# - a directory marketplace (this repository's root): "./" path entries, loaded in
#   place. Plugins missing are installed; any enabled plugin is current.
# Any other marketplace, empty or mixed, is refused.
#
# The checkout is the git top level of <marketplace-dir>, not this script's
# directory, and the commands run there. When .claude/settings.local.json there
# sets any listed plugin to false, the script changes nothing (installing would
# turn a turned-off dependency back on) and prints the line
#   [install-plugins] Changed nothing, because ... turns off <plugins>. ...
# with a `claude plugin enable` command for each.
#
# Otherwise stdout is one line, which a SessionStart hook passes into the session's
# context, and the claude commands' own output goes to stderr:
#   [install-plugins] <name> marketplace[, pinned commit]: <what>.<advice>
# <what> is "already installed ..." or "installed ...; moved ...". <advice>, what
# to ask the user for, is given only inside Claude Code (CLAUDECODE=1).
#
# Exit status: 0 when every plugin is current or a plugin is turned off; 1 for a
# refused marketplace, a marketplace or settings.local.json that cannot be read,
# or commands that succeed but leave a plugin not current; 2 for a wrong number of
# arguments; otherwise the status of the first command that fails, such as git's
# 128 for a marketplace directory outside a git checkout.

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
if sources and all(isinstance(source, str) and source.startswith("./") for source in sources):
    pin = ""
else:
    pins = {
        (source.get("url"), source.get("sha"))
        if isinstance(source, dict) and source.get("source") == "git-subdir" else None
        for source in sources
    }
    pin = next(iter(pins))[1] if len(pins) == 1 and None not in pins else None
    if not isinstance(pin, str) or not re.fullmatch("[0-9a-f]{40}", pin):
        sys.exit(path + ": refused: entries must be all \"./\" paths, or all git-subdir sources at one url and one full sha, not " + repr(sources))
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

label="$MARKETPLACE marketplace"
[[ -n "$PIN" ]] && label+=", pinned commit"

# Prints the plugins that .claude/settings.local.json sets to false, one per line.
# Claude Code writes that file, so one it cannot parse fails the run.
turned_off_plugins() {
    python3 -c '
import json, sys
marketplace, path = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as handle:
        enabled_plugins = json.load(handle).get("enabledPlugins", {})
except FileNotFoundError:
    enabled_plugins = {}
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

off=$(turned_off_plugins | paste -sd ' ' -)
if [[ -n "$off" ]]; then
    commands=""
    for plugin in $off; do
        commands+="${commands:+; }\`claude plugin enable $plugin@$MARKETPLACE --scope local\`"
    done
    echo "[install-plugins] Changed nothing, because $REPO_ROOT/.claude/settings.local.json turns off $off. Tell the user, who can turn each back on by running, in $REPO_ROOT, $commands; the next session start then installs the plugins."
    exit 0
fi

before=$(claude plugin list --json | plugin_states)
# The plugins to work on, in the marketplace's order: those missing or moved.
pending=$(sed -n 's/^[a-z]*://p' <<< "$before")
added=$(sed -n 's/^missing://p' <<< "$before" | paste -sd ' ' -)
moved=$(sed -n 's/^moved://p' <<< "$before" | paste -sd ' ' -)

if [[ -z "$pending" ]]; then
    what="already installed ${PLUGINS[*]}"
    advice=" If a plugin skill is missing from this session, ask the user to run /reload-skills."
else
    # Re-points the marketplace name here if another checkout added it first.
    claude plugin marketplace add "$MARKETPLACE_DIR" --scope local >&2
    for plugin in $pending; do
        claude plugin install "$plugin@$MARKETPLACE" --scope local >&2
    done
    # Installing leaves an installed plugin where it was; update moves it to the pin.
    if [[ -n "$PIN" ]]; then
        claude plugin marketplace update "$MARKETPLACE" >&2
        for plugin in $pending; do
            claude plugin update "$plugin@$MARKETPLACE" --scope local >&2
        done
    fi
    # Every plugin not current is listed with its "missing:" or "moved:" prefix.
    failed=$(claude plugin list --json | plugin_states | sed -n '/:/p' | paste -sd ' ' -)
    if [[ -n "$failed" ]]; then
        echo "[install-plugins] warning: $label: still not current after installing: $failed" >&2
        exit 1
    fi
    what="${added:+installed $added}${added:+${moved:+; }}${moved:+moved $moved}"
    advice=" Ask the user to run /reload-skills, or to restart the session if a plugin moved."
fi
# The advice is for a running session, which sets CLAUDECODE=1.
[[ "${CLAUDECODE:-}" == "1" ]] || advice=""
echo "[install-plugins] $label: $what.$advice"
