from decimal import Decimal

from django.template import Context, Template

from core.context_processors import mark_active
from core.templatetags.suite_ui import initials, percent_of, qty, tone_for


def render(source, **context):
    return Template("{% load suite_ui %}" + source).render(Context(context))


def test_money_uses_the_business_currency():
    assert render("{% money v %}", v=Decimal("1234.5"), business_currency="EUR") == "€1,234.50"
    assert render("{% money v 'INR' %}", v=Decimal("-5")) == "−₹5.00"
    assert render("{% money v %}", v=Decimal("3")) == "3.00"  # no currency set yet
    assert render("{% money v 'XYZ' %}", v=1) == "XYZ 1.00"


def test_badge_colours():
    assert tone_for("Paid") == "green" and tone_for("Overdue") == "red"
    assert tone_for("Something else") == "grey"
    assert render('{% badge "Lead" %}') == '<span class="badge badge-amber">Lead</span>'
    assert "&lt;b&gt;" in render("{% badge v %}", v="<b>")  # escaped


def test_small_filters():
    assert qty(Decimal("1200.500")) == "1,200.5"
    assert percent_of(5, 20) == 25 and percent_of(5, 0) == 0 and percent_of(50, 20) == 100
    assert initials("Acme Traders") == "AT" and initials("asha") == "AS"


def test_mark_active_prefers_the_page_over_its_group():
    groups = [
        {
            "label": "Contacts",
            "url": "/contacts/",
            "children": [{"label": "All", "url": "/contacts/"}],
        },
        {
            "label": "Sales",
            "url": "/orders/invoices/",
            "children": [
                {"label": "Quotes", "url": "/orders/quotes/"},
                {"label": "Invoices", "url": "/orders/invoices/"},
            ],
        },
    ]
    marked = mark_active(groups, "/contacts/")
    assert marked[0]["active"] and marked[0]["children"][0]["active"]
    assert not marked[0]["current"] and not marked[1]["active"]
    marked = mark_active(groups, "/orders/quotes/")
    assert marked[1]["active"] and marked[1]["children"][0]["active"]
    assert not marked[1]["children"][1]["active"]
