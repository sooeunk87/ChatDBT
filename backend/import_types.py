"""Portable SQLite representations of imported MySQL-family column domains."""
import re
from decimal import Decimal, InvalidOperation, localcontext

INTEGER_BITS = {"BOOLEAN": 8, "TINYINT": 8, "SMALLINT": 16, "MEDIUMINT": 24,
                "INT": 32, "INTEGER": 32, "BIGINT": 64}


def bounds(source):
    bits = INTEGER_BITS[source.type]
    return (
        (0, 2**bits - 1) if source.unsigned else (-2**(bits - 1), 2**(bits - 1) - 1)
    )


def quote(value):
    if "\x00" in value:
        raise ValueError("기본값과 도메인 값에 NUL 문자를 사용할 수 없습니다.")
    return "'" + value.replace("'", "''") + "'"


def convert_value(column, value):
    source = column.source
    if source is None or value is None:
        return value
    kind = source.type
    if kind in INTEGER_BITS:
        if type(value) not in (str, int, bool) or (type(value) is str and not re.fullmatch(r"[+-]?\d{1,20}", value)):
            raise ValueError(f"{column.name}: 유효한 정수 값이 필요합니다.")
        parsed = int(value)
        low, high = bounds(source)
        if not low <= parsed <= high or column.type == "INTEGER" and parsed >= 2**63:
            raise ValueError(f"{column.name}: 원본 정수 범위 또는 SQLite 자동 증가 범위를 벗어났습니다.")
        return str(parsed) if column.type == "TEXT" else parsed
    if kind == "DECIMAL":
        if type(value) not in (str, int) or not re.fullmatch(r"[+-]?\d{0,65}(?:\.\d{0,65})?(?:[eE][+-]?\d{1,3})?", str(value)):
            raise ValueError(f"{column.name}: 정확한 DECIMAL 값을 문자열로 입력하세요.")
        try:
            number = Decimal(value)
            if not number.is_finite() or source.unsigned and number < 0:
                raise InvalidOperation
            with localcontext() as context:
                context.prec = 70
                fixed = number.quantize(Decimal((0, (1,), -source.scale)))
            if fixed != number or fixed.copy_abs().adjusted() >= source.precision - source.scale and fixed:
                raise InvalidOperation
            return format(fixed.copy_abs() if not fixed else fixed, "f")
        except InvalidOperation as exc:
            raise ValueError(f"{column.name}: DECIMAL 정밀도, 스케일 또는 부호를 보존할 수 없습니다.") from exc
    if column.type == "REAL" and type(value) in (int, float):
        return float(value)
    if column.type == "BLOB":
        if value == "":
            return b""
        if type(value) is not bytes:
            raise ValueError(f"{column.name}: 바이너리는 --hex-blob으로 덤프한 값이 필요합니다.")
    if kind == "SET":
        if type(value) is not str:
            raise ValueError(f"{column.name}: SET에는 쉼표로 구분한 문자열을 사용하세요.")
        members = value.split(",") if value else []
        if len(set(members)) != len(members) or not set(members) <= set(source.choices):
            raise ValueError(f"{column.name}: SET 목록에 중복되거나 허용되지 않는 값이 있습니다.")
        return ",".join(member for member in source.choices if member in members)
    if kind == "ENUM" and value not in source.choices:
        raise ValueError(f"{column.name}: ENUM에 정의되지 않은 값입니다.")
    if kind in ("VARCHAR", "CHAR") and (type(value) is not str or len(value) > source.length or "\x00" in value):
        raise ValueError(f"{column.name}: 문자열이 원본 길이 제한을 벗어났습니다.")
    return value


def is_exact_text(column):
    return column.source is not None and (column.source.type == "DECIMAL" or
                                          column.source.type in INTEGER_BITS and column.type == "TEXT")


def domain_sql(column, name):
    source = column.source
    kind = source.type
    if kind in INTEGER_BITS and column.type == "INTEGER":
        low, high = bounds(source)
        return f"typeof({name}) = 'integer' AND {name} BETWEEN {low} AND {min(high, 2**63 - 1)}"
    if is_exact_text(column):
        if kind == "DECIMAL":
            scale = source.scale
            integer_width = max(1, source.precision - scale)
        else:
            scale, integer_width = 0, 20
        negative = f"substr({name}, 1, 1) = '-'"
        raw = name if source.unsigned else f"(CASE WHEN {negative} THEN substr({name}, 2) ELSE {name} END)"
        whole = f"substr({raw}, 1, length({raw}) - {scale + 1})" if scale else raw
        checks = [f"typeof({name}) = 'text'", f"instr({name}, char(0)) = 0",
                  f"length({whole}) BETWEEN 1 AND {integer_width}", f"{whole} NOT GLOB '*[^0-9]*'",
                  f"(length({whole}) = 1 OR substr({whole}, 1, 1) <> '0')"]
        if scale:
            checks.extend([f"substr({raw}, -{scale + 1}, 1) = '.'",
                           f"substr({raw}, -{scale}) NOT GLOB '*[^0-9]*'"])
        if kind in INTEGER_BITS:
            maximum = str(bounds(source)[1])
            checks.append(f"(length({raw}) < {len(maximum)} OR {raw} <= '{maximum}')")
        elif source.precision == scale:
            checks.append(f"{whole} = '0'")
        if not source.unsigned:
            checks.append(f"(NOT ({negative}) OR {raw} <> {quote('0.' + '0' * scale if scale else '0')})")
        return " AND ".join(checks)
    if kind in ("BINARY", "VARBINARY"):
        operation = "=" if kind == "BINARY" else "<="
        return f"typeof({name}) = 'blob' AND length({name}) {operation} {source.length}"
    if kind == "JSON":
        return f"typeof({name}) = 'text' AND json_valid({name})"
    if kind in ("VARCHAR", "CHAR"):
        return f"typeof({name}) = 'text' AND instr({name}, char(0)) = 0 AND length({name}) <= {source.length}"
    if kind == "ENUM":
        return f"{name} IN ({', '.join(map(quote, source.choices))})"
    if kind == "SET":
        wrapped = f"(',' || {name} || ',')"
        elements = " || ".join(f"CASE WHEN instr({wrapped}, {quote(',' + v + ',')}) > 0 "
                               f"THEN {quote(v + ',')} ELSE '' END" for v in source.choices)
        return f"{name} = rtrim({elements}, ',')"
    return None


def comparison_sql(column, name, operator, values):
    if operator == "IN" or operator in ("=", "!="):
        encoded = [quote(convert_value(column, value)) for value in values]
        rhs = "(" + ", ".join(encoded) + ")" if operator == "IN" else encoded[0]
        return f"{name} {operator} {rhs}"
    value = quote(convert_value(column, values[0]))
    width = column.source.precision + 2 if column.source.type == "DECIMAL" else 20
    padding = quote("0" * width)

    def signed_key(expr):
        neg = f"substr({expr},1,1) = '-'"
        return neg, f"substr({padding} || ltrim({expr}, '-'), -{width})"

    left_neg, left = signed_key(name)
    right_neg, right = signed_key(value)
    inverted = {">": "<", "<": ">", ">=": "<=", "<=": ">="}[operator]
    return (f"CASE WHEN {left_neg} <> {right_neg} THEN ({left_neg}) {inverted} ({right_neg}) "
            f"WHEN {left_neg} THEN {left} {inverted} {right} ELSE {left} {operator} {right} END")
