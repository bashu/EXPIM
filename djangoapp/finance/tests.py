from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError

import pytest

from finance.models import Expense
from finance.models import ExpenseCategory
from inventory.models import SaleReturn

pytestmark = pytest.mark.django_db

DECEMBER = (date(2026, 12, 1), date(2026, 12, 31))


def describe_row(row: dict) -> tuple[Decimal, ...]:
    return row["revenue"], row["cost"], row["expenses"], row["profit"], row["margin"]


def describe_breakdown(
    rows: list[dict],
    *names: str,
) -> dict[tuple, tuple[Decimal, ...]]:
    return {tuple(row[name] for name in names): describe_row(row) for row in rows}


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        pytest.param(
            DECEMBER,
            (6900, 4000, 1290, 1610, Decimal("23.3")),
            id="whole-period",
        ),
        pytest.param(
            (date(2026, 12, 6), date(2026, 12, 6)),
            (1500, 1000, 300, 200, Decimal("13.3")),
            id="one-day",
        ),
        pytest.param(
            (date(2026, 11, 1), date(2026, 11, 30)),
            (0, 0, 0, 0, None),
            id="no-sales",
        ),
    ],
)
def test_profit_total_for_period(demo_data, period, expected):
    report = Expense.objects.get_profit_report(*period)

    assert describe_row(report["total"]) == expected


def test_profit_breakdowns(demo_data):
    report = Expense.objects.get_profit_report(*DECEMBER)

    assert describe_breakdown(report["by_product"], "product_name") == {
        ("Товар А",): (4500, 2800, 850, 850, Decimal("18.9")),
        ("Товар Б",): (2400, 1200, 440, 760, Decimal("31.7")),
    }
    assert describe_breakdown(report["by_marketplace"], "marketplace_name") == {
        ("Ozon",): (5400, 3000, 990, 1410, Decimal("26.1")),
        ("Wildberries",): (1500, 1000, 300, 200, Decimal("13.3")),
    }
    assert describe_breakdown(
        report["by_pair"],
        "product_name",
        "marketplace_name",
    ) == {
        ("Товар А", "Ozon"): (3000, 1800, 550, 650, Decimal("21.7")),
        ("Товар А", "Wildberries"): (1500, 1000, 300, 200, Decimal("13.3")),
        ("Товар Б", "Ozon"): (2400, 1200, 440, 760, Decimal("31.7")),
    }


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        pytest.param(
            DECEMBER,
            (5400, 3000, 1290, 1110, Decimal("20.6")),
            id="with-sale",
        ),
        pytest.param(
            (date(2026, 12, 8), date(2026, 12, 8)),
            (-1500, -1000, 0, -500, None),
            id="return-only",
        ),
    ],
)
def test_return_reduces_profit_in_its_period(demo_data, period, expected):
    SaleReturn.objects.register(
        sale=demo_data.ozon_sale_a,
        date=date(2026, 12, 8),
        quantity=1,
    )

    report = Expense.objects.get_profit_report(*period)

    assert describe_row(report["total"]) == expected


def test_expenses_by_category(demo_data):
    totals = {
        row["category"]: row["total"]
        for row in Expense.objects.filter(date__range=DECEMBER).group_by_category()
    }

    assert totals == {
        ExpenseCategory.COMMISSION: Decimal(690),
        ExpenseCategory.ADVERTISING: Decimal(330),
        ExpenseCategory.LOGISTICS: Decimal(270),
    }


def test_expense_must_match_its_sale(demo_data):
    expense = Expense(
        marketplace=demo_data.wildberries,
        product=demo_data.product_a,
        sale=demo_data.ozon_sale_a,
        date=demo_data.ozon_sale_a.date,
        category=ExpenseCategory.COMMISSION,
        amount=Decimal(100),
    )

    with pytest.raises(
        ValidationError,
        match="совпадать с ней по товару, площадке и дате",
    ):
        expense.full_clean()
