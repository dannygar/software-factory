"""What the shop sells, and for how much."""

from .errors import ShopError
from .store import JsonFile


class Catalog:
    """Reads prices.json. The nightly import writes that file, also while this program runs."""

    def __init__(self, folder):
        self.file = JsonFile(folder / "prices.json", {})

    def price(self, sku: str) -> int:
        prices = self.file.read()
        if sku not in prices:
            raise ShopError(f"There is no product called {sku}.")
        return prices[sku]["price"]

    def name(self, sku: str) -> str:
        return self.file.read().get(sku, {}).get("name", "")

    def skus(self) -> list[str]:
        return sorted(self.file.read())
