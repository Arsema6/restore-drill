#!/usr/bin/env python3
"""Watch a Box folder and drill every new .sql dump.

Every 30 seconds it lists {BOX_GATEWAY}/2.0/folders/{BOX_FOLDER_ID}/items and,
for each .sql file whose ID is not in seen.json (sorted by name), runs
drill.py <id> with this interpreter. The ID is recorded only when drill.py
exits 0, so a failed drill is retried on the next cycle. Errors are printed and
the loop keeps going. Python stdlib only.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DRILL = os.path.join(HERE, "drill.py")
SEEN = os.path.join(HERE, "seen.json")
BOX_GATEWAY = os.environ.get("BOX_GATEWAY", "").rstrip("/")
BOX_FOLDER_ID = os.environ.get("BOX_FOLDER_ID", "")
INTERVAL = 30
TIMEOUT = 60
DRILL_TIMEOUT = 900
READ_CAP = 1_000_000


def log(message):
    """One line per action, flushed so it shows up in a pipe."""
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), message, flush=True)


def load_seen():
    try:
        with open(SEEN, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            return {str(item) for item in data}
        log("seen.json is not a list; starting empty")
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as exc:
        log("seen.json unreadable (%s); starting empty" % exc.__class__.__name__)
    return set()


def save_seen(seen):
    tmp = SEEN + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(sorted(seen), handle, indent=2)
    os.replace(tmp, SEEN)


def list_sql_files():
    """Return [(id, name)] for the .sql files in the watched folder."""
    url = "%s/2.0/folders/%s/items?fields=name" % (
        BOX_GATEWAY, urllib.parse.quote(BOX_FOLDER_ID, safe=""))
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        body = response.read(READ_CAP)
    payload = json.loads(body.decode("utf-8", "replace"))
    entries = payload.get("entries", []) if isinstance(payload, dict) else []
    found = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        file_id = entry.get("id")
        if file_id is None or not isinstance(name, str):
            continue
        if entry.get("type") not in (None, "file"):
            continue
        if name.lower().endswith(".sql"):
            found.append((str(file_id), name))
    return found


def drill(file_id, name):
    """Run drill.py on one Box file ID.

    True means the file is settled: drill.py printed an "uploaded " line, so
    the certificate reached Box. The exit code is not consulted, because a FAIL
    verdict also uploads its certificate and exits 1.
    """
    try:
        proc = subprocess.run([sys.executable, DRILL, file_id], cwd=HERE,
                              capture_output=True, timeout=DRILL_TIMEOUT)
    except subprocess.TimeoutExpired:
        log("TIMEOUT %s (%s) after %ds" % (name, file_id, DRILL_TIMEOUT))
        return False
    out = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    detail = out[-1] if out else ""
    uploaded = next((line for line in out if line.startswith("uploaded ")), None)
    err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
    state = "DONE" if uploaded else ("PASS" if proc.returncode == 0 else "FAIL")
    log("%s %s (%s) exit=%d %s %s"
        % (state, name, file_id, proc.returncode, detail, err[0] if err else ""))
    return uploaded is not None


def cycle(seen):
    files = list_sql_files()
    pending = sorted(((i, n) for i, n in files if i not in seen), key=lambda pair: pair[1])
    log("listed %d .sql file(s), %d new" % (len(files), len(pending)))
    for file_id, name in pending:
        log("drilling %s (%s)" % (name, file_id))
        if drill(file_id, name):
            seen.add(file_id)
            save_seen(seen)


def main():
    if not BOX_GATEWAY or not BOX_FOLDER_ID:
        log("BOX_GATEWAY and BOX_FOLDER_ID must be set")
        return 2
    if not os.path.isfile(DRILL):
        log("drill.py not found next to watch.py: %s" % DRILL)
        return 2
    seen = load_seen()
    log("watching folder %s every %ds" % (BOX_FOLDER_ID, INTERVAL))
    while True:
        try:
            cycle(seen)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            log("error: %s: %s" % (exc.__class__.__name__, exc))
        time.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("stopped")
