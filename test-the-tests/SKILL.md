---
name: ttt
description: "Audit green test suites by injecting AST mutations into an isolated temporary copy and measuring how many planted bugs actually fail tests. Use when the user asks to test their tests, find weak assertions, detect mirage coverage, improve mutation kill scores, review PR diffs for missing assertions, or run /ttt."
---

# Test the Tests (`/ttt`)

*Green tests that pass even when core math returns nonsense.*

Test the Tests (`ttt`) is a zero-dependency Python mutation testing coroner. It copies your project into an isolated temporary directory, runs the baseline test suite, injects surgical AST mutations across eight operator families, and measures which planted bugs get **KILLED** versus which **SURVIVED** with a green checkmark.

## Short Command and Host Syntax

- **Terminal CLI**: `ttt --help` (or `python <skill-dir>/scripts/ttt.py --help`)
- **Antigravity**: `/ttt`
- **Claude**: `/test-the-tests:ttt`
- **ChatGPT / Codex**: Mention `Test the Tests` or `$ttt` with the target path

## Four-Stage Autopsy Workflow

### 1. Baseline and Isolated Mutation Scan
Verify the test suite passes on untouched code inside a temporary sandbox (never modifying your working files), then inject AST mutants:

```shell
python <skill-dir>/scripts/ttt.py scan <target-path> --verbose
```

For fast PR feedback, scan only lines touched in `git diff`:

```shell
python <skill-dir>/scripts/ttt.py diff <repo-path>
```

For machine-readable CI gates or an offline dark-mode Mutation Autopsy Report:

```shell
python <skill-dir>/scripts/ttt.py scan <target-path> --format html --output autopsy.html
python <skill-dir>/scripts/ttt.py scan <target-path> --format sarif --output ttt.sarif
python <skill-dir>/scripts/ttt.py scan <target-path> --fail-under 80
```

### 2. Triage Surviving Mutants
Inspect every mutant classified as `SURVIVED`, `TIMEOUT`, `INVALID`, or `UNKNOWN`:
- `KILLED`: At least one test failed when the mutant was active.
- `SURVIVED`: All executed tests passed despite broken logic. Real test gap.
- `TIMEOUT`: Test execution exceeded `--timeout` (for example an infinite loop from negated loop/branch conditions).
- `INVALID`: Mutated AST failed compilation.
- `UNKNOWN`: Candidate equivalent mutant (inside `__repr__`, logging/print calls, or unused locals) requiring human review.

Consult `references/mutation-operators.md` and `references/equivalent-mutants.md` when triaging edge cases.

### 3. Draft Concrete Test Assertions (`suggest`)
Rank surviving mutants by defect risk and generate contract-focused test stubs:

```shell
python <skill-dir>/scripts/ttt.py suggest <target-path>
```

**Critical Rule**: Strengthen or add tests against expected specifications. Never weaken or alter production code just to satisfy a mutant.

### 4. Verify Repairs and Ratchet CI (`verify` & `baseline`)
After editing your tests, rerun the baseline and target mutants to measure the before/after Kill Score delta:

```shell
python <skill-dir>/scripts/ttt.py verify <target-path>
python <skill-dir>/scripts/ttt.py baseline <target-path> --dest .ttt/baseline.json
python <skill-dir>/scripts/ttt.py scan <target-path> --baseline .ttt/baseline.json --fail-under 80
```

## Offline Demo

Run the bundled `mirage-tax` fixture anytime with zero configuration:

```shell
python <skill-dir>/scripts/ttt.py demo --verbose
```
