#!/usr/bin/env bash
# update_gh_labels.sh: add and/or remove GitHub issue/PR labels as deltas via the REST API.
#
# Background: an agent changes labels on GitHub through the REST API (with
# `gh api` where the `gh` CLI is installed, or `curl`) or, where its session
# has the GitHub MCP server, with `mcp__github__issue_write`. That tool's
# `labels` field *replaces the whole set* rather than applying a delta, and so
# does a REST call that sets the whole list (PUT /issues/{n}/labels, or
# `labels` in a PATCH of the issue). An agent that reads the current labels,
# computes the new set locally, and writes it back races anyone else who
# touches labels in the meantime (another agent, a workflow, or a human),
# silently discarding their change. See issue #710.
#
# This script instead calls GitHub's native delta label endpoints, so it can
# add and remove specific labels without ever reading or replacing the whole
# set:
#   - POST   /issues/{n}/labels          adds labels, leaving existing ones alone
#   - DELETE /issues/{n}/labels/{name}   removes one label, leaving others alone
#
# Follows the pattern of delete_gh_comment.sh beside it (issue #658): a plain
# REST call via curl, for environments with no `gh` CLI.
#
# Usage:
#   update_gh_labels.sh <owner> <repo> <issue_or_pr_number> [--add LABEL]... [--remove LABEL]...
#
# At least one --add or --remove is required. A label must not appear in both.
# Removing a label that is not currently on the issue/PR is treated as
# success (the goal state, "label absent," is already met).
#
# Example (the Orchestrator's "Remove: orchestrate / Add: orchestrating"
# transition from the orchestrate plugin's skills/orchestrate/SKILL.md, in one
# delta call instead of a read-then-replace; bin/ is on the Bash tool's PATH):
#   update_gh_labels.sh aunger gallery-button-for-pixel-camera 710 \
#     --remove orchestrate --add orchestrating
#
# Environment variables:
#   GITHUB_TOKEN   Token with permission to modify labels on the issue/PR
#                  (repo scope, and write access to the repo).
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

if [[ $# -lt 3 ]]; then
  echo "Usage: $0 <owner> <repo> <issue_or_pr_number> [--add LABEL]... [--remove LABEL]..." >&2
  exit 1
fi

OWNER="$1"
REPO="$2"
ISSUE_NUMBER="$3"
shift 3

if ! [[ "$ISSUE_NUMBER" =~ ^[0-9]+$ ]]; then
  echo "Error: issue_or_pr_number must be numeric, got '$ISSUE_NUMBER'." >&2
  exit 1
fi

ADD_LABELS=()
REMOVE_LABELS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --add)
      if [[ $# -lt 2 ]]; then
        echo "Error: --add requires a label name." >&2
        exit 1
      fi
      ADD_LABELS+=("$2")
      shift 2
      ;;
    --remove)
      if [[ $# -lt 2 ]]; then
        echo "Error: --remove requires a label name." >&2
        exit 1
      fi
      REMOVE_LABELS+=("$2")
      shift 2
      ;;
    *)
      echo "Error: unrecognized argument '$1'." >&2
      exit 1
      ;;
  esac
done

if [[ ${#ADD_LABELS[@]} -eq 0 && ${#REMOVE_LABELS[@]} -eq 0 ]]; then
  echo "Error: at least one --add or --remove is required." >&2
  exit 1
fi

for add_label in "${ADD_LABELS[@]}"; do
  for remove_label in "${REMOVE_LABELS[@]}"; do
    if [[ "$add_label" == "$remove_label" ]]; then
      echo "Error: label '$add_label' cannot be both added and removed in the same call." >&2
      exit 1
    fi
  done
done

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

EXIT_CODE=0

# ── Remove labels first (one DELETE call per label; a 404 means it was
#    already absent, which satisfies the goal state, so it does not count as
#    a failure) ──
for label in "${REMOVE_LABELS[@]}"; do
  ENCODED_LABEL="$(printf '%s' "$label" | jq -Rr @uri)"
  URL="https://api.github.com/repos/${OWNER}/${REPO}/issues/${ISSUE_NUMBER}/labels/${ENCODED_LABEL}"

  BODY_FILE="$(mktemp)"
  HTTP_STATUS="$(curl -sS -o "$BODY_FILE" -w '%{http_code}' \
    -X DELETE \
    "${AUTH_HEADER[@]}" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "$URL")"

  case "$HTTP_STATUS" in
    200)
      echo "Removed label '${label}' from ${OWNER}/${REPO}#${ISSUE_NUMBER}."
      ;;
    404)
      echo "Label '${label}' already absent from ${OWNER}/${REPO}#${ISSUE_NUMBER}."
      ;;
    401|403)
      refused "$HTTP_STATUS" "remove label '${label}'" "$BODY_FILE"
      EXIT_CODE=1
      ;;
    *)
      echo "Error: unexpected HTTP status ${HTTP_STATUS} removing label '${label}'." >&2
      if [[ -s "$BODY_FILE" ]]; then cat "$BODY_FILE" >&2; fi
      EXIT_CODE=1
      ;;
  esac
  rm -f "$BODY_FILE"
done

# ── Add labels second, in a single POST call for all of them: this endpoint
#    adds to the existing label set, it never replaces it ──
if [[ ${#ADD_LABELS[@]} -gt 0 ]]; then
  URL="https://api.github.com/repos/${OWNER}/${REPO}/issues/${ISSUE_NUMBER}/labels"
  LABELS_JSON="$(jq -nc --args '{"labels": $ARGS.positional}' "${ADD_LABELS[@]}")"

  BODY_FILE="$(mktemp)"
  HTTP_STATUS="$(curl -sS -o "$BODY_FILE" -w '%{http_code}' \
    -X POST \
    "${AUTH_HEADER[@]}" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -H "Content-Type: application/json" \
    -d "$LABELS_JSON" \
    "$URL")"

  case "$HTTP_STATUS" in
    200)
      echo "Added label(s) [${ADD_LABELS[*]}] to ${OWNER}/${REPO}#${ISSUE_NUMBER}."
      ;;
    404)
      echo "Error: ${OWNER}/${REPO}#${ISSUE_NUMBER} not found." >&2
      EXIT_CODE=1
      ;;
    401|403)
      refused "$HTTP_STATUS" "add labels" "$BODY_FILE"
      EXIT_CODE=1
      ;;
    *)
      echo "Error: unexpected HTTP status ${HTTP_STATUS} adding labels." >&2
      if [[ -s "$BODY_FILE" ]]; then cat "$BODY_FILE" >&2; fi
      EXIT_CODE=1
      ;;
  esac
  rm -f "$BODY_FILE"
fi

exit $EXIT_CODE
