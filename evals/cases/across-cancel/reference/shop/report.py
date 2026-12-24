"""What a day brought in."""

from datetime import date, datetime


def day(orders: list[dict], wanted: date) -> dict[str, int]:
    """The orders of one day that still stand, and their total."""
    found = [order for order in orders if order["state"] != "cancelled"
             and datetime.fromisoformat(order["at"]).date() == wanted]
    return {"orders": len(found), "total": sum(order["total"] for order in found)}
