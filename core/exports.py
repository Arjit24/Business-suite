"""CSV downloads that open cleanly in Excel and can't run formulas."""

import csv
import io
from decimal import Decimal

from django.http import HttpResponse

FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def cell(value) -> str:
    """One CSV cell. Text starting like a formula gets a leading quote, so a
    spreadsheet shows it instead of running it ("CSV injection")."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float | Decimal):
        return str(value)
    text = str(value)
    if text.startswith(FORMULA_STARTS) and not _is_number(text):
        return "'" + text
    return text


def write_csv(stream, columns, rows) -> None:
    writer = csv.writer(stream)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([cell(value) for value in row])


def csv_text(columns, rows) -> str:
    stream = io.StringIO()
    write_csv(stream, columns, rows)
    return stream.getvalue()


def csv_response(filename: str, columns, rows) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("﻿")  # so Excel reads it as UTF-8
    write_csv(response, columns, rows)
    return response
