"""Comprehensive unit tests for Test the Tests (`ttt`)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TESTS_DIR.parent

# Locate ttt.py in either gh layout (ttt/scripts or skills/ttt/scripts) or raw layout (src)
CANDIDATE_SRC_DIRS = [
    PROJECT_ROOT / "src",
    PROJECT_ROOT / "test-the-tests" / "scripts",
    PROJECT_ROOT / "skills" / "ttt" / "scripts",
]
for cand in CANDIDATE_SRC_DIRS:
    if (cand / "ttt.py").is_file():
        if str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
        break

import ttt  # noqa: E402
from engine import runner as engine_runner  # noqa: E402
from engine.adapters import import_external_report  # noqa: E402
from engine.models import DEFAULT_OPERATORS  # noqa: E402
from engine.mutator import generate_mutants  # noqa: E402
from engine.runner import run_mutation_scan  # noqa: E402


def _sha256_tree(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for p in sorted(root.rglob("*.py")):
        hashes[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


class TestMutatorOperators(unittest.TestCase):
    def test_all_default_operators_generate_mutants(self) -> None:
        sample = '''
def _noop(fn):
    return fn

@_noop
def check(a: int, b: int, flag: bool = True, items: list[int] | None = None) -> int:
    data = items[1:] if items else []
    if not flag and a < 10:
        raise ValueError("bad")
    if a == b or a in data:
        try:
            x = a + 1
        except RuntimeError:
            x = 0
        return x
    return a * 2

async def fetch_first(coro) -> int:
    return await coro()
'''
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.py"
            p.write_text(sample, encoding="utf-8")
            muts = generate_mutants([p], root_dir=Path(tmp), max_mutants=200)
            ops = {m.operator for m in muts}
            for expected in DEFAULT_OPERATORS:
                self.assertIn(expected, ops, f"Missing operator {expected}")
            for m in muts:
                self.assertEqual(m.compile_error, "", f"Mutant failed compile(): {m.operator} {m.original}->{m.mutated}")

    def test_await_slice_and_default_arg_mutants_generate_and_are_killed(self) -> None:
        src = '''
async def _double(n: int) -> int:
    return n * 2

async def load_tail(items: list[int], include_extra: bool = True) -> list[int]:
    tail = items[1:]
    if include_extra:
        tail = tail + [await _double(items[0])]
    return tail
'''
        test_src = '''
import asyncio
import unittest
from sample_async import load_tail

class TestSampleAsync(unittest.TestCase):
    def test_load_tail_defaults_and_slicing(self) -> None:
        self.assertEqual(asyncio.run(load_tail([3, 4, 5])), [4, 5, 6])
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_path = root / "sample_async.py"
            test_path = root / "test_sample_async.py"
            src_path.write_text(src, encoding="utf-8")
            test_path.write_text(test_src, encoding="utf-8")

            muts = generate_mutants(
                [src_path],
                root_dir=root,
                operators=("await_strip", "slice_boundary", "default_arg_flip"),
                max_mutants=50,
            )
            by_op = {m.operator: m for m in muts}
            self.assertEqual(set(by_op), {"await_strip", "slice_boundary", "default_arg_flip"})
            self.assertEqual(by_op["slice_boundary"].original, "1")
            self.assertEqual(by_op["slice_boundary"].mutated, "0")
            self.assertEqual(by_op["default_arg_flip"].original, "True")
            self.assertEqual(by_op["default_arg_flip"].mutated, "False")
            self.assertIn("await ", by_op["await_strip"].original)
            self.assertNotIn("await ", by_op["await_strip"].mutated)
            for m in muts:
                self.assertEqual(m.compile_error, "")

            report = run_mutation_scan(
                src_path,
                tests=str(test_path),
                operators=["await_strip", "slice_boundary", "default_arg_flip"],
                max_mutants=50,
                timeout=3.0,
                save_snapshot=False,
            )
            self.assertTrue(report.baseline.passed)
            self.assertEqual(report.counts["SURVIVED"], 0)
            self.assertGreaterEqual(report.counts["KILLED"], 3)

    def test_decorator_strip_generates_valid_mutants_and_is_killed(self) -> None:
        src = '''
def double_result(fn):
    def wrapped(*args, **kwargs):
        return fn(*args, **kwargs) * 2
    return wrapped

def mark_ready(cls):
    cls.ready = True
    return cls

@mark_ready
class Service:
    @staticmethod
    def ping() -> str:
        return "ok"

@double_result
def compute(n: int) -> int:
    return n + 1
'''
        test_src = '''
import unittest
from sample_dec import Service, compute

class TestSampleDec(unittest.TestCase):
    def test_decorators_take_effect(self) -> None:
        self.assertTrue(getattr(Service, "ready", False))
        self.assertEqual(Service().ping(), "ok")
        self.assertEqual(compute(3), 8)
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_path = root / "sample_dec.py"
            test_path = root / "test_sample_dec.py"
            src_path.write_text(src, encoding="utf-8")
            test_path.write_text(test_src, encoding="utf-8")

            muts = generate_mutants(
                [src_path],
                root_dir=root,
                operators=("decorator_strip",),
                max_mutants=20,
            )
            originals = {m.original for m in muts}
            self.assertEqual(originals, {"@mark_ready", "@staticmethod", "@double_result"})
            for m in muts:
                self.assertEqual(m.mutated, "")
                self.assertEqual(m.compile_error, "")

            report = run_mutation_scan(
                src_path,
                tests=str(test_path),
                operators=["decorator_strip"],
                max_mutants=20,
                timeout=3.0,
                save_snapshot=False,
            )
            self.assertTrue(report.baseline.passed)
            self.assertEqual(report.counts["SURVIVED"], 0)
            self.assertEqual(report.counts["KILLED"], 3)


class TestMutationRunnerAndFixtures(unittest.TestCase):
    def test_mirage_tax_has_surviving_mutants_and_never_modifies_source(self) -> None:
        demo_dir = PROJECT_ROOT / "examples" / "mirage-tax"
        before_hashes = _sha256_tree(demo_dir)
        report = run_mutation_scan(
            demo_dir / "tax_engine.py",
            tests=str(demo_dir / "test_tax.py"),
            max_mutants=60,
            timeout=3.0,
            save_snapshot=False,
        )
        after_hashes = _sha256_tree(demo_dir)
        self.assertEqual(before_hashes, after_hashes, "Original source files were modified!")
        self.assertTrue(report.baseline.passed)
        self.assertGreaterEqual(report.counts["SURVIVED"], 5)
        self.assertGreater(report.counts["KILLED"], 0)
        self.assertLess(report.kill_score, 90)

    def test_clean_module_control_fixture_passes_cleanly(self) -> None:
        clean_dir = PROJECT_ROOT / "examples" / "mirage-tax" / "clean_module"
        report = run_mutation_scan(clean_dir, max_mutants=40, timeout=3.0, save_snapshot=False)
        self.assertTrue(report.baseline.passed)
        self.assertEqual(report.counts["SURVIVED"], 0)
        self.assertEqual(report.kill_score, 100)

    def test_repaired_suite_improves_kill_score(self) -> None:
        demo_dir = PROJECT_ROOT / "examples" / "mirage-tax"
        weak = run_mutation_scan(
            demo_dir / "tax_engine.py",
            tests=str(demo_dir / "test_tax.py"),
            save_snapshot=False,
        )
        strong = run_mutation_scan(
            demo_dir / "tax_engine.py",
            tests=str(demo_dir / "repaired_test_tax.py"),
            save_snapshot=False,
        )
        self.assertGreater(strong.kill_score, weak.kill_score)
        self.assertEqual(strong.counts["SURVIVED"], 0)

    def test_timeout_unknown_and_invalid_classification(self) -> None:
        src = '''
import logging

class Box:
    def __init__(self, v: int) -> None:
        self.v = v

    def __repr__(self) -> str:
        return "Box(" + str(self.v) + ")"

def spin_until_zero(n: int) -> int:
    unused_note = 42
    logging.debug("spinning")
    total = 0
    while n > 0:
        total += n
        n -= 1
    return total
'''
        test_src = '''
import unittest
from mod import Box, spin_until_zero

class TestMod(unittest.TestCase):
    def test_box_and_spin(self):
        b = Box(3)
        self.assertEqual(b.v, 3)
        self.assertEqual(spin_until_zero(3), 6)
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text(src, encoding="utf-8")
            (root / "test_mod.py").write_text(test_src, encoding="utf-8")
            report = run_mutation_scan(
                root / "mod.py",
                tests=str(root / "test_mod.py"),
                max_mutants=60,
                timeout=0.5,
                save_snapshot=False,
            )
            statuses = {m.status for m in report.mutants}
            self.assertIn("TIMEOUT", statuses, "Expected TIMEOUT from loop mutation `n -= 1` -> `n += 1`")
            self.assertIn("UNKNOWN", statuses, "Expected UNKNOWN from __repr__/logging/unused local")

    def test_baseline_failure_reported_honestly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            (root / "test_app.py").write_text(
                "import unittest\nfrom app import add\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(add(1, 2), 99)\n",
                encoding="utf-8",
            )
            report = run_mutation_scan(root, save_snapshot=False)
            self.assertFalse(report.baseline.passed)
            self.assertEqual(report.verdict, "Dead on Arrival")


class TestCliOptionsAndSubcommands(unittest.TestCase):
    def test_dry_run_does_not_write_files_or_execute_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "report.json"
            base_file = Path(tmp) / ".ttt" / "baseline.json"
            demo_dir = PROJECT_ROOT / "examples" / "mirage-tax" / "clean_module"
            rc = ttt.main(["scan", str(demo_dir), "--dry-run", "--format", "json", "--output", str(out_file)])
            self.assertEqual(rc, 0)
            self.assertFalse(out_file.exists())

            rc2 = ttt.main(["baseline", str(demo_dir), "--dry-run", "--dest", str(base_file)])
            self.assertEqual(rc2, 0)
            self.assertFalse(base_file.exists())

    def test_formats_and_config_and_fail_under(self) -> None:
        clean_dir = PROJECT_ROOT / "examples" / "mirage-tax" / "clean_module"
        mirage_dir = PROJECT_ROOT / "examples" / "mirage-tax"
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            html_out = tpath / "autopsy.html"
            sarif_out = tpath / "ttt.sarif"
            md_out = tpath / "report.md"
            cfg_file = tpath / "ttt.config.json"
            cfg_file.write_text(json.dumps({"max_mutants": 25, "timeout": 3.0}), encoding="utf-8")

            rc_html = ttt.main([
                "scan", str(mirage_dir / "tax_engine.py"),
                "--tests", str(mirage_dir / "test_tax.py"),
                "--config", str(cfg_file),
                "--format", "html",
                "--output", str(html_out),
            ])
            self.assertEqual(rc_html, 0)
            html_text = html_out.read_text(encoding="utf-8")
            self.assertIn("Mutation Autopsy Report", html_text)
            self.assertIn("SURVIVED", html_text)

            rc_sarif = ttt.main([
                "scan", str(mirage_dir / "tax_engine.py"),
                "--tests", str(mirage_dir / "test_tax.py"),
                "--format", "sarif",
                "--output", str(sarif_out),
            ])
            self.assertEqual(rc_sarif, 0)
            sarif_data = json.loads(sarif_out.read_text(encoding="utf-8"))
            self.assertEqual(sarif_data["version"], "2.1.0")
            self.assertGreater(len(sarif_data["runs"][0]["results"]), 0)

            rc_md = ttt.main(["scan", str(clean_dir), "--format", "markdown", "--output", str(md_out)])
            self.assertEqual(rc_md, 0)
            self.assertIn("Mutation Kill Score", md_out.read_text(encoding="utf-8"))

            rc_fail = ttt.main([
                "scan", str(mirage_dir / "tax_engine.py"),
                "--tests", str(mirage_dir / "test_tax.py"),
                "--fail-under", "99",
                "--quiet",
            ])
            self.assertEqual(rc_fail, 1)

    def test_baseline_ratchet_and_verify(self) -> None:
        mirage_dir = PROJECT_ROOT / "examples" / "mirage-tax"
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            base_json = tpath / ".ttt" / "baseline.json"
            before_json = tpath / "before.json"

            # Save baseline on clean_module (100/100)
            clean_copy = tpath / "proj"
            shutil.copytree(mirage_dir / "clean_module", clean_copy)
            rc_base = ttt.main(["baseline", str(clean_copy), "--dest", str(base_json)])
            self.assertEqual(rc_base, 0)
            self.assertTrue(base_json.is_file())

            # Weakening a test causes baseline ratchet to fail (exit 1)
            (clean_copy / "test_pricing.py").write_text(
                "import unittest\nfrom pricing import apply_discount\n"
                "class T(unittest.TestCase):\n    def test_smoke(self):\n        self.assertGreaterEqual(apply_discount(10, False), 0)\n",
                encoding="utf-8",
            )
            rc_ratchet = ttt.main(["scan", str(clean_copy), "--baseline", str(base_json), "--quiet"])
            self.assertEqual(rc_ratchet, 1)

            # Verify before/after on mirage-tax -> repaired_test_tax.py
            ttt.main([
                "scan", str(mirage_dir / "tax_engine.py"),
                "--tests", str(mirage_dir / "test_tax.py"),
                "--format", "json",
                "--output", str(before_json),
            ])
            verify_out = tpath / "verify.json"
            rc_ver = ttt.main([
                "verify", str(mirage_dir / "tax_engine.py"),
                "--tests", str(mirage_dir / "repaired_test_tax.py"),
                "--before", str(before_json),
                "--format", "json",
                "--output", str(verify_out),
            ])
            self.assertEqual(rc_ver, 0)
            ver_data = json.loads(verify_out.read_text(encoding="utf-8"))
            self.assertGreater(ver_data["verification"]["score_delta"], 0)
            self.assertGreater(ver_data["verification"]["newly_killed_count"], 0)

    def test_git_diff_mode(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git not installed")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
                encoding="utf-8",
            )
            (repo / "test_calc.py").write_text(
                "import unittest\nfrom calc import add, mul\n"
                "class T(unittest.TestCase):\n"
                "    def test_both(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
                "        self.assertEqual(mul(2, 3), 6)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "ttt@example.com"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "TTT"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

            # Modify only `mul` on line 5
            (repo / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b + 1\n",
                encoding="utf-8",
            )
            (repo / "test_calc.py").write_text(
                "import unittest\nfrom calc import add, mul\n"
                "class T(unittest.TestCase):\n"
                "    def test_both(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
                "        self.assertEqual(mul(2, 3), 7)\n",
                encoding="utf-8",
            )
            out_json = repo / "diff.json"
            rc = ttt.main(["diff", str(repo), "--format", "json", "--output", str(out_json)])
            self.assertEqual(rc, 0)
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(data["diff_mode"])
            self.assertTrue(all(m["line"] == 5 for m in data["mutants"]))

    def test_install_host_and_doctor_and_suggest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            for host in ("claude", "antigravity", "codex", "cursor"):
                rc = ttt.main(["install-host", host, "--workspace", str(ws)])
                self.assertEqual(rc, 0)
            self.assertTrue((ws / ".claude" / "skills" / "ttt" / "SKILL.md").is_file())
            self.assertTrue((ws / ".agents" / "skills" / "ttt" / "SKILL.md").is_file())
            self.assertTrue((ws / ".codex" / "skills" / "ttt" / "SKILL.md").is_file())
            self.assertTrue((ws / ".cursor" / "skills" / "ttt" / "SKILL.md").is_file())

            doc_json = ws / "doc.json"
            self.assertEqual(ttt.main(["doctor", "--format", "json", "--output", str(doc_json)]), 0)
            self.assertTrue(json.loads(doc_json.read_text(encoding="utf-8"))["demo_fixture"]["available"])

            mirage_dir = PROJECT_ROOT / "examples" / "mirage-tax"
            sug_rc = ttt.main([
                "suggest", str(mirage_dir / "tax_engine.py"),
                "--tests", str(mirage_dir / "test_tax.py"),
                "--max-mutants", "15",
            ])
            self.assertEqual(sug_rc, 0)

    def test_skip_uncovered_cuts_subprocesses_and_prioritizes_covered(self) -> None:
        src = '''
def covered_fn(x: int) -> int:
    if x > 0:
        return x + 1
    return 0

def uncovered_fn(y: int) -> int:
    if y > 10:
        return y * 2
    return y - 1
'''
        test_src = '''
import unittest
from mod import covered_fn

class TestMod(unittest.TestCase):
    def test_covered(self):
        self.assertEqual(covered_fn(5), 6)
        self.assertEqual(covered_fn(0), 0)
        self.assertEqual(covered_fn(-2), 0)
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text(src, encoding="utf-8")
            (root / "test_mod.py").write_text(test_src, encoding="utf-8")

            orig_run = engine_runner._run_subprocess
            full_calls = 0
            skipped_calls = 0

            def count_full(*args, **kwargs):
                nonlocal full_calls
                full_calls += 1
                return orig_run(*args, **kwargs)

            def count_skipped(*args, **kwargs):
                nonlocal skipped_calls
                skipped_calls += 1
                return orig_run(*args, **kwargs)

            with mock.patch.object(engine_runner, "_run_subprocess", side_effect=count_full):
                full_report = run_mutation_scan(
                    root / "mod.py",
                    tests=str(root / "test_mod.py"),
                    max_mutants=60,
                    save_snapshot=False,
                )

            with mock.patch.object(engine_runner, "_run_subprocess", side_effect=count_skipped):
                cov_report = run_mutation_scan(
                    root / "mod.py",
                    tests=str(root / "test_mod.py"),
                    max_mutants=60,
                    save_snapshot=False,
                    skip_uncovered=True,
                )

            self.assertTrue(cov_report.baseline.passed)
            self.assertLess(skipped_calls, full_calls)

            uncovered_muts = [m for m in cov_report.mutants if m.function == "uncovered_fn"]
            covered_muts = [m for m in cov_report.mutants if m.function == "covered_fn"]
            self.assertGreater(len(uncovered_muts), 0)
            self.assertGreater(len(covered_muts), 0)
            for m in uncovered_muts:
                self.assertEqual(m.status, "SURVIVED")
                self.assertIn("SURVIVED (uncovered line)", m.reason)
                self.assertEqual(m.duration_ms, 0.0)

            self.assertTrue(any(m.status == "KILLED" for m in covered_muts))
            self.assertEqual(skipped_calls, 1 + len(covered_muts))

            # Covered mutants must be scheduled ahead of uncovered mutants.
            first_uncovered_idx = next(
                i for i, m in enumerate(cov_report.mutants) if "SURVIVED (uncovered line)" in m.reason
            )
            last_covered_idx = max(
                i for i, m in enumerate(cov_report.mutants) if "SURVIVED (uncovered line)" not in m.reason
            )
            self.assertLess(last_covered_idx, first_uncovered_idx)
            self.assertTrue(any("uncovered lines" in note for note in cov_report.notes))

    def test_cli_skip_uncovered_on_scan_and_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text(
                "def hit(a):\n    return a + 1\n\ndef miss(b):\n    return b * 2\n",
                encoding="utf-8",
            )
            (root / "test_mod.py").write_text(
                "import unittest\nfrom mod import hit\n"
                "class T(unittest.TestCase):\n"
                "    def test_hit(self):\n"
                "        self.assertEqual(hit(2), 3)\n",
                encoding="utf-8",
            )
            scan_out = root / "scan.json"
            rc = ttt.main([
                "scan", str(root / "mod.py"),
                "--tests", str(root / "test_mod.py"),
                "--skip-uncovered",
                "--format", "json",
                "--output", str(scan_out),
            ])
            self.assertEqual(rc, 0)
            scan_data = json.loads(scan_out.read_text(encoding="utf-8"))
            miss_muts = [m for m in scan_data["mutants"] if m["function"] == "miss"]
            self.assertGreater(len(miss_muts), 0)
            self.assertTrue(all("SURVIVED (uncovered line)" in m["reason"] for m in miss_muts))

            if not shutil.which("git"):
                return
            subprocess.run(["git", "init"], cwd=str(root), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "ttt@example.com"], cwd=str(root), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "TTT"], cwd=str(root), capture_output=True, check=True)
            subprocess.run(["git", "add", "."], cwd=str(root), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), capture_output=True, check=True)

            (root / "mod.py").write_text(
                "def hit(a):\n    return a + 2\n\ndef miss(b):\n    return b * 3\n",
                encoding="utf-8",
            )
            (root / "test_mod.py").write_text(
                "import unittest\nfrom mod import hit\n"
                "class T(unittest.TestCase):\n"
                "    def test_hit(self):\n"
                "        self.assertEqual(hit(2), 4)\n",
                encoding="utf-8",
            )
            diff_out = root / "diff.json"
            rc_diff = ttt.main([
                "diff", str(root),
                "--skip-uncovered",
                "--format", "json",
                "--output", str(diff_out),
            ])
            self.assertEqual(rc_diff, 0)
            diff_data = json.loads(diff_out.read_text(encoding="utf-8"))
            self.assertTrue(diff_data["diff_mode"])
            diff_miss = [m for m in diff_data["mutants"] if m["function"] == "miss"]
            diff_hit = [m for m in diff_data["mutants"] if m["function"] == "hit"]
            self.assertGreater(len(diff_miss), 0)
            self.assertGreater(len(diff_hit), 0)
            self.assertTrue(all("SURVIVED (uncovered line)" in m["reason"] for m in diff_miss))
            self.assertTrue(any(m["status"] == "KILLED" for m in diff_hit))

    def test_parallel_jobs_matches_sequential_results_and_uses_isolated_sandboxes(self) -> None:
        demo_dir = PROJECT_ROOT / "examples" / "mirage-tax"
        seq = run_mutation_scan(
            demo_dir / "tax_engine.py",
            tests=str(demo_dir / "test_tax.py"),
            max_mutants=20,
            timeout=3.0,
            save_snapshot=False,
            jobs=1,
        )

        orig_run = engine_runner._run_subprocess
        observed_cwds: set[Path] = set()

        def track_cwds(*args, **kwargs):
            cwd = kwargs.get("cwd")
            if cwd is not None:
                observed_cwds.add(Path(cwd))
            return orig_run(*args, **kwargs)

        with mock.patch.object(engine_runner, "_run_subprocess", side_effect=track_cwds):
            par = run_mutation_scan(
                demo_dir / "tax_engine.py",
                tests=str(demo_dir / "test_tax.py"),
                max_mutants=20,
                timeout=3.0,
                save_snapshot=False,
                jobs=2,
            )

        self.assertTrue(seq.baseline.passed)
        self.assertTrue(par.baseline.passed)
        self.assertEqual(par.kill_score, seq.kill_score)
        self.assertEqual(par.counts, seq.counts)
        self.assertEqual(
            [(m.id, m.fingerprint(), m.status) for m in par.mutants],
            [(m.id, m.fingerprint(), m.status) for m in seq.mutants],
        )
        self.assertGreaterEqual(len(observed_cwds), 2, "Expected isolated temp sandbox directories per worker")

        with self.assertRaises(ValueError):
            run_mutation_scan(
                demo_dir / "tax_engine.py",
                tests=str(demo_dir / "test_tax.py"),
                save_snapshot=False,
                jobs=0,
            )

    def test_cli_jobs_flag_preserves_deterministic_json_and_sarif(self) -> None:
        demo_dir = PROJECT_ROOT / "examples" / "mirage-tax"
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            json_1 = tpath / "j1.json"
            json_2 = tpath / "j2.json"
            sarif_1 = tpath / "j1.sarif"
            sarif_2 = tpath / "j2.sarif"

            common = [
                "scan",
                str(demo_dir / "tax_engine.py"),
                "--tests",
                str(demo_dir / "test_tax.py"),
                "--max-mutants",
                "16",
            ]
            self.assertEqual(ttt.main([*common, "--jobs", "1", "--format", "json", "--output", str(json_1)]), 0)
            self.assertEqual(ttt.main([*common, "--jobs", "2", "--format", "json", "--output", str(json_2)]), 0)
            d1 = json.loads(json_1.read_text(encoding="utf-8"))
            d2 = json.loads(json_2.read_text(encoding="utf-8"))
            self.assertEqual(d1["kill_score"], d2["kill_score"])
            self.assertEqual(d1["counts"], d2["counts"])
            self.assertEqual(
                [(m["id"], m["fingerprint"], m["status"]) for m in d1["mutants"]],
                [(m["id"], m["fingerprint"], m["status"]) for m in d2["mutants"]],
            )

            self.assertEqual(ttt.main([*common, "--jobs", "1", "--format", "sarif", "--output", str(sarif_1)]), 0)
            self.assertEqual(ttt.main([*common, "--jobs", "2", "--format", "sarif", "--output", str(sarif_2)]), 0)
            s1 = json.loads(sarif_1.read_text(encoding="utf-8"))
            s2 = json.loads(sarif_2.read_text(encoding="utf-8"))
            self.assertEqual(s1["runs"][0]["results"], s2["runs"][0]["results"])

            self.assertEqual(ttt.main([*common, "--jobs", "0"]), 2)


class TestExternalCacheAdapters(unittest.TestCase):
    def test_import_mutmut_sqlite_and_v3_meta_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pricing.py").write_text(
                "def discount(price: int) -> int:\n"
                "    if price >= 100:\n"
                "        return price - 10\n"
                "    return price\n",
                encoding="utf-8",
            )
            db_path = root / ".mutmut-cache"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE sourcefile (id INTEGER PRIMARY KEY, filename TEXT, hash TEXT);
                CREATE TABLE line (id INTEGER PRIMARY KEY, sourcefile INTEGER, line TEXT, line_number INTEGER);
                CREATE TABLE mutant (id INTEGER PRIMARY KEY, line INTEGER, "index" INTEGER, tested_against_hash TEXT, status TEXT);
                INSERT INTO sourcefile VALUES (1, 'pricing.py', 'abc');
                INSERT INTO line VALUES (1, 1, '    if price >= 100:', 2);
                INSERT INTO line VALUES (2, 1, '        return price - 10', 3);
                INSERT INTO mutant VALUES (1, 1, 0, 'abc', 'ok_killed');
                INSERT INTO mutant VALUES (2, 2, 0, 'abc', 'bad_survived');
                INSERT INTO mutant VALUES (3, 2, 1, 'abc', 'bad_timeout');
                """
            )
            conn.commit()
            conn.close()

            report = import_external_report(db_path, source_root=root)
            self.assertEqual(report.runner, "mutmut")
            self.assertEqual(report.counts["KILLED"], 1)
            self.assertEqual(report.counts["SURVIVED"], 1)
            self.assertEqual(report.counts["TIMEOUT"], 1)
            self.assertEqual(report.kill_score, 50)
            survivor = next(m for m in report.mutants if m.status == "SURVIVED")
            self.assertEqual(survivor.function, "discount")
            self.assertGreater(survivor.risk_score, 0)
            self.assertTrue(survivor.suggested_assertion)

            html_out = root / "mutmut.html"
            sarif_out = root / "mutmut.sarif"
            sug_out = root / "mutmut_suggest.txt"
            self.assertEqual(
                ttt.main(["import", str(db_path), "--source-root", str(root), "--format", "html", "--output", str(html_out)]),
                0,
            )
            self.assertIn("Mutation Autopsy Report", html_out.read_text(encoding="utf-8"))
            self.assertEqual(
                ttt.main(["import", str(db_path), "--format", "sarif", "--output", str(sarif_out)]),
                0,
            )
            sarif = json.loads(sarif_out.read_text(encoding="utf-8"))
            self.assertEqual(sarif["version"], "2.1.0")
            self.assertEqual(len(sarif["runs"][0]["results"]), 1)
            self.assertEqual(
                ttt.main(["import", str(db_path), "--source-root", str(root), "--suggest", "--output", str(sug_out)]),
                0,
            )
            self.assertIn("Assertion Suggestions", sug_out.read_text(encoding="utf-8"))

            # mutmut v3 .meta directory covering real exit codes, source_span_by_key, and class-method keys
            v3_dir = root / "mutants"
            (v3_dir / "src").mkdir(parents=True)
            (v3_dir / "src" / "pricing.py.meta").write_text(
                json.dumps(
                    {
                        "exit_code_by_key": {
                            "pricing.x_discount__mutmut_1": 1,
                            "pricing.x_discount__mutmut_2": 3,
                            "pricing.x_discount__mutmut_3": 0,
                            "pricing.x\u01c1Calc\u01c1mul__mutmut_1": 36,
                            "x\u01c1Calc\u01c1mul__mutmut_2": 24,
                            "pricing.x\u01c1Calc\u01c1mul__mutmut_3": 152,
                            "pricing.x\u01c1Calc\u01c1mul__mutmut_4": 255,
                            "pricing.x\u01c1Calc\u01c1div__mutmut_1": 5,
                            "pricing.x\u01c1Calc\u01c1div__mutmut_2": 33,
                            "pricing.x\u01c1Calc\u01c1sub__mutmut_1": None,
                        },
                        "source_span_by_key": {
                            "pricing.x_discount__mutmut_1": [3, 8, 3, 22],
                            "pricing.x_discount__mutmut_3": [3, 15, 3, 25],
                            "pricing.x\u01c1Calc\u01c1mul__mutmut_1": [6, 11, 6, 18],
                        },
                    }
                ),
                encoding="utf-8",
            )
            v3_report = import_external_report(v3_dir, source="auto", source_root=root)
            by_key = {m.original: m for m in v3_report.mutants}
            self.assertEqual(by_key["pricing.x_discount__mutmut_1"].file, "src/pricing.py")
            self.assertEqual(by_key["pricing.x_discount__mutmut_1"].line, 3)
            self.assertEqual(by_key["pricing.x_discount__mutmut_1"].col, 8)
            self.assertEqual(by_key["pricing.x_discount__mutmut_1"].status, "KILLED")
            self.assertEqual(by_key["pricing.x_discount__mutmut_2"].status, "KILLED")
            self.assertEqual(by_key["pricing.x_discount__mutmut_2"].line, 1)
            self.assertEqual(by_key["pricing.x_discount__mutmut_3"].status, "SURVIVED")
            self.assertEqual(by_key["pricing.x_discount__mutmut_3"].file, "src/pricing.py")
            self.assertEqual(by_key["pricing.x_discount__mutmut_3"].line, 3)
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_1"].status, "TIMEOUT")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_1"].function, "Calc.mul")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_1"].file, "src/pricing.py")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_1"].line, 6)
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_1"].col, 11)
            self.assertEqual(by_key["x\u01c1Calc\u01c1mul__mutmut_2"].status, "TIMEOUT")
            self.assertEqual(by_key["x\u01c1Calc\u01c1mul__mutmut_2"].function, "Calc.mul")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_3"].status, "TIMEOUT")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1mul__mutmut_4"].status, "TIMEOUT")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1div__mutmut_1"].status, "SURVIVED")
            self.assertIn("no tests", by_key["pricing.x\u01c1Calc\u01c1div__mutmut_1"].reason)
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1div__mutmut_2"].status, "SURVIVED")
            self.assertIn("no tests", by_key["pricing.x\u01c1Calc\u01c1div__mutmut_2"].reason)
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1sub__mutmut_1"].status, "UNKNOWN")
            self.assertEqual(by_key["pricing.x\u01c1Calc\u01c1sub__mutmut_1"].function, "Calc.sub")
            self.assertIn("not checked", by_key["pricing.x\u01c1Calc\u01c1sub__mutmut_1"].reason)
            self.assertEqual(v3_report.counts["KILLED"], 2)
            self.assertEqual(v3_report.counts["SURVIVED"], 3)
            self.assertEqual(v3_report.counts["TIMEOUT"], 4)
            self.assertEqual(v3_report.counts["UNKNOWN"], 1)

            # Direct single .meta file import also strips the mutants/ prefix cleanly.
            single_report = import_external_report(v3_dir / "src" / "pricing.py.meta", source="mutmut")
            single_by_key = {m.original: m for m in single_report.mutants}
            self.assertEqual(single_by_key["pricing.x_discount__mutmut_3"].file, "src/pricing.py")
            self.assertEqual(single_by_key["pricing.x_discount__mutmut_3"].line, 3)

    def test_import_cosmic_ray_sqlite_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "math_ops.py").write_text(
                "def add(a: int, b: int) -> int:\n"
                "    return a + b\n",
                encoding="utf-8",
            )
            session_db = root / "session.sqlite"
            conn = sqlite3.connect(str(session_db))
            conn.executescript(
                """
                CREATE TABLE work_items (job_id TEXT PRIMARY KEY);
                CREATE TABLE mutation_specs (
                    job_id TEXT PRIMARY KEY,
                    module_path TEXT,
                    operator_name TEXT,
                    operator_args TEXT,
                    occurrence INTEGER,
                    start_pos_row INTEGER,
                    start_pos_col INTEGER,
                    end_pos_row INTEGER,
                    end_pos_col INTEGER,
                    definition_name TEXT
                );
                CREATE TABLE work_results (
                    job_id TEXT PRIMARY KEY,
                    worker_outcome TEXT,
                    output TEXT,
                    test_outcome TEXT,
                    diff TEXT
                );
                INSERT INTO work_items VALUES ('job-1'), ('job-2'), ('job-3'), ('job-4');
                INSERT INTO mutation_specs VALUES
                    ('job-1', 'math_ops.py', 'core/ReplaceAddWithSub', '{}', 0, 2, 11, 2, 16, 'add'),
                    ('job-2', 'math_ops.py', 'core/NumberReplacer', '{}', 0, 2, 11, 2, 16, NULL),
                    ('job-3', 'math_ops.py', 'core/BreakContinue', '{}', 0, 2, 4, 2, 10, 'add'),
                    ('job-4', 'math_ops.py', 'core/ExceptionReplacer', '{}', 0, 2, 4, 2, 10, 'add');
                INSERT INTO work_results VALUES
                    ('job-1', 'normal', '', 'killed', '--- a/math_ops.py\n+++ b/math_ops.py\n-    return a + b\n+    return a - b\n'),
                    ('job-2', 'normal', '', 'survived', '--- a/math_ops.py\n+++ b/math_ops.py\n-    return a + b\n+    return a + 1\n'),
                    ('job-3', 'timeout', '', 'incompetent', ''),
                    ('job-4', 'exception', 'syntax error', 'incompetent', '');
                """
            )
            conn.commit()
            conn.close()

            report = import_external_report(session_db, source="auto", source_root=root)
            self.assertEqual(report.runner, "cosmic-ray")
            self.assertEqual(report.counts["KILLED"], 1)
            self.assertEqual(report.counts["SURVIVED"], 1)
            self.assertEqual(report.counts["TIMEOUT"], 1)
            self.assertEqual(report.counts["INVALID"], 1)
            self.assertEqual(report.kill_score, 50)
            self.assertTrue(all(m.file == "math_ops.py" and m.line == 2 for m in report.mutants))
            survivor = next(m for m in report.mutants if m.status == "SURVIVED")
            self.assertEqual(survivor.function, "add")
            self.assertEqual(survivor.original, "return a + b")
            self.assertEqual(survivor.mutated, "return a + 1")

            self.assertEqual(
                ttt.main(["import", str(session_db), "--from", "cosmic-ray", "--fail-under", "80", "--quiet"]),
                1,
            )

    def test_import_corrupt_sqlite_reports_clean_cli_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corrupt_db = Path(tmp) / "corrupt.sqlite"
            corrupt_db.write_bytes(b"not a valid sqlite database file at all")

            for source in ("mutmut", "cosmic-ray", "auto"):
                with self.assertRaises(ValueError):
                    import_external_report(corrupt_db, source=source)

                stderr_buf = io.StringIO()
                with contextlib.redirect_stderr(stderr_buf):
                    rc = ttt.main(["import", str(corrupt_db), "--from", source])
                self.assertEqual(rc, 2)
                self.assertIn("Error:", stderr_buf.getvalue())


class TestSkillCopyParity(unittest.TestCase):
    def test_all_three_skill_copies_are_identical(self) -> None:
        copies = (
            PROJECT_ROOT / "test-the-tests",
            PROJECT_ROOT / "skills" / "ttt",
            PROJECT_ROOT / "skills" / "test-the-tests",
        )
        for copy_dir in copies:
            self.assertTrue(copy_dir.is_dir(), f"Missing skill copy: {copy_dir}")

        def snapshot(root: Path) -> dict[str, str]:
            files: dict[str, str] = {}
            for path in sorted(root.rglob("*")):
                if not path.is_file():
                    continue
                if "__pycache__" in path.parts or path.suffix == ".pyc":
                    continue
                files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
            return files

        baseline = snapshot(copies[0])
        self.assertGreater(len(baseline), 0)
        for other in copies[1:]:
            self.assertEqual(
                snapshot(other),
                baseline,
                f"Skill copy {other.relative_to(PROJECT_ROOT).as_posix()} diverged from test-the-tests/",
            )


if __name__ == "__main__":
    unittest.main()
