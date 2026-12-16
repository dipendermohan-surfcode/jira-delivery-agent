"""Append-only JSONL run log. Written as it happens, because you cannot watch an
unattended run. One file per run id under runs/."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def new_run_id(issue_key: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{issue_key}-{stamp}-{uuid.uuid4().hex[:6]}"


class RunLog:
    def __init__(self, run_id: str, root: str | Path = "runs", echo: bool = True):
        self.run_id = run_id
        self.dir = Path(root) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "events.jsonl"
        self.echo = echo
        self._fh = self.path.open("a", encoding="utf-8")

    def event(self, kind: str, **fields: Any) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "kind": kind,
        }
        record.update(_scrub(fields))
        self._fh.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
        self._fh.flush()
        if self.echo:
            print(f"  [{kind}] {_brief(record)}", flush=True)

    def artifact(self, name: str, data: bytes) -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()

    def __enter__(self) -> "RunLog":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


_SECRET_HINTS = (
    "token",
    "secret",
    "password",
    "authorization",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "credential",
)


def _scrub(fields: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in fields.items():
        if any(h in k.lower() for h in _SECRET_HINTS):
            out[k] = "***redacted***"
        elif isinstance(v, dict):
            out[k] = _scrub(v)
        else:
            out[k] = v
    return out


def _brief(record: dict[str, Any]) -> str:
    skip = {"ts", "run_id", "kind"}
    parts = []
    for k, v in record.items():
        if k in skip:
            continue
        text = str(v).replace("\n", " ")
        if len(text) > 120:
            text = text[:117] + "..."
        parts.append(f"{k}={text}")
    return " ".join(parts)
