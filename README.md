# Restore drill

## Problem
A backup you never restore is a hope, not a backup. This drill restores a SQL
dump and compares row counts against the last passing run, so a silent row loss
or a torn file fails loudly instead of being found months later.

## Shape
    drill-clean (trusted)                  drill-dirty (untrusted)
    +----------------------+  dump bytes    +------------------------+
    | drill.py             | -------------> | verify.py              |
    |  history.json        |                |  sqlite3 :memory:      |
    |  certificate.json    | <------------- |  ATTACH/DETACH denied  |
    +----------------------+  one result    +------------------------+
                             line

- `make_demo.py` writes three dumps of table `orders`: `good.sql` (500 rows),
  `shrunk.sql` (180 rows), `truncated.sql` (good.sql cut mid-statement).
- `verify.py <dump>` rejects anything over 10 MB or not ending in `COMMIT;`,
  loads the rest into an in-memory database, and prints exactly one line:
  `DRILL_RESULT {"ok":true,"tables":{"orders":500}}`.
- `drill.py <dump>` parses that one line, compares counts with `history.json`
  (more than 10% drop or a missing table fails), writes `certificate.json`,
  and updates `history.json` only on PASS.

## Setup
Python 3 stdlib only, no install step. Run from the project folder.

## Run
    python make_demo.py        # writes the three demo dumps
    python drill.py good.sql   # PASS
    python drill.py shrunk.sql # FAIL once history.json holds 500
    python drill.py truncated.sql # FAIL, restore failed
    python test_drill.py       # 4 tests, temp dir per test

## Limits
- Row counts are not contents: a dump with the right number of wrong rows passes.
  Nothing here checksums the data.
- drill-dirty can lie. Its output is treated as untrusted: exactly one result
  line, table names matching `[A-Za-z0-9_]{1,64}`, non-negative int counts,
  anything else is FAIL.
- Local mode runs `verify.py` on the same machine, so it is for trusted files.
- The GATEWAY/CHECKPOINT branch exists but is not verified: the remote API calls
  are still the old placeholder sequence and have never been run.
