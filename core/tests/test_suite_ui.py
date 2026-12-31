from decimal import Decimal

from django.template import Context, Template

from core.context_processors import mark_active
from core.templatetags.suite_ui import full_stop, initials, percent_of, qty, tone_for


def render(source, **context):
    return Template("{% load suite_ui %}" + source).render(Context(context))


def test_money_uses_the_business_currency():
    assert render("{% money v %}", v=Decimal("1234.5"), business_currency="EUR") == "€1,234.50"
    assert render("{% money v 'INR' %}", v=Decimal("-5")) == "−₹5.00"
    assert render("{% money v %}", v=Decimal("3")) == "3.00"  # no currency set yet
    assert render("{% money v 'XYZ' %}", v=1) == "XYZ 1.00"


def test_money_groups_rupees_in_lakhs_and_crores():
    def rupees(value, more=""):
        return render("{% money v 'INR' " + more + "%}", v=Decimal(value))

    assert rupees("999") == "₹999.00"
    assert rupees("335087.5") == "₹3,35,087.50"
    assert rupees("-12345678.9") == "−₹1,23,45,678.90"
    assert rupees("335087.5", "compact=True ") == "₹3,35,088"
    assert render("{% money v 'EUR' %}", v=Decimal("335087.5")) == "€335,087.50"


def test_money_compact_rounds_to_whole_units():
    assert (
        render("{% money v compact=True %}", v=Decimal("629000.00"), business_currency="INR")
        == "₹6,29,000"
    )
    assert render("{% money v 'EUR' compact=True %}", v=Decimal("1234.5")) == "€1,235"
    assert render("{% money v compact=True %}", v=Decimal("-0.4")) == "0"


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


def test_full_stop_ends_a_sentence_once():
    assert full_stop("Asha Tea") == "Asha Tea."
    assert full_stop("Asha Tea Co.") == "Asha Tea Co."
    assert full_stop("Yes!") == "Yes!"
