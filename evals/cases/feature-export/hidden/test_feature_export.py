import csv
import io
import json
from datetime import date, datetime, timezone

from shop.cli import main
from shop.export import write_csv

HEAD = ["order", "date", "sku", "name", "count", "price", "net"]


def order(number, at, *lines):
    return {"id": f"A{number:04}", "at": at, "state": "placed", "net": 1, "vat": 0, "total": 1,
            "lines": [{"sku": sku, "count": count, "price": price} for sku, count, price in lines]}


ORDERS = [order(2, "2026-03-02T23:59:00+00:00", ("tea", 1, 499)),
          order(1, "2026-03-01T00:00:00+00:00", ("mug", 2, 850), ("tea", 3, 5)),
          order(3, "2026-03-04T08:00:00+00:00", ("mug", 1, 850))]


def rows(orders, names=lambda sku: sku.title(), **days):
    target = io.StringIO(newline="")
    write_csv(orders, target, names=names, **days)
    found = list(csv.reader(io.StringIO(target.getvalue(), newline="")))
    assert found[0] == HEAD
    return found[1:]


def test_rows():
    assert rows(ORDERS) == [
        ["A0001", "2026-03-01", "mug", "Mug", "2", "8.50", "17.00"],
        ["A0001", "2026-03-01", "tea", "Tea", "3", "0.05", "0.15"],
        ["A0002", "2026-03-02", "tea", "Tea", "1", "4.99", "4.99"],
        ["A0003", "2026-03-04", "mug", "Mug", "1", "8.50", "8.50"]]


def test_days():
    assert [row[0] for row in rows(ORDERS, first=date(2026, 3, 2), last=date(2026, 3, 4))] == ["A0002", "A0003"]
    assert [row[0] for row in rows(ORDERS, last=date(2026, 3, 2))] == ["A0001", "A0001", "A0002"]


def test_names():
    assert rows(ORDERS[:1], names=lambda sku: 'Tee "Grün", 5\u202fg')[0][3] == 'Tee "Grün", 5\u202fg'


def test_formula():
    for name in ("=1+1", "+1", "-1", "@x"):
        assert rows(ORDERS[:1], names=lambda sku: name)[0][3] == f"'{name}"
    assert rows(ORDERS[:1], names=lambda sku: "A=B")[0][3] == "A=B"


def test_gone(shop, tmp_path, now):
    shop.place({"mug": 1}, now)
    (tmp_path / "prices.json").write_text("{}", encoding="utf-8")
    assert main(["--data", str(tmp_path), "export", str(tmp_path / "out.csv")]) == 0
    assert ",mug,,1," in (tmp_path / "out.csv").read_text(encoding="utf-8-sig")


def test_empty():
    assert rows([]) == [] and rows(ORDERS, first=date(2027, 1, 1)) == []


def test_cli(shop, tmp_path, capsys):
    prices = json.loads((tmp_path / "prices.json").read_text(encoding="utf-8"))
    prices["mug"]["name"] = "Größe L"
    (tmp_path / "prices.json").write_text(json.dumps(prices), encoding="utf-8")
    shop.place({"mug": 1, "tea": 1}, datetime(2026, 3, 1, 9, tzinfo=timezone.utc))
    shop.place({"mug": 1}, datetime(2026, 3, 2, 9, tzinfo=timezone.utc))
    target = tmp_path / "out.csv"
    assert main(["--data", str(tmp_path), "export", str(target), "--last", "2026-03-01"]) == 0
    assert capsys.readouterr().out.strip() == "2 rows"
    data = target.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf") and data.count(b"\xef\xbb\xbf") == 1
    assert "Größe L" in data.decode("utf-8-sig") and b"\r\r\n" not in data
