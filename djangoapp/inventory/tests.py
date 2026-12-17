from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError

import pytest

from catalog.models import Product
from inventory.models import Receipt
from inventory.models import Sale
from inventory.models import SaleReturn

pytestmark = pytest.mark.django_db


def describe_allocations(sale: Sale) -> list[tuple[date, int, Decimal]]:
    return [
        (allocation.receipt.date, allocation.quantity, allocation.unit_cost)
        for allocation in sale.allocations.select_related("receipt").order_by(
            "date",
            "id",
        )
    ]


def describe_stock(as_of: date) -> dict[str, tuple[int, Decimal]]:
    return {
        row["product__sku"]: (row["quantity"], row["value"])
        for row in Receipt.objects.filter_in_stock(as_of).group_by_product()
    }


def test_shortage_of_earlier_sale_does_not_reduce_later_stock(demo_data):
    product = Product.objects.create(sku="C", name="Товар В")
    Sale.objects.register(
        product=product,
        marketplace=demo_data.ozon,
        date=date(2026, 12, 1),
        quantity=5,
        unit_price=Decimal(100),
        allow_shortage=True,
    )
    Receipt.objects.register(
        product=product,
        date=date(2026, 12, 2),
        quantity=10,
        unit_cost=Decimal(50),
    )

    assert Sale.objects.get_available_quantity(product, date(2026, 12, 3)) == 10  # noqa: PLR2004

    sale = Sale.objects.register(
        product=product,
        marketplace=demo_data.ozon,
        date=date(2026, 12, 3),
        quantity=8,
        unit_price=Decimal(100),
    )
    assert describe_allocations(sale) == [(date(2026, 12, 2), 8, Decimal(50))]


def test_sales_are_written_off_oldest_receipts_first(demo_data):
    sales = [demo_data.ozon_sale_a, demo_data.wildberries_sale_a, demo_data.ozon_sale_b]

    assert [sale.cost for sale in sales] == [
        Decimal(1800),
        Decimal(1000),
        Decimal(1200),
    ]
    assert describe_allocations(demo_data.ozon_sale_a) == [
        (date(2026, 12, 1), 1, Decimal(800)),
        (date(2026, 12, 3), 1, Decimal(1000)),
    ]
    assert all(sale.shortage_quantity == 0 for sale in sales)


def test_backdated_receipt_rewrites_later_sales(demo_data):
    Receipt.objects.register(
        product=demo_data.product_a,
        date=date(2026, 11, 30),
        quantity=2,
        unit_cost=Decimal(500),
    )

    assert demo_data.ozon_sale_a.cost == Decimal(1000)
    assert demo_data.wildberries_sale_a.cost == Decimal(800)
    assert describe_stock(date(2026, 12, 7))["A"] == (3, Decimal(3000))


@pytest.mark.parametrize(
    ("product_name", "sale_date", "quantity", "available"),
    [
        pytest.param("product_b", date(2026, 12, 7), 10, 3, id="more-than-stock"),
        pytest.param(
            "product_a",
            date(2026, 12, 4),
            2,
            1,
            id="backdated-takes-stock-of-later-sales",
        ),
    ],
)
def test_manual_sale_beyond_stock_is_rejected(
    demo_data,
    product_name,
    sale_date,
    quantity,
    available,
):
    with pytest.raises(ValidationError, match=f"доступно {available} шт"):
        Sale.objects.register(
            product=getattr(demo_data, product_name),
            marketplace=demo_data.wildberries,
            date=sale_date,
            quantity=quantity,
            unit_price=Decimal(1300),
        )

    assert Sale.objects.count() == 3  # noqa: PLR2004


def test_manual_sales_without_marketplace_id_do_not_collide(demo_data):
    for _ in range(2):
        Sale.objects.register(
            product=demo_data.product_b,
            marketplace=demo_data.wildberries,
            date=date(2026, 12, 8),
            quantity=1,
            unit_price=Decimal(1300),
        )

    assert Sale.objects.filter(external_id="").count() == 2  # noqa: PLR2004


def test_reported_sale_beyond_stock_keeps_shortage(demo_data):
    sale = Sale.objects.register(
        product=demo_data.product_b,
        marketplace=demo_data.wildberries,
        date=date(2026, 12, 8),
        quantity=5,
        unit_price=Decimal(1300),
        allow_shortage=True,
    )

    sale.refresh_from_db()
    assert sale.shortage_quantity == 2  # noqa: PLR2004
    assert sale.cost == Decimal(1800)
    assert describe_stock(date(2026, 12, 8)) == {"A": (1, Decimal(1000))}


def test_return_puts_last_written_off_units_back(demo_data):
    SaleReturn.objects.register(
        sale=demo_data.ozon_sale_a,
        date=date(2026, 12, 8),
        quantity=1,
    )

    assert demo_data.ozon_sale_a.cost == Decimal(800)
    assert describe_stock(date(2026, 12, 7))["A"] == (1, Decimal(1000))
    assert describe_stock(date(2026, 12, 8))["A"] == (2, Decimal(2000))


@pytest.mark.parametrize(
    ("return_date", "quantity", "message"),
    [
        pytest.param(date(2026, 12, 4), 1, "раньше даты продажи", id="before-sale"),
        pytest.param(date(2026, 12, 8), 3, "не больше 2 шт", id="more-than-sold"),
    ],
)
def test_invalid_return_is_rejected(demo_data, return_date, quantity, message):
    with pytest.raises(ValidationError, match=message):
        SaleReturn.objects.register(
            sale=demo_data.ozon_sale_a,
            date=return_date,
            quantity=quantity,
        )

    assert not demo_data.ozon_sale_a.returns.exists()


@pytest.mark.parametrize(
    ("quantity", "unit_cost", "field"),
    [
        pytest.param(0, Decimal(800), "quantity", id="zero-quantity"),
        pytest.param(1, Decimal(-1), "unit_cost", id="negative-cost"),
    ],
)
def test_invalid_receipt_is_rejected(demo_data, quantity, unit_cost, field):
    with pytest.raises(ValidationError) as exc_info:
        Receipt.objects.register(
            product=demo_data.product_a,
            date=date(2026, 12, 9),
            quantity=quantity,
            unit_cost=unit_cost,
        )

    assert field in exc_info.value.message_dict
    assert Receipt.objects.count() == 3  # noqa: PLR2004


@pytest.mark.parametrize(
    ("as_of", "expected", "total"),
    [
        pytest.param(date(2026, 11, 30), {}, Decimal(0), id="before-receipts"),
        pytest.param(
            date(2026, 12, 4),
            {"A": (4, Decimal(3800)), "B": (5, Decimal(3000))},
            Decimal(6800),
            id="before-sales",
        ),
        pytest.param(
            date(2026, 12, 7),
            {"A": (1, Decimal(1000)), "B": (3, Decimal(1800))},
            Decimal(2800),
            id="after-sales",
        ),
    ],
)
def test_stock_on_date(demo_data, as_of, expected, total):
    assert describe_stock(as_of) == expected
    assert Receipt.objects.filter_in_stock(as_of).get_value() == total
