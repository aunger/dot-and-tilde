---
name: github-api-in-session
description: How GitHub's REST API behaves inside a Claude Code cloud session, where a proxy replaces GITHUB_TOKEN with its own credential, so GET /user proves nothing and a write lands as the proxy's account; first check that the proxy is present, since the plugin also loads in local sessions, where a 401 is a real token problem; a 403 or 415 can come from the proxy, and a 403 from GitHub can be about an operand that does not exist; related links live under relates_to; blocking links and sub-issues refuse pull requests and take database ids. Use when a GitHub REST call answers 401 (to tell a session's from a real token problem), 403, 415 or 422, when judging which account a write lands as, or before reading or writing issue dependencies, sub-issues or related links.
---

# GitHub's REST API in a Claude Code session

These are observations of a cloud session's environment, not GitHub's documented contract.
The proxy's behavior can change without notice, and one finding below already has.
Each finding says where it was observed and, where known, when; re-probe one before building on it.

"Recorded in #90" means the observation was made in aunger/gallery-button-for-pixel-camera (GB4PC) while building `link_gh_issues.py` and recorded, undated, in aunger/dot-and-tilde#90.
Issue numbers in a probe marked that way are GB4PC's; elsewhere they are aunger/dot-and-tilde's.

## First, check that the proxy is present

This plugin also loads in local Claude Code sessions, which have no proxy; there `GITHUB_TOKEN` is the credential and nothing below about replacing it applies.
The proxy is present when `CLAUDE_CODE_REMOTE` is `true` and `HTTPS_PROXY` or `https_proxy` is non-empty:

```bash
[ "$CLAUDE_CODE_REMOTE" = true ] && [ -n "${HTTPS_PROXY:-$https_proxy}" ] && echo 'proxy present'
```

Without the proxy, a 401 is a real token problem: `GITHUB_TOKEN` is unset, malformed, expired or revoked, and the fix is a working token.
With it, read on before blaming the token.

None of this applies to `.github/workflows/` either, where `GITHUB_TOKEN` is a genuine Actions token.

## The proxy replaces the credential on API calls

`HTTPS_PROXY` points at a local proxy that terminates the connection to `api.github.com` and, on this session's repositories' API paths, replaces whatever credential a request carries with its own.
The value of `GITHUB_TOKEN` takes no part there (recorded in #90):

```text
                              real token   garbage token   no auth header
GET  /user                    aunger       aunger          aunger
POST /issues/998/dependencies/blocked_by
                              404          404             404
```

A missing or invalid credential would answer `401`, and none of these does.
`GET /user` with a garbage token and with no `Authorization` header re-checked 2026-12-08.

The `POST` row shows only that the three credentials drew the same answer.
What it sent is not recorded: #90 gives no body, and the probe ran in GB4PC's session, so it cannot be re-checked from here.
#998 existed when the sub-issue probes below removed a sub-issue from it, so the 404 was probably not about the issue in the path.
On a `GET` of this path, a 404 means the issue in the path, or the repository, was not found: `GET /issues/999999/dependencies/blocked_by` in aunger/dot-and-tilde answers `404 Not Found` with a `docs.github.com` `documentation_url` (2026-12-09).
Whether a `POST` whose body names no issue draws this 404 or the 403 described below is not established.

The login alone cannot show a replacement, since a valid token of the same account passed through would name it too; the response headers can.
In aunger/dot-and-tilde#92, reads (2026-12-08) and writes (2026-12-09) each drew the same `X-OAuth-Client-Id`, token expiry and rate-limit counter whether sent with the real token, a garbage one or none: the proxy replaced even a valid token.
The replacement is scoped: on a git path to a public repository outside the session, the proxy passed the header through unchanged, and GitHub accepted `GITHUB_TOKEN` and answered the garbage token `401` (#92).
So a 401 in a session is not about `GITHUB_TOKEN` on a session repository's API path, but can be on a path the proxy passes through.

What follows from it:

- `GET /user` proves nothing about a credential here: it names the same login when none is sent.
- An error that blames the token points at the wrong cause on a session repository's API path; this plugin's helpers no longer give one there (see "This plugin's helpers in a session").
- A write lands as whatever account the proxy's credential belongs to, and that has changed.
  On 2026-12-09, in aunger/dot-and-tilde (#92), `curl` writes sent with the real token, a garbage one and none all landed as the repository owner, `aunger`, with the `claude` app badge (`performed_via_github_app.slug` is `claude`), under the same replaced credential as reads; a `curl` write and two `gh api` writes on 2026-12-08 had landed as `aunger` too.
  #90's record of `curl` and `urllib` writes landing as `claude[bot]` no longer holds; its record of GitHub MCP tool writes landing as the repository owner has not been re-checked.
  Read the `user` and `performed_via_github_app` fields of what a write returns rather than assuming.
- GraphQL is refused as a whole: `gh api graphql` (2026-11-23, recorded in #90) and the `gh` subcommands built on it, such as `gh issue view` and `gh pr list` (2026-12-08), answer HTTP 403 with a `docs.anthropic.com` `documentation_url`.
  The refusal names REST routes, some of them proxy-only `/pulls/{n}/ccr/` routes, for operations that otherwise need GraphQL; its full message, from `gh api graphql -f query='{viewer{login}}'` on 2026-12-09:

  ```text
  GitHub GraphQL is not available from Claude Code sessions; use the REST API (gh api repos/{owner}/{repo}/...).
  To open a pull request, where this session may: push the branch, then gh api repos/<owner>/<repo>/pulls
  -f title='<title>' -f head='<branch>' -f base='<base branch>' -f body='<text>' (a draft: add -F draft=true).
  For review threads, auto-merge, and draft/ready-for-review use the CCR routes on api.github.com:
  GET /repos/{owner}/{repo}/pulls/{n}/ccr/review_threads,
  POST /repos/{owner}/{repo}/pulls/{n}/ccr/comments/{comment_id}/resolve (or /unresolve),
  PUT or DELETE /repos/{owner}/{repo}/pulls/{n}/ccr/auto_merge,
  POST /repos/{owner}/{repo}/pulls/{n}/ccr/ready_for_review,
  POST /repos/{owner}/{repo}/pulls/{n}/ccr/convert_to_draft.
  ```

  The message is one line; the breaks are added here.
  None of the `ccr` routes has been exercised from this skill's probes.
- The proxy refuses a request body that does not declare `Content-Type: application/json` with HTTP 415, not 403: "Request bodies must declare Content-Type: application/json. Resend the JSON body with that header." (2026-12-08; status and text re-checked 2026-12-09 with a form-encoded `POST /markdown`, which writes nothing).
  Its `documentation_url` is on `docs.anthropic.com`, so the test in the next section tells it from GitHub's answers too.
  `curl -d` sends form encoding unless told otherwise, so add the header.

## Tell the proxy's refusals from GitHub's

The proxy refuses some requests itself, before GitHub sees them: repositories outside the session, some whole API paths and GraphQL with a 403, and a body without a JSON `Content-Type` with a 415.
Read the `documentation_url` in the error body; the message text varies from path to path, so do not match on it:

- `docs.anthropic.com`: the proxy refused the request, and no change of token will help.
  What does depends on the refusal:
  - **A repository outside the session**: a `/repos/{owner}/{repo}/...` path of a repository the session was not given answers 403 "GitHub access to this repository is not enabled for this session. If this session has an add_repo tool ..., use it to request access to the repository you need, then retry." (#92; re-checked 2026-12-09 on a public repository).
    Attaching the repository, as the message says, is the remedy; without an `add_repo` tool the session cannot reach it.
  - **A refused path**: use a repository-scoped endpoint, or do without.
    Refused this way: `/installation/repositories` and `/user/repos` (recorded in #90), `/notifications` ("This GitHub API path is not available: sessions are bound to their configured repositories.") and `/repos/{owner}/{repo}/collaborators` ("Access to this GitHub API path is not permitted through this proxy."), the last two re-checked 2026-12-08.
  - **GraphQL**: use the routes its message names.
  - **A 415**: add the `Content-Type` header.
- `docs.github.com`: GitHub answered; read the next section before concluding the credential lacks a permission.

## A 403 on a relationship endpoint usually means an operand does not exist

The blocking-link and sub-issue endpoints answer `403 Resource not accessible by integration` for operands that do not exist, not only for a missing permission.
What is missing depends on the request:

- **`DELETE`**: the link it names is not there (recorded in #90):

  ```text
  DELETE /issues/998/sub_issue {#986, not a sub-issue}    -> 403
  DELETE /issues/998/sub_issue {#999, really a sub-issue} -> 200
  ```

  Read the relationship back and check that the link is there before anything else.
- **`POST`**: the link not existing yet is the normal case, so it is not the cause.
  `link_gh_issues.py` treats the same wording as "the link or issue the request names does not exist"; for a `POST` that leaves an issue the request names, most likely an operand's database id that is wrong or names no issue.
  Check the ids before anything else.
  Not verified: no `POST` that drew this 403 has been probed.

Both families are writable from a session, confirmed by add, read-back, remove and re-add cycles (recorded in #90).

## Related links: `relates_to`

GitHub documents these on its [Issues REST page](https://docs.github.com/en/rest/issues/issues), not on the issue dependencies page:

- `GET /repos/{owner}/{repo}/issues/{n}/relates_to` lists related issues.
- `POST .../relates_to` with `{"issue_id": <database id>}` adds one.
- `DELETE .../relates_to/{issue_id}` removes one.

A related link reads the same from both sides, and the issue object has no field for it, so `GET /issues/{n}` does not show it:

```text
POST /issues/91/relates_to {#90}   -> 201
POST /issues/91/relates_to {#89}   -> 201
GET  relates_to on #91, #90, #89   -> 90,89 / 89,91 / 90,91
POST /issues/89/relates_to {#90}   -> 422 The relationship already exists.
```

Checked 2026-12-07 in aunger/dot-and-tilde.
Not verified: the `DELETE`; whether a pull request or an issue in another repository is accepted; and what an issue number sent as `issue_id` does.

## What blocking links and sub-issues accept

Everything in this section is recorded in #90.

Neither family accepts a pull request, on either side; all four positions answer `422`:

```text
POST /issues/{PR}/dependencies/blocked_by  -> Source issue may only be an issue
POST /issues/{n}/dependencies/blocked_by   -> Target issue may only be an issue   (operand a PR)
POST /issues/{PR}/sub_issues               -> Parent may only be an issue
POST /issues/{n}/sub_issues                -> Sub issue may only be an issue      (operand a PR)
```

An issue has at most one parent.
`POST /issues/{n}/sub_issues` for an operand that already has a different parent answers `422 ... Sub issue may only have one parent`.
With `"replace_parent": true` it answers `201`, and the previous parent loses the child without notice.

Both families take an issue's database `id`, never its number.
A number sent in its place silently addresses the wrong issue, or none.
So resolve every operand to its database id (`GET /repos/{owner}/{repo}/issues/{n}` returns it as `id`), and read the relationship back after any write built by hand.

`link_gh_issues.py`, on the Bash tool's `PATH` with this plugin, resolves references to database ids before it writes and refuses to move a sub-issue to a new parent unless `--replace-parent` is given; prefer it to hand-built requests for these two families.
It does not write related links until aunger/dot-and-tilde#91 lands; until then, build `relates_to` requests by hand.

## This plugin's helpers in a session

The three helpers on `PATH` (`link_gh_issues.py`, `update_gh_labels.sh` and `delete_gh_comment.sh`) and the read-back hook's `scripts/verify_github_write.py` check for the proxy with the test in "First, check that the proxy is present".
When it is present, they run without `GITHUB_TOKEN` and send no `Authorization` header; a token that is set is still sent, and the proxy replaces it.
Outside a session the three helpers still require `GITHUB_TOKEN`, and `verify_github_write.py` reads unauthenticated without it.

In a session, their 401 and 403 messages do not blame the token.
They tell a proxy refusal, whose `documentation_url` is on `docs.anthropic.com`, from a GitHub refusal:

- A proxy refusal says no change to `GITHUB_TOKEN` helps. The three helpers on `PATH` also give the proxy's own message, which for a repository outside the session names the remedy; `verify_github_write.py` gives only the status.
- A GitHub refusal says GitHub refused the proxy's credential, not `GITHUB_TOKEN`, and names this skill.

In a session, `verify_github_write.py` also does not call a tokenless read unauthenticated, and says a pending review it cannot see was read as the proxy credential's account.

## Not verified

Everything this skill leaves open, gathered from the sections above:

- What identity and permissions `GITHUB_TOKEN` has. The pass-through path in #92 answers only accepted or rejected, and settling it otherwise would mean bypassing the proxy, which session instructions forbid.
- Which account a GitHub MCP tool write lands as today.
- The cause of a 403 on a `POST` to the blocking-link or sub-issue endpoints, and what the 404 `POST` in the table under "The proxy replaces the credential on API calls" sent.
- When an issue number sent where a database id belongs addresses no issue, which status the request answers.
- For `relates_to`: the `DELETE`, pull requests and other repositories' issues as operands, and an issue number sent as `issue_id`.
- `PATCH /issues/{n}` on an issue authored by an account other than the one the write lands as.
