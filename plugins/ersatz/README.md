# ersatz

Lightly modified versions of tools built into the Claude Code harness.
[PROVENANCE.md](PROVENANCE.md) says where each came from and how it differs from the built-in.

| Skill | Use it when |
| --- | --- |
| [`simplify`](skills/simplify/SKILL.md) | Reviewing changed code for reuse, simplification, efficiency and altitude cleanups. Reports findings unless passed `--fix`. |
| [`code-review`](skills/code-review/SKILL.md) | Reviewing a diff, pull request or merge request for bugs, at an effort level from `low` to `max`, with `--fix`, `--comment` and `--max-findings`. A script assembles the built-in's prompt for each run. |
