#!/usr/bin/env python3
"""Generate a GitHub stats dashboard SVG for the profile README.

The card is static SVG because GitHub README pages cannot run JavaScript.
Data comes from GitHub's official GraphQL API (api.github.com/graphql),
with REST probes against api.github.com for auth and rate-limit checks:

- Total contributions and streaks use the contribution calendar, walked
  year by year from account creation. A day counts when GitHub recorded at
  least one contribution (commit, pull request, issue, or review). The
  current streak stays intact through today until that day ends with no
  activity, matching the usual streak-card rule.
- The hour chart uses commit author timestamps converted to Asia/Colombo
  (UTC+5:30). Commits are those GitHub attributes to the account on each
  repository's default branch.
- "Top languages by repository" is each owned, non-fork repository's
  language bytes, summed. "Top languages by commit" splits those same
  language shares by how many of the user's commits landed in the repo,
  and also includes non-fork repositories the user has committed to but
  does not own.

Forks are left out of both language charts: their bytes describe the
upstream project. The profile repository (username/username) is left out
of the language charts for the same reason — it is this README, not a
codebase. A fork is also left out of the hour chart when its upstream
repository is already included, so the same authored commits are not
counted twice. A fork whose upstream is not in the set still contributes
only the user's own commits.

Requires a token in STATS_TOKEN, GH_TOKEN, or GITHUB_TOKEN. A personal
access token is optional and is what adds private contributions and
private repositories; the Actions GITHUB_TOKEN covers public data.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"
USER_AGENT = "aroshwijesinghe-stats-card"
COLOMBO = ZoneInfo("Asia/Colombo")
PAGE_SIZE = 100
MAX_COMMITS_PER_REPO = 20000
MAX_ATTEMPTS = 8
RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}


class GitHubError(RuntimeError):
    """Raised when the GitHub API cannot complete a request after retries."""

TITLE = "GitHub stats"
SUBTITLE = "Arosh Wijesinghe · AI / ML"

NAVY = "#131530"
TEAL = "#67E8D3"
PINK = "#FF8BBE"
GOLD = "#FFD499"
WHITE = "#FFFFFF"
INK = "#F5F7FB"
MUTED = "#AAB4C0"
TILE_STROKE = "#313862"

# Teal, pink, gold, and white first so the slices stay inside the README
# palette. Later stops are tints taken from profile-banner.svg.
PALETTE = [
    "#67E8D3",
    "#FF8BBE",
    "#FFD499",
    "#F4F7FB",
    "#FD6CAE",
    "#8AEADA",
    "#FFE5AB",
    "#FFCEC6",
]
OTHER_COLOR = "#8B95A7"

FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, Arimo, 'Liberation Sans', sans-serif"

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# --- API -----------------------------------------------------------------


class GitHub:
    def __init__(self, token: str) -> None:
        self.token = token
        self.remaining: int | None = None
        self.rest_remaining: int | None = None

    def _headers(self, *, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def rest_get(self, path: str, label: str = "rest") -> dict | list:
        """GET against api.github.com with retries for transient failures."""
        url = path if path.startswith("http") else f"{REST_URL}{path}"
        last_error = "unknown error"
        for attempt in range(MAX_ATTEMPTS):
            request = urllib.request.Request(url, headers=self._headers(), method="GET")
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    raw = response.read().decode()
                    self._note_rate(response.headers, kind="REST")
                return json.loads(raw)
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")
                last_error = f"HTTP {error.code} during {label}: {detail[:300]}"
                if error.code in RETRYABLE_HTTP or (
                    error.code == 403 and "rate limit" in detail.lower()
                ):
                    self._sleep_for_limit(error.headers, attempt, label)
                    continue
                raise GitHubError(last_error) from error
            except urllib.error.URLError as error:
                last_error = f"network error during {label}: {error}"
                wait = min(2**attempt, 30)
                print(f"{label}: {last_error}; retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
        raise GitHubError(f"GitHub REST API failed after retries ({last_error})")

    def query(self, document: str, variables: dict | None = None, label: str = "query") -> dict:
        payload = json.dumps({"query": document, "variables": variables or {}}).encode()
        last_error = "unknown error"
        for attempt in range(MAX_ATTEMPTS):
            request = urllib.request.Request(
                GRAPHQL_URL,
                data=payload,
                headers=self._headers(content_type="application/json"),
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    raw = response.read().decode()
                    self._note_rate(response.headers, kind="GraphQL")
                body = json.loads(raw)
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")
                last_error = f"HTTP {error.code} during {label}: {detail[:300]}"
                if error.code in RETRYABLE_HTTP or (
                    error.code == 403 and "rate limit" in detail.lower()
                ):
                    self._sleep_for_limit(error.headers, attempt, label)
                    continue
                raise GitHubError(last_error) from error
            except urllib.error.URLError as error:
                last_error = f"network error during {label}: {error}"
                wait = min(2**attempt, 30)
                print(f"{label}: {last_error}; retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue

            errors = body.get("errors") or []
            messages = "; ".join(item.get("message", "") for item in errors)
            if errors and body.get("data") is None:
                last_error = f"{label}: {messages}"
                lowered = messages.lower()
                if "rate limit" in lowered or "timeout" in lowered or "something went wrong" in lowered:
                    self._sleep_for_limit(None, attempt, label)
                    continue
                raise GitHubError(last_error)
            if errors:
                print(f"warning: {label}: {messages}", file=sys.stderr)
            data = body.get("data")
            if data is None:
                last_error = f"{label}: empty GraphQL data"
                self._sleep_for_limit(None, attempt, label)
                continue
            return data
        raise GitHubError(f"GitHub GraphQL API failed after retries ({last_error})")

    def probe(self) -> None:
        """Confirm the token via REST and log both REST and GraphQL budgets."""
        print("Probing GitHub REST api.github.com/rate_limit", file=sys.stderr)
        payload = self.rest_get("/rate_limit", label="rate_limit")
        resources = payload.get("resources") or {}
        core = resources.get("core") or {}
        graphql = resources.get("graphql") or {}
        if "remaining" in core:
            self.rest_remaining = int(core["remaining"])
        if "remaining" in graphql:
            self.remaining = int(graphql["remaining"])
        print(
            "Rate limits — REST core "
            f"{core.get('remaining', '?')}/{core.get('limit', '?')}, "
            f"GraphQL {graphql.get('remaining', '?')}/{graphql.get('limit', '?')}",
            file=sys.stderr,
        )
        # Actions GITHUB_TOKEN is an installation token; /user often returns 403.
        print("Probing authenticated identity via REST api.github.com/user", file=sys.stderr)
        try:
            identity = self.rest_get("/user", label="user")
            login = identity.get("login") or "(unknown)"
            print(f"Authenticated as {login}", file=sys.stderr)
        except GitHubError as error:
            print(
                f"REST /user unavailable ({error}); continuing with installation/workflow token",
                file=sys.stderr,
            )

    def _note_rate(self, headers, *, kind: str) -> None:
        remaining = headers.get("x-ratelimit-remaining")
        if remaining is None or not str(remaining).isdigit():
            return
        value = int(remaining)
        if kind == "REST":
            self.rest_remaining = value
        else:
            self.remaining = value
        if value < 40:
            reset = headers.get("x-ratelimit-reset")
            wait = 2
            if reset is not None and str(reset).isdigit():
                wait = max(2, int(reset) - int(time.time()) + 1)
            print(
                f"{kind} rate limit low ({value} left); sleeping {wait}s",
                file=sys.stderr,
            )
            time.sleep(min(wait, 120))

    def _sleep_for_limit(self, headers, attempt: int, label: str) -> None:
        retry_after = None
        if headers is not None:
            retry_after = headers.get("retry-after")
        if retry_after is not None and str(retry_after).isdigit():
            wait = int(retry_after) + 1
        else:
            wait = min(2**attempt * 5, 90)
        print(f"{label}: transient/rate-limit response, sleeping {wait}s", file=sys.stderr)
        time.sleep(wait)


USER_QUERY = """
query($login: String!) {
  user(login: $login) {
    id
    createdAt
  }
}
"""

CALENDAR_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
    }
  }
}
"""

REPOS_QUERY = """
query($login: String!, $cursor: String, $fork: Boolean!) {
  user(login: $login) {
    repositories(
      first: 40
      after: $cursor
      ownerAffiliations: OWNER
      isFork: $fork
      orderBy: {field: NAME, direction: ASC}
    ) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner
        isFork
        parent { nameWithOwner }
        primaryLanguage { name }
        defaultBranchRef { name }
        languages(first: 30, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name } }
        }
      }
    }
  }
}
"""

CONTRIBUTED_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    repositoriesContributedTo(
      first: 40
      after: $cursor
      contributionTypes: [COMMIT]
      includeUserRepositories: false
    ) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner
        isFork
        primaryLanguage { name }
        defaultBranchRef { name }
        languages(first: 30, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name } }
        }
      }
    }
  }
}
"""

HISTORY_QUERY = """
query($owner: String!, $name: String!, $author: ID!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        ... on Commit {
          history(first: 100, author: {id: $author}, after: $cursor) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes { authoredDate }
          }
        }
      }
    }
  }
}
"""


def language_map(node: dict) -> dict[str, int]:
    languages = node.get("languages") or {}
    totals: dict[str, int] = {}
    for edge in languages.get("edges") or []:
        name = ((edge or {}).get("node") or {}).get("name") or ""
        size = (edge or {}).get("size") or 0
        if name and size > 0:
            totals[name] = totals.get(name, 0) + int(size)
    if not totals:
        primary = (node.get("primaryLanguage") or {}).get("name")
        if primary:
            totals[primary] = 1
    return totals


def is_profile_repo(name_with_owner: str, login: str) -> bool:
    return name_with_owner.lower() == f"{login}/{login}".lower()


def paginate_repos(gh: GitHub, login: str, fork: bool) -> list[dict]:
    nodes: list[dict] = []
    cursor = None
    while True:
        data = gh.query(
            REPOS_QUERY,
            {"login": login, "cursor": cursor, "fork": fork},
            label=f"{'forks' if fork else 'repos'} {login}",
        )
        connection = data["user"]["repositories"]
        nodes.extend(node for node in connection["nodes"] if node)
        if not connection["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = connection["pageInfo"]["endCursor"]


def paginate_contributed(gh: GitHub, login: str) -> list[dict]:
    nodes: list[dict] = []
    cursor = None
    while True:
        data = gh.query(
            CONTRIBUTED_QUERY,
            {"login": login, "cursor": cursor},
            label=f"contributed {login}",
        )
        connection = data["user"]["repositoriesContributedTo"]
        nodes.extend(node for node in connection["nodes"] if node)
        if not connection["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = connection["pageInfo"]["endCursor"]


def fetch_authored_dates(gh: GitHub, name_with_owner: str, author_id: str) -> list[str]:
    owner, _, name = name_with_owner.partition("/")
    dates: list[str] = []
    cursor = None
    announced = False
    while len(dates) < MAX_COMMITS_PER_REPO:
        data = gh.query(
            HISTORY_QUERY,
            {"owner": owner, "name": name, "author": author_id, "cursor": cursor},
            label=name_with_owner,
        )
        repository = (data or {}).get("repository") or {}
        branch = repository.get("defaultBranchRef") or {}
        history = (branch.get("target") or {}).get("history")
        if not history:
            if not announced:
                print(f"  {name_with_owner}: no default-branch history", file=sys.stderr)
            return dates
        if not announced:
            print(f"  {name_with_owner}: {history.get('totalCount', 0)} commits", file=sys.stderr)
            announced = True
        for node in history.get("nodes") or []:
            authored = (node or {}).get("authoredDate")
            if authored:
                dates.append(authored)
        page = history["pageInfo"]
        if not page["hasNextPage"] or not page.get("endCursor"):
            return dates
        cursor = page["endCursor"]
    print(
        f"warning: stopped after {MAX_COMMITS_PER_REPO} commits in {name_with_owner}",
        file=sys.stderr,
    )
    return dates


def calendar_windows(year: int, now: datetime) -> list[tuple[datetime, datetime]]:
    """Two halves, each well under the API's one-year maximum."""
    ranges = (
        (datetime(year, 1, 1, tzinfo=timezone.utc), datetime(year, 6, 30, 23, 59, 59, tzinfo=timezone.utc)),
        (datetime(year, 7, 1, tzinfo=timezone.utc), datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc)),
    )
    windows = []
    for start, end in ranges:
        if start > now:
            continue
        if end > now:
            end = now
        if end > start:
            windows.append((start, end))
    return windows


def fetch_calendar(gh: GitHub, login: str, years: list[int], today: date) -> dict[date, int]:
    counts: dict[date, int] = {}
    now = min(datetime.now(timezone.utc), datetime(today.year, today.month, today.day, 23, 59, 59, tzinfo=timezone.utc))
    for year in sorted(set(years)):
        year_total = 0
        for start, end in calendar_windows(year, now):
            data = gh.query(
                CALENDAR_QUERY,
                {
                    "login": login,
                    "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
                label=f"calendar {year}",
            )
            user = data.get("user") or {}
            calendar = user["contributionsCollection"]["contributionCalendar"]
            for week in calendar["weeks"]:
                for day in week["contributionDays"]:
                    counted = date.fromisoformat(day["date"])
                    if start.date() <= counted <= min(today, end.date()):
                        counts[counted] = int(day["contributionCount"])
            year_total += int(calendar["totalContributions"])
        print(f"  {year}: {year_total} contributions", file=sys.stderr)
    return counts


# --- stats ---------------------------------------------------------------


@dataclass
class Streaks:
    total: int
    total_start: date | None
    current_days: int
    current_start: date | None
    current_end: date | None
    longest_days: int
    longest_start: date | None
    longest_end: date | None


@dataclass
class Dashboard:
    total: int
    total_start: date | None
    today: date
    current_days: int
    current_start: date | None
    current_end: date | None
    longest_days: int
    longest_start: date | None
    longest_end: date | None
    hours: list[int]
    commits: int
    by_repo: list[tuple[str, int]]
    by_commit: list[tuple[str, int]]


def colombo_hour(timestamp: str) -> int:
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return parsed.astimezone(COLOMBO).hour


def compute_streaks(counts: dict[date, int], today: date) -> Streaks:
    total = sum(count for day, count in counts.items() if day <= today)
    positive = [day for day, count in counts.items() if day <= today and count > 0]
    if not positive:
        return Streaks(total, None, 0, None, None, 0, None, None)

    series: list[tuple[date, int]] = []
    day = min(positive)
    while day <= today:
        series.append((day, counts.get(day, 0)))
        day += timedelta(days=1)

    longest_len = 0
    longest_start: date | None = None
    longest_end: date | None = None
    run = 0
    run_start: date | None = None
    for current_day, count in series:
        if count > 0:
            if run == 0:
                run_start = current_day
            run += 1
            # Equal length keeps the more recent run, so a current streak
            # that ties the record displays the same dates in both tiles.
            if run >= longest_len and run_start is not None:
                longest_len = run
                longest_start = run_start
                longest_end = current_day
        else:
            run = 0

    end_index = len(series) - 1
    if series[end_index][1] == 0:
        end_index -= 1
    current_len = 0
    current_start: date | None = None
    current_end: date | None = None
    while end_index >= 0 and series[end_index][1] > 0:
        current_len += 1
        current_start = series[end_index][0]
        if current_end is None:
            current_end = series[end_index][0]
        end_index -= 1

    return Streaks(
        total=total,
        total_start=min(positive),
        current_days=current_len,
        current_start=current_start,
        current_end=current_end,
        longest_days=longest_len,
        longest_start=longest_start,
        longest_end=longest_end,
    )


def largest_remainder(pairs: list[tuple[str, float]]) -> list[tuple[str, int]]:
    total = sum(value for _, value in pairs)
    if total <= 0:
        return []
    exact = [(name, 100.0 * value / total) for name, value in pairs]
    floors = [int(math.floor(value + 1e-9)) for _, value in exact]
    remainder = 100 - sum(floors)
    if remainder > 0:
        order = sorted(
            range(len(exact)),
            key=lambda index: (exact[index][1] - math.floor(exact[index][1] + 1e-9), -index),
            reverse=True,
        )
        for index in order[:remainder]:
            floors[index] += 1
    elif remainder < 0:
        order = sorted(range(len(floors)), key=lambda index: floors[index], reverse=True)
        for index in order[:-remainder]:
            floors[index] -= 1
    return [(exact[index][0], floors[index]) for index in range(len(exact))]


def top_shares(weights: dict[str, float], limit: int = 5) -> list[tuple[str, int]]:
    items = [(name, value) for name, value in weights.items() if value > 0]
    items.sort(key=lambda item: (-item[1], item[0].lower()))
    if not items:
        return []
    if len(items) > limit:
        head = items[:limit]
        tail = sum(value for _, value in items[limit:])
        total = sum(value for _, value in items)
        chosen = head + [("Other", tail)] if tail / total >= 0.005 else head
    else:
        chosen = items
    percents = largest_remainder(chosen)
    languages = [(name, pct) for name, pct in percents if name != "Other" and pct > 0]
    languages.sort(key=lambda item: (-item[1], item[0].lower()))
    other = [(name, pct) for name, pct in percents if name == "Other" and pct > 0]
    return languages + other


def color_map(by_repo: list[tuple[str, int]], by_commit: list[tuple[str, int]]) -> dict[str, str]:
    """Give the most prominent languages the most distinct palette colors.

    Rank is the larger of the two charts' percentages, so a language that
    dominates commits gets a primary color even if it is minor by bytes.
    """
    score: dict[str, int] = {}
    for shares in (by_repo, by_commit):
        for name, pct in shares:
            if name == "Other":
                continue
            score[name] = max(score.get(name, 0), pct)
    ranked = sorted(score, key=lambda name: (-score[name], name.lower()))
    colors = {name: PALETTE[index % len(PALETTE)] for index, name in enumerate(ranked)}
    colors["Other"] = OTHER_COLOR
    return colors


def build_dashboard(token: str, login: str, recent=None) -> Dashboard:
    gh = GitHub(token)
    print(f"Fetching GitHub data for {login}", file=sys.stderr)
    gh.probe()
    user_data = gh.query(USER_QUERY, {"login": login}, label="user")
    user = user_data.get("user")
    if not user:
        raise GitHubError(f"GitHub user {login!r} was not found.")

    today = datetime.now(COLOMBO).date()
    created = datetime.fromisoformat(user["createdAt"].replace("Z", "+00:00"))
    if recent is None:
        from generate_contribution_landscape import fetch_landscape
        recent = fetch_landscape(token, login)
    # Use GitHub's profile calendar for both cards. Only query older history.
    cutoff = recent.start - timedelta(days=1)
    years = list(range(created.year, cutoff.year + 1)) if created.date() <= cutoff else []
    counts = fetch_calendar(gh, login, years, cutoff)
    counts.update({cell.day: cell.count for cell in recent.days if cell.day <= today})
    streaks = compute_streaks(counts, today)
    print(
        f"Streaks — current {streaks.current_days}d, longest {streaks.longest_days}d, "
        f"total contributions {streaks.total}",
        file=sys.stderr,
    )

    print("Listing owned repositories, forks, and contributed repositories", file=sys.stderr)
    owned = paginate_repos(gh, login, fork=False)
    forks = paginate_repos(gh, login, fork=True)
    contributed = paginate_contributed(gh, login)
    print(
        f"Repository inventory — owned {len(owned)}, forks {len(forks)}, "
        f"contributed {len(contributed)}",
        file=sys.stderr,
    )

    selected: dict[str, dict] = {}
    for node in owned:
        key = node["nameWithOwner"]
        profile = is_profile_repo(key, login)
        selected[key] = {
            "languages": language_map(node),
            "has_branch": bool(node.get("defaultBranchRef")),
            "repo_langs": not profile,
            "commit_langs": not profile,
        }
    counted = set(selected)
    counted.update(
        node["nameWithOwner"] for node in contributed if node and not node.get("isFork")
    )
    for node in forks:
        key = node["nameWithOwner"]
        parent = ((node.get("parent") or {}).get("nameWithOwner")) or ""
        if parent and parent in counted:
            print(
                f"  skipping fork {key}; upstream {parent} is already counted",
                file=sys.stderr,
            )
            continue
        selected.setdefault(
            key,
            {
                "languages": {},
                "has_branch": bool(node.get("defaultBranchRef")),
                "repo_langs": False,
                "commit_langs": False,
            },
        )
    for node in contributed:
        key = node["nameWithOwner"]
        if node.get("isFork") or key in selected:
            continue
        profile = is_profile_repo(key, login)
        selected[key] = {
            "languages": language_map(node),
            "has_branch": bool(node.get("defaultBranchRef")),
            "repo_langs": False,
            "commit_langs": not profile,
        }

    print(f"Reading commits across {len(selected)} repositories", file=sys.stderr)
    hours = [0] * 24
    repo_bytes: dict[str, int] = defaultdict(int)
    commit_weights: dict[str, float] = defaultdict(float)
    commits = 0
    unlabeled = 0
    skipped_repos = 0
    author_id = user["id"]
    ordered = sorted(selected)
    for index, name_with_owner in enumerate(ordered, start=1):
        repo = selected[name_with_owner]
        dates: list[str] = []
        if repo["has_branch"]:
            print(f"[{index}/{len(ordered)}] {name_with_owner}", file=sys.stderr)
            try:
                dates = fetch_authored_dates(gh, name_with_owner, author_id)
            except GitHubError as error:
                skipped_repos += 1
                print(f"warning: skipping {name_with_owner}: {error}", file=sys.stderr)
                dates = []
            except Exception as error:  # noqa: BLE001 - one bad repo must not fail the card
                skipped_repos += 1
                print(
                    f"warning: skipping {name_with_owner}: unexpected {error}",
                    file=sys.stderr,
                )
                dates = []
        for timestamp in dates:
            hours[colombo_hour(timestamp)] += 1
        count = len(dates)
        commits += count
        languages = repo["languages"]
        total_bytes = sum(languages.values())
        if repo["repo_langs"]:
            for name, size in languages.items():
                repo_bytes[name] += size
        if repo["commit_langs"] and count > 0:
            if total_bytes <= 0:
                unlabeled += count
            else:
                for name, size in languages.items():
                    commit_weights[name] += count * (size / total_bytes)

    if unlabeled:
        print(
            f"  {unlabeled} commits are in repositories with no detected language "
            "and were left out of the commit-weighted chart",
            file=sys.stderr,
        )
    if skipped_repos:
        print(f"  skipped repositories after errors: {skipped_repos}", file=sys.stderr)
    if gh.remaining is not None:
        print(f"GraphQL rate limit remaining: {gh.remaining}", file=sys.stderr)
    if gh.rest_remaining is not None:
        print(f"REST rate limit remaining: {gh.rest_remaining}", file=sys.stderr)

    return Dashboard(
        total=streaks.total,
        total_start=streaks.total_start,
        today=today,
        current_days=streaks.current_days,
        current_start=streaks.current_start,
        current_end=streaks.current_end,
        longest_days=streaks.longest_days,
        longest_start=streaks.longest_start,
        longest_end=streaks.longest_end,
        hours=hours,
        commits=commits,
        # Six named languages keeps "Other" from becoming the largest slice
        # while still fitting the legend.
        by_repo=top_shares({name: float(size) for name, size in repo_bytes.items()}, limit=6),
        by_commit=top_shares(dict(commit_weights), limit=6),
    )


# --- formatting ----------------------------------------------------------


def xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def num(value: float) -> str:
    rounded = round(value)
    if abs(value - rounded) < 0.05:
        return str(int(rounded))
    return f"{value:.2f}"


def estimate_width(text: str, size: float, bold: bool = False) -> float:
    width = 0.0
    for char in text:
        if char in "0123456789":
            factor = 0.62 if bold else 0.56
        elif char in " .,':|":
            factor = 0.32
        elif char in "MW@#%&":
            factor = 0.84 if bold else 0.78
        elif char.isupper():
            factor = 0.72 if bold else 0.66
        else:
            factor = 0.58 if bold else 0.52
        width += factor
    return width * size


def fit_size(text: str, max_width: float, preferred: float, minimum: float, bold: bool = False) -> float:
    size = preferred
    while size > minimum and estimate_width(text, size, bold) > max_width:
        size -= 1
    return size


def ellipsize(text: str, size: float, max_width: float) -> str:
    if estimate_width(text, size) <= max_width:
        return text
    trimmed = text
    while trimmed and estimate_width(trimmed + "…", size) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + "…") if trimmed else "…"


def fmt_int(value: int) -> str:
    return f"{value:,}"


def fmt_date(day: date, with_year: bool) -> str:
    label = f"{MONTHS[day.month - 1]} {day.day}"
    if with_year:
        return f"{label}, {day.year}"
    return label


def fmt_span(start: date, end: date, today: date) -> str:
    if start == end:
        return fmt_date(start, with_year=start.year != today.year)
    if start.year == end.year:
        if start.year == today.year:
            return f"{fmt_date(start, False)} to {fmt_date(end, False)}"
        return f"{fmt_date(start, False)} to {fmt_date(end, False)}, {end.year}"
    return f"{fmt_date(start, True)} to {fmt_date(end, True)}"


def day_word(count: int) -> str:
    return "day" if count == 1 else "days"


def streak_note(current: int, longest: int) -> str:
    if current <= 0:
        return "No active streak"
    if current >= longest:
        return "Matches the longest streak"
    gap = longest - current
    unit = "day" if gap == 1 else "days"
    return f"{gap} {unit} from the record"


def nice_axis(peak: int) -> int:
    """Smallest even, readable ceiling at or above the peak."""
    if peak <= 4:
        return max(peak, 1)
    magnitude = 10 ** math.floor(math.log10(peak))
    for factor in (1, 1.2, 1.5, 2, 2.5, 4, 5, 10):
        ceiling = int(math.ceil(factor * magnitude - 1e-6))
        if ceiling >= peak and ceiling % 2 == 0:
            return ceiling
    return int(math.ceil(peak / 2) * 2)


def axis_ticks(axis: int) -> list[int]:
    if axis <= 1:
        return [0, axis]
    for divisions in (2, 4):
        if axis % divisions == 0:
            step = axis // divisions
            return list(range(0, axis + 1, step))
    return [0, axis]


def peak_hours(hours: list[int]) -> set[int]:
    peak = max(hours) if hours else 0
    if peak < 2:
        return set()
    mean = sum(hours) / len(hours)
    if peak < mean * 1.75:
        return set()
    chosen = {hour for hour, count in enumerate(hours) if count >= peak * 0.8}
    if len(chosen) > 6:
        chosen = {hour for hour, count in enumerate(hours) if count == peak}
    if len(chosen) > 6:
        return set()
    return chosen


def main_peak_cluster(hours: list[int], chosen: set[int]) -> list[int]:
    if not chosen:
        return []
    peak = max(hours[hour] for hour in chosen)
    best: list[int] = []
    run: list[int] = []

    def consider(candidate: list[int]) -> None:
        nonlocal best
        if not candidate:
            return
        if not best:
            best = candidate
            return
        candidate_has_peak = any(hours[hour] == peak for hour in candidate)
        best_has_peak = any(hours[hour] == peak for hour in best)
        if candidate_has_peak != best_has_peak:
            if candidate_has_peak:
                best = candidate
            return
        if sum(hours[hour] for hour in candidate) > sum(hours[hour] for hour in best):
            best = candidate

    for hour in range(24):
        if hour in chosen:
            run.append(hour)
        else:
            consider(run)
            run = []
    consider(run)
    return best


# --- svg -----------------------------------------------------------------


def text(
    x: float,
    y: float,
    value: str,
    size: float,
    fill: str,
    weight: int = 400,
    anchor: str = "start",
    spacing: str | None = None,
) -> str:
    anchor_attr = "" if anchor == "start" else f' text-anchor="{anchor}"'
    spacing_attr = f' letter-spacing="{spacing}"' if spacing else ""
    return (
        f'<text x="{num(x)}" y="{num(y)}" fill="{fill}" font-size="{num(size)}" '
        f'font-weight="{weight}"{anchor_attr}{spacing_attr}>{xml_escape(value)}</text>'
    )


def rounded_top(x: float, y: float, width: float, height: float, radius: float) -> str:
    if height <= 0.4 or width <= 0:
        return ""
    radius = min(radius, width / 2, height)
    right = x + width
    bottom = y + height
    return (
        f'<path d="M{num(x)},{num(bottom)} V{num(y + radius)} '
        f'Q{num(x)},{num(y)} {num(x + radius)},{num(y)} H{num(right - radius)} '
        f'Q{num(right)},{num(y)} {num(right)},{num(y + radius)} V{num(bottom)} Z"/>'
    )


def polar(cx: float, cy: float, radius: float, angle: float) -> tuple[float, float]:
    # 0 degrees is 12 o'clock; positive angles run clockwise.
    radians = math.radians(angle - 90)
    return (cx + radius * math.cos(radians), cy + radius * math.sin(radians))


def arc_path(cx: float, cy: float, radius: float, start: float, end: float) -> str:
    sweep = (end - start) % 360
    if sweep <= 0.05:
        return ""
    if sweep >= 359.9:
        sweep = 359.9
        end = start + sweep
    large = 1 if sweep > 180 else 0
    x0, y0 = polar(cx, cy, radius, start)
    x1, y1 = polar(cx, cy, radius, end)
    return (
        f'<path d="M{x0:.2f},{y0:.2f} A{radius:.2f},{radius:.2f} 0 {large} 1 {x1:.2f},{y1:.2f}" '
        f'fill="none"/>'
    )


def describe(dashboard: Dashboard) -> str:
    parts = [f"{TITLE} for Arosh Wijesinghe.", f"Total contributions {dashboard.total:,}."]
    if dashboard.current_days and dashboard.current_start and dashboard.current_end:
        parts.append(
            "Current streak "
            f"{dashboard.current_days} {day_word(dashboard.current_days)}, "
            f"{fmt_span(dashboard.current_start, dashboard.current_end, dashboard.today)}."
        )
    else:
        parts.append("No active streak.")
    if dashboard.longest_days and dashboard.longest_start and dashboard.longest_end:
        parts.append(
            "Longest streak "
            f"{dashboard.longest_days} {day_word(dashboard.longest_days)}, "
            f"{fmt_span(dashboard.longest_start, dashboard.longest_end, dashboard.today)}."
        )
    if dashboard.commits:
        peak_hour = max(range(24), key=lambda hour: dashboard.hours[hour])
        parts.append(
            f"{dashboard.commits:,} commits on default branches, "
            f"busiest hour {peak_hour:02d}:00 Asia/Colombo (UTC+5:30)."
        )
    if dashboard.by_repo:
        name, pct = dashboard.by_repo[0]
        parts.append(f"Top language by repository: {name} {pct}%.")
    if dashboard.by_commit:
        name, pct = dashboard.by_commit[0]
        parts.append(f"Top language by commit: {name} {pct}%.")
    return " ".join(parts)


def render_language_panel(
    parts: list[str],
    x: float,
    y: float,
    width: float,
    height: float,
    title: str,
    shares: list[tuple[str, int]],
    colors: dict[str, str],
) -> None:
    parts.append(
        f'<rect x="{num(x)}" y="{num(y)}" width="{num(width)}" height="{num(height)}" '
        f'rx="16" fill="url(#stats-tile)" stroke="{TILE_STROKE}"/>'
    )
    parts.append(text(x + 20, y + 32, title, 16, WHITE, 700))
    if not shares:
        parts.append(text(x + 20, y + height / 2 + 8, "No language data yet", 14, MUTED))
        return

    outer_pad = 22
    radius = 58
    stroke = 15
    outer = radius + stroke / 2
    cx = x + width - outer_pad - outer
    area_top = y + 50
    area_bottom = y + height - 16
    cy = (area_top + area_bottom) / 2
    pct_right = cx - outer - 18
    name_x = x + 42
    name_limit = pct_right - estimate_width("100%", 13) - 12 - name_x

    if len(shares) >= 7:
        row_h = 22
    elif len(shares) >= 5:
        row_h = 24
    else:
        row_h = 30
    block = row_h * len(shares)
    baseline = cy - block / 2 + 4
    for name, pct in shares:
        color = colors.get(name, OTHER_COLOR)
        dot_y = baseline - 4
        parts.append(f'<circle cx="{num(x + 26)}" cy="{num(dot_y)}" r="4.5" fill="{color}"/>')
        parts.append(text(name_x, baseline, ellipsize(name, 13, name_limit), 13, INK))
        parts.append(text(pct_right, baseline, f"{pct}%", 13, MUTED, anchor="end"))
        baseline += row_h

    gap = 2.6 if len(shares) > 1 else 0
    available = 360 - gap * len(shares)
    angle = 0.0
    for index, (name, pct) in enumerate(shares):
        color = colors.get(name, OTHER_COLOR)
        if len(shares) == 1:
            parts.append(
                f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(radius)}" fill="none" '
                f'stroke="{color}" stroke-width="{stroke}"/>'
            )
            break
        sweep = available * (pct / 100)
        path = arc_path(cx, cy, radius, angle, angle + sweep)
        if path:
            parts.append(path.replace('fill="none"/>', f'fill="none" stroke="{color}" stroke-width="{stroke}"/>'))
        angle += sweep + gap

    top_name, top_pct = shares[0]
    pct_label = f"{top_pct}%"
    pct_size = 22 if len(pct_label) <= 3 else 18
    hole = (radius - stroke / 2) * 2 - 14
    name_size = 11
    while name_size > 8 and estimate_width(top_name, name_size) > hole:
        name_size -= 0.5
    parts.append(text(cx, cy - 1, pct_label, pct_size, WHITE, 700, anchor="middle"))
    parts.append(text(cx, cy + 16, top_name, name_size, MUTED, anchor="middle"))


def render(dashboard: Dashboard) -> str:
    width = 1000
    margin = 24
    gap = 14
    inner = width - margin * 2
    tile_y = 100
    tile_h = 170
    side_w = 276
    center_w = inner - side_w * 2 - gap * 2
    chart_y = tile_y + tile_h + gap
    chart_h = 236
    panel_y = chart_y + chart_h + gap
    panel_h = 252
    panel_w = (inner - gap) / 2
    height = panel_y + panel_h + 22

    colors = color_map(dashboard.by_repo, dashboard.by_commit)
    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!-- Generated by scripts/generate_stats.py from the GitHub API. Do not edit by hand. -->",
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{num(height)}" '
            f'viewBox="0 0 {width} {num(height)}" role="img" aria-labelledby="stats-title stats-desc">'
        ),
        f"<title id=\"stats-title\">{xml_escape(TITLE)} — Arosh Wijesinghe</title>",
        f"<desc id=\"stats-desc\">{xml_escape(describe(dashboard))}</desc>",
        "<defs>",
        '<linearGradient id="stats-tile" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#22274C"/><stop offset="1" stop-color="#171A34"/></linearGradient>',
        '<linearGradient id="stats-tile-hot" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#283056"/><stop offset="1" stop-color="#1A1D3A"/></linearGradient>',
        '<linearGradient id="stats-accent" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{TEAL}"/>'
        f'<stop offset="0.55" stop-color="{TEAL}" stop-opacity="0.28"/>'
        f'<stop offset="1" stop-color="{PINK}"/></linearGradient>',
        '<linearGradient id="stats-ring" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{TEAL}"/>'
        f'<stop offset="0.52" stop-color="{GOLD}"/>'
        f'<stop offset="1" stop-color="{PINK}"/></linearGradient>',
        '<linearGradient id="stats-bar-peak" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#C8FFF4"/>'
        f'<stop offset="0.42" stop-color="{TEAL}"/>'
        '<stop offset="1" stop-color="#2FA99A"/></linearGradient>',
        '<linearGradient id="stats-bar" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#FFC4DE"/>'
        f'<stop offset="0.45" stop-color="{PINK}"/>'
        '<stop offset="1" stop-color="#D46498"/></linearGradient>',
        '<radialGradient id="stats-glow-tr" cx="0.92" cy="0" r="0.62" gradientUnits="objectBoundingBox">'
        f'<stop offset="0" stop-color="{TEAL}" stop-opacity="0.16"/>'
        f'<stop offset="1" stop-color="{TEAL}" stop-opacity="0"/></radialGradient>',
        '<radialGradient id="stats-glow-bl" cx="0.02" cy="1" r="0.55" gradientUnits="objectBoundingBox">'
        f'<stop offset="0" stop-color="{PINK}" stop-opacity="0.12"/>'
        f'<stop offset="1" stop-color="{PINK}" stop-opacity="0"/></radialGradient>',
        '<pattern id="stats-dots" width="22" height="22" patternUnits="userSpaceOnUse">'
        f'<circle cx="1.2" cy="1.2" r="0.7" fill="{MUTED}" fill-opacity="0.22"/></pattern>',
        "</defs>",
        f'<rect width="{width}" height="{num(height)}" rx="26" fill="{NAVY}"/>',
        f'<rect width="{width}" height="{num(height)}" rx="26" fill="url(#stats-glow-tr)"/>',
        f'<rect width="{width}" height="{num(height)}" rx="26" fill="url(#stats-glow-bl)"/>',
        f'<rect width="{width}" height="{num(height)}" rx="26" fill="url(#stats-dots)"/>',
        f'<g font-family="{FONT}">',
        f'<rect x="42" y="24" width="32" height="4" rx="2" fill="{TEAL}"/>',
        text(42, 58, TITLE, 28, WHITE, 700),
        text(42, 80, SUBTITLE, 14, MUTED),
    ]

    # Total contributions
    parts.append(
        f'<rect x="{margin}" y="{tile_y}" width="{side_w}" height="{tile_h}" rx="16" '
        f'fill="url(#stats-tile)" stroke="{TILE_STROKE}"/>'
    )
    parts.append(text(margin + 20, tile_y + 38, "Lifetime contributions", 13, MUTED))
    total_label = fmt_int(dashboard.total)
    total_size = fit_size(total_label, side_w - 40, 48, 28, bold=True)
    parts.append(text(margin + 20, tile_y + 108, total_label, total_size, WHITE, 700))
    if dashboard.total_start:
        parts.append(
            text(margin + 20, tile_y + 142, f"{fmt_date(dashboard.total_start, True)} to present", 13, TEAL)
        )
    else:
        parts.append(text(margin + 20, tile_y + 142, "No contributions yet", 13, MUTED))

    # Current streak
    center_x = margin + side_w + gap
    parts.append(
        f'<rect x="{num(center_x)}" y="{tile_y}" width="{num(center_w)}" height="{tile_h}" rx="16" '
        f'fill="url(#stats-tile-hot)" stroke="url(#stats-accent)" stroke-width="1.5"/>'
    )
    ring_r = 46
    ring_sw = 11
    ring_cx = center_x + 24 + ring_r
    ring_cy = tile_y + tile_h / 2 + 2
    parts.append(
        f'<circle cx="{num(ring_cx)}" cy="{num(ring_cy)}" r="{ring_r + 16}" fill="{TEAL}" fill-opacity="0.05"/>'
    )
    parts.append(
        f'<circle cx="{num(ring_cx)}" cy="{num(ring_cy)}" r="{ring_r}" fill="none" '
        f'stroke="#2C3358" stroke-width="{ring_sw}"/>'
    )
    fraction = 0.0
    if dashboard.current_days > 0 and dashboard.longest_days > 0:
        fraction = min(1.0, dashboard.current_days / dashboard.longest_days)
        visual = 1.0 if fraction >= 0.999 else max(fraction, 0.045)
        if visual >= 0.999:
            parts.append(
                f'<circle cx="{num(ring_cx)}" cy="{num(ring_cy)}" r="{ring_r}" fill="none" '
                f'stroke="url(#stats-ring)" stroke-width="{ring_sw}"/>'
            )
            dot_angle = 0.0
        else:
            path = arc_path(ring_cx, ring_cy, ring_r, 0, 360 * visual)
            parts.append(
                path.replace(
                    'fill="none"/>',
                    'fill="none" stroke="url(#stats-ring)" '
                    f'stroke-width="{ring_sw}" stroke-linecap="round"/>',
                )
            )
            dot_angle = 360 * visual
        dot_x, dot_y = polar(ring_cx, ring_cy, ring_r, dot_angle)
        parts.append(f'<circle cx="{dot_x:.2f}" cy="{dot_y:.2f}" r="8" fill="{TEAL}" fill-opacity="0.35"/>')
        parts.append(f'<circle cx="{dot_x:.2f}" cy="{dot_y:.2f}" r="4.2" fill="{WHITE}"/>')

    ring_digits = str(dashboard.current_days)
    ring_size = 30 if len(ring_digits) <= 2 else 24 if len(ring_digits) == 3 else 18
    parts.append(text(ring_cx, ring_cy + 1, ring_digits, ring_size, WHITE, 700, anchor="middle"))
    parts.append(text(ring_cx, ring_cy + 18, day_word(dashboard.current_days), 11, MUTED, anchor="middle"))

    info_x = ring_cx + ring_r + 22
    info_w = center_x + center_w - 16 - info_x
    if dashboard.current_days and dashboard.current_start and dashboard.current_end:
        span = fmt_span(dashboard.current_start, dashboard.current_end, dashboard.today)
        note = streak_note(dashboard.current_days, dashboard.longest_days)
        parts.append(text(info_x, ring_cy - 16, "Current streak", fit_size("Current streak", info_w, 16, 13, True), WHITE, 700))
        parts.append(text(info_x, ring_cy + 6, span, fit_size(span, info_w, 13, 11), TEAL))
        parts.append(text(info_x, ring_cy + 26, note, fit_size(note, info_w, 12, 10), MUTED))
    else:
        parts.append(text(info_x, ring_cy - 6, "Current streak", 16, WHITE, 700))
        parts.append(text(info_x, ring_cy + 16, "No active streak", 12, MUTED))

    # Longest streak
    right_x = center_x + center_w + gap
    parts.append(
        f'<rect x="{num(right_x)}" y="{tile_y}" width="{side_w}" height="{tile_h}" rx="16" '
        f'fill="url(#stats-tile)" stroke="{TILE_STROKE}"/>'
    )
    parts.append(text(right_x + 20, tile_y + 38, "Longest streak", 13, MUTED))
    longest_label = fmt_int(dashboard.longest_days)
    longest_unit = day_word(dashboard.longest_days)
    longest_size = fit_size(f"{longest_label} {longest_unit}", side_w - 48, 48, 28, bold=True)
    longest_w = estimate_width(longest_label, longest_size, bold=True)
    parts.append(text(right_x + 20, tile_y + 108, longest_label, longest_size, WHITE, 700))
    parts.append(text(right_x + 20 + longest_w + 10, tile_y + 104, longest_unit, 16, MUTED))
    if dashboard.longest_days and dashboard.longest_start and dashboard.longest_end:
        span = fmt_span(dashboard.longest_start, dashboard.longest_end, dashboard.today)
        parts.append(text(right_x + 20, tile_y + 142, span, fit_size(span, side_w - 40, 13, 11), TEAL))
    else:
        parts.append(text(right_x + 20, tile_y + 142, "No streak yet", 13, MUTED))

    # Commits by hour
    parts.append(
        f'<rect x="{margin}" y="{chart_y}" width="{inner}" height="{chart_h}" rx="16" '
        f'fill="url(#stats-tile)" stroke="{TILE_STROKE}"/>'
    )
    parts.append(text(margin + 20, chart_y + 32, "Commits by hour", 16, WHITE, 700))
    parts.append(text(margin + inner - 20, chart_y + 32, "UTC+5:30", 12, MUTED, anchor="end"))

    peak = max(dashboard.hours) if dashboard.hours else 0
    axis = nice_axis(peak if peak > 0 else 4)
    ticks = axis_ticks(axis)
    y_label_w = max(estimate_width(fmt_int(tick), 11) for tick in ticks)
    plot_left = margin + 18 + y_label_w + 10
    plot_right = margin + inner - 18
    grid_top = chart_y + 78
    baseline = chart_y + chart_h - 36
    plot_h = baseline - grid_top
    for tick in ticks:
        tick_y = baseline if axis == 0 else baseline - (tick / axis) * plot_h
        opacity = "0.28" if tick == 0 else "0.12"
        parts.append(
            f'<line x1="{num(plot_left)}" y1="{num(tick_y)}" x2="{num(plot_right)}" y2="{num(tick_y)}" '
            f'stroke="{MUTED}" stroke-opacity="{opacity}"/>'
        )
        parts.append(text(plot_left - 8, tick_y + 4, fmt_int(tick), 11, MUTED, anchor="end"))

    slot = (plot_right - plot_left) / 24
    bar_w = slot * 0.64
    chosen = peak_hours(dashboard.hours)
    cluster = main_peak_cluster(dashboard.hours, chosen)
    for hour, count in enumerate(dashboard.hours):
        if count <= 0 or axis <= 0:
            continue
        bar_h = max(3.0, (count / axis) * plot_h)
        bar_x = plot_left + slot * hour + (slot - bar_w) / 2
        bar_y = baseline - bar_h
        path = rounded_top(bar_x, bar_y, bar_w, bar_h, 4)
        if not path:
            continue
        fill = "url(#stats-bar-peak)" if hour in chosen else "url(#stats-bar)"
        parts.append(path.replace("<path ", f'<path fill="{fill}" '))

    if cluster:
        cluster_left = plot_left + slot * cluster[0]
        cluster_right = plot_left + slot * (cluster[-1] + 1)
        label = "Peak hour" if len(chosen) == 1 else "Peak hours"
        pill_w = estimate_width(label, 11, bold=True) + 18
        pill_h = 18
        pill_x = (cluster_left + cluster_right) / 2 - pill_w / 2
        pill_x = max(plot_left, min(pill_x, plot_right - pill_w))
        tallest = max(dashboard.hours[hour] for hour in cluster)
        tallest_top = baseline - max(3.0, (tallest / axis) * plot_h)
        # Sit just above the tallest highlighted bar. Clamp so the tag stays
        # below the chart title when that bar reaches the top gridline.
        pill_y = max(chart_y + 44, tallest_top - pill_h - 8)
        parts.append(
            f'<rect x="{num(pill_x)}" y="{num(pill_y)}" width="{num(pill_w)}" height="{pill_h}" rx="9" '
            f'fill="#102C2A" stroke="{TEAL}" stroke-opacity="0.55"/>'
        )
        parts.append(text(pill_x + pill_w / 2, pill_y + 13, label, 11, TEAL, 700, anchor="middle"))

    if dashboard.commits == 0:
        parts.append(
            text((plot_left + plot_right) / 2, (grid_top + baseline) / 2, "No commits recorded", 13, MUTED, anchor="middle")
        )

    for hour in (0, 3, 6, 9, 12, 15, 18, 21, 23):
        label_x = plot_left + slot * hour + slot / 2
        parts.append(text(label_x, baseline + 18, f"{hour:02d}", 11, MUTED, anchor="middle"))

    # Language panels
    render_language_panel(
        parts, margin, panel_y, panel_w, panel_h, "Top languages by repository", dashboard.by_repo, colors
    )
    render_language_panel(
        parts,
        margin + panel_w + gap,
        panel_y,
        panel_w,
        panel_h,
        "Top languages by commit",
        dashboard.by_commit,
        colors,
    )

    parts.append("</g>")
    parts.append(
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{num(height - 1)}" rx="26" '
        f'fill="none" stroke="#343B66"/>'
    )
    parts.append("</svg>")
    parts.append("")
    return "\n".join(parts)


# --- cli -----------------------------------------------------------------


def load_token() -> str:
    for key in ("STATS_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            print(f"Using {key} for the GitHub API", file=sys.stderr)
            return value
    raise SystemExit(
        "No GitHub token found. Set STATS_TOKEN (optional PAT) or pass "
        "GITHUB_TOKEN from the Actions workflow (secrets.GITHUB_TOKEN)."
    )


def resolve_username(argument: str | None) -> str:
    if argument:
        return argument.strip()
    env_name = os.environ.get("GITHUB_USERNAME", "").strip()
    if env_name:
        return env_name
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if "/" in repository:
        return repository.split("/", 1)[0]
    return "aroshwijesinghe"


def write_atomic(path: str, contents: str) -> None:
    dest = Path(path)
    if dest.parent and str(dest.parent) not in ("", "."):
        dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.name + ".tmp")
    temporary.write_text(contents, encoding="utf-8")
    temporary.replace(dest)


def dashboard_to_json(dashboard: Dashboard) -> dict:
    def iso(day: date | None) -> str | None:
        return day.isoformat() if day else None

    return {
        "total": dashboard.total,
        "total_start": iso(dashboard.total_start),
        "today": dashboard.today.isoformat(),
        "current_days": dashboard.current_days,
        "current_start": iso(dashboard.current_start),
        "current_end": iso(dashboard.current_end),
        "longest_days": dashboard.longest_days,
        "longest_start": iso(dashboard.longest_start),
        "longest_end": iso(dashboard.longest_end),
        "hours": dashboard.hours,
        "commits": dashboard.commits,
        "by_repo": dashboard.by_repo,
        "by_commit": dashboard.by_commit,
    }


def dashboard_from_json(path: str) -> Dashboard:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))

    def parse(value: str | None) -> date | None:
        return date.fromisoformat(value) if value else None

    return Dashboard(
        total=int(raw["total"]),
        total_start=parse(raw["total_start"]),
        today=date.fromisoformat(raw["today"]),
        current_days=int(raw["current_days"]),
        current_start=parse(raw["current_start"]),
        current_end=parse(raw["current_end"]),
        longest_days=int(raw["longest_days"]),
        longest_start=parse(raw["longest_start"]),
        longest_end=parse(raw["longest_end"]),
        hours=[int(value) for value in raw["hours"]],
        commits=int(raw["commits"]),
        by_repo=[(name, int(pct)) for name, pct in raw["by_repo"]],
        by_commit=[(name, int(pct)) for name, pct in raw["by_commit"]],
    )


def print_summary(dashboard: Dashboard, output: str) -> None:
    print(f"Wrote {output}")
    if dashboard.total_start:
        span = f"{fmt_date(dashboard.total_start, True)} to present"
    else:
        span = "no contributions"
    print(f"Total contributions: {dashboard.total:,} ({span})")
    print(
        "Current streak: "
        f"{dashboard.current_days} {day_word(dashboard.current_days)}"
        + (
            f" ({fmt_span(dashboard.current_start, dashboard.current_end, dashboard.today)})"
            if dashboard.current_start and dashboard.current_end
            else ""
        )
    )
    print(
        "Longest streak: "
        f"{dashboard.longest_days} {day_word(dashboard.longest_days)}"
        + (
            f" ({fmt_span(dashboard.longest_start, dashboard.longest_end, dashboard.today)})"
            if dashboard.longest_start and dashboard.longest_end
            else ""
        )
    )
    print(f"Commits in hour chart: {dashboard.commits:,}")
    if dashboard.commits:
        busiest = max(range(24), key=lambda hour: dashboard.hours[hour])
        print(f"Busiest hour (Asia/Colombo): {busiest:02d}:00 ({dashboard.hours[busiest]} commits)")
    print("By repository: " + ", ".join(f"{name} {pct}%" for name, pct in dashboard.by_repo))
    print("By commit: " + ", ".join(f"{name} {pct}%" for name, pct in dashboard.by_commit))


def run_self_test() -> None:
    assert colombo_hour("2026-11-26T19:33:10Z") == 1
    assert colombo_hour("2026-11-26T05:36:58Z") == 11
    assert colombo_hour("2026-11-26T18:30:00Z") == 0

    today = date(2026, 12, 6)
    quiet = compute_streaks({}, today)
    assert quiet.total == 0 and quiet.current_days == 0 and quiet.longest_days == 0

    grace = compute_streaks(
        {
            date(2026, 12, 1): 1,
            date(2026, 12, 2): 1,
            date(2026, 12, 4): 2,
            date(2026, 12, 5): 2,
            date(2026, 12, 6): 0,
        },
        today,
    )
    assert grace.current_days == 2
    assert grace.current_start == date(2026, 12, 4)
    assert grace.current_end == date(2026, 12, 5)
    assert grace.longest_days == 2
    assert grace.longest_start == date(2026, 12, 4)
    assert grace.total == 6

    active = compute_streaks(
        {
            date(2026, 11, 1): 1,
            date(2026, 11, 2): 1,
            date(2026, 12, 5): 3,
            date(2026, 12, 6): 4,
        },
        today,
    )
    assert active.current_days == 2
    assert active.current_end == today
    assert (active.longest_start, active.longest_end) == (date(2026, 12, 5), date(2026, 12, 6))
    assert active.total_start == date(2026, 11, 1)

    tied = top_shares({"C": 1, "A": 1, "B": 1})
    assert [name for name, _pct in tied] == ["A", "B", "C"]
    assert sum(pct for _name, pct in tied) == 100
    assert sorted(pct for _name, pct in tied) == [33, 33, 34]

    grouped = top_shares({"A": 50, "B": 20, "C": 10, "D": 8, "E": 6, "F": 3, "G": 2, "H": 1})
    assert grouped[-1][0] == "Other"
    assert sum(pct for _name, pct in grouped) == 100
    assert len(grouped) == 6
    assert grouped[0][0] == "A"

    assert streak_note(0, 10) == "No active streak"
    assert streak_note(10, 10) == "Matches the longest streak"
    assert streak_note(9, 10) == "1 day from the record"
    assert fmt_span(date(2026, 7, 4), date(2026, 8, 25), today) == "Jul 4 to Aug 25"
    assert fmt_span(date(2025, 12, 30), date(2026, 1, 2), today) == "Dec 30, 2025 to Jan 2, 2026"

    peaks = peak_hours([0, 10, 9, 8, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 1, 0])
    assert peaks == {1, 2, 3}

    sample = Dashboard(
        total=3,
        total_start=date(2026, 12, 5),
        today=today,
        current_days=2,
        current_start=date(2026, 12, 5),
        current_end=today,
        longest_days=2,
        longest_start=date(2026, 12, 5),
        longest_end=today,
        hours=[0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0],
        commits=3,
        by_repo=[("Python", 60), ("JavaScript", 40)],
        by_commit=[("Python", 100)],
    )
    svg = render(sample)
    assert svg.startswith("<?xml")
    assert TITLE in svg and SUBTITLE in svg
    assert "Python" in svg and "60%" in svg
    assert "<script" not in svg and "foreignObject" not in svg
    assert 'font-family="' in svg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the GitHub stats dashboard SVG.")
    parser.add_argument("--username", help="GitHub login. Defaults to GITHUB_USERNAME, the repo owner, or aroshwijesinghe.")
    parser.add_argument("--output", default="github-stats.svg", help="Where to write the SVG.")
    parser.add_argument("--landscape-output", help="Render the matching last-year calendar too.")
    parser.add_argument("--self-test", action="store_true", help="Run calculation checks and exit.")
    parser.add_argument("--dump-json", help="Write the fetched dashboard data as JSON.")
    parser.add_argument("--from-json", help="Render from a previous JSON dump instead of calling the API.")
    args = parser.parse_args(argv)

    if args.self_test:
        run_self_test()
        print("self-test ok")
        return 0

    try:
        if args.from_json:
            dashboard = dashboard_from_json(args.from_json)
        else:
            import generate_contribution_landscape as landscape
            token, login = load_token(), resolve_username(args.username)
            recent = landscape.fetch_landscape(token, login)
            dashboard = build_dashboard(token, login, recent)
            if args.landscape_output:
                write_atomic(args.landscape_output, landscape.render(recent))
            if args.dump_json:
                write_atomic(
                    args.dump_json,
                    json.dumps(dashboard_to_json(dashboard), indent=2) + "\n",
                )
    except GitHubError as error:
        raise SystemExit(str(error)) from error

    if len(dashboard.hours) != 24:
        raise SystemExit("Hour histogram must contain 24 buckets.")
    write_atomic(args.output, render(dashboard))
    print_summary(dashboard, args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
