#!/usr/bin/env python3
"""
Check that a pull request is a single commit with a standard commit message.

The message format is:

    KEY-N[ KEY-N...] <summary of what the change does>

    <optional free-form body>

    PR-URL: https://www.github.com/<owner>/<repo>/pull/<N>
    Co-Authored-By: Name <email>        (optional; any other trailers too)

On a pull_request event the check requires exactly one commit, with one
parent, whose message follows the format and whose subject equals the PR
title. On a merge_group event it checks every commit about to land: one
parent, the format plus GitHub's " (#N)" suffix, and the trailer block.

Only the Python standard library and git are used. See README.md.
"""

import json
import os
import re
import subprocess
import sys
import typing
import urllib.request

# A key is a whole word: CVE-2026-0994 is not a key because "CVE-2026" is
# followed by "-", not by a space.
KEY_RE = re.compile(r"[A-Z][A-Z0-9]*-[1-9][0-9]*")
MERGED_SUFFIX_RE = re.compile(r"^(?P<subject>.*) \(#(?P<number>[1-9][0-9]*)\)$")
TRAILER_LINE_RE = re.compile(r"^(?P<key>[A-Za-z0-9][A-Za-z0-9-]*): ?(?P<value>.*)$")
LEGACY_PR_LINE_RE = re.compile(r"^PR URL: ")
PR_LINE_RE = re.compile(r"^PR[- ]URL:", re.IGNORECASE)

PR_URL = "pr-url"
# Any trailer key is allowed in the block. These are the keys older tools
# wrote in separate paragraphs, which accept-legacy-pr-url mode joins.
LEGACY_BLOCK_TRAILERS = {PR_URL, "co-authored-by", "signed-off-by"}

FORMAT_HELP = """\
```
KEY-N[ KEY-N...] <summary of what the change does>

<optional free-form body>

PR-URL: https://www.github.com/<owner>/<repo>/pull/<N>
Co-Authored-By: Name <email>        (optional; any other trailers too)
```"""


class Violation(typing.NamedTuple):
    problem: str
    fix: str


class Commit(typing.NamedTuple):
    sha: str
    parents: int
    message: str


#
# Message parsing
#


def split_message(message: str) -> list[str]:
    """Split a message into lines, dropping trailing blank lines."""
    lines = message.replace("\r\n", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def paragraphs(lines: list[str]) -> list[list[str]]:
    """Group lines into paragraphs separated by blank lines."""
    result: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line)
        elif current:
            result.append(current)
            current = []
    if current:
        result.append(current)
    return result


def is_legacy_block_line(line: str) -> bool:
    match = TRAILER_LINE_RE.match(line)
    return bool(match) and match.group("key").lower() in LEGACY_BLOCK_TRAILERS


def normalize_legacy(lines: list[str]) -> list[str]:
    """
    Turn what older tools write into the current form, for
    accept-legacy-pr-url mode:

    - "PR URL: <url>" becomes "PR-URL: <url>". The space in the old key
      stops git from parsing the line as a trailer.
    - Trailer paragraphs at the end of the message are joined into one
      block. Older tools put "PR URL:" and the Co-Authored-By lines in
      separate paragraphs. Only PR-URL, Co-Authored-By and Signed-off-by
      paragraphs are joined, so a body paragraph that looks like a trailer
      stays in the body.
    """
    def modern(line: str) -> str:
        return LEGACY_PR_LINE_RE.sub("PR-URL: ", line)

    paras = paragraphs(lines)
    tail: list[list[str]] = []
    # Never treat the subject paragraph as trailers.
    while len(paras) > 1 and all(is_legacy_block_line(modern(line)) for line in paras[-1]):
        tail.insert(0, paras.pop())
    if not tail:
        return lines
    # Only the trailing block is rewritten, so error messages about the
    # body still quote what the author wrote.
    rebuilt: list[str] = []
    for para in paras:
        rebuilt.extend(para)
        rebuilt.append("")
    rebuilt.extend(modern(line) for para in tail for line in para)
    return rebuilt


def git_trailers(message: str) -> list[tuple[str, str]]:
    """Return the trailers git parses from a message, as (key, value)."""
    output = subprocess.run(
        ["git", "interpret-trailers", "--parse"],
        input=message,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    trailers = []
    for line in output.splitlines():
        key, _, value = line.partition(":")
        trailers.append((key.strip(), value.strip()))
    return trailers


def check_subject_text(subject: str) -> list[Violation]:
    """Check "KEY-N[ KEY-N...] <summary>" (without any (#N) suffix)."""
    fix = (
        "Start the subject with the Jira key or keys, separated by single "
        "spaces, then a space and a summary of what the change does, for "
        "example `DLPX-123 DLPX-456 Fix the startup race`."
    )
    tokens = subject.split(" ")
    keys = 0
    while keys < len(tokens) and KEY_RE.fullmatch(tokens[keys]):
        keys += 1
    if keys == 0:
        return [Violation(f"The subject `{subject}` doesn't start with a Jira key.", fix)]
    summary = " ".join(tokens[keys:])
    if not summary.strip():
        return [Violation(f"The subject `{subject}` has no summary after the Jira keys.", fix)]
    if summary != summary.lstrip():
        return [Violation(f"The subject `{subject}` has more than one space after a Jira key.", fix)]
    return []


def check_message_body(
    lines: list[str],
    repository: str,
    pr_number: int,
    accept_legacy: bool,
) -> list[Violation]:
    """Check everything after the subject line: blank line 2 and trailers."""
    violations = []
    if len(lines) > 1 and lines[1].strip():
        violations.append(
            Violation(
                "The second line of the commit message isn't blank.",
                "Leave a blank line after the subject.",
            )
        )

    if accept_legacy:
        lines = normalize_legacy(lines)
    paras = paragraphs(lines)
    expected_url = f"https://www.github.com/{repository}/pull/{pr_number}"
    missing = Violation(
        "The commit message doesn't end with a trailer block containing `PR-URL:`.",
        f"End the message with a blank line, then `PR-URL: {expected_url}`, "
        "then any other trailers such as `Co-Authored-By:`, with no blank "
        "lines between them.",
    )
    if len(paras) < 2:
        return violations + [missing]

    block = paras[-1]
    for para in paras[1:-1]:
        for line in para:
            if PR_LINE_RE.match(line):
                violations.append(
                    Violation(
                        f"`{line}` appears in the body, outside the trailer block.",
                        "Keep exactly one PR-URL line, in the trailer block at the end of the message.",
                    )
                )

    if not any(PR_LINE_RE.match(line) for line in block):
        return violations + [missing]
    legacy_lines = [line for line in block if LEGACY_PR_LINE_RE.match(line)]
    if legacy_lines:
        violations.append(
            Violation(
                "The trailer block uses the old `PR URL:` spelling.",
                f"Write `PR-URL: {expected_url}` (with a hyphen). git can't parse "
                "a trailer whose key contains a space.",
            )
        )
        return violations
    bad_lines = [line for line in block if not TRAILER_LINE_RE.match(line)]
    if bad_lines:
        violations.append(
            Violation(
                "The last paragraph has lines that aren't trailers: "
                + ", ".join(f"`{line}`" for line in bad_lines),
                "Make the last paragraph only `Key: value` trailer lines.",
            )
        )
        return violations

    message = "\n".join(lines) + "\n"
    parsed = git_trailers(message)
    if len(parsed) != len(block):
        violations.append(
            Violation(
                "git doesn't parse the last paragraph as a trailer block "
                "(checked with `git interpret-trailers --parse`).",
                "Make the last paragraph only `Key: value` trailer lines.",
            )
        )
        return violations

    pr_urls = [value for key, value in parsed if key.lower() == PR_URL]
    if not pr_urls:
        violations.append(missing)
    elif len(pr_urls) > 1:
        violations.append(
            Violation(
                f"The trailer block has {len(pr_urls)} `PR-URL:` lines.",
                f"Keep exactly one: `PR-URL: {expected_url}`.",
            )
        )
    else:
        url_re = re.compile(
            rf"https://(www\.)?github\.com/{re.escape(repository)}/pull/{pr_number}",
            re.IGNORECASE,
        )
        if not url_re.fullmatch(pr_urls[0]):
            violations.append(
                Violation(
                    f"`PR-URL: {pr_urls[0]}` doesn't point at this pull request.",
                    f"Use `PR-URL: {expected_url}`.",
                )
            )
    return violations


#
# Pull request and merge queue checks
#


def check_pull_request(
    title: str,
    commits: list[Commit],
    commit_count: int,
    repository: str,
    pr_number: int,
    accept_legacy: bool,
) -> list[Violation]:
    violations = []
    if commit_count != 1:
        merges = sum(1 for commit in commits if commit.parents > 1)
        fix = "Squash the branch into a single commit and force-push it."
        if merges:
            fix += (
                f" {merges} of the commits are merges: to bring the branch up to "
                "date, rebase it (GitHub's \"Update with rebase\", or "
                "`git pull --rebase`) instead of merging the base branch in."
            )
        violations.append(Violation(f"The pull request has {commit_count} commits, not 1.", fix))
        title_violations = check_subject_text(title.rstrip())
        return violations + [
            Violation(f"PR title: {v.problem}", v.fix) for v in title_violations
        ]

    commit = commits[0]
    if commit.parents != 1:
        violations.append(
            Violation(
                "The commit is a merge commit.",
                "Rebase the branch onto the base branch instead of merging, "
                "so the pull request is one ordinary commit.",
            )
        )

    lines = split_message(commit.message)
    subject = lines[0] if lines else ""
    if subject != subject.rstrip():
        violations.append(
            Violation(
                "The commit subject has trailing whitespace.",
                "Remove the trailing whitespace from the subject.",
            )
        )
    subject = subject.rstrip()
    suffixed = MERGED_SUFFIX_RE.match(subject)
    if suffixed:
        violations.append(
            Violation(
                "The commit subject ends with ` (#N)`.",
                "Remove the ` (#N)` suffix: GitHub adds it when the pull request merges.",
            )
        )
    violations += check_subject_text(subject)
    violations += check_message_body(lines, repository, pr_number, accept_legacy)
    # A subject that differs from the title only by its (#N) suffix is
    # already reported above.
    if title.rstrip() not in (subject, suffixed and suffixed.group("subject")):
        violations.append(
            Violation(
                f"The PR title `{title.rstrip()}` doesn't match the commit subject `{subject}`.",
                "Make the PR title and the commit subject the same.",
            )
        )
    return violations


def check_merge_group(commits: list[Commit], repository: str, accept_legacy: bool) -> list[Violation]:
    violations = []
    if not commits:
        return [
            Violation(
                "The merge group has no commits to check.",
                "Check the merge queue settings of this repository.",
            )
        ]
    settings_fix = (
        "Check the repository settings this check depends on: the merge "
        "queue's merge method is squash, \"Require linear history\" is on, "
        "and the squash commit title is the commit or PR title."
    )
    for commit in commits:
        prefix = f"Commit {commit.sha[:12]}: "
        if commit.parents != 1:
            violations.append(Violation(prefix + "it is a merge commit.", settings_fix))
        lines = split_message(commit.message)
        subject = lines[0] if lines else ""
        match = MERGED_SUFFIX_RE.match(subject)
        if not match:
            violations.append(Violation(prefix + f"the subject `{subject}` doesn't end with ` (#N)`.", settings_fix))
            continue
        number = int(match.group("number"))
        violations += [
            Violation(prefix + v.problem, v.fix)
            for v in check_subject_text(match.group("subject"))
            + check_message_body(lines, repository, number, accept_legacy)
        ]
    return violations


#
# GitHub I/O
#


def github_get(path: str) -> typing.Any:
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(
        f"{api}{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def to_commit(data: dict) -> Commit:
    return Commit(sha=data["sha"], parents=len(data["parents"]), message=data["commit"]["message"])


def run_checks(event_name: str, event: dict, repository: str, accept_legacy: bool) -> list[Violation]:
    if event_name in ("pull_request", "pull_request_target"):
        number = event["pull_request"]["number"]
        # Read the pull request live rather than from the event payload, so
        # a re-run sees the current title.
        pr = github_get(f"/repos/{repository}/pulls/{number}")
        commits = [to_commit(c) for c in github_get(f"/repos/{repository}/pulls/{number}/commits?per_page=100")]
        return check_pull_request(pr["title"], commits, pr["commits"], repository, number, accept_legacy)
    if event_name == "merge_group":
        group = event["merge_group"]
        compare = github_get(f"/repos/{repository}/compare/{group['base_sha']}...{group['head_sha']}")
        return check_merge_group([to_commit(c) for c in compare["commits"]], repository, accept_legacy)
    return [
        Violation(
            f"This check doesn't support the `{event_name}` event.",
            "Call it only on `pull_request` and `merge_group` events.",
        )
    ]


def report(violations: list[Violation], help_text: str) -> str:
    """Return the Markdown report for the job summary and the log."""
    if not violations:
        return "### PR commit check passed\n\nThe commit follows the standard format.\n"
    out = ["### PR commit check failed", ""]
    for v in violations:
        out.append(f"- **{v.problem}**  \n  {v.fix}")
    out += ["", "The pull request must be one commit whose message follows this format:", "", FORMAT_HELP]
    if help_text.strip():
        out += ["", help_text.strip()]
    return "\n".join(out) + "\n"


def annotation(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main() -> int:
    event_name = os.environ["GITHUB_EVENT_NAME"]
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        event = json.load(f)
    accept_legacy = os.environ.get("ACCEPT_LEGACY_PR_URL", "true").lower() == "true"
    violations = run_checks(event_name, event, os.environ["GITHUB_REPOSITORY"], accept_legacy)

    text = report(violations, os.environ.get("HELP_TEXT", ""))
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    for v in violations:
        print(f"::error title=PR commit check::{annotation(v.problem + ' ' + v.fix)}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
