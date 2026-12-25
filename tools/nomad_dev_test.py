import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ADDR = "http://127.0.0.1:4646"
POLICIES = {"nomad.token": "ahost-policy.hcl", "nomad-submit.token": "ahost-submit-policy.hcl"}


def call(method: str, path: str, body: dict | None = None, token: str = "") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ADDR + path, data=data, method=method, headers={"X-Nomad-Token": token})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def bootstrap() -> str:
    for _ in range(100):
        try:
            return call("POST", "/v1/acl/bootstrap")["SecretID"]
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    raise SystemExit("the Nomad dev agent did not come up")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: nomad_dev_test.py <nomad binary>", file=sys.stderr)
        return 2
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 4646)) == 0:
            print(f"something already listens at {ADDR}", file=sys.stderr)
            return 1
    with tempfile.TemporaryDirectory(prefix="ahost-nomad-") as tmp:
        config = Path(tmp) / "acl.hcl"
        config.write_text("acl {\n  enabled = true\n}\n")
        with (Path(tmp) / "agent.log").open("wb") as log:
            agent = subprocess.Popen(
                [sys.argv[1], "agent", "-dev", "-bind", "127.0.0.1", "-config", str(config)],
                stdout=log,
                stderr=log,
                cwd=tmp,
            )
        try:
            management = bootstrap()
            for file, source in POLICIES.items():
                name = source.removesuffix(".hcl")
                rules = (REPO / "deploy" / "nomad" / source).read_text()
                call("POST", f"/v1/acl/policy/{name}", {"Name": name, "Rules": rules}, management)
                body = {"Name": name, "Type": "client", "Policies": [name]}
                path = Path(tmp) / file
                path.touch(0o600)
                path.write_text(call("POST", "/v1/acl/token", body, management)["SecretID"])
            env = os.environ | {"AHOST_TEST_NOMAD": ADDR, "AHOST_TEST_NOMAD_TOKENS": tmp}
            env.pop("NOMAD_TOKEN", None)
            tests = [sys.executable, "-m", "pytest", "-v", "tests/test_nomad_dev.py"]
            return subprocess.run(tests, cwd=REPO, env=env, check=False).returncode
        finally:
            agent.terminate()
            agent.wait(30)


if __name__ == "__main__":
    sys.exit(main())
