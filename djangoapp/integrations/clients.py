"""Marketplace API clients.

The prototype does not call the real APIs: each client reads a saved response
from ``responses/`` shaped after the real one, unless it is given a response,
and turns it into operations for ``ImportRun.objects.run``. Every operation is
a dict with ``kind`` ("sale", "return" or "expense"), ``external_id`` and
``date``, plus:

- sale: ``listing_id``, ``quantity``, ``unit_price``;
- return: ``sale_external_id``, ``quantity``;
- expense: ``listing_id``, ``sale_external_id`` (or ``None``), ``category``, ``amount``.

A response of unexpected shape raises ``KeyError``, ``TypeError``,
``ValueError`` or ``ArithmeticError``.
"""

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from finance.models import ExpenseCategory

RESPONSES_DIR = Path(__file__).parent / "responses"
CENT = Decimal("0.01")


class MarketplaceClient:
    marketplace_code: str

    def __init__(self, response: dict | list | None = None) -> None:
        self.response = response

    def fetch_operations(self) -> list[dict]:
        """Return the operations of the response, reading the saved one if none was given."""  # noqa: E501
        response = (
            self.response if self.response is not None else self.read_saved_response()
        )

        return self.parse_operations(response)

    def read_saved_response(self) -> dict | list:
        return json.loads((RESPONSES_DIR / f"{self.marketplace_code}.json").read_text())

    def parse_operations(self, response: dict | list) -> list[dict]:
        raise NotImplementedError


class OzonClient(MarketplaceClient):
    """Finance transactions, shaped after Ozon Seller API ``/v3/finance/transaction/list``."""  # noqa: E501

    marketplace_code = "ozon"

    def parse_operations(self, response: dict) -> list[dict]:
        operations = []

        for transaction in response["result"]["operations"]:
            operation_id = f"{transaction['operation_id']}"
            operation_date = datetime.fromisoformat(
                transaction["operation_date"],
            ).date()
            posting_number = transaction["posting"]["posting_number"]

            # Amounts of a transaction are not split by product, so a posting of several
            # products cannot be costed per product: it is rejected on its own.
            if len(transaction["items"]) != 1:
                operations.append(
                    {
                        "kind": "rejected",
                        "external_id": operation_id,
                        "date": operation_date,
                        "reason": f"Отправление {posting_number} с несколькими товарами не поддерживается.",  # noqa: E501
                    },
                )
                continue

            [item] = transaction["items"]
            listing_id = item["offer_id"]

            match transaction["operation_type"]:
                case "OperationAgentDeliveredToCustomer":
                    quantity = int(item["quantity"])
                    revenue = Decimal(f"{transaction['accruals_for_sale']}")
                    operations.append(
                        {
                            "kind": "sale",
                            "external_id": posting_number,
                            "date": operation_date,
                            "listing_id": listing_id,
                            "quantity": quantity,
                            "unit_price": (revenue / quantity).quantize(CENT),
                        },
                    )
                    operations.append(
                        {
                            "kind": "expense",
                            "external_id": f"{operation_id}:commission",
                            "date": operation_date,
                            "listing_id": listing_id,
                            "sale_external_id": posting_number,
                            "category": ExpenseCategory.COMMISSION,
                            "amount": -Decimal(f"{transaction['sale_commission']}"),
                        },
                    )

                    for service in transaction["services"]:
                        name = service["name"]
                        operations.append(
                            {
                                "kind": "expense",
                                "external_id": f"{operation_id}:{name}",
                                "date": operation_date,
                                "listing_id": listing_id,
                                "sale_external_id": posting_number,
                                "category": ExpenseCategory.LOGISTICS
                                if "Logistic" in name
                                else ExpenseCategory.OTHER,
                                "amount": -Decimal(f"{service['price']}"),
                            },
                        )

                case "ClientReturnAgentOperation":
                    operations.append(
                        {
                            "kind": "return",
                            "external_id": operation_id,
                            "date": operation_date,
                            "sale_external_id": posting_number,
                            "quantity": int(item["quantity"]),
                        },
                    )

                case "OperationMarketplaceMarketingActionCost":
                    operations.append(
                        {
                            "kind": "expense",
                            "external_id": operation_id,
                            "date": operation_date,
                            "listing_id": listing_id,
                            "sale_external_id": posting_number,
                            "category": ExpenseCategory.ADVERTISING,
                            "amount": -Decimal(f"{transaction['amount']}"),
                        },
                    )

                case operation_type:
                    msg = f"Unknown Ozon operation type: {operation_type}"
                    raise ValueError(msg)

        return operations


class WildberriesClient(MarketplaceClient):
    """Sales report rows, shaped after Wildberries ``/api/v5/supplier/reportDetailByPeriod``."""  # noqa: E501

    marketplace_code = "wb"

    def parse_operations(self, response: list) -> list[dict]:
        operations = []

        for row in response:
            row_id = f"{row['rrd_id']}"
            row_date = datetime.fromisoformat(row["sale_dt"]).date()
            listing_id = f"{row['nm_id']}"
            sale_id = row["srid"]

            match row["supplier_oper_name"]:
                case "Продажа":
                    operations.append(
                        {
                            "kind": "sale",
                            "external_id": sale_id,
                            "date": row_date,
                            "listing_id": listing_id,
                            "quantity": int(row["quantity"]),
                            "unit_price": Decimal(
                                f"{row['retail_price_withdisc_rub']}",
                            ),
                        },
                    )
                    operations.append(
                        {
                            "kind": "expense",
                            "external_id": f"{row_id}:commission",
                            "date": row_date,
                            "listing_id": listing_id,
                            "sale_external_id": sale_id,
                            "category": ExpenseCategory.COMMISSION,
                            "amount": Decimal(f"{row['ppvz_sales_commission']}"),
                        },
                    )

                case "Возврат":
                    operations.append(
                        {
                            "kind": "return",
                            "external_id": row_id,
                            "date": row_date,
                            "sale_external_id": sale_id,
                            "quantity": int(row["quantity"]),
                        },
                    )

                case "Логистика":
                    operations.append(
                        {
                            "kind": "expense",
                            "external_id": row_id,
                            "date": row_date,
                            "listing_id": listing_id,
                            "sale_external_id": sale_id,
                            "category": ExpenseCategory.LOGISTICS,
                            "amount": Decimal(f"{row['delivery_rub']}"),
                        },
                    )

                case "Удержание":
                    operations.append(
                        {
                            "kind": "expense",
                            "external_id": row_id,
                            "date": row_date,
                            "listing_id": listing_id,
                            "sale_external_id": sale_id,
                            "category": ExpenseCategory.ADVERTISING,
                            "amount": Decimal(f"{row['deduction']}"),
                        },
                    )

                case operation_name:
                    msg = f"Unknown Wildberries operation: {operation_name}"
                    raise ValueError(msg)

        return operations
