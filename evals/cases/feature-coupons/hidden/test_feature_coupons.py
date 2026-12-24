import json
from datetime import datetime, timedelta, timezone

import pytest

from shop.cli import main
from shop.errors import ShopError


@pytest.fixture(autouse=True)
def coupons(shop, tmp_path):
    (tmp_path / "coupons.json").write_text(json.dumps({
        "SPRING": {"percent": 10, "until": "2026-03-31"}, "WELCOME5": {"cents": 500}, "Vip": {"percent": 50},
        "OLD": {"cents": 100, "until": "2026-02-28"}, "HUGE": {"cents": 100000}}), encoding="utf-8")


def test_percent(shop, now):
    order = shop.place({"mug": 1, "tea": 1}, now, coupon="SPRING")
    assert order["net"] == 765 + 449 and order["vat"] == 231 and order["total"] == 1445


def test_amount(shop, now):
    order = shop.place({"mug": 2}, now, coupon="WELCOME5")
    assert (order["net"], order["vat"], order["total"]) == (1200, 228, 1428)
    assert shop.ledger.lines(order["id"])[0]["cents"] == 1428


def test_floor(shop, now):
    order = shop.place({"tea": 1}, now, coupon="HUGE")
    assert (order["net"], order["vat"], order["total"]) == (0, 0, 0)


def test_until(shop):
    late = datetime(2026, 3, 31, 23, 59, tzinfo=timezone.utc)
    assert shop.place({"mug": 1}, late, coupon="SPRING")["net"] == 765
    with pytest.raises(ShopError):
        shop.place({"mug": 1}, late + timedelta(minutes=2), coupon="SPRING")


def test_spelling(shop, now):
    assert shop.place({"mug": 1}, now, coupon="  spring ")["net"] == 765
    assert shop.place({"mug": 1}, now, coupon="VIP")["net"] == 425


@pytest.mark.parametrize("code", ["NOPE", "OLD"])
def test_refused(shop, now, code):
    with pytest.raises(ShopError):
        shop.place({"mug": 1}, now, coupon=code)
    assert shop.stock.count("mug") == 10 and shop.orders.file.read() == [] and shop.ledger.lines() == []


def test_kept(shop, now):
    assert shop.place({"mug": 1}, now, coupon="vip")["coupon"] == "Vip"
    assert "coupon" not in shop.place({"mug": 1}, now)
    assert shop.orders.get("A0001")["coupon"] == "Vip"


def test_cli(shop, tmp_path, capsys):
    assert main(["--data", str(tmp_path), "order", "2xmug", "--coupon", "welcome5"]) == 0
    assert capsys.readouterr().out == "A0001: 14.28\n"
    assert main(["--data", str(tmp_path), "order", "2xmug", "--coupon", "nope"]) == 1
