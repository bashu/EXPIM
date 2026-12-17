from django import forms
from django.core.exceptions import ValidationError

from catalog.models import Marketplace
from catalog.models import Product
from inventory.models import Receipt
from inventory.models import Sale

# Shown as dd/mm/yyyy by the date picker of the page; the form itself exchanges ISO dates.  # noqa: E501
DATE_INPUT = forms.DateInput(attrs={"data-datepicker": ""}, format="%Y-%m-%d")


class PeriodForm(forms.Form):
    date_from = forms.DateField(label="С", widget=DATE_INPUT)
    date_to = forms.DateField(label="По", widget=DATE_INPUT)

    def clean(self) -> dict:
        cleaned_data = super().clean()
        date_from = cleaned_data.get("date_from")
        date_to = cleaned_data.get("date_to")

        if date_from and date_to and date_from > date_to:
            msg = "Начало периода позже его конца."
            raise ValidationError(msg, code="inverted_period")

        return cleaned_data


class ScopeForm(forms.Form):
    """Narrows the details of a figure down to a product and a marketplace."""

    product = forms.ModelChoiceField(Product.objects.all(), required=False)
    marketplace = forms.ModelChoiceField(Marketplace.objects.all(), required=False)


class ReceiptForm(forms.ModelForm):
    class Meta:
        model = Receipt
        fields = ["product", "date", "quantity", "unit_cost"]
        widgets = {"date": DATE_INPUT}

    def save(self, commit: bool = True) -> Receipt:  # noqa: FBT001, FBT002
        return Receipt.objects.register(**self.cleaned_data)


class SaleForm(forms.ModelForm):
    class Meta:
        model = Sale
        fields = ["product", "marketplace", "date", "quantity", "unit_price"]
        widgets = {"date": DATE_INPUT}

    def save(self, commit: bool = True) -> Sale:  # noqa: FBT001, FBT002
        return Sale.objects.register(**self.cleaned_data)
