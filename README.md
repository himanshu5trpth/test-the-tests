<p align="center"><img src="assets/logo.png" width="220" alt="Test the Tests logo" /></p>

<h1 align="center">Test the Tests</h1>

<p align="center"><i>Green tests that pass even when core math returns nonsense.</i></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-287c65" alt="MIT License" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/version-0.1.0-4268b2" alt="Version 0.1.0" /></a>
  <a href="#install"><img src="https://img.shields.io/badge/platforms-ChatGPT%20%7C%20Codex%20%7C%20Claude%20%7C%20Antigravity-6957a0" alt="Supported Platforms" /></a>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/CI-unittest-3b82f6" alt="CI Workflow" /></a>
</p>

Test the Tests (`/ttt`) audits Python test suites by planting surgical AST mutations inside an isolated temporary copy and measuring how many injected bugs actually break your tests. The terminal command is `ttt`, and hosts that support slash commands invoke `/ttt`.

## Why it matters and who benefits

A 100% passing test suite with high line coverage can still miss real defects. A test might execute every branch while asserting only `result >= 0`, catch `ValueError` in a `try/except` block without verifying the raise, or skip boundary inputs like `income == 20000`. Test the Tests exposes those blind spots with an honest 0 to 100 Mutation Kill Score, exact code diffs, and concrete test assertion stubs.

- **Developers** catch weak assertions, missing boundary checks, and untested exception paths on changed `git diff` lines before opening a pull request, and enforce CI score ratchets with `.ttt/baseline.json` and SARIF output.
- **Researchers** confirm that evaluation scripts, scoring metrics, and numerical helpers actually fail when signs, thresholds, or constants break.
- **Students** see step-by-step how mutation testing separates line execution from real assertion strength, with ready-to-paste `unittest` and `pytest` assertion stubs.
- **Maintainers** audit AI-generated test suites that look thorough at a glance while letting core logic mutations slip past unnoticed.

## How it works

![Quick overview of the Test the Tests mutation autopsy workflow](assets/overview.png)

## See it run

![Test the Tests terminal to Mutation Autopsy Report UI walkthrough](assets/demo.gif)

[Read the full recorded command transcript](assets/demo-transcript.txt)

## Platform packages

| Platform | Skill location | Invocation |
| --- | --- | --- |
| Claude | `skills/ttt/SKILL.md` with `.claude-plugin/plugin.json` | `/test-the-tests:ttt` or `/ttt` |
| Antigravity | `skills/ttt/SKILL.md` with `plugin.json` | `/ttt` |
| ChatGPT / Codex | `skills/test-the-tests/SKILL.md` with `plugin.json` | Mention `Test the Tests` or `$ttt` with the target path |
| GitHub / CLI | `test-the-tests/SKILL.md` with scripts, fixtures, and tests | Run `ttt --help` locally or via `python test-the-tests/scripts/ttt.py` |

The core runtime requires Python 3.10 or newer and zero third-party packages. When `pytest` or `mutmut` is installed in the environment, `ttt` detects them automatically.

## Install

One repository works for **Claude**, **Antigravity**, **ChatGPT / Codex**, and local terminal use.

### Claude

Install as a Claude plugin from GitHub:

```text
/plugin marketplace add himanshu5trpth/test-the-tests
/plugin install test-the-tests@test-the-tests-marketplace
/test-the-tests:ttt
```

Or copy the portable skill into a local workspace:

```shell
python test-the-tests/scripts/ttt.py install-host claude --workspace /path/to/your/project
```

### Antigravity

Clone directly into your Antigravity plugins folder or install into a workspace:

```powershell
# Antigravity (Windows PowerShell)
git clone https://github.com/himanshu5trpth/test-the-tests.git "$HOME\.gemini\config\plugins\test-the-tests"
```

```shell
# Antigravity (macOS / Linux)
git clone https://github.com/himanshu5trpth/test-the-tests.git ~/.gemini/config/plugins/test-the-tests

# Or copy into a specific project workspace
python test-the-tests/scripts/ttt.py install-host antigravity --workspace /path/to/your/project
```

This repository ships `.agents/plugins/marketplace.json` and root `plugin.json` for native Antigravity plugin discovery.

### ChatGPT / Codex

```powershell
# ChatGPT / Codex (Windows PowerShell)
git clone https://github.com/himanshu5trpth/test-the-tests.git "$HOME\.codex\skills\test-the-tests"
```

```shell
# Or copy into a Codex or Cursor workspace
python test-the-tests/scripts/ttt.py install-host codex --workspace /path/to/your/project
python test-the-tests/scripts/ttt.py install-host cursor --workspace /path/to/your/project
```

### Terminal CLI and direct ZIP download

```shell
git clone https://github.com/himanshu5trpth/test-the-tests.git
cd test-the-tests
python -m pip install .
ttt --help
```

Or [download the ZIP archive](https://github.com/himanshu5trpth/test-the-tests/archive/refs/heads/main.zip), extract it, and run `python test-the-tests/scripts/ttt.py --help`, `sh ./ttt --help` on macOS and Linux, or `ttt.cmd --help` on Windows.

## Quick start

Run the bundled offline `mirage-tax` fixture first to see a passing suite hiding live mutants:

```shell
ttt --help
ttt --version
ttt demo --verbose
ttt scan ./src --tests ./tests --verbose
ttt diff .
ttt suggest ./src --tests ./tests
ttt verify ./src --tests ./tests
ttt baseline ./src --tests ./tests --dest .ttt/baseline.json
ttt scan ./src --tests ./tests --baseline .ttt/baseline.json --fail-under 80
ttt scan ./src --tests ./tests --format html --output autopsy.html
ttt scan ./src --tests ./tests --format sarif --output ttt.sarif
ttt doctor
```

## Detailed workflow

![Full component architecture showing isolated temp morgue, AST mutator, symbol mapper, runner, CI gate, and HTML autopsy report](assets/architecture.png)

1. **Copy to an isolated sandbox and run baseline tests.** `ttt` copies your project into a temporary folder and runs the untouched test suite first (`unittest` by default, or `pytest` when detected). Your working tree files never get edited. If baseline tests fail, `ttt` halts immediately and reports `Dead on Arrival` instead of fabricating mutation scores.
2. **Generate surgical AST mutants across eight operator families.** The AST mutator applies `bool_negate`, `cmp_boundary`, `eq_flip`, `arith_swap`, `const_perturb`, `return_sabotage`, `branch_drop`, and `exception_strip`. In `ttt diff` mode, mutations target only lines modified in `git diff`. Docstrings and test files are skipped, and expressions inside `__repr__`, `__str__`, logging calls, or unused local assignments are flagged as candidate equivalent mutants.
3. **Run mapped tests with bounded timeouts and five-state classification.** Each mutant is applied one at a time inside the temporary copy after clearing `__pycache__`, then executed against tests mapped to that module or function within `--timeout` seconds. Every mutant is classified honestly as `KILLED`, `SURVIVED`, `TIMEOUT`, `INVALID`, or `UNKNOWN`.
4. **Score, suggest test repairs, verify, and ratchet CI.** `ttt` computes a 0 to 100 Mutation Kill Score (`KILLED / (KILLED + SURVIVED)`) and exports terminal text, JSON, Markdown, SARIF 2.1.0, or a single-file offline dark-mode HTML **Mutation Autopsy Report** with an SVG score dial, filter chips, mutant diff cards, and suggested assertions. Run `ttt suggest` to rank surviving mutants by defect risk and draft `unittest` or `pytest` stubs without altering production code, then run `ttt verify` to measure before/after score gains and `ttt baseline` to lock `.ttt/baseline.json` in CI.

## Commands and options

| Command | Purpose |
| --- | --- |
| `ttt scan [TARGET]` | Mutate Python source in an isolated copy and score test effectiveness |
| `ttt diff [TARGET]` | Mutate only files and line numbers changed in `git diff` |
| `ttt suggest [TARGET]` | Rank surviving mutants by defect risk and draft concrete assertion stubs |
| `ttt verify [TARGET]` | Rerun baseline and mutants after test edits to show before/after Kill Score delta |
| `ttt baseline [TARGET]` | Save `.ttt/baseline.json` so `--baseline` ratchets scores in CI |
| `ttt import CACHE_PATH` | Import an existing `mutmut` or `cosmic-ray` cache for HTML, SARIF, or `--suggest` output without rerunning mutants |
| `ttt demo` | Run an offline autopsy against the bundled `examples/mirage-tax` fixture |
| `ttt install-host HOST --workspace DIR` | Copy portable `/ttt` skill files into `claude`, `antigravity`, `codex`, or `cursor` |
| `ttt doctor` | Inspect Python version, `unittest`, optional `pytest`/`mutmut`, `git`, and demo fixture |

Supported options:

- `--target PATH`: Specify the target Python file or directory.
- `--tests PATH`: Point to a specific test file or test directory.
- `--operators LIST`: Comma-separated subset of the 8 AST mutation operators.
- `--max-mutants N`: Cap the maximum number of mutants generated per scan (default `80`).
- `--timeout SEC`: Set per-mutant execution timeout in seconds (default `3.0`).
- `--jobs N` / `-j N`: Execute mutants concurrently across `N` isolated temporary sandbox copies while preserving deterministic report ordering (default `1`).
- `--baseline FILE`: Compare against a saved baseline JSON and exit 1 on score drops or new survivors.
- `--fail-under SCORE`: Exit 1 if Mutation Kill Score falls below `SCORE`.
- `--config FILE`: Load default options from a JSON config file (see `test-the-tests/assets/ttt.config.example.json`).
- `--output FILE`: Write report output to a file instead of stdout.
- `--format {terminal,json,markdown,html,sarif}`: Choose terminal text, JSON, Markdown, offline dark-mode HTML, or SARIF 2.1.0.
- `--verbose`: Print mutant diffs, coroner notes, and suggested assertions.
- `--quiet`: Print only the single-line Kill Score summary.
- `--dry-run`: Preview generated mutants, baseline paths, or host installs without executing tests or writing files.
- `--skip-uncovered`: Run a single stdlib `trace` pass during baseline tests (`scan` / `diff`) and mark uncovered-line mutants as `SURVIVED (uncovered line)` without spawning mutant subprocesses.
- `--help` / `--version`: Show CLI help or print `Test the Tests (ttt) 0.1.0`.

## Testing

Run the unit test suite in Python 3.10 or newer:

```shell
python -m unittest discover -s tests -v
```

## License

MIT. Copyright (c) 2026 Himanshu Tripathi.
