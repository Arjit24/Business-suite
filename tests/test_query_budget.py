"""Query budgets for the main pages.

In team mode every query is a network round trip to the business's database
(tens of milliseconds), so a page's query count is its speed. Each page here
is loaded with the sample business (`manage.py sample_data`) as its Owner and
must stay within its budget, so a list can't quietly start running a query
per row again.

Set QUERY_BUDGET_REPORT=<file> to write every page's count to that file
instead of checking the budgets, and QUERY_BUDGET_SHOW=<name> to list the
queries one page runs.
"""

import io
import os

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from core.models import User

BUDGET = 15  # the aim for every page

# Every signed-in page starts with 10 queries before it reads anything of its own:
# the session, the user, the business profile, the modules that are on, the
# user's and their group's permissions, their role, and saving the session
# (SESSION_SAVE_EVERY_REQUEST: an UPDATE inside a transaction, 3 round trips).
# Pages that show more than five separate things go over 15; the comment above
# each one says what they are.

# (name, url or a function giving one, budget when a page can't reach BUDGET)
PAGES = [
    ("dashboard", "/", None),
    # Loaded by the dashboard after it shows: every module's numbers and widgets,
    # with the overview's sales, cost of goods and other costs per month and CRM's funnel.
    ("dashboard_panels", "/dashboard/panels/", 38),
    # The getting-started guide: nothing once the business is set up.
    ("guide_card", "/guide/card/", None),
    ("guide", "/guide/", 25),  # every step, done or not: a query each
    ("contacts", "/contacts/", None),
    ("contact", lambda: _detail("/contacts/", "contacts.models.Contact"), None),
    ("inventory", "/inventory/", None),
    ("product", lambda: _detail("/inventory/products/", "modules.inventory.models.Product"), None),
    ("movements", "/inventory/movements/", None),
    ("locations", "/inventory/locations/", None),
    ("quotes", "/orders/quotes/", None),
    ("sales_orders", "/orders/sales-orders/", None),
    ("invoices", "/orders/invoices/", None),
    ("purchase_orders", "/orders/purchase-orders/", None),
    ("bills", "/orders/bills/", None),
    ("invoice", lambda: _invoice(), None),
    ("recurring", "/orders/recurring/", None),
    ("crm_board", "/crm/", None),
    ("deals", "/crm/deals/", None),
    ("deal", lambda: _detail("/crm/deals/", "modules.crm.models.Deal"), None),
    ("leads", "/crm/leads/", None),
    ("follow_ups", "/crm/follow-ups/", None),
    ("projects", "/projects/", None),
    # the project, hours, task counts, tasks, time entries, the running timer
    ("project", lambda: _detail("/projects/", "modules.projects.models.Project"), 16),
    ("task_board", "/projects/tasks/", None),
    ("my_tasks", "/projects/tasks/mine/", None),
    ("task", lambda: _detail("/projects/tasks/", "modules.projects.models.Task"), None),
    ("timesheet", "/projects/time/", None),
    # the page, per month, this month, per category, categories
    ("expenses", "/expenses/", 16),
    ("expense", lambda: _detail("/expenses/", "modules.expenses.models.Expense"), None),
    # the week, opening hours, time off, today's numbers, the next one, requests
    # waiting, services, booking settings
    ("appointments", "/appointments/", 18),
    (
        "appointment",
        lambda: _detail("/appointments/", "modules.appointments.models.Appointment"),
        None,
    ),
    ("services", "/appointments/services/", None),
    ("people", "/people/", None),
    # the record, its encrypted private details and the sealed HR key that opens them
    ("employee", lambda: _detail("/people/", "modules.people.models.Employee"), 17),
    # your record, settings, kinds, balances (2), requests to decide, the year's requests
    ("leave", "/leave/", 17),
    ("leave_team", "/leave/team/", None),
    ("approvals", "/leave/approvals/", None),
    # settings, kinds, balances (2), staff, and the adjustment form's people and kinds;
    # plus the year's holidays once when a request crosses the year's edge (sample data
    # is made relative to today, so that depends on the date)
    ("balances", "/leave/balances/", 18),
    # the request, whose it is, settings, balance (2), overlapping leave
    ("leave_request", lambda: _detail("/leave/", "modules.leave.models.LeaveRequest"), 16),
    # a section per module: sales, purchases, expenses, stock, time, and the cost of
    # what was sold for the profit
    ("reports", "/reports/", 24),
    ("audit_log", "/settings/audit/", None),
    ("users", "/settings/users/", None),
    ("business_profile", "/settings/business/", None),
]


def _model(dotted):
    from django.utils.module_loading import import_string

    return import_string(dotted)


def _detail(prefix, dotted):
    first = _model(dotted).objects.order_by("created_at").values_list("pk", flat=True).first()
    return f"{prefix}{first}/"


def _invoice():
    from modules.orders.models import Document, Kind

    pk = Document.objects.filter(kind=Kind.INVOICE).order_by("created_at").first().pk
    return f"/orders/{pk}/"


class QueryBudget(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("sample_data", months=3, verbosity=0, stdout=io.StringIO())
        cls.owner = User.objects.get(username="asha")

    def count(self, url):
        self.client.force_login(self.owner)
        self.client.get(url)  # the first visit fills caches that last beyond a request
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return queries

    def check(self, name, url, budget):
        url = url() if callable(url) else url
        queries = self.count(url)
        report = os.environ.get("QUERY_BUDGET_REPORT")
        if report:
            with open(report, "a") as out:
                out.write(f"{name}\t{url}\t{len(queries)}\n")
            return
        limit = budget or BUDGET
        if os.environ.get("QUERY_BUDGET_SHOW") == name:
            limit = 0
        if len(queries) > limit:
            listing = "\n".join(q["sql"][:200] for q in queries.captured_queries)
            self.fail(f"{name} ({url}) ran {len(queries)} queries, budget {limit}:\n{listing}")


def _make_test(name, url, budget):
    def test(self):
        self.check(name, url, budget)

    return test


for _name, _url, _budget in PAGES:
    setattr(QueryBudget, f"test_{_name}", _make_test(_name, _url, _budget))
