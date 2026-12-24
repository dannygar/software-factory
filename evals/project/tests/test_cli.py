from shop.cli import main


def test_order_and_report(shop, tmp_path, capsys):
    assert main(["--data", str(tmp_path), "order", "2xmug", "1xtea"]) == 0
    assert capsys.readouterr().out == "A0001: 26.17\n"
    assert main(["--data", str(tmp_path), "order", "mug"]) == 1
    assert "such as 2xmug" in capsys.readouterr().out


def test_a_day_without_orders(shop, tmp_path, capsys):
    assert main(["--data", str(tmp_path), "report", "2026-03-01"]) == 0
    assert capsys.readouterr().out == "0 orders, 0.00\n"
