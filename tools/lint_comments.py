#!/usr/bin/env python3
import ast
import io
import sys
import tokenize
from pathlib import Path

ROOTS = ("src", "tests", "tools")


def comment_lines(source: str) -> list[int]:
    lines = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.COMMENT:
            continue
        row, col = tok.start
        if row == 1 and col == 0 and tok.string.startswith("#!"):
            continue
        lines.append(row)
    return lines


def docstring_lines(source: str) -> list[int]:
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            lines.append(body[0].lineno)
    return lines


def check(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    found = [f"{path}:{n}: comment" for n in comment_lines(source)]
    found += [f"{path}:{n}: docstring" for n in docstring_lines(source)]
    return found


def main(argv: list[str]) -> int:
    targets = [Path(a) for a in argv] or [Path(r) for r in ROOTS]
    files: list[Path] = []
    for t in targets:
        files.extend(sorted(t.rglob("*.py")) if t.is_dir() else [t])
    problems = [p for f in files if f.suffix == ".py" for p in check(f)]
    for p in problems:
        print(p)
    if problems:
        print(f"{len(problems)} comment(s) or docstring(s) found", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
