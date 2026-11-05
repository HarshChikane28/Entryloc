"""Read CSV or Excel files into rows of cells (strings, numbers or dates)."""
from __future__ import annotations

import csv
import io
from pathlib import Path


class TableError(ValueError):
    """The file can't be read as a table."""


def read_table(data: bytes, filename: str) -> list[list[object]]:
    ext = Path(filename).suffix.lower()
    if ext in (".csv", ".txt"):
        return _csv_rows(data)
    if ext in (".xlsx", ".xlsm"):
        return _xlsx_rows(data)
    if ext == ".xls":
        raise TableError("old .xls files aren't supported; save the file as .xlsx or .csv")
    if ext == ".pdf":
        raise TableError("PDF statements aren't supported yet (next step of Phase 1); "
                         "export the statement to Excel or CSV for now")
    raise TableError(f"unsupported file type {ext or '(none)'}; use .csv or .xlsx")


def _csv_rows(data: bytes) -> list[list[object]]:
    text = None
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    assert text is not None  # latin-1 decodes any bytes
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [list(row) for row in csv.reader(io.StringIO(text), dialect)]


def _xlsx_rows(data: bytes) -> list[list[object]]:
    try:
        import openpyxl
    except ImportError:
        raise TableError("reading .xlsx needs the openpyxl package (pip install openpyxl), "
                         "or save the file as .csv") from None
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    best: list[list[object]] = []
    for sheet in workbook.worksheets:  # use the sheet with the most filled rows
        rows = [["" if v is None else v for v in row] for row in sheet.iter_rows(values_only=True)]
        rows = [r for r in rows if any(str(c).strip() for c in r)]
        if len(rows) > len(best):
            best = rows
    workbook.close()
    return best
