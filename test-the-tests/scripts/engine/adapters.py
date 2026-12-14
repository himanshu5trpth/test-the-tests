"""Stdlib adapter bridge for importing mutmut and cosmic-ray caches into ScanReport."""

from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from typing import Any

from .advisor import enrich_survivors
from .models import BaselineTestResult, Mutant, ScanReport, verdict_for_score

_MUTMUT_STATUS_MAP: dict[str, str] = {
    "ok_killed": "KILLED",
    "killed": "KILLED",
    "bad_survived": "SURVIVED",
    "survived": "SURVIVED",
    "bad_timeout": "TIMEOUT",
    "timeout": "TIMEOUT",
    "ok_suspicious": "UNKNOWN",
    "suspicious": "UNKNOWN",
    "skipped": "UNKNOWN",
    "untested": "UNKNOWN",
    "not_checked": "UNKNOWN",
    "no_tests": "SURVIVED",
    "typecheck_failed": "INVALID",
    "segfault": "INVALID",
    "invalid": "INVALID",
}

_MUTMUT_V3_EXIT_STATUS: dict[int | None, str] = {
    1: "killed",
    3: "killed",
    0: "survived",
    5: "no tests",
    2: "check was interrupted by user",
    None: "not checked",
    33: "no tests",
    34: "skipped",
    35: "suspicious",
    36: "timeout",
    37: "caught by type check",
    -24: "timeout",
    24: "timeout",
    152: "timeout",
    255: "timeout",
    -11: "segfault",
    -9: "segfault",
}

_MUTMUT_V3_STATUS_TO_TTT: dict[str, str] = {
    "killed": "KILLED",
    "survived": "SURVIVED",
    "no tests": "SURVIVED",
    "timeout": "TIMEOUT",
    "not checked": "UNKNOWN",
    "skipped": "UNKNOWN",
    "suspicious": "UNKNOWN",
    "check was interrupted by user": "UNKNOWN",
    "segfault": "INVALID",
    "caught by type check": "INVALID",
}

_MUTMUT_CLASS_SEP = "\u01c1"


def _parse_mutmut_v3_function(key: str) -> str:
    """Extract function or `Class.method` name from a mutmut 3 mutant key."""
    base = key.split("__mutmut_", 1)[0]
    segment = base.rsplit(".", 1)[-1]
    if segment.startswith(f"x{_MUTMUT_CLASS_SEP}"):
        parts = [part for part in segment[2:].split(_MUTMUT_CLASS_SEP) if part]
        return ".".join(parts) if parts else "<module>"
    if segment.startswith("x_"):
        return segment[2:] or "<module>"
    return "<module>"


def _resolve_function_name(file_path: str, line_no: int, source_root: Path | None) -> str:
    """Best-effort enclosing function lookup via stdlib AST when source file exists."""
    if line_no <= 0:
        return "<module>"
    candidates = [Path(file_path)]
    if source_root is not None:
        candidates.insert(0, source_root / file_path)
    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            tree = ast.parse(cand.read_text(encoding="utf-8", errors="replace"), filename=str(cand))
        except (OSError, SyntaxError):
            return "<module>"
        best_name = "<module>"
        best_span = 10**9
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = getattr(node, "lineno", 0)
                end = getattr(node, "end_lineno", start) or start
                if start <= line_no <= end:
                    span = end - start
                    if span < best_span:
                        best_span = span
                        best_name = node.name
        return best_name
    return "<module>"


def _extract_diff_snippets(diff_text: str) -> tuple[str, str]:
    """Extract first removed/added code lines from a unified diff."""
    original = ""
    mutated = ""
    for raw in diff_text.splitlines():
        if raw.startswith("---") or raw.startswith("+++") or raw.startswith("@@"):
            continue
        if raw.startswith("-") and not original:
            original = raw[1:].strip()
        elif raw.startswith("+") and not mutated:
            mutated = raw[1:].strip()
        if original and mutated:
            break
    return original, mutated


def _sqlite_tables(db_path: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return {str(r[0]).lower() for r in rows}
    finally:
        conn.close()


def detect_cache_source(cache_path: str | Path) -> str:
    """Auto-detect whether `cache_path` is a mutmut or cosmic-ray cache."""
    p = Path(cache_path)
    if not p.exists():
        raise FileNotFoundError(f"External mutation cache not found: {p}")

    if p.is_dir():
        if (p / ".mutmut-cache").is_file() or any(p.rglob("*.meta")):
            return "mutmut"
        raise ValueError(f"Could not detect mutmut or cosmic-ray cache inside directory: {p}")

    if p.suffix == ".meta":
        return "mutmut"

    try:
        tables = _sqlite_tables(p)
    except sqlite3.DatabaseError as err:
        raise ValueError(f"Unsupported cache format at {p}: {err}") from err

    if {"mutant", "sourcefile"}.issubset(tables) or "mutant" in tables:
        return "mutmut"
    if {"work_items", "work_results"}.issubset(tables) or "mutation_specs" in tables or "mutations" in tables:
        return "cosmic-ray"
    raise ValueError(
        f"Unrecognized SQLite mutation cache schema in {p} (tables: {', '.join(sorted(tables)) or 'none'})."
    )


def _finalize_imported_report(
    *,
    cache_path: Path,
    source_name: str,
    raw_mutants: list[Mutant],
    notes: list[str],
    runner: str = "pytest",
) -> ScanReport:
    raw_mutants.sort(key=lambda m: (m.file, m.line, m.operator, m.original, m.mutated, m.id))
    mutants: list[Mutant] = []
    for idx, m in enumerate(raw_mutants, start=1):
        m.id = f"MUT-{idx:03d}"
        mutants.append(m)

    enrich_survivors(mutants, runner=runner)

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
    scanned_files = {m.file for m in mutants if m.file}

    baseline = BaselineTestResult(
        passed=True,
        runner=source_name,
        tests_run=len(mutants),
        duration_ms=0.0,
        returncode=0,
    )
    return ScanReport(
        target=str(cache_path.resolve()),
        tests_root=str(cache_path.resolve().parent),
        runner=source_name,
        baseline=baseline,
        files_scanned=len(scanned_files),
        mutants=mutants,
        kill_score=kill_score,
        verdict=verdict,
        verdict_quip=quip,
        counts=counts,
        notes=notes,
    )


def _parse_source_span(span: Any) -> tuple[int, int]:
    """Parse a mutmut 3 `source_span_by_key` entry into 1-based `(line, col)`."""
    if isinstance(span, (list, tuple)) and len(span) >= 2:
        try:
            line = int(span[0])
            col = int(span[1])
            return (line if line > 0 else 1, col if col >= 0 else 0)
        except (TypeError, ValueError):
            return (1, 0)
    if isinstance(span, dict) and "start_line" in span:
        try:
            line = int(span["start_line"])
            col = int(span.get("start_column", 0))
            return (line if line > 0 else 1, col if col >= 0 else 0)
        except (TypeError, ValueError):
            return (1, 0)
    return (1, 0)


def _meta_rel_path(meta_file: Path, meta_root: Path | None, source_root: Path | None) -> str:
    resolved = meta_file.resolve()
    if meta_root is not None:
        try:
            return resolved.relative_to(meta_root.resolve()).as_posix().removesuffix(".meta")
        except ValueError:
            pass
    for parent in resolved.parents:
        if parent.name == "mutants":
            return resolved.relative_to(parent).as_posix().removesuffix(".meta")
    if source_root is not None:
        try:
            rel = resolved.relative_to(source_root.resolve()).as_posix().removesuffix(".meta")
            return rel.removeprefix("mutants/")
        except ValueError:
            pass
    return meta_file.name.removesuffix(".meta")


def _load_mutmut_meta_files(
    meta_paths: list[Path],
    source_root: Path | None,
    *,
    meta_root: Path | None = None,
) -> list[Mutant]:
    mutants: list[Mutant] = []
    for meta_file in sorted(meta_paths):
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        exit_codes = data.get("exit_code_by_key") or {}
        if not isinstance(exit_codes, dict):
            continue
        source_spans = data.get("source_span_by_key") or {}
        if not isinstance(source_spans, dict):
            source_spans = {}
        durations = data.get("durations_by_key") or {}
        if not isinstance(durations, dict):
            durations = {}
        rel_file = _meta_rel_path(meta_file, meta_root, source_root)
        for key, code in sorted(exit_codes.items()):
            code_val = None if code is None else int(code)
            raw_status = _MUTMUT_V3_EXIT_STATUS.get(code_val, "suspicious")
            status = _MUTMUT_V3_STATUS_TO_TTT.get(raw_status, "UNKNOWN")
            fn_name = _parse_mutmut_v3_function(str(key))
            line_no, col_no = _parse_source_span(source_spans.get(key))
            dur = durations.get(key)
            duration_ms = round(float(dur) * 1000.0, 2) if isinstance(dur, (int, float)) else 0.0
            mutants.append(
                Mutant(
                    id=str(key),
                    file=rel_file,
                    function=fn_name,
                    line=line_no,
                    col=col_no,
                    operator="mutmut",
                    original=str(key),
                    mutated=f"mutmut exit_code={code_val}",
                    diff="",
                    status=status,
                    reason=(
                        f"Imported from mutmut v3 meta ({meta_file.name}, "
                        f"exit_code={code_val}, status={raw_status})."
                    ),
                    duration_ms=duration_ms,
                )
            )
    return mutants


def load_mutmut_report(
    cache_path: str | Path,
    *,
    source_root: str | Path | None = None,
) -> ScanReport:
    """Import a mutmut v2 SQLite cache (`.mutmut-cache`) or v3 `.meta` cache into a ScanReport."""
    p = Path(cache_path)
    if not p.exists():
        raise FileNotFoundError(f"mutmut cache not found: {p}")

    root = Path(source_root).resolve() if source_root else (p.resolve() if p.is_dir() else p.resolve().parent)

    if p.is_dir():
        db_candidate = p / ".mutmut-cache"
        if db_candidate.is_file():
            p = db_candidate
        else:
            meta_files = sorted(p.rglob("*.meta"))
            if not meta_files:
                raise FileNotFoundError(f"No .mutmut-cache or *.meta files found under: {p}")
            mutants = _load_mutmut_meta_files(meta_files, root, meta_root=p)
            return _finalize_imported_report(
                cache_path=p,
                source_name="mutmut",
                raw_mutants=mutants,
                notes=[f"Imported {len(mutants)} mutant(s) from mutmut v3 metadata under {p.name} (0 tests re-run)."],
            )

    if p.suffix == ".meta":
        mutants = _load_mutmut_meta_files([p], root)
        return _finalize_imported_report(
            cache_path=p,
            source_name="mutmut",
            raw_mutants=mutants,
            notes=[f"Imported {len(mutants)} mutant(s) from mutmut metadata file {p.name} (0 tests re-run)."],
        )

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0]).lower(): str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        mutant_tbl = tables.get("mutant")
        if not mutant_tbl:
            raise ValueError(f"SQLite file {p} does not contain a 'mutant' table.")

        mut_cols = {str(r[1]).lower() for r in conn.execute(f'PRAGMA table_info("{mutant_tbl}")').fetchall()}
        line_tbl = tables.get("line")
        sf_tbl = tables.get("sourcefile")

        raw_mutants: list[Mutant] = []
        if line_tbl and sf_tbl and "line" in mut_cols:
            line_cols = {str(r[1]).lower() for r in conn.execute(f'PRAGMA table_info("{line_tbl}")').fetchall()}
            line_num_col = "line_number" if "line_number" in line_cols else "line"
            line_text_col = "line" if "line_number" in line_cols and "line" in line_cols else "''"
            idx_col = '"index"' if "index" in mut_cols else "0"
            query = (
                f'SELECT m.id AS mid, sf.filename AS filename, l.{line_num_col} AS line_number, '
                f"l.{line_text_col} AS line_text, m.status AS status, m.{idx_col} AS mut_index "
                f'FROM "{mutant_tbl}" m '
                f'JOIN "{line_tbl}" l ON m.line = l.id '
                f'JOIN "{sf_tbl}" sf ON l.sourcefile = sf.id'
            )
            for row in conn.execute(query).fetchall():
                raw_status = str(row["status"] or "unknown").strip().lower()
                status = _MUTMUT_STATUS_MAP.get(raw_status, "UNKNOWN")
                filename = str(row["filename"] or "unknown.py").replace("\\", "/")
                line_no = int(row["line_number"] or 0)
                line_text = str(row["line_text"] or "").strip()
                mut_idx = int(row["mut_index"] or 0)
                fn_name = _resolve_function_name(filename, line_no, root)
                raw_mutants.append(
                    Mutant(
                        id=str(row["mid"]),
                        file=filename,
                        function=fn_name,
                        line=line_no,
                        col=0,
                        operator="mutmut",
                        original=line_text or f"line {line_no}",
                        mutated=f"mutmut #{row['mid']} (index {mut_idx})",
                        diff=f"--- {filename}:{line_no}\n- {line_text}\n+ <mutmut mutant #{row['mid']} index={mut_idx}>"
                        if line_text
                        else "",
                        status=status,
                        reason=f"Imported from mutmut cache (status={raw_status}).",
                    )
                )
        else:
            # Flat mutant table fallback (e.g. custom/simplified mutmut exports).
            file_col = "sourcefile" if "sourcefile" in mut_cols else ("filename" if "filename" in mut_cols else "''")
            line_col = "line" if "line" in mut_cols else ("line_number" if "line_number" in mut_cols else "0")
            op_col = "mutator" if "mutator" in mut_cols else "'mutmut'"
            query = f'SELECT id AS mid, {file_col} AS filename, {line_col} AS line_number, status, {op_col} AS op FROM "{mutant_tbl}"'
            for row in conn.execute(query).fetchall():
                raw_status = str(row["status"] or "unknown").strip().lower()
                status = _MUTMUT_STATUS_MAP.get(raw_status, "UNKNOWN")
                filename = str(row["filename"] or "unknown.py").replace("\\", "/")
                line_no = int(row["line_number"] or 0)
                op_name = str(row["op"] or "mutmut")
                fn_name = _resolve_function_name(filename, line_no, root)
                raw_mutants.append(
                    Mutant(
                        id=str(row["mid"]),
                        file=filename,
                        function=fn_name,
                        line=line_no,
                        col=0,
                        operator=op_name,
                        original=f"line {line_no}",
                        mutated=f"{op_name} #{row['mid']}",
                        diff="",
                        status=status,
                        reason=f"Imported from mutmut cache (status={raw_status}).",
                    )
                )
    except sqlite3.DatabaseError as err:
        raise ValueError(f"Invalid or corrupt mutmut SQLite cache at {p}: {err}") from err
    finally:
        if conn is not None:
            conn.close()

    return _finalize_imported_report(
        cache_path=p,
        source_name="mutmut",
        raw_mutants=raw_mutants,
        notes=[f"Imported {len(raw_mutants)} mutant(s) from mutmut SQLite cache {p.name} (0 tests re-run)."],
    )


def _map_cosmic_ray_status(test_outcome: str, worker_outcome: str) -> str:
    t = test_outcome.strip().lower()
    w = worker_outcome.strip().lower()
    if w == "timeout" or t == "timeout":
        return "TIMEOUT"
    if t == "killed":
        return "KILLED"
    if t == "survived":
        return "SURVIVED"
    if t in {"incompetent", "error"} or w in {"exception", "abnormal"}:
        return "INVALID"
    return "UNKNOWN"


def load_cosmic_ray_report(
    session_path: str | Path,
    *,
    source_root: str | Path | None = None,
) -> ScanReport:
    """Import a cosmic-ray SQLite session database into a ScanReport."""
    p = Path(session_path)
    if not p.is_file():
        raise FileNotFoundError(f"cosmic-ray session database not found: {p}")

    root = Path(source_root).resolve() if source_root else p.resolve().parent

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0]).lower(): str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        res_tbl = tables.get("work_results")
        mut_tbl = tables.get("mutation_specs") or tables.get("mutations")
        item_tbl = tables.get("work_items")
        if not res_tbl or (not mut_tbl and not item_tbl):
            raise ValueError(f"SQLite file {p} does not match the cosmic-ray session schema.")

        res_cols = {str(r[1]).lower() for r in conn.execute(f'PRAGMA table_info("{res_tbl}")').fetchall()}
        diff_col = "r.diff" if "diff" in res_cols else "''"
        out_col = "r.output" if "output" in res_cols else "''"
        worker_col = "r.worker_outcome" if "worker_outcome" in res_cols else "''"
        test_col = "r.test_outcome" if "test_outcome" in res_cols else "''"

        rows: list[Any]
        if mut_tbl:
            mut_cols = {str(r[1]).lower() for r in conn.execute(f'PRAGMA table_info("{mut_tbl}")').fetchall()}
            join_key = "job_id" if "job_id" in mut_cols else "work_item_id"
            row_col = "m.start_pos_row" if "start_pos_row" in mut_cols else ("m.line" if "line" in mut_cols else "0")
            col_col = "m.start_pos_col" if "start_pos_col" in mut_cols else "0"
            op_col = "m.operator_name" if "operator_name" in mut_cols else "'cosmic-ray'"
            mod_col = "m.module_path" if "module_path" in mut_cols else "''"
            def_col = "m.definition_name" if "definition_name" in mut_cols else "''"
            query = (
                f"SELECT r.job_id AS job_id, {mod_col} AS module_path, {op_col} AS operator_name, "
                f"{row_col} AS line_no, {col_col} AS col_no, {def_col} AS definition_name, "
                f"{worker_col} AS worker_outcome, {test_col} AS test_outcome, {diff_col} AS diff, {out_col} AS output "
                f'FROM "{res_tbl}" r '
                f'LEFT JOIN "{mut_tbl}" m ON r.job_id = m.{join_key}'
            )
            rows = conn.execute(query).fetchall()
        else:
            item_cols = {str(r[1]).lower() for r in conn.execute(f'PRAGMA table_info("{item_tbl}")').fetchall()}
            mod_col = "w.module_path" if "module_path" in item_cols else "''"
            op_col = "w.operator_name" if "operator_name" in item_cols else "'cosmic-ray'"
            row_col = "w.start_pos_row" if "start_pos_row" in item_cols else "0"
            col_col = "w.start_pos_col" if "start_pos_col" in item_cols else "0"
            query = (
                f"SELECT r.job_id AS job_id, {mod_col} AS module_path, {op_col} AS operator_name, "
                f"{row_col} AS line_no, {col_col} AS col_no, '' AS definition_name, "
                f"{worker_col} AS worker_outcome, {test_col} AS test_outcome, {diff_col} AS diff, {out_col} AS output "
                f'FROM "{res_tbl}" r '
                f'LEFT JOIN "{item_tbl}" w ON r.job_id = w.job_id'
            )
            rows = conn.execute(query).fetchall()
    except sqlite3.DatabaseError as err:
        raise ValueError(f"Invalid or corrupt cosmic-ray SQLite session at {p}: {err}") from err
    finally:
        if conn is not None:
            conn.close()

    raw_mutants: list[Mutant] = []
    for row in rows:
        test_outcome = str(row["test_outcome"] or "")
        worker_outcome = str(row["worker_outcome"] or "")
        status = _map_cosmic_ray_status(test_outcome, worker_outcome)
        filename = str(row["module_path"] or "unknown.py").replace("\\", "/")
        line_no = int(row["line_no"] or 0)
        col_no = int(row["col_no"] or 0)
        op_name = str(row["operator_name"] or "cosmic-ray")
        diff_text = str(row["diff"] or "")
        orig, mut = _extract_diff_snippets(diff_text)
        def_name = str(row["definition_name"] or "").strip()
        fn_name = def_name or _resolve_function_name(filename, line_no, root)
        raw_mutants.append(
            Mutant(
                id=str(row["job_id"]),
                file=filename,
                function=fn_name,
                line=line_no,
                col=col_no,
                operator=op_name,
                original=orig or f"line {line_no}",
                mutated=mut or f"{op_name} ({row['job_id']})",
                diff=diff_text,
                status=status,
                reason=f"Imported from cosmic-ray session (test_outcome={test_outcome or 'none'}, worker_outcome={worker_outcome or 'none'}).",
            )
        )

    return _finalize_imported_report(
        cache_path=p,
        source_name="cosmic-ray",
        raw_mutants=raw_mutants,
        notes=[f"Imported {len(raw_mutants)} mutant(s) from cosmic-ray session {p.name} (0 tests re-run)."],
    )


def import_external_report(
    cache_path: str | Path,
    *,
    source: str = "auto",
    source_root: str | Path | None = None,
) -> ScanReport:
    """Import an existing mutmut or cosmic-ray run cache into a ScanReport."""
    resolved_source = detect_cache_source(cache_path) if source == "auto" else source.lower()
    if resolved_source == "mutmut":
        return load_mutmut_report(cache_path, source_root=source_root)
    if resolved_source == "cosmic-ray":
        return load_cosmic_ray_report(cache_path, source_root=source_root)
    raise ValueError(f"Unsupported import source '{source}'. Expected 'auto', 'mutmut', or 'cosmic-ray'.")
