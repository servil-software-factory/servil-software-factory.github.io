#!/usr/bin/env python3
"""Human-only codebase shape & size observer for Servil Software Factory repos.

Generates a single self-contained HTML + inline-SVG page showing lines of code
by category and language, file-size distributions, largest files, and git
history trends across one or more local git repositories.

Intentionally NOT a CI gate, NOT a ratchet, and NOT monitored by agents
(Goodhart's Law: Zooko, 2027-01-01). Python 3.12+ standard library only.

Usage:
    python3 codebase_lens.py --out ~/tmp/ssf-codebase-lens.html \\
        BLAKE3=~/piplayground/blake3-servil/blake3-servil@origin/next \\
        b3sum=~/piplayground/blake3-servil/b3sum@origin/next
    python3 codebase_lens.py --out ~/tmp/ssf-codebase-lens.html --open ...
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
import subprocess
import threading
from urllib.parse import quote
import webbrowser

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("Production", "#2563eb"),
    ("Tests & Benches", "#0d9488"),
    ("FV — Proofs (Lean/Spec)", "#7c3aed"),
    ("FV — Glue & Scripts", "#dc2626"),
    ("CI & Build", "#d97706"),
    ("Documentation", "#16a34a"),
    ("Other Tools", "#64748b"),
)
CAT_COLOR = dict(CATEGORIES)
CAT_ORDER = [c for c, _ in CATEGORIES]

LANG_COLORS: dict[str, str] = {
    "Rust": "#ea580c",
    "Assembly": "#7c2d12",
    "Lean 4": "#7c3aed",
    "Python": "#2563eb",
    "C / C++": "#4f46e5",
    "Markdown": "#16a34a",
    "JS / TS": "#ca8a04",
    "Shell": "#0d9488",
    "Config / Data": "#64748b",
    "TeX": "#be185d",
    "Other": "#94a3b8",
}

EXT_LANG: dict[str, str] = {
    ".rs": "Rust",
    ".s": "Assembly",
    ".asm": "Assembly",
    ".lean": "Lean 4",
    ".py": "Python",
    ".c": "C / C++",
    ".h": "C / C++",
    ".cc": "C / C++",
    ".cpp": "C / C++",
    ".hpp": "C / C++",
    ".md": "Markdown",
    ".markdown": "Markdown",
    ".js": "JS / TS",
    ".mjs": "JS / TS",
    ".cjs": "JS / TS",
    ".ts": "JS / TS",
    ".tsx": "JS / TS",
    ".sh": "Shell",
    ".bash": "Shell",
    ".ps1": "Shell",
    ".toml": "Config / Data",
    ".yml": "Config / Data",
    ".yaml": "Config / Data",
    ".json": "Config / Data",
    ".lock": "Config / Data",
    ".txt": "Config / Data",
    ".csv": "Config / Data",
    ".tex": "TeX",
    ".bib": "TeX",
}

SIZE_BINS: tuple[tuple[str, int, int | None], ...] = (
    ("0–50", 0, 50),
    ("51–150", 51, 150),
    ("151–300", 151, 300),
    ("301–600", 301, 600),
    ("601–1.2k", 601, 1200),
    ("1.2k–2.5k", 1201, 2500),
    ("2.5k+", 2501, None),
)


@dataclass(frozen=True)
class FileStat:
    path: str
    lines: int
    nbytes: int
    category: str
    language: str


@dataclass(frozen=True)
class HistoryPoint:
    sha: str
    date: str
    total_lines: int
    by_cat: dict[str, int]


@dataclass(frozen=True)
class RepoReport:
    name: str
    repo_path: Path
    ref: str
    sha: str
    full_sha: str
    commit_date: str
    files: list[FileStat]
    history: list[HistoryPoint]
    repo_url: str = ""


def classify_language(rel_path: str) -> str:
    p = Path(rel_path)
    name = p.name
    if name in ("Makefile", "Dockerfile", "Justfile"):
        return "Shell"
    if name == "lean-toolchain":
        return "Config / Data"
    return EXT_LANG.get(p.suffix.lower(), "Other")


def classify_category(rel_path: str, language: str) -> str:
    parts = Path(rel_path).parts
    name = parts[-1] if parts else rel_path
    lower_parts = tuple(p.lower() for p in parts)
    lower_name = name.lower()

    # 1. Documentation (markdown/tex/docs/top-level or plain-text license/changelog/security/quality)
    suffix = Path(rel_path).suffix.lower()
    if (
        language in ("Markdown", "TeX")
        or (lower_parts and lower_parts[0] == "docs")
        or (
            suffix in ("", ".txt", ".md", ".rst", ".adoc")
            and lower_name.startswith(("license", "copying", "changelog", "security", "quality", "contributing"))
        )
    ):
        return "Documentation"

    # 2. CI & Build metadata / workflows / landing infra
    if (
        (len(lower_parts) >= 2 and lower_parts[0] == ".github" and lower_parts[1] in ("workflows", "actions"))
        or lower_name in (
            "cargo.toml", "cargo.lock", "lakefile.toml", "lakefile.lean", "lean-toolchain",
            "makefile", "cmakelists.txt", "package.json", "package-lock.json",
            "pyproject.toml", "rust-toolchain.toml", "rustfmt.toml", "clippy.toml",
            ".gitignore", ".gitattributes",
        )
        or (
            len(lower_parts) >= 2
            and lower_parts[0] == "tools"
            and lower_name.startswith(("ci-", "check-builds", "land", "release", "gen-ver", "bench-"))
        )
    ):
        return "CI & Build"

    # 3. Formal verification — proofs & specs (Lean 4 / C2SP / spec)
    if language == "Lean 4" or (lower_parts and lower_parts[0] in ("c2sp", "spec")):
        return "FV — Proofs (Lean/Spec)"

    # 4. Tests & Benches (including FV unit tests & planted fault controls)
    is_test_name = (
        lower_name.startswith(("test_", "test-"))
        or lower_name.endswith(("_test.py", "_test.rs", "_tests.rs", ".test.ts", ".test.js", ".test.mjs", "controls.py", "witnesses.py"))
    )
    if any(seg in ("tests", "benches", "fuzz") for seg in lower_parts[:-1]) or is_test_name:
        return "Tests & Benches"

    # 5. Formal verification — non-test Python/shell glue & scripts
    if len(lower_parts) >= 2 and lower_parts[0] == "tools" and lower_parts[1] == "verify":
        return "FV — Glue & Scripts"

    # 6. Production / shipped code
    if (
        "src" in lower_parts[:-1]
        or (lower_parts and lower_parts[0] in ("c", "include", "build", "extensions", "pi", "manual"))
        or lower_name == "build.rs"
    ):
        return "Production"

    # 7. Everything else (generators, audits, helper tools, misc config)
    return "Other Tools"


def _git(repo: Path, *args: str) -> bytes:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return res.stdout


def _count_tree(repo: Path, rev: str, blob_cache: dict[str, tuple[int, int] | None]) -> list[FileStat]:
    raw_tree = _git(repo, "ls-tree", "-r", "-z", rev)
    entries: list[tuple[str, str]] = []
    for rec in raw_tree.split(b"\x00"):
        if not rec:
            continue
        meta, path_b = rec.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split(" ")
        if kind != "blob" or mode == "120000":
            continue
        entries.append((oid, path_b.decode("utf-8", errors="replace")))

    missing_oids = sorted({oid for oid, _ in entries if oid not in blob_cache})
    if missing_oids:
        with subprocess.Popen(
            ["git", "-C", str(repo), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as proc:
            assert proc.stdin is not None and proc.stdout is not None
            payload = ("\n".join(missing_oids) + "\n").encode("ascii")
            write_err: list[BaseException] = []

            def _feed_stdin() -> None:
                assert proc.stdin is not None
                try:
                    proc.stdin.write(payload)
                except BaseException as exc:
                    write_err.append(exc)
                finally:
                    try:
                        proc.stdin.close()
                    except BaseException:
                        pass

            feeder = threading.Thread(target=_feed_stdin, daemon=True)
            feeder.start()
            out = proc.stdout
            for expected_oid in missing_oids:
                header = out.readline().decode("ascii").strip()
                if not header:
                    raise RuntimeError(f"git cat-file --batch truncated on {repo} ({rev}) at {expected_oid}")
                parts = header.split(" ")
                if len(parts) < 3 or parts[1] == "missing":
                    blob_cache[expected_oid] = None
                    continue
                size = int(parts[2])
                data = out.read(size)
                lf = out.read(1)
                if len(data) != size or lf != b"\n":
                    raise RuntimeError(f"git cat-file --batch short read on {repo} ({rev}) for {expected_oid}")
                if b"\x00" in data[:8192]:
                    blob_cache[expected_oid] = None
                else:
                    lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
                    blob_cache[expected_oid] = (lines, size)
            feeder.join()
            proc.wait()
            if write_err:
                raise RuntimeError(f"git cat-file --batch stdin write failed on {repo} ({rev}): {write_err[0]}")
            if proc.returncode != 0:
                raise RuntimeError(f"git cat-file --batch failed on {repo} ({rev})")

    stats: list[FileStat] = []
    for oid, rel_path in entries:
        info = blob_cache.get(oid)
        if info is None:
            continue
        lines, size = info
        lang = classify_language(rel_path)
        cat = classify_category(rel_path, lang)
        stats.append(FileStat(path=rel_path, lines=lines, nbytes=size, category=cat, language=lang))
    return stats


def _sample_history(repo: Path, rev: str, max_points: int, blob_cache: dict[str, tuple[int, int] | None]) -> list[HistoryPoint]:
    if max_points <= 0:
        return []
    raw = _git(repo, "rev-list", "--first-parent", "--format=%H %cs", rev).decode("utf-8")
    commits: list[tuple[str, str]] = []
    for line in raw.splitlines():
        if line.startswith("commit "):
            continue
        parts = line.strip().split(" ", 1)
        if len(parts) == 2 and len(parts[0]) in (40, 64):
            commits.append((parts[0], parts[1]))
    commits.reverse()  # oldest -> newest
    if not commits:
        return []
    if max_points == 1:
        chosen = [commits[-1]]
    elif len(commits) <= max_points:
        chosen = commits
    else:
        idxs = sorted({round(i * (len(commits) - 1) / (max_points - 1)) for i in range(max_points)})
        chosen = [commits[i] for i in idxs]

    points: list[HistoryPoint] = []
    for sha, date in chosen:
        files = _count_tree(repo, sha, blob_cache)
        by_cat: dict[str, int] = {c: 0 for c in CAT_ORDER}
        for f in files:
            by_cat[f.category] = by_cat.get(f.category, 0) + f.lines
        points.append(HistoryPoint(sha=sha[:8], date=date, total_lines=sum(by_cat.values()), by_cat=by_cat))
    return points


def scan_repo(
    name: str,
    repo_path: Path,
    ref: str,
    *,
    history_points: int,
    repo_url: str = "",
) -> RepoReport:
    sha = _git(repo_path, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode("ascii").strip()
    commit_date = _git(repo_path, "show", "-s", "--format=%cs", sha).decode("ascii").strip()
    blob_cache: dict[str, tuple[int, int] | None] = {}
    files = _count_tree(repo_path, sha, blob_cache)
    history = _sample_history(repo_path, sha, history_points, blob_cache)
    return RepoReport(
        name=name,
        repo_path=repo_path,
        ref=ref,
        sha=sha[:8],
        full_sha=sha,
        commit_date=commit_date,
        files=files,
        history=history,
        repo_url=repo_url.rstrip("/"),
    )


def _quantiles(values: list[int]) -> tuple[int, int, int]:
    if not values:
        return 0, 0, 0
    s = sorted(values)
    n = len(s)
    med = s[n // 2] if n % 2 == 1 else round((s[n // 2 - 1] + s[n // 2]) / 2)
    p90 = s[min(n - 1, int(0.9 * (n - 1) + 0.5))]
    return med, p90, s[-1]


_CLIP_SEQ = 0


def _blob_url(repo_url: str, full_sha: str, rel_path: str) -> str:
    if not repo_url:
        return ""
    encoded = "/".join(quote(part, safe="") for part in rel_path.split("/"))
    return f"{repo_url}/blob/{quote(full_sha, safe='')}/{encoded}"


def _json_for_script(obj: object) -> str:
    return (
        json.dumps(obj, separators=(",", ":"))
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _svg_stacked_bar(
    items: list[tuple[str, int, str]],
    width: int = 760,
    height: int = 26,
    *,
    repo_idx: int | None = None,
    filter_attr: str | None = None,
) -> str:
    global _CLIP_SEQ
    _CLIP_SEQ += 1
    cid = f"bar-clip-{_CLIP_SEQ}"
    total = sum(v for _, v, _ in items)
    if total <= 0:
        return f'<svg viewBox="0 0 {width} {height}" class="bar"><rect width="{width}" height="{height}" rx="5" fill="#e2e8f0"/></svg>'
    rects: list[str] = []
    x = 0.0
    for label, val, color in items:
        if val <= 0:
            continue
        w = width * (val / total)
        pct = 100.0 * val / total
        title = html.escape(f"{label}: {val:,} lines ({pct:.1f}%) — click to inspect files")
        attrs = ""
        if repo_idx is not None and filter_attr is not None:
            attrs = f' class="clickable" data-repo="{repo_idx}" data-{filter_attr}="{html.escape(label)}"'
        rects.append(
            f'<rect x="{x:.2f}" y="0" width="{max(w, 0.8):.2f}" height="{height}" fill="{color}"{attrs}>'
            f"<title>{title}</title></rect>"
        )
        if w >= 58:
            rects.append(
                f'<text x="{x + w / 2:.1f}" y="{height / 2 + 4:.1f}" text-anchor="middle" '
                f'font-size="11" font-weight="600" fill="#ffffff" pointer-events="none">{pct:.0f}%</text>'
            )
        x += w
    return (
        f'<svg viewBox="0 0 {width} {height}" class="bar" role="img">'
        f'<clipPath id="{cid}"><rect width="{width}" height="{height}" rx="5"/></clipPath>'
        f'<g clip-path="url(#{cid})">{"".join(rects)}</g></svg>'
    )


def _svg_history_chart(history: list[HistoryPoint], width: int = 760, height: int = 210) -> str:
    if len(history) < 2:
        return '<p class="muted">Not enough git history points for trend chart.</p>'
    pl, pr, pt, pb = 62, 18, 16, 32
    cw = width - pl - pr
    ch = height - pt - pb
    max_y = max(max(p.total_lines for p in history), 1)
    step_mag = 10 ** max(len(str(max_y)) - 1, 0)
    nice_max = ((max_y + step_mag - 1) // step_mag) * step_mag
    n = len(history)

    def x_at(i: int) -> float:
        return pl + cw * (i / (n - 1))

    def y_at(v: float) -> float:
        return pt + ch * (1.0 - v / nice_max)

    parts: list[str] = []
    seen_y: set[int] = set()
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        val = int(round(nice_max * frac))
        if val in seen_y:
            continue
        seen_y.add(val)
        y = y_at(val)
        parts.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + cw}" y2="{y:.1f}" class="grid"/>')
        lbl = f"{val / 1000:.1f}k".replace(".0k", "k") if val >= 10000 else f"{val:,}"
        parts.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" class="axis">{lbl}</text>')

    cum_prev = [0] * n
    for cat in CAT_ORDER:
        cum_next = [cum_prev[i] + history[i].by_cat.get(cat, 0) for i in range(n)]
        if any(cum_next[i] > cum_prev[i] for i in range(n)):
            top_pts = " ".join(f"{x_at(i):.1f},{y_at(cum_next[i]):.1f}" for i in range(n))
            bot_pts = " ".join(f"{x_at(i):.1f},{y_at(cum_prev[i]):.1f}" for i in reversed(range(n)))
            tip = html.escape(f"{cat}: {history[0].by_cat.get(cat, 0):,} -> {history[-1].by_cat.get(cat, 0):,} lines")
            parts.append(
                f'<polygon points="{top_pts} {bot_pts}" fill="{CAT_COLOR[cat]}" fill-opacity="0.82">'
                f"<title>{tip}</title></polygon>"
            )
        cum_prev = cum_next

    line_pts = " ".join(f"{x_at(i):.1f},{y_at(history[i].total_lines):.1f}" for i in range(n))
    parts.append(f'<polyline points="{line_pts}" fill="none" stroke="currentColor" stroke-width="1.5" stroke-opacity="0.7"/>')
    label_idxs = {0, n - 1, n // 3, (2 * n) // 3}
    for i, p in enumerate(history):
        cx, cy = x_at(i), y_at(p.total_lines)
        breakdown = " | ".join(f"{c}: {p.by_cat[c]:,}" for c in CAT_ORDER if p.by_cat.get(c, 0) > 0)
        tip = html.escape(f"{p.date} ({p.sha}): {p.total_lines:,} total lines — {breakdown}")
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.2" fill="currentColor"><title>{tip}</title></circle>')
        if i in label_idxs:
            anchor = "start" if i == 0 else ("end" if i == n - 1 else "middle")
            parts.append(f'<text x="{cx:.1f}" y="{height - 10}" text-anchor="{anchor}" class="axis">{html.escape(p.date)}</text>')

    return f'<svg viewBox="0 0 {width} {height}" class="chart" role="img">{"".join(parts)}</svg>'


def _svg_size_histogram(files: list[FileStat], *, repo_idx: int, width: int = 760, height: int = 175) -> str:
    pl, pr, pt, pb = 48, 16, 16, 30
    cw = width - pl - pr
    ch = height - pt - pb
    bins: list[dict[str, int]] = [{c: 0 for c in CAT_ORDER} for _ in SIZE_BINS]
    for f in files:
        for bi, (_, lo, hi) in enumerate(SIZE_BINS):
            if f.lines >= lo and (hi is None or f.lines <= hi):
                bins[bi][f.category] += 1
                break
    totals = [sum(b.values()) for b in bins]
    max_c = max(totals, default=1) or 1
    parts: list[str] = []
    seen_c: set[int] = set()
    for frac in (0.0, 0.5, 1.0):
        val = int(round(max_c * frac))
        if val in seen_c:
            continue
        seen_c.add(val)
        y = pt + ch * (1.0 - val / max_c)
        parts.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + cw}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" class="axis">{val}</text>')

    bw = cw / len(SIZE_BINS)
    pad = bw * 0.16
    for bi, (label, _, _) in enumerate(SIZE_BINS):
        x = pl + bi * bw + pad
        w = bw - 2 * pad
        y_cur = pt + ch
        for cat in CAT_ORDER:
            cnt = bins[bi][cat]
            if cnt <= 0:
                continue
            h = ch * (cnt / max_c)
            y_cur -= h
            tip = html.escape(f"{label} lines — {cat}: {cnt} file(s) — click to inspect")
            parts.append(
                f'<rect x="{x:.1f}" y="{y_cur:.1f}" width="{w:.1f}" height="{max(h, 1.0):.1f}" '
                f'fill="{CAT_COLOR[cat]}" class="clickable" data-repo="{repo_idx}" '
                f'data-cat="{html.escape(cat)}" data-bin="{bi}"><title>{tip}</title></rect>'
            )
        if totals[bi] > 0:
            parts.append(
                f'<text x="{x + w / 2:.1f}" y="{y_cur - 4:.1f}" text-anchor="middle" '
                f'class="axis clickable" data-repo="{repo_idx}" data-bin="{bi}">{totals[bi]}</text>'
            )
        parts.append(
            f'<text x="{x + w / 2:.1f}" y="{height - 10}" text-anchor="middle" '
            f'class="axis clickable" data-repo="{repo_idx}" data-bin="{bi}">{html.escape(label)}</text>'
        )
    return f'<svg viewBox="0 0 {width} {height}" class="chart" role="img">{"".join(parts)}</svg>'


def _render_group_table(
    groups: dict[str, list[FileStat]],
    order: list[str],
    colors: dict[str, str],
    total_lines: int,
    *,
    repo_idx: int,
    filter_attr: str,
) -> str:
    rows: list[str] = []
    for key in order:
        flist = groups.get(key)
        if not flist:
            continue
        lines = sum(f.lines for f in flist)
        pct = 100.0 * lines / total_lines if total_lines else 0.0
        med, p90, mx = _quantiles([f.lines for f in flist])
        swatch = f'<span class="dot" style="background:{colors.get(key, "#94a3b8")}"></span>'
        rows.append(
            f'<tr class="clickable-row" data-repo="{repo_idx}" data-{filter_attr}="{html.escape(key)}" '
            f'title="Click to inspect all {len(flist):,} file(s) in {html.escape(key)}">'
            f"<td>{swatch}<span class='drill-label'>{html.escape(key)}</span></td>"
            f"<td class='num'>{len(flist):,}</td>"
            f"<td class='num'><strong>{lines:,}</strong></td>"
            f"<td class='num'>{pct:.1f}%</td>"
            f"<td class='num'>{med:,}</td>"
            f"<td class='num'>{p90:,}</td>"
            f"<td class='num'>{mx:,}</td></tr>"
        )
    return (
        "<table><thead><tr><th>Bucket (click any row to list files)</th><th class='num'>Files</th><th class='num'>Lines</th>"
        "<th class='num'>Share</th><th class='num'>Median</th><th class='num'>p90</th><th class='num'>Max</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _render_matrix(files: list[FileStat], *, repo_idx: int) -> str:
    by_lang: dict[str, int] = defaultdict(int)
    grid: dict[tuple[str, str], int] = defaultdict(int)
    for f in files:
        by_lang[f.language] += f.lines
        grid[(f.category, f.language)] += f.lines
    langs = [l for l, _ in sorted(by_lang.items(), key=lambda kv: -kv[1])[:8]]
    cats = [c for c in CAT_ORDER if any(grid[(c, l)] > 0 for l in langs)]
    hdr = "".join(
        f'<th class="num clickable" data-repo="{repo_idx}" data-lang="{html.escape(l)}">{html.escape(l)}</th>'
        for l in langs
    )
    rows: list[str] = []
    for c in cats:
        cells = []
        for l in langs:
            v = grid[(c, l)]
            if v:
                cells.append(
                    f'<td class="num clickable-cell" data-repo="{repo_idx}" '
                    f'data-cat="{html.escape(c)}" data-lang="{html.escape(l)}" '
                    f'title="Click to inspect {html.escape(c)} × {html.escape(l)} files">{v:,}</td>'
                )
            else:
                cells.append("<td class='num muted'>·</td>")
        swatch = f'<span class="dot" style="background:{CAT_COLOR[c]}"></span>'
        rows.append(
            f'<tr><td class="clickable-cell" data-repo="{repo_idx}" data-cat="{html.escape(c)}">'
            f"{swatch}{html.escape(c)}</td>{''.join(cells)}</tr>"
        )
    return f"<table><thead><tr><th>Category × Language (click any cell)</th>{hdr}</tr></thead><tbody>{''.join(rows)}</tbody></table>"


def _make_anchors(reports: list[RepoReport]) -> list[str]:
    used: dict[str, int] = {}
    out: list[str] = []
    for rep in reports:
        base = re.sub(r"[^a-z0-9-]+", "-", rep.name.lower()).strip("-") or "repo"
        n = used.get(base, 0) + 1
        used[base] = n
        out.append(base if n == 1 else f"{base}-{n}")
    return out


def _render_repo_section(rep: RepoReport, *, repo_idx: int, anchor: str, open_default: bool) -> str:
    total_lines = sum(f.lines for f in rep.files)
    total_kb = sum(f.nbytes for f in rep.files) / 1024.0
    by_cat: dict[str, list[FileStat]] = defaultdict(list)
    by_lang: dict[str, list[FileStat]] = defaultdict(list)
    for f in rep.files:
        by_cat[f.category].append(f)
        by_lang[f.language].append(f)

    cat_bar = _svg_stacked_bar(
        [(c, sum(f.lines for f in by_cat[c]), CAT_COLOR[c]) for c in CAT_ORDER],
        repo_idx=repo_idx,
        filter_attr="cat",
    )
    lang_order = [l for l, _ in sorted(by_lang.items(), key=lambda kv: -sum(f.lines for f in kv[1]))]
    lang_bar = _svg_stacked_bar(
        [(l, sum(f.lines for f in by_lang[l]), LANG_COLORS.get(l, "#94a3b8")) for l in lang_order],
        repo_idx=repo_idx,
        filter_attr="lang",
    )

    top_rows: list[str] = []
    for idx, f in enumerate(sorted(rep.files, key=lambda x: (-x.lines, x.path))[:20], 1):
        badge = (
            f'<span class="badge clickable" data-repo="{repo_idx}" data-cat="{html.escape(f.category)}" '
            f'style="border-color:{CAT_COLOR[f.category]};color:{CAT_COLOR[f.category]}">{html.escape(f.category)}</span>'
        )
        href = _blob_url(rep.repo_url, rep.full_sha, f.path)
        path_html = (
            f'<a href="{html.escape(href)}" target="_blank" rel="noopener"><code>{html.escape(f.path)}</code></a>'
            if href
            else f"<code>{html.escape(f.path)}</code>"
        )
        top_rows.append(
            f"<tr><td class='num muted'>{idx}</td>"
            f"<td class='num'><strong>{f.lines:,}</strong></td>"
            f"<td class='num muted'>{f.nbytes / 1024:.1f} KiB</td>"
            f"<td>{badge}</td>"
            f"<td>{html.escape(f.language)}</td>"
            f"<td>{path_html}</td></tr>"
        )

    open_attr = " open" if open_default else ""
    return f"""
<section id="repo-{html.escape(anchor)}" class="card" data-repo-card="{repo_idx}">
  <details{open_attr}>
    <summary>
      <span class="repo-title">{html.escape(rep.name)}</span>
      <span class="pill">{html.escape(rep.ref)} @ {html.escape(rep.sha)} ({html.escape(rep.commit_date)})</span>
      <span class="summary-nums">{len(rep.files):,} files · <strong>{total_lines:,}</strong> lines · {total_kb:,.0f} KiB</span>
    </summary>
    <div class="section-body">
      <div class="drill-panel" id="drill-{repo_idx}" hidden></div>

      <h3>Lines by Category</h3>
      {cat_bar}
      {_render_group_table(by_cat, CAT_ORDER, CAT_COLOR, total_lines, repo_idx=repo_idx, filter_attr="cat")}

      <h3>Lines by Language</h3>
      {lang_bar}
      {_render_group_table(by_lang, lang_order, LANG_COLORS, total_lines, repo_idx=repo_idx, filter_attr="lang")}

      <h3>Category × Language Matrix</h3>
      {_render_matrix(rep.files, repo_idx=repo_idx)}

      <h3>History Trend (Lines by Category across First-Parent Commits)</h3>
      {_svg_history_chart(rep.history)}

      <h3>File Size Distribution (Number of Files per Line-Count Bucket)</h3>
      {_svg_size_histogram(rep.files, repo_idx=repo_idx)}

      <h3>Top 20 Largest Files <button type="button" class="btn-inline" data-repo="{repo_idx}" data-all="1">Browse all {len(rep.files):,} files</button></h3>
      <table>
        <thead><tr><th class='num'>#</th><th class='num'>Lines</th><th class='num'>Size</th><th>Category</th><th>Language</th><th>Path</th></tr></thead>
        <tbody>{''.join(top_rows)}</tbody>
      </table>
    </div>
  </details>
</section>
"""


_INTERACTIVE_JS = r"""
(() => {
  const dataEl = document.getElementById("lens-data");
  if (!dataEl) return;
  const DATA = JSON.parse(dataEl.textContent || "{}");
  const BINS = DATA.bins || [];
  const CAT_COLORS = DATA.catColors || {};
  const state = new Map();

  function encodePath(path) {
    return path.split("/").map(encodeURIComponent).join("/");
  }

  function inBin(lines, binIdx) {
    if (binIdx == null) return true;
    const b = BINS[binIdx];
    if (!b) return true;
    return lines >= b[1] && (b[2] == null || lines <= b[2]);
  }

  function renderPanel(repoIdx) {
    const repo = DATA.repos[repoIdx];
    const panel = document.getElementById("drill-" + repoIdx);
    if (!repo || !panel) return;
    const st = state.get(repoIdx);
    if (!st) {
      panel.hidden = true;
      panel.textContent = "";
      return;
    }

    const q = (st.query || "").trim().toLowerCase();
    let matched = repo.files.filter((f) => {
      if (st.cat && f[3] !== st.cat) return false;
      if (st.lang && f[4] !== st.lang) return false;
      if (!inBin(f[1], st.bin)) return false;
      if (q && !f[0].toLowerCase().includes(q)) return false;
      return true;
    });

    if (st.sort === "size") {
      matched.sort((a, b) => b[2] - a[2] || a[0].localeCompare(b[0]));
    } else if (st.sort === "path") {
      matched.sort((a, b) => a[0].localeCompare(b[0]));
    } else {
      matched.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    }

    const linesSum = matched.reduce((acc, f) => acc + f[1], 0);
    const bytesSum = matched.reduce((acc, f) => acc + f[2], 0);
    const share = repo.totalLines ? ((100 * linesSum) / repo.totalLines).toFixed(1) : "0.0";

    const parts = [repo.name];
    if (st.cat) parts.push(st.cat);
    if (st.lang) parts.push(st.lang);
    if (st.bin != null && BINS[st.bin]) parts.push(BINS[st.bin][0] + " lines");
    if (!st.cat && !st.lang && st.bin == null) parts.push("All files");

    panel.hidden = false;
    panel.textContent = "";

    const head = document.createElement("div");
    head.className = "drill-head";
    const titleWrap = document.createElement("div");
    const strong = document.createElement("strong");
    strong.textContent = parts.join(" → ");
    titleWrap.appendChild(strong);
    const meta = document.createElement("span");
    meta.className = "muted";
    meta.textContent = ` · ${matched.length.toLocaleString()} file${matched.length === 1 ? "" : "s"} · ${linesSum.toLocaleString()} lines (${share}% of repo) · ${(bytesSum / 1024).toFixed(1)} KiB`;
    titleWrap.appendChild(meta);
    head.appendChild(titleWrap);

    const controls = document.createElement("div");
    controls.className = "drill-controls";

    const search = document.createElement("input");
    search.type = "search";
    search.className = "drill-search";
    search.placeholder = "Filter path…";
    search.value = st.query || "";
    search.addEventListener("input", () => {
      st.query = search.value;
      renderPanel(repoIdx);
      const nextInput = panel.querySelector(".drill-search");
      if (nextInput) {
        nextInput.focus();
        nextInput.setSelectionRange(nextInput.value.length, nextInput.value.length);
      }
    });
    controls.appendChild(search);

    for (const [key, lbl] of [["lines", "Lines ↓"], ["size", "Size ↓"], ["path", "Path A→Z"]]) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-inline" + (st.sort === key ? " active" : "");
      btn.textContent = lbl;
      btn.addEventListener("click", () => {
        st.sort = key;
        renderPanel(repoIdx);
      });
      controls.appendChild(btn);
    }

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "btn-inline";
    closeBtn.textContent = "Close ✕";
    closeBtn.addEventListener("click", () => {
      state.delete(repoIdx);
      renderPanel(repoIdx);
    });
    controls.appendChild(closeBtn);
    head.appendChild(controls);
    panel.appendChild(head);

    if (matched.length === 0) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "No files match this filter.";
      panel.appendChild(empty);
      return;
    }

    const scroll = document.createElement("div");
    scroll.className = "drill-scroll";
    const table = document.createElement("table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    for (const [lbl, num] of [["#", true], ["Lines", true], ["Share", true], ["Size", true], ["Category", false], ["Language", false], ["Path", false]]) {
      const th = document.createElement("th");
      if (num) th.className = "num";
      th.textContent = lbl;
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    matched.forEach((f, i) => {
      const [relPath, lines, nbytes, cat, lang] = f;
      const tr = document.createElement("tr");
      const pctBucket = linesSum ? ((100 * lines) / linesSum).toFixed(1) + "%" : "0.0%";

      const tdIdx = document.createElement("td");
      tdIdx.className = "num muted";
      tdIdx.textContent = String(i + 1);
      tr.appendChild(tdIdx);

      const tdLines = document.createElement("td");
      tdLines.className = "num";
      const sl = document.createElement("strong");
      sl.textContent = lines.toLocaleString();
      tdLines.appendChild(sl);
      tr.appendChild(tdLines);

      const tdPct = document.createElement("td");
      tdPct.className = "num muted";
      tdPct.textContent = pctBucket;
      tr.appendChild(tdPct);

      const tdSize = document.createElement("td");
      tdSize.className = "num muted";
      tdSize.textContent = (nbytes / 1024).toFixed(1) + " KiB";
      tr.appendChild(tdSize);

      const tdCat = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "badge";
      const color = CAT_COLORS[cat] || "#64748b";
      badge.style.borderColor = color;
      badge.style.color = color;
      badge.textContent = cat;
      tdCat.appendChild(badge);
      tr.appendChild(tdCat);

      const tdLang = document.createElement("td");
      tdLang.textContent = lang;
      tr.appendChild(tdLang);

      const tdPath = document.createElement("td");
      const code = document.createElement("code");
      code.textContent = relPath;
      if (repo.repoUrl && repo.fullSha) {
        const a = document.createElement("a");
        a.href = `${repo.repoUrl}/blob/${encodeURIComponent(repo.fullSha)}/${encodePath(relPath)}`;
        a.target = "_blank";
        a.rel = "noopener";
        a.appendChild(code);
        tdPath.appendChild(a);
      } else {
        tdPath.appendChild(code);
      }
      tr.appendChild(tdPath);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    panel.appendChild(scroll);
  }

  document.addEventListener("click", (ev) => {
    const target = ev.target && ev.target.closest ? ev.target.closest("[data-repo]") : null;
    if (!target) return;
    if (ev.target.closest && ev.target.closest("a")) return;
    const repoIdx = Number(target.getAttribute("data-repo"));
    if (!Number.isInteger(repoIdx) || !DATA.repos[repoIdx]) return;

    const cat = target.getAttribute("data-cat") || null;
    const lang = target.getAttribute("data-lang") || null;
    const binAttr = target.getAttribute("data-bin");
    const bin = binAttr != null ? Number(binAttr) : null;

    state.set(repoIdx, { cat, lang, bin, sort: "lines", query: "" });
    const card = document.querySelector(`[data-repo-card="${repoIdx}"]`);
    if (card) {
      const det = card.querySelector("details");
      if (det) det.open = true;
    }
    renderPanel(repoIdx);
    const panel = document.getElementById("drill-" + repoIdx);
    if (panel) panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  });
})();
"""


def render_html(reports: list[RepoReport]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    legend = "".join(
        f'<span class="legend-item"><span class="dot" style="background:{color}"></span>{html.escape(cat)}</span>'
        for cat, color in CATEGORIES
    )
    anchors = _make_anchors(reports)
    overview_rows: list[str] = []
    for repo_idx, (rep, anchor) in enumerate(zip(reports, anchors)):
        tot = sum(f.lines for f in rep.files)
        by_cat: dict[str, int] = defaultdict(int)
        for f in rep.files:
            by_cat[f.category] += f.lines
        mini_bar = _svg_stacked_bar(
            [(c, by_cat[c], CAT_COLOR[c]) for c in CAT_ORDER],
            width=320,
            height=16,
            repo_idx=repo_idx,
            filter_attr="cat",
        )
        overview_rows.append(
            f"<tr><td><a href='#repo-{html.escape(anchor)}'><strong>{html.escape(rep.name)}</strong></a> "
            f"<span class='muted'>({html.escape(rep.sha)})</span></td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-all='1'>{len(rep.files):,}</td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-all='1'><strong>{tot:,}</strong></td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-cat='Production'>{by_cat['Production']:,}</td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-cat='FV — Proofs (Lean/Spec)'>{by_cat['FV — Proofs (Lean/Spec)']:,}</td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-cat='FV — Glue &amp; Scripts'>{by_cat['FV — Glue & Scripts']:,}</td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-cat='Tests &amp; Benches'>{by_cat['Tests & Benches']:,}</td>"
            f"<td class='num clickable-cell' data-repo='{repo_idx}' data-cat='Documentation'>{by_cat['Documentation']:,}</td>"
            f"<td class='mini'>{mini_bar}</td></tr>"
        )

    sections = "".join(
        _render_repo_section(rep, repo_idx=i, anchor=anchor, open_default=(i == 0))
        for i, (rep, anchor) in enumerate(zip(reports, anchors))
    )
    payload = _json_for_script({
        "bins": [[label, lo, hi] for label, lo, hi in SIZE_BINS],
        "catColors": CAT_COLOR,
        "repos": [
            {
                "name": rep.name,
                "sha": rep.sha,
                "fullSha": rep.full_sha,
                "repoUrl": rep.repo_url,
                "totalLines": sum(f.lines for f in rep.files),
                "files": [
                    [f.path, f.lines, f.nbytes, f.category, f.language]
                    for f in rep.files
                ],
            }
            for rep in reports
        ],
    })
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SSF Codebase Lens — {html.escape(now)}</title>
<style>
  :root {{
    color-scheme: light dark;
    --bg: #f8fafc; --fg: #0f172a; --card: #ffffff; --border: #e2e8f0;
    --muted: #64748b; --code-bg: #f1f5f9; --hover: #eff6ff; --panel-bg: #f8fafc;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0b1120; --fg: #e2e8f0; --card: #111827; --border: #1f2937;
      --muted: #94a3b8; --code-bg: #1e293b; --hover: #1e293b; --panel-bg: #0f172a;
    }}
  }}
  body {{ font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--fg); margin: 0; padding: 24px; }}
  .wrap {{ max-width: 1120px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 24px; }}
  h2 {{ margin: 0 0 12px; font-size: 17px; }}
  h3 {{ margin: 20px 0 8px; font-size: 14px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; display: flex; align-items: center; gap: 10px; }}
  p.sub {{ margin: 0 0 16px; color: var(--muted); }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 12px; margin: 12px 0 20px; font-size: 13px; }}
  .legend-item {{ display: inline-flex; align-items: center; gap: 6px; }}
  .dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 6px; vertical-align: middle; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px 20px; margin-bottom: 18px; }}
  summary {{ cursor: pointer; list-style: none; display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px; }}
  summary::-webkit-details-marker {{ display: none; }}
  .repo-title {{ font-size: 19px; font-weight: 700; }}
  .pill {{ font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--code-bg); color: var(--muted); font-family: ui-monospace, SFMono-Regular, monospace; }}
  .summary-nums {{ margin-left: auto; font-size: 13px; color: var(--muted); }}
  .section-body {{ margin-top: 12px; border-top: 1px solid var(--border); padding-top: 8px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 8px 0 14px; font-size: 13px; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  td.mini {{ width: 220px; }}
  .muted {{ color: var(--muted); }}
  code {{ font-family: ui-monospace, SFMono-Regular, monospace; font-size: 12px; background: var(--code-bg); padding: 1px 5px; border-radius: 4px; }}
  .badge {{ font-size: 11px; padding: 1px 6px; border: 1px solid; border-radius: 999px; white-space: nowrap; }}
  svg.bar {{ width: 100%; height: auto; display: block; margin: 6px 0 10px; }}
  svg.chart {{ width: 100%; height: auto; display: block; margin: 6px 0 12px; }}
  .clickable {{ cursor: pointer; }}
  rect.clickable:hover {{ opacity: 0.82; }}
  tr.clickable-row {{ cursor: pointer; }}
  tr.clickable-row:hover {{ background: var(--hover); }}
  tr.clickable-row:hover .drill-label {{ text-decoration: underline; }}
  td.clickable-cell {{ cursor: pointer; }}
  td.clickable-cell:hover {{ background: var(--hover); text-decoration: underline; }}
  .drill-panel {{ background: var(--panel-bg); border: 1px solid #3b82f6; border-radius: 8px; padding: 12px 14px; margin: 10px 0 16px; }}
  .drill-head {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }}
  .drill-controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }}
  .drill-search {{ font: 12px/1.4 inherit; padding: 3px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--card); color: var(--fg); width: 170px; }}
  .drill-scroll {{ max-height: 460px; overflow: auto; border-top: 1px solid var(--border); }}
  .btn-inline {{ font: 12px/1.3 inherit; text-transform: none; letter-spacing: 0; padding: 3px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--card); color: var(--fg); cursor: pointer; }}
  .btn-inline:hover {{ background: var(--hover); }}
  .btn-inline.active {{ border-color: #3b82f6; color: #3b82f6; font-weight: 600; }}
  .grid {{ stroke: var(--border); stroke-width: 1; }}
  .axis {{ fill: var(--muted); font-size: 11px; }}
  a {{ color: #3b82f6; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  footer {{ margin-top: 24px; color: var(--muted); font-size: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>SSF Codebase Lens</h1>
  <p class="sub">Human-only codebase shape &amp; size snapshot · Generated {html.escape(now)} · Zero CI gates, zero ratchets · <strong>Click any bar segment, category/language row, matrix cell, or histogram bar to inspect every file counted in it.</strong></p>
  <div class="legend">{legend}</div>

  <section class="card">
    <h2>Cross-Repository Summary</h2>
    <table>
      <thead>
        <tr>
          <th>Repo</th><th class='num'>Files</th><th class='num'>Total</th>
          <th class='num'>Production</th><th class='num'>FV Proofs</th><th class='num'>FV Glue</th>
          <th class='num'>Tests</th><th class='num'>Docs</th><th>Category Mix</th>
        </tr>
      </thead>
      <tbody>{''.join(overview_rows)}</tbody>
    </table>
  </section>

  {sections}

  <footer>
    Click any stacked bar segment, category/language row, matrix cell, or size-histogram bar to list every counted file (with direct GitHub links, path filter, and sort).
    Classification is pure path/extension rules (<code>Documentation</code> &rarr; <code>CI &amp; Build</code> &rarr; <code>FV — Proofs</code> &rarr;
    <code>Tests &amp; Benches</code> &rarr; <code>FV — Glue &amp; Scripts</code> &rarr; <code>Production</code> &rarr; <code>Other Tools</code>).
    Binary files and symlinks are skipped.
  </footer>
</div>
<script id="lens-data" type="application/json">{payload}</script>
<script>{_INTERACTIVE_JS}</script>
</body>
</html>
"""


def parse_repo_spec(spec: str) -> tuple[str, Path, str]:
    if "=" in spec:
        name, rest = spec.split("=", 1)
    else:
        name, rest = "", spec
    if "@" in rest:
        path_s, ref = rest.rsplit("@", 1)
    else:
        path_s, ref = rest, "HEAD"
    path = Path(path_s).expanduser().resolve()
    if not name:
        name = path.name
    return name, path, ref


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("repos", nargs="+", help="Repo specs: [NAME=]PATH[@REF]")
    ap.add_argument("--out", "-o", type=Path, required=True, help="Output HTML file path")
    ap.add_argument("--history", type=int, default=14, help="Historical commit points per repo (0 disables)")
    ap.add_argument("--open", action="store_true", help="Open generated HTML in the default browser")
    args = ap.parse_args(argv)

    reports = []
    for spec in args.repos:
        name, path, ref = parse_repo_spec(spec)
        reports.append(scan_repo(name, path, ref, history_points=args.history))

    out_path = args.out.expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_html(reports), encoding="utf-8")
    print(f"codebase_lens: wrote {out_path} ({out_path.stat().st_size:,} bytes, {len(reports)} repos)")
    if args.open:
        webbrowser.open(out_path.as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
