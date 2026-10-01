"""Reading and writing CSV / XLSX tables."""

import csv
import io
from datetime import date, datetime
from decimal import Decimal

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _csv_cell(value):
    if value is None:
        return ""
    if isinstance(value, str):
        # Stop spreadsheet programs from running cell content as a formula.
        return f"'{value}" if value.startswith(FORMULA_START) else value
    if isinstance(value, Decimal):
        return f"{value.normalize():f}"
    if isinstance(value, datetime):
        return (
            timezone.localtime(value).strftime("%Y-%m-%d %H:%M") if timezone.is_aware(value) else str(value)
        )
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _xlsx_cell(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, datetime) and timezone.is_aware(value):
        return timezone.localtime(value).replace(tzinfo=None)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value


def table_response(headers, rows, filename, fmt="csv"):
    """HttpResponse with a CSV (UTF-8 with BOM, so Excel shows accents) or XLSX file."""
    stamp = timezone.localdate().isoformat()
    if fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = filename[:31]
        ws.append(headers)
        for row in rows:
            ws.append([_xlsx_cell(v) for v in row])
            for cell in ws[ws.max_row]:
                if cell.data_type == "f":  # a string that starts with "=": keep it as text
                    cell.data_type = "s"
        for i, header in enumerate(headers, start=1):
            ws.column_dimensions[get_column_letter(i)].width = max(10, min(40, len(str(header)) + 4))
        ws.freeze_panes = "A2"
        buffer = io.BytesIO()
        wb.save(buffer)
        response = HttpResponse(buffer.getvalue(), content_type=XLSX_TYPE)
        response["Content-Disposition"] = f'attachment; filename="{filename}-{stamp}.xlsx"'
        return response

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}-{stamp}.csv"'
    response.write("﻿")
    writer = csv.writer(response)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_cell(v) for v in row])
    return response


class TableError(Exception):
    pass


def _clean_header(value):
    return str(value or "").strip().lower().replace(" ", "_")


def _clean_value(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    value = str(value).strip()
    # Undo the formula guard added by our own CSV export.
    if value.startswith("'") and value[1:2] in FORMULA_START:
        value = value[1:]
    return value


def read_table(path):
    """
    Read a CSV or XLSX file into (headers, rows) where each row is a dict of
    lower_snake_case header -> string, plus '_line' (the spreadsheet row number).
    """
    path = str(path)
    if path.lower().endswith(".xlsx"):
        # Read-only mode parses sheets lazily, so a broken file can fail while iterating too.
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
            try:
                raw_rows = list(wb.worksheets[0].iter_rows(values_only=True))
            finally:
                wb.close()
        except Exception as error:  # openpyxl raises many types for bad files
            raise TableError(f"Could not read the Excel file: {error}") from None
    else:
        with open(path, "rb") as handle:
            data = handle.read()
        for encoding in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        raw_rows = list(csv.reader(io.StringIO(text), dialect))
    if not raw_rows:
        raise TableError("The file is empty.")
    headers = [_clean_header(h) for h in raw_rows[0]]
    if not any(headers):
        raise TableError("The first row must contain column names.")
    rows = []
    for line, raw in enumerate(raw_rows[1:], start=2):
        values = [_clean_value(v) for v in raw]
        if not any(values):
            continue
        row = {h: (values[i] if i < len(values) else "") for i, h in enumerate(headers) if h}
        row["_line"] = line
        rows.append(row)
    return headers, rows
