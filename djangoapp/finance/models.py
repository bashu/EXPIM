from pathlib import Path
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import connection
from django.db import models
from django.db.models import Sum

from catalog.models import Marketplace
from catalog.models import Product
from inventory.models import Sale

if TYPE_CHECKING:
    from datetime import date


class ExpenseCategory(models.TextChoices):
    COMMISSION = "commission", "Комиссия"
    LOGISTICS = "logistics", "Логистика"
    ADVERTISING = "advertising", "Реклама"
    OTHER = "other", "Прочее"


class ExpenseQuerySet(models.QuerySet):
    def group_by_category(self) -> models.QuerySet[dict]:
        """Sum amounts per category, largest first."""
        return (
            self.order_by()
            .values("category")
            .annotate(total=Sum("amount"))
            .order_by("-total")
        )


class ExpenseManager(models.Manager.from_queryset(ExpenseQuerySet)):
    def get_profit_report(self, date_from: date, date_to: date) -> dict:
        """Return revenue, cost, expenses, profit and margin for the period, both dates inclusive.

        The result holds the grand ``total`` and the ``by_product``,
        ``by_marketplace`` and ``by_pair`` breakdowns. Margin is a percentage
        of revenue, or ``None`` when there is no positive revenue.
        """  # noqa: E501
        sql = (
            Path(__file__).parent / "sql" / "profit_by_product_marketplace.sql"
        ).read_text()
        report: dict = {
            "total": None,
            "by_product": [],
            "by_marketplace": [],
            "by_pair": [],
        }

        with connection.cursor() as cursor:
            cursor.execute(sql, {"date_from": date_from, "date_to": date_to})
            columns = [column.name for column in cursor.description]

            for values in cursor.fetchall():
                row = dict(zip(columns, values, strict=True))
                level = row.pop("level")

                if level == "total":
                    report["total"] = row

                else:
                    report[f"by_{level}"].append(row)

        return report


class Expense(models.Model):
    """A marketplace charge for a product: commission, logistics, advertising and so on.

    An expense caused by a sale refers to it and is dated with the sale date,
    so it falls into the same reporting period.
    """

    marketplace = models.ForeignKey(
        Marketplace,
        verbose_name="площадка",
        on_delete=models.PROTECT,
        related_name="expenses",
    )
    product = models.ForeignKey(
        Product,
        verbose_name="товар",
        on_delete=models.PROTECT,
        related_name="expenses",
    )
    sale = models.ForeignKey(
        Sale,
        verbose_name="продажа",
        on_delete=models.PROTECT,
        related_name="expenses",
        null=True,
        blank=True,
    )
    date = models.DateField("дата")
    category = models.CharField("статья", max_length=32, choices=ExpenseCategory)
    amount = models.DecimalField(
        "сумма",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    external_id = models.CharField(
        "идентификатор на площадке",
        max_length=64,
        blank=True,
        default="",
    )

    objects = ExpenseManager()

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "расход"
        verbose_name_plural = "расходы"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gte=0),
                name="finance_expense_amount_not_negative",
            ),
            models.UniqueConstraint(
                fields=["marketplace", "external_id"],
                name="finance_expense_unique_external_id",
                # Operations entered by hand have no identifier and must not collide.
                condition=~models.Q(external_id=""),
            ),
        ]
        indexes = [
            models.Index(fields=["date"], name="finance_expense_date_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.date:%d.%m.%Y}: {self.get_category_display()} {self.amount}"

    def clean(self) -> None:
        if self.sale is None:
            return

        sale = self.sale

        if (sale.product_id, sale.marketplace_id, sale.date) != (
            self.product_id,
            self.marketplace_id,
            self.date,
        ):
            msg = "Расход по продаже должен совпадать с ней по товару, площадке и дате."
            raise ValidationError(msg, code="expense_sale_mismatch")
