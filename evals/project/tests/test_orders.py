from datetime import timedelta


def test_pages_go_from_new_to_old(shop, now):
    for hour in range(5):
        shop.place({"mug": 1}, now + timedelta(hours=hour))
    first, after = shop.orders.page(2)
    second, after = shop.orders.page(2, after)
    last, end = shop.orders.page(2, after)
    assert [order["id"] for order in first + second + last] == ["A0005", "A0004", "A0003", "A0002", "A0001"]
    assert end is None
