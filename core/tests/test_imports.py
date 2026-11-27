import io
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook

from contacts.models import Contact
from core.imports import Column, ImportFileError, RowError, decimal, read_table, run_import
from core.models import AuditEntry

pytestmark = pytest.mark.django_db


def csv_file(text, name="data.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def xlsx_file(rows, name="data.xlsx"):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return SimpleUploadedFile(name, buffer.getvalue())


# --- reading ----------------------------------------------------------------


def test_read_csv_by_header_name():
    rows = read_table(csv_file("﻿SKU, Sale Price ,extra\nA1,1.50,x\n\n,,\nB2,2,y\n"))
    assert rows == [
        {"sku": "A1", "sale price": "1.50", "extra": "x"},
        {"sku": "B2", "sale price": "2", "extra": "y"},
    ]


def test_read_semicolon_csv_and_cp1252():
    upload = SimpleUploadedFile("x.csv", "name;city\nCaf\xe9;Lyon\n".encode("cp1252"))
    assert read_table(upload) == [{"name": "Café", "city": "Lyon"}]


def test_read_xlsx():
    rows = read_table(xlsx_file([["SKU", "Qty"], ["A1", 12.0], [None, None], ["B2", 3]]))
    assert rows == [{"sku": "A1", "qty": 12.0}, {"sku": "B2", "qty": 3}]


@pytest.mark.parametrize(
    ("upload", "message"),
    [
        (SimpleUploadedFile("x.pdf", b"%PDF"), "Upload a .csv or .xlsx"),
        (SimpleUploadedFile("x.csv", b""), "empty"),
        (SimpleUploadedFile("x.xlsx", b"not a zip"), "Excel"),
    ],
)
def test_unreadable_files(upload, message):
    with pytest.raises(ImportFileError, match=message):
        read_table(upload)


def test_decimal_parsing():
    assert decimal("1,250.50") == Decimal("1250.50")
    assert decimal("") is None
    with pytest.raises(RowError):
        decimal("abc")


def test_all_or_nothing_and_audited():
    saved = []

    def save(values):
        if values["n"] == Decimal("3"):
            raise RowError("three is not allowed")
        saved.append(values["n"])
        Contact.objects.create(name=f"C{values['n']}")
        return "created"

    columns = [Column("n", decimal, required=True)]
    result = run_import(csv_file("n\n1\n2\n3\n"), columns, save, what="test")
    assert result.errors == [(4, "three is not allowed")]
    assert not Contact.objects.exists()  # rolled back
    result = run_import(csv_file("n\n1\nx\n"), columns, save, what="test")
    assert result.errors == [(3, "“x” isn't a number.")]
    result = run_import(csv_file("n\n1\n2\n"), columns, save, what="test")
    assert (result.ok, result.created) == (True, 2)
    entry = AuditEntry.objects.get(action="import")
    assert entry.changes["created"] == 2


def test_missing_required_column():
    with pytest.raises(ImportFileError, match="Missing column: n"):
        run_import(csv_file("m\n1\n"), [Column("n", required=True)], lambda v: "created", what="x")
