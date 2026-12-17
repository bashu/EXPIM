"""Loading marketplace operations into sales, returns and expenses."""

import logging
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.db import models
from django.db import transaction

from catalog.models import Marketplace
from catalog.models import Product
from finance.models import Expense
from inventory.models import FifoAllocation
from inventory.models import Sale
from inventory.models import SaleReturn

if TYPE_CHECKING:
    from datetime import date

    from .clients import MarketplaceClient

logger = logging.getLogger(__name__)

# Sales go first so that returns and expenses of the same response can refer to them.
OPERATION_ORDER = {"sale": 0, "return": 1, "expense": 2, "rejected": 3}


class ImportStatus(models.TextChoices):
    RUNNING = "running", "Выполняется"
    SUCCESS = "success", "Успешно"
    INCOMPLETE = "incomplete", "Неполная"
    FAILED = "failed", "Ошибка"


class ImportRunManager(models.Manager):
    def run(
        self,
        client: MarketplaceClient,
        date_from: date,
        date_to: date,
    ) -> ImportRun:
        """Load the marketplace operations dated within the period and log the run.

        An operation is found again by its marketplace identifier: unchanged ones
        are skipped, changed ones are updated, so loading the same data twice
        changes nothing. An operation that cannot be matched or fails validation
        is rejected and makes the run incomplete. A response of unexpected shape
        fails the run as a whole: nothing it brought is kept.
        """
        marketplace = Marketplace.objects.get(code=client.marketplace_code)
        run = self.create(marketplace=marketplace, date_from=date_from, date_to=date_to)

        try:
            with transaction.atomic():
                operations = [
                    operation
                    for operation in client.fetch_operations()
                    if date_from <= operation["date"] <= date_to
                ]
                run.apply_operations(operations)

        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            logger.warning("Import from %s failed: %r", marketplace.code, exc)
            run.fail("Ответ площадки не соответствует ожидаемому формату.")

        except Exception:
            # Any other error is a fault of the application or its environment:
            # the run must not stay "running", and the error goes on to the caller.
            run.fail("Загрузка прервана ошибкой приложения.")
            run.save()
            raise

        else:
            run.status = (
                ImportStatus.INCOMPLETE if run.rejected_count else ImportStatus.SUCCESS
            )
            logger.info(
                "Import from %s: %d created, %d updated, %d skipped, %d rejected",
                marketplace.code,
                run.created_count,
                run.updated_count,
                run.skipped_count,
                run.rejected_count,
            )

        run.save()

        return run


class ImportRun(models.Model):
    """One load of marketplace operations for a period, with its outcome."""

    marketplace = models.ForeignKey(
        Marketplace,
        verbose_name="площадка",
        on_delete=models.PROTECT,
        related_name="import_runs",
    )
    date_from = models.DateField("период с")
    date_to = models.DateField("период по")
    started_at = models.DateTimeField("начало", auto_now_add=True)
    status = models.CharField(
        "результат",
        max_length=16,
        choices=ImportStatus,
        default=ImportStatus.RUNNING,
    )
    created_count = models.PositiveIntegerField("создано", default=0)
    updated_count = models.PositiveIntegerField("обновлено", default=0)
    skipped_count = models.PositiveIntegerField("без изменений", default=0)
    rejected_count = models.PositiveIntegerField("отклонено", default=0)
    message = models.TextField("сообщение", blank=True)

    objects = ImportRunManager()

    class Meta:
        ordering = ["-started_at", "-id"]
        verbose_name = "загрузка"
        verbose_name_plural = "загрузки"

    def __str__(self) -> str:
        return f"{self.date_from:%d.%m.%Y}–{self.date_to:%d.%m.%Y}: {self.get_status_display()}"  # noqa: E501

    def fail(self, message: str) -> None:
        """Mark the run failed: its transaction was rolled back, so nothing it counted was kept."""  # noqa: E501
        self.status = ImportStatus.FAILED
        self.created_count = self.updated_count = self.skipped_count = (
            self.rejected_count
        ) = 0
        self.message = message

    def apply_operations(self, operations: list[dict]) -> None:  # noqa: C901
        """Create or update the sales, returns and expenses the operations describe.

        Counts the outcome on the run and rebuilds FIFO once per affected product.
        """
        marketplace = self.marketplace
        products = {
            listing.external_id: listing.product
            for listing in marketplace.listings.select_related("product")
        }
        affected_products: set[Product] = set()
        problems: list[str] = []

        # An unknown kind fails the sort with KeyError: the response is malformed.
        for operation in sorted(
            operations,
            key=lambda operation: OPERATION_ORDER[operation["kind"]],
        ):
            external_id = operation["external_id"]

            try:
                match operation["kind"]:
                    case "rejected":
                        self.rejected_count += 1
                        problems.append(f"{external_id}: {operation['reason']}")
                        continue

                    case "sale":
                        instance = Sale.objects.filter(
                            marketplace=marketplace,
                            external_id=external_id,
                        ).first()
                        instance = instance or Sale(
                            marketplace=marketplace,
                            external_id=external_id,
                        )
                        values = {
                            "product": self.find_product(
                                products,
                                operation["listing_id"],
                            ),
                            "date": operation["date"],
                            "quantity": operation["quantity"],
                            "unit_price": operation["unit_price"],
                        }

                    case "return":
                        sale = self.find_sale(operation["sale_external_id"])
                        instance = SaleReturn.objects.filter(
                            sale__marketplace=marketplace,
                            external_id=external_id,
                        ).first()
                        instance = instance or SaleReturn(external_id=external_id)
                        values = {
                            "sale": sale,
                            "date": operation["date"],
                            "quantity": operation["quantity"],
                        }

                    case "expense":
                        sale_external_id = operation["sale_external_id"]
                        sale = (
                            self.find_sale(sale_external_id)
                            if sale_external_id
                            else None
                        )
                        instance = Expense.objects.filter(
                            marketplace=marketplace,
                            external_id=external_id,
                        ).first()
                        instance = instance or Expense(
                            marketplace=marketplace,
                            external_id=external_id,
                        )
                        values = {
                            "product": self.find_product(
                                products,
                                operation["listing_id"],
                            ),
                            "sale": sale,
                            # An expense caused by a sale belongs to the period of the sale.  # noqa: E501
                            "date": sale.date if sale else operation["date"],
                            "category": operation["category"],
                            "amount": operation["amount"],
                        }

                if instance.pk and all(
                    getattr(instance, field) == value for field, value in values.items()
                ):
                    self.skipped_count += 1
                    continue

                is_new = not instance.pk
                # A changed sale or return may move to another product: rebuild the old one too.  # noqa: E501
                previous_product = None if is_new else self.get_stock_product(instance)

                for field, value in values.items():
                    setattr(instance, field, value)

                instance.full_clean()
                instance.save()

            except ValidationError as exc:
                self.rejected_count += 1
                problems.append(f"{external_id}: {'; '.join(exc.messages)}")
                continue

            if is_new:
                self.created_count += 1

            else:
                self.updated_count += 1

            affected_products.update(
                {previous_product, self.get_stock_product(instance)} - {None},
            )

        for product in affected_products:
            FifoAllocation.objects.rebuild(product)

        self.message = "\n".join(problems)

    def get_stock_product(
        self,
        instance: Sale | SaleReturn | Expense,
    ) -> Product | None:
        """Return the product whose FIFO write-offs the operation affects, if any."""
        if isinstance(instance, Sale):
            return instance.product

        if isinstance(instance, SaleReturn):
            return instance.sale.product

        return None

    def find_product(self, products: dict[str, Product], listing_id: str) -> Product:
        if (product := products.get(listing_id)) is None:
            msg = f"Неизвестный идентификатор товара на площадке: {listing_id}"
            raise ValidationError(msg, code="unknown_listing")

        return product

    def find_sale(self, external_id: str) -> Sale:
        if (
            sale := Sale.objects.filter(
                marketplace=self.marketplace,
                external_id=external_id,
            ).first()
        ) is None:
            msg = f"Неизвестная продажа на площадке: {external_id}"
            raise ValidationError(msg, code="unknown_sale")

        return sale
