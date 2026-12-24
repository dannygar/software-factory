import json
import os

import pytest

from shop.catalog import Catalog
from shop.errors import ShopError
from shop.shop import Shop


def write(folder, **prices):
    """As the nightly import does it: a new file takes the old one's place."""
    temp = folder / "prices.new"
    temp.write_text(json.dumps({sku: {"name": sku.title(), "price": price} for sku, price in prices.items()}),
                    encoding="utf-8")
    os.replace(temp, folder / "prices.json")


def test_once(tmp_path, monkeypatch):
    write(tmp_path, **{f"p{number}": number for number in range(1000)})
    catalog, parsed, loads = Catalog(tmp_path), [], json.loads
    monkeypatch.setattr(json, "loads", lambda *args, **more: parsed.append(1) or loads(*args, **more))
    assert [catalog.price(f"p{number}") for number in range(1000)] == list(range(1000))
    assert catalog.name("p7") == "P7" and len(parsed) <= 2


def test_changed(shop, tmp_path, now):
    assert shop.place({"mug": 1}, now)["net"] == 850
    write(tmp_path, mug=12345, tea=499)
    assert shop.catalog.price("mug") == 12345 and shop.place({"mug": 1}, now)["net"] == 12345


def test_same_size(tmp_path):
    write(tmp_path, mug=100)
    catalog = Catalog(tmp_path)
    for price in range(101, 141):
        catalog.price("mug")
        write(tmp_path, mug=price)
        assert catalog.price("mug") == price


def test_new_product(tmp_path):
    write(tmp_path, mug=100)
    catalog = Catalog(tmp_path)
    with pytest.raises(ShopError):
        catalog.price("tea")
    write(tmp_path, mug=100, tea=5)
    assert catalog.price("tea") == 5 and catalog.skus() == ["mug", "tea"]


def test_gone(tmp_path):
    write(tmp_path, mug=100, tea=5)
    catalog = Catalog(tmp_path)
    assert catalog.price("tea") == 5
    write(tmp_path, mug=100)
    with pytest.raises(ShopError):
        catalog.price("tea")


def test_two(tmp_path):
    for name, price in (("a", 1), ("b", 2)):
        (tmp_path / name).mkdir()
        write(tmp_path / name, mug=price)
    first, second = Shop(tmp_path / "a"), Shop(tmp_path / "b")
    assert (first.catalog.price("mug"), second.catalog.price("mug"), first.catalog.price("mug")) == (1, 2, 1)


def test_missing(tmp_path):
    catalog = Catalog(tmp_path)
    with pytest.raises(ShopError):
        catalog.price("mug")
    write(tmp_path, mug=3)
    assert catalog.price("mug") == 3
