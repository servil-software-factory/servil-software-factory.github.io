#!/usr/bin/env python3
"""Generate https://servil-software-factory.github.io/ index of GitHub Pages subdirs."""

from __future__ import annotations

import datetime
import html
import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = ROOT / "site"
ORG = "servil-software-factory"
SELF_REPO = f"{ORG}.github.io"

# Optional curated labels/extras for known sites (new Pages repos appear automatically!)
CURATED: dict[str, dict[str, str]] = {
    "symmetric-cryptography-survey": {
        "title": "Symmetric Cryptography Survey",
        "kind": "Interactive Survey & PDF",
        "extra_label": "Download PDF",
        "extra_href": "/symmetric-cryptography-survey/symmetric-cryptography-survey.pdf",
    },
    "BLAKE3": {
        "title": "BLAKE3-Servil API Docs",
        "kind": "Rustdoc",
    },
    "bench-hashes": {
        "title": "BLAKE3-Servil Performance Maps",
        "kind": "Benchmarks",
    },
}

# Clean redirects for renamed GitHub Pages paths
REDIRECTS: list[tuple[str, str, str]] = [
    (
        "hash-function-survey/index.html",
        "https://servil-software-factory.github.io/symmetric-cryptography-survey/",
        "Symmetric Cryptography Survey",
    ),
    (
        "hash-function-survey/history-of-hash-function-attacks.pdf",
        "https://servil-software-factory.github.io/symmetric-cryptography-survey/symmetric-cryptography-survey.pdf",
        "Symmetric Cryptography Survey (PDF)",
    ),
]


def fetch_pages_repos() -> list[dict[str, str]]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "servil-software-factory-pages-index/1.0",
    }
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    url = f"https://api.github.com/orgs/{ORG}/repos?type=public&per_page=100&sort=updated"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        repos = json.loads(resp.read().decode("utf-8"))

    sites: list[dict[str, str]] = []
    for r in repos:
        name = r.get("name", "")
        if r.get("private") or r.get("archived") or name == SELF_REPO:
            continue
        if not r.get("has_pages"):
            continue
        meta = CURATED.get(name, {})
        sites.append({
            "name": name,
            "title": meta.get("title", name),
            "kind": meta.get("kind", "GitHub Pages"),
            "description": (r.get("description") or "").strip(),
            "pages_url": f"https://{ORG}.github.io/{name}/",
            "repo_url": r.get("html_url", f"https://github.com/{ORG}/{name}"),
            "updated": (r.get("pushed_at") or "")[:10],
            "extra_label": meta.get("extra_label", ""),
            "extra_href": meta.get("extra_href", ""),
        })

    # Stable, pleasant sort: curated order first, then alphabetical
    order = {k: i for i, k in enumerate(CURATED)}
    sites.sort(key=lambda s: (order.get(s["name"], 999), s["name"].lower()))
    sites.append({
        "name": "codebase-lens",
        "title": "SSF Codebase Lens",
        "kind": "Observability",
        "description": "Human-only codebase size, category, language, file-size distribution, and git history view across public SSF repositories (no CI gates or ratchets).",
        "pages_url": f"https://{ORG}.github.io/codebase-lens/",
        "repo_url": f"https://github.com/{ORG}/{SELF_REPO}",
        "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        "extra_label": "",
        "extra_href": "",
    })
    return sites


def render_html(sites: list[dict[str, str]]) -> str:
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cards = []
    for s in sites:
        extra = ""
        if s["extra_label"] and s["extra_href"]:
            extra = (
                f' <a class="link-sub" href="{html.escape(s["extra_href"], quote=True)}">'
                f'{html.escape(s["extra_label"])}</a>'
            )
        cards.append(
            f"""      <li class="site-card">
        <div class="card-head">
          <a class="site-title" href="{html.escape(s["pages_url"], quote=True)}">{html.escape(s["title"])}</a>
          <span class="site-kind">{html.escape(s["kind"])}</span>
        </div>
        <div class="site-path"><code>/{html.escape(s["name"])}/</code></div>
        <p class="site-desc">{html.escape(s["description"])}</p>
        <div class="card-links">
          <a class="link-primary" href="{html.escape(s["pages_url"], quote=True)}">Open site →</a>{extra}
          <a class="link-sub" href="{html.escape(s["repo_url"], quote=True)}">Repository</a>
          <span class="updated">Updated {html.escape(s["updated"])}</span>
        </div>
      </li>"""
        )

    cards_html = "\n".join(cards)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Servil Software Factory — GitHub Pages Index</title>
  <style>
    :root {{
      --bg: #fafaf8;
      --surface: #ffffff;
      --ink: #1c1917;
      --muted: #57534e;
      --border: #e5e5e0;
      --accent: #3b3b8f;
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      line-height: 1.6;
      padding: 2.25rem 1.1rem 4rem;
    }}
    main {{ max-width: 780px; margin: 0 auto; }}
    header {{ margin-bottom: 1.75rem; border-bottom: 1px solid var(--border); padding-bottom: 1.1rem; }}
    .kicker {{
      font-size: 0.74rem;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--accent);
      margin: 0 0 0.35rem;
    }}
    h1 {{
      font-family: Georgia, "Times New Roman", serif;
      font-size: clamp(1.6rem, 4vw, 2.15rem);
      line-height: 1.2;
      margin: 0 0 0.5rem;
    }}
    .lead {{ margin: 0; color: var(--muted); font-size: 0.96rem; }}
    .lead a {{ color: var(--accent); text-decoration: none; font-weight: 600; }}
    .lead a:hover {{ text-decoration: underline; }}
    ul.site-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      gap: 0.95rem;
    }}
    .site-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 1.15rem 1.25rem;
      box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
    }}
    .card-head {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 0.75rem;
      flex-wrap: wrap;
    }}
    .site-title {{
      font-size: 1.12rem;
      font-weight: 700;
      color: var(--ink);
      text-decoration: none;
    }}
    .site-title:hover {{ color: var(--accent); text-decoration: underline; }}
    .site-kind {{
      font-size: 0.72rem;
      font-weight: 600;
      color: var(--muted);
      background: #f4f4ef;
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 0.12rem 0.55rem;
      white-space: nowrap;
    }}
    .site-path {{
      margin: 0.25rem 0 0.5rem;
      font-size: 0.82rem;
      color: var(--accent);
    }}
    .site-path code {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      background: #f4f4fa;
      padding: 0.1rem 0.35rem;
      border-radius: 4px;
    }}
    .site-desc {{ margin: 0 0 0.8rem; font-size: 0.92rem; color: var(--muted); }}
    .card-links {{
      display: flex;
      align-items: center;
      gap: 0.85rem;
      flex-wrap: wrap;
      font-size: 0.85rem;
    }}
    .link-primary {{ font-weight: 700; color: var(--accent); text-decoration: none; }}
    .link-primary:hover {{ text-decoration: underline; }}
    .link-sub {{ color: var(--ink); text-decoration: none; }}
    .link-sub:hover {{ color: var(--accent); text-decoration: underline; }}
    .updated {{ margin-left: auto; font-size: 0.78rem; color: #78716c; }}
    footer {{
      margin-top: 2.25rem;
      padding-top: 1rem;
      border-top: 1px solid var(--border);
      font-size: 0.8rem;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 0.5rem;
    }}
    footer a {{ color: var(--accent); text-decoration: none; }}
    footer a:hover {{ text-decoration: underline; }}
    @media (max-width: 560px) {{
      body {{ padding: 1.25rem 0.85rem 2.5rem; }}
      .site-card {{ padding: 0.95rem 1rem; }}
      .updated {{ margin-left: 0; width: 100%; }}
    }}
  </style>
</head>
<body>
  <main>
    <header>
      <p class="kicker">Servil Software Factory</p>
      <h1>Published Sites &amp; Documentation</h1>
      <p class="lead">
        Live GitHub Pages index for
        <a href="https://github.com/{ORG}">github.com/{ORG}</a>
        ({len(sites)} published sites).
      </p>
    </header>
    <ul class="site-list">
{cards_html}
    </ul>
    <footer>
      <span>Generated {now} from public <code>{ORG}</code> repositories with GitHub Pages enabled.</span>
      <span><a href="https://github.com/{ORG}/{SELF_REPO}">Index source</a> · MIT / Apache-2.0 / TGPPL-1.0 / BOSL-1.0</span>
    </footer>
  </main>
</body>
</html>
"""


def write_redirect(rel_path: str, target_url: str, title: str) -> None:
    out = SITE_DIR / rel_path
    out.parent.mkdir(parents=True, exist_ok=True)
    # Note: only emit HTML meta-refresh for HTML paths (skip binary .pdf paths unless HTML)
    if not rel_path.endswith(".html"):
        return
    out.write_text(
        f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Moved — {html.escape(title)}</title>
  <meta http-equiv="refresh" content="0; url={html.escape(target_url, quote=True)}">
  <link rel="canonical" href="{html.escape(target_url, quote=True)}">
</head>
<body>
  <p>This page has moved to <a href="{html.escape(target_url, quote=True)}">{html.escape(target_url)}</a>.</p>
</body>
</html>
""",
        encoding="utf-8",
    )


def main() -> int:
    sites = fetch_pages_repos()
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")
    (SITE_DIR / "index.html").write_text(render_html(sites), encoding="utf-8")
    for rel_path, target_url, title in REDIRECTS:
        write_redirect(rel_path, target_url, title)
    print(f"Generated site/index.html with {len(sites)} sites: {[s['name'] for s in sites]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
