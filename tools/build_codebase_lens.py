#!/usr/bin/env python3
"""Clone public Servil Software Factory repositories and build site/codebase-lens/index.html.

Human-only codebase shape & size observability (strictly outside CI gates,
ratchets, and agent workflows). Only explicitly listed PUBLIC repositories are
cloned (never private repos such as `ops` or `mac-runner`).
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile

import codebase_lens as cl

ORG = "servil-software-factory"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "codebase-lens" / "index.html"

# Explicit public-only allowlist: (repo name, active branch).
PUBLIC_REPOS: tuple[tuple[str, str], ...] = (
    ("BLAKE3", "next"),
    ("b3sum", "main"),
    ("bench-hashes", "next"),
    ("git-bolt", "main"),
    ("blincs", "main"),
    ("cargo-causal", "main"),
    (".github", "main"),
    ("symmetric-cryptography-survey", "main"),
)


def main() -> int:
    reports = []
    with tempfile.TemporaryDirectory(prefix="ssf-lens-") as td:
        tmp = Path(td)
        for name, branch in PUBLIC_REPOS:
            url = f"https://github.com/{ORG}/{name}.git"
            dest = tmp / name
            subprocess.run(
                ["git", "clone", "--quiet", "--single-branch", "--branch", branch, "--bare", url, str(dest)],
                check=True,
            )
            reports.append(
                cl.scan_repo(
                    name,
                    dest,
                    f"refs/heads/{branch}",
                    history_points=14,
                    repo_url=f"https://github.com/{ORG}/{name}",
                )
            )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(cl.render_html(reports), encoding="utf-8")
    print(f"build_codebase_lens: wrote {OUT} ({OUT.stat().st_size:,} bytes, {len(reports)} public repos)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
