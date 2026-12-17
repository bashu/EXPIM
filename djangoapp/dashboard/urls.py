from django.urls import include
from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.SummaryView.as_view(), name="summary"),
    path("details/", views.DetailsView.as_view(), name="details"),
    path(
        "sales/",
        include(
            [
                path("", views.SaleListView.as_view(), name="sale_list"),
                path("add/", views.SaleCreateView.as_view(), name="sale_add"),
            ],
        ),
    ),
    path(
        "receipts/",
        include(
            [
                path("", views.ReceiptListView.as_view(), name="receipt_list"),
                path("add/", views.ReceiptCreateView.as_view(), name="receipt_add"),
            ],
        ),
    ),
    path("stock/", views.StockView.as_view(), name="stock"),
    path("expenses/", views.ExpenseListView.as_view(), name="expense_list"),
    path("imports/", views.ImportRunListView.as_view(), name="import_list"),
]
