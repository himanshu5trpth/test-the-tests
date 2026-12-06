"""Output formatters: deadpan QA coroner terminal, JSON, Markdown, SARIF 2.1.0, and offline dark-mode HTML Mutation Autopsy Report."""

from __future__ import annotations

import html
import json
from typing import Any

from .advisor import rank_survivors
from .models import ALIAS, PROJECT_NAME, VERSION, Mutant, ScanReport


def render_terminal(report: ScanReport, *, verbose: bool = False, quiet: bool = False) -> str:
    c = report.counts
    if quiet:
        return (
            f"Kill Score: {report.kill_score}/100 [{report.verdict}] — "
            f"{c['KILLED']} killed, {c['SURVIVED']} survived, "
            f"{c['TIMEOUT']} timeout, {c['UNKNOWN']} unknown, {c['INVALID']} invalid\n"
        )

    lines = [
        f"=== {PROJECT_NAME} ({ALIAS}) v{VERSION} — Mutation Autopsy ===",
        f"Target:   {report.target}",
        f"Tests:    {report.tests_root} ({report.runner})",
    ]
    if report.diff_mode:
        lines.append(f"Mode:     git diff ({len(report.changed_files)} changed file(s))")
    if report.dry_run:
        lines.append("Mode:     DRY-RUN PREVIEW (no subprocess tests executed)")

    if report.baseline.passed:
        lines.append(
            f"Baseline: PASS ({report.baseline.tests_run} test(s) in {report.baseline.duration_ms:.0f} ms)"
        )
    else:
        lines.append(f"Baseline: FAIL ({report.baseline.error})")

    lines.extend([
        f"Files:    {report.files_scanned} source file(s)",
        f"Score:    {report.kill_score}/100  [{report.verdict}]",
        f"Coroner:  {report.verdict_quip}",
        (
            f"Mutants:  {c['TOTAL']} total | {c['KILLED']} KILLED | {c['SURVIVED']} SURVIVED | "
            f"{c['TIMEOUT']} TIMEOUT | {c['UNKNOWN']} UNKNOWN | {c['INVALID']} INVALID"
        ),
    ])

    if report.baseline_diff:
        bd = report.baseline_diff
        if bd.get("loaded"):
            lines.append(
                f"Ratchet:  prev={bd['previous_kill_score']}/100 -> now={bd['current_kill_score']}/100 "
                f"(delta={bd['score_delta']:+d}, new_survivors={bd['new_survivors']}, resolved={bd['resolved_survivors']})"
            )
        else:
            lines.append(f"Ratchet:  {bd.get('error', 'not loaded')}")

    for note in report.notes:
        lines.append(f"Note:     {note}")

    lines.append("")

    survivors = rank_survivors(report.mutants)
    if not report.baseline.passed:
        return "\n".join(lines) + "\n"

    if report.dry_run:
        lines.append(f"Previewed {len(report.mutants)} mutant(s):")
        for m in report.mutants[:15]:
            lines.append(f"  {m.id} [{m.operator}] {m.file}:{m.line} ({m.function}): {m.original} -> {m.mutated}")
        if len(report.mutants) > 15:
            lines.append(f"  ... and {len(report.mutants) - 15} more.")
        return "\n".join(lines) + "\n"

    if not survivors:
        lines.append("Zero surviving mutants. Your assertions actually earned their green badge.")
    else:
        lines.append(f"Surviving Mutants ({len(survivors)} unkilled defect(s)):")
        for m in survivors:
            tag = " [NEW]" if m.is_new_vs_baseline else ""
            lines.append(
                f"\n[{m.id}] ({m.risk_level.upper()} risk={m.risk_score}) {m.operator}{tag} — {m.file}:{m.line} in `{m.function}`"
            )
            lines.append(f"  Mutation: {m.original}  ==>  {m.mutated}")
            lines.append(f"  Why alive: {m.reason}")
            if verbose and m.diff:
                lines.append("  Diff:")
                for dl in m.diff.splitlines()[:8]:
                    lines.append(f"    {dl}")
            if verbose and m.suggested_assertion:
                lines.append("  Suggested test assertion:")
                for al in m.suggested_assertion.splitlines():
                    lines.append(f"    {al}")

    unknowns = [m for m in report.mutants if m.status == "UNKNOWN"]
    if verbose and unknowns:
        lines.append(f"\nCandidate Equivalent / Unknown Mutants ({len(unknowns)}):")
        for m in unknowns:
            lines.append(f"  [{m.id}] {m.file}:{m.line} ({m.operator}): {m.reason}")

    return "\n".join(lines) + "\n"


def render_suggest_terminal(report: ScanReport, *, verbose: bool = False) -> str:
    survivors = rank_survivors(report.mutants)
    lines = [
        f"=== {PROJECT_NAME} ({ALIAS}) — Assertion Suggestions ===",
        f"Target: {report.target} | Kill Score: {report.kill_score}/100 ({report.verdict})",
        "Rule: Repair or add tests against expected contracts. Never weaken production code to appease a mutant.",
        "",
    ]
    if not survivors:
        lines.append("No surviving mutants need new assertions.")
        return "\n".join(lines) + "\n"

    for idx, m in enumerate(survivors, start=1):
        lines.append(
            f"{idx}. [{m.id}] Risk {m.risk_score}/100 ({m.risk_level.upper()}) — "
            f"{m.file}:{m.line} `{m.function}` ({m.operator})"
        )
        lines.append(f"   Planted bug: {m.original}  ==>  {m.mutated}")
        if verbose and m.matched_tests:
            lines.append(f"   Mapped tests: {', '.join(m.matched_tests)}")
        lines.append("   Add test:")
        for al in m.suggested_assertion.splitlines():
            lines.append(f"     {al}")
        lines.append("")
    return "\n".join(lines) + "\n"


def render_verify_terminal(report: ScanReport, summary: dict[str, Any], *, verbose: bool = False) -> str:
    lines = [
        f"=== {PROJECT_NAME} ({ALIAS}) — Repair Verification ===",
        f"Target:   {report.target}",
        f"Baseline: {'PASS' if report.baseline.passed else 'FAIL'} ({report.baseline.tests_run} test(s))",
        f"After:    {report.kill_score}/100 [{report.verdict}] — {report.counts['KILLED']} killed, {report.counts['SURVIVED']} survived",
    ]
    if summary.get("before_available"):
        lines.append(
            f"Before:   {summary['before_score']}/100 ({summary['before_killed']} killed) [source: {summary['before_source']}]"
        )
        lines.append(
            f"Delta:    {summary['score_delta']:+d} score points | "
            f"{summary['newly_killed_count']} previously surviving mutant(s) killed | "
            f"{summary['still_surviving_count']} still surviving"
        )
        if verbose and summary.get("newly_killed"):
            lines.append("Newly killed:")
            for fp in summary["newly_killed"]:
                lines.append(f"  + {fp}")
    else:
        lines.append("Before:   No prior scan snapshot or .ttt/baseline.json found; showing current autopsy.")
    lines.append("")
    if verbose or not summary.get("before_available"):
        lines.append(render_terminal(report, verbose=verbose))
    return "\n".join(lines) + "\n"


def render_json(report: ScanReport, extra: dict[str, Any] | None = None) -> str:
    payload = report.to_dict()
    if extra is not None:
        payload["verification"] = extra
    return json.dumps(payload, indent=2) + "\n"


def render_markdown(report: ScanReport) -> str:
    c = report.counts
    lines = [
        f"# {PROJECT_NAME} ({ALIAS}) — Mutation Autopsy Report",
        "",
        f"- **Target**: `{report.target}`",
        f"- **Tests**: `{report.tests_root}` (`{report.runner}`)",
        f"- **Mutation Kill Score**: **{report.kill_score}/100** (`{report.verdict}`)",
        f"- **Coroner Verdict**: *{report.verdict_quip}*",
        "",
        "## Summary Counts",
        "",
        "| Status | Count |",
        "| --- | ---: |",
        f"| KILLED | {c['KILLED']} |",
        f"| SURVIVED | {c['SURVIVED']} |",
        f"| TIMEOUT | {c['TIMEOUT']} |",
        f"| UNKNOWN | {c['UNKNOWN']} |",
        f"| INVALID | {c['INVALID']} |",
        f"| TOTAL | {c['TOTAL']} |",
        "",
    ]
    survivors = rank_survivors(report.mutants)
    lines.append(f"## Surviving Mutants ({len(survivors)})")
    lines.append("")
    if not survivors:
        lines.append("Zero surviving mutants.")
        return "\n".join(lines) + "\n"

    for m in survivors:
        lines.append(f"### {m.id}: `{m.file}:{m.line}` (`{m.function}`) — `{m.operator}`")
        lines.append(f"- **Risk**: {m.risk_score}/100 ({m.risk_level})")
        lines.append(f"- **Mutation**: `{m.original}` -> `{m.mutated}`")
        lines.append(f"- **Reason**: {m.reason}")
        if m.suggested_assertion:
            lines.append("")
            lines.append("```python")
            lines.append(m.suggested_assertion)
            lines.append("```")
        lines.append("")
    return "\n".join(lines) + "\n"


def render_sarif(report: ScanReport) -> str:
    rules_seen: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    level_map = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}

    for m in report.mutants:
        if m.status != "SURVIVED":
            continue
        rule_id = f"TTT-{m.operator.upper()}"
        if rule_id not in rules_seen:
            rules_seen[rule_id] = {
                "id": rule_id,
                "name": m.operator,
                "shortDescription": {"text": f"Surviving {m.operator} mutant"},
                "help": {"text": "Add a unit test assertion that fails when this mutation is introduced."},
            }
        results.append(
            {
                "ruleId": rule_id,
                "level": level_map.get(m.risk_level, "warning"),
                "message": {
                    "text": (
                        f"{m.id} survived in `{m.function}` ({m.original} -> {m.mutated}). "
                        f"{m.reason}"
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": m.file.replace("\\", "/")},
                            "region": {"startLine": max(1, m.line), "startColumn": max(1, m.col + 1)},
                        }
                    }
                ],
            }
        )

    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": PROJECT_NAME,
                        "version": VERSION,
                        "informationUri": "https://github.com/himanshu5trpth/test-the-tests",
                        "rules": list(rules_seen.values()),
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, indent=2) + "\n"


def render_html_autopsy(report: ScanReport) -> str:
    """Single-file offline dark-mode Mutation Autopsy Report with score dial, mutant diff cards, filter chips, and suggested assertions."""
    data_json = json.dumps(report.to_dict()).replace("</", "<\\/")
    score = max(0, min(100, int(report.kill_score)))
    score_color = "#10B981" if score >= 85 else ("#F59E0B" if score >= 60 else "#EF4444")
    circumference = 2 * 3.14159265 * 44
    dash_offset = circumference * (1.0 - score / 100.0)

    esc_target = html.escape(report.target)
    esc_tests = html.escape(report.tests_root)
    esc_verdict = html.escape(report.verdict)
    esc_quip = html.escape(report.verdict_quip)
    c = report.counts

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{PROJECT_NAME} — Mutation Autopsy Report</title>
<style>
  :root {{
    --bg: #070b14; --panel: #0f172a; --panel-2: #111c33; --border: #1e293b;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #38bdf8;
    --killed: #10b981; --survived: #ef4444; --timeout: #f59e0b; --unknown: #a78bfa; --invalid: #64748b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
  header {{ padding: 24px 32px; border-bottom: 1px solid var(--border); background: linear-gradient(135deg, #0b1222 0%, #0f172a 100%); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 20px; }}
  .brand h1 {{ margin: 0; font-size: 1.55rem; letter-spacing: -0.02em; }}
  .brand .meta {{ margin: 6px 0 0; color: var(--muted); font-size: 0.88rem; }}
  .brand code {{ color: #cbd5e1; background: #1e293b; padding: 2px 6px; border-radius: 4px; }}
  .dial-card {{ display: flex; align-items: center; gap: 18px; background: var(--panel-2); border: 1px solid var(--border); padding: 12px 20px; border-radius: 14px; }}
  .dial-wrap {{ position: relative; width: 104px; height: 104px; flex-shrink: 0; }}
  .dial-wrap svg {{ transform: rotate(-90deg); width: 104px; height: 104px; }}
  .dial-num {{ position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; font-weight: 800; font-size: 1.45rem; color: {score_color}; }}
  .dial-num span {{ font-size: 0.65rem; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; }}
  .verdict-title {{ font-size: 1.1rem; font-weight: 700; color: {score_color}; }}
  .verdict-quip {{ font-size: 0.85rem; color: var(--muted); max-width: 340px; margin-top: 3px; }}
  main {{ max-width: 1200px; margin: 0 auto; padding: 24px 32px 64px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 22px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
  .kpi .lbl {{ font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
  .kpi .num {{ font-size: 1.6rem; font-weight: 800; margin-top: 4px; }}
  .kpi.killed .num {{ color: var(--killed); }}
  .kpi.survived .num {{ color: var(--survived); }}
  .kpi.timeout .num {{ color: var(--timeout); }}
  .kpi.unknown .num {{ color: var(--unknown); }}
  .kpi.invalid .num {{ color: var(--invalid); }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; margin-bottom: 18px; }}
  .chips {{ display: flex; gap: 8px; flex-wrap: wrap; }}
  .chip {{ background: var(--panel); color: var(--text); border: 1px solid var(--border); padding: 6px 13px; border-radius: 999px; cursor: pointer; font-size: 0.83rem; font-weight: 600; }}
  .chip.active {{ border-color: var(--accent); color: var(--accent); background: #0c1f36; }}
  .search {{ background: var(--panel); border: 1px solid var(--border); color: var(--text); padding: 7px 12px; border-radius: 8px; min-width: 240px; font-size: 0.86rem; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-left: 4px solid var(--survived); border-radius: 10px; padding: 16px 18px; margin-bottom: 14px; }}
  .card.KILLED {{ border-left-color: var(--killed); }}
  .card.SURVIVED {{ border-left-color: var(--survived); }}
  .card.TIMEOUT {{ border-left-color: var(--timeout); }}
  .card.UNKNOWN {{ border-left-color: var(--unknown); }}
  .card.INVALID {{ border-left-color: var(--invalid); }}
  .card-head {{ display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 8px; }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 5px; font-size: 0.72rem; font-weight: 700; text-transform: uppercase; background: #1e293b; color: #e2e8f0; }}
  .badge.SURVIVED {{ background: rgba(239,68,68,0.18); color: #fca5a5; }}
  .badge.KILLED {{ background: rgba(16,185,129,0.18); color: #6ee7b7; }}
  .badge.TIMEOUT {{ background: rgba(245,158,11,0.18); color: #fcd34d; }}
  .badge.UNKNOWN {{ background: rgba(167,139,250,0.18); color: #ddd6fe; }}
  .loc {{ color: var(--muted); font-size: 0.84rem; margin-top: 6px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
  .diff-box {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 10px; }}
  @media (max-width: 720px) {{ .diff-box {{ grid-template-columns: 1fr; }} }}
  .diff-side {{ background: #030712; border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.82rem; overflow-x: auto; }}
  .diff-orig {{ border-color: rgba(16,185,129,0.35); color: #a7f3d0; }}
  .diff-mut {{ border-color: rgba(239,68,68,0.35); color: #fca5a5; }}
  .reason {{ margin-top: 10px; font-size: 0.88rem; color: #cbd5e1; }}
  .suggest-wrap {{ margin-top: 10px; background: #091326; border: 1px solid #1d3557; border-radius: 8px; padding: 10px 12px; }}
  .suggest-title {{ font-size: 0.76rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--accent); margin-bottom: 6px; font-weight: 700; }}
  pre {{ margin: 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.81rem; color: #e2e8f0; overflow-x: auto; white-space: pre-wrap; }}
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>{PROJECT_NAME} — Mutation Autopsy Report</h1>
    <div class="meta">Target: <code>{esc_target}</code> &nbsp;|&nbsp; Tests: <code>{esc_tests}</code> ({html.escape(report.runner)}) &nbsp;|&nbsp; Baseline: {report.baseline.tests_run} test(s)</div>
  </div>
  <div class="dial-card">
    <div class="dial-wrap">
      <svg viewBox="0 0 104 104">
        <circle cx="52" cy="52" r="44" fill="none" stroke="#1e293b" stroke-width="10" />
        <circle cx="52" cy="52" r="44" fill="none" stroke="{score_color}" stroke-width="10"
          stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{dash_offset:.2f}" stroke-linecap="round" />
      </svg>
      <div class="dial-num">{score}%<span>Kill Score</span></div>
    </div>
    <div>
      <div class="verdict-title">{esc_verdict}</div>
      <div class="verdict-quip">{esc_quip}</div>
    </div>
  </div>
</header>
<main>
  <section class="kpis">
    <div class="kpi"><div class="lbl">Total Mutants</div><div class="num">{c['TOTAL']}</div></div>
    <div class="kpi killed"><div class="lbl">Killed</div><div class="num">{c['KILLED']}</div></div>
    <div class="kpi survived"><div class="lbl">Survived</div><div class="num">{c['SURVIVED']}</div></div>
    <div class="kpi timeout"><div class="lbl">Timeout</div><div class="num">{c['TIMEOUT']}</div></div>
    <div class="kpi unknown"><div class="lbl">Unknown / Equiv</div><div class="num">{c['UNKNOWN']}</div></div>
    <div class="kpi invalid"><div class="lbl">Invalid</div><div class="num">{c['INVALID']}</div></div>
  </section>
  <section class="toolbar">
    <div class="chips" id="status-chips"></div>
    <input class="search" id="search" type="search" placeholder="Filter by function, file, or operator..." />
  </section>
  <section class="chips" id="op-chips" style="margin-bottom:18px;"></section>
  <section id="cards"></section>
</main>
<script>
const REPORT = {data_json};
const statuses = ['ALL', 'SURVIVED', 'KILLED', 'TIMEOUT', 'UNKNOWN', 'INVALID'];
const operators = ['ALL', ...new Set(REPORT.mutants.map(m => m.operator))];
let activeStatus = REPORT.counts.SURVIVED > 0 ? 'SURVIVED' : 'ALL';
let activeOp = 'ALL';
let query = '';

const statusBox = document.getElementById('status-chips');
const opBox = document.getElementById('op-chips');
const cardsBox = document.getElementById('cards');
document.getElementById('search').addEventListener('input', e => {{ query = e.target.value.toLowerCase(); render(); }});

function esc(s) {{
  return String(s).replace(/[&<>"']/g, m => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));
}}

function render() {{
  statusBox.innerHTML = '';
  statuses.forEach(st => {{
    const count = st === 'ALL' ? REPORT.mutants.length : (REPORT.counts[st] || 0);
    const btn = document.createElement('button');
    btn.className = 'chip' + (activeStatus === st ? ' active' : '');
    btn.textContent = `${{st}} (${{count}})`;
    btn.onclick = () => {{ activeStatus = st; render(); }};
    statusBox.appendChild(btn);
  }});

  opBox.innerHTML = '';
  operators.forEach(op => {{
    const btn = document.createElement('button');
    btn.className = 'chip' + (activeOp === op ? ' active' : '');
    btn.textContent = op === 'ALL' ? 'All Operators' : op;
    btn.onclick = () => {{ activeOp = op; render(); }};
    opBox.appendChild(btn);
  }});

  const items = REPORT.mutants.filter(m => {{
    if (activeStatus !== 'ALL' && m.status !== activeStatus) return false;
    if (activeOp !== 'ALL' && m.operator !== activeOp) return false;
    if (query) {{
      const hay = `${{m.id}} ${{m.file}} ${{m.function}} ${{m.operator}} ${{m.original}} ${{m.mutated}}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }}
    return true;
  }});

  if (!items.length) {{
    cardsBox.innerHTML = '<div class="kpi">No mutants match the active filter.</div>';
    return;
  }}

  cardsBox.innerHTML = items.map(m => `
    <article class="card ${{m.status}}">
      <div class="card-head">
        <div class="badges">
          <span class="badge ${{m.status}}">${{m.status}}</span>
          <span class="badge">${{esc(m.id)}}</span>
          <span class="badge">${{esc(m.operator)}}</span>
          ${{m.status === 'SURVIVED' ? `<span class="badge">RISK ${{m.risk_score}} (${{esc(m.risk_level)}})</span>` : ''}}
        </div>
        <span style="color:var(--muted);font-size:0.8rem;">${{m.duration_ms ? m.duration_ms.toFixed(0) + ' ms' : ''}}</span>
      </div>
      <div class="loc">${{esc(m.file)}}:${{m.line}} &mdash; def <strong>${{esc(m.function)}}</strong></div>
      <div class="diff-box">
        <div class="diff-side diff-orig">- ${{esc(m.original)}}</div>
        <div class="diff-side diff-mut">+ ${{esc(m.mutated)}}</div>
      </div>
      <div class="reason">${{esc(m.reason)}}</div>
      ${{m.suggested_assertion ? `
        <div class="suggest-wrap">
          <div class="suggest-title">Suggested Test Assertion (keep production code untouched)</div>
          <pre>${{esc(m.suggested_assertion)}}</pre>
        </div>` : ''}}
    </article>
  `).join('');
}}
render();
</script>
</body>
</html>
"""
