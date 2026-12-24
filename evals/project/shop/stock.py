"""How many of each product are on the shelf."""

from .errors import ShopError
from .store import JsonFile


class Stock:
    def __init__(self, folder):
        self.file = JsonFile(folder / "stock.json", {})

    def count(self, sku: str) -> int:
        return self.file.read().get(sku, 0)

    def put(self, sku: str, count: int) -> None:
        """Add to the shelf."""
        shelf = self.file.read()
        shelf[sku] = shelf.get(sku, 0) + count
        self.file.write(shelf)

    def take(self, wanted: dict[str, int]) -> None:
        """Take products off the shelf: all of them, or none when one runs short."""
        shelf = self.file.read()
        for sku, count in wanted.items():
            if shelf.get(sku, 0) < count:
                raise ShopError(f"Only {shelf.get(sku, 0)} of {sku} left.")
        for sku, count in wanted.items():
            shelf[sku] -= count
        self.file.write(shelf)
