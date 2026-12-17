from datetime import date
from typing import TYPE_CHECKING

import pytest

from finance.models import Expense
from integrations.clients import OzonClient
from integrations.clients import WildberriesClient
from integrations.models import ImportRun
from integrations.models import ImportStatus
from inventory.models import Sale

if TYPE_CHECKING:
    from decimal import Decimal

pytestmark = pytest.mark.django_db

DECEMBER = (date(2026, 12, 1), date(2026, 12, 31))


def describe_run(run: ImportRun) -> tuple:
    return (
        run.status,
        run.created_count,
        run.updated_count,
        run.skipped_count,
        run.rejected_count,
    )


def describe_totals() -> tuple[Decimal, ...]:
    total = Expense.objects.get_profit_report(*DECEMBER)["total"]
    return total["revenue"], total["cost"], total["expenses"], total["profit"]


def test_demo_import_loads_task_operations(demo_data):
    runs = {
        run.marketplace.code: describe_run(run)
        for run in ImportRun.objects.select_related("marketplace")
    }

    assert runs == {
        "ozon": (ImportStatus.SUCCESS, 8, 0, 0, 0),
        "wb": (ImportStatus.SUCCESS, 4, 0, 0, 0),
    }
    assert describe_totals() == (6900, 4000, 1290, 1610)


@pytest.mark.parametrize(
    ("client_class", "skipped"),
    [
        pytest.param(OzonClient, 8, id="ozon"),
        pytest.param(WildberriesClient, 4, id="wb"),
    ],
)
def test_repeated_import_changes_nothing(demo_data, client_class, skipped):
    run = ImportRun.objects.run(client_class(), *DECEMBER)

    assert describe_run(run) == (ImportStatus.SUCCESS, 0, 0, skipped, 0)
    assert (Sale.objects.count(), Expense.objects.count()) == (3, 9)
    assert describe_totals() == (6900, 4000, 1290, 1610)


def test_changed_operation_is_updated(demo_data):
    response = OzonClient().read_saved_response()
    response["result"]["operations"][0]["sale_commission"] = -320

    run = ImportRun.objects.run(OzonClient(response), *DECEMBER)

    assert describe_run(run) == (ImportStatus.SUCCESS, 0, 1, 7, 0)
    assert describe_totals() == (6900, 4000, 1310, 1590)


def test_operations_of_unknown_listing_are_rejected(demo_data):
    response = OzonClient().read_saved_response()
    operations = response["result"]["operations"]
    operations.append(
        {
            **operations[0],
            "operation_id": 900099,
            "posting": {"posting_number": "0118-0099-1"},
            "items": [{"offer_id": "OZ-X-404", "name": "Товар X", "quantity": 1}],
        },
    )

    run = ImportRun.objects.run(OzonClient(response), *DECEMBER)

    assert describe_run(run) == (ImportStatus.INCOMPLETE, 0, 0, 8, 3)
    assert "OZ-X-404" in run.message
    assert Sale.objects.count() == 3  # noqa: PLR2004


def test_posting_of_several_products_is_rejected_alone(demo_data):
    response = OzonClient().read_saved_response()
    operations = response["result"]["operations"]
    operations.append(
        {
            **operations[0],
            "operation_id": 900098,
            "posting": {"posting_number": "0118-0098-1"},
            "items": [
                {"offer_id": "OZ-A-001", "name": "Товар А", "quantity": 1},
                {"offer_id": "OZ-B-001", "name": "Товар Б", "quantity": 1},
            ],
        },
    )

    run = ImportRun.objects.run(OzonClient(response), *DECEMBER)

    assert describe_run(run) == (ImportStatus.INCOMPLETE, 0, 0, 8, 1)
    assert "0118-0098-1" in run.message
    assert describe_totals() == (6900, 4000, 1290, 1610)


def test_unexpected_error_does_not_leave_run_running(demo_data, monkeypatch):
    def fetch_operations(self):
        msg = "saved response is missing"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(OzonClient, "fetch_operations", fetch_operations)

    with pytest.raises(FileNotFoundError):
        ImportRun.objects.run(OzonClient(), *DECEMBER)

    run = ImportRun.objects.latest("pk")
    assert describe_run(run) == (ImportStatus.FAILED, 0, 0, 0, 0)
    assert run.message == "Загрузка прервана ошибкой приложения."


def test_imported_return_reduces_profit(demo_data):
    response = WildberriesClient().read_saved_response()
    response.append(
        {
            **response[0],
            "rrd_id": 700010,
            "supplier_oper_name": "Возврат",
            "sale_dt": "2026-12-08T10:00:00",
        },
    )

    run = ImportRun.objects.run(WildberriesClient(response), *DECEMBER)

    assert describe_run(run) == (ImportStatus.SUCCESS, 1, 0, 4, 0)
    assert describe_totals() == (5400, 3000, 1290, 1110)


@pytest.mark.parametrize(
    ("client_class", "corrupt"),
    [
        pytest.param(
            OzonClient,
            lambda response: response["result"].pop("operations"),
            id="ozon-no-operations",
        ),
        pytest.param(
            OzonClient,
            lambda response: response["result"]["operations"][1].update(
                operation_type="Unknown",
            ),
            id="ozon-unknown-operation",
        ),
        pytest.param(
            WildberriesClient,
            lambda response: response.append({"rrd_id": 1}),
            id="wb-incomplete-row",
        ),
    ],
)
def test_malformed_response_fails_without_changes(demo_data, client_class, corrupt):
    response = client_class().read_saved_response()
    corrupt(response)

    run = ImportRun.objects.run(client_class(response), *DECEMBER)

    assert describe_run(run) == (ImportStatus.FAILED, 0, 0, 0, 0)
    assert run.message == "Ответ площадки не соответствует ожидаемому формату."
    assert (Sale.objects.count(), Expense.objects.count()) == (3, 9)
