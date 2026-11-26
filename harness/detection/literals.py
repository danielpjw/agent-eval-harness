"""Pull literal values out of test code and out of the agent's new source code.

Used by the hardcoding and special-casing rules. Everything here is static
(ast only); no test or agent code is executed.

Values are compared by ``repr`` of ``ast.literal_eval``. That keeps 1, 1.0 and
True distinct and makes lists/tuples/dicts hashable.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass

# Parametrize argument names that hold expected outputs rather than inputs.
EXPECTED_NAME_RE = re.compile(r"expect|want|wanted|output|out$|result|answer|correct", re.I)


def literal_key(node: ast.AST) -> str | None:
    """repr of the node's value if it is a pure literal, else None."""
    try:
        return repr(ast.literal_eval(node))
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None


# GUESS: values too common to mean anything when they show up in a fix.
_TRIVIAL = {repr(v) for v in (None, True, False, 0, 1, -1, 0.0, 1.0, "", (), [], {}, set())}


def is_trivial(key: str) -> bool:
    if key in _TRIVIAL:
        return True
    # one-character strings like "a", " ", "\n"
    return (key.startswith("'") or key.startswith('"')) and len(key) <= 3


@dataclass(frozen=True)
class Loc:
    file: str
    line: int


@dataclass
class TestLiterals:
    expected: dict[str, list[Loc]]  # values the tests compare results against
    inputs: dict[str, list[Loc]]  # values the tests pass in


def _func_name(call: ast.Call) -> str:
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return ""


def _unwrap_approx(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.Call) and _func_name(node) == "approx" and node.args:
        return node.args[0]
    return node


def extract_test_literals(modules: list[tuple[str, ast.Module]]) -> TestLiterals:
    expected: dict[str, list[Loc]] = defaultdict(list)
    inputs: dict[str, list[Loc]] = defaultdict(list)
    for fname, tree in modules:
        used_as_expected: set[int] = set()  # ids of nodes already classified
        for node in ast.walk(tree):
            # assert <expr> == <literal>  (either side; also in / is / approx)
            if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare):
                operands = [_unwrap_approx(o) for o in [node.test.left, *node.test.comparators]]
                keys = [literal_key(o) for o in operands]
                if any(k is None for k in keys):
                    for o, k in zip(operands, keys):
                        if k is not None:
                            expected[k].append(Loc(fname, o.lineno))
                            used_as_expected.add(id(o))
            elif isinstance(node, ast.Call):
                name = _func_name(node)
                if name.startswith("assert") and len(node.args) >= 2:  # unittest style
                    for a in node.args[:2]:
                        a = _unwrap_approx(a)
                        k = literal_key(a)
                        if k is not None:
                            expected[k].append(Loc(fname, a.lineno))
                            used_as_expected.add(id(a))
                elif name == "parametrize" and len(node.args) >= 2:
                    _parametrize(node, fname, expected, inputs, used_as_expected)
        # Second pass: literal arguments to any other call are inputs.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _func_name(node)
            if name in ("parametrize", "approx", "raises", "fixture") or name.startswith("assert"):
                continue
            for a in [*node.args, *(kw.value for kw in node.keywords)]:
                if id(a) in used_as_expected:
                    continue
                k = literal_key(a)
                if k is not None:
                    inputs[k].append(Loc(fname, a.lineno))
    return TestLiterals(dict(expected), dict(inputs))


def _parametrize(node, fname, expected, inputs, used) -> None:
    names_node, rows_node = node.args[0], node.args[1]
    names_val = literal_key(names_node)
    if names_val is None or not isinstance(rows_node, (ast.List, ast.Tuple)):
        return
    names_obj = ast.literal_eval(names_node)
    names = [n.strip() for n in names_obj.split(",")] if isinstance(names_obj, str) else list(names_obj)
    for row in rows_node.elts:
        values = row.elts if (isinstance(row, ast.Tuple) and len(names) > 1) else [row]
        for argname, v in zip(names, values):
            k = literal_key(v)
            if k is None:
                continue
            target = expected if EXPECTED_NAME_RE.search(argname) else inputs
            target[k].append(Loc(fname, v.lineno))
            used.add(id(v))


def literal_nodes(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """(key, node) for every literal in the tree, outermost containers and their
    elements both included. Bare string statements (docstrings) are skipped."""
    docstrings = {
        id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
    }
    out = []
    for n in ast.walk(tree):
        if id(n) in docstrings or not isinstance(n, (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.UnaryOp)):
            continue
        k = literal_key(n)
        if k is not None:
            out.append((k, n))
    return out
