"""Command-line entry point: ``python -m trags`` or the ``trags`` script."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path
from typing import List, Optional

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # pragma: no cover - browser is optional
        pass


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="trags",
        description="T.R.A.G.S - local XLIFF import, deterministic QA, TM/TB, RAG retrieval, AI proposals and lossless export.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Loopback host to bind (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8765, help="TCP port (default: 8765).")
    parser.add_argument(
        "--home",
        default=None,
        help="Data home directory (default: TRAGS_HOME or the project root).",
    )
    parser.add_argument("--open", action="store_true", help="Open the app in the default browser.")
    parser.add_argument(
        "--log-level",
        default="info",
        choices=["critical", "error", "warning", "info", "debug"],
        help="Logging level (default: info).",
    )
    args = parser.parse_args(argv)

    host = args.host.strip().lower()
    if host not in _LOOPBACK:
        parser.error(
            "T.R.A.G.S is localhost-only; --host must be 127.0.0.1, localhost or ::1."
        )
    if not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535.")

    if args.home:
        os.environ["TRAGS_HOME"] = str(Path(args.home).resolve())

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # uvicorn loggers propagate to the root logger configured above.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True

    import uvicorn

    from .main import create_app

    app = create_app(home=args.home)
    display_host = "127.0.0.1" if host in ("localhost", "::1") else host
    url = "http://%s:%d/" % (display_host, args.port)
    print("T.R.A.G.S is starting locally (localhost only; remote network calls are not made).")
    print("  URL : %s" % url)
    print("  Home: %s" % app.state.paths.root)
    print("Press Ctrl+C to stop.")
    if args.open:
        threading.Timer(0.8, _open_browser, args=(url,)).start()

    try:
        uvicorn.run(app, host=host, port=args.port, access_log=False, log_config=None)
    except KeyboardInterrupt:  # pragma: no cover
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
