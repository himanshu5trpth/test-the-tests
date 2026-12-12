"""Isolated sandbox mutation runner supporting stdlib unittest and optional pytest."""

from __future__ import annotations

import ast
import concurrent.futures
import hashlib
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable

from .advisor import enrich_survivors
from .baseline import compare_with_baseline
from .models import BaselineTestResult, Mutant, ScanReport, verdict_for_score
from .mutator import (
    SKIP_DIRS,
    CandidateMutant,
    discover_python_targets,
    generate_mutants,
    get_git_diff_lines,
)


def detect_adapters() -> dict[str, bool]:
    """Check whether optional pytest or mutmut adapters are installed."""
    return {
        "pytest": importlib.util.find_spec("pytest") is not None or shutil.which("pytest") is not None,
        "mutmut": importlib.util.find_spec("mutmut") is not None or shutil.which("mutmut") is not None,
        "git": shutil.which("git") is not None,
    }


def resolve_tests_path(target_path: Path, explicit_tests: str | None) -> Path:
    """Resolve the test file or directory associated with target_path."""
    if explicit_tests:
        tp = Path(explicit_tests)
        if not tp.exists():
            raise FileNotFoundError(f"Tests path not found: {tp}")
        return tp

    base_dir = target_path.parent if target_path.is_file() else target_path
    tests_dir = base_dir / "tests"
    if tests_dir.is_dir():
        return tests_dir

    # Check if there are test_*.py files directly inside base_dir
    direct_tests = sorted(base_dir.glob("test_*.py"))
    if direct_tests:
        return base_dir

    # Check parent/tests when targeting src/ or a file inside src/
    for parent in base_dir.parents:
        cand = parent / "tests"
        if cand.is_dir():
            return cand
        if parent == parent.parent or len(str(parent)) < 4:
            break

    return base_dir


def resolve_project_root(target_path: Path, tests_path: Path) -> Path:
    """Find common ancestor directory covering both target and tests."""
    t_dir = (target_path.parent if target_path.is_file() else target_path).resolve()
    u_dir = (tests_path.parent if tests_path.is_file() else tests_path).resolve()
    try:
        common = Path(os.path.commonpath([str(t_dir), str(u_dir)]))
        return common
    except ValueError:
        return t_dir


def detect_test_runner(tests_path: Path, project_root: Path, preferred: str | None = None) -> str:
    """Use unittest by default; switch to pytest when installed and test style uses pytest."""
    adapters = detect_adapters()
    if preferred == "pytest":
        if not adapters["pytest"]:
            raise RuntimeError("pytest was requested, but pytest is not installed in this environment.")
        return "pytest"
    if preferred == "unittest":
        return "unittest"

    if not adapters["pytest"]:
        return "unittest"

    # Inspect test files to see if pytest fixtures/plain assert without unittest.TestCase are used
    test_files = [tests_path] if tests_path.is_file() else sorted(tests_path.rglob("test_*.py"))
    uses_unittest = False
    uses_pytest = False
    for tf in test_files[:20]:
        txt = tf.read_text(encoding="utf-8", errors="replace")
        if "unittest.TestCase" in txt or "import unittest" in txt:
            uses_unittest = True
        if "import pytest" in txt or "@pytest." in txt:
            uses_pytest = True
    if uses_pytest and not uses_unittest:
        return "pytest"
    if not uses_unittest and (project_root / "pytest.ini").is_file():
        return "pytest"
    return "unittest"


def _copy_workspace_to_sandbox(project_root: Path, sandbox_root: Path) -> None:
    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for n in names:
            if n in SKIP_DIRS or n.endswith(".pyc") or n.endswith(".pyo"):
                ignored.add(n)
        return ignored

    shutil.copytree(project_root, sandbox_root, ignore=_ignore, dirs_exist_ok=True)


def _discover_test_files(tests_root: Path) -> list[Path]:
    if tests_root.is_file():
        return [tests_root]
    found: list[Path] = []
    for root, dirs, names in os.walk(tests_root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            if (name.startswith("test_") or name.endswith("_test.py")) and name.endswith(".py"):
                found.append(Path(root) / name)
    return found


def map_tests_to_functions(
    target_files: list[Path],
    tests_root: Path,
    project_root: Path,
) -> dict[str, list[Path]]:
    """Map target symbols (`file_stem` and `function_name`) to test files referencing them."""
    test_files = _discover_test_files(tests_root)
    symbol_map: dict[str, list[Path]] = {}
    test_tokens: list[tuple[Path, set[str], str]] = []

    for tf in test_files:
        text = tf.read_text(encoding="utf-8", errors="replace")
        tokens: set[str] = set()
        try:
            tree = ast.parse(text, filename=str(tf))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    tokens.add(node.id)
                elif isinstance(node, ast.Attribute):
                    tokens.add(node.attr)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        tokens.update(node.module.split("."))
                    for alias in node.names:
                        tokens.add(alias.name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        tokens.update(alias.name.split("."))
        except SyntaxError:
            tokens.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
        test_tokens.append((tf, tokens, text))

    for src in target_files:
        stem = src.stem
        try:
            rel_src = src.resolve().relative_to(project_root.resolve()).as_posix()
        except ValueError:
            rel_src = src.name
        matched_for_file: list[Path] = []
        for tf, tokens, _ in test_tokens:
            if stem in tokens:
                matched_for_file.append(tf)
        symbol_map[rel_src] = matched_for_file

        try:
            tree = ast.parse(src.read_text(encoding="utf-8"), filename=str(src))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_hits = [tf for tf, tokens, _ in test_tokens if node.name in tokens]
                    if fn_hits:
                        symbol_map[f"{rel_src}:{node.name}"] = fn_hits
        except SyntaxError:
            pass

    return symbol_map


def _build_test_command(
    runner: str,
    sandbox_root: Path,
    sandbox_tests: Path,
    specific_test_files: list[Path] | None = None,
) -> list[str]:
    if runner == "pytest":
        if specific_test_files:
            return [sys.executable, "-m", "pytest", "-q", *[str(p) for p in specific_test_files]]
        return [sys.executable, "-m", "pytest", "-q", str(sandbox_tests)]

    # stdlib unittest
    if specific_test_files and len(specific_test_files) == 1:
        tf = specific_test_files[0]
        return [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            str(tf.parent),
            "-t",
            str(sandbox_root),
            "-p",
            tf.name,
            "-v",
        ]
    if sandbox_tests.is_file():
        return [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            str(sandbox_tests.parent),
            "-t",
            str(sandbox_root),
            "-p",
            sandbox_tests.name,
            "-v",
        ]
    return [
        sys.executable,
        "-m",
        "unittest",
        "discover",
        "-s",
        str(sandbox_tests),
        "-t",
        str(sandbox_root),
        "-v",
    ]


def _parse_test_count(runner: str, stdout: str, stderr: str) -> int:
    combined = f"{stdout}\n{stderr}"
    if runner == "pytest":
        m = re.search(r"(\d+)\s+(?:passed|failed|error)", combined)
        if m:
            return sum(int(x) for x in re.findall(r"(\d+)\s+(?:passed|failed|skipped|error)", combined))
    m = re.search(r"Ran\s+(\d+)\s+test", combined)
    return int(m.group(1)) if m else 0


def _extract_failure_reason(stdout: str, stderr: str) -> str:
    combined = (stderr or "") + "\n" + (stdout or "")
    for line in combined.splitlines():
        s = line.strip()
        if any(tok in s for tok in ("AssertionError", "FAIL:", "ERROR:", "ValueError", "TypeError", "ZeroDivisionError", "KeyError", "Exception")):
            return s[:160]
    for line in reversed(combined.splitlines()):
        s = line.strip()
        if s:
            return s[:160]
    return "Test suite exited non-zero"


def _run_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: float,
    extra_pythonpath: list[Path],
) -> tuple[int, str, str, float, bool]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    pp_parts = [str(p) for p in extra_pythonpath]
    if env.get("PYTHONPATH"):
        pp_parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        dt = (time.perf_counter() - t0) * 1000.0
        return proc.returncode, proc.stdout, proc.stderr, dt, False
    except subprocess.TimeoutExpired as err:
        dt = (time.perf_counter() - t0) * 1000.0
        out = err.stdout.decode("utf-8", errors="replace") if isinstance(err.stdout, bytes) else (err.stdout or "")
        err_s = err.stderr.decode("utf-8", errors="replace") if isinstance(err.stderr, bytes) else (err.stderr or "")
        return -1, out, err_s, dt, True


def _clear_pycache_for(file_path: Path) -> None:
    pycache = file_path.parent / "__pycache__"
    if pycache.is_dir():
        shutil.rmtree(pycache, ignore_errors=True)


_TRACE_BASELINE_DRIVER = """
import json, os, sys, trace
from pathlib import Path

runner, sandbox_root, sandbox_tests, targets_json, out_json = sys.argv[1:6]
target_map = json.loads(Path(targets_json).read_text(encoding="utf-8"))
norm_to_rel = {os.path.normcase(os.path.realpath(p)): rel for rel, p in target_map.items()}

def _run():
    if runner == "pytest":
        import pytest
        return int(pytest.main(["-q", sandbox_tests]))
    import unittest
    tests_p = Path(sandbox_tests)
    if tests_p.is_file():
        suite = unittest.defaultTestLoader.discover(
            str(tests_p.parent), pattern=tests_p.name, top_level_dir=sandbox_root
        )
    else:
        suite = unittest.defaultTestLoader.discover(sandbox_tests, top_level_dir=sandbox_root)
    res = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1

tracer = trace.Trace(count=1, trace=0)
rc = 1
try:
    rc = tracer.runfunc(_run)
finally:
    covered = {rel: set() for rel in target_map}
    for (fname, lineno), count in tracer.results().counts.items():
        if count > 0:
            rel = norm_to_rel.get(os.path.normcase(os.path.realpath(fname)))
            if rel is not None:
                covered[rel].add(int(lineno))
    Path(out_json).write_text(
        json.dumps({rel: sorted(lines) for rel, lines in covered.items()}),
        encoding="utf-8",
    )
raise SystemExit(rc)
""".strip()


def _is_candidate_covered(
    cand: CandidateMutant,
    covered_lines: dict[str, set[int]] | None,
) -> bool:
    """Return True if baseline coverage data is unavailable or includes ``cand.line``."""
    if covered_lines is None:
        return True
    lines = covered_lines.get(cand.rel_path)
    return lines is not None and cand.line in lines


def _snapshot_cache_path(target_resolved: Path) -> Path:
    digest = hashlib.sha256(str(target_resolved).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / "ttt_snapshots" / f"{digest}.json"


def load_cached_snapshot(target_path: Path) -> dict | None:
    p = _snapshot_cache_path(target_path.resolve())
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_cached_snapshot(target_path: Path, report: ScanReport) -> None:
    p = _snapshot_cache_path(target_path.resolve())
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")


def _prepare_sandbox_env(
    sandbox_root: Path,
    project_root: Path,
    rel_tests: Path,
    target_files: list[Path],
) -> tuple[Path, Path, list[Path]]:
    sandbox_tests = sandbox_root / rel_tests
    extra_pp = [sandbox_root]
    src_dir = sandbox_root / "src"
    if src_dir.is_dir():
        extra_pp.insert(0, src_dir)
    for tf in target_files:
        rel_parent = tf.resolve().parent.relative_to(project_root)
        cand_dir = sandbox_root / rel_parent
        if cand_dir not in extra_pp:
            extra_pp.append(cand_dir)
    return sandbox_root, sandbox_tests, extra_pp


def _execute_mutant_in_sandbox(
    *,
    mid: str,
    cand: CandidateMutant,
    project_root: Path,
    sandbox_root: Path,
    sandbox_tests: Path,
    extra_pp: list[Path],
    mapped_orig: list[Path],
    mapped_names: list[str],
    runner: str,
    timeout: float,
    baseline_tests_run: int,
) -> Mutant:
    sandbox_mapped: list[Path] | None = None
    if mapped_orig:
        sandbox_mapped = [sandbox_root / p.resolve().relative_to(project_root) for p in mapped_orig]

    sandbox_file = sandbox_root / cand.file.resolve().relative_to(project_root)
    original_text = sandbox_file.read_text(encoding="utf-8")
    try:
        sandbox_file.write_text(cand.mutated_source, encoding="utf-8")
        _clear_pycache_for(sandbox_file)
        cmd = _build_test_command(runner, sandbox_root, sandbox_tests, sandbox_mapped)
        m_rc, m_out, m_err, m_ms, m_to = _run_subprocess(
            cmd,
            cwd=sandbox_root,
            timeout=timeout,
            extra_pythonpath=extra_pp,
        )
    finally:
        sandbox_file.write_text(original_text, encoding="utf-8")
        _clear_pycache_for(sandbox_file)

    if m_to:
        status = "TIMEOUT"
        reason = f"Test execution timed out after {timeout:.1f}s (possible infinite loop)."
    elif m_rc != 0:
        status = "KILLED"
        reason = _extract_failure_reason(m_out, m_err)
    elif cand.equivalent_hint:
        status = "UNKNOWN"
        reason = cand.equivalent_hint
    else:
        status = "SURVIVED"
        tested_count = _parse_test_count(runner, m_out, m_err) or baseline_tests_run
        reason = f"All {tested_count} executed test(s) still passed with mutated logic."

    return Mutant(
        id=mid,
        file=cand.rel_path,
        function=cand.function,
        line=cand.line,
        col=cand.col,
        operator=cand.operator,
        original=cand.original,
        mutated=cand.mutated,
        diff=cand.diff,
        status=status,
        reason=reason,
        duration_ms=round(m_ms, 2),
        matched_tests=mapped_names,
    )


def run_mutation_scan(
    target: str | Path,
    *,
    tests: str | None = None,
    operators: Iterable[str] | None = None,
    max_mutants: int = 80,
    timeout: float = 3.0,
    baseline_path: str | None = None,
    diff_only: bool = False,
    dry_run: bool = False,
    preferred_runner: str | None = None,
    save_snapshot: bool = True,
    skip_uncovered: bool = False,
    jobs: int = 1,
) -> ScanReport:
    """Run baseline tests and AST mutation testing inside an isolated temporary copy."""
    if jobs < 1:
        raise ValueError(f"jobs must be >= 1, got {jobs}")
    target_path = Path(target).resolve()
    if not target_path.exists():
        raise FileNotFoundError(f"Target path not found: {target_path}")

    tests_path = resolve_tests_path(target_path, tests).resolve()
    project_root = resolve_project_root(target_path, tests_path).resolve()
    runner = detect_test_runner(tests_path, project_root, preferred=preferred_runner)

    diff_lines: dict[str, set[int]] | None = None
    changed_files: list[str] = []
    if diff_only:
        diff_lines = get_git_diff_lines(project_root)
        changed_files = sorted(diff_lines.keys())

    target_files = discover_python_targets(
        target_path,
        tests_path=tests_path,
        diff_lines=diff_lines if diff_lines else None,
    )
    if diff_only and not diff_lines:
        target_files = []

    candidates: list[CandidateMutant] = generate_mutants(
        target_files,
        root_dir=project_root,
        operators=operators,
        max_mutants=max_mutants,
        diff_lines=diff_lines if diff_lines else None,
    )

    test_mapping = map_tests_to_functions(target_files, tests_path, project_root)
    arg_lookup = {
        f"{c.rel_path}:{c.function}": (c.context_args or [])
        for c in candidates
    }

    notes: list[str] = []
    if diff_only and not changed_files:
        notes.append("No uncommitted git diff hunks detected; 0 mutants generated.")

    if dry_run:
        dry_mutants: list[Mutant] = []
        for idx, cand in enumerate(candidates, start=1):
            m = Mutant(
                id=f"MUT-{idx:03d}",
                file=cand.rel_path,
                function=cand.function,
                line=cand.line,
                col=cand.col,
                operator=cand.operator,
                original=cand.original,
                mutated=cand.mutated,
                diff=cand.diff,
                status="INVALID" if cand.compile_error else ("UNKNOWN" if cand.equivalent_hint else "UNKNOWN"),
                reason=cand.compile_error or cand.equivalent_hint or "Dry-run preview (not executed)",
            )
            dry_mutants.append(m)
        baseline = BaselineTestResult(
            passed=True,
            runner=runner,
            tests_run=0,
            duration_ms=0.0,
            returncode=0,
        )
        counts = {
            "KILLED": 0,
            "SURVIVED": 0,
            "TIMEOUT": 0,
            "INVALID": sum(1 for m in dry_mutants if m.status == "INVALID"),
            "UNKNOWN": sum(1 for m in dry_mutants if m.status == "UNKNOWN"),
            "TOTAL": len(dry_mutants),
            "EFFECTIVE": 0,
        }
        return ScanReport(
            target=str(target_path),
            tests_root=str(tests_path),
            runner=runner,
            baseline=baseline,
            files_scanned=len(target_files),
            mutants=dry_mutants,
            kill_score=0,
            verdict="Dry-Run Preview",
            verdict_quip="Generated mutants in memory without executing subprocess tests.",
            counts=counts,
            diff_mode=diff_only,
            changed_files=changed_files,
            dry_run=True,
            notes=notes,
        )

    mutants: list[Mutant] = []
    with tempfile.TemporaryDirectory(prefix="ttt_morgue_") as tmp:
        sandbox_root = Path(tmp) / "repo"
        _copy_workspace_to_sandbox(project_root, sandbox_root)

        rel_tests = tests_path.relative_to(project_root)
        sandbox_root, sandbox_tests, extra_pp = _prepare_sandbox_env(
            sandbox_root, project_root, rel_tests, target_files
        )

        covered_lines: dict[str, set[int]] | None = None
        if skip_uncovered:
            target_map: dict[str, str] = {}
            resolved_root = project_root.resolve()
            for tf in target_files:
                resolved_tf = tf.resolve()
                try:
                    rel_tf = resolved_tf.relative_to(resolved_root).as_posix()
                except ValueError:
                    rel_tf = tf.name
                target_map[rel_tf] = str(sandbox_root / resolved_tf.relative_to(resolved_root))
            targets_json = Path(tmp) / "trace_targets.json"
            trace_out = Path(tmp) / "trace_cov.json"
            targets_json.write_text(json.dumps(target_map), encoding="utf-8")
            base_cmd = [
                sys.executable,
                "-c",
                _TRACE_BASELINE_DRIVER,
                runner,
                str(sandbox_root),
                str(sandbox_tests),
                str(targets_json),
                str(trace_out),
            ]
            rc, out, err, base_ms, timed_out = _run_subprocess(
                base_cmd,
                cwd=sandbox_root,
                timeout=max(timeout * 4.0, 10.0),
                extra_pythonpath=extra_pp,
            )
            if trace_out.is_file():
                try:
                    raw_cov = json.loads(trace_out.read_text(encoding="utf-8"))
                    covered_lines = {k: set(v) for k, v in raw_cov.items()}
                except Exception:
                    covered_lines = None
        else:
            base_cmd = _build_test_command(runner, sandbox_root, sandbox_tests)
            rc, out, err, base_ms, timed_out = _run_subprocess(
                base_cmd,
                cwd=sandbox_root,
                timeout=max(timeout * 4.0, 10.0),
                extra_pythonpath=extra_pp,
            )
        tests_run = _parse_test_count(runner, out, err)
        base_passed = (rc == 0) and not timed_out and tests_run > 0
        base_err = ""
        if timed_out:
            base_err = f"Baseline test suite timed out after {max(timeout * 4.0, 10.0):.1f}s"
        elif rc != 0:
            base_err = _extract_failure_reason(out, err)
        elif tests_run == 0:
            base_err = "Baseline discovered 0 tests. Pass --tests pointing to your test file or directory."

        baseline = BaselineTestResult(
            passed=base_passed,
            runner=runner,
            tests_run=tests_run,
            duration_ms=round(base_ms, 2),
            returncode=rc,
            stdout=out,
            stderr=err,
            error=base_err,
        )

        if not baseline.passed:
            verdict, quip = verdict_for_score(0, baseline_passed=False)
            return ScanReport(
                target=str(target_path),
                tests_root=str(tests_path),
                runner=runner,
                baseline=baseline,
                files_scanned=len(target_files),
                mutants=[],
                kill_score=0,
                verdict=verdict,
                verdict_quip=quip,
                counts={"KILLED": 0, "SURVIVED": 0, "TIMEOUT": 0, "INVALID": 0, "UNKNOWN": 0, "TOTAL": 0, "EFFECTIVE": 0},
                diff_mode=diff_only,
                changed_files=changed_files,
                notes=[baseline.error],
            )

        if covered_lines is not None:
            candidates = sorted(
                candidates,
                key=lambda c: 0 if _is_candidate_covered(c, covered_lines) else 1,
            )

        skipped_uncovered = 0
        ordered_results: list[Mutant | None] = [None] * len(candidates)
        pending_tasks: list[tuple[int, str, CandidateMutant, list[Path], list[str]]] = []

        for pos, cand in enumerate(candidates):
            mid = f"MUT-{pos + 1:03d}"
            fn_short = cand.function.split(".")[-1]
            mapped_orig = (
                test_mapping.get(f"{cand.rel_path}:{fn_short}")
                or test_mapping.get(cand.rel_path)
                or []
            )
            mapped_names = [p.name for p in mapped_orig]

            if cand.compile_error:
                ordered_results[pos] = Mutant(
                    id=mid,
                    file=cand.rel_path,
                    function=cand.function,
                    line=cand.line,
                    col=cand.col,
                    operator=cand.operator,
                    original=cand.original,
                    mutated=cand.mutated,
                    diff=cand.diff,
                    status="INVALID",
                    reason=cand.compile_error,
                    matched_tests=mapped_names,
                )
                continue

            if not _is_candidate_covered(cand, covered_lines):
                if cand.equivalent_hint:
                    status = "UNKNOWN"
                    reason = cand.equivalent_hint
                else:
                    status = "SURVIVED"
                    reason = (
                        f"SURVIVED (uncovered line): line {cand.line} had zero test execution "
                        "during baseline trace."
                    )
                    skipped_uncovered += 1
                ordered_results[pos] = Mutant(
                    id=mid,
                    file=cand.rel_path,
                    function=cand.function,
                    line=cand.line,
                    col=cand.col,
                    operator=cand.operator,
                    original=cand.original,
                    mutated=cand.mutated,
                    diff=cand.diff,
                    status=status,
                    reason=reason,
                    duration_ms=0.0,
                    matched_tests=mapped_names,
                )
                continue

            pending_tasks.append((pos, mid, cand, mapped_orig, mapped_names))

        worker_count = min(jobs, len(pending_tasks))
        if worker_count <= 1:
            for pos, mid, cand, mapped_orig, mapped_names in pending_tasks:
                ordered_results[pos] = _execute_mutant_in_sandbox(
                    mid=mid,
                    cand=cand,
                    project_root=project_root,
                    sandbox_root=sandbox_root,
                    sandbox_tests=sandbox_tests,
                    extra_pp=extra_pp,
                    mapped_orig=mapped_orig,
                    mapped_names=mapped_names,
                    runner=runner,
                    timeout=timeout,
                    baseline_tests_run=baseline.tests_run,
                )
        else:
            slot_queue: queue.Queue[tuple[Path, Path, list[Path]]] = queue.Queue()
            slot_queue.put((sandbox_root, sandbox_tests, extra_pp))
            for slot_idx in range(1, worker_count):
                worker_root = Path(tmp) / f"worker_{slot_idx}" / "repo"
                shutil.copytree(sandbox_root, worker_root)
                slot_queue.put(_prepare_sandbox_env(worker_root, project_root, rel_tests, target_files))

            def _run_in_slot(
                mid: str,
                cand: CandidateMutant,
                mapped_orig: list[Path],
                mapped_names: list[str],
            ) -> Mutant:
                w_root, w_tests, w_pp = slot_queue.get()
                try:
                    return _execute_mutant_in_sandbox(
                        mid=mid,
                        cand=cand,
                        project_root=project_root,
                        sandbox_root=w_root,
                        sandbox_tests=w_tests,
                        extra_pp=w_pp,
                        mapped_orig=mapped_orig,
                        mapped_names=mapped_names,
                        runner=runner,
                        timeout=timeout,
                        baseline_tests_run=baseline.tests_run,
                    )
                finally:
                    slot_queue.put((w_root, w_tests, w_pp))

            with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
                futures = [
                    (pos, pool.submit(_run_in_slot, mid, cand, mapped_orig, mapped_names))
                    for pos, mid, cand, mapped_orig, mapped_names in pending_tasks
                ]
                for pos, fut in futures:
                    ordered_results[pos] = fut.result()

        mutants = [m for m in ordered_results if m is not None]

    if skipped_uncovered > 0:
        notes.append(
            f"Coverage trace skipped {skipped_uncovered} mutant(s) on uncovered lines (0 subprocesses spawned)."
        )

    enrich_survivors(mutants, runner=runner, arg_lookup=arg_lookup)

    killed = sum(1 for m in mutants if m.status == "KILLED")
    survived = sum(1 for m in mutants if m.status == "SURVIVED")
    timeouts = sum(1 for m in mutants if m.status == "TIMEOUT")
    invalid = sum(1 for m in mutants if m.status == "INVALID")
    unknown = sum(1 for m in mutants if m.status == "UNKNOWN")
    effective = killed + survived
    kill_score = round((100.0 * killed) / effective) if effective > 0 else 100

    counts = {
        "KILLED": killed,
        "SURVIVED": survived,
        "TIMEOUT": timeouts,
        "INVALID": invalid,
        "UNKNOWN": unknown,
        "TOTAL": len(mutants),
        "EFFECTIVE": effective,
    }
    verdict, quip = verdict_for_score(kill_score, baseline_passed=True)

    report = ScanReport(
        target=str(target_path),
        tests_root=str(tests_path),
        runner=runner,
        baseline=baseline,
        files_scanned=len(target_files),
        mutants=mutants,
        kill_score=kill_score,
        verdict=verdict,
        verdict_quip=quip,
        counts=counts,
        diff_mode=diff_only,
        changed_files=changed_files,
        notes=notes,
    )

    if baseline_path:
        report.baseline_diff = compare_with_baseline(report, Path(baseline_path))

    if save_snapshot and not dry_run:
        save_cached_snapshot(target_path, report)

    return report
