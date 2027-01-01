---
name: writing
description: Conventions for writing GitHub issue descriptions and comments for whoever picks the work up. Lead with evidence and say what was verified, cut what does not change what the reader does, record decisions with the options rejected, and make blocking relations and open questions explicit. Use when writing or editing an issue description or a comment.
---

# Writing Prose for issue descriptions and comments

Issues and comments are read by whoever picks the work up.
Write them for that reader.

A PR description is a different artifact and is not covered here.
After merge it is the repository's record of the change, so the narrative these rules cut is part of its value.
The `pr-creation` skill governs PR descriptions.

## Lead with evidence

State the finding, then the evidence for it: the command, its output, the code citation, the commit the check ran against.
A claim the reader cannot check is worth less than one they can.

Say which claims were verified and which were not.
An implementer needs to know where the ground stops.

## Write for the audience

Cut anything that does not change what the reader does.
No account of how the finding was made, no narration of the search, no remarks on the writing itself.

Never carry a correction's history into the text.
When a statement was wrong, replace it with the correct one and stop there.

## Record decisions so they read as decisions

Name the option chosen and the options rejected, each with its grounds.
An unexplained constraint is indistinguishable from an oversight a year later.

Keep a decision and its implementation in separate issues.
State what is in scope, and state what is deliberately not.

## Make relations explicit

Cross-reference a blocking relation from both sides.
Name what an issue unblocks, and the order the unblocked work should land in.

Leave genuine unknowns as open questions addressed to whoever picks the issue up.
Do not resolve them by guess.

## Mechanics

Follow the project's prose style rules; its `CLAUDE.md` or `AGENTS.md` names them.

Keep a link's URL to 147 characters or fewer.
As of 2027-01-01, longer ones in text that agents post have been stored with back-ticks around the URL, which breaks the link.

- Link to a file at a 7-character commit SHA, which is 33 characters shorter than the full one.
- If the URL is still too long, drop its line anchor and name the line in the text, or tell the user.
- Do not encode, split or redirect a URL to get it under the limit, which may be deliberate.

The limit is inferred from stored text, not documented, and it has differed before, so check the stored text of a long link; the response to a `gh api` write shows it.

Where the project installs the github-supplement plugin, post and edit through the GitHub MCP server's tools, not `curl` or `gh api`, wherever the server has a tool for the write.
The plugin's read-back hook checks the stored text of MCP writes only, so an alteration of text sent any other way goes unreported.
