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


# ---- bigger, stricter reading for general-ledger exports (audit mode)
class TableTooLarge(TableError):
    """More rows than Entryloc will read in one file (answered as HTTP 413)."""


def _drop_banner(text: str, info: dict | None = None) -> str:
    """Leading lines starting with # carry a banner (the sample files say SYNTHETIC there); they aren't data."""
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines) and lines[i].lstrip().startswith("#"):
        i += 1
    if info is not None:
        info["skipped"] = i
    return "".join(lines[i:])


def read_table_rows(data: bytes, filename: str, max_rows: int = 2_000_000,
                    info: dict | None = None) -> list[list[object]]:
    """Like read_table, for large ledger exports: leading '#' banner rows are skipped, binary files are refused with a
    clear message, and more than max_rows rows raises TableTooLarge. info["skipped"] says how many banner rows were
    dropped, so row numbers in messages match the file."""
    ext = Path(filename).suffix.lower()
    if ext in (".csv", ".txt"):
        head = data[:8192]
        controls = sum(1 for b in head if b < 32 and b not in (9, 10, 13))
        if controls > max(2, len(head) * 0.02) and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise TableError(f"{Path(filename).name} isn't a text file (it looks like binary data); "
                             "export the ledger as .csv or .xlsx")
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        else:
            text = None
            for encoding in ("utf-8-sig", "cp1252", "latin-1"):
                try:
                    text = data.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
        text = _drop_banner((text or "").replace("\x00", ""), info)
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        csv.field_size_limit(16 * 1024 * 1024)
        rows: list[list[object]] = []
        try:
            for row in csv.reader(io.StringIO(text), dialect):
                rows.append(list(row))
                if len(rows) > max_rows:
                    raise TableTooLarge(f"more than {max_rows:,} rows; split the file by period")
        except csv.Error as e:
            raise TableError(f"can't read {Path(filename).name} as a CSV file ({e})") from None
        return rows
    if ext in (".xlsx", ".xlsm"):
        return _skip_banner_rows(_xlsx_rows_checked(data, filename, max_rows), info)
    return read_table(data, filename)  # the usual refusals for .xls, .pdf and anything else


def _skip_banner_rows(rows: list[list[object]], info: dict | None = None) -> list[list[object]]:
    i = 0
    while i < len(rows) and rows[i] and str(rows[i][0]).strip().startswith("#"):
        i += 1
    if info is not None:
        info["skipped"] = i
    return rows[i:]


MAX_UNZIPPED = 1_500_000_000  # an .xlsx that unpacks to more than this is refused (a zip bomb, or far too big)


def _xlsx_rows_checked(data: bytes, filename: str, max_rows: int) -> list[list[object]]:
    import zipfile
    try:
        import openpyxl
    except ImportError:
        raise TableError("reading .xlsx needs the openpyxl package, or save the file as .csv") from None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                raise TableError(f"{Path(filename).name} unpacks to an unreasonable size; export it as .csv instead")
    except zipfile.BadZipFile:
        raise TableError(f"{Path(filename).name} isn't a real Excel (.xlsx) file; open it in Excel and save it again, "
                         "or export the ledger as .csv") from None
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # openpyxl raises many kinds for damaged files
        raise TableError(f"can't open {Path(filename).name} as an Excel file ({type(e).__name__}); "
                         "export the ledger as .csv") from None
    best: list[list[object]] = []
    best_filled = 0
    try:
        for sheet in workbook.worksheets:
            rows: list[list[object]] = []
            filled = 0
            for row in sheet.iter_rows(values_only=True):
                rows.append(["" if v is None else v for v in row])
                if any(v is not None and str(v).strip() for v in row):
                    filled += 1
                    if filled > max_rows:
                        raise TableTooLarge(f"more than {max_rows:,} rows; split the file by period")
            while rows and not any(str(c).strip() for c in rows[-1]):
                rows.pop()
            if filled > best_filled:
                best, best_filled = rows, filled
    finally:
        workbook.close()
    return best
