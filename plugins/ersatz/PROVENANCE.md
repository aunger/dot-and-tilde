# Provenance

Where each member of this plugin came from, and how it differs from the Claude Code built-in it copies.

## `simplify`

[`skills/simplify/SKILL.md`](skills/simplify/SKILL.md) copies the built-in `/simplify` skill.

### Source

Claude Code 2.1.340, the `next` tag on npm on 2026-12-09.
`npm install @anthropic-ai/claude-code@2.1.340` installed it on Linux x64, where the package is a wrapper around a native binary (`bin/claude.exe`, SHA-256 `cbb5466c580f0d0dbff671571eba215867736d43af8e7b894446fd4393aac5b4`).

### How it was obtained

The binary holds the skill as fragments that it assembles when the skill runs, not as one text, so the text was captured from the request the binary sends.
`claude -p /simplify` ran in a scratch git repository with uncommitted changes, with `ANTHROPIC_BASE_URL` pointing at a local stub that recorded each request to the Messages API and answered with a minimal reply.
The skill's text is the user message that request carries.

Two inputs were found to change that text:

- **Whether the Agent tool is available.** With it, the text fans the review out to four agents. With `--disallowedTools Agent`, it does the four angles in one pass itself, and says so in its summary.
- **Arguments.** Any text after `/simplify` adds a first line, ``Review target: `<arguments>` ``, and the rest of the text is unchanged.

Permission modes `default`, `acceptEdits`, `plan` and `bypassPermissions`, removing the Bash tool or the Edit and Write tools, and choosing the Sonnet model left the text unchanged.
Server-side feature flags could not be tested against the stub, so a variant gated by one would not have shown up.
The `description` in the frontmatter is the built-in's description, found as a string in the binary.

### Modifications

- **One file for both modes.** `SKILL.md` keeps the fan-out text and ends with a "Single agent mode" section listing what changes when the Agent tool isn't available.
  That section carries over the substance of the built-in's single-pass text.
- **`--fix` and `--no-fix`.** The built-in always edits the code it reviews, and has no options: it reads any argument as the review target.
  This skill takes `--fix` to apply the fixes as the built-in does, and `--no-fix`, the default, to leave the code under review as it is and report each finding with the change it names.
  The description, the first line, the introduction and Phase 2 say so, and an "Options" section and an `argument-hint` are added.
- **The skill's name.** The first line names the command `/ersatz:simplify`, the name the plugin gives it.
