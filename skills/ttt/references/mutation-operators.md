# Mutation Operators Reference

Test the Tests (`ttt`) applies twelve AST mutation operator families inside an isolated temporary copy of your code. Never mutate user source files in place.

| Operator | What it changes | Bug class caught |
| --- | --- | --- |
| `bool_negate` | `and` <-> `or`, `not x` -> `x`, `True` <-> `False` | Unchecked boolean flags and inverted guard clauses |
| `cmp_boundary` | `<` <-> `<=`, `>` <-> `>=` | Off-by-one threshold errors in brackets, limits, and pagination |
| `eq_flip` | `==` <-> `!=`, `is` <-> `is not`, `in` <-> `not in` | Identity checks and membership branches never exercised both ways |
| `arith_swap` | `+` <-> `-`, `*` <-> `//`, `/` -> `*`, `%` -> `+` | Tests that assert `> 0` or `isinstance(x, float)` instead of exact arithmetic |
| `const_perturb` | `0` -> `1`, `1` -> `0`, `n` -> `n+1`, floats scaled, strings tagged | Hardcoded rates, multipliers, or status labels never pinned by assertions |
| `return_sabotage` | `return expr` -> `return None` (and `return None` -> `return 0`) | Smoke tests that call functions without asserting return values |
| `branch_drop` | `if cond:` forced to `False` (or `True` when `else` exists) | Dead branches or unasserted conditional side effects |
| `exception_strip` | `raise ...` -> `pass`, `except ...: body` -> `pass` | Swallowed exceptions or missing `assertRaises` / `pytest.raises` checks |
| `await_strip` | `await expr` -> `expr` | Async helpers whose coroutines are never awaited or asserted in tests |
| `slice_boundary` | `items[1:]` -> `items[0:]`, `items[:n]` -> `items[:n-1]` | Off-by-one slice bounds in windowing, pagination, or prefix/suffix parsing |
| `default_arg_flip` | Default argument literals/containers flipped (`True` <-> `False`, `None` -> `0`, `0` -> `1`, `"x"` -> `""`, `[]` -> `[None]`) | Callers relying on untested default parameter values |
| `decorator_strip` | Removes a decorator from functions, async functions, and classes (`@dec` -> removed) | Untested auth guards, caching, `@staticmethod`/`@property`, and wrapper decorators |

## Selecting Specific Operators

Pass `--operators` with a comma-separated subset for targeted checks:

```shell
ttt scan src/ --operators cmp_boundary,exception_strip,return_sabotage
```
