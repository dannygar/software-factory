from shop.money import share, show


def test_half_a_cent_goes_away_from_zero():
    assert [share(cents, 50) for cents in (1, 3, -1, 4)] == [1, 2, -1, 2]


def test_show():
    assert [show(cents) for cents in (5, 1234, -250)] == ["0.05", "12.34", "-2.50"]
