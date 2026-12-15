# PR commit check

A required check that keeps the history of a branch readable: every pull
request lands as one commit whose subject names the Jira issue or issues it
addresses and says what the change does.

```
KEY-N[ KEY-N...] <summary of what the change does>

<optional free-form body>

PR-URL: https://www.github.com/<owner>/<repo>/pull/<N>
Co-Authored-By: Name <email>        (optional; any other trailers too)
```

## What it checks

On a `pull_request` event:

1. The pull request has exactly one commit, and it isn't a merge commit.
2. The subject is one or more Jira keys (`[A-Z][A-Z0-9]*-[1-9][0-9]*`),
   separated by single spaces, then a space and a summary. A key is a whole
   word, so `CVE-2026-0994` in a summary isn't a key.
3. The subject has no trailing whitespace and no ` (#N)` suffix. GitHub adds
   the suffix when the pull request merges.
4. The second line is blank.
5. The message ends with a git trailer block, as parsed by
   `git interpret-trailers --parse`, containing exactly one `PR-URL:` that
   points at this pull request. Other trailers, such as `Co-Authored-By:`
   or `Signed-off-by:`, are optional and any key is allowed. Every line of
   the last paragraph must be a trailer, so prose there is rejected.
6. The PR title equals the commit subject, ignoring trailing whitespace.

On a `merge_group` event, it checks every commit the merge queue is about to
land: one parent, the subject format plus ` (#N)`, and the trailer block,
with `PR-URL:` pointing at pull request N. This catches changes to the
repository settings the format depends on: the merge queue's merge method
must be squash, "Require linear history" must be on, and the squash commit
title must be the commit or PR title.

Every problem is reported in one run, with how to fix it, in the log and in
the job summary.

The check reads the pull request and its commits from the GitHub API, so it
needs no clone of the calling repository, and a re-run always sees the
current PR title.

## Usage

```yaml
name: PR commit check
on:
  pull_request:
    types: [opened, synchronize, reopened, edited, ready_for_review]
    branches: [develop, release, patch]
  merge_group:

jobs:
  commit-check:
    uses: delphix/actions/.github/workflows/pr-commit-check-workflow.yaml@master
    permissions:
      contents: read
      pull-requests: read
```

Include `edited` so the check runs again when the PR title changes.

The status check name to require in branch protection is
`<caller job id> / General GitHub PR Commit Style Checks`, for example
`commit-check / General GitHub PR Commit Style Checks`.

### Inputs

| Input                  | Default  | Description |
|------------------------|----------|-------------|
| `accept-legacy-pr-url` | `true`   | Also accept the old `PR URL:` spelling, and a `PR URL:` line in its own paragraph before the `Co-Authored-By:` lines. Set it to `false` once your tools write `PR-URL:`. |
| `help-text`            | `''`     | Markdown appended to the failure report, for example how to squash with your team's tools. |
| `actions-ref`          | `master` | The `delphix/actions` ref to run the check from. Leave it unset; it lets this repository test a change before it merges. |

## Compatibility

Callers use `@master` with no version pin, so a fix reaches every repository
at once. In exchange:

- The workflow path, the job name (it is the required status check name in
  every caller's branch protection), and existing inputs are never renamed or
  removed.
- New inputs get defaults that keep the old behavior. A change that could
  turn a passing pull request red ships behind a new input that callers opt
  into.
- Bug fixes that make the check accept a valid message, clearer error text,
  and refactors go straight to master.

## Testing

```console
$ python3 -m pytest pr-commit-check
```

On pull requests to this repository,
[`pr-commit-check-test.yaml`](../.github/workflows/pr-commit-check-test.yaml)
runs the unit tests, and runs the reusable workflow, at the pull request's
own version, against the pull request itself.
