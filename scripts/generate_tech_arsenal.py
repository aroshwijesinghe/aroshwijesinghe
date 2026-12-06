#!/usr/bin/env python3
"""Generate the Tech arsenal SVG for the profile README.

Layout (intentionally not the six-panel neural HUD):
  - One 1000px-wide navy card, same family as github-stats.svg
  - Header with title + subtitle
  - Four stacked section bands in README order
  - Each band is a labeled chip row (wrapping) with a small inline mark

Every item is taken from the README Tech arsenal tables, including Prolog.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

WIDTH = 1000
MARGIN = 24
GAP = 14
BAND_PAD_X = 18
BAND_PAD_TOP = 44
BAND_PAD_BOTTOM = 18
CHIP_H = 44
CHIP_GAP_X = 10
CHIP_GAP_Y = 10
CHIP_PAD_X = 14
ICON = 18
ICON_GAP = 8

NAVY = "#131530"
TEAL = "#67E8D3"
PINK = "#FF8BBE"
GOLD = "#FFD499"
WHITE = "#FFFFFF"
MUTED = "#AAB4C0"
INK = "#F5F7FB"
TILE_STROKE = "#313862"
CHIP_FILL = "#1A1E38"
CHIP_STROKE = "#3A4268"

FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, Arimo, 'Liberation Sans', sans-serif"
ACCENTS = (TEAL, PINK, GOLD)

# Verified against README.md Tech arsenal tables (including Prolog).
SECTIONS: list[dict] = [
    {
        "title": "Languages",
        "items": [
            "C",
            "C++",
            "Java",
            "Python",
            "JavaScript",
            "PHP",
            "R",
            "Dart",
            "MySQL",
            "Prolog",
        ],
    },
    {
        "title": "AI & ML",
        "items": ["TensorFlow", "Scikit-Learn", "Pandas", "Numpy"],
    },
    {
        "title": "Frameworks & technologies",
        "items": [
            "React",
            "Next.js",
            "Node.js",
            "MongoDB",
            "Docker",
            "HTML5",
            "CSS3",
            "FastAPI",
            "Arduino",
        ],
    },
    {
        "title": "Tools & environment",
        "items": [
            "Visual Studio",
            "VS Code",
            "PowerShell",
            "Ubuntu",
            "Postman",
            "Git",
            "GitHub",
            "PyCharm",
            "Claude AI",
            "Cursor",
        ],
    },
]

EXPECTED = {
    "Languages": [
        "C",
        "C++",
        "Java",
        "Python",
        "JavaScript",
        "PHP",
        "R",
        "Dart",
        "MySQL",
        "Prolog",
    ],
    "AI & ML": ["TensorFlow", "Scikit-Learn", "Pandas", "Numpy"],
    "Frameworks & technologies": [
        "React",
        "Next.js",
        "Node.js",
        "MongoDB",
        "Docker",
        "HTML5",
        "CSS3",
        "FastAPI",
        "Arduino",
    ],
    "Tools & environment": [
        "Visual Studio",
        "VS Code",
        "PowerShell",
        "Ubuntu",
        "Postman",
        "Git",
        "GitHub",
        "PyCharm",
        "Claude AI",
        "Cursor",
    ],
}


def esc(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def estimate_width(text: str, size: float = 13) -> float:
    width = 0.0
    for char in text:
        if char in "ilI.'":
            width += 0.28
        elif char in "mwMW@%":
            width += 0.82
        elif char.isupper():
            width += 0.66
        elif char.isdigit() or char in "+#":
            width += 0.58
        else:
            width += 0.52
    return width * size


def chip_width(label: str) -> float:
    return CHIP_PAD_X * 2 + ICON + ICON_GAP + estimate_width(label, 13)


def layout_chips(items: list[str], inner_width: float) -> list[list[tuple[str, float]]]:
    rows: list[list[tuple[str, float]]] = []
    current: list[tuple[str, float]] = []
    used = 0.0
    for name in items:
        width = chip_width(name)
        needed = width if not current else width + CHIP_GAP_X
        if current and used + needed > inner_width + 0.01:
            rows.append(current)
            current = [(name, width)]
            used = width
        else:
            current.append((name, width))
            used += needed
    if current:
        rows.append(current)
    return rows


def band_height(items: list[str], inner_width: float) -> float:
    rows = layout_chips(items, inner_width)
    return BAND_PAD_TOP + len(rows) * CHIP_H + (len(rows) - 1) * CHIP_GAP_Y + BAND_PAD_BOTTOM


def icon_mark(name: str, x: float, y: float, color: str) -> str:
    """Simple geometric marks that read at chip size. No external assets."""
    cx, cy, s = x + ICON / 2, y + ICON / 2, ICON
    key = name.lower()
    line = (
        f'fill="none" stroke="{color}" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round"'
    )

    if key in {"c", "c++", "java", "php", "r", "javascript"}:
        label = {"c": "C", "c++": "C+", "java": "J", "php": "P", "r": "R", "javascript": "JS"}[key]
        size = 9 if len(label) == 1 else 7.5
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{s/2 - 1:.1f}" {line}/>'
            f'<text x="{cx:.1f}" y="{cy + 3.2:.1f}" text-anchor="middle" fill="{color}" '
            f'font-size="{size}" font-weight="700" font-family="{FONT}">{esc(label)}</text>'
        )
    if key == "python":
        return (
            f'<path d="M{cx-5:.1f},{cy+1:.1f} v-3.5 q0-4 4-4 h4 q4 0 4 4 v3.5 '
            f'h-3.2 v-2.4 q0-1.4-1.4-1.4 h-2.8 q-1.4 0-1.4 1.4 z" fill="{color}" opacity="0.9"/>'
            f'<path d="M{cx+5:.1f},{cy-1:.1f} v3.5 q0 4-4 4 h-4 q-4 0-4-4 v-3.5 '
            f'h3.2 v2.4 q0 1.4 1.4 1.4 h2.8 q1.4 0 1.4-1.4 z" fill="{color}" opacity="0.55"/>'
        )
    if key == "dart":
        return (
            f'<path d="M{cx-6:.1f},{cy:.1f} l6-6 6 6-6 6 z" fill="{color}" fill-opacity="0.18" '
            f'stroke="{color}" stroke-width="1.6" stroke-linejoin="round"/>'
        )
    if key == "mysql":
        return (
            f'<ellipse cx="{cx:.1f}" cy="{cy-3:.1f}" rx="6" ry="2.4" {line}/>'
            f'<path d="M{cx-6:.1f},{cy-3:.1f} v6 q0 2.4 6 2.4 q6 0 6-2.4 v-6" {line}/>'
        )
    if key == "prolog":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6.5" {line}/>'
            f'<path d="M{cx-3:.1f},{cy+1:.1f} h6 M{cx:.1f},{cy-3.5:.1f} v7" {line}/>'
        )
    if key == "tensorflow":
        return f'<path d="M{cx:.1f},{cy-7:.1f} v14 M{cx:.1f},{cy-2:.1f} l-5 4 M{cx:.1f},{cy-2:.1f} l5 4" {line}/>'
    if key == "scikit-learn":
        return (
            f'<circle cx="{cx-3.5:.1f}" cy="{cy-2:.1f}" r="2.2" fill="{color}"/>'
            f'<circle cx="{cx+3.5:.1f}" cy="{cy-3:.1f}" r="2.2" fill="{color}" opacity="0.7"/>'
            f'<circle cx="{cx:.1f}" cy="{cy+4:.1f}" r="2.2" fill="{color}" opacity="0.45"/>'
            f'<path d="M{cx-3.5:.1f},{cy-2:.1f} L{cx+3.5:.1f},{cy-3:.1f} L{cx:.1f},{cy+4:.1f} Z" {line}/>'
        )
    if key == "pandas":
        return (
            f'<rect x="{cx-6:.1f}" y="{cy-6:.1f}" width="4.5" height="12" rx="1.2" fill="{color}" opacity="0.85"/>'
            f'<rect x="{cx+1.5:.1f}" y="{cy-6:.1f}" width="4.5" height="12" rx="1.2" fill="{color}" opacity="0.45"/>'
        )
    if key == "numpy":
        return f'<path d="M{cx-6:.1f},{cy+6:.1f} V{cy-6:.1f} L{cx+6:.1f},{cy+6:.1f} V{cy-6:.1f}" {line}/>'
    if key == "react":
        return (
            f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="7.5" ry="3.2" {line} transform="rotate(0 {cx:.1f} {cy:.1f})"/>'
            f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="7.5" ry="3.2" {line} transform="rotate(60 {cx:.1f} {cy:.1f})"/>'
            f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="7.5" ry="3.2" {line} transform="rotate(120 {cx:.1f} {cy:.1f})"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="1.6" fill="{color}"/>'
        )
    if key == "next.js":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" {line}/>'
            f'<path d="M{cx-2.5:.1f},{cy+4:.1f} V{cy-4:.1f} L{cx+3.5:.1f},{cy+4:.1f} V{cy-4:.1f}" {line}/>'
        )
    if key == "node.js":
        return f'<path d="M{cx:.1f},{cy-7:.1f} l6.2 3.5 v7 L{cx:.1f},{cy+7:.1f} l-6.2-3.5 v-7 z" {line}/>'
    if key == "mongodb":
        return f'<path d="M{cx:.1f},{cy-7:.1f} c4 3 5 7 0 14 c-5-7-4-11 0-14 z" fill="{color}" opacity="0.85"/>'
    if key == "docker":
        return (
            f'<path d="M{cx-7:.1f},{cy+1:.1f} h14 q2 0 2 3 h-18 q0-3 2-3 z" fill="{color}" opacity="0.8"/>'
            f'<rect x="{cx-5:.1f}" y="{cy-5:.1f}" width="3.2" height="3.2" fill="{color}"/>'
            f'<rect x="{cx-1:.1f}" y="{cy-5:.1f}" width="3.2" height="3.2" fill="{color}" opacity="0.7"/>'
            f'<rect x="{cx+3:.1f}" y="{cy-5:.1f}" width="3.2" height="3.2" fill="{color}" opacity="0.45"/>'
        )
    if key == "html5":
        return f'<path d="M{cx-6:.1f},{cy-7:.1f} h12 l-1.2 14 L{cx:.1f},{cy+7:.1f} l-4.8-2.2 z" {line}/>'
    if key == "css3":
        return f'<path d="M{cx-6:.1f},{cy-7:.1f} h12 l-1.2 14 L{cx:.1f},{cy+7:.1f} l-4.8-2.2 z" {line}/>'
    if key == "fastapi":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" {line}/>'
            f'<path d="M{cx-1:.1f},{cy-4:.1f} l4 4-4 4" {line}/>'
        )
    if key == "arduino":
        return (
            f'<rect x="{cx-8:.1f}" y="{cy-4:.1f}" width="16" height="8" rx="4" {line}/>'
            f'<circle cx="{cx-3:.1f}" cy="{cy:.1f}" r="1.4" fill="{color}"/>'
            f'<circle cx="{cx+3:.1f}" cy="{cy:.1f}" r="1.4" fill="{color}" opacity="0.6"/>'
        )
    if key in {"visual studio", "vs code", "pycharm"}:
        return (
            f'<path d="M{cx-6:.1f},{cy-6:.1f} L{cx+6:.1f},{cy:.1f} L{cx-6:.1f},{cy+6:.1f} Z" '
            f'fill="{color}" fill-opacity="0.2" stroke="{color}" stroke-width="1.6" stroke-linejoin="round"/>'
        )
    if key == "powershell":
        return (
            f'<rect x="{cx-7:.1f}" y="{cy-5.5:.1f}" width="14" height="11" rx="2" {line}/>'
            f'<path d="M{cx-3:.1f},{cy-2:.1f} l3 2.5-3 2.5 M{cx+1:.1f},{cy+3:.1f} h3.5" {line}/>'
        )
    if key == "ubuntu":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6.5" {line}/>'
            f'<circle cx="{cx:.1f}" cy="{cy-4:.1f}" r="1.5" fill="{color}"/>'
            f'<circle cx="{cx-3.6:.1f}" cy="{cy+2.4:.1f}" r="1.5" fill="{color}" opacity="0.7"/>'
            f'<circle cx="{cx+3.6:.1f}" cy="{cy+2.4:.1f}" r="1.5" fill="{color}" opacity="0.45"/>'
        )
    if key == "postman":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" {line}/>'
            f'<path d="M{cx-2:.1f},{cy+1:.1f} L{cx+5:.1f},{cy-4:.1f} L{cx+1:.1f},{cy+4:.1f} Z" fill="{color}"/>'
        )
    if key == "git":
        return (
            f'<path d="M{cx-6:.1f},{cy:.1f} l6-6 6 6-6 6 z" {line}/>'
            f'<circle cx="{cx-2:.1f}" cy="{cy+1:.1f}" r="1.4" fill="{color}"/>'
            f'<circle cx="{cx+2.5:.1f}" cy="{cy-2:.1f}" r="1.4" fill="{color}"/>'
        )
    if key == "github":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{color}" opacity="0.9"/>'
            f'<path d="M{cx-3:.1f},{cy+5:.1f} v-2 q0-2 2-2 h2 q2 0 2 2 v2" fill="{NAVY}"/>'
        )
    if key == "claude ai":
        return (
            f'<path d="M{cx:.1f},{cy-7:.1f} l6.5 12 h-13 z" fill="{color}" fill-opacity="0.2" '
            f'stroke="{color}" stroke-width="1.6" stroke-linejoin="round"/>'
        )
    if key == "cursor":
        return f'<path d="M{cx-5:.1f},{cy-6:.1f} L{cx+6:.1f},{cy:.1f} L{cx-5:.1f},{cy+6:.1f} L{cx-2:.1f},{cy:.1f} Z" fill="{color}"/>'
    return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6.5" {line}/>'


def text(
    x: float,
    y: float,
    value: str,
    size: float,
    fill: str,
    *,
    weight: int = 400,
    anchor: str = "start",
    spacing: str | None = None,
) -> str:
    attrs = [
        f'x="{x:.1f}"',
        f'y="{y:.1f}"',
        f'fill="{fill}"',
        f'font-size="{size:g}"',
        f'font-weight="{weight}"',
    ]
    if anchor != "start":
        attrs.append(f'text-anchor="{anchor}"')
    if spacing:
        attrs.append(f'letter-spacing="{spacing}"')
    return f"<text {' '.join(attrs)}>{esc(value)}</text>"


def render_chip(x: float, y: float, label: str, width: float, color: str, delay: float) -> list[str]:
    return [
        f'<g class="chip" style="animation-delay:{delay:.2f}s">',
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{CHIP_H}" rx="12" '
        f'fill="{CHIP_FILL}" stroke="{CHIP_STROKE}"/>',
        f'<rect x="{x:.1f}" y="{y:.1f}" width="3" height="{CHIP_H}" rx="1.5" fill="{color}" opacity="0.95"/>',
        icon_mark(label, x + CHIP_PAD_X, y + (CHIP_H - ICON) / 2, color),
        text(x + CHIP_PAD_X + ICON + ICON_GAP, y + 28, label, 13, INK, weight=600),
        "</g>",
    ]


def render_band(
    x: float,
    y: float,
    width: float,
    section: dict,
    accent: str,
) -> tuple[list[str], float]:
    inner = width - BAND_PAD_X * 2
    rows = layout_chips(section["items"], inner)
    height = (
        BAND_PAD_TOP
        + len(rows) * CHIP_H
        + max(0, len(rows) - 1) * CHIP_GAP_Y
        + BAND_PAD_BOTTOM
    )
    parts = [
        "<g>",
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height:.1f}" rx="16" '
        f'fill="url(#arsenal-tile)" stroke="{TILE_STROKE}"/>',
        f'<rect x="{x + 16:.1f}" y="{y + 16:.1f}" width="28" height="4" rx="2" fill="{accent}"/>',
        text(x + 52, y + 28, section["title"], 15, WHITE, weight=700),
        text(
            x + width - 18,
            y + 28,
            f"{len(section['items'])}",
            12,
            MUTED,
            anchor="end",
        ),
    ]
    cursor_y = y + BAND_PAD_TOP
    item_index = 0
    for row in rows:
        row_width = sum(w for _, w in row) + CHIP_GAP_X * (len(row) - 1)
        cursor_x = x + BAND_PAD_X + max(0.0, (inner - row_width) / 2)
        for label, chip_w in row:
            color = ACCENTS[item_index % len(ACCENTS)]
            parts.extend(render_chip(cursor_x, cursor_y, label, chip_w, color, 0.04 * item_index))
            cursor_x += chip_w + CHIP_GAP_X
            item_index += 1
        cursor_y += CHIP_H + CHIP_GAP_Y
    parts.append("</g>")
    return parts, height


def verify_inventory() -> None:
    for title, expected in EXPECTED.items():
        section = next((item for item in SECTIONS if item["title"] == title), None)
        if section is None:
            raise SystemExit(f"missing section {title!r}")
        if section["items"] != expected:
            raise SystemExit(
                f"section {title!r} mismatch.\n"
                f"expected: {expected}\n"
                f"actual:   {section['items']}"
            )
    flat = [name for section in SECTIONS for name in section["items"]]
    if len(flat) != len(set(flat)):
        raise SystemExit("duplicate tech names in inventory")
    if "Prolog" not in flat:
        raise SystemExit("Prolog is in the README and must be included")


def build() -> str:
    verify_inventory()
    inner_width = WIDTH - MARGIN * 2
    header_h = 86
    y = header_h
    band_heights: list[float] = []
    for section in SECTIONS:
        band_heights.append(band_height(section["items"], inner_width - BAND_PAD_X * 2))
    height = y + sum(band_heights) + GAP * (len(SECTIONS) - 1) + MARGIN

    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!-- Generated by scripts/generate_tech_arsenal.py. Inventory mirrors README Tech arsenal. -->",
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height:.0f}" '
            f'viewBox="0 0 {WIDTH} {height:.0f}" role="img" '
            'aria-labelledby="arsenal-title arsenal-desc">'
        ),
        '<title id="arsenal-title">Tech arsenal — Arosh Wijesinghe</title>',
        (
            '<desc id="arsenal-desc">Languages, AI and ML, frameworks and technologies, '
            "and tools and environment from the profile README.</desc>"
        ),
        "<defs>",
        '<linearGradient id="arsenal-tile" x1="0" y1="0" x2="0" y2="1">',
        '<stop offset="0" stop-color="#22274C"/><stop offset="1" stop-color="#171A34"/>',
        "</linearGradient>",
        f'<radialGradient id="arsenal-glow-tr" cx="0.92" cy="0" r="0.55">',
        f'<stop offset="0" stop-color="{TEAL}" stop-opacity="0.14"/>',
        f'<stop offset="1" stop-color="{TEAL}" stop-opacity="0"/>',
        "</radialGradient>",
        f'<radialGradient id="arsenal-glow-bl" cx="0.05" cy="1" r="0.5">',
        f'<stop offset="0" stop-color="{PINK}" stop-opacity="0.10"/>',
        f'<stop offset="1" stop-color="{PINK}" stop-opacity="0"/>',
        "</radialGradient>",
        '<pattern id="arsenal-dots" width="22" height="22" patternUnits="userSpaceOnUse">',
        f'<circle cx="1.2" cy="1.2" r="0.7" fill="{MUTED}" fill-opacity="0.22"/>',
        "</pattern>",
        "</defs>",
        "<style>",
        f"text{{font-family:{FONT}}}",
        ".chip{animation:chipglow 3.6s ease-in-out infinite}",
        "@keyframes chipglow{0%,100%{opacity:1}50%{opacity:0.88}}",
        "@media (prefers-reduced-motion: reduce){.chip{animation:none}}",
        "</style>",
        f'<rect width="{WIDTH}" height="{height:.0f}" rx="26" fill="{NAVY}"/>',
        f'<rect width="{WIDTH}" height="{height:.0f}" rx="26" fill="url(#arsenal-glow-tr)"/>',
        f'<rect width="{WIDTH}" height="{height:.0f}" rx="26" fill="url(#arsenal-glow-bl)"/>',
        f'<rect width="{WIDTH}" height="{height:.0f}" rx="26" fill="url(#arsenal-dots)"/>',
        f'<rect x="42" y="24" width="32" height="4" rx="2" fill="{TEAL}"/>',
        text(42, 58, "Tech arsenal", 28, WHITE, weight=700),
        text(42, 78, "Languages · AI / ML · Frameworks · Tools", 13, MUTED),
    ]

    cursor = float(header_h)
    for index, section in enumerate(SECTIONS):
        accent = ACCENTS[index % len(ACCENTS)]
        band_parts, band_h = render_band(MARGIN, cursor, inner_width, section, accent)
        parts.extend(band_parts)
        cursor += band_h + GAP

    parts.append(
        f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1:.0f}" rx="26" '
        f'fill="none" stroke="#343B66"/>'
    )
    parts.append("</svg>")
    parts.append("")
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate tech-arsenal.svg")
    parser.add_argument("--output", default="tech-arsenal.svg")
    parser.add_argument("--check", action="store_true", help="Verify inventory only")
    args = parser.parse_args(argv)
    if args.check:
        verify_inventory()
        total = sum(len(section["items"]) for section in SECTIONS)
        print(f"inventory ok: {len(SECTIONS)} sections, {total} items")
        return 0
    svg = build()
    path = Path(args.output)
    path.write_text(svg, encoding="utf-8")
    print(f"wrote {path} ({path.stat().st_size} bytes, height from viewBox)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
