"""``python -m hermes_alexa_bridge serve|login --data-dir DIR``."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
from pathlib import Path

from aiohttp import ClientSession

from .amazon import SITE_ENV, AlexaAccount, AlexaError
from .server import DEFAULT_PORT, serve
from .sms_login import SmsLoginUnsupported, ask_code_from_terminal


async def _login(data_dir: Path, site: str | None = None) -> int:
    print("Amazon login (your password is not stored; only the session is, in "
          f"{data_dir}).")
    site = site or os.environ.get(SITE_ENV, "").strip()
    if not site:
        site = input("Amazon site, e.g. es for amazon.es (empty = amazon.com): ").strip()
    email = input("Amazon email: ").strip()
    password = getpass.getpass("Amazon password (hidden): ")
    # Ask for the code last: authenticator codes expire in ~30 s.
    otp = input("Code from your authenticator app (leave empty to get an SMS instead): ").strip()
    if not otp:
        print("Amazon will send the code by SMS after checking your password; "
              "you will be asked for it then.")
    account = AlexaAccount(data_dir)
    async with ClientSession() as session:
        await account.login_interactive(session, email, password, otp, site=site or None,
                                        ask_code=ask_code_from_terminal)
        print(f"Logged in to {account.site}. Echo devices:")
        for d in account.devices():
            print(f"  - {d.name} ({d.model}, {'online' if d.online else 'offline'})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hermes_alexa_bridge")
    parser.add_argument("command", choices=["serve", "login"])
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--site", help="Amazon site for `login`: es, amazon.es, ... "
                                       f"(or set {SITE_ENV})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # aioamazondevices logs the registered device (tokens, private key, cookies) at INFO.
    logging.getLogger("aioamazondevices").setLevel(logging.WARNING)

    if args.command == "serve":
        serve(args.data_dir, args.port)
        return 0
    try:
        return asyncio.run(_login(args.data_dir, args.site))
    except SmsLoginUnsupported as exc:
        print(f"SMS login not possible: {exc}", file=sys.stderr)
        return 2
    except AlexaError as exc:
        print(f"Login failed: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - the library raises its own exception types
        print(f"Login failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
