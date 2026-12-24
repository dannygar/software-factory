"""The dashboard's local web server. Loopback only, and every change needs this page's token.

Any program on this machine can read the page, and with it the token. So what a person decides, such as a merge, needs
a second key. Only a browser that the factory opened gets one: its address holds a ticket that works once.
"""

from __future__ import annotations

import html
import json
import os
import secrets
import threading
import time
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
    "ask": ("ask", {"kind": str, "subject": str, "reviewers": list, "post": bool}),
    "build-plan": ("build_plan", {"job_id": str}),
    "end-watch": ("end_watch", {"job_id": str}),
    "verify": ("verify", {"job_id": str}),
    "roll-back": ("roll_back", {"job_id": str, "env": str}),
    "leave": ("leave", {"job_id": str, "env": str}),
    "admit-part": ("admit_part", {"key": str, "title": str, "body": str, "touches": list, "source": str,
                                  "deploy": str, "terms": dict}),
    "stop-feature": ("stop_feature", {"feature_id": str}),
    "resume-feature": ("resume_feature", {"feature_id": str}),
    "check-feature": ("check_feature", {"feature_id": str}),
    "move": ("move", {"job_id": str, "machine": str}),
    "learn": ("learn", {"job_id": str}),
    "accept-lesson": ("accept_lesson", {"report_id": str, "index": int}),
    "refuse-lesson": ("refuse_lesson", {"report_id": str, "index": int}),
    "remove-report": ("remove_report", {"report_id": str}),
    "run-anyway": ("run_anyway", {"number": int, "deploy": str}),
    "build-anyway": ("build_anyway", {"job_id": str}),
    "new-feature": ("new_feature", {"title": str, "body": str, "deploy": str}),
    "add-spec": ("add_spec", {"path": str, "deploy": str}),
    "accept-breakdown": ("accept_breakdown", {"job_id": str}),
    "approve": ("approve", {"job_id": str, "head": str}),
    "accept-gap": ("accept_gap", {"job_id": str, "criterion": str, "reason": str}),
    "approve-plan": ("approve_plan", {"job_id": str, "plan": str}),
    "set-profile": ("set_profile", {"job_id": str, "profile": str}),
    "feedback": ("feedback", {"job_id": str, "text": str}),
    "address-comments": ("address_comments", {"job_id": str}),
    "follow-up": ("follow_up", {"job_id": str, "text": str}),
    "tell": ("tell", {"job_id": str, "text": str, "now": bool}),
    "allow-credits": ("allow_credits", {"job_id": str, "credits": int}),
    "allow-today": ("allow_today", {"credits": int}),
    "allow-time": ("allow_time", {"job_id": str, "minutes": int}),
    "answer": ("answer", {"job_id": str, "text": str}),
    "retry": ("retry", {"job_id": str}),
    "stop": ("stop", {"job_id": str}),
    "reject": ("reject", {"job_id": str, "reason": str}),
    "set-deploy": ("set_deploy", {"job_id": str, "choice": str}),
    "deploy": ("request_deploy", {"job_id": str, "environments": list, "commit": str, "confirm": dict}),
    "save-settings": ("save_settings", {"changes": list, "mark": str}),
    "set-models": ("set_models", {"models": dict}),
    "finish": ("finish", {"job_id": str}),
    "create-next-step": ("create_next_step", {"job_id": str, "index": int, "build": bool}),
}

# What a request may leave out.
OPTIONAL = {"run-issue": {"terms": dict}, "new-feature": {"terms": dict}, "add-spec": {"terms": dict}}

# What lets work through or lets it cost more. An agent that got at the token must not do these.
DECISIONS = {"approve", "approve-plan", "accept-breakdown", "deploy", "set-deploy", "set-models", "allow-credits",
             "allow-today", "allow-time", "accept-gap", "end-watch", "roll-back",
             "leave", "accept-lesson", "resume-feature", "save-settings", "restart"}


class Keys:
    """Who may decide. Kept in memory only, so a restart asks for a new ticket."""

    def __init__(self):
        self._lock = threading.Lock()
        self._keys: set[str] = set()
        self._tickets: dict[str, float] = {}
        self._used: set[str] = set()

    def ticket(self, minutes: float = 1) -> str:
        with self._lock:
            ticket = secrets.token_urlsafe(24)
            self._tickets[ticket] = time.monotonic() + 60 * minutes
            return ticket

    def redeem(self, ticket: str) -> str:
        with self._lock:
            if ticket in self._used:
                # Two had the same address. One of them wasn't the person's browser.
                self._keys.clear()
                self._tickets.clear()
                raise FactoryError("This address was used before, so no browser can approve anything now. Run "
                                   "`factory open` to get a new one.")
            if self._tickets.pop(ticket, 0) < time.monotonic():
                raise FactoryError("This address is too old to approve with. Run `factory open` to get a new one.")
            self._used.add(ticket)
            key = secrets.token_urlsafe(32)
            self._keys.add(key)
            return key

    def holds(self, key: str) -> bool:
        with self._lock:
            return any(secrets.compare_digest(key, known) for known in self._keys)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option lets a second process bind the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, engine, port: int, before: Server | None = None):
        """``before`` is the server that a restart replaces. Open pages and browsers that may approve go on."""
        self.engine = engine
        self.token = before.token if before else secrets.token_urlsafe(32)
        self.keys = before.keys if before else Keys()
        self.plan = None  # says on which port a restarted factory listens, and refuses when it can't restart
        self.restarting = False
        self.guarded = not engine.demo  # there is nothing to protect in the demo
        self.show = None  # opens an address in the person's browser
        self._shown = 0.0
        page = (PACKAGE / "dashboard.html").read_text(encoding="utf-8")
        self.page = page.replace("__NAME__", html.escape(engine.config["name"]))
        super().__init__((HOST, port), Handler)
        self.port = self.server_address[1]
        self.hosts = {f"{name}:{self.port}" for name in ("127.0.0.1", "localhost")}

    def address(self, minutes: float = 1) -> str:
        """The dashboard's address with a ticket for the browser that opens it."""
        return f"http://localhost:{self.port}/#unlock-{self.keys.ticket(minutes)}"

    def restart(self) -> dict:
        """End this server, so that `factory serve` begins again with the settings as they are now."""
        if not self.plan:
            raise FactoryError("There's nothing to restart in the demo.")
        port = self.plan()
        self.restarting = True
        # A browser keeps its key for one address only, so a new port needs a new ticket.
        moved = "" if port == self.port else f"http://localhost:{port}/#unlock-{self.keys.ticket(5)}"
        threading.Timer(0.5, self.shutdown).start()  # after the answer has gone out
        return {"address": moved}

    def open_browser(self) -> None:
        """Open the dashboard for the person at this machine. The ticket goes to the browser, never to who asked."""
        if not self.show:
            raise FactoryError("This factory can't open a browser. Restart it with `factory serve`.")
        if time.monotonic() - self._shown < 5:
            raise FactoryError("It was opened a moment ago. Look for a new browser tab.")
        self._shown = time.monotonic()
        self.show(self.address())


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
            self._reply(lambda: {**engine.snapshot(), "unlocked": self._may_decide()})
        elif url.path == "/api/settings":
            self._reply(engine.read_settings)
        elif url.path == "/api/models":
            self._reply(engine.available_models)
        elif url.path == "/api/specs":
            self._reply(engine.suggest_specs)
        elif url.path == "/api/report":
            self._reply(lambda: engine.reports.get(query.get("id", "")))
        elif url.path == "/api/trace":
            self._reply(lambda: engine.trace(query.get("spec", "")))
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
        if name == "open":
            self._reply(lambda: {"result": self.server.open_browser()})
            return
        if name in DECISIONS and not self._may_decide():
            self._json(403, {"error": "This browser can't approve yet.", "locked": True})
            return
        if name == "restart":
            self._reply(lambda: {"result": self.server.restart()})
            return
        action = ACTIONS.get(name) or name == "unlock" and ("redeem", {"ticket": str})
        if not action:
            self._json(404, {"error": "Not found"})
            return
        method, fields = action
        try:
            data = json.loads(body or b"{}")
            # bool is an int in Python, so compare types exactly.
            if isinstance(data, dict):
                fields = {**fields, **{key: kind for key, kind in OPTIONAL.get(name, {}).items() if key in data}}
            if not isinstance(data, dict) or any(type(data.get(key)) is not kind for key, kind in fields.items()):
                raise ValueError
        except ValueError:
            self._json(400, {"error": "The request is missing something."})
            return
        owner = self.server.keys if name == "unlock" else self.server.engine
        self._reply(lambda: {"result": getattr(owner, method)(**{name: data[name] for name in fields})})

    def _may_decide(self) -> bool:
        return not self.server.guarded or self.server.keys.holds(self.headers.get("X-Factory-Key", ""))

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
