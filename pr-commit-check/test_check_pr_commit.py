"""Unit tests for check_pr_commit.py. Run with: python3 -m pytest pr-commit-check"""

import json

import pytest

import check_pr_commit as c

REPO = "example-org/example-repo"
PR = 42
URL = f"https://www.github.com/{REPO}/pull/{PR}"
TITLE = "ABC-1 Fix the startup race"


def commit(message: str, parents: int = 1, sha: str = "a" * 40) -> c.Commit:
    return c.Commit(sha=sha, parents=parents, message=message)


def check(message: str, title: str = TITLE, parents: int = 1, count: int = 1, legacy: bool = False):
    return c.check_pull_request(title, [commit(message, parents)], count, REPO, PR, legacy)


def problems(violations) -> str:
    return "\n".join(v.problem for v in violations)


#
# Messages that pass
#


@pytest.mark.parametrize(
    "message,title",
    [
        (f"{TITLE}\n\nPR-URL: {URL}\n", TITLE),
        (f"{TITLE}\n\nA body paragraph.\n\nAnother one.\n\nPR-URL: {URL}\n", TITLE),
        (
            f"{TITLE}\n\nPR-URL: {URL}\nCo-Authored-By: A <a@example.com>\n"
            "Co-Authored-By: B <b@example.com>\nSigned-off-by: C <c@example.com>\n",
            TITLE,
        ),
        (f"ABC-1 DEF-22 Fix two things at once\n\nPR-URL: {URL}\n", "ABC-1 DEF-22 Fix two things at once"),
        # Key-like text after the keys is part of the summary.
        (f"ABC-1 CVE-2026-0994 bump protobuf\n\nPR-URL: {URL}\n", "ABC-1 CVE-2026-0994 bump protobuf"),
        # Without www., any case of the trailer key, CRLF line endings.
        (f"{TITLE}\n\npr-url: https://github.com/{REPO}/pull/{PR}\n", TITLE),
        (f"{TITLE}\r\n\r\nPR-URL: {URL}\r\n", TITLE),
        # A trailing newline in the PR title is ignored.
        (f"{TITLE}\n\nPR-URL: {URL}\n", TITLE + "\n"),
    ],
)
def test_valid(message, title):
    assert check(message, title) == []


#
# Commit count and merge commits
#


def test_multiple_commits():
    violations = c.check_pull_request(
        TITLE, [commit("x", 1), commit("y", 2), commit("z", 2)], 3, REPO, PR, False
    )
    assert "3 commits" in problems(violations)
    assert "2 of the commits are merges" in violations[0].fix
    assert len(violations) == 1


def test_multiple_commits_also_checks_title():
    violations = c.check_pull_request("Fix things", [commit("x"), commit("y")], 2, REPO, PR, False)
    assert "PR title: The subject `Fix things` doesn't start with a Jira key." in problems(violations)


def test_merge_commit():
    assert "merge commit" in problems(check(f"{TITLE}\n\nPR-URL: {URL}\n", parents=2))


#
# Subject
#


@pytest.mark.parametrize(
    "subject,expected",
    [
        ("Fix the startup race", "doesn't start with a Jira key"),
        ("abc-1 Fix it", "doesn't start with a Jira key"),
        ("ABC-01 Fix it", "doesn't start with a Jira key"),
        ("ABC-1", "has no summary"),
        ("ABC-1 DEF-2", "has no summary"),
        ("ABC-1  Fix it", "more than one space"),
        ("ABC-1:Fix it", "doesn't start with a Jira key"),
        ("[ABC-1] Fix it", "doesn't start with a Jira key"),
    ],
)
def test_bad_subject(subject, expected):
    assert expected in problems(check(f"{subject}\n\nPR-URL: {URL}\n", title=subject))


def test_merged_suffix_rejected():
    subject = f"{TITLE} (#{PR})"
    assert "ends with ` (#N)`" in problems(check(f"{subject}\n\nPR-URL: {URL}\n", title=subject))


def test_merged_suffix_not_also_reported_as_title_mismatch():
    # The usual case: the title has no suffix, the commit subject does.
    violations = check(f"{TITLE} (#{PR})\n\nPR-URL: {URL}\n", title=TITLE)
    assert problems(violations) == "The commit subject ends with ` (#N)`."


def test_trailing_whitespace_in_subject():
    assert "trailing whitespace" in problems(check(f"{TITLE} \n\nPR-URL: {URL}\n"))


def test_title_mismatch():
    violations = check(f"{TITLE}\n\nPR-URL: {URL}\n", title="ABC-1 Something else")
    assert problems(violations) == (
        f"The PR title `ABC-1 Something else` doesn't match the commit subject `{TITLE}`."
    )


#
# Second line and trailers
#


def test_second_line_not_blank():
    assert "second line" in problems(check(f"{TITLE}\nmore subject\n\nPR-URL: {URL}\n"))


@pytest.mark.parametrize(
    "message",
    [
        f"{TITLE}\n",
        f"{TITLE}\n\nJust a body.\n",
        # A body paragraph that happens to look like a trailer.
        f"{TITLE}\n\nNote: this is prose\n",
    ],
)
def test_missing_pr_url(message):
    violations = check(message)
    assert problems(violations) == (
        "The commit message doesn't end with a trailer block containing `PR-URL:`."
    )


def test_trailer_block_not_last():
    violations = check(f"{TITLE}\n\nPR-URL: {URL}\n\nA closing body paragraph.\n")
    assert "appears in the body" in problems(violations)
    assert "doesn't end with a trailer block" in problems(violations)


def test_wrong_pr_number():
    violations = check(f"{TITLE}\n\nPR-URL: https://www.github.com/{REPO}/pull/41\n")
    assert "doesn't point at this pull request" in problems(violations)


def test_wrong_repository():
    violations = check(f"{TITLE}\n\nPR-URL: https://www.github.com/other/repo/pull/{PR}\n")
    assert "doesn't point at this pull request" in problems(violations)


def test_two_pr_urls():
    assert "2 `PR-URL:` lines" in problems(check(f"{TITLE}\n\nPR-URL: {URL}\nPR-URL: {URL}\n"))


@pytest.mark.parametrize(
    "trailers",
    [
        "Fixes: #12",
        "Reviewed-by: R <r@example.com>",
        "Change-Id: I0123456789abcdef",
    ],
)
def test_any_other_trailer_allowed(trailers):
    assert check(f"{TITLE}\n\nPR-URL: {URL}\n{trailers}\n") == []
    assert check(f"{TITLE}\n\n{trailers}\nPR-URL: {URL}\n") == []


def test_prose_in_trailer_block():
    violations = check(f"{TITLE}\n\nPR-URL: {URL}\nthis line is prose\n")
    assert "aren't trailers: `this line is prose`" in problems(violations)


def test_pr_url_duplicated_in_body():
    violations = check(f"{TITLE}\n\nPR URL: {URL}\n\nPR-URL: {URL}\n")
    assert "appears in the body" in problems(violations)


#
# Legacy "PR URL:" spelling
#


def test_legacy_rejected_when_not_accepted():
    violations = check(f"{TITLE}\n\nPR URL: {URL}\n")
    assert problems(violations) == "The trailer block uses the old `PR URL:` spelling."


@pytest.mark.parametrize(
    "message",
    [
        # What git review writes today, with and without co-authors.
        f"{TITLE}\n\nPR URL: {URL}\n",
        f"{TITLE}\n\nPR URL: {URL}\n\nCo-Authored-By: A <a@example.com>\n",
        f"{TITLE}\n\nBody.\n\nPR URL: {URL}\nCo-Authored-By: A <a@example.com>\n",
        # The new spelling is always accepted.
        f"{TITLE}\n\nPR-URL: {URL}\n",
    ],
)
def test_legacy_accepted(message):
    assert check(message, legacy=True) == []


def test_legacy_does_not_merge_body_paragraphs():
    # A body paragraph that looks like a trailer isn't pulled into the block.
    violations = check(f"{TITLE}\n\nNote: prose\n\nPR URL: {URL}\n", legacy=True)
    assert violations == []


def test_legacy_errors_quote_what_the_author_wrote():
    violations = check(f"{TITLE}\n\nPR URL: {URL}\n\nA closing body paragraph.\n", legacy=True)
    assert f"`PR URL: {URL}` appears in the body" in problems(violations)


def test_legacy_split_block_rejected_in_strict_mode():
    violations = check(f"{TITLE}\n\nPR-URL: {URL}\n\nCo-Authored-By: A <a@example.com>\n")
    assert "appears in the body" in problems(violations)


#
# Merge queue
#


def merged(message: str, parents: int = 1) -> c.Commit:
    return commit(message, parents)


def test_merge_group_valid():
    commits = [
        merged(f"{TITLE} (#{PR})\n\nPR-URL: {URL}\n"),
        merged(f"DEF-2 Other change (#43)\n\nBody.\n\nPR-URL: https://github.com/{REPO}/pull/43\n"),
    ]
    assert c.check_merge_group(commits, REPO, False) == []


def test_merge_group_missing_suffix():
    violations = c.check_merge_group([merged(f"{TITLE}\n\nPR-URL: {URL}\n")], REPO, False)
    assert "doesn't end with ` (#N)`" in problems(violations)


def test_merge_group_merge_commit():
    violations = c.check_merge_group([merged(f"{TITLE} (#{PR})\n\nPR-URL: {URL}\n", parents=2)], REPO, False)
    assert "merge commit" in problems(violations)


def test_merge_group_pr_url_must_match_suffix():
    violations = c.check_merge_group([merged(f"{TITLE} (#7)\n\nPR-URL: {URL}\n")], REPO, False)
    assert "doesn't point at this pull request" in problems(violations)


def test_merge_group_concatenated_messages_rejected():
    # What the queue writes when the squash message concatenates several
    # commit messages: the trailers aren't one block at the end.
    message = f"{TITLE} (#{PR})\n\n* ABC-1 first\n\nPR-URL: {URL}\n\n* ABC-1 review fixes\n"
    assert c.check_merge_group([merged(message)], REPO, False) != []


def test_merge_group_empty():
    assert "no commits" in problems(c.check_merge_group([], REPO, False))


#
# Event handling and reporting
#


def test_run_checks_pull_request(monkeypatch):
    responses = {
        f"/repos/{REPO}/pulls/{PR}": {"title": TITLE, "commits": 1},
        f"/repos/{REPO}/pulls/{PR}/commits?per_page=100": [
            {"sha": "b" * 40, "parents": [{"sha": "c" * 40}], "commit": {"message": f"{TITLE}\n\nPR-URL: {URL}\n"}}
        ],
    }
    monkeypatch.setattr(c, "github_get", responses.__getitem__)
    event = {"pull_request": {"number": PR, "title": "a stale title"}}
    assert c.run_checks("pull_request", event, REPO, False) == []


def test_run_checks_merge_group(monkeypatch):
    path = f"/repos/{REPO}/compare/base...head"
    data = {"commits": [{"sha": "b" * 40, "parents": [{}], "commit": {"message": f"{TITLE} (#{PR})\n\nPR-URL: {URL}\n"}}]}
    monkeypatch.setattr(c, "github_get", {path: data}.__getitem__)
    event = {"merge_group": {"base_sha": "base", "head_sha": "head"}}
    assert c.run_checks("merge_group", event, REPO, False) == []


def test_run_checks_unsupported_event():
    assert "doesn't support the `push` event" in problems(c.run_checks("push", {}, REPO, False))


def test_main_writes_summary_and_fails(monkeypatch, tmp_path, capsys):
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({}))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("HELP_TEXT", "Ask in #help.")
    assert c.main() == 1
    text = summary.read_text()
    assert "PR commit check failed" in text and "Ask in #help." in text
    assert "::error title=PR commit check::" in capsys.readouterr().out


def test_report_passed():
    assert "passed" in c.report([], "")
