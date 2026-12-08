#!/usr/bin/env python3
"""Generate the GitHub achievements card SVG for the profile README.

GitHub has no official achievements API, so this scrapes the public profile
achievements tab, downloads the official badge PNGs, and embeds them as
base64 so they render through GitHub's image proxy. If scraping fails and an
existing SVG is present, the previous card is kept unchanged.
"""

from __future__ import annotations

import argparse
import base64
import html as html_lib
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (compatible; aroshwijesinghe-achievements-card/1.0; "
    "+https://github.com/aroshwijesinghe/aroshwijesinghe)"
)
MAX_ATTEMPTS = 6
RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}

NAVY = "#131530"
TEAL = "#67E8D3"
PINK = "#FF8BBE"
GOLD = "#FFD499"
MUTED = "#AAB4C0"
WHITE = "#FFFFFF"
TILE_STROKE = "#313862"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, Arimo, 'Liberation Sans', sans-serif"

TIER_COLORS = {
    "Bronze": TEAL,
    "Silver": MUTED,
    "Gold": GOLD,
    "Default": TEAL,
}
# Cycle accent strokes across cards for visual variety matching the preview.
ACCENT_CYCLE = [TEAL, PINK, GOLD, TEAL]

CARD_W = 226.0
CARD_H = 316.0
CARD_Y = 100.0
GAP = 16.0
LEFT = 24.0
IMG = 124.0
IMG_Y = 156.0


@dataclass
class Achievement:
    slug: str
    name: str
    image_url: str
    tier: str
    count: int


class ScrapeError(RuntimeError):
    pass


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


def http_get(url: str, *, label: str, binary: bool = False) -> bytes | str:
    last_error = "unknown error"
    for attempt in range(MAX_ATTEMPTS):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "image/*" if binary else "text/html,application/xhtml+xml",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return raw if binary else raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")
            last_error = f"HTTP {error.code} during {label}: {detail[:200]}"
            if error.code in RETRYABLE_HTTP:
                wait = min(2**attempt * 5, 60)
                print(f"{label}: sleeping {wait}s ({last_error})", file=sys.stderr)
                time.sleep(wait)
                continue
            raise ScrapeError(last_error) from error
        except urllib.error.URLError as error:
            last_error = f"network error during {label}: {error}"
            wait = min(2**attempt, 30)
            print(f"{label}: {last_error}; retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise ScrapeError(f"Request failed after retries ({last_error})")


def tier_from_url(url: str) -> str:
    lowered = url.lower()
    for tier in ("bronze", "silver", "gold", "default"):
        if f"-{tier}-" in lowered or lowered.endswith(f"-{tier}.png"):
            return tier.capitalize() if tier != "default" else "Default"
    return "Default"


def parse_achievements(page_html: str, login: str) -> list[Achievement]:
    # Prefer the main achievements list; fall back to any achievement badges.
    pattern = re.compile(
        r'<a href="/[^"]+\?achievement=([a-z0-9-]+)[^"]*"[^>]*>\s*'
        r'<img[^>]+src="(https://github\.githubassets\.com/assets/[^"]+)"[^>]*'
        r'alt="Achievement:\s*([^"]+)"[^>]*>'
        r'(.*?)'
        r'</a>',
        re.I | re.S,
    )
    found: dict[str, Achievement] = {}
    for match in pattern.finditer(page_html):
        slug = match.group(1)
        image_url = html_lib.unescape(match.group(2))
        name = html_lib.unescape(match.group(3)).strip()
        trailing = match.group(4)
        count_match = re.search(r'>\s*x(\d+)\s*<', trailing)
        count = int(count_match.group(1)) if count_match else 1
        tier = tier_from_url(image_url)
        previous = found.get(slug)
        if previous is None or count > previous.count:
            found[slug] = Achievement(
                slug=slug,
                name=name,
                image_url=image_url,
                tier=tier,
                count=count,
            )

    if not found:
        # Sidebar-only fallback: unique alt/src pairs.
        loose = re.findall(
            r'<img[^>]+src="(https://github\.githubassets\.com/assets/[^"]+achievement[^"]*|https://github\.githubassets\.com/assets/[a-z0-9-]+-(?:bronze|silver|gold|default)-[^"]+)"[^>]*alt="Achievement:\s*([^"]+)"',
            page_html,
            flags=re.I,
        )
        if not loose:
            loose = re.findall(
                r'alt="Achievement:\s*([^"]+)"[^>]*src="(https://github\.githubassets\.com/assets/[^"]+)"|'
                r'src="(https://github\.githubassets\.com/assets/[^"]+)"[^>]*alt="Achievement:\s*([^"]+)"',
                page_html,
                flags=re.I,
            )
            normalized = []
            for groups in loose:
                if groups[0] and groups[1]:
                    normalized.append((groups[0], groups[1]))
                elif groups[2] and groups[3]:
                    normalized.append((groups[2], groups[3]))
            loose = normalized
        for image_url, name in loose:
            image_url = html_lib.unescape(image_url)
            name = html_lib.unescape(name).strip()
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            found[slug] = Achievement(
                slug=slug,
                name=name,
                image_url=image_url,
                tier=tier_from_url(image_url),
                count=1,
            )

    # Recover xN counts from nearby markup when the nested span parser missed them.
    for slug, achievement in list(found.items()):
        if achievement.count > 1:
            continue
        marker = f"achievement={slug}"
        idx = page_html.find(marker)
        if idx < 0:
            continue
        window = page_html[idx : idx + 500]
        count_match = re.search(r'>\s*x(\d+)\s*<', window)
        if count_match:
            found[slug] = Achievement(
                slug=achievement.slug,
                name=achievement.name,
                image_url=achievement.image_url,
                tier=achievement.tier,
                count=int(count_match.group(1)),
            )

    achievements = list(found.values())
    # Stable visual order matching the approved preview when present.
    preferred = ["pair-extraordinaire", "pull-shark", "yolo", "quickdraw"]
    rank = {slug: index for index, slug in enumerate(preferred)}
    achievements.sort(key=lambda item: (rank.get(item.slug, 100), item.name.lower()))
    if not achievements:
        raise ScrapeError(f"No achievements found on https://github.com/{login}?tab=achievements")
    return achievements


def download_badge(url: str) -> str:
    raw = http_get(url, label=f"badge {url.rsplit('/', 1)[-1]}", binary=True)
    assert isinstance(raw, bytes)
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def label_for(achievement: Achievement) -> str:
    if achievement.count > 1:
        return f"{achievement.tier} · x{achievement.count}"
    return achievement.tier


def accent_for(index: int, achievement: Achievement) -> str:
    if achievement.tier == "Gold":
        return GOLD
    if achievement.tier == "Bronze" and index % 2 == 1:
        return PINK
    if achievement.tier == "Default" and index % 3 == 2:
        return GOLD
    return ACCENT_CYCLE[index % len(ACCENT_CYCLE)]


def render(achievements: list[Achievement], badges: dict[str, str]) -> str:
    n = len(achievements)
    width = 1000
    height = 440
    cards: list[str] = []
    # Spread cards evenly across the preview width used by the mockup.
    if n <= 4:
        starts = [LEFT + index * (CARD_W + GAP) for index in range(n)]
    else:
        usable = width - 2 * LEFT
        slot = usable / n
        starts = [LEFT + index * slot + (slot - CARD_W) / 2 for index in range(n)]

    for index, achievement in enumerate(achievements):
        x = starts[index]
        cx = x + CARD_W / 2
        accent = accent_for(index, achievement)
        label = label_for(achievement)
        # Approximate pill width from label length.
        pill_w = max(71.0, 10.0 + len(label) * 7.2)
        pill_x = cx - pill_w / 2
        img = badges[achievement.slug]
        cards.append(
            f'<rect x="{x:.1f}" y="{CARD_Y}" width="{CARD_W:.1f}" height="{CARD_H}" '
            f'rx="16" fill="url(#ac-tile)" stroke="{TILE_STROKE}"/>'
            f'<image x="{cx - IMG / 2:.1f}" y="{IMG_Y}" width="{IMG}" height="{IMG}" '
            f'href="{img}" xlink:href="{img}" preserveAspectRatio="xMidYMid meet"/>'
            f'<text x="{cx:.1f}" y="332" text-anchor="middle" fill="{WHITE}" '
            f'font-size="19" font-weight="700">{html_lib.escape(achievement.name)}</text>'
            f'<rect x="{pill_x:.1f}" y="346" width="{pill_w:.1f}" height="24" rx="12" '
            f'fill="{NAVY}" stroke="{accent}" stroke-opacity="0.55"/>'
            f'<text x="{cx:.1f}" y="362.5" text-anchor="middle" fill="{accent}" '
            f'font-size="12.5" font-weight="600">{html_lib.escape(label)}</text>'
        )

    subtitle = f"Badges earned on GitHub · {n} achievement{'s' if n != 1 else ''}"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">
<title id="title">GitHub achievements</title>
<desc id="desc">{subtitle}. {", ".join(item.name for item in achievements)}.</desc>
<defs>
<linearGradient id="ac-tile" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#22274C"/><stop offset="1" stop-color="#171A34"/></linearGradient>
<radialGradient id="ac-glow-tr" cx="0.92" cy="0" r="0.62" gradientUnits="objectBoundingBox"><stop offset="0" stop-color="#67E8D3" stop-opacity="0.14"/><stop offset="1" stop-color="#67E8D3" stop-opacity="0"/></radialGradient>
<radialGradient id="ac-glow-bl" cx="0.08" cy="1" r="0.55" gradientUnits="objectBoundingBox"><stop offset="0" stop-color="#FF8BBE" stop-opacity="0.10"/><stop offset="1" stop-color="#FF8BBE" stop-opacity="0"/></radialGradient>
<pattern id="ac-dots" width="22" height="22" patternUnits="userSpaceOnUse"><circle cx="1.2" cy="1.2" r="0.7" fill="#AAB4C0" fill-opacity="0.22"/></pattern>
</defs>
<rect width="{width}" height="{height}" rx="26" fill="{NAVY}"/>
<rect width="{width}" height="{height}" rx="26" fill="url(#ac-glow-tr)"/>
<rect width="{width}" height="{height}" rx="26" fill="url(#ac-glow-bl)"/>
<rect width="{width}" height="{height}" rx="26" fill="url(#ac-dots)"/>
<g font-family="{FONT}">
<rect x="42" y="24" width="32" height="4" rx="2" fill="{TEAL}"/>
<text x="42" y="58" fill="{WHITE}" font-size="28" font-weight="700">GitHub achievements</text>
<text x="42" y="80" fill="{MUTED}" font-size="14">{html_lib.escape(subtitle)}</text>
{"".join(cards)}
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


def build(login: str) -> str:
    url = f"https://github.com/{login}?tab=achievements"
    print(f"Scraping {url}", file=sys.stderr)
    page = http_get(url, label="achievements page")
    assert isinstance(page, str)
    achievements = parse_achievements(page, login)
    print(f"Found {len(achievements)} achievements", file=sys.stderr)
    badges: dict[str, str] = {}
    for achievement in achievements:
        print(
            f"  {achievement.name}: {achievement.tier}"
            + (f" x{achievement.count}" if achievement.count > 1 else ""),
            file=sys.stderr,
        )
        badges[achievement.slug] = download_badge(achievement.image_url)
    return render(achievements, badges)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the GitHub achievements SVG card.")
    parser.add_argument("--username", help="GitHub login.")
    parser.add_argument("--output", default="github-achievements.svg")
    parser.add_argument(
        "--fail-soft",
        action="store_true",
        help="Keep the existing SVG when scraping fails (default for Actions).",
    )
    args = parser.parse_args(argv)
    login = resolve_username(args.username)
    output = Path(args.output)

    try:
        svg = build(login)
    except Exception as error:  # noqa: BLE001 - fail soft for Actions
        if args.fail_soft and output.exists() and output.stat().st_size > 0:
            print(
                f"warning: achievements scrape failed ({error}); keeping {output}",
                file=sys.stderr,
            )
            return 0
        raise SystemExit(f"achievements scrape failed: {error}") from error

    write_atomic(str(output), svg)
    print(f"Wrote {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
