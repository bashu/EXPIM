from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand

from catalog.models import Listing
from catalog.models import Marketplace
from catalog.models import Product
from integrations.clients import OzonClient
from integrations.clients import WildberriesClient
from integrations.models import ImportRun
from inventory.models import Receipt

# SKU, name, Ozon offer ID, Wildberries article.
PRODUCTS = [
    ("A", "Товар А", "OZ-A-001", "1234567"),
    ("B", "Товар Б", "OZ-B-001", "7654321"),
]
# SKU, date, quantity, unit cost.
RECEIPTS = [
    ("A", date(2026, 12, 1), 1, Decimal(800)),
    ("A", date(2026, 12, 3), 3, Decimal(1000)),
    ("B", date(2026, 12, 4), 5, Decimal(600)),
]
PERIOD = (date(2026, 12, 1), date(2026, 12, 31))


class Command(BaseCommand):
    help = "Load the test assignment data: catalog, receipts and the saved marketplace responses."  # noqa: E501

    def handle(self, *args, **options) -> None:
        ozon, _ = Marketplace.objects.get_or_create(
            code="ozon",
            defaults={"name": "Ozon"},
        )
        wildberries, _ = Marketplace.objects.get_or_create(
            code="wb",
            defaults={"name": "Wildberries"},
        )

        for sku, name, ozon_id, wildberries_id in PRODUCTS:
            product, _ = Product.objects.get_or_create(sku=sku, defaults={"name": name})
            Listing.objects.get_or_create(
                marketplace=ozon,
                external_id=ozon_id,
                defaults={"product": product},
            )
            Listing.objects.get_or_create(
                marketplace=wildberries,
                external_id=wildberries_id,
                defaults={"product": product},
            )

        for sku, receipt_date, quantity, unit_cost in RECEIPTS:
            product = Product.objects.get(sku=sku)

            # Running the command again must not add the same receipts twice.
            if not product.receipts.filter(
                date=receipt_date,
                quantity=quantity,
                unit_cost=unit_cost,
            ).exists():
                Receipt.objects.register(
                    product=product,
                    date=receipt_date,
                    quantity=quantity,
                    unit_cost=unit_cost,
                )

        for client in (OzonClient(), WildberriesClient()):
            run = ImportRun.objects.run(client, *PERIOD)
            self.stdout.write(
                f"{client.marketplace_code}: {run.status}, {run.created_count} created, "  # noqa: E501
                f"{run.updated_count} updated, {run.skipped_count} skipped, {run.rejected_count} rejected",  # noqa: E501
            )
