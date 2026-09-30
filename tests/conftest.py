from decimal import Decimal

import pytest

from accounts.models import Department, Membership, Role, User
from circulation.models import Person, PersonKind
from inventory.models import Category, Item, Kind, Location
from inventory.services import receive_stock


@pytest.fixture(autouse=True)
def _media_and_data(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.IMPORT_DIR = tmp_path / "imports"
    settings.SITE_URL = "http://inventory.test"


def make_user(username, memberships=(), superuser=False):
    user = User.objects.create_user(username=username, password="pw-for-tests-only", is_superuser=superuser)
    for department, role in memberships:
        Membership.objects.create(user=user, department=department, role=role)
    return user


@pytest.fixture
def it(db):
    return Department.objects.create(code="IT", name="IT & Technology")


@pytest.fixture
def sci(db):
    return Department.objects.create(code="SCI", name="Science")


@pytest.fixture
def room(db):
    return Location.objects.create(name="Room 101")


@pytest.fixture
def users(it, sci):
    return {
        "admin": make_user("admin", superuser=True),
        "it_head": make_user("it_head", [(it, Role.HEAD)]),
        "it_staff": make_user("it_staff", [(it, Role.STAFF)]),
        "it_viewer": make_user("it_viewer", [(it, Role.VIEWER)]),
        "sci_staff": make_user("sci_staff", [(sci, Role.STAFF)]),
        "sci_head": make_user("sci_head", [(sci, Role.HEAD)]),
        "both": make_user("both", [(it, Role.STAFF), (sci, Role.VIEWER)]),
        "nobody": make_user("nobody"),
    }


def make_category(department, name="Things", kind=Kind.ASSET, **kwargs):
    return Category.objects.create(department=department, name=name, default_kind=kind, **kwargs)


def make_item(department, kind=Kind.ASSET, category=None, **kwargs):
    category = (
        category
        or Category.objects.filter(department=department, default_kind=kind).first()
        or make_category(department, name=f"{kind} things", kind=kind)
    )
    kwargs.setdefault("name", f"{department.code} {kind}")
    return Item.objects.create(department=department, category=category, kind=kind, **kwargs)


def make_stock(department, by, lots=((10, None),), **kwargs):
    """lots: (quantity, expiry_date) pairs."""
    item = make_item(department, Kind.STOCK, unit="each", **kwargs)
    for quantity, expiry in lots:
        receive_stock(item=item, by=by, quantity=Decimal(quantity), expiry_date=expiry)
    return item


def make_person(external_id="S1", kind=PersonKind.STUDENT, **kwargs):
    kwargs.setdefault("first_name", "Test")
    kwargs.setdefault("last_name", external_id)
    return Person.objects.create(kind=kind, external_id=external_id, **kwargs)


@pytest.fixture
def helpers():
    class H:
        user = staticmethod(make_user)
        category = staticmethod(make_category)
        item = staticmethod(make_item)
        stock = staticmethod(make_stock)
        person = staticmethod(make_person)

    return H
