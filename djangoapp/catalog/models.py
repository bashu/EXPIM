from django.db import models


class Marketplace(models.Model):
    """A sales channel such as Ozon or Wildberries."""

    code = models.SlugField("код", max_length=32, unique=True)
    name = models.CharField("название", max_length=100)

    class Meta:
        ordering = ["name"]
        verbose_name = "площадка"
        verbose_name_plural = "площадки"

    def __str__(self) -> str:
        return self.name


class Product(models.Model):
    """A product as the company accounts for it, independent of any marketplace."""

    sku = models.CharField("артикул", max_length=64, unique=True)
    name = models.CharField("название", max_length=255)

    class Meta:
        ordering = ["name"]
        verbose_name = "товар"
        verbose_name_plural = "товары"

    def __str__(self) -> str:
        return self.name


class Listing(models.Model):
    """Links a product to its identifier on a marketplace.

    The same product may carry different identifiers on different marketplaces.
    """

    product = models.ForeignKey(
        Product,
        verbose_name="товар",
        on_delete=models.PROTECT,
        related_name="listings",
    )
    marketplace = models.ForeignKey(
        Marketplace,
        verbose_name="площадка",
        on_delete=models.PROTECT,
        related_name="listings",
    )
    external_id = models.CharField("идентификатор на площадке", max_length=64)

    class Meta:
        ordering = ["marketplace", "external_id"]
        verbose_name = "карточка на площадке"
        verbose_name_plural = "карточки на площадках"
        constraints = [
            models.UniqueConstraint(
                fields=["marketplace", "external_id"],
                name="catalog_listing_unique_external_id",
            ),
        ]

    def __str__(self) -> str:
        return self.external_id
