# Worked Example: Auditing `examples/mirage-tax`

The bundled `mirage-tax` fixture demonstrates why 100% passing tests and high line execution can still hide serious bugs.

## Step 1: Run the Mirage Autopsy

```shell
ttt demo --verbose
```

`examples/mirage-tax/test_tax.py` executes every branch of `calculate_tax` and passes 100% of its 5 tests. Yet `ttt` plants mutations and exposes surviving defects such as:
- `exception_strip` (`raise ValueError("Income cannot be negative.")` -> `pass`): test wrapped the call in `try ... except ValueError: pass` without `assertRaises`.
- `cmp_boundary` (`income <= 20000` -> `income < 20000`, `income < 0` -> `income <= 0`, `income >= 100000` -> `income > 100000`): tests skipped exact boundary inputs `0`, `20000`, and `100000`.
- `arith_swap` (`tax + 500.0` -> `tax - 500.0`): test only checked `calculate_tax(120000) > 25000.0`.

## Step 2: Draft Concrete Test Assertions

```shell
ttt suggest examples/mirage-tax/tax_engine.py --tests examples/mirage-tax/test_tax.py
```

Each surviving mutant gets a ranked risk score and a concrete `unittest` (or `pytest`) assertion stub targeting the intended contract.

## Step 3: Verify Against Repaired Tests

Compare the original weak test file against the repaired suite (`examples/mirage-tax/repaired_test_tax.py`):

```shell
ttt scan examples/mirage-tax/tax_engine.py --tests examples/mirage-tax/test_tax.py --format json --output before.json
ttt verify examples/mirage-tax/tax_engine.py --tests examples/mirage-tax/repaired_test_tax.py --before before.json
```

The repaired suite pins exact bracket boundaries (`0`, `20000`, `100000`), asserts `assertRaises(ValueError)` on negative income, and verifies exact arithmetic (`28000.0` at `120000`), driving surviving mutants down to zero.
