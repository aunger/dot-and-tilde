#!/usr/bin/env bash
# delete_gh_comment.sh: delete a single GitHub issue/PR comment via the REST API.
#
# Background: cleaning up auto-filed test-failure comments (e.g. the throwaway
# CI-artifact-verification comments left on issues #657, #656, #581, #571,
# #241, and #233 by PR #654) has no dedicated GitHub MCP tool, and no `gh` CLI
# is available in some environments this repo's agents run in. This script
# fills that gap with a plain REST call.
#
# Deletes ISSUE comments (the /issues/comments/{id} endpoint), which also
# covers PR conversation comments (PRs are issues under the hood). It does
# NOT delete PR review comments (inline diff comments); those live under
# /pulls/comments/{id} instead.
#
# Usage:
#   delete_gh_comment.sh <owner> <repo> <comment_id>
#
# Example (bin/ is on the Bash tool's PATH, so the script runs by bare name):
#   delete_gh_comment.sh aunger gallery-button-for-pixel-camera 4940940270
#
# Environment variables:
#   GITHUB_TOKEN   Token with permission to delete the comment (repo scope,
#                  and either you authored the comment or you have
#                  write/admin access to the repo).
#                  Required outside a Claude Code cloud session. In one
#                  (CLAUDE_CODE_REMOTE is "true" and HTTPS_PROXY or
#                  https_proxy is set) it is optional: the session's proxy
#                  supplies the credential, and without a token no
#                  Authorization header is sent.

set -euo pipefail

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  grep '^#' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi

if [[ $# -ne 3 ]]; then
  echo "Usage: $0 <owner> <repo> <comment_id>" >&2
  exit 1
fi

OWNER="$1"
REPO="$2"
COMMENT_ID="$3"

# session_proxy_present: whether this runs in a Claude Code cloud session,
# whose proxy supplies its own credential on api.github.com calls for the
# session's repositories. There GITHUB_TOKEN is optional.
session_proxy_present() {
  [[ "${CLAUDE_CODE_REMOTE:-}" == "true" && -n "${HTTPS_PROXY:-}${https_proxy:-}" ]]
}

if [[ -z "${GITHUB_TOKEN:-}" ]] && ! session_proxy_present; then
  echo "Error: GITHUB_TOKEN env var is not set." >&2
  exit 1
fi

# Without a token (only in a session), send no Authorization header at all.
AUTH_HEADER=()
if [[ -n "${GITHUB_TOKEN:-}" ]]; then
  AUTH_HEADER=(-H "Authorization: Bearer ${GITHUB_TOKEN}")
fi

if ! [[ "$COMMENT_ID" =~ ^[0-9]+$ ]]; then
  echo "Error: comment_id must be numeric, got '$COMMENT_ID'." >&2
  exit 1
fi

# refused <status> <action> <body-file>: report a 401 or 403 on <action>.
# In a session the proxy, not GITHUB_TOKEN, supplied the credential, so the
# report names whichever of the proxy or GitHub refused, by the body's
# documentation_url.
refused() {
  if session_proxy_present; then
    local word=unauthorized
    if [[ "$1" == 403 ]]; then word=forbidden; fi
    if grep -Eq '"documentation_url"[[:space:]]*:[[:space:]]*"https?://docs\.anthropic\.com[/"]' "$3"; then
      echo "Error: ${word} (HTTP $1) trying to $2 -- the Claude Code session's proxy refused the request, so no change to GITHUB_TOKEN helps." >&2
    else
      echo "Error: ${word} (HTTP $1) trying to $2 -- GitHub refused the request with the credential the Claude Code session's proxy supplied, not GITHUB_TOKEN; see the github-supplement:github-api-in-session skill." >&2
    fi
    if [[ -s "$3" ]]; then cat "$3" >&2; fi
  elif [[ "$1" == 403 ]]; then
    echo "Error: forbidden -- token lacks permission to $2." >&2
    if [[ -s "$3" ]]; then cat "$3" >&2; fi
  else
    echo "Error: unauthorized -- check that GITHUB_TOKEN is valid." >&2
  fi
}

URL="https://api.github.com/repos/${OWNER}/${REPO}/issues/comments/${COMMENT_ID}"

BODY_FILE="$(mktemp)"
trap 'rm -f "$BODY_FILE"' EXIT

HTTP_STATUS="$(curl -sS -o "$BODY_FILE" -w '%{http_code}' \
  -X DELETE \
  "${AUTH_HEADER[@]}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  "$URL")"

case "$HTTP_STATUS" in
  204)
    echo "Deleted comment ${COMMENT_ID} from ${OWNER}/${REPO}."
    ;;
  404)
    echo "Error: comment ${COMMENT_ID} not found (already deleted, or wrong owner/repo/id)." >&2
    exit 1
    ;;
  401|403)
    refused "$HTTP_STATUS" "delete comment ${COMMENT_ID}" "$BODY_FILE"
    exit 1
    ;;
  *)
    echo "Error: unexpected HTTP status ${HTTP_STATUS} deleting comment ${COMMENT_ID}." >&2
    [[ -s "$BODY_FILE" ]] && cat "$BODY_FILE" >&2
    exit 1
    ;;
esac
