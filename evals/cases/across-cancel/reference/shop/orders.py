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

    def mark(self, order_id: str, state: str) -> dict:
        """Move an order on from ``placed``. No other state can change."""
        orders = self.file.read()
        for order in orders:
            if order["id"] == order_id:
                if order["state"] != "placed":
                    raise ShopError(f"{order_id} is {order['state']} already.")
                order["state"] = state
                self.file.write(orders)
                return order
        raise ShopError(f"There is no order {order_id}.")

    def page(self, size: int, after: str | None = None) -> tuple[list[dict], str | None]:
        """The newest orders first, ``size`` at a time. Returns them, and what to pass as ``after`` for more.

        Orders that were placed at the same moment come in the order of their id, the highest first.
        """
        orders = sorted(self.file.read(), key=lambda order: (order["at"], order["id"]), reverse=True)
        if after:
            at, order_id = after.split("|")
            orders = [order for order in orders if (order["at"], order["id"]) < (at, order_id)]
        found = orders[:size]
        last = found[-1] if len(orders) > size else None
        return found, last and f"{last['at']}|{last['id']}"
