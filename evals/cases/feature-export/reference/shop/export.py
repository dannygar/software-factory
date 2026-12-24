"""Orders for the accountant, as a CSV file."""

import csv
from datetime import datetime, timezone

from .money import show

HEAD = ("order", "date", "sku", "name", "count", "price", "net")


def write_csv(orders, target, first=None, last=None, names=lambda sku: "") -> int:
    """Write a row for each line of the orders between two days. Returns how many."""
    writer, count = csv.writer(target), 0
    writer.writerow(HEAD)
    for order in sorted(orders, key=lambda order: (order["at"], order["id"])):
        day = datetime.fromisoformat(order["at"]).astimezone(timezone.utc).date()
        if first and day < first or last and day > last:
            continue
        for line in order["lines"]:
            name = names(line["sku"])
            # Excel would run a name like this as a formula.
            name = f"'{name}" if name.startswith(("=", "+", "-", "@")) else name
            writer.writerow((order["id"], day, line["sku"], name, line["count"], show(line["price"]),
                             show(line["count"] * line["price"])))
            count += 1
    return count
