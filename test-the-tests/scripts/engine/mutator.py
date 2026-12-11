"""AST-based Python mutation generator operating strictly on temporary copies."""

from __future__ import annotations

import ast
import copy
import difflib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .models import DEFAULT_OPERATORS

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".ttt",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "node_modules",
    "dist",
    "build",
    "site-packages",
}

TEST_DIR_NAMES = {"tests", "test", "__tests__"}
LOG_OR_REPR_FUNCS = {"print", "warn", "warning", "info", "debug", "error", "exception", "critical", "log"}
REPR_METHOD_NAMES = {"__repr__", "__str__"}


@dataclass
class CandidateMutant:
    file: Path
    rel_path: str
    function: str
    line: int
    col: int
    operator: str
    original: str
    mutated: str
    mutated_source: str
    diff: str
    equivalent_hint: str = ""
    compile_error: str = ""
    context_args: list[str] | None = None
    context_code: str = ""


def is_test_file(path: Path) -> bool:
    name = path.name
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name.startswith("repaired_test_")
        or name in {"conftest.py", "setup.py"}
    )


def discover_python_targets(
    target_path: Path,
    *,
    tests_path: Path | None = None,
    diff_lines: dict[str, set[int]] | None = None,
) -> list[Path]:
    """Return sorted Python source files to mutate (never test files)."""
    if target_path.is_file():
        return [target_path] if target_path.suffix == ".py" else []

    files: list[Path] = []
    tests_resolved = tests_path.resolve() if tests_path else None
    for root, dirs, names in os.walk(target_path):
        root_p = Path(root)
        dirs[:] = sorted(
            d for d in dirs if d not in SKIP_DIRS and d not in TEST_DIR_NAMES and not d.startswith(".")
        )
        for name in sorted(names):
            if not name.endswith(".py"):
                continue
            cand = root_p / name
            if is_test_file(cand):
                continue
            if tests_resolved and tests_resolved != target_path.resolve():
                if tests_resolved.is_file() and cand.resolve() == tests_resolved:
                    continue
                if tests_resolved.is_dir() and tests_resolved in cand.resolve().parents:
                    continue
            if diff_lines is not None:
                rel = cand.resolve().relative_to(target_path.resolve()).as_posix()
                if rel not in diff_lines and cand.name not in diff_lines:
                    continue
            files.append(cand)
    return files


def get_git_diff_lines(repo_dir: Path) -> dict[str, set[int]]:
    """Parse `git diff -U0` (working tree + staged, or HEAD~1 if clean) to changed line numbers."""
    changed: dict[str, set[int]] = {}
    commands = [
        ["git", "diff", "-U0", "HEAD"],
        ["git", "diff", "-U0"],
    ]
    raw = ""
    for cmd in commands:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = proc.stdout
            break

    if not raw:
        return changed

    current_file: str | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
    for line in raw.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip().replace("\\", "/")
            changed.setdefault(current_file, set())
        elif line.startswith("@@ ") and current_file:
            m = hunk_re.match(line)
            if m:
                start = int(m.group(1))
                count = int(m.group(2) or "1")
                if count == 0:
                    changed[current_file].add(start)
                else:
                    for ln in range(start, start + count):
                        changed[current_file].add(ln)
    return changed


def _build_line_offsets(source: str) -> list[int]:
    offsets = [0]
    for ln in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(ln))
    return offsets


def _node_span(source: str, line_offsets: list[int], node: ast.AST) -> tuple[int, int] | None:
    lineno = getattr(node, "lineno", None)
    col = getattr(node, "col_offset", None)
    end_lineno = getattr(node, "end_lineno", None)
    end_col = getattr(node, "end_col_offset", None)
    if None in (lineno, col, end_lineno, end_col):
        return None
    if lineno - 1 >= len(line_offsets) or end_lineno - 1 >= len(line_offsets):
        return None
    start_line_text = source.splitlines(keepends=True)[lineno - 1].encode("utf-8")
    end_line_text = source.splitlines(keepends=True)[end_lineno - 1].encode("utf-8")
    start_char = len(start_line_text[:col].decode("utf-8", errors="replace"))
    end_char = len(end_line_text[:end_col].decode("utf-8", errors="replace"))
    return line_offsets[lineno - 1] + start_char, line_offsets[end_lineno - 1] + end_char


def _compact_diff(original_src: str, mutated_src: str, rel_path: str) -> str:
    diff_lines = list(
        difflib.unified_diff(
            original_src.splitlines(),
            mutated_src.splitlines(),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=1,
            lineterm="",
        )
    )
    return "\n".join(diff_lines[:14])


def _is_docstring_node(parent: ast.AST | None, node: ast.AST) -> bool:
    if not isinstance(parent, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    if not parent.body or parent.body[0] is not node:
        return False
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def _find_unused_locals(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    assigned: set[str] = set()
    loaded: set[str] = set()
    for sub in ast.walk(func_node):
        if isinstance(sub, ast.Name):
            if isinstance(sub.ctx, ast.Store):
                assigned.add(sub.id)
            elif isinstance(sub.ctx, (ast.Load, ast.Del)):
                loaded.add(sub.id)
    return assigned - loaded


def _equivalent_hint(
    ancestors: list[ast.AST],
    node: ast.AST,
    func_name: str,
    unused_locals: set[str],
) -> str:
    if func_name in REPR_METHOD_NAMES:
        return "Candidate equivalent mutant: inside __repr__/__str__ formatting method."
    for anc in reversed(ancestors):
        if isinstance(anc, ast.Call):
            fn = anc.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if name in LOG_OR_REPR_FUNCS:
                return f"Candidate equivalent mutant: inside display/logging call `{name}(...)`."
        if isinstance(anc, ast.Assign) and len(anc.targets) == 1 and isinstance(anc.targets[0], ast.Name):
            target_id = anc.targets[0].id
            if target_id in unused_locals or target_id.startswith("_"):
                return f"Candidate equivalent mutant: assigned to unused variable `{target_id}`."
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("__"):
        return "Candidate equivalent mutant: internal marker string."
    return ""


class _Collector(ast.NodeVisitor):
    def __init__(self, source: str, file_path: Path, rel_path: str, operators: set[str]) -> None:
        self.source = source
        self.lines = source.splitlines()
        self.line_offsets = _build_line_offsets(source)
        self.file_path = file_path
        self.rel_path = rel_path
        self.operators = operators
        self.ancestors: list[ast.AST] = []
        self.func_stack: list[tuple[str, list[str], set[str]]] = []
        self.mutants: list[CandidateMutant] = []
        self.seen: set[tuple[int, str, str, str]] = set()

    def _current_func(self) -> tuple[str, list[str], set[str]]:
        if self.func_stack:
            return self.func_stack[-1]
        return "<module>", [], set()

    def _emit(
        self,
        *,
        node: ast.AST,
        operator: str,
        orig_text: str,
        mut_text: str,
        span_node: ast.AST | None = None,
        span_override: tuple[int, int] | None = None,
        fallback_ast_mutator=None,
    ) -> None:
        if operator not in self.operators:
            return
        line = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0)
        func_name, args, unused = self._current_func()
        key = (line, operator, orig_text, mut_text)
        if key in self.seen or orig_text == mut_text:
            return
        self.seen.add(key)

        target_span_node = span_node or node
        span = span_override if span_override is not None else _node_span(self.source, self.line_offsets, target_span_node)
        mutated_source = ""
        if span is not None:
            s, e = span
            mutated_source = self.source[:s] + mut_text + self.source[e:]

        compile_error = ""
        try:
            compile(mutated_source, str(self.file_path), "exec")
        except SyntaxError as err:
            if fallback_ast_mutator is not None:
                try:
                    alt = fallback_ast_mutator()
                    compile(alt, str(self.file_path), "exec")
                    mutated_source = alt
                    compile_error = ""
                except Exception as err2:  # pragma: no cover - defensive
                    compile_error = f"SyntaxError: {err2}"
            else:
                compile_error = f"SyntaxError: {err.msg}"

        eq_hint = _equivalent_hint(self.ancestors, node, func_name, unused)
        diff = _compact_diff(self.source, mutated_source, self.rel_path)
        ctx = self.lines[line - 1].strip() if 0 <= line - 1 < len(self.lines) else orig_text
        self.mutants.append(
            CandidateMutant(
                file=self.file_path,
                rel_path=self.rel_path,
                function=func_name,
                line=line,
                col=col,
                operator=operator,
                original=orig_text,
                mutated=mut_text,
                mutated_source=mutated_source,
                diff=diff,
                equivalent_hint=eq_hint,
                compile_error=compile_error,
                context_args=list(args),
                context_code=ctx,
            )
        )

    def generic_visit(self, node: ast.AST) -> None:
        parent = self.ancestors[-1] if self.ancestors else None
        if _is_docstring_node(parent, node):
            return
        self.ancestors.append(node)
        super().generic_visit(node)
        self.ancestors.pop()

    def _mutate_defaults(self, args: ast.arguments) -> None:
        if "default_arg_flip" not in self.operators:
            return
        defaults: list[ast.expr] = list(args.defaults) + [d for d in args.kw_defaults if d is not None]
        for default in defaults:
            if isinstance(default, ast.Constant):
                val = default.value
                orig = repr(val)
                if val is None:
                    mut = "0"
                elif isinstance(val, bool):
                    mut = repr(not val)
                elif isinstance(val, int):
                    mut = repr(1 if val == 0 else (0 if val == 1 else val + 1))
                elif isinstance(val, float):
                    mut_val = round(val + 0.05, 4) if val == 0.0 else round(val * 1.1 + 0.01, 4)
                    mut = repr(mut_val if mut_val != val else val + 1.0)
                elif isinstance(val, str):
                    mut = repr("" if val else "__ttt__")
                else:
                    continue
                self._emit(node=default, operator="default_arg_flip", orig_text=orig, mut_text=mut)
            elif isinstance(default, ast.List):
                orig = ast.unparse(default)
                mut = "[None]" if not default.elts else "[]"
                self._emit(node=default, operator="default_arg_flip", orig_text=orig, mut_text=mut)
            elif isinstance(default, ast.Dict):
                orig = ast.unparse(default)
                mut = '{"__ttt__": 1}' if not default.keys else "{}"
                self._emit(node=default, operator="default_arg_flip", orig_text=orig, mut_text=mut)
            elif isinstance(default, ast.Tuple):
                orig = ast.unparse(default)
                mut = "(None,)" if not default.elts else "()"
                self._emit(node=default, operator="default_arg_flip", orig_text=orig, mut_text=mut)

    def _mutate_decorators(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        if "decorator_strip" not in self.operators:
            return
        for dec in node.decorator_list:
            start_line = getattr(dec, "lineno", None)
            end_line = getattr(dec, "end_lineno", start_line)
            if start_line is None or end_line is None:
                continue
            if start_line - 1 >= len(self.line_offsets) or end_line >= len(self.line_offsets):
                continue
            line_start = self.line_offsets[start_line - 1]
            line_end = self.line_offsets[end_line]
            orig = f"@{ast.unparse(dec)}"
            self._emit(
                node=dec,
                operator="decorator_strip",
                orig_text=orig,
                mut_text="",
                span_override=(line_start, line_end),
            )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._mutate_decorators(node)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        args = [a.arg for a in node.args.args if a.arg not in {"self", "cls"}]
        prefix = f"{self.func_stack[-1][0]}." if self.func_stack else ""
        # Check if parent in ancestors is ClassDef
        if self.ancestors and isinstance(self.ancestors[-1], ast.ClassDef):
            prefix = f"{self.ancestors[-1].name}."
        self.func_stack.append((f"{prefix}{node.name}", args, _find_unused_locals(node)))
        self._mutate_decorators(node)
        self._mutate_defaults(node.args)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        args = [a.arg for a in node.args.args if a.arg not in {"self", "cls"}]
        prefix = f"{self.ancestors[-1].name}." if self.ancestors and isinstance(self.ancestors[-1], ast.ClassDef) else ""
        self.func_stack.append((f"{prefix}{node.name}", args, _find_unused_locals(node)))
        self._mutate_decorators(node)
        self._mutate_defaults(node.args)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_Await(self, node: ast.Await) -> None:
        orig = ast.unparse(node)
        mut = ast.unparse(node.value)
        self._emit(node=node, operator="await_strip", orig_text=orig, mut_text=mut)
        self.generic_visit(node)

    def visit_Slice(self, node: ast.Slice) -> None:
        def _int_val(expr: ast.expr | None) -> int | None:
            if isinstance(expr, ast.Constant) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
                return expr.value
            if (
                isinstance(expr, ast.UnaryOp)
                and isinstance(expr.op, ast.USub)
                and isinstance(expr.operand, ast.Constant)
                and isinstance(expr.operand.value, int)
                and not isinstance(expr.operand.value, bool)
            ):
                return -expr.operand.value
            return None

        lower_val = _int_val(node.lower)
        upper_val = _int_val(node.upper)
        if lower_val is not None:
            new_lower = lower_val - 1 if lower_val > 0 else lower_val + 1
            orig = ast.unparse(node.lower)
            self._emit(node=node.lower, operator="slice_boundary", orig_text=orig, mut_text=repr(new_lower))
        if upper_val is not None:
            new_upper = upper_val - 1 if upper_val > 0 else upper_val + 1
            orig = ast.unparse(node.upper)
            self._emit(node=node.upper, operator="slice_boundary", orig_text=orig, mut_text=repr(new_upper))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        orig = ast.unparse(node)
        cloned = copy.deepcopy(node)
        cloned.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        self._emit(node=node, operator="bool_negate", orig_text=orig, mut_text=ast.unparse(cloned))
        self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        if isinstance(node.op, ast.Not):
            orig = ast.unparse(node)
            mut = ast.unparse(node.operand)
            self._emit(node=node, operator="bool_negate", orig_text=orig, mut_text=mut)
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        # branch_drop: force True or False on condition
        orig_test = ast.unparse(node.test)
        self._emit(node=node.test, operator="branch_drop", orig_text=orig_test, mut_text="False")
        if node.orelse:
            self._emit(node=node.test, operator="branch_drop", orig_text=orig_test, mut_text="True")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if len(node.ops) == 1:
            op = node.ops[0]
            orig = ast.unparse(node)
            cmp_map: dict[type[ast.cmpop], ast.cmpop] = {
                ast.Lt: ast.LtE(),
                ast.LtE: ast.Lt(),
                ast.Gt: ast.GtE(),
                ast.GtE: ast.Gt(),
            }
            eq_map: dict[type[ast.cmpop], ast.cmpop] = {
                ast.Eq: ast.NotEq(),
                ast.NotEq: ast.Eq(),
                ast.Is: ast.IsNot(),
                ast.IsNot: ast.Is(),
                ast.In: ast.NotIn(),
                ast.NotIn: ast.In(),
            }
            if type(op) in cmp_map:
                cloned = copy.deepcopy(node)
                cloned.ops[0] = cmp_map[type(op)]
                self._emit(node=node, operator="cmp_boundary", orig_text=orig, mut_text=ast.unparse(cloned))
            elif type(op) in eq_map:
                cloned = copy.deepcopy(node)
                cloned.ops[0] = eq_map[type(op)]
                self._emit(node=node, operator="eq_flip", orig_text=orig, mut_text=ast.unparse(cloned))
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        op_map: dict[type[ast.operator], ast.operator] = {
            ast.Add: ast.Sub(),
            ast.Sub: ast.Add(),
            ast.Mult: ast.FloorDiv(),
            ast.FloorDiv: ast.Mult(),
            ast.Div: ast.Mult(),
            ast.Mod: ast.Add(),
        }
        if type(node.op) in op_map:
            orig = ast.unparse(node)
            cloned = copy.deepcopy(node)
            cloned.op = op_map[type(node.op)]
            self._emit(node=node, operator="arith_swap", orig_text=orig, mut_text=f"({ast.unparse(cloned)})")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        val = node.value
        # Skip subscript keys, slice bounds, default args, type annotations, and dict keys
        # handled by dedicated operators or where mutation creates noisy crashes.
        parent = self.ancestors[-1] if self.ancestors else None
        if isinstance(parent, (ast.Slice, ast.arguments)):
            return
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.USub):
            grandparent = self.ancestors[-2] if len(self.ancestors) >= 2 else None
            if isinstance(grandparent, ast.Slice):
                return
        if isinstance(val, bool):
            orig = repr(val)
            mut = repr(not val)
            self._emit(node=node, operator="bool_negate", orig_text=orig, mut_text=mut)
        elif isinstance(val, int):
            orig = repr(val)
            mut_val = 1 if val == 0 else (0 if val == 1 else val + 1)
            self._emit(node=node, operator="const_perturb", orig_text=orig, mut_text=repr(mut_val))
        elif isinstance(val, float):
            orig = repr(val)
            mut_val = round(val + 0.05, 4) if val == 0.0 else round(val * 1.1 + 0.01, 4)
            if mut_val == val:
                mut_val = val + 1.0
            self._emit(node=node, operator="const_perturb", orig_text=orig, mut_text=repr(mut_val))
        elif isinstance(val, str) and val and not isinstance(parent, ast.JoinedStr):
            in_raise = any(isinstance(anc, ast.Raise) for anc in self.ancestors)
            if not isinstance(parent, ast.Subscript) and not in_raise:
                orig = repr(val)
                self._emit(node=node, operator="const_perturb", orig_text=orig, mut_text=repr(f"__ttt_{val}__"))

    def visit_Return(self, node: ast.Return) -> None:
        if node.value is not None:
            is_none_const = isinstance(node.value, ast.Constant) and node.value.value is None
            orig = ast.unparse(node)
            mut = "return 0" if is_none_const else "return None"
            self._emit(node=node, operator="return_sabotage", orig_text=orig, mut_text=mut)
        self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise) -> None:
        orig = ast.unparse(node)
        self._emit(node=node, operator="exception_strip", orig_text=orig, mut_text="pass")
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.body and not (len(node.body) == 1 and isinstance(node.body[0], ast.Pass)):
            first = node.body[0]
            last = node.body[-1]
            span_start = _node_span(self.source, self.line_offsets, first)
            span_end = _node_span(self.source, self.line_offsets, last)
            if span_start and span_end:
                s = span_start[0]
                e = span_end[1]
                orig = self.source[s:e]
                mutated_source = self.source[:s] + "pass" + self.source[e:]
                compile_error = ""
                try:
                    compile(mutated_source, str(self.file_path), "exec")
                except SyntaxError as err:
                    compile_error = f"SyntaxError: {err.msg}"
                func_name, args, unused = self._current_func()
                key = (first.lineno, "exception_strip", orig.strip()[:60], "pass")
                if "exception_strip" in self.operators and key not in self.seen:
                    self.seen.add(key)
                    self.mutants.append(
                        CandidateMutant(
                            file=self.file_path,
                            rel_path=self.rel_path,
                            function=func_name,
                            line=first.lineno,
                            col=first.col_offset,
                            operator="exception_strip",
                            original=orig.splitlines()[0].strip(),
                            mutated="pass",
                            mutated_source=mutated_source,
                            diff=_compact_diff(self.source, mutated_source, self.rel_path),
                            equivalent_hint="",
                            compile_error=compile_error,
                            context_args=list(args),
                            context_code=f"except {ast.unparse(node.type) if node.type else ''}:",
                        )
                    )
        self.generic_visit(node)


def generate_mutants(
    files: Iterable[Path],
    *,
    root_dir: Path,
    operators: Iterable[str] | None = None,
    max_mutants: int = 80,
    diff_lines: dict[str, set[int]] | None = None,
) -> list[CandidateMutant]:
    """Generate deterministic AST mutants for `files` without modifying disk."""
    op_set = set(operators or DEFAULT_OPERATORS)
    all_mutants: list[CandidateMutant] = []
    root_resolved = root_dir.resolve()

    for file_path in files:
        source = file_path.read_text(encoding="utf-8")
        try:
            rel_path = file_path.resolve().relative_to(root_resolved).as_posix()
        except ValueError:
            rel_path = file_path.name

        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError:
            continue

        collector = _Collector(source, file_path, rel_path, op_set)
        collector.visit(tree)

        for cand in collector.mutants:
            if diff_lines is not None:
                allowed = diff_lines.get(rel_path) or diff_lines.get(file_path.name) or set()
                if allowed and cand.line not in allowed:
                    continue
            all_mutants.append(cand)
            if max_mutants > 0 and len(all_mutants) >= max_mutants:
                return all_mutants

    return all_mutants
