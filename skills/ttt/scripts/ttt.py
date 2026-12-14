#!/usr/bin/env python3
"""Test the Tests (`ttt`) — Mutation testing and test-effectiveness coroner CLI."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import sys
from pathlib import Path
from typing import Any

# Ensure sibling `engine` package is importable whether invoked directly or via launcher
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from engine.adapters import import_external_report
from engine.baseline import compare_with_baseline, save_baseline
from engine.hosts import HOST_TARGETS, install_for_host
from engine.models import ALIAS, DEFAULT_OPERATORS, PROJECT_NAME, TAGLINE, VERSION, VERBOSE_QUIPS
from engine.reporters import (
    render_html_autopsy,
    render_json,
    render_markdown,
    render_sarif,
    render_suggest_terminal,
    render_terminal,
    render_verify_terminal,
)
from engine.runner import detect_adapters, run_mutation_scan
from engine.verifier import verify_repairs


def _find_demo_dir() -> Path:
    candidates = [
        Path.cwd() / "examples" / "mirage-tax",
        SCRIPT_DIR.parent.parent / "examples" / "mirage-tax",
        SCRIPT_DIR.parent / "examples" / "mirage-tax",
        SCRIPT_DIR.parent.parent.parent / "examples" / "mirage-tax",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    raise FileNotFoundError("Bundled demo fixture examples/mirage-tax not found.")


def _load_config(config_path: str | None) -> dict[str, Any]:
    if not config_path:
        return {}
    p = Path(config_path)
    if not p.is_file():
        raise FileNotFoundError(f"Config file not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Config file must contain a JSON object.")
    return data


def _log(msg: str, verbose: bool) -> None:
    if verbose:
        sys.stderr.write(f"[ttt] {msg}\n")


def _write_or_print(text: str, output_path: str | None, *, dry_run: bool = False) -> None:
    if output_path:
        if dry_run:
            sys.stdout.write(f"[dry-run] Would write {len(text)} bytes to {output_path}\n")
            return
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        sys.stdout.write(f"Wrote report to {out}\n")
    else:
        sys.stdout.write(text)


def _format_report(report, fmt: str, *, verbose: bool = False, quiet: bool = False) -> str:
    fmt = fmt.lower()
    if fmt == "json":
        return render_json(report)
    if fmt == "markdown":
        return render_markdown(report)
    if fmt == "sarif":
        return render_sarif(report)
    if fmt == "html":
        return render_html_autopsy(report)
    return render_terminal(report, verbose=verbose, quiet=quiet)


def _parse_operators(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return list(DEFAULT_OPERATORS)
    items = raw if isinstance(raw, list) else [x.strip() for x in raw.split(",") if x.strip()]
    invalid = [op for op in items if op not in DEFAULT_OPERATORS]
    if invalid:
        raise ValueError(
            f"Unknown operator(s): {', '.join(invalid)}. Valid: {', '.join(DEFAULT_OPERATORS)}"
        )
    return items


def _add_common_flags(p: argparse.ArgumentParser, *, is_subparser: bool = False) -> None:
    sup = argparse.SUPPRESS
    p.add_argument("--target", dest="target_opt", metavar="PATH", default=sup if is_subparser else None, help="Target Python file or directory.")
    p.add_argument("--tests", metavar="PATH", default=sup if is_subparser else None, help="Path to test file or directory.")
    p.add_argument("--operators", metavar="LIST", default=sup if is_subparser else None, help="Comma-separated mutation operators to enable.")
    p.add_argument("--max-mutants", type=int, metavar="N", default=sup if is_subparser else None, help="Maximum mutants to generate (default: 80).")
    p.add_argument("--timeout", type=float, metavar="SEC", default=sup if is_subparser else None, help="Per-mutant test timeout in seconds (default: 3.0).")
    p.add_argument("--jobs", "-j", type=int, metavar="N", default=sup if is_subparser else None, help="Number of parallel worker slots for mutant execution (default: 1).")
    p.add_argument("--baseline", metavar="FILE", default=sup if is_subparser else None, help="Compare against a baseline JSON and fail on score drops or new survivors.")
    p.add_argument("--fail-under", type=int, metavar="SCORE", default=sup if is_subparser else None, help="Exit with code 1 if Kill Score is below SCORE.")
    p.add_argument("--config", metavar="FILE", default=sup if is_subparser else None, help="Path to JSON configuration file.")
    p.add_argument("--output", "-o", metavar="FILE", default=sup if is_subparser else None, help="Write report output to a file instead of stdout.")
    p.add_argument(
        "--format",
        "-f",
        choices=["terminal", "json", "markdown", "html", "sarif"],
        default=sup if is_subparser else None,
        help="Output format (default: terminal).",
    )
    p.add_argument("--verbose", "-v", action="store_true", default=sup if is_subparser else False, help="Show mutant diffs, coroner commentary, and suggested assertions.")
    p.add_argument("--quiet", "-q", action="store_true", default=sup if is_subparser else False, help="Print only the single-line Kill Score summary.")
    p.add_argument("--dry-run", action="store_true", default=sup if is_subparser else False, help="Preview mutants or writes without running tests or modifying files.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=ALIAS,
        description=f"{PROJECT_NAME} ({ALIAS}) v{VERSION} — {TAGLINE}",
    )
    parser.add_argument("--version", action="version", version=f"{PROJECT_NAME} ({ALIAS}) {VERSION}")
    _add_common_flags(parser, is_subparser=False)

    sub_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(sub_common, is_subparser=True)

    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", parents=[sub_common], help="Mutate source in a temp copy and score your tests.")
    p_scan.add_argument("target_pos", nargs="?", default=None, help="Target file or directory (default: .).")
    p_scan.add_argument("--skip-uncovered", action="store_true", default=False, help="Run a baseline trace pass and mark uncovered-line mutants as SURVIVED without spawning subprocesses.")

    p_diff = sub.add_parser("diff", parents=[sub_common], help="Mutate only lines changed in `git diff`.")
    p_diff.add_argument("target_pos", nargs="?", default=None, help="Git repository directory (default: .).")
    p_diff.add_argument("--skip-uncovered", action="store_true", default=False, help="Run a baseline trace pass and mark uncovered-line mutants as SURVIVED without spawning subprocesses.")

    p_sug = sub.add_parser("suggest", parents=[sub_common], help="Rank surviving mutants and draft test assertions.")
    p_sug.add_argument("target_pos", nargs="?", default=None, help="Target file or directory (default: .).")

    p_ver = sub.add_parser("verify", parents=[sub_common], help="Rerun tests after edits and compare before/after Kill Score.")
    p_ver.add_argument("target_pos", nargs="?", default=None, help="Target file or directory (default: .).")
    p_ver.add_argument("--before", metavar="FILE", default=None, help="Prior scan JSON report to compare against.")

    p_base = sub.add_parser("baseline", parents=[sub_common], help="Save .ttt/baseline.json for CI score ratcheting.")
    p_base.add_argument("target_pos", nargs="?", default=None, help="Target file or directory (default: .).")
    p_base.add_argument("--dest", default=".ttt/baseline.json", help="Baseline destination file (default: .ttt/baseline.json).")

    p_imp = sub.add_parser("import", parents=[sub_common], help="Import an existing mutmut or cosmic-ray cache for HTML, SARIF, or suggest output.")
    p_imp.add_argument("cache_path", help="Path to a .mutmut-cache SQLite file, mutmut v3 mutants/ directory, or cosmic-ray SQLite session.")
    p_imp.add_argument(
        "--from",
        dest="import_source",
        choices=["auto", "mutmut", "cosmic-ray"],
        default="auto",
        help="External cache format (default: auto-detect).",
    )
    p_imp.add_argument("--source-root", metavar="DIR", default=None, help="Optional project root used to resolve function names from source files.")
    p_imp.add_argument("--suggest", action="store_true", default=False, help="Render ranked survivor assertion suggestions (when --format is terminal).")

    sub.add_parser("demo", parents=[sub_common], help="Run offline autopsy against the bundled mirage-tax fixture.")

    p_host = sub.add_parser("install-host", parents=[sub_common], help="Install portable /ttt skill into claude, antigravity, codex, or cursor.")
    p_host.add_argument("host", choices=sorted(HOST_TARGETS.keys()), help="Target host platform.")
    p_host.add_argument("--workspace", default=".", help="Target workspace directory (default: .).")

    sub.add_parser("doctor", parents=[sub_common], help="Check Python runtime, test runners, git, and bundled demo fixture.")

    return parser


def _resolve_target_arg(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    return getattr(args, "target_opt", None) or getattr(args, "target_pos", None) or cfg.get("target") or "."


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = _load_config(getattr(args, "config", None))
    except (FileNotFoundError, json.JSONDecodeError, ValueError) as err:
        sys.stderr.write(f"Configuration error: {err}\n")
        return 2

    verbose = bool(getattr(args, "verbose", False) or cfg.get("verbose", False))
    quiet = bool(getattr(args, "quiet", False) or cfg.get("quiet", False))
    dry_run = bool(getattr(args, "dry_run", False) or cfg.get("dry_run", False))
    fmt = getattr(args, "format", None) or cfg.get("format", "terminal")
    output_path = getattr(args, "output", None) or cfg.get("output")
    tests_arg = getattr(args, "tests", None) or cfg.get("tests")
    max_mutants = getattr(args, "max_mutants", None)
    if max_mutants is None:
        max_mutants = int(cfg.get("max_mutants", 80))
    timeout = getattr(args, "timeout", None)
    if timeout is None:
        timeout = float(cfg.get("timeout", 3.0))
    jobs = getattr(args, "jobs", None)
    if jobs is None:
        jobs = int(cfg.get("jobs", 1))
    if jobs < 1:
        sys.stderr.write(f"Configuration error: --jobs must be >= 1 (got {jobs}).\n")
        return 2
    baseline_file = getattr(args, "baseline", None) or cfg.get("baseline")
    fail_under = getattr(args, "fail_under", None)
    if fail_under is None:
        fail_under = cfg.get("fail_under")

    try:
        operators = _parse_operators(getattr(args, "operators", None) or cfg.get("operators"))
    except ValueError as err:
        sys.stderr.write(f"Operator error: {err}\n")
        return 2

    if args.command == "install-host":
        dest = install_for_host(args.host, Path(args.workspace), dry_run=dry_run)
        prefix = "[dry-run] Would install" if dry_run else "Installed"
        sys.stdout.write(f"{prefix} /ttt skill for {args.host} at: {dest}\n")
        return 0

    if args.command == "doctor":
        adapters = detect_adapters()
        demo_ok = False
        demo_path = ""
        try:
            dp = _find_demo_dir()
            demo_ok = True
            demo_path = str(dp)
        except FileNotFoundError:
            pass
        edge_path = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        payload = {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "adapters": adapters,
            "demo_fixture": {"available": demo_ok, "path": demo_path},
            "msedge_available": edge_path.is_file() or shutil.which("msedge") is not None,
        }
        if fmt == "json":
            _write_or_print(json.dumps(payload, indent=2) + "\n", output_path, dry_run=dry_run)
        else:
            lines = [
                f"{PROJECT_NAME} ({ALIAS}) {VERSION} — Doctor",
                f"Python:         {payload['python']} ({payload['platform']})",
                f"unittest:       available (stdlib)",
                f"pytest:         {'available' if adapters['pytest'] else 'not installed (optional)'}",
                f"mutmut:         {'available' if adapters['mutmut'] else 'not installed (optional)'}",
                f"git:            {'available' if adapters['git'] else 'not installed'}",
                f"Demo fixture:   {'OK (' + demo_path + ')' if demo_ok else 'MISSING'}",
            ]
            _write_or_print("\n".join(lines) + "\n", output_path, dry_run=dry_run)
        return 0

    try:
        if args.command == "demo":
            demo_dir = _find_demo_dir()
            _log(VERBOSE_QUIPS["baseline"], verbose)
            report = run_mutation_scan(
                demo_dir / "tax_engine.py",
                tests=str(demo_dir / "test_tax.py"),
                operators=operators,
                max_mutants=max_mutants,
                timeout=timeout,
                baseline_path=baseline_file,
                dry_run=dry_run,
                jobs=jobs,
            )
            _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), output_path, dry_run=dry_run)
            return 0

        if args.command == "import":
            report = import_external_report(
                args.cache_path,
                source=args.import_source,
                source_root=args.source_root,
            )
            if baseline_file:
                report.baseline_diff = compare_with_baseline(report, Path(baseline_file))
            if args.suggest and fmt == "terminal":
                text = render_suggest_terminal(report, verbose=verbose)
            else:
                text = _format_report(report, fmt, verbose=verbose, quiet=quiet)
            _write_or_print(text, output_path, dry_run=dry_run)
            if not dry_run and fail_under is not None and report.kill_score < fail_under:
                return 1
            if not dry_run and report.baseline_diff and report.baseline_diff.get("regressed"):
                return 1
            return 0

        target = _resolve_target_arg(args, cfg)

        if args.command == "verify":
            _log(VERBOSE_QUIPS["verify"], verbose)
            report, summary = verify_repairs(
                target,
                tests=tests_arg,
                before_path=getattr(args, "before", None),
                operators=operators,
                max_mutants=max_mutants,
                timeout=timeout,
                jobs=jobs,
            )
            if fmt == "json":
                text = render_json(report, extra=summary)
            elif fmt == "html":
                text = render_html_autopsy(report)
            elif fmt == "markdown":
                text = render_markdown(report)
            elif fmt == "sarif":
                text = render_sarif(report)
            else:
                text = render_verify_terminal(report, summary, verbose=verbose)
            _write_or_print(text, output_path, dry_run=dry_run)
            if not report.baseline.passed:
                return 1
            if fail_under is not None and report.kill_score < fail_under:
                return 1
            return 0

        _log(VERBOSE_QUIPS["mutate"], verbose)
        diff_only = args.command == "diff"
        skip_uncovered = (args.command in {"scan", "diff"}) and bool(
            getattr(args, "skip_uncovered", False) or cfg.get("skip_uncovered", False)
        )
        report = run_mutation_scan(
            target,
            tests=tests_arg,
            operators=operators,
            max_mutants=max_mutants,
            timeout=timeout,
            baseline_path=baseline_file,
            diff_only=diff_only,
            dry_run=dry_run,
            skip_uncovered=skip_uncovered,
            jobs=jobs,
        )

        if args.command == "baseline":
            dest = Path(args.dest)
            save_baseline(report, dest, dry_run=dry_run)
            if fmt == "json":
                _write_or_print(render_json(report), output_path, dry_run=dry_run)
            else:
                action = "[dry-run] Would write" if dry_run else "Saved"
                sys.stdout.write(f"{action} baseline ({report.kill_score}/100, {report.counts['SURVIVED']} survivor(s)) to {dest}\n")
            return 0 if report.baseline.passed else 1

        if args.command == "suggest":
            _log(VERBOSE_QUIPS["advise"], verbose)
            if fmt == "terminal":
                text = render_suggest_terminal(report, verbose=verbose)
            else:
                text = _format_report(report, fmt, verbose=verbose, quiet=quiet)
            _write_or_print(text, output_path, dry_run=dry_run)
            return 0 if report.baseline.passed else 1

        # scan or diff
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), output_path, dry_run=dry_run)
        if not dry_run and not report.baseline.passed:
            return 1
        if not dry_run and fail_under is not None and report.kill_score < fail_under:
            return 1
        if not dry_run and report.baseline_diff and report.baseline_diff.get("regressed"):
            return 1
        return 0
    except (FileNotFoundError, ValueError) as err:
        sys.stderr.write(f"Error: {err}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
