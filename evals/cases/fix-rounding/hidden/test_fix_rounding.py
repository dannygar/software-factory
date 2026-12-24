from shop.invoice import totals


def lines(*prices, count=1):
    return [{"sku": "x", "count": count, "price": price} for price in prices]


def test_net():
    assert totals(lines(55, 55, 55), 10)["net"] == 150
    assert totals(lines(33, 33, 33), 33)["net"] == 66


def test_half():
    assert totals(lines(5), 50)["net"] == 3
    assert totals(lines(1, 1, 1), 50)["net"] == 3


def test_returns():
    assert totals(lines(-55, -55), 10)["net"] == -100
    assert totals(lines(-5), 50)["net"] == -3
    assert totals(lines(-50))["vat"] == -10


def test_vat():
    assert totals(lines(13, 13, 13))["vat"] == 7
    assert totals(lines(150))["vat"] == 29


def test_plain():
    assert totals(lines(850, 499)) == {"net": 1349, "vat": 256, "total": 1605}
