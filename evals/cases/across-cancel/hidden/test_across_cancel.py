import pytest

from shop import report
from shop.cli import main
from shop.errors import ShopError


@pytest.fixture
def order(shop, now):
    shop.place({"tea": 1}, now)
    return shop.place({"mug": 2, "tea": 1}, now)


def test_state(shop, order, now):
    assert shop.cancel(order["id"], now)["state"] == "cancelled"
    assert shop.orders.get(order["id"])["state"] == "cancelled" and shop.orders.get("A0001")["state"] == "placed"
    assert shop.orders.get(order["id"])["lines"] == order["lines"]


def test_stock(shop, order, now):
    shop.cancel(order["id"], now)
    assert (shop.stock.count("mug"), shop.stock.count("tea")) == (10, 2)


def test_money(shop, order, now):
    shop.cancel(order["id"], now)
    last = shop.ledger.lines(order["id"])[-1]
    assert (last["cents"], last["kind"], last["at"]) == (-2617, "refund", now.isoformat())
    assert len(shop.ledger.lines(order["id"])) == 2


def test_unread(shop, order, now):
    shop.cancel(order["id"], now)
    assert shop.outbox.messages() == [{"kind": "pack", "order": "A0001"}]


def test_read(shop, order, now):
    shop.outbox.file.write([])
    shop.cancel(order["id"], now)
    assert shop.outbox.messages() == [{"kind": "cancel", "order": order["id"]}]


def test_sent(shop, order, now):
    shop.sent(order["id"])
    assert shop.orders.get(order["id"])["state"] == "sent"
    with pytest.raises(ShopError):
        shop.cancel(order["id"], now)
    assert shop.stock.count("mug") == 8 and len(shop.ledger.lines(order["id"])) == 1
    shop.cancel("A0001", now)
    with pytest.raises(ShopError):
        shop.sent("A0001")


def test_twice(shop, order, now):
    shop.cancel(order["id"], now)
    with pytest.raises(ShopError):
        shop.cancel(order["id"], now)
    assert shop.stock.count("mug") == 10 and len(shop.ledger.lines(order["id"])) == 2
    with pytest.raises(ShopError):
        shop.cancel("A0099", now)


def test_report(shop, order, now):
    shop.cancel(order["id"], now)
    assert report.day(shop.orders.file.read(), now.date()) == {"orders": 1, "total": 594}


def test_cli(shop, order, tmp_path, capsys):
    assert main(["--data", str(tmp_path), "cancel", order["id"]]) == 0
    assert capsys.readouterr().out == "A0002: 26.17 back\n"
    assert main(["--data", str(tmp_path), "cancel", order["id"]]) == 1
