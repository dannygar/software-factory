# Shop

The back office of a small shop: prices, stock, orders, payments and reports. Plain Python, no packages.

```
python -m shop --data DIR order 2xmug 1xtea
python -m shop --data DIR report 2026-03-01
```

Everything is kept as JSON files in one data folder. Several programs use that folder at the same time: this one, the
nightly import that rewrites `prices.json`, and the warehouse, which reads `outbox.json`.

Run the tests with `python -m pytest -q`.
