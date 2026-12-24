import json
from datetime import datetime, timezone

import pytest

from shop.shop import Shop


@pytest.fixture
def now():
    return datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def shop(tmp_path):
    (tmp_path / "prices.json").write_text(json.dumps({
        "mug": {"name": "Mug", "price": 850}, "tea": {"name": "Green tea", "price": 499}}), encoding="utf-8")
    found = Shop(tmp_path)
    found.stock.put("mug", 10)
    found.stock.put("tea", 3)
    return found
