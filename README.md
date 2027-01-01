# Restore drill

## Problem
A backup you never restore is a hope, not a backup. This drill restores a SQL
dump on a throwaway Sprite and compares row counts with the last passing run.

## Shape
    drill-clean (trusted)                       drill-dirty (untrusted)
    +---------------------------+               +---------------------+
    | drill.py                  |  POST /verify | serve.py  :8080     |
    |  BOX_GATEWAY + folder id  | ----------->  |  needs DRILL_KEY    |
    |  history.json             | <-----------  |  verify.py, tempdir |
    |  certificate.json         |  one result   |  sqlite3 :memory:   |
    +---------------------------+  line         +---------------------+
        |  ^  get dump, upload certificate           ^  ATTACH denied
        v  |
      Box (connector)

## Flow
1. `drill.py <box file id>` downloads the dump from
   `{BOX_GATEWAY}/2.0/files/{id}/content` (10 MB cap) into a temp file.
2. `drill.py <file.sql>` skips step 1 and drills a local file.
3. The dump goes to `{DRILL_URL}/verify` with `X-Drill-Key: {DRILL_KEY}`, or,
   with no `DRILL_URL`, straight to `verify.py` locally.
4. `verify.py` rejects anything over 10 MB or not ending in `COMMIT;`, loads it
   into an in-memory SQLite database with `ATTACH`/`DETACH` denied, and prints
   one line: `DRILL_RESULT {"ok":true,"tables":{"orders":500}}`.
5. Row counts are compared with `history.json`: a missing table or more than a
   10% drop fails. `certificate.json` is written, and on PASS the history is
   updated. In Box mode the certificate is uploaded to `BOX_FOLDER_ID`.

## Setup
Python 3 stdlib only, nothing to install. Run from the project folder.
On drill-dirty: `DRILL_KEY=<key> python3 serve.py`. On drill-clean:
`DRILL_URL`, `DRILL_KEY`; for Box mode `BOX_GATEWAY`, `BOX_FOLDER_ID`.

## Run
    python make_demo.py                  # good.sql, shrunk.sql, truncated.sql
    python drill.py good.sql             # PASS
    python drill.py shrunk.sql           # FAIL once history.json holds 500
    python drill.py truncated.sql        # FAIL, restore failed
    python drill.py 98765                # Box mode, needs BOX_GATEWAY/folder
    python test_drill.py                 # 4 tests, local mode only

## Limits
- drill-dirty holds DRILL_KEY and could lie; nothing checks its answer, so the
  counts are only as honest as that machine. It also keeps no state between
  runs, so a lost restore there is never noticed.
- Row counts are not contents: right number of wrong rows still passes.
- Box access is account-wide, not limited to one file or folder.
