"""Runs on drill-clean. Usage: python3 drill.py backup.sql | <box file id>

Verification: with DRILL_URL set the dump is posted to DRILL_URL/verify
authorised by DRILL_KEY; without it verify.py runs locally, which is only safe
for trusted files.

Box mode: with BOX_GATEWAY and BOX_FOLDER_ID set and a numeric argument, the
argument is a Box file ID. The dump is fetched from
{BOX_GATEWAY}/2.0/files/{id}/content, drilled, and the certificate is uploaded
to {BOX_GATEWAY}/upload/files/content. No Authorization header is sent.
"""
import datetime, hashlib, json, os, re, subprocess, sys, tempfile
import urllib.error, urllib.parse, urllib.request

DRILL_URL = os.environ.get("DRILL_URL", "").rstrip("/")
DRILL_KEY = os.environ.get("DRILL_KEY", "")
BOX_GATEWAY = os.environ.get("BOX_GATEWAY", "").rstrip("/")
BOX_FOLDER_ID = os.environ.get("BOX_FOLDER_ID", "")
HISTORY = "history.json"
CERTIFICATE = "certificate.json"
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


def download_box_file(file_id):
    """Fetch a Box file's content, at most DUMP_CAP bytes."""
    url = BOX_GATEWAY + "/2.0/files/" + urllib.parse.quote(file_id) + "/content"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = resp.read(DUMP_CAP + 1)
    except urllib.error.HTTPError as e:
        raise StepError("download", e.code, e.read(READ_CAP))
    except Exception as e:
        raise StepError("download", None, repr(e))
    if len(data) > DUMP_CAP:
        raise StepError("download", 200, b"file larger than 10 MB")
    return data


def upload_box_certificate(payload, name):
    """Upload certificate bytes as multipart: attributes first, then the file."""
    boundary = "--------drill" + os.urandom(16).hex()
    attributes = json.dumps({"name": name, "parent": {"id": BOX_FOLDER_ID}}).encode()
    body = b"".join([
        b"--" + boundary.encode() + b"\r\n",
        b'Content-Disposition: form-data; name="attributes"\r\n',
        b"Content-Type: application/json\r\n\r\n",
        attributes, b"\r\n",
        b"--" + boundary.encode() + b"\r\n",
        b'Content-Disposition: form-data; name="file"; filename="' + name.encode() + b'"\r\n',
        b"Content-Type: application/json\r\n\r\n",
        payload, b"\r\n",
        b"--" + boundary.encode() + b"--\r\n",
    ])
    req = urllib.request.Request(
        BOX_GATEWAY + "/upload/files/content", data=body, method="POST",
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(READ_CAP)
    except urllib.error.HTTPError as e:
        return e.code, e.read(READ_CAP)
    except Exception as e:
        return None, repr(e).encode("utf-8", "replace")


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


def drill_file(path):
    """Restore one dump, compare row counts with history, write the certificate."""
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
    with open(CERTIFICATE, "w") as f:
        json.dump(cert, f, indent=2)
    if not problems:
        with open(HISTORY, "w") as f:
            json.dump(tables, f)
    print(cert["verdict"], "; ".join(problems) or tables)
    return cert


def box_mode(file_id):
    """Fetch a Box file, drill it, upload the certificate back to Box."""
    try:
        data = download_box_file(file_id)
    except StepError as e:
        print("drill error: step=%s status=%s body=%r" % (e.step, e.status, e.body[:300]),
              file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "box-%s.sql" % file_id)
        with open(path, "wb") as f:
            f.write(data)
        drill_file(path)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = "certificate-%s-%s.json" % (stamp, file_id)
    with open(CERTIFICATE, "rb") as f:
        payload = f.read()
    status, body = upload_box_certificate(payload, name)
    if status is None or not 200 <= status < 300:
        print("drill error: step=upload status=%s body=%r" % (status, body[:300]),
              file=sys.stderr)
        return 1
    print("uploaded", name)
    return 0


def main(argv):
    if len(argv) != 2:
        print("usage: drill.py <dump.sql | box file id>", file=sys.stderr)
        return 2
    arg = argv[1]
    if BOX_GATEWAY and BOX_FOLDER_ID and arg.isdigit():
        return box_mode(arg)
    drill_file(arg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
