"""Runs a branch's app for a moment and takes pictures of its pages, so that UI reviewers see what they judge.

The factory does this, never a reviewer: judges get no shell and no browser.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .core import FactoryError, Stopped
from .project import fill
from .tools import Processes, program

DESKTOP, PHONE = 1280, 390
HEIGHT = 1600  # tall, so that most of a page is on it
BROWSERS = ("msedge", "microsoft-edge", "google-chrome", "chrome", "chromium", "chromium-browser")
PLACES = (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
          r"Chromium\Application\chrome.exe")
MAC = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
       "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")


def browser() -> str:
    """Edge, Chrome or Chromium. Each can take a picture without a window."""
    folders = [os.environ.get(name, "") for name in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]
    installed = [*(Path(folder) / place for folder in folders if folder for place in PLACES), *map(Path, MAC)]
    found = next((str(path) for path in installed if path.is_file()), None) or next(
        filter(None, map(shutil.which, BROWSERS)), None)
    if not found:
        raise FactoryError("No Edge, Chrome or Chromium was found to take pictures with.")
    return found


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Preview:
    def __init__(self, processes: Processes, config: dict, sealed_env, main: Path):
        self.processes, self.config, self.sealed_env, self.main = processes, config, sealed_env, Path(main)

    def take(self, *, job_id: str, worktree: Path, folder: Path, log: Path) -> list[str]:
        """Save pictures of the app's pages in ``folder``. Returns what couldn't be shown, one line each.

        Raises when there are no pictures at all. The app has always ended by the time this returns.
        """
        rules = self.config["preview"]
        values = {"port": free_port(), "main": self.main}
        url = fill([rules["url"]], values)[0].rstrip("/")
        env = {**self.sealed_env(), "PORT": str(values["port"]), "BROWSER": "none"}
        cwd = Path(worktree) / rules["cwd"]
        folder.mkdir(parents=True, exist_ok=True)
        with self.processes.running(program(fill(rules["run"], values), cwd, env), cwd, job_id=job_id, env=env,
                                    log=log) as app:
            self._wait(url, app, job_id, rules["wait_seconds"], log)
            if rules["capture"]:
                command = fill(rules["capture"], {**values, "url": url, "folder": folder})
                result = self.processes.run(program(command, cwd, env), cwd, job_id=job_id, env=env, log=log,
                                            timeout=300)
                trouble = [] if result.code == 0 else [f"The capture command failed (exit {result.code})."]
            else:
                trouble = [line for page in rules["pages"] for line in self._page(url, page, folder, job_id, env)]
        if not any(folder.glob("*.png")):
            raise FactoryError(" ".join(trouble) or "The capture command left no .png files.")
        return trouble

    def _wait(self, url: str, app, job_id: str, seconds: int, log: Path) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.processes.stopping(job_id):
                raise Stopped("Stopped by you.")
            if app.poll() is not None:
                said = log.read_text(encoding="utf-8", errors="replace").strip()[-300:] if log.is_file() else ""
                raise FactoryError(f"The app ended by itself (exit {app.returncode}). {said}")
            if _headers(url) is not None:
                return
            time.sleep(0.5)
        raise FactoryError(f"The app didn't answer at {url} within {seconds} seconds.")

    def _page(self, url: str, page: str, folder: Path, job_id: str, env: dict) -> list[str]:
        name, address = re.sub(r"[^A-Za-z0-9]+", "-", page).strip("-") or "start", url + "/" + page.lstrip("/")
        trouble = self._shoot(address, folder / f"{name}-{DESKTOP}.png", DESKTOP, job_id, env)
        # A browser window can't be as narrow as a phone, so the page goes into a frame that is.
        if _refuses_frames(_headers(address) or {}):
            return [*trouble, f"{page} has no phone picture, because the app doesn't allow frames."]
        with tempfile.TemporaryDirectory(prefix="software-factory-") as temp:
            frame = Path(temp) / "phone.html"
            safe = address.replace("&", "&amp;").replace('"', "&quot;")
            style = f"body{{margin:0}}iframe{{border:0;display:block;width:{PHONE}px;height:{HEIGHT}px}}"
            frame.write_text('<!doctype html><meta charset="utf-8">'
                             f'<style>{style}</style><iframe src="{safe}"></iframe>', encoding="utf-8")
            # The rest of the window stays white. No browser goes below about 500 pixels.
            trouble += self._shoot(frame.as_uri(), folder / f"{name}-{PHONE}.png", 520, job_id, env)
        return trouble

    def _shoot(self, address: str, target: Path, width: int, job_id: str, env: dict) -> list[str]:
        # A new profile each time: the page must never run beside someone's own sign-ins.
        with tempfile.TemporaryDirectory(prefix="software-factory-", ignore_cleanup_errors=True) as profile:
            self.processes.run(
                [browser(), "--headless=new", f"--user-data-dir={profile}", "--no-first-run", "--disable-extensions",
                 "--disable-sync", "--hide-scrollbars", "--force-device-scale-factor=1", "--virtual-time-budget=8000",
                 f"--window-size={width},{HEIGHT}", f"--screenshot={target}", address],
                profile, job_id=job_id, env=env, timeout=60)
        return [] if target.is_file() else [f"The browser took no picture of {target.stem}."]


def _headers(url: str) -> dict | None:
    """The headers of a page, whatever its status, or None while nothing answers."""
    try:
        # Never through a proxy: this is an address on this computer.
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5) as answer:
            return dict(answer.headers)
    except urllib.error.HTTPError as error:
        return dict(error.headers)
    except (OSError, ValueError):
        return None


def _refuses_frames(headers: dict) -> bool:
    lower = {key.lower(): value.lower() for key, value in headers.items()}
    return "x-frame-options" in lower or "frame-ancestors" in lower.get("content-security-policy", "")
