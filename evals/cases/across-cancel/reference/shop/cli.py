"""The command line."""

import argparse
from datetime import date, datetime, timezone

from . import report
from .errors import ShopError
from .money import show
from .shop import Shop


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="shop")
    parser.add_argument("--data", required=True, help="the data folder")
    commands = parser.add_subparsers(dest="command", required=True)
    order = commands.add_parser("order", help="place an order")
    order.add_argument("items", nargs="+", help="a count and a product, such as 2xmug")
    listing = commands.add_parser("report", help="what a day brought in")
    listing.add_argument("day", type=date.fromisoformat)
    back = commands.add_parser("cancel", help="cancel an order")
    back.add_argument("id")
    args = parser.parse_args(argv)
    shop = Shop(args.data)
    try:
        return {"order": _order, "report": _report, "cancel": _cancel}[args.command](shop, args)
    except ShopError as error:
        print(f"Error: {error}")
        return 1


def _order(shop, args) -> int:
    wanted = {}
    for item in args.items:
        count, _, sku = item.partition("x")
        if not count.isdigit() or not sku:
            raise ShopError(f"{item} isn't a count and a product, such as 2xmug.")
        wanted[sku] = wanted.get(sku, 0) + int(count)
    order = shop.place(wanted, datetime.now(timezone.utc))
    print(f"{order['id']}: {show(order['total'])}")
    return 0


def _report(shop, args) -> int:
    found = report.day(shop.orders.file.read(), args.day)
    print(f"{found['orders']} orders, {show(found['total'])}")
    return 0


def _cancel(shop, args) -> int:
    order = shop.cancel(args.id, datetime.now(timezone.utc))
    print(f"{order['id']}: {show(order['total'])} back")
    return 0
