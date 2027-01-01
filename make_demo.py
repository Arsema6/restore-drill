#!/usr/bin/env python3
"""Write SQLite text dumps of the `orders` table for the restore drill.

Outputs (in the current directory):
  good.sql       - healthy dump, 500 rows
  shrunk.sql     - valid dump, only 180 rows (quiet row loss)
  truncated.sql  - good.sql cut off mid-file (torn transfer)

Python stdlib only. Demo data is synthetic; no tokens or credentials.
"""

import os
import sqlite3

GOOD_ROWS = 500
SHRUNK_ROWS = 180
TRUNCATE_AT = 0.6  # fraction of good.sql kept by truncated.sql

SCHEMA = """
CREATE TABLE orders(
    id INTEGER PRIMARY KEY,
    customer TEXT NOT NULL,
    total INTEGER NOT NULL
);
"""

CUSTOMERS = ("ada", "bob", "che", "dora", "eli", "fay")


def build_rows(count):
    """Deterministic rows so every run produces identical dumps."""
    return [
        (i, CUSTOMERS[i % len(CUSTOMERS)], (i * 37) % 1000 + 1)
        for i in range(1, count + 1)
    ]


def dumps_sql(count):
    """Return the SQLite text dump of `orders` holding `count` rows."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO orders VALUES(?,?,?)", build_rows(count))
        conn.commit()
        raw = "".join(conn.iterdump())
    finally:
        conn.close()
    # Some builds of iterdump() emit every statement on one line; force one
    # statement per line so a truncated file cuts at a visible boundary.
    # The demo values never contain ';', so this is lossless here.
    return raw.replace(";", ";\n") + "\n"


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def write_truncated(path, source_text):
    """Cut the dump mid-file, in the middle of a statement (torn transfer)."""
    cut = int(len(source_text) * TRUNCATE_AT)
    if source_text[cut - 1 : cut] == "\n":
        cut += 1  # never end on a clean statement boundary
    write_text(path, source_text[:cut])
    return cut


def main():
    good = dumps_sql(GOOD_ROWS)
    write_text("good.sql", good)
    write_text("shrunk.sql", dumps_sql(SHRUNK_ROWS))
    write_truncated("truncated.sql", good)

    for name in ("good.sql", "shrunk.sql", "truncated.sql"):
        print(f"{name}: {os.path.getsize(name)} bytes")


if __name__ == "__main__":
    main()
