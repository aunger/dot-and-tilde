---
name: github-api-in-session
description: How GitHub's REST API behaves inside a Claude Code cloud session. GITHUB_TOKEN is inert because a proxy supplies its own credential, so GET /user proves nothing and write identity depends on the tool; a 403 can come from the proxy or mean a link does not exist; related links live under relates_to; blocking links and sub-issues refuse pull requests and take database ids. Use when a GitHub REST call in a session answers 401, 403 or 422, when judging which account a write lands as, or before reading or writing issue dependencies, sub-issues or related links.
---

# GitHub's REST API in a Claude Code session

These are observations of a cloud session's environment, not GitHub's documented contract.
The proxy's behaviour can change without notice, so each finding says when or where it was checked; re-probe one before building on it.

None of this applies to `.github/workflows/`, where `GITHUB_TOKEN` is a genuine Actions token.

## The proxy supplies the credential; `GITHUB_TOKEN` does not

`HTTPS_PROXY` points at a local proxy that terminates the connection to `api.github.com` and adds its own credential.
The value of `GITHUB_TOKEN` takes no part:

```text
                              real token   garbage token   no auth header
GET  /user                    aunger       aunger          aunger
POST /issues/998/dependencies/blocked_by
                              404          404             404
```

A missing or invalid credential would answer `401`, and none of these does.
Observed in aunger/gallery-button-for-pixel-camera, whose issue numbers these are, and recorded in aunger/dot-and-tilde#90; `GET /user` with a garbage token and with no `Authorization` header re-checked 2026-12-08.

What follows from it:

- `GET /user` proves nothing about a credential here: it names the same login when none is sent.
- An error that blames the token, such as this plugin's helpers print on a 401 or 403 ("token lacks permission", "check that `GITHUB_TOKEN` is valid"), points at the wrong cause in a session.
- Which account a write lands as depends on the path it takes.
  Writes through `curl` or Python's `urllib` land as `claude[bot]`; writes through the GitHub MCP tools (`mcp__github__*`) land as the repository owner.
  This plugin's helpers use `curl` and `urllib`, so they post as `claude[bot]`.
- GraphQL is refused as a whole: `gh api graphql` (2026-11-23) and the `gh` subcommands built on it, such as `gh issue view` and `gh pr list` (2026-12-08), answer `HTTP 403: GitHub GraphQL is not available from Claude Code sessions; use the REST API`.
  Use REST paths with `gh api repos/{owner}/{repo}/...`.
- Not verified: what `GITHUB_TOKEN` actually holds.
  Settling it would mean bypassing the proxy, which session instructions forbid.

## Tell the proxy's 403 from GitHub's

The proxy refuses some whole API paths itself, before GitHub sees the request.
Read the `documentation_url` in the error body:

- `docs.anthropic.com`: the proxy refused the path.
  No change of token or permission will help; use a repository-scoped endpoint, or do without.
  Refused this way: `/installation/repositories`, `/user/repos`, `/notifications`, `/repos/{owner}/{repo}/collaborators`.
  `/notifications` re-checked 2026-12-08: "This GitHub API path is not available: sessions are bound to their configured repositories."
- `docs.github.com`: GitHub answered; read the next section before concluding the credential lacks a permission.

## A 403 on a relationship endpoint usually means the link is missing

Writes to `/dependencies/blocked_by` and to the sub-issue endpoints (`POST .../sub_issues`, `DELETE .../sub_issue`) answer `403 Resource not accessible by integration` when the relationship the request names does not exist.
That is a statement about the operand, not the credential:

```text
DELETE /issues/998/sub_issue {#986, not a sub-issue}    -> 403
DELETE /issues/998/sub_issue {#999, really a sub-issue} -> 200
```

Both families are writable from a session, confirmed by add, read-back, remove and re-add cycles in aunger/gallery-button-for-pixel-camera (recorded in aunger/dot-and-tilde#90).
Before treating such a 403 as a permission problem, read the relationship back and check that the link the request names is there.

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
Not verified: the `DELETE`, and whether a pull request or an issue in another repository is accepted.

## What blocking links and sub-issues accept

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

Both families, and `relates_to`, take an issue's database `id`, never its number.
A number silently addresses the wrong issue, or none.

`link_gh_issues.py`, on the Bash tool's `PATH` with this plugin, resolves references to database ids before it writes and refuses to move a sub-issue to a new parent unless `--replace-parent` is given; prefer it to hand-built requests.

## Not verified

- What `GITHUB_TOKEN` holds (see above).
- `PATCH /issues/{n}` on an issue authored by an account other than the one the write lands as.
