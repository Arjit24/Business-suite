"""Import rows from a CSV or Excel (.xlsx) file, all or nothing.

A module describes its columns with `Column`s and gives a function that saves
one checked row. `run_import()` reads the file, checks every row first, and
saves only if none has a problem, in one transaction. Columns are matched by
header name (case and spaces don't matter, aliases allowed), so their order
doesn't matter and extra columns are ignored.
"""

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction

from core import audit
from core.exports import csv_text
from core.models import AuditEntry

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 10_000
TRUE = {"yes", "y", "true", "1", "x", "on"}
FALSE = {"no", "n", "false", "0", "", "off"}


class ImportFileError(ValueError):
    """The file can't be read; the message is safe to show."""


class RowError(ValueError):
    """One row can't be imported; the message is safe to show."""


def _key(name) -> str:
    return " ".join(str(name or "").strip().lower().replace("_", " ").split())


# --- reading files ----------------------------------------------------------


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ImportFileError("The file isn't readable text. Save it as CSV (UTF-8) and try again.")


def _read_csv(content: bytes):
    text = _decode(content)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text, newline=""), dialect))


def _read_xlsx(content: bytes):
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as error:  # openpyxl raises many kinds for a bad file
        raise ImportFileError("The file isn't a readable Excel workbook (.xlsx).") from error
    try:
        sheet = book.worksheets[0]
        return [
            ["" if value is None else value for value in row]
            for row in sheet.iter_rows(values_only=True, max_row=MAX_ROWS + 1)
        ]
    finally:
        book.close()


def read_table(upload) -> list[dict]:
    """The rows of an uploaded file as dicts keyed by normalised header."""
    if upload.size > MAX_BYTES:
        raise ImportFileError("The file is bigger than 5 MB. Split it into smaller files.")
    content = upload.read()
    name = (upload.name or "").lower()
    if name.endswith(".xlsx"):
        rows = _read_xlsx(content)
    elif name.endswith((".csv", ".txt", ".tsv")):
        rows = _read_csv(content)
    else:
        raise ImportFileError("Upload a .csv or .xlsx file.")
    rows = [row for row in rows if any(str(cell).strip() for cell in row)]
    if not rows:
        raise ImportFileError("The file is empty.")
    headers = [_key(cell) for cell in rows[0]]
    data = rows[1:]
    if len(data) > MAX_ROWS:
        raise ImportFileError(f"The file has more than {MAX_ROWS:,} rows. Split it up.")
    return [
        {header: row[i] if i < len(row) else "" for i, header in enumerate(headers) if header}
        for row in data
    ]


# --- values -----------------------------------------------------------------


def text(value) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel gives 12.0 for a cell showing 12
    return str(value).strip()


def decimal(value) -> Decimal | None:
    raw = text(value).replace(",", "").replace(" ", "")
    if raw == "":
        return None
    try:
        number = Decimal(raw)
    except InvalidOperation:
        raise RowError(f"“{text(value)}” isn't a number.") from None
    if not number.is_finite():
        raise RowError(f"“{text(value)}” isn't a number.")
    return number


def boolean(value) -> bool | None:
    raw = text(value).lower()
    if raw == "":
        return None
    if raw in TRUE:
        return True
    if raw in FALSE:
        return False
    raise RowError(f"“{text(value)}” should be yes or no.")


@dataclass(frozen=True)
class Column:
    name: str
    parse: Callable = text
    required: bool = False
    aliases: tuple[str, ...] = ()
    example: str = ""
    help: str = ""

    def header_keys(self):
        return [_key(self.name), *(_key(a) for a in self.aliases)]


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list = field(default_factory=list)  # [(row number, message)]

    @property
    def ok(self) -> bool:
        return not self.errors


def _parse_row(raw: dict, columns) -> dict:
    values = {}
    for column in columns:
        cell = next((raw[k] for k in column.header_keys() if k in raw), "")
        value = column.parse(cell)
        if column.required and value in (None, ""):
            raise RowError(f"{column.name} is required.")
        values[column.name] = value
    return values


def check_headers(rows, columns) -> None:
    if not rows:
        raise ImportFileError("The file has headers but no rows.")
    present = set(rows[0])
    missing = [c.name for c in columns if c.required and not present & set(c.header_keys())]
    if missing:
        raise ImportFileError(
            f"Missing column{'s' if len(missing) > 1 else ''}: {', '.join(missing)}."
        )


def _messages(error) -> str:
    if isinstance(error, ValidationError):
        if hasattr(error, "message_dict"):
            return "; ".join(
                f"{k}: {' '.join(v)}" if k != "__all__" else " ".join(v)
                for k, v in error.message_dict.items()
            )
        return " ".join(error.messages)
    return str(error)


def run_import(upload, columns, save_row: Callable, *, what: str) -> ImportResult:
    """Check every row, then save them all, or nothing if any row fails.

    `save_row(values)` returns "created", "updated" or "skipped", or raises
    RowError / ValidationError. Row numbers in errors match the spreadsheet
    (the header is row 1).
    """
    rows = read_table(upload)
    check_headers(rows, columns)
    result = ImportResult()
    parsed = []
    for number, raw in enumerate(rows, start=2):
        try:
            parsed.append((number, _parse_row(raw, columns)))
        except RowError as error:
            result.errors.append((number, str(error)))
    if result.errors:
        return result
    try:
        with transaction.atomic():
            for number, values in parsed:
                try:
                    outcome = save_row(values)
                except (RowError, ValidationError) as error:
                    result.errors.append((number, _messages(error)))
                    continue
                setattr(result, outcome, getattr(result, outcome) + 1)
            if result.errors:
                raise _Rollback
            audit.record(
                AuditEntry.Action.IMPORT,
                object_type=what,
                object_label=f"{upload.name}: {result.created} added, {result.updated} updated",
                changes={
                    "file": upload.name,
                    "created": result.created,
                    "updated": result.updated,
                    "skipped": result.skipped,
                },
            )
    except _Rollback:
        result.created = result.updated = result.skipped = 0
    return result


class _Rollback(Exception):
    pass


def template_csv(columns) -> str:
    """A CSV with the headers and one example row, to download and fill in."""
    return csv_text([c.name for c in columns], [[c.example for c in columns]])


# --- the page ---------------------------------------------------------------


def import_page(request, *, title, columns, save_row, what, back_url, intro=""):
    """Upload form, template download (?template=1), and the result."""
    from django.http import HttpResponse
    from django.shortcuts import render

    if request.GET.get("template"):
        response = HttpResponse(template_csv(columns), content_type="text/csv; charset=utf-8")
        filename = title.lower().replace(" ", "-")
        response["Content-Disposition"] = f'attachment; filename="{filename}-template.csv"'
        return response
    result, problem = None, ""
    if request.method == "POST":
        upload = request.FILES.get("file")
        if upload is None:
            problem = "Choose a file to upload."
        else:
            try:
                result = run_import(upload, columns, save_row, what=what)
            except ImportFileError as error:
                problem = str(error)
    return render(
        request,
        "core/import.html",
        {
            "title": title,
            "intro": intro,
            "columns": columns,
            "result": result,
            "problem": problem,
            "back_url": back_url,
        },
    )
