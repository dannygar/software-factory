"""Every movement of money. Lines are only ever added."""

from datetime import datetime

from .store import JsonFile


class Ledger:
    def __init__(self, folder):
        self.file = JsonFile(folder / "ledger.json", [])

    def add(self, order: str, cents: int, kind: str, now: datetime) -> None:
        """``cents`` is what the shop gets. A refund is negative."""
        lines = self.file.read()
        lines.append({"order": order, "cents": cents, "kind": kind, "at": now.isoformat()})
        self.file.write(lines)

    def lines(self, order: str | None = None) -> list[dict]:
        return [line for line in self.file.read() if order in (None, line["order"])]
