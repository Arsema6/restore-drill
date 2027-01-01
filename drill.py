"""Runs on drill-clean. Usage: python3 drill.py backup.sql

With GATEWAY and CHECKPOINT set, the dump is verified on drill-dirty; without
them verify.py runs locally, which is only safe for trusted files.
"""
import datetime, hashlib, json, os, re, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request

GATEWAY = os.environ.get("GATEWAY", "").rstrip("/")
CHECKPOINT = os.environ.get("CHECKPOINT", "")
BASE = GATEWAY + "/v1/sprites/drill-dirty" if GATEWAY else ""
DIRTY_FILE = "/home/sprite/backup.sql"
HISTORY = "history.json"
MAX_DROP = 0.10
RESULT_PREFIX = "DRILL_RESULT "
READ_CAP = 1_000_000
TIMEOUT = 60
RESTORE_TIMEOUT = 300
UPLOAD_TRIES = 5
UPLOAD_WAIT = 3


class StepError(Exception):
    """A remote step failed; carries what to show the operator."""

    def __init__(self, step, status, body):
        super().__init__(step)
        self.step = step
        self.status = status
        self.body = body if isinstance(body, bytes) else str(body).encode()


def http(method, url, data=b"", timeout=TIMEOUT):
    """Send one request; return (status, first READ_CAP bytes of the body)."""
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(READ_CAP)
    except urllib.error.HTTPError as e:
        return e.code, e.read(READ_CAP)
    except Exception as e:  # no response at all
        return None, repr(e).encode("utf-8", "replace")


def restore_checkpoint():
    """Step 1: restore the checkpoint; the reply is NDJSON of status events."""
    url = BASE + "/checkpoints/" + urllib.parse.quote(CHECKPOINT, safe="") + "/restore"
    req = urllib.request.Request(url, data=b"", method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        resp = urllib.request.urlopen(req, timeout=RESTORE_TIMEOUT)
    except urllib.error.HTTPError as e:
        raise StepError("restore", e.code, e.read(READ_CAP))
    except Exception as e:
        raise StepError("restore", None, repr(e))
    with resp:
        seen = 0
        while seen < READ_CAP:
            raw = resp.readline(READ_CAP - seen)
            if not raw:
                break
            seen += len(raw)
            text = raw.decode("utf-8", "replace").strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "error":
                raise StepError("restore", resp.status, raw)
            if kind == "complete":
                return
    raise StepError("restore", getattr(resp, "status", None), b"no complete event")


def upload_dump(data):
    """Step 2: PUT the dump; the restore restarts the Sprite, so retry."""
    url = BASE + "/fs/write?path=" + urllib.parse.quote(DIRTY_FILE, safe="/") + "&mkdir=true"
    status, body = None, b""
    for attempt in range(UPLOAD_TRIES):
        status, body = http("PUT", url, data)
        if status is not None and 200 <= status < 300:
            return
        if attempt + 1 < UPLOAD_TRIES:
            time.sleep(UPLOAD_WAIT)
    raise StepError("upload", status, body)


def exec_verify():
    """Step 3: run verify.py on drill-dirty and return the raw reply bytes."""
    url = (BASE + "/exec?cmd=python3&cmd=/home/sprite/verify.py&cmd="
           + urllib.parse.quote(DIRTY_FILE, safe="/"))
    status, body = http("POST", url)
    if status is None or not 200 <= status < 300:
        raise StepError("exec", status, body)
    return body


def run_dirty(data):
    """Verify the dump somewhere else; return the verifier's stdout bytes."""
    if not (GATEWAY and CHECKPOINT):
        with tempfile.TemporaryDirectory() as tmp:
            dump = os.path.join(tmp, "dump.sql")
            with open(dump, "wb") as f:
                f.write(data)
            return subprocess.run([sys.executable, "verify.py", dump],
                                  capture_output=True, timeout=60).stdout
    restore_checkpoint()
    upload_dump(data)
    return exec_verify()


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
