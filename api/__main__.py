"""CLI entry point for the Mini-NOC FastAPI service (python -m api)."""

import argparse
import logging
import os
import sqlite3

import uvicorn

from api.app import create_app
from storage import create_repository


LOGGER = logging.getLogger("mini_noc.api")


def warn_about_removed_proxy_setting():
    """MININOC_TRUST_PROXY trusted X-Forwarded-For from any peer; it is gone. Say so instead of silently ignoring it."""
    if os.environ.get("MININOC_TRUST_PROXY", "").strip() != "":
        LOGGER.warning(
            "MININOC_TRUST_PROXY is ignored: set FORWARDED_ALLOW_IPS to the address of your reverse proxy instead "
            "(only that peer may send X-Forwarded-For and X-Forwarded-Proto)"
        )


def build_parser():
    """Return the argument parser for the API server."""
    parser = argparse.ArgumentParser(description="Mini-NOC HTTP API service")
    parser.add_argument(
        "--db-path",
        default=os.environ.get("MININOC_DB_PATH", "data/mini_noc.db"),
        help="Path to the SQLite database file (opened in read-only mode)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MININOC_API_HOST", "0.0.0.0"),
        help="Listen address (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MININOC_API_PORT", "8080")),
        help="Listen TCP port (default: 8080)",
    )
    return parser


def main(argv=None):
    """Parse arguments and run the uvicorn HTTP server."""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    warn_about_removed_proxy_setting()
    app = create_app(args.db_path)
    keeper = create_repository("sqlite", args.db_path)
    try:
        keeper.keep_open()
    except sqlite3.Error as exc:  # create_app already serves a broken database with an explanation
        LOGGER.warning("cannot hold the database open: %s", exc)
    # One access line per request (the web refreshes every few seconds) fills the journal for nothing: off unless asked for
    # Forwarded headers are honoured only from the proxies in FORWARDED_ALLOW_IPS (uvicorn's default: loopback only).
    try:
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            access_log=os.environ.get("MININOC_API_ACCESS_LOG", "0") == "1",
            proxy_headers=True,
            forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS") or None,
        )
    finally:
        keeper.release()


if __name__ == "__main__":
    main()

