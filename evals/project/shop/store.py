"""JSON files in the data folder."""

import json
import os
from pathlib import Path


class JsonFile:
    """One JSON file. Writing replaces it as a whole, so nobody reads half of it."""

    def __init__(self, path, empty):
        self.path, self.empty = Path(path), empty

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return json.loads(json.dumps(self.empty))

    def write(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(value, indent=1), encoding="utf-8")
        os.replace(temp, self.path)
