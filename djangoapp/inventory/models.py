"""Receipts, sales, returns and their FIFO write-offs.

Operations are entered through the ``register`` methods of their managers:
each validates its input before writing, saves the operation and rebuilds
the FIFO write-offs of the product in one transaction.
"""

from decimal import Decimal
from enum import IntEnum
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db import transaction
from django.db.models import DecimalField
from django.db.models import ExpressionWrapper
from django.db.models import F
from django.db.models import OuterRef
from django.db.models import Subquery
from django.db.models import Sum
from django.db.models.functions import Coalesce

from catalog.models import Marketplace
from catalog.models import Product

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import date

MONEY_FIELD = DecimalField(max_digits=14, decimal_places=2)


class StockMovement(IntEnum):
    """Operations that move stock, in the order FIFO applies them within one date."""

    RECEIPT = 0
    SALE = 1
    RETURN = 2


class ReceiptQuerySet(models.QuerySet):
    def filter_in_stock(self, as_of: date) -> ReceiptQuerySet:
        """Return receipts with units left on the date.

        Each receipt is annotated with ``left``, the units still in stock, and
        ``value``, their cost.
        """
        # A subquery rather than a join, so that ``left`` can be summed again by callers.  # noqa: E501
        written_off = (
            FifoAllocation.objects.filter(receipt=OuterRef("pk"), date__lte=as_of)
            .order_by()
            .values("receipt")
            .annotate(total=Sum("quantity"))
            .values("total")
        )

        return (
            self.filter(date__lte=as_of)
            .annotate(left=F("quantity") - Coalesce(Subquery(written_off), 0))
            .annotate(
                value=ExpressionWrapper(
                    F("left") * F("unit_cost"),
                    output_field=MONEY_FIELD,
                ),
            )
            .filter(left__gt=0)
        )

    def group_by_product(self) -> models.QuerySet[dict]:
        """Sum ``left`` and ``value`` of stocked receipts per product, ordered by product name."""  # noqa: E501
        return (
            self.order_by("product__name")
            .values("product", "product__sku", "product__name")
            .annotate(quantity=Sum("left"), value=Sum("value"))
        )

    def get_value(self) -> Decimal:
        """Return the total ``value`` of stocked receipts."""
        return self.aggregate(total=Sum("value"))["total"] or Decimal(0)


class ReceiptManager(models.Manager.from_queryset(ReceiptQuerySet)):
    def register(
        self,
        *,
        product: Product,
        date: date,
        quantity: int,
        unit_cost: Decimal,
    ) -> Receipt:
        """Record a batch of goods and rewrite off the sales of the product by FIFO."""
        receipt = self.model(
            product=product,
            date=date,
            quantity=quantity,
            unit_cost=unit_cost,
        )
        receipt.full_clean()

        with transaction.atomic():
            receipt.save()
            FifoAllocation.objects.rebuild(product)

        return receipt


class SaleManager(models.Manager):
    def register(  # noqa: PLR0913
        self,
        *,
        product: Product,
        marketplace: Marketplace,
        date: date,
        quantity: int,
        unit_price: Decimal,
        allow_shortage: bool = False,
    ) -> Sale:
        """Record a sale and write it off by FIFO.

        A sale entered by hand is rejected when the stock cannot cover it. A sale
        reported by a marketplace has already happened, so with ``allow_shortage``
        it is kept and the uncovered units are recorded as a shortage.
        """
        sale = self.model(
            product=product,
            marketplace=marketplace,
            date=date,
            quantity=quantity,
            unit_price=unit_price,
        )
        sale.full_clean()

        with transaction.atomic():
            Product.objects.select_for_update().get(pk=product.pk)

            if not allow_shortage and quantity > (
                available := self.get_available_quantity(product, date)
            ):
                msg = f"Недостаточно остатка: для продажи на {date:%d.%m.%Y} доступно {available} шт."  # noqa: E501
                raise ValidationError(
                    {"quantity": ValidationError(msg, code="insufficient_stock")},
                )

            sale.save()
            FifoAllocation.objects.rebuild(product)

        return sale

    def get_available_quantity(self, product: Product, on_date: date) -> int:
        """Return how many units a new sale on the date can take without a shortage.

        A sale entered now goes after the existing receipts and sales of its date,
        so it must leave enough stock for every later sale as well, not only for itself.
        The stock follows the FIFO replay: a sale takes only the units in stock,
        the rest is its shortage, and a return brings back only the units its sale took.
        """
        balance = 0
        taken_by_sale: dict[int, int] = {}
        available: int | None = None

        for movement, operation in FifoAllocation.objects.iterate_movements(product):
            is_after_new_sale = operation.date > on_date or (
                operation.date == on_date and movement == StockMovement.RETURN
            )

            if is_after_new_sale and available is None:
                available = balance

            match movement:
                case StockMovement.RECEIPT:
                    balance += operation.quantity

                case StockMovement.SALE:
                    taken_by_sale[operation.pk] = min(balance, operation.quantity)
                    balance -= taken_by_sale[operation.pk]

                case StockMovement.RETURN:
                    returned = min(operation.quantity, taken_by_sale[operation.sale_id])
                    taken_by_sale[operation.sale_id] -= returned
                    balance += returned

            if available is not None:
                available = min(available, balance)

        return balance if available is None else available


class SaleReturnManager(models.Manager):
    def register(self, *, sale: Sale, date: date, quantity: int) -> SaleReturn:
        """Record a return of sold units and put them back into stock at their cost."""
        sale_return = self.model(sale=sale, date=date, quantity=quantity)

        with transaction.atomic():
            # Validate under the lock: the returnable quantity depends on other returns.
            Product.objects.select_for_update().get(pk=sale.product_id)
            sale_return.full_clean()
            sale_return.save()
            FifoAllocation.objects.rebuild(sale.product)

        return sale_return


class FifoAllocationManager(models.Manager):
    def iterate_movements(
        self,
        product: Product,
    ) -> Iterator[tuple[StockMovement, Receipt | Sale | SaleReturn]]:
        """Yield the operations of a product with their kind of movement, in FIFO order.

        Within one date receipts come first, then sales, then returns; operations
        of the same kind follow the order they were entered in.
        """
        keyed = [
            *(
                (receipt.date, StockMovement.RECEIPT, receipt.pk, receipt)
                for receipt in product.receipts.all()
            ),
            *(
                (sale.date, StockMovement.SALE, sale.pk, sale)
                for sale in product.sales.all()
            ),
            *(
                (sale_return.date, StockMovement.RETURN, sale_return.pk, sale_return)
                for sale_return in SaleReturn.objects.filter(sale__product=product)
            ),
        ]
        keyed.sort(key=lambda item: item[:3])

        for _, movement, _, operation in keyed:
            yield movement, operation

    @transaction.atomic
    def rebuild(self, product: Product) -> None:
        """Rebuild FIFO write-offs and shortages for every operation of a product.

        All operations of the product are replayed in order: full replay keeps
        backdated changes simple and exact, with no incremental state to repair.
        """
        # Every change to the operations of a product locks its row first, so two
        # concurrent changes cannot interleave their write-offs.
        Product.objects.select_for_update().get(pk=product.pk)
        self.filter(sale__product=product).delete()

        receipts: list[Receipt] = []
        remaining: dict[int, int] = {}
        # Units each sale took from each receipt and has not had returned yet,
        # in the order they were taken.
        taken_by_sale: dict[int, dict[Receipt, int]] = {}
        sales_by_id: dict[int, Sale] = {}
        allocations: list[FifoAllocation] = []

        for movement, operation in self.iterate_movements(product):
            if movement == StockMovement.RECEIPT:
                receipts.append(operation)
                remaining[operation.pk] = operation.quantity

            elif movement == StockMovement.SALE:
                sales_by_id[operation.pk] = operation
                taken_by_sale[operation.pk] = taken = {}
                left = operation.quantity

                for receipt in receipts:
                    if not left:
                        break

                    if take := min(remaining[receipt.pk], left):
                        remaining[receipt.pk] -= take
                        taken[receipt] = take
                        left -= take
                        allocations.append(
                            self.model(
                                receipt=receipt,
                                sale=operation,
                                date=operation.date,
                                quantity=take,
                                unit_cost=receipt.unit_cost,
                            ),
                        )

                operation.shortage_quantity = left

            else:
                sale = sales_by_id[operation.sale_id]
                taken = taken_by_sale[sale.pk]
                left = operation.quantity

                # The units written off last come back first.
                for receipt in reversed(taken):
                    if not left:
                        break

                    if take := min(taken[receipt], left):
                        taken[receipt] -= take
                        remaining[receipt.pk] += take
                        left -= take
                        allocations.append(
                            self.model(
                                receipt=receipt,
                                sale=sale,
                                sale_return=operation,
                                date=operation.date,
                                quantity=-take,
                                unit_cost=receipt.unit_cost,
                            ),
                        )

                # Units beyond the written-off ones were a shortage and have no cost layer.  # noqa: E501
                sale.shortage_quantity -= min(left, sale.shortage_quantity)

        self.bulk_create(allocations)
        Sale.objects.bulk_update(sales_by_id.values(), ["shortage_quantity"])


class Receipt(models.Model):
    """A batch of goods bought at one price: a FIFO cost layer."""

    product = models.ForeignKey(
        Product,
        verbose_name="товар",
        on_delete=models.PROTECT,
        related_name="receipts",
    )
    date = models.DateField("дата")
    quantity = models.PositiveIntegerField(
        "количество",
        validators=[MinValueValidator(1)],
    )
    unit_cost = models.DecimalField(
        "цена закупки",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    objects = ReceiptManager()

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "поступление"
        verbose_name_plural = "поступления"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="inventory_receipt_quantity_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0),
                name="inventory_receipt_unit_cost_not_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date:%d.%m.%Y}: {self.quantity} × {self.unit_cost}"

    @property
    def total_cost(self) -> Decimal:
        return self.quantity * self.unit_cost


class Sale(models.Model):
    """A sale of a product on a marketplace."""

    product = models.ForeignKey(
        Product,
        verbose_name="товар",
        on_delete=models.PROTECT,
        related_name="sales",
    )
    marketplace = models.ForeignKey(
        Marketplace,
        verbose_name="площадка",
        on_delete=models.PROTECT,
        related_name="sales",
    )
    date = models.DateField("дата")
    quantity = models.PositiveIntegerField(
        "количество",
        validators=[MinValueValidator(1)],
    )
    unit_price = models.DecimalField(
        "цена за единицу",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    shortage_quantity = models.PositiveIntegerField(
        "недостача",
        default=0,
        help_text="Единицы, для которых не нашлось остатка: их себестоимость неизвестна.",  # noqa: E501
    )
    external_id = models.CharField(
        "идентификатор на площадке",
        max_length=64,
        blank=True,
        default="",
    )

    objects = SaleManager()

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "продажа"
        verbose_name_plural = "продажи"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="inventory_sale_quantity_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name="inventory_sale_unit_price_not_negative",
            ),
            models.UniqueConstraint(
                fields=["marketplace", "external_id"],
                name="inventory_sale_unique_external_id",
                # Operations entered by hand have no identifier and must not collide.
                condition=~models.Q(external_id=""),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date:%d.%m.%Y}: {self.quantity} × {self.unit_price}"

    @property
    def revenue(self) -> Decimal:
        return self.quantity * self.unit_price

    @property
    def cost(self) -> Decimal:
        """Return the FIFO cost of the units sold, net of returns."""
        total = self.allocations.aggregate(total=Sum(F("quantity") * F("unit_cost")))[
            "total"
        ]
        return total or Decimal(0)


class SaleReturn(models.Model):
    """Units of a sale returned by the buyer."""

    sale = models.ForeignKey(
        Sale,
        verbose_name="продажа",
        on_delete=models.PROTECT,
        related_name="returns",
    )
    date = models.DateField("дата")
    quantity = models.PositiveIntegerField(
        "количество",
        validators=[MinValueValidator(1)],
    )
    external_id = models.CharField(
        "идентификатор на площадке",
        max_length=64,
        blank=True,
        default="",
    )

    objects = SaleReturnManager()

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "возврат"
        verbose_name_plural = "возвраты"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="inventory_salereturn_quantity_positive",
            ),
            models.UniqueConstraint(
                fields=["sale", "external_id"],
                name="inventory_salereturn_unique_external_id",
                # Operations entered by hand have no identifier and must not collide.
                condition=~models.Q(external_id=""),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date:%d.%m.%Y}: {self.quantity}"

    def clean(self) -> None:
        if self.sale_id is None or self.date is None or self.quantity is None:
            return

        sale = self.sale

        if self.date < sale.date:
            msg = "Дата возврата не может быть раньше даты продажи."
            raise ValidationError(
                {"date": ValidationError(msg, code="return_before_sale")},
            )

        returned = (
            sale.returns.exclude(pk=self.pk).aggregate(total=Sum("quantity"))["total"]
            or 0
        )

        if self.quantity > (returnable := sale.quantity - returned):
            msg = f"По этой продаже можно вернуть не больше {returnable} шт."
            raise ValidationError(
                {"quantity": ValidationError(msg, code="return_exceeds_sale")},
            )


class FifoAllocation(models.Model):
    """Units written off a receipt by a sale, or put back by a return.

    Rows are derived data: they are rebuilt for the whole product whenever its
    operations change. A sale writes off a positive quantity; a return of that
    sale puts units back with a negative quantity. The row date is the date of
    the sale or the return, so stock on any date is a plain sum over rows.
    """

    receipt = models.ForeignKey(
        Receipt,
        verbose_name="поступление",
        on_delete=models.CASCADE,
        related_name="allocations",
    )
    sale = models.ForeignKey(
        Sale,
        verbose_name="продажа",
        on_delete=models.CASCADE,
        related_name="allocations",
    )
    sale_return = models.ForeignKey(
        SaleReturn,
        verbose_name="возврат",
        on_delete=models.CASCADE,
        related_name="allocations",
        null=True,
        blank=True,
    )
    date = models.DateField("дата")
    quantity = models.IntegerField("количество")
    unit_cost = models.DecimalField(
        "себестоимость единицы",
        max_digits=14,
        decimal_places=2,
    )

    objects = FifoAllocationManager()

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "списание FIFO"
        verbose_name_plural = "списания FIFO"
        indexes = [
            models.Index(fields=["date"], name="inventory_allocation_date_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.date:%d.%m.%Y}: {self.quantity} × {self.unit_cost}"

    @property
    def amount(self) -> Decimal:
        return self.quantity * self.unit_cost
