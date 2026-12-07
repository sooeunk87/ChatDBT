"""Name and object identity checks shared by offline SQL compilers."""


def lookup_identified(items, label, quote):
    result = {row.id: row for row in items}
    names = set()
    for row in items:
        quote(row.name)
        if row.name.lower() in names:
            raise ValueError(f"{label}: 중복 이름 {row.name}")
        names.add(row.name.lower())
    if len(result) != len(items):
        raise ValueError(f"{label}: 중복 객체 ID")
    return result
