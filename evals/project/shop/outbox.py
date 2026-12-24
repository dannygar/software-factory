"""Messages for the warehouse. It reads the file, does what they say, and removes them."""

from .store import JsonFile


class Outbox:
    def __init__(self, folder):
        self.file = JsonFile(folder / "outbox.json", [])

    def send(self, kind: str, order: str) -> None:
        messages = self.file.read()
        messages.append({"kind": kind, "order": order})
        self.file.write(messages)

    def messages(self) -> list[dict]:
        return self.file.read()
