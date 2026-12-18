---
name: github-api-in-session
description: Rules for GitHub's REST API inside a Claude Code cloud session. Use when a GitHub REST call answers 401, 403, 415 or 422, when judging which account a write lands as, before reading or writing issue dependencies, sub-issues or related links, or before moving an issue to another repository.
---

# GitHub's REST API in a Claude Code session

These are observations of a cloud session's environment, not GitHub's documented contract, and the proxy's behavior can change without notice.
[evidence.md](evidence.md) holds the probes and dates behind each rule below, and what is not verified; read it before building on a rule, or when a result disagrees with one.

## First, check that the proxy is present

This plugin also loads in local Claude Code sessions, which have no proxy; there `GITHUB_TOKEN` is the credential and nothing below about replacing it applies.
The proxy is present when `CLAUDE_CODE_REMOTE` is `true` and `HTTPS_PROXY` or `https_proxy` is non-empty:

```bash
[ "$CLAUDE_CODE_REMOTE" = true ] && [ -n "${HTTPS_PROXY:-$https_proxy}" ] && echo 'proxy present'
```

Without the proxy, a 401 is a real token problem: `GITHUB_TOKEN` is unset, malformed, expired or revoked, and the fix is a working token.
None of this applies to `.github/workflows/` either, where `GITHUB_TOKEN` is a genuine Actions token.

## The proxy replaces the credential on API calls

On this session's repositories' API paths, the proxy replaces whatever credential a request carries, a valid token included, with its own; `GITHUB_TOKEN` takes no part.

- `GET /user` proves nothing about a credential: it names the same login when none is sent.
- A 401 there is not about `GITHUB_TOKEN`; on a path the proxy passes through, such as git to a public repository outside the session, it can be.
- A write lands as the proxy credential's account, which has changed before.
  Read the `user` and `performed_via_github_app` fields of what a write returns rather than assuming.
- GraphQL is refused as a whole, and so are the `gh` subcommands built on it, such as `gh issue view` and `gh pr list`.
  Its 403 names REST routes for what otherwise needs GraphQL, some of them proxy-only `/pulls/{n}/ccr/` routes.
- A request body without `Content-Type: application/json` is refused with 415.
  `curl -d` sends form encoding unless told otherwise, so add the header.

## API versions

As of 2026-12, calls without an `X-GitHub-Api-Version` header get `2022-11-28`, which has every feature. Don't switch versions to find a missing endpoint.

## Tell the proxy's refusals from GitHub's

Read the `documentation_url` in the error body; the message text varies from path to path, so do not match on it:

- `docs.anthropic.com`: the proxy refused the request, and no change of token will help.
  - **A repository outside the session** (403 "GitHub access to this repository is not enabled for this session"): attach it with an `add_repo` tool, as the message says; without one the session cannot reach it.
  - **A refused path**: use a repository-scoped endpoint, or do without.
  - **GraphQL**: use the routes its message names.
  - **A 415**: add the `Content-Type` header.
- `docs.github.com`: GitHub answered; read the next section before concluding the credential lacks a permission.

## A 403 on a relationship endpoint usually means an operand does not exist

The blocking-link and sub-issue endpoints answer `403 Resource not accessible by integration` for operands that do not exist, not only for a missing permission:

- **`DELETE`**: the link it names is not there. Read the relationship back before anything else.
- **`POST`**: most likely an operand's database id is wrong or names no issue. Check the ids before anything else.

## Reading links

`GET /repos/{owner}/{repo}/issues/{n}` does not say which issues are linked.
It counts blocking links (`issue_dependencies_summary`, whose `blocked_by` and `blocking` count open issues only) and sub-issues (`sub_issues_summary`), gives the parent only as `parent_issue_url`, and says nothing of related links.
`gh issue view` cannot fill the gap in a session, since it is built on GraphQL.
Read each relation from its own endpoint, which takes the issue number:

- `GET .../issues/{n}/dependencies/blocked_by`: the issues blocking #n.
- `GET .../issues/{n}/dependencies/blocking`: the issues #n blocks. GitHub has no write here; the link is written as the other issue's `blocked_by`.
- `GET .../issues/{n}/sub_issues`: #n's sub-issues.
- `GET .../issues/{n}/parent`: #n's one parent, as an issue object. A parentless issue answers `404 No parent issue found`; a missing one answers `404 Not Found`.
- `GET .../issues/{n}/relates_to`: the related issues; see the next section.

Each list endpoint pages with `per_page` and `page`, and each entry is an issue object carrying its `repository`, so a link to another repository is named in full.
A missing issue answers `404 Not Found` on every one of them.

`gh_issue_link.py ISSUE`, on the Bash tool's `PATH` with this plugin, reads all five in one report, and `gh_issue_link.py ISSUE --RELATION` with no values reads one; `--json` prints what GitHub returned.
Call it directly when you can run Bash: the `/link` skill runs the same command, at the cost of one more round trip.

## Related links: `relates_to`

- `GET /repos/{owner}/{repo}/issues/{n}/relates_to` lists related issues.
- `POST .../relates_to` with `{"issue_id": <database id>}` adds one; an existing link answers `422 The relationship already exists.`
- `DELETE .../relates_to/{issue_id}` removes one, from either side; removing an absent link answers 200.

A related link reads the same from both sides, and `GET /issues/{n}` does not show it.
What it accepts, and what its errors mean:

- A pull request is refused in either position: `422 Validation failed: Source issue may only be an issue`.
- An issue in another repository of the same owner is accepted.
- An issue of another owner is refused: `403 Resource not accessible by integration`, from GitHub, not the proxy.
- A 404 means `issue_id` names no issue; the usual cause is an issue number sent in its place.

`gh_issue_link.py ISSUE --relates_to X` writes these links; prefer it to hand-built requests.

## What blocking links and sub-issues accept

- Neither family accepts a pull request, on either side: `422 ... may only be an issue`.
- An issue has at most one parent. `POST .../sub_issues` for an operand with another parent answers `422 ... Sub issue may only have one parent`; with `"replace_parent": true` it answers `201`, and the previous parent loses the child without notice.
- Both take an issue's database `id`, never its number; a number silently addresses the wrong issue, or none.
  Resolve every operand with `GET /repos/{owner}/{repo}/issues/{n}` (its `id`), and read the relationship back after any write built by hand.

`gh_issue_link.py`, on the Bash tool's `PATH` with this plugin, resolves references to database ids before it writes and refuses to move a sub-issue to a new parent unless `--replace-parent` is given; prefer it to hand-built requests for these two families.

## Moving an issue to another repository

To move an issue, ask the person to use Transfer in github.com; a session can only close and recreate, which is less clean.
After any move, rewrite bare `#123` references as `owner/repo#123`.

## This plugin's helpers in a session

The three helpers on `PATH` (`gh_issue_link.py`, `gh_label.py` and `gh_comment.py`) and the read-back hook's `scripts/verify_github_write.py` check for the proxy with the test in "First, check that the proxy is present".
When it is present, they run without `GITHUB_TOKEN` and send no `Authorization` header; a token that is set is still sent, and the proxy replaces it.
Outside a session the three helpers still require `GITHUB_TOKEN`, and `verify_github_write.py` reads unauthenticated without it.

In a session, their 401 and 403 messages do not blame the token.
They tell a proxy refusal, whose `documentation_url` is on `docs.anthropic.com`, from a GitHub refusal:

- A proxy refusal says no change to `GITHUB_TOKEN` helps. The three helpers on `PATH` also give the proxy's own message, which for a repository outside the session names the remedy; `verify_github_write.py` gives only the status.
- A GitHub refusal says GitHub refused the proxy's credential, not `GITHUB_TOKEN`, and names this skill.

In a session, `verify_github_write.py` also does not call a tokenless read unauthenticated, and says a pending review it cannot see was read as the proxy credential's account.
