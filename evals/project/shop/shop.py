"""Everything together: the steps that an order takes."""

from datetime import datetime
from pathlib import Path

from . import invoice
from .catalog import Catalog
from .errors import ShopError
from .ledger import Ledger
from .orders import Orders
from .outbox import Outbox
from .stock import Stock


class Shop:
    def __init__(self, folder):
        folder = Path(folder)
        self.catalog, self.stock, self.orders = Catalog(folder), Stock(folder), Orders(folder)
        self.ledger, self.outbox = Ledger(folder), Outbox(folder)

    def place(self, wanted: dict[str, int], now: datetime, discount: int = 0) -> dict:
        """Take an order: from the shelf, into the books, and to the warehouse."""
        if not wanted or any(count < 1 for count in wanted.values()):
            raise ShopError("Say what to order, and at least one of each.")
        lines = [{"sku": sku, "count": count, "price": self.catalog.price(sku)} for sku, count in wanted.items()]
        self.stock.take(wanted)
        order = self.orders.add(lines, invoice.totals(lines, discount), now)
        self.ledger.add(order["id"], order["total"], "payment", now)
        self.outbox.send("pack", order["id"])
        return order
