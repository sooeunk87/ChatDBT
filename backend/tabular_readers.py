"""Bounded CSV and XLSX decoders; both emit numbered rows of lossless text/NULL."""
import csv
import io
import posixpath
import re
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.styles.numbers import is_datetime
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.utils.exceptions import InvalidFileException

MAX_ROWS = 10000
MAX_COLUMNS = 100
MAX_CELLS = 200000
MAX_SHEETS = 12
MAX_CELL = 16384
ENCODINGS = {"utf8": "utf-8-sig", "cp949": "cp949"}
DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t"}
SPREADSHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
OFFICE_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


@dataclass
class Sheet:
    name: str
    rows: list
    hidden: bool = False
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)


def check_limit(condition, detail):
    if not condition:
        raise ValueError(detail)


def location(row, column, message):
    return dict(row=row, column=column, message=message)


def csv_rows(payload, encoding, delimiter, empty):
    used_encoding = encoding
    for candidate in ([encoding] if encoding != "auto" else ["utf8", "cp949"]):
        try:
            text = payload.decode(ENCODINGS[candidate])
            used_encoding = candidate
            break
        except UnicodeError:
            pass
    else:
        raise ValueError("CSV 인코딩을 읽을 수 없습니다. UTF-8 또는 CP949를 선택하세요.")
    check_limit("\x00" not in text, "CSV에 NUL 문자가 있습니다. 인코딩과 파일 형식을 확인하세요.")
    if delimiter == "auto":
        scores = {}
        for name, separator in DELIMITERS.items():
            reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator, strict=True)
            widths = []
            try:
                for row in reader:
                    if row:
                        widths.append(len(row))
                    if len(widths) == 24:
                        break
            except csv.Error:
                pass
            if widths:
                expected = widths[0]
                scores[name] = (expected > 1, sum(w == expected for w in widths) / len(widths), expected)
        delimiter = max(scores, key=scores.get) if scores else "comma"
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=DELIMITERS[delimiter], strict=True)
    sheet = Sheet("CSV", [])
    cells = 0
    width = None
    try:
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            if width is None:
                width = len(row)
            if len(row) != width:
                sheet.errors.append(location(line, None, f"컬럼이 {len(row)}개입니다. 첫 레코드는 {width}개입니다."))
            check_limit(len(row) <= MAX_COLUMNS and len(sheet.rows) < MAX_ROWS + 1,
                        "CSV 행 또는 컬럼 제한을 초과했습니다.")
            cells += len(row)
            check_limit(cells <= MAX_CELLS, "전체 셀 수 제한을 초과했습니다.")
            check_limit(all(len(value.encode()) <= MAX_CELL for value in row), f"{line}행 셀 크기 제한을 초과했습니다.")
            sheet.rows.append((line, tuple(None if empty == "null" and value == "" else value for value in row)))
    except csv.Error as exc:
        raise ValueError(f"CSV {line}행의 따옴표 또는 필드 형식이 올바르지 않습니다.") from exc
    return [sheet], used_encoding, delimiter


def worksheet_metadata(archive):
    root = fromstring(archive.read("xl/workbook.xml"))
    relations = fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    paths = {}
    for item in relations.findall(PACKAGE_REL + "Relationship"):
        if item.get("Type", "").endswith("/worksheet") and item.get("TargetMode") != "External":
            address = item.attrib["Target"]
            target = posixpath.normpath(address.lstrip("/") if address.startswith("/") else "xl/" + address)
            check_limit(target.startswith("xl/"), "XLSX 내부 시트 경로가 올바르지 않습니다.")
            paths[item.attrib["Id"]] = target
    return {node.attrib["name"]: paths[node.attrib[OFFICE_REL + "id"]]
            for node in root.findall(f"{SPREADSHEET}sheets/{SPREADSHEET}sheet")
            if node.get(OFFICE_REL + "id") in paths}


def xlsx_rows(payload):
    try:
        with ZipFile(io.BytesIO(payload)) as archive:
            members = archive.infolist()
            check_limit(len(members) <= 600 and sum(item.file_size for item in members) <= 32 * 1024 * 1024
                        and all(item.file_size <= 12 * 1024 * 1024 for item in members), "XLSX 압축 해제 크기 제한을 초과했습니다.")
            check_limit(len(set(archive.namelist())) == len(members)
                        and not any(item.flag_bits & 1 or "vbaproject" in item.filename.lower() for item in members),
                        "중복 ZIP 항목, 암호화 및 매크로는 지원하지 않습니다.")
            types = archive.read("[Content_Types].xml")
            check_limit(b"macroEnabled" not in types, "매크로 포함 통합 문서는 지원하지 않습니다.")
            paths = worksheet_metadata(archive)
            check_limit(0 < len(paths) <= MAX_SHEETS, f"데이터 시트는 최대 {MAX_SHEETS}개입니다.")
            with closing(load_workbook(io.BytesIO(payload), data_only=True, read_only=True, keep_links=False)) as book:
                sheets = []
                total = 0
                row_count = 0
                for worksheet in book.worksheets:
                    xml = fromstring(archive.read(paths[worksheet.title]))
                    sheet = Sheet(worksheet.title, [], worksheet.sheet_state != "visible")
                    if xml.find(SPREADSHEET + "mergeCells") is not None:
                        sheet.warnings.append("병합 영역은 좌상단 값만 유지하며 나머지 위치는 NULL입니다.")
                    raw = {}
                    width = height = 0
                    for cell in xml.iter(SPREADSHEET + "c"):
                        stored = cell.find(SPREADSHEET + "v")
                        atom = None if stored is None else (stored.text or "")
                        formula = cell.find(SPREADSHEET + "f") is not None
                        kind = cell.get("t", "n")
                        if atom is None and not formula and kind != "inlineStr":
                            continue
                        row, column = coordinate_to_tuple(cell.attrib["r"])
                        check_limit(1 <= row <= MAX_ROWS + 1 and 1 <= column <= MAX_COLUMNS,
                                    f"{worksheet.title}: 행 또는 컬럼 제한을 초과했습니다.")
                        height, width = max(height, row), max(width, column)
                        check_limit((row, column) not in raw, "XLSX에 중복 셀 주소가 있습니다.")
                        raw[row, column] = atom, kind, formula
                    total += height * width
                    check_limit(total <= MAX_CELLS, "전체 XLSX 셀 수 제한을 초과했습니다.")
                    if not width:
                        sheets.append(sheet)
                        continue
                    cached = missing = 0
                    for row, cells in enumerate(worksheet.iter_rows(min_row=1, max_row=height, max_col=width), 1):
                        values = []
                        for column, cell in enumerate(cells, 1):
                            atom, kind, formula = raw.get((row, column), (None, "", False))
                            value = cell.value
                            if formula:
                                if atom == "" and kind == "str":
                                    cached += 1
                                    value = ""
                                elif atom in (None, ""):
                                    missing += 1
                                    value = None
                                    sheet.errors.append(location(row, column, "수식의 저장된 계산 결과가 없습니다."))
                                else:
                                    cached += 1
                            if value is not None and kind == "e":
                                sheet.errors.append(location(row, column, "Excel 오류 값입니다."))
                            if isinstance(value, datetime):
                                value = value.date().isoformat() if is_datetime(cell.number_format or "") == "date" else value.isoformat(sep=" ")
                            elif isinstance(value, (date, time)):
                                value = value.isoformat()
                            elif isinstance(value, timedelta):
                                value = str(value)
                            elif isinstance(value, bool):
                                value = "true" if value else "false"
                            elif value is not None and atom is not None and kind == "n":
                                fmt = cell.number_format or ""
                                value = atom.zfill(len(fmt)) if re.fullmatch("0{2,64}", fmt) and re.fullmatch(r"\d+", atom) else atom
                            if value is not None:
                                value = str(value)
                                check_limit(len(value.encode()) <= MAX_CELL and "\x00" not in value,
                                            f"{worksheet.title} {row}행의 셀 크기 또는 내용이 지원 범위를 벗어났습니다.")
                            values.append(value)
                        if any(value is not None for value in values) or any((row, i) in raw for i in range(1, width + 1)):
                            sheet.rows.append((row, tuple(values)))
                    row_count += len(sheet.rows)
                    check_limit(row_count <= MAX_ROWS + len(paths), "전체 XLSX 행 수 제한을 초과했습니다.")
                    if cached or missing:
                        sheet.warnings.append(f"저장된 수식 결과 {cached}개, 저장된 결과 없음 {missing}개입니다. 수식은 실행하지 않습니다.")
                    sheets.append(sheet)
                return sheets, None, None
    except (BadZipFile, ParseError, DefusedXmlException, InvalidFileException, KeyError, IndexError, TypeError,
            OSError, OverflowError, RuntimeError) as exc:
        raise ValueError("손상되었거나 지원하지 않는 XLSX 파일입니다.") from exc


def read_file(filename, payload, encoding, delimiter, empty):
    extension = Path(filename).suffix.lower()
    check_limit(bool(payload), "빈 파일입니다.")
    if extension == ".xlsx":
        return xlsx_rows(payload)
    if extension == ".csv":
        return csv_rows(payload, encoding, delimiter, empty)
    raise ValueError("XLSX 또는 CSV 파일을 선택하세요.")
