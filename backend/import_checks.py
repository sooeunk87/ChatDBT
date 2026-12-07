"""Compile a bounded subset of imported CHECK expressions from typed operands."""
import math
import re
from itertools import product

from backend.import_types import comparison_sql, is_exact_text

OPS = {"=", "!=", "<>", "<", "<=", ">", ">="}


def date_pattern_globs(pattern):
    if not isinstance(pattern, str) or len(pattern) > 120 or not pattern.startswith("^") or not pattern.endswith("$"):
        raise ValueError("완전히 고정된 숫자 REGEXP 패턴만 변환할 수 있습니다.")

    def sequence(text):
        result = ""
        while text:
            match = re.match(r"(\[[0-9]-[0-9]\]|[0-9])(?:\{([1-9])\})?", text)
            if not match:
                raise ValueError("지원하지 않는 REGEXP 문자 또는 반복입니다.")
            result += match[1] * int(match[2] or 1)
            text = text[match.end():]
        if not result:
            raise ValueError("빈 REGEXP 분기는 지원하지 않습니다.")
        return result

    parts = re.split(r"\(([^()]*)\)", pattern[1:-1])
    choices = [list(map(sequence, part.split("|"))) if i % 2 else [sequence(part) if part else ""]
               for i, part in enumerate(parts)]
    if math.prod(map(len, choices)) > 32:
        raise ValueError("REGEXP 분기 수 제한을 초과했습니다.")
    return ["".join(row) for row in product(*choices)]


def render_check(node, columns, identifier, *, sqlite=True, depth=0):
    if depth > 24 or not isinstance(node, list) or not node:
        raise ValueError("지원하지 않는 복합 CHECK 구조입니다.")
    kind, *args = node
    if not isinstance(kind, str):
        raise ValueError("지원하지 않는 복합 CHECK 연산입니다.")

    def render(child):
        return render_check(child, columns, identifier, sqlite=sqlite, depth=depth+1)

    if kind == "column" and len(args) == 1 and isinstance(args[0], str) and args[0] in columns:
        return identifier(columns[args[0]].name)
    if kind == "literal" and len(args) == 1:
        value = args[0]
        if type(value) is str and len(value) <= 4000 and "\0" not in value:
            if not sqlite:
                value = value.replace("\\", "\\\\")
            return "'" + value.replace("'", "''") + "'"
        if type(value) is int and -(2**63) <= value < 2**63 or type(value) is float and math.isfinite(value):
            return repr(value)
        if value is None:
            return "NULL"
    if kind in ("AND", "OR", "IS", "IS NOT", *OPS) and len(args) == 2:
        left, right = map(render, args)
        col = columns[args[0][1]] if args[0][0] == "column" else None
        if sqlite and kind in OPS and col and is_exact_text(col):
            if args[1][0] != "literal":
                raise ValueError("정밀 수치 컬럼의 직접 비교를 변환할 수 없습니다.")
            return "(" + comparison_sql(col, left, "!=" if kind == "<>" else kind, [args[1][1]]) + ")"
        if sqlite and kind in OPS and args[1][0] == "column" and is_exact_text(columns[args[1][1]]):
            raise ValueError("오른쪽 정밀 수치 컬럼 비교를 안전하게 변환할 수 없습니다.")
        return f"({left} {kind} {right})"
    if kind in ("IN", "NOT IN") and 2 <= len(args) <= 81:
        col = columns[args[0][1]] if args[0][0] == "column" and args[0][1] in columns else None
        if sqlite and col and is_exact_text(col):
            if any(len(arg) != 2 or arg[0] != "literal" for arg in args[1:]):
                raise ValueError("정밀 수치 IN에는 리터럴만 사용할 수 있습니다.")
            value = comparison_sql(col, render(args[0]), "IN", [arg[1] for arg in args[1:]])
            return f"(NOT ({value}))" if kind == "NOT IN" else f"({value})"
        return f"({render(args[0])} {kind} ({', '.join(map(render, args[1:]))}))"
    if kind == "BETWEEN" and len(args) == 3:
        return f"({render(['AND', ['>=', args[0], args[1]], ['<=', args[0], args[2]]])})"
    if kind in ("date", "json_valid") and len(args) == 1:
        operand = render(args[0])
        if kind == "date":
            return f"date({operand}, '+0 days')" if sqlite else f"CAST({operand} AS DATE)"
        return f"json_valid({operand})"
    if kind == "REGEXP" and len(args) == 2 and isinstance(args[1], list) and args[1][:1] == ["literal"]:
        left, right = map(render, args)
        if not sqlite:
            return f"({left} REGEXP {right})"
        return "(" + " OR ".join(f"{left} GLOB '{glob}'" for glob in date_pattern_globs(args[1][1])) + ")"
    raise ValueError("지원하지 않는 복합 CHECK 연산 또는 컬럼 참조입니다.")
