#!/usr/bin/env python3
"""
Jira JPD Monitor
Tracks status transitions and field value changes for a set of JPD issues.
Runs daily via GitHub Actions (puppetlabs/TPM_Updates).
State is persisted between runs as a GitHub Actions artifact.
"""

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from typing import Any

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_DEFAULT_JQL = (
    'project = "PPM" AND issuetype in ("Idea", "Feature") AND status != Done'
    ' AND "Product Area" in ("Delphix - Data Automation", "Delphix - Data Control Tower", "UC Data", "AT Data")'
    ' ORDER BY updated DESC'
)
JQL = os.environ.get("JIRA_JQL", "").strip() or _DEFAULT_JQL

# Jira changelog field names to watch (case-sensitive)
WATCHED_FIELDS = [
    "status",
    "Score",
    "Priority Score",
    "customfield_15950",   # Priority Score (changelog internal name)
]

# Display-friendly names for internal field IDs shown in changelogs
FIELD_DISPLAY_NAMES = {
    "customfield_15950": "Priority Score",
}

JIRA_BASE_URL     = os.environ["JIRA_BASE_URL"].strip().rstrip("/")
JIRA_EMAIL        = os.environ["JIRA_EMAIL"]
JIRA_API_TOKEN    = os.environ["JIRA_API_TOKEN"]
SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_CHANNEL   = os.environ.get("SLACK_CHANNEL", "#tpm-jpd-updates")

STATE_FILE = os.environ.get("STATE_FILE", "jira_jpd_state.json")
MAX_ISSUES = int(os.environ.get("MAX_ISSUES", "200"))
DRY_RUN    = os.environ.get("DRY_RUN", "false").lower() == "true"

# ---------------------------------------------------------------------------
# Jira helpers
# ---------------------------------------------------------------------------

def jira_get(path: str, params: dict | None = None) -> Any:
    url = f"{JIRA_BASE_URL}/rest/api/3{path}"
    resp = requests.get(
        url,
        auth=(JIRA_EMAIL, JIRA_API_TOKEN),
        params=params,
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def search_issues(jql: str, max_results: int = MAX_ISSUES) -> list[dict]:
    issues: list[dict] = []
    start = 0
    while True:
        data = jira_get(
            "/search/jql",
            params={
                "jql": jql,
                "startAt": start,
                "maxResults": min(100, max_results - len(issues)),
                "fields": "summary,status,priority,assignee,updated",
            },
        )
        batch = data.get("issues", [])
        issues.extend(batch)
        if len(issues) >= max_results or start + len(batch) >= data.get("total", 0):
            break
        start += len(batch)
    return issues


def fetch_changelog(issue_key: str) -> list[dict]:
    entries: list[dict] = []
    start = 0
    while True:
        data = jira_get(
            f"/issue/{issue_key}/changelog",
            params={"startAt": start, "maxResults": 100},
        )
        batch = data.get("values", [])
        entries.extend(batch)
        if start + len(batch) >= data.get("total", 0):
            break
        start += len(batch)
    return entries


# ---------------------------------------------------------------------------
# State management (local file, persisted via Actions artifact)
# ---------------------------------------------------------------------------

def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    print("No existing state file found — starting fresh.")
    return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)
    print(f"State saved to {STATE_FILE}")


# ---------------------------------------------------------------------------
# Change detection
# ---------------------------------------------------------------------------

def detect_changes(issue_key: str, changelog: list[dict], last_checked: str | None) -> list[dict]:
    changes: list[dict] = []
    # Always cap at 24 hours ago as a safety net — prevents flooding on first
    # run or when the state artifact is missing.
    cutoff_24h = datetime.now(timezone.utc) - timedelta(hours=24)
    cutoff = max(
        datetime.fromisoformat(last_checked.replace("Z", "+00:00")) if last_checked else cutoff_24h,
        cutoff_24h,
    )

    for entry in changelog:
        created_str = entry.get("created", "")
        try:
            created = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
        except ValueError:
            continue

        if cutoff and created <= cutoff:
            continue

        author = entry.get("author", {}).get("displayName", "Unknown")
        for item in entry.get("items", []):
            field = item.get("field", "")
            if field in WATCHED_FIELDS:
                changes.append(
                    {
                        "issue_key": issue_key,
                        "field": FIELD_DISPLAY_NAMES.get(field, field),
                        "from": item.get("fromString") or item.get("from") or "—",
                        "to": item.get("toString") or item.get("to") or "—",
                        "author": author,
                        "timestamp": created_str,
                    }
                )

    return changes


# ---------------------------------------------------------------------------
# Slack formatting
# ---------------------------------------------------------------------------

def format_slack_message(
    all_changes: list[dict],
    issues: list[dict],
    run_time: str,
) -> dict:
    issue_map = {i["key"]: i["fields"].get("summary", "") for i in issues}

    if not all_changes:
        return {
            "text": f"Jira JPD Monitor — {run_time}: no changes detected",
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f":white_check_mark: *Jira JPD Monitor* — {run_time}\nNo watched-field changes in the last 24 hours.",
                    },
                }
            ],
        }

    by_issue: dict[str, list[dict]] = {}
    for c in all_changes:
        by_issue.setdefault(c["issue_key"], []).append(c)

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"Jira JPD Monitor — {run_time}"},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f":bell: *{len(all_changes)} change(s)* across *{len(by_issue)} issue(s)* in the last 24 hours.",
            },
        },
        {"type": "divider"},
    ]

    # Per-issue detail — cap at 10 issues, each section capped at 2900 chars
    for key in list(sorted(by_issue))[:10]:
        summary = issue_map.get(key, "")
        url = f"{JIRA_BASE_URL}/browse/{key}"
        lines = [f"*<{url}|{key}>* — {summary}"]
        for c in by_issue[key]:
            date = c["timestamp"][:10]
            lines.append(
                f"  • *{c['field']}*: `{c['from'][:30]}` → `{c['to'][:30]}` — _{c['author']}_ ({date})"
            )
        section_text = "\n".join(lines)[:2900]
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": section_text}})

    if len(by_issue) > 10:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"_…and {len(by_issue) - 10} more issues. See Jira for full details._",
                },
            }
        )

    return {
        "text": f"Jira JPD Monitor — {len(all_changes)} change(s) detected",
        "blocks": blocks,
    }


def slack_headers() -> dict:
    return {
        "Authorization": f"Bearer {SLACK_BOT_TOKEN}",
        "Content-Type": "application/json",
    }


def slack_join_channel(channel: str) -> None:
    """Attempt to join the channel. Fails silently if already a member or no permission."""
    resp = requests.post(
        "https://slack.com/api/conversations.join",
        headers=slack_headers(),
        json={"channel": channel},
        timeout=15,
    )
    data = resp.json()
    if not data.get("ok") and data.get("error") not in ("already_in_channel", "method_not_supported_for_channel_type"):
        print(f"  WARNING: could not join channel: {data.get('error')} (continuing anyway)")


def post_to_slack(payload: dict) -> None:
    slack_join_channel(SLACK_CHANNEL)
    body = {
        "channel": SLACK_CHANNEL,
        "text": payload["text"],
        "blocks": payload.get("blocks", []),
    }
    resp = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers=slack_headers(),
        json=body,
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Slack API error: {data.get('error')}")
    print(f"Posted to Slack channel {SLACK_CHANNEL}: ok")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    run_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"[{run_time}] Jira JPD Monitor starting")
    print(f"JQL: {JQL}")

    state = load_state()
    print(f"Loaded state for {len(state)} issues")

    print("Fetching issues from Jira...")
    try:
        issues = search_issues(JQL)
    except requests.HTTPError as exc:
        print(f"ERROR: Jira search failed: {exc}", file=sys.stderr)
        print("Response body:", exc.response.text if exc.response else "none", file=sys.stderr)
        sys.exit(1)
    print(f"Found {len(issues)} issues")

    if not issues:
        print("No issues matched the JQL — nothing to check.")
        payload = format_slack_message([], [], run_time, JQL)
        if DRY_RUN:
            print("DRY RUN — Slack payload (not sent):")
            print(json.dumps(payload, indent=2))
        else:
            post_to_slack(payload)
        save_state(new_state)
        return

    all_changes: list[dict] = []
    new_state: dict = {}

    for issue in issues:
        key = issue["key"]
        last_checked = state.get(key, {}).get("last_checked")

        try:
            changelog = fetch_changelog(key)
        except requests.HTTPError as exc:
            print(f"  WARNING: failed to fetch changelog for {key}: {exc}", file=sys.stderr)
            new_state[key] = state.get(key, {})
            continue

        changes = detect_changes(key, changelog, last_checked)
        if changes:
            print(f"  {key}: {len(changes)} change(s)")
            all_changes.extend(changes)

        new_state[key] = {"last_checked": datetime.now(timezone.utc).isoformat()}

    print(f"Total changes detected: {len(all_changes)}")

    payload = format_slack_message(all_changes, issues, run_time)

    if DRY_RUN:
        print("DRY RUN — Slack payload (not sent):")
        print(json.dumps(payload, indent=2))
    else:
        post_to_slack(payload)

    save_state(new_state)


if __name__ == "__main__":
    main()
