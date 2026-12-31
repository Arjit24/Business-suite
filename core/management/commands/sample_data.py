"""Fill an empty install with a made-up business, for screenshots and demos.

    python manage.py sample_data            # refuses if there are records already
    SUITE_DATA_DIR=/tmp/demo python manage.py sample_data

It switches on every module, then adds six months of contacts, stock, quotes,
invoices and payments, deals, projects and hours, expenses, appointments,
staff and leave, all through the modules' own services (so stock moves, totals
and the audit log are what real use would make). The same seed gives the same
business. Staff accounts it makes can't sign in (no password).
"""

import contextlib
import random
from datetime import datetime, time, timedelta
from decimal import Decimal as D

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from contacts import services as contacts
from core import modules
from core.models import BusinessProfile, User
from core.roles import Role, assign_role

BUSINESS = "Asha Tea Co."

CUSTOMERS = [
    ("Brew & Bloom Café", "company", "orders@brewbloom.example"),
    ("The Garden Hotel", "company", "purchasing@gardenhotel.example"),
    ("Chai Point Express", "company", "supply@chaipoint.example"),
    ("Nilgiri Book Café", "company", "hello@nilgiribooks.example"),
    ("Sunrise Co-working", "company", "office@sunrisecowork.example"),
    ("Mehta & Sons Gifts", "company", "accounts@mehtagifts.example"),
    ("Kavya Menon", "person", "kavya.menon@example.com"),
    ("Rohan Desai", "person", "rohan.desai@example.com"),
    ("Ananya Bose", "person", "ananya.bose@example.com"),
    ("Farhan Qureshi", "person", "farhan.q@example.com"),
    ("Leela Pillai", "person", "leela.pillai@example.com"),
    ("Vikram Rao", "person", "vikram.rao@example.com"),
]
VENDORS = [
    ("Darjeeling Estates Ltd", "accounts@darjeelingestates.example"),
    ("Assam Valley Growers", "sales@assamvalley.example"),
    ("Clayworks Pottery", "orders@clayworks.example"),
    ("PackRight Supplies", "billing@packright.example"),
]
LEADS = [
    ("Hotel Blue Lagoon", "company", "Monthly tea for 40 rooms", "48000"),
    ("Spice Route Restaurant", "company", "House chai blend", "26000"),
    ("Greenleaf Offices", "company", "Office pantry supply", "18000"),
    ("Neha Kapoor", "person", "Wedding return gifts", "65000"),
]
PRODUCTS = [
    # sku, name, category, unit, sale, cost, reorder, opening stock
    ("TEA-ASM-1K", "Assam CTC, 1 kg", "Black tea", "pack", "640", "380", "20", "120"),
    ("TEA-DJ1-250", "Darjeeling first flush, 250 g", "Black tea", "tin", "890", "520", "15", "60"),
    ("TEA-DJ2-250", "Darjeeling second flush, 250 g", "Black tea", "tin", "780", "450", "15", "44"),
    ("TEA-NLG-500", "Nilgiri frost, 500 g", "Black tea", "pack", "560", "310", "10", "38"),
    ("TEA-MSL-500", "Masala chai blend, 500 g", "Blends", "pack", "420", "210", "25", "150"),
    ("TEA-GRN-100", "Kashmiri kahwa, 100 g", "Green tea", "tin", "480", "260", "10", "9"),
    ("TEA-WHT-50", "Silver needle white, 50 g", "White tea", "tin", "1250", "780", "5", "12"),
    ("TEA-HRB-100", "Tulsi ginger herbal, 100 g", "Herbal", "pack", "320", "150", "20", "70"),
    ("POT-CLY-06", "Clay teapot, 600 ml", "Teaware", "piece", "950", "520", "6", "18"),
    ("CUP-KLR-06", "Kulhar cups, set of 6", "Teaware", "set", "360", "170", "10", "6"),
    ("INF-STL-01", "Steel infuser", "Teaware", "piece", "240", "95", "15", "55"),
    ("GFT-BOX-03", "Gift box: three teas", "Gifts", "box", "1450", "820", "10", "32"),
]
SERVICES = [
    ("Tea tasting for two", 60, 15, "1200", "Taste six teas with our tea master."),
    ("Wholesale consultation", 30, 0, None, "For cafés and hotels choosing a house tea."),
    ("Chai-making workshop", 90, 30, "1800", "Learn to make masala chai from scratch."),
]
STAFF = [
    # username, name, job, department, manager username, role
    ("asha", "Asha Rao", "Founder", "Management", None, Role.OWNER),
    ("meera", "Meera Iyer", "Shop manager", "Shop", "asha", Role.MANAGER),
    ("ravi", "Ravi Kumar", "Tea specialist", "Shop", "meera", Role.STAFF),
    ("priya", "Priya Shah", "Sales and wholesale", "Sales", "asha", Role.STAFF),
    ("arjun", "Arjun Nair", "Warehouse lead", "Warehouse", "meera", Role.STAFF),
    ("sana", "Sana Khan", "Bookkeeper", "Management", "asha", Role.STAFF),
]


class Command(BaseCommand):
    help = "Fill an empty install with a made-up tea business, for screenshots and demos."

    def add_arguments(self, parser):
        parser.add_argument("--seed", type=int, default=24, help="Same seed, same business.")
        parser.add_argument(
            "--months", type=int, default=6, help="How many months of history to make."
        )

    def handle(self, *args, seed, months, **options):
        from contacts.models import Contact

        if Contact.objects.exists():
            raise CommandError(
                "This database already has contacts. sample_data only fills an empty install: "
                "point SUITE_DATA_DIR at a new folder first."
            )
        self.rng = random.Random(seed)  # noqa: S311 - made-up records, not secrets
        self.today = timezone.localdate()
        self.months = months
        with transaction.atomic():
            self.business()
            self.people_and_users()
            self.contacts()
            self.stock()
            self.sales()
            self.purchases()
            self.counted()
            self.crm()
            self.projects()
            self.expenses()
            self.appointments()
            self.leave()
        self.stdout.write(self.style.SUCCESS(f"Made {BUSINESS} with {months} months of records."))

    # --- helpers --------------------------------------------------------------------

    def day(self, days_ago: int):
        return self.today - timedelta(days=days_ago)

    def past_weekday(self, low: int, high: int):
        day = self.day(self.rng.randint(low, high))
        while day.weekday() == 6:  # closed on Sundays
            day -= timedelta(days=1)
        return day

    # --- the business, staff and accounts --------------------------------------------

    def business(self):
        profile = BusinessProfile.get()
        profile.name = profile.name or BUSINESS
        profile.legal_name = profile.legal_name or "Asha Tea Company Private Limited"
        profile.currency = "INR"
        profile.timezone = "Asia/Kolkata"
        profile.city, profile.region, profile.country = "Bengaluru", "Karnataka", "IN"
        profile.address_line1 = profile.address_line1 or "14 Church Street"
        profile.postal_code = profile.postal_code or "560001"
        profile.save()
        keys = [m.key for m in modules.manifests() if m.kind == "module"]
        for key in sorted(keys, key=lambda k: len(modules.get_manifest(k).depends_on)):
            if not modules.is_enabled(key):
                modules.enable(key)

    def people_and_users(self):
        from modules.people import services as people
        from modules.people.models import Department, Employee

        self.users, self.employees = {}, {}
        departments = {}
        owner = User.objects.filter(is_active=True).order_by("date_joined").first()
        for username, name, job, dept, manager, role in STAFF:
            user = owner if role == Role.OWNER and owner else None
            if user is None:
                user = User.objects.filter(username=username).first()
            if user is None:
                user = User(username=username, first_name=name.split()[0])
                user.set_unusable_password()
                user.save()
                assign_role(user, role)
            self.users[username] = user
            if dept not in departments:
                departments[dept] = Department.objects.create(name=dept)
            self.employees[username] = Employee.objects.create(
                name=name,
                job_title=job,
                department=departments[dept],
                manager=self.employees.get(manager),
                work_email=f"{username}@ashatea.example",
                work_phone=f"+91 80 4100 {self.rng.randint(1000, 9999)}",
                user=user,
                starts_on=self.day(self.rng.randint(120, 1600)),
            )
            # Encrypted the first time the Owner signs in (modules.people.hr).
            birthday = self.day(self.rng.randint(9000, 15000))
            with contextlib.suppress(people.PeopleError):
                people.save_private(self.employees[username], {"birthday": birthday})
        self.owner = self.users["asha"]

    def contacts(self):
        self.customers = [
            contacts.create_contact(
                name=name,
                kind=kind,
                email=email,
                phone=f"+91 9{self.rng.randint(100000000, 999999999)}",
                city=self.rng.choice(["Bengaluru", "Mysuru", "Chennai", "Kochi"]),
                country="IN",
                is_customer=True,
            )
            for name, kind, email in CUSTOMERS
        ]
        self.vendors = [
            contacts.create_contact(name=name, kind="company", email=email, is_vendor=True)
            for name, email in VENDORS
        ]

    # --- stock ----------------------------------------------------------------------

    def stock(self):
        from modules.inventory import services as stock
        from modules.inventory.models import Product, StockLocation

        shop = stock.default_location()
        shop.name = "Shop, Church Street"
        shop.save()
        StockLocation.objects.create(name="Warehouse, Peenya", sort_order=1)
        self.products = []
        for sku, name, category, unit, sale, cost, reorder, opening in PRODUCTS:
            product = Product.objects.create(
                sku=sku,
                name=name,
                category=category,
                unit=unit,
                sale_price=D(sale),
                cost_price=D(cost),
                reorder_level=D(reorder),
            )
            # Enough for months of sales, so the invoices below can issue.
            stock.receive(product, D(opening) + 400, reference="Opening stock")
            self.products.append(product)

    # --- sales and purchases -----------------------------------------------------------

    def tax(self):
        from modules.orders.models import TaxRate
        from modules.orders.services import ensure_tax_rate

        rate, _ = ensure_tax_rate("GST 5%", "5")
        TaxRate.objects.filter(pk=rate.pk).update(is_default=True)
        return rate

    def lines(self, count):
        picked = self.rng.sample(self.products[:8] + self.products[11:], count)
        return [
            {
                "product_id": p.pk,
                "sku": p.sku,
                "description": p.name,
                "quantity": D(self.rng.choice([1, 2, 3, 4, 6, 10])),
                "unit": p.unit,
                "unit_price": p.sale_price,
            }
            for p in picked
        ]

    def sales(self):
        from modules.orders import services as orders
        from modules.orders.models import Kind

        self.tax()
        span = self.months * 30
        for _ in range(self.months * 14):
            issued = self.past_weekday(1, span)
            customer = self.rng.choice(self.customers)
            invoice = orders.create_document(
                Kind.INVOICE,
                contact=customer,
                lines=self.lines(self.rng.randint(1, 4)),
                user=self.owner,
                issue_date=issued,
                due_date=issued + timedelta(days=15 if customer.kind == "company" else 7),
            )
            orders.issue(invoice)
            invoice.refresh_from_db()
            age = (self.today - issued).days
            # Older invoices are paid; a few recent ones are part-paid or overdue.
            if age > 40 or self.rng.random() < 0.55:
                orders.record_payment(
                    invoice,
                    amount=invoice.total,
                    date=min(self.today, issued + timedelta(days=self.rng.randint(1, 20))),
                    method=self.rng.choice(["bank", "upi", "card"]),
                )
            elif self.rng.random() < 0.4:
                orders.record_payment(
                    invoice, amount=(invoice.total / 2).quantize(D("1")), date=self.today
                )
        # One customer sent a box back: a credit note, refunded.
        returned = orders.documents(Kind.INVOICE).filter(amount_paid=F("total")).first()
        if returned is not None:
            note = orders.convert(returned, Kind.CREDIT_NOTE, user=self.owner)
            line = note.lines.first()
            back = {name: getattr(line, name) for name in (*orders.LINE_FIELDS, "taxes")}
            note = orders.update_document(
                note,
                lines=[{**back, "quantity": 1, "from_line": line.from_line}],
                taxes=[],
                issue_date=self.today,
                notes="One box arrived damaged.",
                restock=False,
            )
            note = orders.issue(note)
            orders.record_payment(note, amount=note.balance, date=self.today)
        for status in ["draft", "sent", "sent", "accepted"]:
            quote = orders.create_document(
                Kind.QUOTE,
                contact=self.rng.choice(self.customers[:6]),
                lines=self.lines(3),
                user=self.owner,
                issue_date=self.past_weekday(0, 20),
            )
            if status in ("sent", "accepted"):
                orders.mark_sent(quote)
            if status == "accepted":
                orders.accept(quote)
                order = orders.convert(quote, Kind.ORDER, user=self.owner)
                orders.fulfil(order)

    def counted(self):
        """A stock count that leaves a few products low, as in real life."""
        from modules.inventory import services as stock

        shop = stock.default_location()
        for product in self.products:
            target = D(self.rng.randint(int(product.reorder_level) + 5, 160))
            if product.sku in ("TEA-GRN-100", "CUP-KLR-06", "TEA-WHT-50"):
                target = D(self.rng.randint(2, int(product.reorder_level) - 1))
            stock.set_count(product, shop, target, note="Monthly count")

    def purchases(self):
        from modules.orders import services as orders
        from modules.orders.models import Kind

        for index, vendor in enumerate(self.vendors):
            products = self.products[index * 3 : index * 3 + 3]
            lines = [
                {
                    "product_id": p.pk,
                    "sku": p.sku,
                    "description": p.name,
                    "quantity": D(20),
                    "unit": p.unit,
                    "unit_price": p.cost_price,
                }
                for p in products
            ]
            bill = orders.create_document(
                Kind.BILL,
                contact=vendor,
                lines=lines,
                user=self.owner,
                issue_date=self.past_weekday(10, 80),
            )
            orders.issue(bill)
            if index % 2 == 0:
                bill.refresh_from_db()
                orders.record_payment(bill, amount=bill.total, date=self.day(5))
        order = orders.create_document(
            Kind.PURCHASE_ORDER,
            contact=self.vendors[0],
            lines=self.lines(2),
            user=self.owner,
            issue_date=self.day(3),
        )
        orders.mark_sent(order)

    # --- CRM ----------------------------------------------------------------------------

    def crm(self):
        from modules.crm import services as crm
        from modules.crm.models import Activity

        stages = list(crm.stages())
        open_stages = [s for s in stages if s.outcome == "open"]
        won = next(s for s in stages if s.outcome == "won")
        lost = next(s for s in stages if s.outcome == "lost")
        for name, kind, title, value in LEADS:
            crm.add_lead(
                name=name, kind=kind, deal_title=title, value=D(value), owner=self.users["priya"]
            )
        deal_specs = [
            (self.customers[1], "Room tea for 60 rooms", "92000", open_stages[-1]),
            (self.customers[0], "Second café: opening stock", "54000", open_stages[1]),
            (self.customers[4], "Office pantry, yearly", "36000", open_stages[0]),
            (
                self.customers[5],
                "Diwali gift boxes, 200",
                "290000",
                open_stages[2 % len(open_stages)],
            ),
            (self.customers[2], "Masala chai for 8 outlets", "120000", won),
            (self.customers[3], "Book café tasting menu", "22000", lost),
        ]
        for contact, title, value, stage in deal_specs:
            deal = crm.create_deal(
                title=title,
                contact=contact,
                value=D(value),
                owner=self.users["priya"],
                expected_close=self.today + timedelta(days=self.rng.randint(5, 60)),
            )
            if stage != deal.stage:
                crm.move_deal(deal, stage)
            crm.create_activity(
                kind=Activity.Kind.CALL,
                subject=f"Follow up: {title.lower()}",
                deal=deal,
                assigned_to=self.users["priya"],
                due_at=timezone.make_aware(
                    datetime.combine(self.today + timedelta(days=self.rng.randint(-2, 6)), time(11))
                ),
            )

    # --- projects and hours -----------------------------------------------------------

    def projects(self):
        from modules.projects import services as projects
        from modules.projects.models import Project, Task

        specs = [
            ("Chai Point: house blend", "CP-01", self.customers[2], "2500", Project.Status.ACTIVE),
            ("Garden Hotel tea menu", "GH-02", self.customers[1], "2000", Project.Status.ACTIVE),
            ("Diwali gifting range", "DW-03", None, None, Project.Status.PLANNED),
        ]
        tasks = [
            ("Shortlist six teas", Task.Status.DONE),
            ("Blend samples", Task.Status.DONE),
            ("Tasting with the client", Task.Status.DOING),
            ("Packaging artwork", Task.Status.WAITING),
            ("Price list", Task.Status.TODO),
            ("Staff training session", Task.Status.TODO),
        ]
        people = [self.owner, self.users["ravi"], self.users["priya"], self.users["meera"]]
        for name, code, contact, rate, status in specs:
            project = projects.save_project(
                Project(
                    name=name,
                    code=code,
                    contact=contact,
                    status=status,
                    hourly_rate=D(rate) if rate else None,
                    start_date=self.day(40),
                    due_date=self.today + timedelta(days=self.rng.randint(10, 45)),
                    owner=self.owner,
                )
            )
            made = [
                projects.save_task(
                    Task(
                        project=project,
                        title=title,
                        status=task_status,
                        assignee=self.rng.choice(people),
                        due_date=self.today + timedelta(days=self.rng.randint(-3, 20)),
                    )
                )
                for title, task_status in tasks[: self.rng.randint(4, 6)]
            ]
            if status != Project.Status.ACTIVE:
                continue
            for days_ago in range(1, 36):
                day = self.day(days_ago)
                if day.weekday() >= 5 or self.rng.random() < 0.4:
                    continue
                projects.log_time(
                    user=self.rng.choice(people),
                    project=project,
                    task=self.rng.choice(made),
                    hours=D(self.rng.choice(["0.5", "1", "1.5", "2", "3"])),
                    date=day,
                )

    # --- expenses -------------------------------------------------------------------

    def expenses(self):
        from modules.expenses import services as expenses
        from modules.expenses.models import Expense

        categories = {c.name: c for c in expenses.categories()}
        monthly = [("Rent", "Shop rent", "18000"), ("Utilities", "Electricity", "3200")]
        for month in range(self.months):
            paid = expenses.add_months(expenses.month_start(self.today), -month)
            if paid + timedelta(days=4) > self.today:
                continue
            for name, description, amount in monthly:
                expenses.save_expense(
                    Expense(
                        date=paid + timedelta(days=4),
                        category=categories[name],
                        description=description,
                        amount=D(amount) + self.rng.randint(0, 900),
                        method="bank",
                    ),
                    user=self.users["sana"],
                )
        others = [
            ("Supplies", "Packing tape and boxes", 900, 4200),
            ("Travel", "Auto to the warehouse", 120, 600),
            ("Marketing", "Instagram ads", 1500, 6000),
            ("Repairs", "Kettle repair", 400, 1800),
            ("Software", "Card machine fee", 499, 499),
        ]
        for _ in range(self.months * 5):
            name, description, low, high = self.rng.choice(others)
            expenses.save_expense(
                Expense(
                    date=self.past_weekday(0, self.months * 30),
                    category=categories[name],
                    description=description,
                    amount=D(self.rng.randint(low, high)),
                    method=self.rng.choice(["cash", "upi", "card"]),
                ),
                user=self.rng.choice([self.users["sana"], self.users["meera"]]),
            )

    # --- appointments ---------------------------------------------------------------

    def appointments(self):
        from modules.appointments import services as booking
        from modules.appointments.models import Appointment, BookingSettings, OpeningHours, Service

        for weekday in range(6):
            OpeningHours.objects.create(weekday=weekday, opens=time(10), closes=time(13))
            OpeningHours.objects.create(weekday=weekday, opens=time(14), closes=time(19))
        cfg = BookingSettings.get()
        cfg.online, cfg.capacity = True, 2
        cfg.message = "We're on Church Street, above the bakery. Tastings start on time."
        cfg.save()
        services = [
            Service.objects.create(
                name=name,
                duration=minutes,
                buffer=gap,
                price=D(price) if price else None,
                description=about,
                position=index,
            )
            for index, (name, minutes, gap, price, about) in enumerate(SERVICES)
        ]
        names = [c.name for c in self.customers[6:]] + ["Ishaan Gupta", "Diya Sharma"]
        for offset in range(-7, 12):
            day = self.today + timedelta(days=offset)
            if day.weekday() == 6:
                continue
            for hour in self.rng.sample([10, 11, 15, 16, 17], self.rng.randint(1, 3)):
                status = Appointment.Status.CONFIRMED
                if offset < 0:
                    status = self.rng.choice(
                        [Appointment.Status.DONE] * 4 + [Appointment.Status.NO_SHOW]
                    )
                elif offset > 1 and self.rng.random() < 0.25:
                    status = Appointment.Status.REQUESTED
                booking.save_appointment(
                    Appointment(
                        service=self.rng.choice(services),
                        starts_at=booking.at(day, time(hour)),
                        name=self.rng.choice(names),
                        status=status,
                        staff=self.rng.choice([self.users["ravi"], self.users["meera"]]),
                        source=Appointment.Source.ONLINE
                        if status == Appointment.Status.REQUESTED
                        else Appointment.Source.STAFF,
                    )
                )

    # --- leave ----------------------------------------------------------------------

    def leave(self):
        from modules.leave import services as leave
        from modules.leave.models import Holiday

        for days_ahead, name in [(18, "Founders' day"), (45, "Harvest festival")]:
            Holiday.objects.create(date=self.today + timedelta(days=days_ahead), name=name)
        annual = leave.leave_types().get(name="Annual leave")
        sick = leave.leave_types().get(name="Sick leave")
        e = self.employees
        plans = [
            (e["ravi"], annual, 9, 12, "approved"),
            (e["arjun"], sick, 0, 0, "approved"),
            (e["priya"], annual, 21, 25, "pending"),
            (e["sana"], annual, -20, -16, "approved"),
            (e["meera"], annual, 30, 34, "pending"),
        ]
        for employee, kind, start, end, status in plans:
            # One that falls on a weekend is skipped; the rest still make a fair picture.
            with contextlib.suppress(leave.LeaveError):
                self.ask_leave(leave, employee, kind, start, end, status)

    def ask_leave(self, leave, employee, kind, start, end, status):
        leave.request_leave(
            employee.pk,
            kind,
            self.today + timedelta(days=start),
            self.today + timedelta(days=end),
            user=self.owner if status == "approved" else employee.user,
            reason="Family visit" if kind.name == "Annual leave" else "",
        )
