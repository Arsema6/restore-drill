"""Runs on drill-clean. Usage: python3 drill.py backup.sql
Set GATEWAY (Custom API connector URL) and CHECKPOINT to use drill-dirty.
Without GATEWAY it runs verify.py locally, for testing with trusted files only."""
import datetime, hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request

GATEWAY = os.environ.get("GATEWAY", "").rstrip("/")
CHECKPOINT = os.environ.get("CHECKPOINT", "v1")
DIRTY = "/v1/sprites/drill-dirty"
HISTORY = "history.json"
MAX_DROP = 0.10
RESULT_PREFIX = "DRILL_RESULT "

def post(path, body=b""):
    req = urllib.request.Request(GATEWAY + path, data=body, method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read(100_000).decode("utf-8", "replace")

def run_dirty(data):
    if not GATEWAY:
        with tempfile.TemporaryDirectory() as tmp:
            dump = os.path.join(tmp, "dump.sql")
            with open(dump, "wb") as f:
                f.write(data)
            return subprocess.run([sys.executable, "verify.py", dump],
                                  capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
    post(f"{DIRTY}/checkpoints/{CHECKPOINT}/restore")
    time.sleep(10)  # restore is asynchronous
    query = urllib.parse.urlencode([("cmd", "python3"), ("cmd", "/home/sprite/verify.py"),
                                    ("stdin", "true")])
    return post(f"{DIRTY}/exec?{query}", data)

def parse(output):
    """Dirty output is untrusted: accept only table names and counts."""
    found = [line[len(RESULT_PREFIX):] for line in output.splitlines()
             if line.startswith(RESULT_PREFIX)]
    if len(found) != 1:
        raise ValueError("no single result")
    result = json.loads(found[0])
    tables = result["tables"]
    if type(result["ok"]) is not bool or not all(
            re.fullmatch(r"[A-Za-z0-9_]{1,64}", k) and type(v) is int and v >= 0
            for k, v in tables.items()):
        raise ValueError("bad shape")
    return result["ok"], tables

def main(path):
    with open(path, "rb") as f:
        data = f.read()
    history = json.load(open(HISTORY)) if os.path.exists(HISTORY) else {}
    try:
        ok, tables = parse(run_dirty(data))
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
