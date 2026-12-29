"""Shared pytest fixtures for the T.R.A.G.S test suite.

Every API test runs against a temporary TRAGS_HOME under pytest's basetemp
(``.tmp/pytest``) so the repository's own data directory is never touched.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Iterator, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "app" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from trags.main import create_app  # noqa: E402


class LogCapture:
    """Collects log records without printing them to the console."""

    def __init__(self, records: List[logging.LogRecord]):
        self.records = records

    def text(self) -> str:
        parts: List[str] = []
        for record in self.records:
            try:
                parts.append(record.getMessage())
            except Exception:
                parts.append(str(record.msg))
        return "\n".join(parts)

    def formatted(self) -> str:
        out = []
        for record in self.records:
            try:
                out.append(record.getMessage())
            except Exception:
                out.append(str(record.msg))
            if record.exc_info:
                out.append(repr(record.exc_info[1]))
        return "\n".join(out)

    def by_logger(self, name: str) -> List[logging.LogRecord]:
        return [r for r in self.records if r.name == name]


@pytest.fixture
def captured_logs() -> Iterator[LogCapture]:
    records: List[logging.LogRecord] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:  # noqa: D401
            records.append(record)

    handler = _Handler(level=logging.DEBUG)
    root = logging.getLogger()
    old_level = root.level
    old_disable = logging.root.manager.disable
    root.setLevel(logging.INFO)
    logging.disable(logging.NOTSET)
    root.addHandler(handler)
    try:
        yield LogCapture(records)
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        logging.disable(old_disable)


@pytest.fixture
def make_client(tmp_path: Path, captured_logs: LogCapture):
    """Factory returning (client, app, home) with a fresh temp home."""
    opened: List[Tuple[TestClient, Any]] = []

    def _make(
        subdir: str = "home",
        allowed_hosts: Optional[set] = None,
        base_url: str = "http://localhost",
    ) -> Tuple[TestClient, Any, Path]:
        home = tmp_path / subdir
        app = create_app(home=home, allowed_hosts=allowed_hosts)
        client = TestClient(app, base_url=base_url)
        client.__enter__()
        opened.append((client, app))
        return client, app, home

    yield _make
    for client, _app in opened:
        try:
            client.__exit__(None, None, None)
        except Exception:
            pass
