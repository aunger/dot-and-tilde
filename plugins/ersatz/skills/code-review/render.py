#!/usr/bin/env python3
"""Print the code-review instructions for one run, assembled from parts/.

Claude Code builds its /code-review prompt at run time from the effort level,
the options, the review target and the repository. This script does the same
from prompts captured from Claude Code (PROVENANCE.md in the plugin root says
how), so that what it prints for a given run is the text the built-in sends.

    render.py [--no-agent] [--session-effort LEVEL]
              [--last-level LEVEL] [--last-max-findings N|all]
              [--no-git] -- ARGUMENTS...

ARGUMENTS are what the user typed after the command, as one string or several.
"""

import argparse
import os
import re
import subprocess
import sys

PARTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "parts")

LEVELS = ("low", "medium", "high", "xhigh", "max")
# The body each level uses and its usual limit on findings. Claude Code
# 2.1.340 sends the high body for medium.
BODY = {"low": "low", "medium": "high", "high": "high", "xhigh": "xhigh", "max": "max"}
USUAL_LIMIT = {"low": 4, "high": 10, "xhigh": 15, "max": 15}
# The most findings the "Target at least" line asks for, where a body has one.
FLOOR = {"high": 5, "xhigh": 7}

NOTE_ULTRA = (
    "(ultra (cloud review) isn't available in this environment — see "
    "https://code.claude.com/docs/en/ultrareview. Falling back to a local "
    "max-effort review.)"
)
NOTE_LAST_LEVEL = (
    "(No effort level given — reusing {level}, the level the user typed last "
    "time. Open your report with one short line telling the user this, and "
    "that typing a level (for example `/code-review high`) changes it; that "
    "opening line reaches them with the findings.)"
)
MAX_IGNORED = (
    "`--max-findings` was ignored: type a whole number above zero, `all`, or "
    "`default` after it. "
)
MAX_USUAL = (
    "Using the usual limit. Open your report with one short line telling the "
    "user this; that opening line reaches them with the findings."
)
MAX_LAST_NUMBER = (
    "Reporting up to {n} {noun}, the limit the user set last time with "
    "`--max-findings`. "
)
MAX_LAST_ALL = (
    "Reporting every finding, as the user chose last time with "
    "`--max-findings all`. "
)
MAX_LAST_TAIL = (
    "Open your report with one short line telling the user this, and that "
    "passing `--max-findings default` goes back to the usual limit; that "
    "opening line reaches them with the findings."
)
FIX_ONLY = (
    " Apply a fix only to a file that already has the diff's added lines, "
    "and list every other finding as skipped."
)

GITHUB_COM_PULL = re.compile(
    r"^https?://((?:www\.)?github\.com)/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#].*)?$"
)
OTHER_HOST_PULL = re.compile(
    r"^https?://([^/\s]+)/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#].*)?$"
)
GITLAB_MERGE_REQUEST = re.compile(
    r"^(https?://[^/\s]+/[^?#\s]+?)/-/merge_requests/(\d+)(?:[/?#].*)?$"
)
# The built-in reads a remote as gitlab.com's when it is a URL with a lower-case
# http, https, ssh or git scheme, any user and any port, or a git@host: address,
# and the host is gitlab.com or www.gitlab.com in any letter case.
GITLAB_COM_REMOTE = re.compile(
    r"^(?:(?:https?|ssh|git)://(?:[^@/]*@)?(?i:(?:www\.)?gitlab\.com)(?::\d+)?/"
    r"|git@(?i:(?:www\.)?gitlab\.com):)")


def part(name, **values):
    with open(os.path.join(PARTS, name + ".md"), encoding="utf-8") as f:
        text = f.read().strip("\n")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def parse_max_findings(value):
    """Return "default", "all", a whole number above zero, or None if invalid."""
    lowered = value.lower()
    if lowered in ("default", "all"):
        return lowered
    if re.fullmatch(r"\d+", value) and int(value) > 0:
        return int(value)
    return None


def parse_arguments(words):
    """Split what the user typed into level, options and target."""
    fix = comment = False
    max_findings = "unset"  # "unset", "ignored", "default", "all" or a number
    rest = []
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if word == "--fix":
            fix = True
        elif word == "--comment":
            comment = True
        elif word == "--max-findings":
            if i < len(words) and not words[i].startswith("--"):
                max_findings = parse_max_findings(words[i]) or "ignored"
                i += 1
            else:
                max_findings = "ignored"
        elif word.startswith("--max-findings="):
            max_findings = parse_max_findings(word.split("=", 1)[1]) or "ignored"
        else:
            rest.append(word)
    level, ultra = None, False
    if rest and rest[0].lower() in LEVELS:
        level = rest.pop(0).lower()
    elif rest and rest[0].lower() == "ultra":
        rest.pop(0)
        level, ultra = "max", True
    target = " ".join(rest)
    if target.startswith("#"):
        target = target[1:]
    return level, ultra, fix, comment, max_findings, target


# What the instructions call a request on each host.
NOUN = {"github": "pull request", "gitlab": "merge request"}


def glab_note(number=None, project=None):
    """The command the GitLab comment section names for posting a note."""
    args = "".join(" " + a for a in (number, project and "-R " + project) if a)
    note = '`glab mr note%s -m "<body>"`' % args
    return note if project else note + " from inside that project's checkout"


def read_target(target, gitlab_repo):
    """Describe a pull or merge request named by the target's first word."""
    first = target.split(" ", 1)[0] if target else ""
    if re.fullmatch(r"\d+", first) and not gitlab_repo:
        return {
            "host": "github", "other_repo": False,
            "what": "GitHub pull request " + first,
            "command": "gh pr diff " + first,
            "api": ("{owner}/{repo}", first),
        }
    number = re.fullmatch(r"!?(\d+)", first)
    if number and (first.startswith("!") or gitlab_repo):
        n = number.group(1)
        return {
            "host": "gitlab", "other_repo": False,
            "what": "GitLab merge request " + n,
            "command": "glab mr diff " + n,
            "note": glab_note(n),
        }
    match = GITHUB_COM_PULL.match(first)
    if match:
        host, owner, repo, n = match.groups()
        return {
            "host": "github", "other_repo": True,
            "what": "GitHub pull request https://%s/%s/%s/pull/%s" % (host, owner, repo, n),
            "command": "gh pr diff %s -R %s/%s" % (n, owner, repo),
            "api": ("%s/%s" % (owner, repo), n),
        }
    match = GITLAB_MERGE_REQUEST.match(first)
    if match:
        project, n = match.groups()
        return {
            "host": "gitlab", "other_repo": True,
            "what": "GitLab merge request " + n,
            "command": "glab mr diff %s -R %s" % (n, project),
            "note": glab_note(n, project),
        }
    match = OTHER_HOST_PULL.match(first)
    if match:
        url = "https://%s/%s/%s/pull/%s" % match.groups()
        return {
            "host": "github", "other_repo": True,
            "what": "GitHub pull request " + url,
            "command": "gh pr diff " + url,
        }
    return None


def target_block(target, request, fix, comment):
    out = ["Review target: `%s`" % target]
    if request:
        values = {"WHAT": request["what"], "CMD": request["command"]}
        out.append(part(
            "target",
            OTHER_REPO=", or of another repository" if request["other_repo"] else "",
            FIX_ONLY=FIX_ONLY if fix else "",
            **values))
        if "api" in request:
            out.append(part("target-gh-api", REPO=request["api"][0], NUMBER=request["api"][1]))
        if request["other_repo"] or fix:
            out.append(part("target-failed-stop", **values))
        elif comment:
            out.append(part("target-failed-comment", **values))
        else:
            out.append(part("target-failed-review-branch", NOUN=NOUN[request["host"]], **values))
        out.append(part("target-quoted-words"))
    return out


def limit_values(body, limit):
    """Fill-ins for the places a body names the limit on findings."""
    if limit == "all":
        floor = FLOOR.get(body)
        label, low_count = "all findings", "**every finding**"
        size = "with one object for every finding that survives, no maximum"
        keep = "Keep every finding that survives. There is no maximum. "
    else:
        floor = min(FLOOR[body], max(1, limit // 2)) if body in FLOOR else None
        noun = "finding" if limit == 1 else "findings"
        label = "≤%d %s" % (limit, noun)
        low_count = "at most **%d %s**" % (limit, noun)
        size = "of at most %d %s" % (limit, "object" if limit == 1 else "objects")
        keep = "If more than %d survive, keep the %d most\nsevere. " % (limit, limit)
    values = {"LIMIT_LABEL": label, "LOW_COUNT": low_count, "ARRAY_SIZE": size, "KEEP": keep}
    if floor:
        values["FLOOR"] = "%d %s" % (floor, "finding" if floor == 1 else "findings")
    return values


def render(words, agent=True, session_effort=None, last_level=None,
           last_max_findings=None, gitlab_repo=False, review_md=None):
    """Return the instructions for one run.

    review_md is None, "not followed", or (commit, file name) for a REVIEW.md
    on the default branch.
    """
    level, ultra, fix, comment, max_findings, target = parse_arguments(words)
    notes = []
    if ultra:
        notes.append(NOTE_ULTRA)
    if level is None and last_level:
        level = last_level
        notes.append(NOTE_LAST_LEVEL.format(level=level))
    if level is None:
        level = session_effort if session_effort in LEVELS else "high"
    body = BODY[level]

    if max_findings in ("unset", "ignored") and last_max_findings:
        limit = last_max_findings
        last = MAX_LAST_ALL if limit == "all" else MAX_LAST_NUMBER.format(
            n=limit, noun="finding" if limit == 1 else "findings")
        ignored = MAX_IGNORED if max_findings == "ignored" else ""
        notes.append("(" + ignored + last + MAX_LAST_TAIL + ")")
    elif max_findings == "ignored":
        limit = USUAL_LIMIT[body]
        notes.append("(" + MAX_IGNORED + MAX_USUAL + ")")
    elif max_findings in ("unset", "default"):
        limit = USUAL_LIMIT[body]
    else:
        limit = max_findings

    request = read_target(target, gitlab_repo)
    if target:
        notes.extend(target_block(target, request, fix, comment))

    if body == "max" and not agent:
        body = "max-no-agent"
    out = "".join(note + "\n\n" for note in notes)
    out += part(body, **limit_values(body.replace("-no-agent", ""), limit)) + "\n"

    # A REVIEW.md belongs to this checkout, so a review of another
    # repository's pull or merge request leaves it out.
    if review_md and not (request and request["other_repo"]):
        if review_md == "not followed":
            out += "\n" + part("review-md-not-followed") + "\n"
        else:
            out += "\n" + part("review-md", COMMIT=review_md[0], NAME=review_md[1]) + "\n"
    if comment:
        host = request["host"] if request else ("gitlab" if gitlab_repo else "github")
        if host == "gitlab":
            note = request["note"] if request else glab_note()
            out += "\n\n" + part("comment-gitlab", GLAB_NOTE=note) + "\n"
        else:
            out += "\n\n" + part("comment-github") + "\n"
    if fix:
        out += "\n\n" + part("fix") + "\n"
    return out


def git(*args):
    try:
        done = subprocess.run(("git",) + args, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def root_review_md(commit):
    """The name of REVIEW.md at the root of a commit, in whatever letter case."""
    names = git("ls-tree", "--full-tree", "--name-only", commit)
    for name in (names or "").splitlines():
        if name.lower() == "review.md":
            return name
    return None


def inspect_repository():
    """Read what the instructions depend on from the repository in the current directory."""
    remotes = (git("remote") or "").split()
    remote = "origin" if "origin" in remotes else (remotes[0] if remotes else None)
    url = git("remote", "get-url", remote) if remote else None
    gitlab_repo = bool(url and GITLAB_COM_REMOTE.match(url))

    review_md = None
    default_branch = git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD^{commit}")
    if default_branch:
        name = root_review_md(default_branch)
        if name:
            review_md = (default_branch, name)
    elif root_review_md("HEAD"):
        review_md = "not followed"
    return gitlab_repo, review_md


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-agent", action="store_true",
                        help="the Agent tool is not available to the reviewer")
    parser.add_argument("--session-effort", default=os.environ.get("CLAUDE_EFFORT"),
                        help="the session's effort level, used when no level is typed")
    parser.add_argument("--last-level", choices=LEVELS,
                        help="the level the user typed last time in this session")
    parser.add_argument("--last-max-findings", type=parse_max_findings,
                        help="the --max-findings the user set last time in this session")
    parser.add_argument("--no-git", action="store_true",
                        help="do not read the repository in the current directory")
    parser.add_argument("arguments", nargs="*")
    options = parser.parse_args(argv)
    if options.last_max_findings == "default":
        options.last_max_findings = None
    words = " ".join(options.arguments).split()
    gitlab_repo, review_md = (False, None) if options.no_git else inspect_repository()
    sys.stdout.write(render(
        words, agent=not options.no_agent, session_effort=options.session_effort,
        last_level=options.last_level, last_max_findings=options.last_max_findings,
        gitlab_repo=gitlab_repo, review_md=review_md))


if __name__ == "__main__":
    main(sys.argv[1:])
