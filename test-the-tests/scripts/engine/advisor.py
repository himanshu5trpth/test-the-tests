"""Risk ranking and concrete test assertion drafting for surviving mutants."""

from __future__ import annotations

from .models import Mutant

OPERATOR_RISK: dict[str, tuple[int, str]] = {
    "exception_strip": (92, "critical"),
    "return_sabotage": (90, "critical"),
    "cmp_boundary": (85, "high"),
    "eq_flip": (84, "high"),
    "bool_negate": (82, "high"),
    "branch_drop": (80, "high"),
    "arith_swap": (78, "high"),
    "const_perturb": (65, "medium"),
}


def score_mutant_risk(mutant: Mutant) -> tuple[int, str]:
    base, level = OPERATOR_RISK.get(mutant.operator, (60, "medium"))
    if mutant.status == "UNKNOWN":
        return (25, "low")
    if mutant.status != "SURVIVED":
        return (0, "low")
    # Boost risk if mutant is in non-trivial conditional or return path
    if "raise" in mutant.original or "return" in mutant.original:
        base = min(98, base + 4)
    return base, level


def draft_assertion_stub(
    mutant: Mutant,
    *,
    runner: str = "unittest",
    context_args: list[str] | None = None,
) -> str:
    """Draft a concrete test assertion stub targeting expected contract behavior.

    Note: Always strengthen tests against expected specifications; never alter
    production code solely to appease a mutant.
    """
    fn = mutant.function.split(".")[-1] if mutant.function != "<module>" else "target_fn"
    args_str = ", ".join(context_args or ["..."])
    call_expr = f"{fn}({args_str})"
    test_name = f"test_{fn}_{mutant.operator}_line_{mutant.line}".replace("-", "_")

    if mutant.operator == "cmp_boundary":
        hint = f"Pin exact threshold boundary (`{mutant.original}` vs `{mutant.mutated}`)"
        body = (
            f"    # {hint}\n"
            f"    boundary_val = {call_expr}  # pass exact boundary value\n"
            f"    assert boundary_val == expected_at_boundary"
            if runner == "pytest"
            else f"    # {hint}\n"
            f"    boundary_val = {call_expr}  # pass exact boundary value\n"
            f"    self.assertEqual(boundary_val, expected_at_boundary)"
        )
    elif mutant.operator == "exception_strip":
        hint = f"Verify expected exception/recovery when `{mutant.original}` triggers"
        if runner == "pytest":
            body = (
                f"    # {hint}\n"
                f"    with pytest.raises(ValueError):  # replace with expected exception type\n"
                f"        {call_expr}"
            )
        else:
            body = (
                f"    # {hint}\n"
                f"    with self.assertRaises(ValueError):  # replace with expected exception type\n"
                f"        {call_expr}"
            )
    elif mutant.operator == "return_sabotage":
        hint = f"Assert exact non-None return value (mutant replaced `{mutant.original}` with `{mutant.mutated}`)"
        if runner == "pytest":
            body = (
                f"    # {hint}\n"
                f"    result = {call_expr}\n"
                f"    assert result is not None\n"
                f"    assert result == expected_value"
            )
        else:
            body = (
                f"    # {hint}\n"
                f"    result = {call_expr}\n"
                f"    self.assertIsNotNone(result)\n"
                f"    self.assertEqual(result, expected_value)"
            )
    elif mutant.operator == "branch_drop":
        hint = f"Exercise both true and false branches of `{mutant.original}`"
        if runner == "pytest":
            body = (
                f"    # {hint}\n"
                f"    assert {fn}(...) != {fn}(...)  # inputs hitting both branches must differ"
            )
        else:
            body = (
                f"    # {hint}\n"
                f"    self.assertNotEqual({fn}(...), {fn}(...))  # inputs hitting both branches must differ"
            )
    elif mutant.operator in {"bool_negate", "eq_flip"}:
        hint = f"Add positive & negative cases distinguishing `{mutant.original}` from `{mutant.mutated}`"
        if runner == "pytest":
            body = (
                f"    # {hint}\n"
                f"    assert {call_expr} == expected_matching_case\n"
                f"    assert {fn}(...) == expected_non_matching_case"
            )
        else:
            body = (
                f"    # {hint}\n"
                f"    self.assertEqual({call_expr}, expected_matching_case)\n"
                f"    self.assertEqual({fn}(...), expected_non_matching_case)"
            )
    else:
        hint = f"Assert exact numeric/string output (`{mutant.original}` vs `{mutant.mutated}`)"
        if runner == "pytest":
            body = (
                f"    # {hint}\n"
                f"    assert {call_expr} == expected_exact_output"
            )
        else:
            body = (
                f"    # {hint}\n"
                f"    self.assertEqual({call_expr}, expected_exact_output)"
            )

    if runner == "pytest":
        return f"def {test_name}():\n{body}"
    return f"def {test_name}(self):\n{body}"


def enrich_survivors(
    mutants: list[Mutant],
    *,
    runner: str = "unittest",
    arg_lookup: dict[str, list[str]] | None = None,
) -> None:
    """Populate risk scores and suggested assertion stubs for surviving mutants."""
    lookup = arg_lookup or {}
    for m in mutants:
        score, level = score_mutant_risk(m)
        m.risk_score = score
        m.risk_level = level
        if m.status == "SURVIVED":
            m.suggested_assertion = draft_assertion_stub(
                m,
                runner=runner,
                context_args=lookup.get(f"{m.file}:{m.function}"),
            )


def rank_survivors(mutants: list[Mutant]) -> list[Mutant]:
    """Return surviving mutants sorted from highest defect risk to lowest."""
    survivors = [m for m in mutants if m.status == "SURVIVED"]
    return sorted(survivors, key=lambda m: (-m.risk_score, m.file, m.line, m.id))
