"""Orders, from the moment they are placed."""

from datetime import datetime

from .errors import ShopError
from .store import JsonFile


class Orders:
    def __init__(self, folder):
        self.file = JsonFile(folder / "orders.json", [])

    def add(self, lines: list[dict], sums: dict[str, int], now: datetime) -> dict:
        orders = self.file.read()
        order = {"id": f"A{len(orders) + 1:04}", "at": now.isoformat(), "state": "placed", "lines": lines, **sums}
        orders.append(order)
        self.file.write(orders)
        return order

    def get(self, order_id: str) -> dict:
        for order in self.file.read():
            if order["id"] == order_id:
                return order
        raise ShopError(f"There is no order {order_id}.")

    def page(self, size: int, after: str | None = None) -> tuple[list[dict], str | None]:
        """The newest orders first, ``size`` at a time. Returns them, and what to pass as ``after`` for more."""
        orders = sorted(self.file.read(), key=lambda order: order["at"], reverse=True)
        if after:
            orders = [order for order in orders if order["at"] < after]
        found = orders[:size]
        return found, found[-1]["at"] if len(found) == size else None
