# For agents

- Money is whole cents, as an `int`. Never use floats for it. Round half a cent away from zero, with `money.share`.
- Times are timezone-aware `datetime`s in UTC. Functions that need the time take `now` as an argument.
- Each module in `shop/` owns one file in the data folder. Only that module reads or writes it, through `store.JsonFile`.
- Errors that a user should read are `shop.errors.ShopError`.
- Tests are in `tests/`, one file for each module, and use pytest. No new packages.
