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

    def cancel(self, order_id: str, now: datetime) -> dict:
        """Take back everything that placing an order did, unless it's on its way."""
        order = self.orders.mark(order_id, "cancelled")
        for line in order["lines"]:
            self.stock.put(line["sku"], line["count"])
        self.ledger.add(order_id, -order["total"], "refund", now)
        if not self.outbox.take_back("pack", order_id):
            self.outbox.send("cancel", order_id)
        return order

    def sent(self, order_id: str) -> dict:
        return self.orders.mark(order_id, "sent")
