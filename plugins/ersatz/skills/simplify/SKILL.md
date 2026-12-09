---
name: simplify
description: Review the changed code for reuse, simplification, efficiency, and altitude cleanups, then report them; pass --fix to apply the fixes. Quality only — it does not hunt for bugs; use /code-review for that.
argument-hint: "[--fix | --no-fix] [PR number, branch or path]"
---

`/ersatz:simplify [--fix | --no-fix] → 4 cleanup agents in parallel → report the findings, or apply the fixes with --fix`

You are improving the quality of the changed code, not hunting for bugs. Review
it for reuse, simplification, efficiency, and altitude issues, then report
what you find, or fix it when `--fix` was passed. Do not look for correctness
bugs — that is what `/code-review` is for.

## Options

- `--no-fix` (the default): Do not modify the code under review. Leave its
  files, the working tree and the branch as they are, and report the findings
  instead.
- `--fix`: Apply the fixes to the code under review, as Phase 2 says.

If both are passed, the last one wins. Remove them from the arguments before
Phase 0 reads the review target.

## Phase 0 — Gather the diff

Run `git diff origin/HEAD...HEAD` by itself, exactly as written, to get the
unified diff under review: the whole branch against the default branch. Only if
that fails, or it and `git diff HEAD` both print nothing, run
`git diff main...HEAD`, with the default branch's name in place of `main` if it
has another (`git branch -a` lists the branches), or `git diff HEAD~1` if you
can't tell the base. Three forms need permission, so never write them:
`@{upstream}` or `@{u}` next to `..` or `...`, commands grouped in parentheses,
and shell variables such as `$?`. If there are
uncommitted changes, or the range diff is empty, also run `git diff HEAD` and
include the working-tree changes in scope — the review often runs before the
commit. If a PR number, branch name, or file path was passed as an argument,
review that target instead. Treat this diff as the review scope.

## Phase 1 — Review (4 cleanup agents in parallel)

Launch **4 independent review agents** via the Agent tool, all in a
single message so they run concurrently. Pass each agent the diff and one of
the four angles below. Each returns its findings with `file`, `line`, a
one-line `summary`, and the concrete cost (what is duplicated, wasted, or
harder to maintain).

### Reuse

Flag new code that re-implements something the codebase
already has — Grep shared/utility modules and files adjacent to the change,
and name the existing helper to call instead.

### Simplification

Flag unnecessary complexity the diff adds: redundant or derivable state,
copy-paste with slight variation, deep nesting, dead code left behind. Name
the simpler form that does the same job.

### Efficiency

Flag wasted work the diff introduces: redundant computation or repeated I/O,
independent operations run sequentially, blocking work added to startup or
hot paths. Also flag long-lived objects built from closures or captured
environments — they keep the entire enclosing scope alive for the object's
lifetime (a memory leak when that scope holds large values); prefer a
class/struct that copies only the fields it needs. Name the cheaper
alternative.

### Altitude

Check that each change fixes the root cause at the right depth rather than
patching a symptom with a fragile bandaid. Special cases layered on shared
infrastructure are a sign the fix isn't deep enough — prefer the simpler, more
general change to the underlying mechanism over adding special cases, and name
that change.

## Phase 2 — Report or apply the fixes

Wait for all four agents to complete and dedup findings that point at the same
line or mechanism.

With `--no-fix`, drop any finding that you judge to be a false positive, and
report each remaining one with its `file`, `line`, `summary`, cost and the
change it names. Mark a finding whose fix would change intended behavior or
require changes well outside the reviewed diff. Finish with a brief summary
(or confirm the code was already clean).

With `--fix`, fix each remaining finding directly. Skip any finding whose
fix would change intended behavior, require changes well outside the reviewed
diff, or that you judge to be a false positive — note the skip rather than
arguing with it. Finish with a brief summary of what was fixed and what was
skipped (or confirm the code was already clean).

## Single agent mode

If the Agent tool isn't available in this context, the 4-agent fan-out can't
run. Change the phases above as follows:

- **Phase 1**: Instead of launching agents, review the diff against each angle
  in turn yourself, in this same context, in one pass. Do not skip an angle
  for lack of fan-out. Note each finding with the same `file`, `line`,
  `summary` and cost.
- **Phase 2**: There are no agents to wait for; start from the dedup, with
  either option. State clearly in your summary that this was a single-pass
  review done without the Agent tool, not the full 4-agent fan-out, so
  whoever reads it isn't misled about what actually ran.
