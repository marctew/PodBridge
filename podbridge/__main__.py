"""python -m podbridge set-password    set or change the web UI's password (asks twice, without echoing)
python -m podbridge migrate         apply database migrations and exit

Both use DATABASE_PATH, else /var/lib/podbridge/podbridge.db. Run them as the service's user, so the
database's files stay its own:
    sudo -u podbridge /opt/podbridge/.venv/bin/python -m podbridge set-password
"""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

from . import auth, db

DEFAULT_DATABASE = "/var/lib/podbridge/podbridge.db"


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    path = Path(os.environ.get("DATABASE_PATH") or DEFAULT_DATABASE)
    if cmd == "set-password":
        first = getpass.getpass("New password: ")
        if getpass.getpass("Same again: ") != first:
            print("Those don't match; nothing changed.", file=sys.stderr)
            return 1
        problem = auth.check_strength(first)
        if problem:
            print(problem, file=sys.stderr)
            return 1
        conn = db.connect(path)
        try:
            db.migrate(conn)
            auth.set_password(conn, first)
        finally:
            conn.close()
        print(f"Password set in {path}. Every signed-in session is signed out; restart isn't needed.")
        return 0
    if cmd == "migrate":
        conn = db.connect(path)
        try:
            print(f"{path} is at schema version {db.migrate(conn)}.")
        finally:
            conn.close()
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
