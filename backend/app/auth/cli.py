"""Manage dashboard users from the command line (the setup has no "forgot password" e-mail):

    docker compose exec backend python -m app.auth.cli list
    docker compose exec -it backend python -m app.auth.cli add alice operator
    docker compose exec -it backend python -m app.auth.cli set-password admin
    docker compose exec backend python -m app.auth.cli disable alice

The password is read from the terminal (not a command-line argument, which would end up in the
shell history and in `ps`). Without a terminal it is read from the first line of stdin.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import select

from .. import audit
from ..config import get_settings
from ..db import SessionLocal
from ..models import ROLES, User
from . import users


def _read_password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("new password: ")
    if first != getpass.getpass("again: "):
        raise SystemExit("the two passwords differ")
    return first


async def main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.auth.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("username")
    a.add_argument("role", choices=ROLES)
    p = sub.add_parser("set-password")
    p.add_argument("username")
    for name in ("disable", "enable"):
        sub.add_parser(name).add_argument("username")
    args = ap.parse_args(argv)
    s = get_settings()
    audit.set_actor("cli")
    async with SessionLocal() as db:
        try:
            if args.cmd == "list":
                for u in (await db.execute(select(User).order_by(User.username))).scalars():
                    print(f"{u.username:<16} {u.role:<9} {'disabled' if u.disabled else 'active'}")
                return
            if args.cmd == "add":
                await users.create_user(db, s, args.username, _read_password(), args.role)
            elif args.cmd == "set-password":
                await users.update_user(db, s, args.username, password=_read_password(), acting="cli")
            else:
                await users.update_user(db, s, args.username, disabled=args.cmd == "disable", acting="cli")
            await db.commit()
            print("done")
        except users.AuthError as exc:
            raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
