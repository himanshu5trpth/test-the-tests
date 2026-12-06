# Equivalent Mutants and Honest Classification

Not every mutant that survives a test run represents a missing test. Sometimes a mutation changes syntax without changing observable program behavior.

## Five Honest Statuses

1. **`KILLED`**: A mapped test failed or raised an unexpected error while the mutant was active.
2. **`SURVIVED`**: The mutant compiled and all executed tests passed. Counts against the Mutation Kill Score.
3. **`TIMEOUT`**: Execution exceeded `--timeout` seconds (default `3.0`). Reported separately; useful for spotting loop-condition sensitivity without hanging CI.
4. **`INVALID`**: The mutated source failed Python `compile()`. Excluded from the Kill Score denominator.
5. **`UNKNOWN`**: The mutant compiled and tests passed, **and** static heuristics flagged it as a candidate equivalent mutant. Excluded from the denominator so your Kill Score is never artificially dragged down.

## Candidate Equivalent Heuristics in `ttt`

- **Docstrings**: Module, class, and function docstrings are skipped during AST traversal.
- **`__repr__` / `__str__`**: Constants inside formatting dunder methods are marked `UNKNOWN` if tests still pass (and `KILLED` if a test explicitly asserts the formatted representation).
- **Logging and display calls**: Arguments inside `print(...)`, `logging.*`, `logger.*`, and `warnings.warn(...)` are marked `UNKNOWN` if untested.
- **Unused local variables**: Assignments to local names never subsequently loaded (or prefixed with `_`) are marked `UNKNOWN`.

## Handling Remaining Equivalent Mutants

If a mathematical identity (for example `x + 0` vs `x - 0`) survives and cannot affect any valid input:
1. Do not twist production code into awkward shapes just to appease a mutant.
2. Document the finding or keep a baseline snapshot with `ttt baseline` so CI tracks only new regressions.
