from datetime import timedelta

import pytest

from shop.orders import Orders


@pytest.fixture
def orders(tmp_path):
    return Orders(tmp_path)


def fill(orders, now, *hours):
    for hour in hours:
        orders.add([], {"net": 0, "vat": 0, "total": 0}, now + timedelta(hours=hour))


def walk(orders, size, between=lambda: None):
    found, after = [], None
    for _ in range(50):
        page, after = orders.page(size, after) if after else orders.page(size)
        found += [order["id"] for order in page]
        if after is None:
            return found
        between()
    raise AssertionError("it never ends")


@pytest.mark.parametrize("size", [2, 3, 4])
def test_once(orders, now, size):
    fill(orders, now, 0, 1, 1, 1, 1, 1, 2)
    assert sorted(walk(orders, size)) == [f"A{number:04}" for number in range(1, 8)]


def test_ties(orders, now):
    fill(orders, now, 1, 1, 1, 0, 0)
    assert walk(orders, 2) == ["A0003", "A0002", "A0001", "A0005", "A0004"]


def test_new_order(orders, now):
    fill(orders, now, 0, 0, 0, 0)
    added = []

    def another():
        if not added:
            added.append(fill(orders, now, 5))
    assert walk(orders, 2, another) == ["A0004", "A0003", "A0002", "A0001"]


def test_end(orders, now):
    fill(orders, now, 0, 0, 1, 1)
    page, after = orders.page(2)
    assert orders.page(2, after)[1] is None
    assert orders.page(4)[1] is None and orders.page(3)[1] is not None


def test_single(orders, now):
    fill(orders, now, 3, 3, 3)
    assert walk(orders, 1) == ["A0003", "A0002", "A0001"]
