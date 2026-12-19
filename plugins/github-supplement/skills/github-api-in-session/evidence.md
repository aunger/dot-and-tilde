# Evidence for the `github-api-in-session` skill

The probes, dates and open questions behind each rule in [SKILL.md](SKILL.md), under the same section names.
Read this before building on a rule, or when a result disagrees with one.

"Recorded in #90" means the observation was made in aunger/gallery-button-for-pixel-camera (GB4PC) while building `link_gh_issues.py` and recorded, undated, in aunger/dot-and-tilde#90.
Issue numbers in a probe marked that way are GB4PC's; elsewhere they are aunger/dot-and-tilde's.
`link_gh_issues.py` was renamed `gh_issue_link.py` in aunger/dot-and-tilde#118; the dated records below keep the name it had when they were made.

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

### Which account a write lands as

On 2026-12-09, in aunger/dot-and-tilde (#92), `curl` writes sent with the real token, a garbage one and none all landed as the repository owner, `aunger`, with the `claude` app badge (`performed_via_github_app.slug` is `claude`), under the same replaced credential as reads; a `curl` write and two `gh api` writes on 2026-12-08 had landed as `aunger` too.
#90's record of `curl` and `urllib` writes landing as `claude[bot]` no longer holds; its record of GitHub MCP tool writes landing as the repository owner has not been re-checked.

### GraphQL

`gh api graphql` (2026-11-23, recorded in #90) and the `gh` subcommands built on it, such as `gh issue view` and `gh pr list` (2026-12-08), answer HTTP 403 with a `docs.anthropic.com` `documentation_url`.
The refusal's full message, from `gh api graphql -f query='{viewer{login}}'` on 2026-12-09:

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

### The 415

"Request bodies must declare Content-Type: application/json. Resend the JSON body with that header." (2026-12-08; status and text re-checked 2026-12-09 with a form-encoded `POST /markdown`, which writes nothing).
Its `documentation_url` is on `docs.anthropic.com`.

## Tell the proxy's refusals from GitHub's

- **A repository outside the session**: a `/repos/{owner}/{repo}/...` path of a repository the session was not given answers 403 "GitHub access to this repository is not enabled for this session. If this session has an add_repo tool ..., use it to request access to the repository you need, then retry." (#92; re-checked 2026-12-09 on a public repository).
- **Refused paths**: `/installation/repositories` and `/user/repos` (recorded in #90), `/notifications` ("This GitHub API path is not available: sessions are bound to their configured repositories.") and `/repos/{owner}/{repo}/collaborators` ("Access to this GitHub API path is not permitted through this proxy."), the last two re-checked 2026-12-08.
  The proxy also refused the account-level `/user/issue-fields` and `/users/aunger/issue-fields` with "This GitHub API path is not available: sessions are bound to their configured repositories. Use repository-scoped endpoints (repos/{owner}/{repo}/...)." (#90, section 2; 2026-12-07).

## A 403 on a relationship endpoint usually means an operand does not exist

Recorded in #90:

```text
DELETE /issues/998/sub_issue {#986, not a sub-issue}    -> 403
DELETE /issues/998/sub_issue {#999, really a sub-issue} -> 200
```

`link_gh_issues.py` treated the same wording as "the link or issue the request names does not exist"; `gh_issue_link.py`, which replaced it, names that cause first only for this 403 on a blocking-link or sub-issue `DELETE`.
No `POST` that drew this 403 has been probed.

Both families are writable from a session, confirmed by add, read-back, remove and re-add cycles (recorded in #90).

## Reading links

Read 2026-12-18 in aunger/dot-and-tilde under API version `2022-11-28`:

```text
GET /issues/91/dependencies/blocked_by   -> 200 [#111]
GET /issues/91/dependencies/blocking     -> 200 [#104]
GET /issues/118/dependencies/blocking    -> 200 [#131]
GET /issues/91/sub_issues                -> 200 [#111]
GET /issues/105/sub_issues               -> 200 [#87, #88]
GET /issues/111/parent                   -> 200 #91
GET /issues/118/parent                   -> 404 No parent issue found
GET /issues/118/relates_to               -> 200 [#117, #120]
GET /issues/999999/{dependencies/blocking, sub_issues, parent, relates_to}
                                         -> 404 Not Found, docs.github.com documentation_url
```

Every entry, and the `parent` object, carried a `repository` with its `full_name`.

`GET /issues/{n}` on the same issues carried counts and a URL, not the linked issues:

```text
#91   issue_dependencies_summary {blocked_by: 0, blocking: 0, total_blocked_by: 1, total_blocking: 1}
      sub_issues_summary {total: 1, completed: 1, percent_completed: 100}
      no parent_issue_url key
#111  parent_issue_url .../issues/91
#118  issue_dependencies_summary {blocked_by: 0, blocking: 1, total_blocked_by: 0, total_blocking: 1}
```

#91's blocker #111 and the issue it blocks, #104, were both closed, and each counted only in a `total_` field, so `blocked_by` and `blocking` count open issues; the missing-issue 404 on `dependencies/blocked_by` is recorded above, under "The proxy replaces the credential on API calls".
No field of `GET /issues/{n}` named a related issue.

## Related links: `relates_to`

GitHub documents these on its [Issues REST page](https://docs.github.com/en/rest/issues/issues), not on the issue dependencies page.

```text
POST /issues/91/relates_to {#90}   -> 201
POST /issues/91/relates_to {#89}   -> 201
GET  relates_to on #91, #90, #89   -> 90,89 / 89,91 / 90,91
POST /issues/89/relates_to {#90}   -> 422 The relationship already exists.
```

Checked 2026-12-07 in aunger/dot-and-tilde.

Removing, pull requests, and an issue in aunger/vcs-automation, another repository of the same owner (#90, section 4), each test link removed or restored afterwards:

```text
DELETE /issues/91/relates_to/{#89}                 -> 200; gone from both sides
DELETE /issues/91/relates_to/{#89}  (now absent)   -> 200
POST   /issues/91/relates_to {vcs-automation#75}   -> 201; listed on both sides
DELETE vcs-automation /issues/75/relates_to/{#91}  -> 200; gone from both sides
POST   /issues/91/relates_to {PR #67}              -> 422 Validation failed: Source issue may only be an issue
POST   /issues/67/relates_to {#91}  (PR as subject) -> 422 Validation failed: Source issue may only be an issue
```

Checked 2026-12-10 under API version `2022-11-28`.

An issue number in place of the database id, and another owner's issue (#104, item 1), each leaving no link behind:

```text
POST   /issues/91/relates_to {"issue_id": 90}  (a number)       -> 404; nothing linked
DELETE /issues/91/relates_to/90  (number of a related issue)    -> 404; the link remains
POST   gallery-button-for-pixel-camera /issues/1465/relates_to
         {dependabot/dependabot-core#16055}                    -> 403 Resource not accessible by integration
```

Checked 2026-12-13.
The 403 came from GitHub, not the proxy.

## What blocking links and sub-issues accept

Everything in this section is recorded in #90.

```text
POST /issues/{PR}/dependencies/blocked_by  -> Source issue may only be an issue
POST /issues/{n}/dependencies/blocked_by   -> Target issue may only be an issue   (operand a PR)
POST /issues/{PR}/sub_issues               -> Parent may only be an issue
POST /issues/{n}/sub_issues                -> Sub issue may only be an issue      (operand a PR)
```

`POST /issues/{n}/sub_issues` for an operand that already has a different parent answers `422 ... Sub issue may only have one parent`.
With `"replace_parent": true` it answers `201`, and the previous parent loses the child without notice.

## Moving an issue to another repository

Rechecked 2026-12-13 (#104, item 4); #90, section 7 is the earlier record:

- No REST route transfers an issue, in either API version: GitHub's [Issues REST page](https://docs.github.com/en/rest/issues/issues) documents none, and `POST .../issues/{n}/transfer` and `.../transfers` answer 404 under both `2022-11-28` and `2026-03-10`.
- Transfer is GraphQL's `transferIssue`, which the proxy refuses, and `gh issue transfer`, which is built on GraphQL; the GitHub MCP server has no transfer tool.
- GitHub's [transfer guide](https://docs.github.com/en/issues/tracking-your-work-with-issues/administering-issues/transferring-an-issue-to-another-repository): only open issues, only between repositories of the same owner, and comments and assignees are kept.
- Closing and recreating keeps the text but not comments, history, reactions or subscribers, and the old URL does not redirect.

Neither a transfer nor a recreation rewrites short references: `#123` in the moved text then names the new repository's issue (#90, section 7).

## Not verified

- What identity and permissions `GITHUB_TOKEN` has. The pass-through path in #92 answers only accepted or rejected, and settling it otherwise would mean bypassing the proxy, which session instructions forbid.
- Which account a GitHub MCP tool write lands as today.
- The cause of a 403 on a `POST` to the blocking-link or sub-issue endpoints, and what the 404 `POST` in the table under "The proxy replaces the credential on API calls" sent.
- For blocking links and sub-issues: when an issue number sent where a database id belongs addresses no issue, which status the request answers.
- For `relates_to`: whether a person can make the cross-owner link in the web UI, and whether a number that happens to be another issue's database id links that issue.
- `PATCH /issues/{n}` on an issue authored by an account other than the one the write lands as.
