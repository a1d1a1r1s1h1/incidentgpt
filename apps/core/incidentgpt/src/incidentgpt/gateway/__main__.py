"""Run the gateway:  python -m incidentgpt.gateway [--host 127.0.0.1] [--port 8788]

Settings come from the environment (see config.py); with none it refuses to start. It only
ever binds a loopback address: it is exposed to the internet by a tunnel pointed at it, not
by listening on the network.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import uvicorn

from incidentgpt.gateway.app import ROUTES, create_app
from incidentgpt.gateway.config import LOOPBACK_HOSTS, ConfigError, Settings

DEFAULT_PORT = 8788


def check_bind_host(host: str) -> None:
    if host not in LOOPBACK_HOSTS:
        raise ConfigError(
            "the gateway only binds a loopback interface (127.0.0.1, localhost or ::1): "
            "a tunnel exposes it, listening on the network would not be protected"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="incidentgpt.gateway", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)

    try:
        check_bind_host(args.host)
        settings = Settings.from_env(os.environ)
        app = create_app(settings)
    except ConfigError as error:
        print(f"gateway: {error}", file=sys.stderr)
        return 2

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    # Never print a token. Say what is being protected and where it forwards.
    print(
        f"gateway listening on http://{args.host}:{args.port}, forwarding {len(ROUTES)} read-only routes "
        f"to {settings.upstream_url} ({len(settings.tokens)} gateway token(s) configured)"
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        server_header=False,
        access_log=False,  # access logs would print every query string
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
