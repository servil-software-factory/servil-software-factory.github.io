"""Unit tests for ops/codebase_lens.py."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import codebase_lens as cl


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], env=_git_env(), check=True, capture_output=True)


class CodebaseLensTests(unittest.TestCase):
    def test_classification_separates_fv_proofs_from_python_glue_and_docs(self) -> None:
        cases = [
            ("src/lib.rs", "Production", "Rust"),
            ("src/security.rs", "Production", "Rust"),
            ("c/blake3_sme2_aarch64.S", "Production", "Assembly"),
            ("threads/src/lanes.rs", "Production", "Rust"),
            ("c2sp/BLAKE3/Blake3.lean", "FV — Proofs (Lean/Spec)", "Lean 4"),
            ("tools/verify/api/Guarantee.lean", "FV — Proofs (Lean/Spec)", "Lean 4"),
            ("tools/verify/api/check_public_coverage.py", "FV — Glue & Scripts", "Python"),
            ("tools/verify/quality_gate.py", "FV — Glue & Scripts", "Python"),
            ("tools/verify/api/README.md", "Documentation", "Markdown"),
            ("SECURITY.md", "Documentation", "Markdown"),
            ("LICENSE", "Documentation", "Other"),
            ("tools/verify/test_scorecard.py", "Tests & Benches", "Python"),
            ("tools/verify/api/core_complete_controls.py", "Tests & Benches", "Python"),
            (".github/workflows/ci.yml", "CI & Build", "Config / Data"),
            ("Cargo.toml", "CI & Build", "Config / Data"),
            ("tools/stack_budget.py", "Other Tools", "Python"),
        ]
        for path, want_cat, want_lang in cases:
            lang = cl.classify_language(path)
            cat = cl.classify_category(path, lang)
            self.assertEqual((cat, lang), (want_cat, want_lang), path)

    def test_scan_repo_annotated_tag_history1_and_escaping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            repo.mkdir()
            _git(repo, "init", "-q")
            (repo / "src").mkdir()
            (repo / "src" / "lib.rs").write_text("pub fn a() {}\npub fn b() {}", encoding="utf-8")  # no trailing LF -> 2 lines
            (repo / "empty.py").write_text("", encoding="utf-8")
            (repo / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
            (repo / "link.rs").symlink_to("src/lib.rs")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", "c1")

            (repo / "tools" / "verify" / "api").mkdir(parents=True)
            (repo / "tools" / "verify" / "api" / "glue.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
            (repo / "tools" / "verify" / "api" / "Spec.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", "c2")
            _git(repo, "tag", "-a", "v1.0.0", "-m", "annotated release tag")

            # Annotated tag resolves cleanly to commit date (not multi-line tag header) and --history 1 does not divide by zero.
            rep = cl.scan_repo("Demo <1>", repo, "v1.0.0", history_points=1)
            self.assertRegex(rep.commit_date, r"^\d{4}-\d{2}-\d{2}$")
            self.assertEqual(len(rep.history), 1)
            by_path = {f.path: f for f in rep.files}
            self.assertEqual(by_path["src/lib.rs"].lines, 2)
            self.assertEqual(by_path["empty.py"].lines, 0)
            self.assertNotIn("bin.dat", by_path)
            self.assertNotIn("link.rs", by_path)

            # Duplicate/special repo names get unique sanitized anchors and escaped HTML.
            out = Path(td) / "lens.html"
            rc = cl.main([
                "--out", str(out),
                "--history", "2",
                f"Demo <1>={repo}@HEAD",
                f"Demo <1>={repo}@v1.0.0",
            ])
            self.assertEqual(rc, 0)
            html_out = out.read_text(encoding="utf-8")
            self.assertIn("Demo &lt;1&gt;", html_out)
            self.assertNotIn("Demo <1>", html_out)
            self.assertIn('id="repo-demo-1"', html_out)
            self.assertIn('id="repo-demo-1-2"', html_out)
            # Interactive drill-down data payload & clickable triggers are safely embedded.
            self.assertIn('id="lens-data"', html_out)
            self.assertIn('data-cat="Production"', html_out)
            self.assertNotIn("</script><script>alert", html_out)
            # Script-breaking characters in file paths/repo names are escaped in JSON payload.
            rep_url = cl.scan_repo(
                "</script>",
                repo,
                "HEAD",
                history_points=0,
                repo_url="https://github.com/servil-software-factory/demo",
            )
            html_xss = cl.render_html([rep_url])
            self.assertIn("\\u003c/script\\u003e", html_xss)
            self.assertIn(f"https://github.com/servil-software-factory/demo/blob/{rep_url.full_sha}/src/lib.rs", html_xss)

    def test_large_batch_cat_file_does_not_deadlock(self) -> None:
        # 2,000 distinct blobs (> 80 KiB of OIDs) would deadlock synchronous stdin.write before stdout.read.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "many"
            repo.mkdir()
            _git(repo, "init", "-q")
            src = repo / "src"
            src.mkdir()
            for i in range(2000):
                (src / f"f{i:04d}.rs").write_text(f"// file {i}\npub const X{i}: u32 = {i};\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", "many")
            rep = cl.scan_repo("many", repo, "HEAD", history_points=0)
            self.assertEqual(len(rep.files), 2000)
            self.assertEqual(sum(f.lines for f in rep.files), 4000)


if __name__ == "__main__":
    unittest.main()
