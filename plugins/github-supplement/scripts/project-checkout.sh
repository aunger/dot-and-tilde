# shellcheck shell=bash
# github-supplement: project_checkout, for the hooks that run git in the
# session's own checkout.  They source this file; it is not a hook itself.

# project_checkout: read a hook's input on stdin, and print the first of the
# project directory Claude Code exports to hooks, the input's cwd, and $PWD that
# is inside a git work tree.  The project directory comes first because the cwd
# can be in another repository (a submodule, or a checkout the session cd'd
# into), and a worktree shares its refs with the project's checkout, so using the
# project's checkout loses nothing.  "Inside a work tree" means rev-parse printed
# "true": in a .git directory or a bare repository it prints "false" and still
# exits 0.  The script's own path is no guide, because it lives in the plugin,
# not in the project.
project_checkout() {
    local input cwd candidate
    input="$(cat)"
    cwd="$(jq -r '.cwd // empty' <<< "$input" 2> /dev/null)"
    for candidate in "${CLAUDE_PROJECT_DIR:-}" "$cwd" "$PWD"; do
        [[ -n "$candidate" ]] || continue
        if [[ "$(git -C "$candidate" rev-parse --is-inside-work-tree 2> /dev/null)" == "true" ]]; then
            printf '%s\n' "$candidate"
            return
        fi
    done
    # With no work tree among them, print the first anyway, so the hook's git
    # command fails and the hook warns rather than staying silent.
    printf '%s\n' "${CLAUDE_PROJECT_DIR:-${cwd:-$PWD}}"
}
