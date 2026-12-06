"""Baseline ratchet storage and comparison for Mutation Kill Scores."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import ScanReport


def save_baseline(report: ScanReport, dest: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Persist baseline snapshot (.ttt/baseline.json) for CI score ratcheting."""
    surviving = [m.fingerprint() for m in report.mutants if m.status == "SURVIVED"]
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target": report.target,
        "kill_score": report.kill_score,
        "counts": report.counts,
        "surviving_fingerprints": sorted(set(surviving)),
    }
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def compare_with_baseline(report: ScanReport, baseline_path: Path) -> dict[str, Any]:
    """Compare current scan against a saved baseline JSON and flag regressions."""
    if not baseline_path.is_file():
        return {
            "loaded": False,
            "path": str(baseline_path),
            "error": f"Baseline file not found: {baseline_path}",
            "regressed": False,
            "new_survivors": 0,
            "resolved_survivors": 0,
        }

    baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
    prev_score = int(baseline_data.get("kill_score", 0))
    prev_fp = set(baseline_data.get("surviving_fingerprints", []))

    curr_fp: set[str] = set()
    new_survivors = 0
    for m in report.mutants:
        if m.status == "SURVIVED":
            fp = m.fingerprint()
            curr_fp.add(fp)
            if fp not in prev_fp:
                m.is_new_vs_baseline = True
                new_survivors += 1

    resolved = len(prev_fp - curr_fp)
    score_dropped = report.kill_score < prev_score
    return {
        "loaded": True,
        "path": str(baseline_path),
        "previous_kill_score": prev_score,
        "current_kill_score": report.kill_score,
        "score_delta": report.kill_score - prev_score,
        "new_survivors": new_survivors,
        "resolved_survivors": resolved,
        "regressed": score_dropped or new_survivors > 0,
    }
