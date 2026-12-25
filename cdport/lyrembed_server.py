"""lyrembed on a server (a NAS), through its network API v1; no UI.

With the music library on a NAS and lyrembed running there in server mode,
cdport's lyrics step asks that lyrembed instead of starting one here. The
server sees only its music folder, not cdport's rip folder, so the
lyrics come after the album has moved into the library (app.py decides the
order). Calls and answers are lyrembed's README, "The network API":

- GET /api/v1/info: version, musicFolder (the server's root), ...
- POST /api/v1/runs {folder, romanize?}: --auto on a folder, without a page;
  GET /api/v1/runs/<id>?since=N for its rows and, once ended, exitCode
  (lyrembed's exit codes); POST /api/v1/runs/<id>/stop as Ctrl+C.
- POST /api/v1/pages {folder, returnUrl, returnName}: the album on a page of
  its own, whose Done leads back to returnUrl and ends that page; GET
  /api/v1/pages/<id> answers 404 from then on.

Every request carries the program key (Authorization: Bearer). Folders go
as paths below the server's root: the album's own path when the server
mounts the share where this computer does, else relative to cdport's
library folder, which is then the server's root.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .i18n import tr

TIMEOUT_S = 30


class ServerError(Exception):
    """The server could not be reached, refused, or answered nonsense; the
    message says which, for the user."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _urlopen(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class Server:
    """One lyrembed server: its address (https://nas.local:8443) and cdport's
    key for it. *send* does the HTTP request (tests replace it)."""

    def __init__(self, address: str, key: str,
                 send: Callable[[urllib.request.Request, float], tuple[int, bytes]] | None = None) -> None:
        self.address = address.rstrip("/")
        self.key = key
        self._send = send
        self._info: dict[str, Any] | None = None

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.address + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.key}")
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            status, raw = (self._send or _urlopen)(request, TIMEOUT_S)
        # An answer cut off halfway is an HTTPException, not an OSError.
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise ServerError(tr("{server} does not answer: {reason}", server=self.address, reason=reason)) from exc
        try:
            answer = json.loads(raw or b"null")
        except ValueError:
            answer = None
        if status >= 400:
            said = answer.get("error") if isinstance(answer, dict) else ""
            if status == 401:
                said = said or tr("the key was refused")
                raise ServerError(tr("{server} refused cdport's key (lyrembed.server_key): {reason}", server=self.address, reason=said), status)
            raise ServerError(tr("{server} answered {status}: {reason}", server=self.address, status=status,
                                  reason=said or tr("no reason given")), status)
        if not isinstance(answer, dict):
            raise ServerError(tr("{server} answered something that is not lyrembed's API.", server=self.address))
        return answer

    def info(self, fresh: bool = False) -> dict[str, Any]:
        """GET /api/v1/info, asked once (fresh: again)."""
        if self._info is None or fresh:
            info = self._call("GET", "/api/v1/info")
            if not isinstance(info.get("musicFolder"), str) or info.get("apiVersion") != 1:
                raise ServerError(tr("{server} is no lyrembed with network API version 1.", server=self.address))
            self._info = info
        return self._info

    def folder_for(self, album: Path, library_dir: Path) -> str:
        """The album as the server names it: its own path when the server's
        root holds it at the same path (the share mounted alike), else its
        path relative to the library, whose top is then the server's root."""
        album = album.resolve()
        root = Path(self.info()["musicFolder"])
        if album == root or root in album.parents:
            return str(album)
        try:
            relative = album.relative_to(library_dir.resolve())
        except ValueError:
            raise ServerError(tr("{folder} is not in the music library, so the server cannot see it.", folder=album)) from None
        return relative.as_posix()

    def start_run(self, folder: str, romanize: bool | None) -> dict[str, Any]:
        body: dict[str, Any] = {"folder": folder}
        if romanize is not None:
            body["romanize"] = romanize
        return self._call("POST", "/api/v1/runs", body)

    def run(self, run_id: str, since: int = 0) -> dict[str, Any]:
        return self._call("GET", f"/api/v1/runs/{run_id}?since={since}")

    def stop(self, run_id: str) -> dict[str, Any]:
        return self._call("POST", f"/api/v1/runs/{run_id}/stop", {})

    def open_page(self, folder: str, return_url: str = "", return_name: str = "") -> dict[str, Any]:
        body = {"folder": folder}
        if return_url:
            body.update(returnUrl=return_url, returnName=return_name)
        return self._call("POST", "/api/v1/pages", body)

    def page_open(self, page_id: str) -> bool:
        """Whether that page is still open: Done ends it, and the server
        answers 404 for it from then on."""
        try:
            self._call("GET", f"/api/v1/pages/{page_id}")
        except ServerError as exc:
            if exc.status == 404:
                return False
            raise
        return True


def row_text(row: dict[str, Any]) -> str:
    """A run's row as lyrembed --auto would print it in a terminal."""
    prefix, message = str(row.get("prefix") or ""), str(row.get("message") or "")
    if row.get("kind") == "pause":
        return message
    return f"{prefix}: {message}" if prefix else message
