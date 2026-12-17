from datetime import date
from decimal import Decimal
from http import HTTPStatus

from django.urls import reverse

import pytest

from inventory.models import Sale
from inventory.models import SaleReturn

pytestmark = pytest.mark.django_db

DECEMBER = {"date_from": "2026-12-01", "date_to": "2026-12-31"}


@pytest.fixture
def url_summary() -> str:
    return reverse("dashboard:summary")


@pytest.fixture
def url_details() -> str:
    return reverse("dashboard:details")


@pytest.fixture
def url_sale_list() -> str:
    return reverse("dashboard:sale_list")


@pytest.fixture
def url_sale_add() -> str:
    return reverse("dashboard:sale_add")


@pytest.fixture
def url_receipt_list() -> str:
    return reverse("dashboard:receipt_list")


@pytest.fixture
def url_receipt_add() -> str:
    return reverse("dashboard:receipt_add")


@pytest.fixture
def url_stock() -> str:
    return reverse("dashboard:stock")


@pytest.fixture
def url_expense_list() -> str:
    return reverse("dashboard:expense_list")


@pytest.fixture
def url_import_list() -> str:
    return reverse("dashboard:import_list")


def describe_summary(response) -> tuple[Decimal, ...]:
    total = response.context["report"]["total"]
    return (
        total["revenue"],
        total["cost"],
        total["expenses"],
        total["profit"],
        response.context["stock_value"],
    )


def test_summary_shows_period_figures(client, demo_data, url_summary):
    response = client.get(url_summary, DECEMBER)

    assert response.status_code == HTTPStatus.OK
    assert describe_summary(response) == (6900, 4000, 1290, 1610, 2800)
    assert [row["profit"] for row in response.context["report"]["by_product"]] == [
        850,
        760,
    ]
    assert "23,3 %" in response.content.decode()


@pytest.mark.parametrize(
    "query",
    [
        pytest.param({}, id="no-period"),
        pytest.param(
            {"date_from": "2026-12-31", "date_to": "2026-12-01"},
            id="inverted",
        ),
        pytest.param(
            {"date_from": "not-a-date", "date_to": "2026-12-31"},
            id="not-a-date",
        ),
    ],
)
def test_missing_or_invalid_period_falls_back_to_all_operations(
    client,
    demo_data,
    url_summary,
    query,
):
    response = client.get(url_summary, query)

    assert response.status_code == HTTPStatus.OK
    assert (response.context["date_from"], response.context["date_to"]) == (
        date(2026, 12, 1),
        date(2026, 12, 7),
    )
    assert response.context["period_form"].is_bound == bool(query)


def test_default_period_covers_returns_and_expenses(client, demo_data, url_summary):
    SaleReturn.objects.register(
        sale=demo_data.ozon_sale_b,
        date=date(2026, 12, 10),
        quantity=1,
    )

    response = client.get(url_summary)

    assert (response.context["date_from"], response.context["date_to"]) == (
        date(2026, 12, 1),
        date(2026, 12, 10),
    )


def test_details_list_operations_behind_a_figure(client, demo_data, url_details):
    response = client.get(
        url_details,
        {
            **DECEMBER,
            "product": demo_data.product_a.pk,
            "marketplace": demo_data.ozon.pk,
        },
    )

    context = response.context
    assert (
        context["revenue"],
        context["cost"],
        context["expenses_total"],
        context["profit"],
    ) == (3000, 1800, 550, 650)
    assert [
        (row.receipt.date, row.quantity, row.unit_cost)
        for row in context["allocations"]
    ] == [
        (date(2026, 12, 1), 1, Decimal(800)),
        (date(2026, 12, 3), 1, Decimal(1000)),
    ]


@pytest.mark.parametrize(
    "url_name",
    [
        "url_sale_list",
        "url_receipt_list",
        "url_stock",
        "url_expense_list",
        "url_import_list",
        "url_sale_add",
        "url_receipt_add",
    ],
)
def test_pages_open(client, demo_data, request, url_name):
    response = client.get(request.getfixturevalue(url_name), DECEMBER)

    assert response.status_code == HTTPStatus.OK


def test_sale_form_records_sale_and_updates_figures(
    client,
    demo_data,
    url_sale_add,
    url_sale_list,
    url_summary,
):
    response = client.post(
        url_sale_add,
        {
            "product": demo_data.product_b.pk,
            "marketplace": demo_data.wildberries.pk,
            "date": "2026-12-08",
            "quantity": 1,
            "unit_price": "1300",
        },
    )

    assert response.url == f"{url_sale_list}?added={Sale.objects.latest('pk').pk}"
    assert describe_summary(client.get(url_summary, DECEMBER)) == (
        8200,
        4600,
        1290,
        2310,
        2200,
    )


def test_sale_form_shows_stock_error_next_to_quantity(client, demo_data, url_sale_add):
    response = client.post(
        url_sale_add,
        {
            "product": demo_data.product_b.pk,
            "marketplace": demo_data.wildberries.pk,
            "date": "2026-12-08",
            "quantity": 10,
            "unit_price": "1300",
        },
    )

    assert response.status_code == HTTPStatus.OK
    assert response.context["form"].errors["quantity"] == [
        "Недостаточно остатка: для продажи на 08.12.2026 доступно 3 шт.",
    ]
    assert Sale.objects.count() == 3  # noqa: PLR2004


def test_receipt_form_records_receipt(client, demo_data, url_receipt_add, url_summary):
    response = client.post(
        url_receipt_add,
        {
            "product": demo_data.product_a.pk,
            "date": "2026-12-08",
            "quantity": 2,
            "unit_cost": "900",
        },
    )

    assert response.status_code == HTTPStatus.FOUND
    assert client.get(url_summary, DECEMBER).context["stock_value"] == 4600  # noqa: PLR2004
