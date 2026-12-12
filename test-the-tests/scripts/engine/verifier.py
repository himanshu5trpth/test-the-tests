"""Verification engine comparing before/after test edits against planted mutants."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .models import ScanReport
from .runner import load_cached_snapshot, run_mutation_scan


def verify_repairs(
    target: str | Path,
    *,
    tests: str | None = None,
    before_path: str | None = None,
    operators: Iterable[str] | None = None,
    max_mutants: int = 80,
    timeout: float = 3.0,
    jobs: int = 1,
) -> tuple[ScanReport, dict[str, Any]]:
    """Rerun mutation scan after test edits and compute before/after kill delta."""
    target_path = Path(target).resolve()
    before_data: dict[str, Any] | None = None
    before_source = "none"

    if before_path:
        bp = Path(before_path)
        if not bp.is_file():
            raise FileNotFoundError(f"Before-report JSON not found: {bp}")
        before_data = json.loads(bp.read_text(encoding="utf-8"))
        before_source = str(bp)
    else:
        cached = load_cached_snapshot(target_path)
        if cached:
            before_data = cached
            before_source = "cached_last_scan"
        else:
            default_base = (target_path if target_path.is_dir() else target_path.parent) / ".ttt" / "baseline.json"
            if default_base.is_file():
                before_data = json.loads(default_base.read_text(encoding="utf-8"))
                before_source = str(default_base)

    after_report = run_mutation_scan(
        target_path,
        tests=tests,
        operators=operators,
        max_mutants=max_mutants,
        timeout=timeout,
        save_snapshot=True,
        jobs=jobs,
    )

    if not before_data:
        summary: dict[str, Any] = {
            "before_available": False,
            "before_source": "none",
            "before_score": None,
            "after_score": after_report.kill_score,
            "score_delta": None,
            "newly_killed": [],
            "still_surviving": [m.fingerprint() for m in after_report.mutants if m.status == "SURVIVED"],
        }
        return after_report, summary

    prev_score = int(before_data.get("kill_score", 0))
    if "mutants" in before_data:
        prev_survived = {
            m["fingerprint"]
            for m in before_data["mutants"]
            if m.get("status") == "SURVIVED"
        }
        prev_killed = sum(1 for m in before_data["mutants"] if m.get("status") == "KILLED")
    else:
        prev_survived = set(before_data.get("surviving_fingerprints", []))
        prev_killed = int(before_data.get("counts", {}).get("KILLED", 0))

    curr_by_fp = {m.fingerprint(): m for m in after_report.mutants}
    newly_killed = [
        fp for fp in sorted(prev_survived)
        if fp in curr_by_fp and curr_by_fp[fp].status == "KILLED"
    ]
    still_surviving = [
        m.fingerprint() for m in after_report.mutants if m.status == "SURVIVED"
    ]

    summary = {
        "before_available": True,
        "before_source": before_source,
        "before_score": prev_score,
        "after_score": after_report.kill_score,
        "score_delta": after_report.kill_score - prev_score,
        "before_killed": prev_killed,
        "after_killed": after_report.counts["KILLED"],
        "newly_killed_count": len(newly_killed),
        "newly_killed": newly_killed,
        "still_surviving_count": len(still_surviving),
        "still_surviving": still_surviving,
    }
    return after_report, summary
