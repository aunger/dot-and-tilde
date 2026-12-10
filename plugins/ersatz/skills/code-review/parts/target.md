That target is {{WHAT}}, and its own diff is this review's scope. Get the diff with this command, run alone, with nothing chained, piped or redirected:

```
{{CMD}}
```

It replaces every `git diff` command that the instructions below give for gathering the diff. This checkout may be on another branch{{OTHER_REPO}}, and must stay as it is: before you lean on a file here for context, check that it already has the diff's added lines, and where it does not, judge from the diff alone and report nothing from that file. If you start subagents, give each one the diff itself and this warning: they see none of this.{{FIX_ONLY}}
