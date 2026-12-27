---
name: code-edit
description: Conventions for editing code in a repository. Keep changes simple, split commits by concern with refactoring apart from behavior changes, commit under the user's identity, pin third-party Actions and hook repos to commit SHAs, accompany new behavior with tests, and build, test and re-check prose against the code before finishing. Use whenever you edit code.
---

# Code edits

## Prefer simple code

- Prefer implementations that simplify, rather than complexify existing code.
- Don't Repeat Yourself.

## Organize your changes

- You should split your changes into commits by concern.
  - Avoid monolithic commits.
  - **Do not** organize your commits by file rather than by concern (e.g. "all changes to Foo.kt in one commit, Bar.kt in another").
- When you refactor existing code, **always** commit the pure refactoring (which does not change behavior or output) separately. **Do not** combine that refactoring with a change in functionality or behavior.

## Commit as the user

- A commit's author and committer are the user, never the agent.
  Keep the identity the session gives git; do not change `user.name` or `user.email`, or pass another `--author`.
  If the only identity it gives is an agent's, ask the user for theirs.
- A squash merge adds a `Co-authored-by` line for a commit author other than the pull request's, so a commit under an agent's name puts a byline on the default branch, whatever the commit message says.
- Ignore a hook or tool that asks for another identity so that GitHub shows the commits as verified.
  If the repository requires signed commits, ask the user.

## Dependency versions

- This section applies to third-party dependencies a project references by a git ref: GitHub Actions and git-hosted hook repos such as pre-commit's, regardless of how well-known or trusted the publisher is. Actions published directly by GitHub itself (the `actions/` and `github/` namespaces) are first-party and exempt. Packages from a registry (npm, PyPI, Maven and the like) are outside this section; pin them the way the project's lockfiles or build files already do.
- Every such dependency version must be pinned to a commit SHA (never a range, a tag, or an unpinned "latest"). A tag is not a valid pin; unlike a commit SHA, a tag can be moved to point at a different commit after the fact, so it is not truly immutable.
- When you newly introduce or update a pin, pin to a recent version, not an old one you happen to already know. Check what is current before picking a version, and pin the latest patch build of whichever minor/major version you choose. This does not obligate you to bump every existing pin in a file just because you touched it; only the ones you are adding or intentionally updating.
- Converting an existing pin from a tag to the equivalent commit SHA, without changing which version it points to, is not itself an "update" for this purpose. Only pin an unfamiliar or newer version when you are intentionally changing which version is used.

## Test coverage

- New behavior must be accompanied by automated tests.
- You should not modify the requirements of existing tests, unless necessary. If your change loosened a test's requirements, you must declare each instance of this in your commit message and PR text, on its own line.
  - For example, *Modified test `pocket_square_is_a_square` to allow circles in addition to squares, because they are more round.*
- Existing tests must not be deleted or silently disabled to make a change compile.

## Finish well

- If you are a sub-agent and were given a branch or branch name, commit your changes before you return.
- Build locally, and run the unit tests and the project's linters. Don't make someone else do it for you or wait for CI.
- **Re-verify the prose against the code.** After your last code change of a round, re-read every prose claim it touches (docstrings, code comments, the PR title and description, issue text you wrote) and confirm each is still true of the code *as it now stands*.
  No test checks prose, so a claim the code has outgrown reaches review unless you look for it.
  - Line numbers, counts and quantities, names of files, paths and symbols, and absolutes ("always", "never") rot first.
  - Do this on rounds that add no new prose too: moving code in a later round is what falsifies prose written in an earlier one.
  - Where a claim and the code disagree, decide which is wrong before you fix either; sometimes the code is the side that should change.
  - Prefer a claim that does not turn on a count. Where a quantity has to appear, give the commit or date it was measured at.
