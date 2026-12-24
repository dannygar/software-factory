"""Talks to a running dashboard from the command line, and starts one in the background."""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import time

from .core import FactoryError
from .project import Project
from .server import HOST

NOT_RUNNING = "The factory isn't running."


class Client:
    def __init__(self, port: int, token: str):
        self.port, self.token = port, token
        self.address = f"http://localhost:{port}/"

    def state(self) -> dict:
        return self._ask("GET", "/api/state")

    def report(self, report_id: str) -> dict:
        return self._ask("GET", f"/api/report?id={report_id}")

    def act(self, action: str, **data):
        return self._ask("POST", f"/api/{action}", data).get("result")

    def _ask(self, method: str, path: str, data: dict | None = None) -> dict:
        headers = {"X-Factory-Token": self.token, "Content-Type": "application/json"}
        # Adding work waits for GitHub, and sometimes for the queue's own poll first.
        status, text = request(self.port, method, path, None if data is None else json.dumps(data), headers, 180)
        reply = json.loads(text)
        if status != 200:
            raise FactoryError(reply["error"])
        return reply


def request(port: int, method: str, path: str, body=None, headers=None, timeout: float = 5) -> tuple[int, str]:
    connection = http.client.HTTPConnection(HOST, port, timeout=timeout)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    except TimeoutError:
        raise FactoryError("The factory didn't answer in time. Check the dashboard before you try again.") from None
    finally:
        connection.close()


def find(port: int) -> Client | None:
    """The factory on this port, or None when nothing listens there."""
    try:
        _, page = request(port, "GET", "/")
    except ConnectionRefusedError:
        return None
    except (OSError, http.client.HTTPException) as error:
        raise FactoryError(f"Port {port} answers, but not as the factory: {error}") from error
    token = re.search(r'name="factory-token" content="([^"]+)"', page)
    if not token:
        raise FactoryError(f"Another program is using port {port}. Set `port` in factory/config.json.")
    return Client(port, token.group(1))


def connect(project: Project) -> Client | None:
    """This project's running factory, or None."""
    client = find(project.config["port"])
    if client:
        other = client.state()["repo"]
        if other != project.config["repo"]:
            raise FactoryError(f"Port {client.port} belongs to the factory for {other}. "
                               "Set `port` in factory/config.json.")
    return client


def start(project: Project, *options: str) -> Client:
    """Start the dashboard so that it outlives the terminal or chat that asked for it. It opens the browser itself."""
    port, log = project.config["port"], project.state / "server.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    # -P keeps the project's own modules, such as a secrets.py, from replacing the ones we import.
    args = [sys.executable, "-P", "-u", "-m", "software_factory", "serve", *options]
    with open(log, "w", encoding="utf-8") as out:
        def launch(flags: int = 0) -> subprocess.Popen:
            return subprocess.Popen(args, cwd=project.root, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, creationflags=flags, start_new_session=os.name != "nt")
        if os.name == "nt":
            alone = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                child = launch(alone | subprocess.CREATE_BREAKAWAY_FROM_JOB)
            except PermissionError:  # the terminal's own job doesn't let children leave it
                child = launch(alone)
        else:
            child = launch()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and child.poll() is None:
        client = find(port)
        if client:
            return client
        time.sleep(0.3)
    said = log.read_text(encoding="utf-8", errors="replace").strip()[-800:]
    raise FactoryError(f"The factory didn't start. {said or f'See {log}.'}")
