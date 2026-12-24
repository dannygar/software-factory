"""The dashboard's local web server. Loopback only, and every change needs this page's token."""

from __future__ import annotations

import html
import json
import os
import secrets
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import stats
from .core import FactoryError
from .project import PACKAGE

HOST = "127.0.0.1"
MAX_BODY = 200_000

# action name -> (engine method, {argument: type})
ACTIONS = {
    "start": ("start_queue", {}),
    "pause": ("pause_queue", {}),
    "refresh": ("poke", {}),
    "run-issue": ("run_issue", {"number": int, "deploy": str}),
    "run-anyway": ("run_anyway", {"number": int, "deploy": str}),
    "build-anyway": ("build_anyway", {"job_id": str}),
    "new-feature": ("new_feature", {"title": str, "body": str, "deploy": str}),
    "add-spec": ("add_spec", {"path": str, "deploy": str}),
    "accept-breakdown": ("accept_breakdown", {"job_id": str}),
    "approve": ("approve", {"job_id": str, "head": str}),
    "feedback": ("feedback", {"job_id": str, "text": str}),
    "address-comments": ("address_comments", {"job_id": str}),
    "follow-up": ("follow_up", {"job_id": str, "text": str}),
    "tell": ("tell", {"job_id": str, "text": str, "now": bool}),
    "allow-credits": ("allow_credits", {"job_id": str, "credits": int}),
    "allow-today": ("allow_today", {"credits": int}),
    "answer": ("answer", {"job_id": str, "text": str}),
    "retry": ("retry", {"job_id": str}),
    "stop": ("stop", {"job_id": str}),
    "reject": ("reject", {"job_id": str, "reason": str}),
    "set-deploy": ("set_deploy", {"job_id": str, "choice": str}),
    "deploy": ("request_deploy", {"job_id": str, "environments": list, "commit": str, "confirm": dict}),
    "set-models": ("set_models", {"models": dict}),
    "finish": ("finish", {"job_id": str}),
    "create-next-step": ("create_next_step", {"job_id": str, "index": int, "build": bool}),
}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option lets a second process bind the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, engine, port: int):
        self.engine = engine
        self.token = secrets.token_urlsafe(32)
        page = (PACKAGE / "dashboard.html").read_text(encoding="utf-8")
        self.page = page.replace("__NAME__", html.escape(engine.config["name"]))
        super().__init__((HOST, port), Handler)
        self.port = self.server_address[1]
        self.hosts = {f"{name}:{self.port}" for name in ("127.0.0.1", "localhost")}


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "SoftwareFactory"
    sys_version = ""

    def log_message(self, *_):
        pass

    def do_GET(self):  # noqa: N802
        if not self._local():
            return
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        engine = self.server.engine
        if url.path == "/":
            nonce = secrets.token_urlsafe(16)
            page = self.server.page.replace("__TOKEN__", self.server.token).replace("__NONCE__", nonce)
            self._send(200, page, "text/html", {
                "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src "
                f"'nonce-{nonce}'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'"})
        elif url.path == "/api/state":
            self._reply(engine.snapshot)
        elif url.path == "/api/models":
            self._reply(engine.available_models)
        elif url.path == "/api/specs":
            self._reply(engine.suggest_specs)
        elif url.path == "/api/stats":
            days = query.get("days", "")
            self._reply(lambda: stats.collect(engine.store, int(days) if days.isdigit() and int(days) else None))
        elif url.path == "/api/file":
            self._reply(lambda: {"text": engine.store.read_file(query.get("job", ""), query.get("name", ""))})
        elif url.path == "/api/picture":
            try:
                self._send(200, engine.store.read_picture(query.get("job", ""), query.get("name", "")), "image/png")
            except FactoryError as error:
                self._json(404, {"error": str(error)})
        elif url.path == "/api/deploy-preview":
            self._reply(lambda: engine.deploy_preview(query.get("job", "")))
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self):  # noqa: N802
        # Read before any refusal: closing a connection with something unread can lose the answer.
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if 0 < length <= MAX_BODY else b""
        if not self._local():
            return
        origin = self.headers.get("Origin")
        if (not secrets.compare_digest(self.headers.get("X-Factory-Token", ""), self.server.token)
                or (origin and urlsplit(origin).netloc not in self.server.hosts)
                or self.headers.get_content_type() != "application/json"):
            self._json(403, {"error": "This page is out of date. Reload it."})
            return
        if length > MAX_BODY:
            self._json(413, {"error": "That text is too long."})
            return
        name = urlsplit(self.path).path.removeprefix("/api/")
        if name == "quit":
            self._json(200, {"result": None})
            # shutdown() waits for the serving loop, so it can't run inside a request it is serving.
            threading.Thread(target=self.server.shutdown).start()
            return
        action = ACTIONS.get(name)
        if not action:
            self._json(404, {"error": "Not found"})
            return
        method, fields = action
        try:
            data = json.loads(body or b"{}")
            # bool is an int in Python, so compare types exactly.
            if not isinstance(data, dict) or any(type(data.get(name)) is not kind for name, kind in fields.items()):
                raise ValueError
        except ValueError:
            self._json(400, {"error": "The request is missing something."})
            return
        self._reply(lambda: {"result": getattr(self.server.engine, method)(**{name: data[name] for name in fields})})

    def _local(self) -> bool:
        """Refuse other Host names, so a hostile site can't reach us through DNS rebinding."""
        if self.headers.get("Host") in self.server.hosts:
            return True
        self._json(403, {"error": "Open the dashboard at its localhost address."})
        return False

    def _reply(self, work) -> None:
        try:
            self._json(200, work())
        except FactoryError as error:
            self._json(409, {"error": str(error)})
        except Exception as error:  # noqa: BLE001 - the page shows it; the console has the trace
            traceback.print_exc()
            self._json(500, {"error": f"{type(error).__name__}: {error}"})

    def _json(self, status: int, body: dict) -> None:
        self._send(status, json.dumps(body), "application/json")

    def _send(self, status: int, content: str | bytes, kind: str, headers: dict | None = None) -> None:
        data, charset = (content, "") if isinstance(content, bytes) else (content.encode("utf-8"), "; charset=utf-8")
        self.send_response(status)
        for name, value in {"Content-Type": f"{kind}{charset}", "Content-Length": str(len(data)),
                            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                            "Referrer-Policy": "no-referrer", **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionAbortedError, BrokenPipeError):
            pass
