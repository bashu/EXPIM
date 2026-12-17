from dataclasses import dataclass
from io import StringIO

from django.core.management import call_command

import pytest

from catalog.models import Marketplace
from catalog.models import Product
from inventory.models import Sale


@dataclass(frozen=True)
class DemoData:
    """Products, marketplaces and sales from the test assignment."""

    ozon: Marketplace
    wildberries: Marketplace
    product_a: Product
    product_b: Product
    ozon_sale_a: Sale
    wildberries_sale_a: Sale
    ozon_sale_b: Sale


@pytest.fixture
def demo_data(db) -> DemoData:
    call_command("load_demo", stdout=StringIO())

    return DemoData(
        ozon=Marketplace.objects.get(code="ozon"),
        wildberries=Marketplace.objects.get(code="wb"),
        product_a=Product.objects.get(sku="A"),
        product_b=Product.objects.get(sku="B"),
        ozon_sale_a=Sale.objects.get(external_id="0118-0001-1"),
        wildberries_sale_a=Sale.objects.get(external_id="wb-5f2c9a1e"),
        ozon_sale_b=Sale.objects.get(external_id="0118-0002-1"),
    )
