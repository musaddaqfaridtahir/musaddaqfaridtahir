"""Generate theme-aware GitHub telemetry and contribution matrix SVGs."""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME", "musaddaqfaridtahir")
ROOT_DIR = Path(__file__).resolve().parents[2]
ASSETS_DIR = ROOT_DIR / "assets"

LANG_COLORS = {
    "TypeScript": "#3178c6",
    "JavaScript": "#f7df1e",
    "HTML": "#e34c26",
    "CSS": "#6366f1",
    "Python": "#3572a5",
    "PHP": "#777bb4",
    "Shell": "#10b981",
    "SQL": "#38bdf8",
    "Dockerfile": "#2496ed",
}

THEMES = {
    "dark": {
        "bg": "#040814",
        "bg2": "#081026",
        "card": "#0b1530",
        "tile": "#0f1d42",
        "border": "#1e3a8a",
        "text": "#f8fafc",
        "muted": "#94a3b8",
        "accent": "#38bdf8",
        "accent2": "#2563eb",
        "levels": ["#0f1d42", "#1e3a8a", "#2563eb", "#0ea5e9", "#38bdf8"],
        "spark_fill": "rgba(56, 189, 248, 0.16)",
    },
    "light": {
        "bg": "#ffffff",
        "bg2": "#f8fafc",
        "card": "#ffffff",
        "tile": "#f1f5f9",
        "border": "#cbd5e1",
        "text": "#0f172a",
        "muted": "#475569",
        "accent": "#2563eb",
        "accent2": "#0284c7",
        "levels": ["#e2e8f0", "#bfdbfe", "#60a5fa", "#2563eb", "#1d4ed8"],
        "spark_fill": "rgba(37, 99, 235, 0.12)",
    },
}


def http_get(url: str, headers: dict[str, str] | None = None) -> str:
    """Perform a GET request and return decoded UTF-8 body."""
    req_headers = {"User-Agent": "musaddaqfaridtahir-profile-bot"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_graphql(token: str, username: str) -> dict:
    """Fetch user stats, languages, and contribution calendar via GitHub GraphQL API."""
    query = """
    query($login: String!) {
      user(login: $login) {
        followers { totalCount }
        repositories(ownerAffiliations: OWNER, isFork: false, first: 100) {
          totalCount
          nodes {
            name
            stargazerCount
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node { name color }
              }
            }
          }
        }
        contributionsCollection {
          totalCommitContributions
          totalPullRequestContributions
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays {
                date
                contributionCount
                contributionLevel
              }
            }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"login": username}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "musaddaqfaridtahir-profile-bot",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "errors" in data:
        raise RuntimeError(f"GraphQL error: {data['errors']}")
    return data["data"]["user"]


def parse_level(level_str: str) -> int:
    """Convert GraphQL ContributionLevel enum to 0..4."""
    mapping = {
        "NONE": 0,
        "FIRST_QUARTILE": 1,
        "SECOND_QUARTILE": 2,
        "THIRD_QUARTILE": 3,
        "FOURTH_QUARTILE": 4,
    }
    return mapping.get(level_str, 0)


def fetch_via_public(username: str) -> dict:
    """Fallback data collector using GitHub REST API and public contribution HTML."""
    user = json.loads(http_get(f"https://api.github.com/users/{username}"))
    repos = json.loads(http_get(f"https://api.github.com/users/{username}/repos?per_page=100&sort=updated"))

    lang_bytes: dict[str, int] = defaultdict(int)
    for repo in repos:
        if repo.get("fork"):
            continue
        lang_url = repo.get("languages_url")
        if not lang_url:
            continue
        try:
            repo_langs = json.loads(http_get(lang_url))
            for name, size in repo_langs.items():
                lang_bytes[name] += int(size)
        except urllib.error.URLError:
            if repo.get("language"):
                lang_bytes[repo["language"]] += max(int(repo.get("size", 1)) * 1024, 1)

    contrib_html = http_get(f"https://github.com/users/{username}/contributions")
    total_match = re.search(r"([\d,]+)\s+contributions\s+in the last year", contrib_html)
    total_contributions = int(total_match.group(1).replace(",", "")) if total_match else 0

    raw_days = re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="(\d+)"', contrib_html)
    raw_days.sort(key=lambda item: item[0])

    weeks: list[list[dict]] = []
    current_week: list[dict] = []
    for date_str, level_str in raw_days:
        weekday = dt.date.fromisoformat(date_str).weekday()  # Mon=0 .. Sun=6
        # GitHub grid starts on Sunday (weekday 6 -> index 0)
        if weekday == 6 and current_week:
            weeks.append(current_week)
            current_week = []
        level_num = int(level_str)
        current_week.append({"date": date_str, "level": level_num, "count": level_num})
    if current_week:
        weeks.append(current_week)

    active_days = sum(1 for _, lvl in raw_days if int(lvl) > 0)
    return {
        "public_repos": int(user.get("public_repos", len(repos))),
        "total_contributions": total_contributions,
        "active_days": active_days,
        "total_stars": sum(int(r.get("stargazers_count", 0)) for r in repos),
        "languages": sorted(lang_bytes.items(), key=lambda x: -x[1]),
        "weeks": weeks[-53:],
    }


def collect_metrics(username: str) -> dict:
    """Collect normalized metrics via GraphQL when GITHUB_TOKEN is available, else public REST."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        return fetch_via_public(username)

    user = fetch_graphql(token, username)
    lang_bytes: dict[str, int] = defaultdict(int)
    for node in user["repositories"]["nodes"]:
        for edge in node["languages"]["edges"]:
            lang_bytes[edge["node"]["name"]] += int(edge["size"])

    weeks: list[list[dict]] = []
    active_days = 0
    for w in user["contributionsCollection"]["contributionCalendar"]["weeks"]:
        days = []
        for d in w["contributionDays"]:
            count = int(d["contributionCount"])
            if count > 0:
                active_days += 1
            days.append(
                {
                    "date": d["date"],
                    "level": parse_level(d["contributionLevel"]),
                    "count": count,
                }
            )
        weeks.append(days)

    return {
        "public_repos": int(user["repositories"]["totalCount"]),
        "total_contributions": int(user["contributionsCollection"]["contributionCalendar"]["totalContributions"]),
        "active_days": active_days,
        "total_stars": sum(int(n["stargazerCount"]) for n in user["repositories"]["nodes"]),
        "languages": sorted(lang_bytes.items(), key=lambda x: -x[1]),
        "weeks": weeks[-53:],
    }


def render_telemetry_svg(metrics: dict, mode: str) -> str:
    """Render the telemetry + language distribution card SVG."""
    t = THEMES[mode]
    raw_langs = metrics["languages"]
    raw_total = sum(sz for _, sz in raw_langs) or 1
    langs = [(name, sz) for name, sz in raw_langs if (sz / raw_total) * 100 >= 0.1] or raw_langs[:1]
    total_bytes = sum(sz for _, sz in langs) or 1
    top_langs = langs[:5]
    other_bytes = sum(sz for _, sz in langs[5:])
    if other_bytes > 0 and (other_bytes / total_bytes) * 100 >= 0.1:
        top_langs.append(("Other", other_bytes))

    primary_lang = top_langs[0][0] if top_langs else "TypeScript"
    stats = [
        ("Public Repos", str(metrics["public_repos"]), "Active Codebases"),
        ("Contributions (1Y)", str(metrics["total_contributions"]), f"{metrics['active_days']} Active Days"),
        ("Production Apps", "5+ Live", "Vercel & Linux VPS"),
        ("Primary Stack", primary_lang, "Full-Stack Type-Safe"),
    ]

    tiles_svg = []
    coords = [(44, 64), (238, 64), (44, 138), (238, 138)]
    for (x, y), (label, val, sub) in zip(coords, stats):
        tiles_svg.append(
            f'<rect x="{x}" y="{y}" width="182" height="64" rx="10" fill="{t["tile"]}" stroke="{t["border"]}" stroke-width="0.9"/>'
            f'<text x="{x + 14}" y="{y + 18}" class="mono" font-size="10" fill="{t["muted"]}">{html.escape(label)}</text>'
            f'<text x="{x + 14}" y="{y + 39}" class="sans" font-size="17" font-weight="800" fill="{t["text"]}">{html.escape(val)}</text>'
            f'<text x="{x + 14}" y="{y + 55}" class="mono" font-size="9.5" fill="{t["accent"]}">{html.escape(sub)}</text>'
        )

    bar_x, bar_y, bar_w, bar_h = 480, 74, 376, 12
    bar_segments = []
    cur_x = float(bar_x)
    for idx, (name, sz) in enumerate(top_langs):
        seg_w = (sz / total_bytes) * bar_w
        if idx == len(top_langs) - 1:
            seg_w = (bar_x + bar_w) - cur_x
        color = LANG_COLORS.get(name, "#64748b")
        bar_segments.append(f'<rect x="{cur_x:.2f}" y="{bar_y}" width="{max(seg_w, 1.5):.2f}" height="{bar_h}" fill="{color}"/>')
        cur_x += seg_w

    legend_svg = []
    for idx, (name, sz) in enumerate(top_langs):
        col = idx % 2
        row = idx // 2
        lx = 480 + col * 192
        ly = 114 + row * 28
        pct = (sz / total_bytes) * 100
        color = LANG_COLORS.get(name, "#64748b")
        legend_svg.append(
            f'<circle cx="{lx + 5}" cy="{ly - 4}" r="4.5" fill="{color}"/>'
            f'<text x="{lx + 16}" y="{ly}" class="sans" font-size="12" font-weight="600" fill="{t["text"]}">{html.escape(name)}</text>'
            f'<text x="{lx + 172}" y="{ly}" text-anchor="end" class="mono" font-size="11.5" fill="{t["muted"]}">{pct:.1f}%</text>'
        )

    updated = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d UTC")
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="900" height="240" viewBox="0 0 900 240" role="img" aria-label="GitHub Telemetry and Language Distribution">
  <defs>
    <linearGradient id="tBg_{mode}" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{t['bg']}"/>
      <stop offset="100%" stop-color="{t['bg2']}"/>
    </linearGradient>
    <clipPath id="barClip_{mode}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="6"/>
    </clipPath>
    <style>
      .sans {{ font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif; }}
      .mono {{ font-family: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', Consolas, monospace; }}
    </style>
  </defs>
  <rect x="2" y="2" width="896" height="236" rx="18" fill="url(#tBg_{mode})" stroke="{t['border']}" stroke-width="1.2"/>

  <rect x="24" y="22" width="416" height="196" rx="14" fill="{t['card']}" stroke="{t['border']}" stroke-width="1"/>
  <text x="44" y="49" class="mono" font-size="11.5" font-weight="700" fill="{t['accent']}" letter-spacing="0.8">ENGINEERING TELEMETRY</text>
  {''.join(tiles_svg)}

  <rect x="460" y="22" width="416" height="196" rx="14" fill="{t['card']}" stroke="{t['border']}" stroke-width="1"/>
  <text x="480" y="49" class="mono" font-size="11.5" font-weight="700" fill="{t['accent']}" letter-spacing="0.8">CODEBASE LANGUAGES (BY BYTES)</text>
  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="6" fill="{t['tile']}"/>
  <g clip-path="url(#barClip_{mode})">
    {''.join(bar_segments)}
  </g>
  {''.join(legend_svg)}
  <text x="480" y="202" class="mono" font-size="10" fill="{t['muted']}">Auto-synced via GitHub Actions · {updated}</text>
</svg>
'''


def render_activity_svg(metrics: dict, mode: str) -> str:
    """Render the 52-week contribution heatmap + weekly momentum curve SVG."""
    t = THEMES[mode]
    weeks = metrics["weeks"]
    cells_svg = []
    weekly_totals = []

    start_x, start_y = 46, 68
    step_x, step_y = 15.2, 14.2
    for w_idx, days in enumerate(weeks):
        w_sum = 0
        for d in days:
            date_obj = dt.date.fromisoformat(d["date"])
            # Sunday = 0, Monday = 1 .. Saturday = 6
            row_idx = (date_obj.weekday() + 1) % 7
            lvl = max(0, min(4, int(d["level"])))
            w_sum += max(int(d.get("count", 0)), lvl)
            cx = start_x + w_idx * step_x
            cy = start_y + row_idx * step_y
            cells_svg.append(
                f'<rect x="{cx:.1f}" y="{cy:.1f}" width="11.5" height="11.5" rx="2.5" fill="{t["levels"][lvl]}"/>'
            )
        weekly_totals.append(w_sum)

    # Sparkline across bottom (x=130..854, y=188..216)
    n_pts = max(len(weekly_totals), 2)
    max_w = max(weekly_totals) if weekly_totals and max(weekly_totals) > 0 else 1
    sx0, sx1 = 132.0, 854.0
    sy_top, sy_bot = 188.0, 215.0
    pts = []
    for idx, val in enumerate(weekly_totals):
        px = sx0 + (idx / (n_pts - 1)) * (sx1 - sx0)
        py = sy_bot - (val / max_w) * (sy_bot - sy_top)
        pts.append((px, py))

    if pts:
        line_points = " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)
        area_points = f"{sx0:.1f},{sy_bot:.1f} {line_points} {sx1:.1f},{sy_bot:.1f}"
    else:
        line_points = f"{sx0},{sy_bot} {sx1},{sy_bot}"
        area_points = line_points

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="900" height="238" viewBox="0 0 900 238" role="img" aria-label="52-Week Contribution Heatmap and Momentum">
  <defs>
    <linearGradient id="aBg_{mode}" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{t['bg']}"/>
      <stop offset="100%" stop-color="{t['bg2']}"/>
    </linearGradient>
    <style>
      .sans {{ font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif; }}
      .mono {{ font-family: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', Consolas, monospace; }}
    </style>
  </defs>
  <rect x="2" y="2" width="896" height="234" rx="18" fill="url(#aBg_{mode})" stroke="{t['border']}" stroke-width="1.2"/>

  <text x="32" y="38" class="mono" font-size="11.5" font-weight="700" fill="{t['accent']}" letter-spacing="0.8">52-WEEK CONTRIBUTION MATRIX</text>
  <rect x="646" y="20" width="222" height="26" rx="13" fill="{t['tile']}" stroke="{t['border']}" stroke-width="0.9"/>
  <text x="757" y="37" text-anchor="middle" class="mono" font-size="11" font-weight="600" fill="{t['text']}">{metrics['total_contributions']} contributions (1Y)</text>

  <rect x="32" y="56" width="836" height="120" rx="12" fill="{t['card']}" stroke="{t['border']}" stroke-width="1"/>
  {''.join(cells_svg)}

  <text x="32" y="206" class="mono" font-size="10.5" font-weight="700" fill="{t['muted']}">MOMENTUM</text>
  <polygon points="{area_points}" fill="{t['spark_fill']}"/>
  <polyline points="{line_points}" fill="none" stroke="{t['accent']}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
'''


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    metrics = collect_metrics(USERNAME)
    for mode in ("dark", "light"):
        (ASSETS_DIR / f"telemetry-{mode}.svg").write_text(render_telemetry_svg(metrics, mode), encoding="utf-8")
        (ASSETS_DIR / f"activity-{mode}.svg").write_text(render_activity_svg(metrics, mode), encoding="utf-8")
    print(f"Generated SVGs for {USERNAME}: {metrics['public_repos']} repos, {metrics['total_contributions']} contributions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
