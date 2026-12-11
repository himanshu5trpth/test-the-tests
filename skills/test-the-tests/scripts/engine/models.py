"""Data models, constants, and deadpan QA coroner voice lines for Test the Tests."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

PROJECT_NAME = "Test the Tests"
ALIAS = "ttt"
VERSION = "0.1.0"
TAGLINE = "Green tests that pass even when core math returns nonsense."

DEFAULT_OPERATORS: tuple[str, ...] = (
    "bool_negate",
    "cmp_boundary",
    "eq_flip",
    "arith_swap",
    "const_perturb",
    "return_sabotage",
    "branch_drop",
    "exception_strip",
    "await_strip",
    "slice_boundary",
    "default_arg_flip",
    "decorator_strip",
)

MUTANT_STATUSES: tuple[str, ...] = (
    "KILLED",
    "SURVIVED",
    "TIMEOUT",
    "INVALID",
    "UNKNOWN",
)

VERBOSE_QUIPS: dict[str, str] = {
    "baseline": "Checking whether the patient is even alive before performing the autopsy.",
    "mutate": "Injecting surgical AST defects inside an isolated temporary morgue.",
    "run": "Running mapped tests against each mutant to see which assertions actually bite.",
    "advise": "Drafting concrete test assertions to close the alibi.",
    "verify": "Re-examining the corpse after your test repairs.",
}


def verdict_for_score(score: int, *, baseline_passed: bool = True) -> tuple[str, str]:
    if not baseline_passed:
        return (
            "Dead on Arrival",
            "Baseline tests failed before a single mutant was injected. Fix the red suite before blaming the mutants.",
        )
    if score >= 90:
        return (
            "Ironclad Alibi",
            "Your assertions actually check the math instead of rubber-stamping a pulse.",
        )
    if score >= 75:
        return (
            "Shallow Grave",
            "Most planted bugs got caught, though a few mutants walked out the front door whistling.",
        )
    if score >= 50:
        return (
            "Weekend at Bernie's",
            "Roughly half your suite is propping up a lifeless function and calling it green CI.",
        )
    return (
        "Mirage Suite",
        "100% passing tests that shrug politely while core logic returns nonsense.",
    )


@dataclass
class BaselineTestResult:
    passed: bool
    runner: str
    tests_run: int
    duration_ms: float
    returncode: int
    stdout: str = ""
    stderr: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Mutant:
    id: str
    file: str
    function: str
    line: int
    col: int
    operator: str
    original: str
    mutated: str
    diff: str
    status: str = "UNKNOWN"
    reason: str = ""
    duration_ms: float = 0.0
    risk_score: int = 0
    risk_level: str = "low"
    matched_tests: list[str] = field(default_factory=list)
    suggested_assertion: str = ""
    is_new_vs_baseline: bool = False

    def fingerprint(self) -> str:
        return f"{self.file}|{self.function}|{self.line}|{self.operator}|{self.original}->{self.mutated}"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fingerprint"] = self.fingerprint()
        return data


@dataclass
class ScanReport:
    target: str
    tests_root: str
    runner: str
    baseline: BaselineTestResult
    files_scanned: int
    mutants: list[Mutant]
    kill_score: int
    verdict: str
    verdict_quip: str
    counts: dict[str, int]
    baseline_diff: dict[str, Any] | None = None
    diff_mode: bool = False
    changed_files: list[str] = field(default_factory=list)
    dry_run: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "target": self.target,
            "tests_root": self.tests_root,
            "runner": self.runner,
            "baseline": self.baseline.to_dict(),
            "files_scanned": self.files_scanned,
            "kill_score": self.kill_score,
            "verdict": self.verdict,
            "verdict_quip": self.verdict_quip,
            "counts": self.counts,
            "baseline_diff": self.baseline_diff,
            "diff_mode": self.diff_mode,
            "changed_files": self.changed_files,
            "dry_run": self.dry_run,
            "notes": self.notes,
            "mutants": [m.to_dict() for m in self.mutants],
        }
