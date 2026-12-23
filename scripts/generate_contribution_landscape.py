#!/usr/bin/env python3
"""Generate the Contribution landscape 3D calendar SVG for the profile README.

Fetches the last-year contribution calendar from GitHub GraphQL
(api.github.com/graphql) and renders isometric bars in the README palette
(navy / teal / pink / gold), matching the approved preview mockup.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path

GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"
USER_AGENT = "aroshwijesinghe-contribution-landscape"
MAX_ATTEMPTS = 8
RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}

NAVY = "#131530"
TEAL = "#67E8D3"
PINK = "#FF8BBE"
GOLD = "#FFD499"
MUTED = "#AAB4C0"
WHITE = "#FFFFFF"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, Arimo, 'Liberation Sans', sans-serif"

# Isometric layout tuned to the approved mockup.
ORIGIN_X = 164.2
ORIGIN_Y = 182.6
WEEK_DX = 14.6
WEEK_DY = 5.6
DAY_DX = -14.6
DAY_DY = 5.6
HALF_W = 13.2
HALF_H = 4.9
MAX_BAR_H = 96.0

LEVEL_COLORS = {
    0: {"top": "#232850", "left": "#232850", "right": "#232850", "stroke": "#2A3058"},
    1: {"top": "#2E7F78", "left": "#1C4E4A", "right": "#143936", "stroke": "#34928A"},
    2: {"top": "#4FC7B6", "left": "#307B70", "right": "#235951", "stroke": "#5AE4D1"},
    3: {"top": "#67E8D3", "left": "#3F8F82", "right": "#2E685E", "stroke": "#76FFF2"},
    4: {"top": "#FFD499", "left": "#9E835E", "right": "#725F44", "stroke": "#FFF3AF"},
}

LEVEL_FROM_NAME = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

CALENDAR_FIELDS = """
      startedAt
      endedAt
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          firstDay
          contributionDays {
            date
            contributionCount
            contributionLevel
          }
        }
      }
"""

CALENDAR_QUERY = f"""
query($login: String!) {{
  user(login: $login) {{
    contributionsCollection {{
{CALENDAR_FIELDS}
    }}
  }}
}}
"""

VIEWER_LOGIN_QUERY = """
query {
  viewer { login }
}
"""

VIEWER_CALENDAR_QUERY = f"""
query {{
  viewer {{
    login
    contributionsCollection {{
{CALENDAR_FIELDS}
    }}
  }}
}}
"""


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str) -> None:
        self.token = token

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
                    body = json.loads(response.read().decode())
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")
                last_error = f"HTTP {error.code} during {label}: {detail[:300]}"
                if error.code in RETRYABLE_HTTP or (
                    error.code == 403 and "rate limit" in detail.lower()
                ):
                    wait = min(2**attempt * 5, 90)
                    print(f"{label}: sleeping {wait}s ({last_error})", file=sys.stderr)
                    time.sleep(wait)
                    continue
                raise GitHubError(last_error) from error
            except urllib.error.URLError as error:
                last_error = f"network error during {label}: {error}"
                wait = min(2**attempt, 30)
                print(f"{label}: {last_error}; retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue

            errors = body.get("errors") or []
            if errors and body.get("data") is None:
                messages = "; ".join(item.get("message", "") for item in errors)
                last_error = f"{label}: {messages}"
                if "rate limit" in messages.lower() or "timeout" in messages.lower():
                    time.sleep(min(2**attempt * 5, 90))
                    continue
                raise GitHubError(last_error)
            if errors:
                print(f"warning: {label}: {errors}", file=sys.stderr)
            data = body.get("data")
            if data is None:
                last_error = f"{label}: empty GraphQL data"
                time.sleep(min(2**attempt * 5, 90))
                continue
            return data
        raise GitHubError(f"GitHub GraphQL API failed after retries ({last_error})")


@dataclass
class DayCell:
    day: date
    count: int
    level: int
    week_index: int
    day_index: int


@dataclass
class Landscape:
    days: list[DayCell]
    total: int
    start: date
    end: date
    tallest_day: date | None
    tallest_count: int


def load_token() -> str:
    # Prefer a personal access token. Empty secrets must fall through:
    # Actions sets STATS_TOKEN to "" when the repository secret is unset.
    for key in ("STATS_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            print(f"Using {key} for the GitHub API", file=sys.stderr)
            return value
    raise SystemExit(
        "No GitHub token found. Set STATS_TOKEN (PAT for private contributions) "
        "or GITHUB_TOKEN."
    )


def authenticated_login(gh: GitHub) -> str | None:
    """Return the token owner when GitHub identifies one.

    Classic and fine-grained PATs can call viewer. Actions GITHUB_TOKEN is an
    installation token, so viewer is the bot and must not be used as the
    profile subject.
    """
    try:
        data = gh.query(VIEWER_LOGIN_QUERY, label="viewer")
    except GitHubError as error:
        print(f"viewer lookup unavailable ({error}); querying user(login)", file=sys.stderr)
        return None
    login = ((data or {}).get("viewer") or {}).get("login") or ""
    return login or None


def contribution_collection(gh: GitHub, login: str) -> dict:
    """Last-year contributionsCollection for the profile owner.

    A PAT that belongs to the profile owner is queried through viewer so
    private contributions are included when GitHub allows it. Any other
    token, including Actions GITHUB_TOKEN, uses user(login).
    """
    viewer = authenticated_login(gh)
    if viewer and viewer.lower() == login.lower():
        print(f"Using viewer contributionsCollection for {login}", file=sys.stderr)
        data = gh.query(VIEWER_CALENDAR_QUERY, label="calendar")
        user = data.get("viewer")
    else:
        if viewer:
            print(
                f"Token authenticates as {viewer}; querying user({login}) contributions",
                file=sys.stderr,
            )
        data = gh.query(CALENDAR_QUERY, {"login": login}, label="calendar")
        user = data.get("user")
    if not user:
        raise GitHubError(f"GitHub user {login!r} was not found.")
    collection = user.get("contributionsCollection")
    if not collection:
        raise GitHubError(f"GitHub did not return contributions for {login!r}.")
    return collection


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


def fetch_landscape(token: str, login: str) -> Landscape:
    gh = GitHub(token)
    print(f"Fetching contribution calendar for {login}", file=sys.stderr)
    collection = contribution_collection(gh, login)
    calendar = collection["contributionCalendar"]
    restricted = int(collection.get("restrictedContributionsCount") or 0)
    weeks = calendar["weeks"] or []
    days: list[DayCell] = []
    tallest_day: date | None = None
    tallest_count = 0
    for week_index, week in enumerate(weeks):
        for node in week.get("contributionDays") or []:
            counted = date.fromisoformat(node["date"])
            count = int(node.get("contributionCount") or 0)
            level_name = (node.get("contributionLevel") or "NONE").upper()
            level = LEVEL_FROM_NAME.get(level_name)
            if level is None:
                level = 0 if count <= 0 else min(4, max(1, count))
            days.append(
                DayCell(
                    day=counted,
                    count=count,
                    level=level if count > 0 else 0,
                    week_index=week_index,
                    day_index=(counted.weekday() + 1) % 7,
                )
            )
            if count > tallest_count:
                tallest_count = count
                tallest_day = counted
    if not days or any((b.day - a.day).days != 1 for a, b in zip(days, days[1:])):
        raise GitHubError("Missing or discontinuous GitHub contribution calendar")
    total = int(calendar["totalContributions"])
    summed = sum(cell.count for cell in days)
    if summed != total:
        raise GitHubError("GitHub calendar total disagrees with its daily counts")
    print(
        f"Last-year calendar {days[0].day} to {days[-1].day}: {total} contributions"
        + (f" ({restricted} restricted)" if restricted else ""),
        file=sys.stderr,
    )
    if restricted:
        print(
            "Restricted contributions are private counts GitHub included or withheld "
            "for this token. A STATS_TOKEN PAT for the profile owner is required when "
            "the Actions GITHUB_TOKEN calendar is lower than the profile.",
            file=sys.stderr,
        )
    return Landscape(
        days=days,
        total=total,
        start=days[0].day,
        end=days[-1].day,
        tallest_day=tallest_day,
        tallest_count=tallest_count,
    )


def cell_center(week_index: int, day_index: int) -> tuple[float, float]:
    return (
        ORIGIN_X + week_index * WEEK_DX + day_index * DAY_DX,
        ORIGIN_Y + week_index * WEEK_DY + day_index * DAY_DY,
    )


def diamond(cx: float, cy: float) -> str:
    return (
        f"{cx:.1f},{cy - HALF_H:.1f} "
        f"{cx + HALF_W:.1f},{cy:.1f} "
        f"{cx:.1f},{cy + HALF_H:.1f} "
        f"{cx - HALF_W:.1f},{cy:.1f}"
    )


def fmt_month_year(day: date) -> str:
    return f"{MONTHS[day.month - 1]} {day.year}"


def fmt_day(day: date) -> str:
    return f"{MONTHS[day.month - 1]} {day.day}, {day.year}"


def bar_height(count: int, max_count: int) -> float:
    if count <= 0 or max_count <= 0:
        return 0.0
    return max(6.0, (count / max_count) * MAX_BAR_H)


def render_cell(cell: DayCell, max_count: int) -> list[str]:
    cx, cy = cell_center(cell.week_index, cell.day_index)
    colors = LEVEL_COLORS[cell.level if cell.count > 0 else 0]
    height = bar_height(cell.count, max_count)
    parts: list[str] = []
    if height <= 0:
        parts.append(
            f'<polygon points="{diamond(cx, cy)}" fill="{colors["top"]}" '
            f'stroke="{colors["stroke"]}" stroke-width="0.4"/>'
        )
        return parts

    top_cy = cy - height
    # Left face (west)
    parts.append(
        "<polygon points=\""
        f"{cx - HALF_W:.1f},{top_cy:.1f} "
        f"{cx:.1f},{top_cy + HALF_H:.1f} "
        f"{cx:.1f},{cy + HALF_H:.1f} "
        f"{cx - HALF_W:.1f},{cy:.1f}"
        f"\" fill=\"{colors['left']}\"/>"
    )
    # Right face (east)
    parts.append(
        "<polygon points=\""
        f"{cx:.1f},{top_cy + HALF_H:.1f} "
        f"{cx + HALF_W:.1f},{top_cy:.1f} "
        f"{cx + HALF_W:.1f},{cy:.1f} "
        f"{cx:.1f},{cy + HALF_H:.1f}"
        f"\" fill=\"{colors['right']}\"/>"
    )
    # Top face
    parts.append(
        f'<polygon points="{diamond(cx, top_cy)}" fill="{colors["top"]}" '
        f'stroke="{colors["stroke"]}" stroke-width="0.4"/>'
    )
    return parts


def month_labels(days: list[DayCell]) -> list[str]:
    labels: list[str] = []
    seen: set[tuple[int, int]] = set()
    for cell in days:
        key = (cell.day.year, cell.day.month)
        if key in seen or cell.day.day > 7:
            continue
        # Prefer the Sunday/Monday edge of the week for label anchors.
        if cell.day_index not in (0, 1):
            continue
        seen.add(key)
        cx, cy = cell_center(cell.week_index, 6)
        labels.append(
            f'<text x="{cx - 40:.1f}" y="{cy + 28:.1f}" text-anchor="end" '
            f'fill="{MUTED}" font-size="12">{MONTHS[cell.day.month - 1]}</text>'
        )
    return labels


def render(landscape: Landscape) -> str:
    max_count = max((cell.count for cell in landscape.days), default=0)
    body: list[str] = []
    # Paint back-to-front along the isometric depth.
    ordered = sorted(
        landscape.days,
        key=lambda cell: (cell.week_index + cell.day_index, cell.week_index, cell.day_index),
    )
    for cell in ordered:
        body.extend(render_cell(cell, max_count))
    body.extend(month_labels(landscape.days))

    range_label = f"{fmt_month_year(landscape.start)} – {fmt_month_year(landscape.end)}"
    if landscape.tallest_day and landscape.tallest_count:
        tallest = (
            f"Tallest day · {fmt_day(landscape.tallest_day)} · "
            f"{landscape.tallest_count:,} contributions"
        )
    else:
        tallest = "No contributions in the last year"

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="590" viewBox="0 0 1000 590" role="img" aria-labelledby="title desc">
<title id="title">Contribution landscape</title>
<desc id="desc">3D contribution calendar for the last year. {landscape.total:,} contributions from {landscape.start.isoformat()} to {landscape.end.isoformat()}. {tallest}.</desc>
<defs>
<linearGradient id="c3-tile" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#22274C"/><stop offset="1" stop-color="#171A34"/></linearGradient>
<linearGradient id="c3-accent" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#67E8D3"/><stop offset="0.55" stop-color="#67E8D3" stop-opacity="0.28"/><stop offset="1" stop-color="#FF8BBE"/></linearGradient>
<radialGradient id="c3-glow-tr" cx="0.92" cy="0" r="0.62" gradientUnits="objectBoundingBox"><stop offset="0" stop-color="#67E8D3" stop-opacity="0.16"/><stop offset="1" stop-color="#67E8D3" stop-opacity="0"/></radialGradient>
<radialGradient id="c3-glow-bl" cx="0.02" cy="1" r="0.55" gradientUnits="objectBoundingBox"><stop offset="0" stop-color="#FF8BBE" stop-opacity="0.12"/><stop offset="1" stop-color="#FF8BBE" stop-opacity="0"/></radialGradient>
<pattern id="c3-dots" width="22" height="22" patternUnits="userSpaceOnUse"><circle cx="1.2" cy="1.2" r="0.7" fill="#AAB4C0" fill-opacity="0.22"/></pattern>
</defs>
<rect width="1000" height="590" rx="26" fill="{NAVY}"/>
<rect width="1000" height="590" rx="26" fill="url(#c3-glow-tr)"/>
<rect width="1000" height="590" rx="26" fill="url(#c3-glow-bl)"/>
<rect width="1000" height="590" rx="26" fill="url(#c3-dots)"/>
<g font-family="{FONT}">
<rect x="42" y="24" width="32" height="4" rx="2" fill="{TEAL}"/>
<text x="42" y="58" fill="{WHITE}" font-size="28" font-weight="700">Contribution landscape</text>
<text x="42" y="80" fill="{MUTED}" font-size="14">3D view of the last year · {range_label}</text>
<text x="958" y="46" text-anchor="end" fill="{WHITE}" font-size="26" font-weight="700">{landscape.total:,}</text>
<text x="958" y="68" text-anchor="end" fill="{MUTED}" font-size="13">contributions in the last year</text>
{"".join(body)}
<text x="42" y="560" fill="{MUTED}" font-size="12.5">Less</text>
<rect x="78" y="548" width="14" height="14" rx="3" fill="#232850"/>
<rect x="98" y="548" width="14" height="14" rx="3" fill="#2E7F78"/>
<rect x="118" y="548" width="14" height="14" rx="3" fill="#4FC7B6"/>
<rect x="138" y="548" width="14" height="14" rx="3" fill="#67E8D3"/>
<rect x="158" y="548" width="14" height="14" rx="3" fill="#FFD499"/>
<text x="184" y="560" fill="{MUTED}" font-size="12.5">More</text>
<text x="958" y="560" text-anchor="end" fill="{MUTED}" font-size="12.5">{tallest}</text>
</g>
</svg>
"""


def write_atomic(path: str, contents: str) -> None:
    dest = Path(path)
    if dest.parent and str(dest.parent) not in ("", "."):
        dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.name + ".tmp")
    temporary.write_text(contents, encoding="utf-8")
    temporary.replace(dest)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the 3D contribution landscape SVG.")
    parser.add_argument("--username", help="GitHub login.")
    parser.add_argument("--output", default="contribution-landscape.svg")
    args = parser.parse_args(argv)

    try:
        landscape = fetch_landscape(load_token(), resolve_username(args.username))
    except GitHubError as error:
        raise SystemExit(str(error)) from error

    write_atomic(args.output, render(landscape))
    print(f"Wrote {args.output}")
    print(f"Total contributions: {landscape.total:,} ({landscape.start} to {landscape.end})")
    if landscape.tallest_day:
        print(f"Tallest day: {landscape.tallest_day} ({landscape.tallest_count})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
