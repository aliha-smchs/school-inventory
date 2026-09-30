"""
Create the standard departments, categories and locations (safe to run again).
With --demo, also add example items, people, loans and users for trying the app out.
"""

import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Department, Membership, Role, User
from circulation.models import Person, PersonKind
from circulation.services import checkout_item
from inventory.models import Category, Condition, Item, Kind, Location
from inventory.services import open_maintenance, receive_stock

A, S, L = Kind.ASSET, Kind.STOCK, Kind.LICENSE


def text(key, label, **extra):
    return {"key": key, "label": label, "type": "text", **extra}


def number(key, label):
    return {"key": key, "label": label, "type": "number"}


def day(key, label):
    return {"key": key, "label": label, "type": "date"}


def choice(key, label, choices):
    return {"key": key, "label": label, "type": "choice", "choices": choices}


def flag(key, label):
    return {"key": key, "label": label, "type": "bool"}


DEPARTMENTS = [
    ("IT", "IT & Technology"),
    ("SCI", "Science"),
    ("ART", "Art, Design & Vocational"),
    ("PE", "Athletics & PE"),
    ("FAC", "Facilities & Maintenance"),
    ("ADM", "Administration & Library"),
]

# (name, kind, options)
CATEGORIES = {
    "IT": [
        (
            "Chromebooks",
            A,
            {"default_loan_days": 300, "custom_fields": [day("aue_date", "Auto-update expiry")]},
        ),
        (
            "Laptops",
            A,
            {
                "default_loan_days": 365,
                "custom_fields": [text("cpu", "Processor"), number("ram_gb", "RAM (GB)")],
            },
        ),
        (
            "Projectors & displays",
            A,
            {"default_loan_days": 7, "custom_fields": [number("lamp_hours", "Lamp hours")]},
        ),
        (
            "Servers & racks",
            A,
            {
                "loanable": False,
                "custom_fields": [text("ip_address", "IP address"), text("mac_address", "MAC address")],
            },
        ),
        (
            "Network equipment",
            A,
            {
                "loanable": False,
                "custom_fields": [
                    text("ip_address", "IP address"),
                    text("mac_address", "MAC address"),
                    number("ports", "Ports"),
                ],
            },
        ),
        (
            "Software",
            L,
            {
                "custom_fields": [
                    text("vendor", "Vendor"),
                    choice(
                        "platform",
                        "Platform",
                        ["Windows", "macOS", "ChromeOS", "iPadOS", "Web", "Multi-platform"],
                    ),
                ]
            },
        ),
        ("Peripherals & cables", S, {"default_unit": "each", "default_loan_days": 7}),
    ],
    "SCI": [
        (
            "Microscopes",
            A,
            {
                "default_loan_days": 7,
                "custom_fields": [choice("type", "Type", ["Compound", "Stereo", "Digital"])],
            },
        ),
        ("Lab equipment", S, {"default_unit": "each", "default_loan_days": 1}),
        (
            "Chemical reagents",
            S,
            {
                "loanable": False,
                "track_expiry": True,
                "default_unit": "mL",
                "custom_fields": [
                    text("cas_number", "CAS number"),
                    choice(
                        "hazard",
                        "Hazard class",
                        ["Flammable", "Corrosive", "Toxic", "Oxidiser", "Irritant", "Non-hazardous"],
                    ),
                    text("concentration", "Concentration"),
                    text("cabinet", "Storage cabinet"),
                ],
            },
        ),
        ("Safety gear", S, {"default_unit": "each", "default_loan_days": 1}),
        ("Models & specimens", A, {"default_loan_days": 14}),
    ],
    "ART": [
        ("3D printers", A, {"loanable": False, "custom_fields": [text("filament", "Filament type")]}),
        ("Laser cutters", A, {"loanable": False, "custom_fields": [number("power_w", "Laser power (W)")]}),
        ("Pottery wheels & kilns", A, {"loanable": False}),
        (
            "Power tools",
            A,
            {"default_loan_days": 1, "custom_fields": [flag("training_required", "Training required")]},
        ),
        ("Hand tools", S, {"default_unit": "each", "default_loan_days": 7}),
        ("Textiles", S, {"loanable": False, "default_unit": "m"}),
        ("Art supplies", S, {"loanable": False, "default_unit": "each"}),
    ],
    "PE": [
        (
            "Uniforms",
            S,
            {
                "default_unit": "each",
                "default_loan_days": 300,
                "custom_fields": [
                    choice("size", "Size", ["XS", "S", "M", "L", "XL", "XXL"]),
                    text("team", "Team"),
                ],
            },
        ),
        ("Gym machinery", A, {"loanable": False}),
        ("Balls & small equipment", S, {"default_unit": "each", "default_loan_days": 7}),
        ("Mats", S, {"loanable": False, "default_unit": "each"}),
        ("Field maintenance", A, {"default_loan_days": 1}),
    ],
    "FAC": [
        ("Cleaning equipment", A, {"default_loan_days": 1}),
        ("Cleaning supplies", S, {"loanable": False, "default_unit": "each"}),
        (
            "Vehicles",
            A,
            {
                "default_loan_days": 1,
                "custom_fields": [
                    text("plate", "Registration plate"),
                    text("vin", "VIN"),
                    number("seats", "Seats"),
                    day("insurance_until", "Insurance until"),
                ],
            },
        ),
        (
            "HVAC parts",
            S,
            {
                "loanable": False,
                "default_unit": "each",
                "custom_fields": [text("part_number", "Part number"), text("fits", "Fits unit")],
            },
        ),
        (
            "Keys",
            A,
            {
                "custom_fields": [
                    text("key_code", "Key code"),
                    text("opens", "Opens"),
                    number("copy", "Copy number"),
                ]
            },
        ),
    ],
    "ADM": [
        (
            "Textbooks",
            S,
            {
                "default_unit": "each",
                "default_loan_days": 300,
                "custom_fields": [
                    text("isbn", "ISBN"),
                    text("edition", "Edition"),
                    text("subject", "Subject"),
                ],
            },
        ),
        ("Reference books", A, {"default_loan_days": 14, "custom_fields": [text("isbn", "ISBN")]}),
        (
            "Office printers",
            A,
            {
                "loanable": False,
                "custom_fields": [text("ip_address", "IP address"), text("toner", "Toner model")],
            },
        ),
        ("Office equipment", A, {"default_loan_days": 7}),
        ("Front-desk computers", A, {"loanable": False}),
    ],
    None: [
        ("Furniture", S, {"loanable": False, "default_unit": "each"}),
        ("General equipment", A, {"default_loan_days": 7}),
    ],
}

LOCATIONS = [
    ("Main Office", "Admin block"),
    ("Library", "Admin block"),
    ("Server Room", "Admin block"),
    *[(f"Room {n}", "Main building") for n in range(101, 111)],
    ("Biology Lab", "Science block"),
    ("Chemistry Lab", "Science block"),
    ("Physics Lab", "Science block"),
    ("Chemical Store", "Science block"),
    ("Art Studio", "Arts block"),
    ("Workshop", "Arts block"),
    ("Gym", "Sports"),
    ("Field Shed", "Sports"),
    ("Maintenance Shed", "Grounds"),
    ("Bus Garage", "Grounds"),
]

FIRST = [
    "Aisha",
    "Ben",
    "Chloé",
    "Daniel",
    "Emeka",
    "Fatima",
    "George",
    "Hana",
    "Isaac",
    "Jasmine",
    "Kofi",
    "Lena",
    "Mateo",
    "Nadia",
    "Oliver",
    "Priya",
    "Quinn",
    "Rosa",
    "Samuel",
    "Tariq",
]
LAST = [
    "Okafor",
    "Smith",
    "Dubois",
    "Kim",
    "Mensah",
    "Hassan",
    "Brown",
    "Sato",
    "Cohen",
    "Patel",
    "Owusu",
    "Novak",
    "García",
    "Rahman",
    "Jones",
    "Singh",
    "Murphy",
    "Silva",
    "Ade",
    "Ali",
]


class Command(BaseCommand):
    help = "Create standard departments, categories and locations. --demo adds sample data and users."

    def add_arguments(self, parser):
        parser.add_argument(
            "--demo", action="store_true", help="Also add demo items, people, loans and users."
        )
        parser.add_argument("--password", help="Password for all demo users (default: random, printed once).")
        parser.add_argument("--force", action="store_true", help="Allow --demo when DEBUG is off.")

    def handle(self, *args, demo=False, password=None, force=False, **options):
        with transaction.atomic():
            departments = self.seed_structure()
        self.stdout.write(
            self.style.SUCCESS(
                f"{Department.objects.count()} departments, {Category.objects.count()} categories, "
                f"{Location.objects.count()} locations."
            )
        )
        if not demo:
            return
        if not settings.DEBUG and not force:
            raise CommandError("Refusing to add demo data with DEBUG off. Use --force if you really mean it.")
        if Person.objects.filter(external_id="S1001").exists():
            self.stdout.write("Demo data already present; skipping.")
            return
        with transaction.atomic():
            self.seed_demo(departments, password)

    # ------------------------------------------------------------------
    def seed_structure(self):
        departments = {}
        for code, name in DEPARTMENTS:
            dept, _ = Department.objects.get_or_create(code=code, defaults={"name": name})
            departments[code] = dept
        for code, categories in CATEGORIES.items():
            for name, kind, options in categories:
                Category.objects.update_or_create(
                    department=departments.get(code) if code else None,
                    name=name,
                    defaults={"default_kind": kind, **options},
                )
        for name, building in LOCATIONS:
            Location.objects.get_or_create(name=name, defaults={"building": building})
        return departments

    # ------------------------------------------------------------------
    def seed_demo(self, d, password):
        today = timezone.localdate()
        users = self.demo_users(d, password)
        admin = users["admin"]
        loc = {x.name: x for x in Location.objects.all()}
        cat = {
            (c.department.code if c.department else None, c.name): c
            for c in Category.objects.select_related("department")
        }

        def asset(dept, category, name, **kw):
            return Item.objects.create(
                department=d[dept],
                category=cat[(dept, category)],
                kind=A,
                name=name,
                condition=kw.pop("condition", Condition.GOOD),
                created_by=admin,
                **kw,
            )

        def stock(dept, category, name, lots=(), **kw):
            c = cat[(dept if (dept, category) in cat else None, category)]
            item = Item.objects.create(
                department=d[dept], category=c, kind=S, name=name, created_by=admin, **kw
            )
            for qty, extra in lots:
                receive_stock(item=item, by=admin, quantity=qty, note="Demo opening stock", **extra)
            return item

        # IT
        chromebooks = [
            asset(
                "IT",
                "Chromebooks",
                "Chromebook Acer 314",
                serial_number=f"CB{2400 + n}",
                manufacturer="Acer",
                model_number="C934",
                purchase_date=today - timedelta(days=400),
                purchase_cost=Decimal("289.00"),
                warranty_until=today + timedelta(days=40 if n == 1 else 330),
                home_location=loc["Library"],
                specs={"aue_date": "2031-06-01"},
            )
            for n in range(1, 7)
        ]
        asset(
            "IT",
            "Laptops",
            "Dell Latitude 5440 (staff)",
            serial_number="DL5440-778",
            manufacturer="Dell",
            model_number="Latitude 5440",
            specs={"cpu": "Core i5", "ram_gb": 16},
        )
        projector = asset(
            "IT",
            "Projectors & displays",
            "Epson EB-W51 projector",
            serial_number="EPW51-0192",
            home_location=loc["Room 101"],
            specs={"lamp_hours": 3120},
        )
        asset(
            "IT",
            "Network equipment",
            "Core switch 48-port",
            serial_number="SW-48-0001",
            home_location=loc["Server Room"],
            specs={"ip_address": "10.0.0.2", "ports": 48},
        )
        adobe = Item.objects.create(
            department=d["IT"],
            category=cat[("IT", "Software")],
            kind=L,
            name="Adobe Creative Cloud (education)",
            seat_count=25,
            expires_on=today + timedelta(days=21),
            specs={"vendor": "Adobe", "platform": "Multi-platform"},
        )
        stock(
            "IT",
            "Peripherals & cables",
            "HDMI cable 2 m",
            reorder_level=10,
            home_location=loc["Server Room"],
            lots=[(40, {"location": loc["Server Room"]})],
        )

        # Science
        microscopes = [
            asset(
                "SCI",
                "Microscopes",
                f"Compound microscope #{n}",
                serial_number=f"MIC-{100 + n}",
                home_location=loc["Biology Lab"],
                next_service_due=today + timedelta(days=20),
                specs={"type": "Compound"},
            )
            for n in range(1, 4)
        ]
        stock(
            "SCI",
            "Chemical reagents",
            "Hydrochloric acid 1 M",
            unit="mL",
            reorder_level=500,
            home_location=loc["Chemical Store"],
            specs={
                "cas_number": "7647-01-0",
                "hazard": "Corrosive",
                "concentration": "1 M",
                "cabinet": "Acid cabinet A",
            },
            lots=[
                (
                    500,
                    {
                        "lot_number": "HCL-2301",
                        "expiry_date": today + timedelta(days=10),
                        "location": loc["Chemical Store"],
                    },
                ),
                (
                    1000,
                    {
                        "lot_number": "HCL-2407",
                        "expiry_date": today + timedelta(days=240),
                        "location": loc["Chemical Store"],
                    },
                ),
            ],
        )
        stock(
            "SCI",
            "Chemical reagents",
            "Ethanol 96%",
            unit="mL",
            reorder_level=250,
            home_location=loc["Chemical Store"],
            specs={"cas_number": "64-17-5", "hazard": "Flammable", "cabinet": "Flammables cabinet"},
            lots=[
                (
                    250,
                    {
                        "lot_number": "ETH-2211",
                        "expiry_date": today - timedelta(days=5),
                        "location": loc["Chemical Store"],
                    },
                ),
                (
                    1000,
                    {
                        "lot_number": "ETH-2403",
                        "expiry_date": today + timedelta(days=400),
                        "location": loc["Chemical Store"],
                    },
                ),
            ],
        )
        stock(
            "SCI",
            "Lab equipment",
            "Bunsen burner",
            reorder_level=20,
            home_location=loc["Chemistry Lab"],
            lots=[(24, {"location": loc["Chemistry Lab"]})],
        )
        stock(
            "SCI",
            "Safety gear",
            "Safety goggles",
            reorder_level=30,
            home_location=loc["Chemistry Lab"],
            lots=[(8, {"location": loc["Chemistry Lab"]})],
        )
        asset("SCI", "Models & specimens", "Human torso anatomical model", home_location=loc["Biology Lab"])

        # Art
        asset(
            "ART",
            "3D printers",
            "Prusa MK4 3D printer",
            serial_number="PR-MK4-5521",
            home_location=loc["Workshop"],
            specs={"filament": "PLA 1.75 mm"},
            next_service_due=today - timedelta(days=3),
        )
        asset(
            "ART",
            "Laser cutters",
            "Glowforge Pro laser cutter",
            home_location=loc["Workshop"],
            specs={"power_w": 45},
        )
        asset("ART", "Pottery wheels & kilns", "Shimpo pottery wheel", home_location=loc["Art Studio"])
        stock(
            "ART",
            "Art supplies",
            "Acrylic paint set (12 colours)",
            reorder_level=15,
            home_location=loc["Art Studio"],
            lots=[(12, {"location": loc["Art Studio"]})],
        )
        stock(
            "ART",
            "Textiles",
            "Cotton calico fabric",
            unit="m",
            home_location=loc["Art Studio"],
            lots=[(40, {"location": loc["Art Studio"]})],
        )

        # PE
        jerseys = stock(
            "PE",
            "Uniforms",
            "Basketball jersey (M)",
            home_location=loc["Gym"],
            specs={"size": "M", "team": "Varsity"},
            lots=[(20, {"location": loc["Gym"]})],
        )
        stock(
            "PE",
            "Balls & small equipment",
            "Football size 5",
            reorder_level=10,
            home_location=loc["Field Shed"],
            lots=[(25, {"location": loc["Field Shed"]})],
        )
        asset(
            "PE",
            "Gym machinery",
            "Treadmill LifeFitness",
            home_location=loc["Gym"],
            next_service_due=today + timedelta(days=10),
        )
        stock(
            "PE",
            "Mats",
            "Gymnastics mat 2 m",
            home_location=loc["Gym"],
            lots=[(12, {"location": loc["Gym"]})],
        )

        # Facilities
        van = asset(
            "FAC",
            "Vehicles",
            "Ford Transit minibus",
            home_location=loc["Bus Garage"],
            specs={
                "plate": "SCH 101",
                "seats": 14,
                "insurance_until": (today + timedelta(days=150)).isoformat(),
            },
        )
        keys = [
            asset(
                "FAC",
                "Keys",
                f"Key — Chemistry Lab (copy {n})",
                specs={"key_code": "K-CHEM", "opens": "Chemistry Lab, Chemical Store", "copy": n},
            )
            for n in range(1, 4)
        ]
        stock(
            "FAC",
            "HVAC parts",
            "Air filter 24×24",
            reorder_level=10,
            home_location=loc["Maintenance Shed"],
            specs={"part_number": "AF-2424-M8"},
            lots=[(6, {"location": loc["Maintenance Shed"]})],
        )
        stock(
            "FAC",
            "Furniture",
            "Student chair (blue)",
            home_location=None,
            lots=[(30, {"location": loc["Room 101"]}), (28, {"location": loc["Room 102"]})],
        )

        # Admin & library
        stock(
            "ADM",
            "Textbooks",
            "Biology: Life on Earth (10th ed.)",
            home_location=loc["Library"],
            specs={"isbn": "978-0-13-000000-1", "edition": "10th", "subject": "Biology"},
            lots=[(120, {"location": loc["Library"]})],
        )
        asset(
            "ADM",
            "Office printers",
            "HP LaserJet M507 (front office)",
            serial_number="HPM507-331",
            home_location=loc["Main Office"],
            specs={"toner": "HP 89A"},
        )
        asset("ADM", "Office equipment", "Laminator A3", home_location=loc["Main Office"])

        # People
        students = []
        for n in range(20):
            grade = 9 + n % 4
            students.append(
                Person.objects.create(
                    kind=PersonKind.STUDENT,
                    external_id=f"S{1001 + n}",
                    first_name=FIRST[n],
                    last_name=LAST[n],
                    grade=str(grade),
                    class_group=f"{grade}{'ABC'[n % 3]}",
                )
            )
        staff = [
            Person.objects.create(
                kind=PersonKind.STAFF,
                external_id=f"T00{n}",
                first_name=f,
                last_name=last,
                email=f"{f.lower()}.{last.lower()}@school.example",
            )
            for n, (f, last) in enumerate(
                [
                    ("Maria", "Lopez"),
                    ("James", "Wright"),
                    ("Grace", "Nwosu"),
                    ("Tom", "Becker"),
                    ("Yuki", "Tanaka"),
                ],
                start=1,
            )
        ]

        # Loans (one overdue), a seat, a key, a uniform, a repair
        checkout_item(item=chromebooks[0], by=admin, person=students[0], due_on=today + timedelta(days=200))
        late = checkout_item(
            item=chromebooks[1], by=admin, person=students[1], due_on=today - timedelta(days=6)
        )
        late.checked_out_at = timezone.now() - timedelta(days=20)
        late.save()
        checkout_item(
            item=microscopes[0], by=admin, location=loc["Room 104"], due_on=today + timedelta(days=5)
        )
        checkout_item(item=keys[0], by=admin, person=staff[1])
        checkout_item(item=adobe, by=admin, person=staff[0])
        checkout_item(item=adobe, by=admin, location=loc["Room 105"])
        checkout_item(
            item=jerseys, by=admin, person=students[4], quantity=1, due_on=today + timedelta(days=120)
        )
        checkout_item(item=van, by=admin, person=staff[3], due_on=today + timedelta(days=1), note="Away game")
        open_maintenance(
            item=projector, by=admin, problem="Lamp flickers and the image is dim.", vendor="AV Services Ltd"
        )

        self.stdout.write(
            self.style.SUCCESS(f"Demo data: {Item.objects.count()} items, {Person.objects.count()} people.")
        )

    def demo_users(self, d, password):
        specs = [
            ("admin", "Admin", "User", True, []),
            ("it_head", "Irene", "Tech", False, [("IT", Role.HEAD)]),
            ("sci_head", "Sam", "Curie", False, [("SCI", Role.HEAD)]),
            ("sci_staff", "Sofia", "Lab", False, [("SCI", Role.STAFF)]),
            ("pe_fac", "Pat", "Coach", False, [("PE", Role.STAFF), ("FAC", Role.STAFF)]),
            ("viewer", "Vic", "Reader", False, [("ADM", Role.VIEWER), ("SCI", Role.VIEWER)]),
        ]
        users = {}
        lines = []
        for username, first, last, superuser, memberships in specs:
            pw = password or secrets.token_urlsafe(9)
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "first_name": first,
                    "last_name": last,
                    "is_superuser": superuser,
                    "is_staff": superuser,
                },
            )
            if created:
                user.set_password(pw)
                user.save()
                lines.append(f"  {username:<10} {pw}")
            for code, role in memberships:
                Membership.objects.update_or_create(user=user, department=d[code], defaults={"role": role})
            users[username] = user
        if lines:
            self.stdout.write("Demo users (write these down — shown only once):")
            for line in lines:
                self.stdout.write(line)
        return users
