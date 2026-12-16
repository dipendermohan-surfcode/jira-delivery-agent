"""Tiny HTTP helper on the standard library.

Deliberately not httpx: one less thing to install on a build runner, and the
surface needed here is small. Tokens never appear in exceptions or logs.
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_TIMEOUT = 30


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: str):
        self.status = status
        self.url = _strip_credentials(url)
        self.body = body[:1000]
        super().__init__(f"HTTP {status} from {self.url}: {self.body}")


def _strip_credentials(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.username or parsed.password:
        netloc = parsed.hostname or ""
        if parsed.port:
            netloc += f":{parsed.port}"
        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))
    return url


def basic_auth(user: str, password: str) -> str:
    raw = f"{user}:{password}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    timeout: int = DEFAULT_TIMEOUT,
    raw: bool = False,
) -> Any:
    data = None
    headers = dict(headers or {})
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    headers.setdefault("Accept", "application/json")

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise HttpError(exc.code, url, body) from None
    except urllib.error.URLError as exc:
        raise HttpError(0, url, str(exc.reason)) from None

    if raw:
        return payload
    if not payload:
        return None
    try:
        return json.loads(payload.decode("utf-8"))
    except json.JSONDecodeError:
        return payload.decode("utf-8", errors="replace")


def get(url: str, **kw) -> Any:
    return request("GET", url, **kw)


def post(url: str, **kw) -> Any:
    return request("POST", url, **kw)
