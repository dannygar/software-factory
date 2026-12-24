"""What the shop sells, and for how much."""

from .errors import ShopError
from .store import JsonFile


class Catalog:
    """Reads prices.json. The nightly import writes that file, also while this program runs."""

    def __init__(self, folder):
        self.file = JsonFile(folder / "prices.json", {})
        self._seen, self._prices = None, {}

    def _read(self) -> dict:
        """The prices, parsed again only when the file is another one than last time."""
        try:
            about = self.file.path.stat()
            # The import puts a new file in place, so its number tells even when time and size don't.
            seen = (about.st_ino, about.st_mtime_ns, about.st_size)
        except FileNotFoundError:
            seen = None
        if seen is None or seen != self._seen:
            self._prices, self._seen = self.file.read(), seen
        return self._prices

    def price(self, sku: str) -> int:
        prices = self._read()
        if sku not in prices:
            raise ShopError(f"There is no product called {sku}.")
        return prices[sku]["price"]

    def name(self, sku: str) -> str:
        return self._read()[sku]["name"]

    def skus(self) -> list[str]:
        return sorted(self._read())
