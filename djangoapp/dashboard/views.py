from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db.models import DecimalField
from django.db.models import ExpressionWrapper
from django.db.models import F
from django.db.models import Max
from django.db.models import Min
from django.db.models import OuterRef
from django.db.models import Subquery
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.generic import FormView
from django.views.generic import ListView
from django.views.generic import TemplateView

from finance.models import Expense
from finance.models import ExpenseCategory
from integrations.models import ImportRun
from inventory.models import FifoAllocation
from inventory.models import Receipt
from inventory.models import Sale
from inventory.models import SaleReturn

from .forms import PeriodForm
from .forms import ReceiptForm
from .forms import SaleForm
from .forms import ScopeForm

if TYPE_CHECKING:
    from datetime import date

    from django.http import HttpResponse

MONEY = DecimalField(max_digits=14, decimal_places=2)


class PeriodMixin:
    """Reads the reporting period from the query string.

    Without a period, or with an invalid one, the period spans all receipts,
    sales, returns and expenses, and the form shows what was wrong.
    """

    @cached_property
    def period_form(self) -> PeriodForm:
        return PeriodForm(self.request.GET if "date_from" in self.request.GET else None)

    @cached_property
    def period(self) -> tuple[date, date]:
        if self.period_form.is_valid():
            return self.period_form.cleaned_data[
                "date_from"
            ], self.period_form.cleaned_data["date_to"]

        bounds = [
            queryset.aggregate(first=Min("date"), last=Max("date"))
            for queryset in (
                Receipt.objects,
                Sale.objects,
                SaleReturn.objects,
                Expense.objects,
            )
        ]
        firsts = [bound["first"] for bound in bounds if bound["first"]]
        lasts = [bound["last"] for bound in bounds if bound["last"]]
        today = timezone.localdate()

        return min(firsts, default=today), max(lasts, default=today)

    def get_context_data(self, **kwargs) -> dict:
        date_from, date_to = self.period
        period_query = urlencode(
            {"date_from": date_from.isoformat(), "date_to": date_to.isoformat()},
        )

        if not self.period_form.is_bound:
            self.period_form.initial = {"date_from": date_from, "date_to": date_to}

        return super().get_context_data(
            period_form=self.period_form,
            date_from=date_from,
            date_to=date_to,
            period_query=period_query,
            **kwargs,
        )


class SummaryView(PeriodMixin, TemplateView):
    template_name = "dashboard/summary.html"

    def get_context_data(self, **kwargs) -> dict:
        date_from, date_to = self.period
        report = Expense.objects.get_profit_report(date_from, date_to)
        # Bars share one scale for profit and loss, so a loss is not hidden as an empty bar.  # noqa: E501
        scale = max(
            (abs(row["profit"]) for row in report["by_product"]),
            default=Decimal(0),
        )

        for row in report["by_product"]:
            row["bar"] = round(100 * abs(row["profit"]) / scale) if scale else 0

        total_expenses = report["total"]["expenses"]
        expense_categories = [
            {
                "label": ExpenseCategory(row["category"]).label,
                "total": row["total"],
                "bar": round(100 * row["total"] / total_expenses)
                if total_expenses
                else 0,
            }
            for row in Expense.objects.filter(
                date__range=self.period,
            ).group_by_category()
        ]

        return super().get_context_data(
            report=report,
            stock_value=Receipt.objects.filter_in_stock(date_to).get_value(),
            expense_categories=expense_categories,
            **kwargs,
        )


class DetailsView(PeriodMixin, TemplateView):
    """The operations a figure of the summary is made of."""

    template_name = "dashboard/details.html"

    def get_context_data(self, **kwargs) -> dict:
        scope_form = ScopeForm(self.request.GET)
        scope = {}

        if scope_form.is_valid():
            scope = {
                field: value
                for field, value in scope_form.cleaned_data.items()
                if value
            }

        sale_scope = {f"sale__{field}": value for field, value in scope.items()}
        period = {"date__range": self.period}

        sales = Sale.objects.filter(**period, **scope).select_related(
            "product",
            "marketplace",
        )
        returns = SaleReturn.objects.filter(**period, **sale_scope).select_related(
            "sale__product",
            "sale__marketplace",
        )
        allocations = FifoAllocation.objects.filter(
            **period,
            **sale_scope,
        ).select_related(
            "receipt",
            "sale__product",
            "sale__marketplace",
            "sale_return",
        )
        expenses = Expense.objects.filter(**period, **scope).select_related(
            "product",
            "marketplace",
            "sale",
        )

        sales_total = sales.aggregate(total=Sum(F("quantity") * F("unit_price")))[
            "total"
        ] or Decimal(0)
        returns_total = returns.aggregate(
            total=Sum(F("quantity") * F("sale__unit_price")),
        )["total"] or Decimal(0)
        cost = allocations.aggregate(total=Sum(F("quantity") * F("unit_cost")))[
            "total"
        ] or Decimal(0)
        expenses_total = expenses.aggregate(total=Sum("amount"))["total"] or Decimal(0)
        revenue = sales_total - returns_total

        return super().get_context_data(
            scope=scope,
            sales=sales,
            returns=returns,
            allocations=allocations,
            expenses=expenses,
            sales_total=sales_total,
            returns_total=returns_total,
            revenue=revenue,
            cost=cost,
            expenses_total=expenses_total,
            profit=revenue - cost - expenses_total,
            **kwargs,
        )


class SaleListView(PeriodMixin, ListView):
    template_name = "dashboard/sale_list.html"

    def get_queryset(self):
        cost = (
            FifoAllocation.objects.filter(sale=OuterRef("pk"))
            .order_by()
            .values("sale")
            .annotate(total=Sum(F("quantity") * F("unit_cost")))
            .values("total")
        )
        returned = (
            SaleReturn.objects.filter(sale=OuterRef("pk"))
            .order_by()
            .values("sale")
            .annotate(total=Sum("quantity"))
            .values("total")
        )
        expenses = (
            Expense.objects.filter(sale=OuterRef("pk"))
            .order_by()
            .values("sale")
            .annotate(total=Sum("amount"))
            .values("total")
        )

        return (
            Sale.objects.filter(date__range=self.period)
            .select_related("product", "marketplace")
            .annotate(
                returned=Coalesce(Subquery(returned), 0),
                net_revenue=ExpressionWrapper(
                    (F("quantity") - F("returned")) * F("unit_price"),
                    output_field=MONEY,
                ),
                cost_total=Coalesce(Subquery(cost), Decimal(0), output_field=MONEY),
                expenses_total=Coalesce(
                    Subquery(expenses),
                    Decimal(0),
                    output_field=MONEY,
                ),
                profit=ExpressionWrapper(
                    F("net_revenue") - F("cost_total") - F("expenses_total"),
                    output_field=MONEY,
                ),
            )
        )


class ReceiptListView(PeriodMixin, ListView):
    template_name = "dashboard/receipt_list.html"

    def get_queryset(self):
        return Receipt.objects.filter(date__range=self.period).select_related("product")


class StockView(PeriodMixin, TemplateView):
    template_name = "dashboard/stock.html"

    def get_context_data(self, **kwargs) -> dict:
        receipts = Receipt.objects.filter_in_stock(self.period[1])

        return super().get_context_data(
            products=receipts.group_by_product(),
            layers=receipts.select_related("product").order_by(
                "product__name",
                "date",
                "id",
            ),
            stock_value=receipts.get_value(),
            **kwargs,
        )


class ExpenseListView(PeriodMixin, ListView):
    template_name = "dashboard/expense_list.html"

    def get_queryset(self):
        return Expense.objects.filter(date__range=self.period).select_related(
            "product",
            "marketplace",
            "sale",
        )


class ImportRunListView(ListView):
    template_name = "dashboard/importrun_list.html"
    queryset = ImportRun.objects.select_related("marketplace")[:100]


class OperationCreateView(FormView):
    """Enters an operation through its form; errors of the manager show next to the fields.

    After saving, the list opens with the new operation marked.
    """  # noqa: E501

    template_name = "dashboard/operation_form.html"
    title = ""

    def form_valid(self, form) -> HttpResponse:
        try:
            self.object = form.save()

        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)

        return super().form_valid(form)

    def get_success_url(self) -> str:
        return f"{self.success_url}?{urlencode({'added': self.object.pk})}"

    def get_context_data(self, **kwargs) -> dict:
        return super().get_context_data(title=self.title, **kwargs)


class ReceiptCreateView(OperationCreateView):
    form_class = ReceiptForm
    success_url = reverse_lazy("dashboard:receipt_list")
    title = "Новое поступление"


class SaleCreateView(OperationCreateView):
    form_class = SaleForm
    success_url = reverse_lazy("dashboard:sale_list")
    title = "Новая продажа"
