from decimal import Decimal

import pytest

from core.exports import cell, csv_response, csv_text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=SUM(A1)", "'=SUM(A1)"),
        ("+cmd", "'+cmd"),
        ("@x", "'@x"),
        ("-5", "-5"),
        ("-x", "'-x"),
        (Decimal("-1.50"), "-1.50"),
        (True, "yes"),
        (None, ""),
        ("plain", "plain"),
    ],
)
def test_cell(value, expected):
    assert cell(value) == expected


def test_csv_text_and_response():
    assert csv_text(["a", "b"], [[1, "=x"]]) == "a,b\r\n1,'=x\r\n"
    response = csv_response("t.csv", ["a"], [["é"]])
    assert response["Content-Disposition"] == 'attachment; filename="t.csv"'
    assert response.content.decode("utf-8") == "﻿a\r\né\r\n"
