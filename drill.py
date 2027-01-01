"""Runs on drill-clean. Usage: python3 drill.py backup.sql

With DRILL_URL set, the dump is posted to DRILL_URL/verify on the drill-dirty
host, authorised by DRILL_KEY. Without DRILL_URL, verify.py runs locally, which
is only safe for trusted files.
"""
import datetime, hashlib, json, os, re, subprocess, sys, tempfile
import urllib.error, urllib.parse, urllib.request

DRILL_URL = os.environ.get("DRILL_URL", "").rstrip("/")
DRILL_KEY = os.environ.get("DRILL_KEY", "")
HISTORY = "history.json"
MAX_DROP = 0.10
RESULT_PREFIX = "DRILL_RESULT "
DUMP_CAP = 10 * 1024 * 1024
READ_CAP = 1_000_000
TIMEOUT = 60


class StepError(Exception):
    """A remote step failed; carries what to show the operator."""

    def __init__(self, step, status, body):
        super().__init__(step)
        self.step = step
        self.status = status
        self.body = body if isinstance(body, bytes) else str(body).encode()


def post_dump(data):
    """Send the dump to the verifier service; return (status, reply bytes)."""
    req = urllib.request.Request(
        DRILL_URL + "/verify", data=data, method="POST",
        headers={"Content-Type": "application/octet-stream",
                 "X-Drill-Key": DRILL_KEY})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(READ_CAP)
    except urllib.error.HTTPError as e:
        return e.code, e.read(READ_CAP)
    except Exception as e:  # no reply at all
        return None, repr(e).encode("utf-8", "replace")


def run_dirty(data):
    """Verify the dump somewhere else; return the verifier's stdout bytes."""
    if not DRILL_URL:
        with tempfile.TemporaryDirectory() as tmp:
            dump = os.path.join(tmp, "dump.sql")
            with open(dump, "wb") as f:
                f.write(data)
            return subprocess.run([sys.executable, "verify.py", dump],
                                  capture_output=True, timeout=60).stdout
    if not DRILL_KEY:
        raise StepError("verify", None, b"DRILL_KEY is not set")
    if len(data) > DUMP_CAP:
        raise StepError("verify", None, b"dump larger than 10 MB")
    status, body = post_dump(data)
    if status is None or not 200 <= status < 300:
        raise StepError("verify", status, body)
    return body


def validate(result):
    """Untrusted result: accept only a bool and plain table names and counts."""
    if not isinstance(result, dict):
        raise ValueError("bad shape")
    tables = result["tables"]
    if not isinstance(tables, dict) or type(result["ok"]) is not bool:
        raise ValueError("bad shape")
    if not all(re.fullmatch(r"[A-Za-z0-9_]{1,64}", k) and type(v) is int and v >= 0
               for k, v in tables.items()):
        raise ValueError("bad shape")
    return result["ok"], tables


def parse(body):
    """Find exactly one result marker in the reply and decode the JSON after it."""
    marker = RESULT_PREFIX.encode()
    if not isinstance(body, bytes):
        body = body.encode("utf-8", "replace")
    at = body.find(marker)
    if at < 0 or body.find(marker, at + 1) >= 0:
        raise ValueError("no single result")
    text = body[at + len(marker):].decode("utf-8", "replace")
    start = len(text) - len(text.lstrip())
    result, _ = json.JSONDecoder().raw_decode(text, start)
    return validate(result)


def main(path):
    with open(path, "rb") as f:
        data = f.read()
    history = json.load(open(HISTORY)) if os.path.exists(HISTORY) else {}
    try:
        ok, tables = parse(run_dirty(data))
    except StepError as e:
        ok, tables = False, {}
        print("drill error: step=%s status=%s body=%r" % (e.step, e.status, e.body[:300]),
              file=sys.stderr)
    except Exception as e:
        ok, tables = False, {}
        print("drill error:", e, file=sys.stderr)
    problems = [] if ok else ["restore failed"]
    if ok and not tables:
        problems.append("no tables")
    if ok:
        for name, old in history.items():
            new = tables.get(name)
            if new is None:
                problems.append(f"{name}: table missing")
            elif new < old * (1 - MAX_DROP):
                problems.append(f"{name}: {old} -> {new} rows")
    cert = {"file": os.path.basename(path), "sha256": hashlib.sha256(data).hexdigest(),
            "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "verdict": "FAIL" if problems else "PASS", "problems": problems, "tables": tables}
    with open("certificate.json", "w") as f:
        json.dump(cert, f, indent=2)
    if not problems:
        with open(HISTORY, "w") as f:
            json.dump(tables, f)
    print(cert["verdict"], "; ".join(problems) or tables)


main(sys.argv[1])
