import pytest

from shop.errors import ShopError


def test_an_order_goes_through_every_book(shop, now):
    order = shop.place({"mug": 2, "tea": 1}, now)
    assert order["net"] == 2199 and order["vat"] == 418 and order["total"] == 2617
    assert shop.stock.count("mug") == 8
    assert [line["cents"] for line in shop.ledger.lines(order["id"])] == [2617]
    assert shop.outbox.messages() == [{"kind": "pack", "order": order["id"]}]


def test_nothing_is_taken_when_one_product_runs_short(shop, now):
    with pytest.raises(ShopError, match="Only 3 of tea"):
        shop.place({"mug": 1, "tea": 4}, now)
    assert shop.stock.count("mug") == 10 and shop.orders.file.read() == []


def test_an_unknown_product_is_refused(shop, now):
    with pytest.raises(ShopError, match="no product called cup"):
        shop.place({"cup": 1}, now)
