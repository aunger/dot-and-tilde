Some sessions have a gh with no `pr diff` command. Only if gh itself says so, run this in its place, alone too:

```
gh api repos/{{REPO}}/pulls/{{NUMBER}} -H 'Accept: application/vnd.github.diff'
```
