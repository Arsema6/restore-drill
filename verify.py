#!/usr/bin/env python3
"""Restore one untrusted SQL dump and report row counts.

Runs on the drill-dirty Sprite. Usage: verify.py <dump.sql>

Safety rails:
  * the file must be a regular file of at most 10 MB;
  * the text must end with "COMMIT;" (a torn dump is rejected);
  * it is restored into an in-memory database only;
  * ATTACH/DETACH are denied by an authorizer, so the dump cannot reach
    the filesystem of the machine.

Exactly one line is printed:
  DRILL_RESULT {"ok": true, "tables": {"orders": 500}}

Exit status is 0 when ok is true, 1 otherwise. Python stdlib only.
"""

import json
import os
import sqlite3
import sys

MAX_BYTES = 10 * 1024 * 1024
TAIL = "COMMIT;"
PREFIX = "DRILL_RESULT "


def emit(ok, tables=None):
    """Print the single result line and exit."""
    payload = {"ok": bool(ok), "tables": tables or {}}
    print(PREFIX + json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return 0 if ok else 1


def deny_attach(action, *_args):
    """Authorizer: block ATTACH/DETACH, allow everything else."""
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def read_dump(path):
    """Return the dump text, or None if it is unusable."""
    try:
        if not os.path.isfile(path):
            return None
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_BYTES:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.rstrip().endswith(TAIL):
        return None
    return text


def restore(text):
    """Load the dump into memory and return {table: rowcount}."""
    conn = sqlite3.connect(":memory:")
    conn.set_authorizer(deny_attach)
    try:
        conn.executescript(text)
        if conn.in_transaction:
            # The dump opened a transaction it never committed: torn.
            return None
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        tables = {}
        for name in names:
            quoted = name.replace('"', '""')
            count = conn.execute('SELECT COUNT(*) FROM "%s"' % quoted).fetchone()[0]
            tables[name] = int(count)
        return tables
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def main(argv):
    if len(argv) != 2:
        return emit(False)
    text = read_dump(argv[1])
    if text is None:
        return emit(False)
    tables = restore(text)
    if tables is None:
        return emit(False)
    return emit(True, tables)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
