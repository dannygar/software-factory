"""Messages for the warehouse. It reads the file, does what they say, and removes them."""

from .store import JsonFile


class Outbox:
    def __init__(self, folder):
        self.file = JsonFile(folder / "outbox.json", [])

    def send(self, kind: str, order: str) -> None:
        messages = self.file.read()
        messages.append({"kind": kind, "order": order})
        self.file.write(messages)

    def take_back(self, kind: str, order: str) -> bool:
        """Remove a message that nobody has read yet. Returns whether it was still there."""
        messages = self.file.read()
        left = [message for message in messages if message != {"kind": kind, "order": order}]
        self.file.write(left)
        return len(left) < len(messages)

    def messages(self) -> list[dict]:
        return self.file.read()
