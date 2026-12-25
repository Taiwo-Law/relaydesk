"""Run isolated local RelayDesk recovery drills. Requires Docker Compose v2."""
import argparse
import ast
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

HERE = Path(__file__).resolve().parent
HTTP = build_opener(ProxyHandler({}))
CASES = ("restart", "database", "network", "alert")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def baseline_sql():
    # Only read the frozen SQL literal. The normal Alembic environment
    # points at the developer's database and must never run in this lab.
    path = HERE.parent / "migrations" / "versions" / "0001_relaydesk.py"
    for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "DDL"):
            statements = ast.literal_eval(node.value)
            if (isinstance(statements, (tuple, list)) and statements
                    and all(isinstance(stmt, str) for stmt in statements)):
                return ";\n".join(stmt.strip().rstrip(";") for stmt in statements) + ";\n"
    raise RuntimeError("Missing frozen DDL in " + str(path))


def docker(*args, timeout=90, sql=None):
    result = subprocess.run(["docker", *args], cwd=HERE, capture_output=True,
                            input=sql, text=True, errors="replace", timeout=timeout)
    if result.returncode:
        details = (result.stdout + "\n" + result.stderr).strip()
        secret = os.environ.get("DRILL_ENV")
        if secret and Path(secret).is_file():
            for line in Path(secret).read_text().splitlines():
                if line.startswith("POSTGRES_PASSWORD="):
                    details = details.replace(line.split("=", 1)[1], "[redacted]")
        raise RuntimeError(f"Docker failed ({result.returncode}): {' '.join(args)}\n"
                           + details[-3000:])
    return result.stdout.strip()


def get(base, path):
    try:
        with HTTP.open(base + path, timeout=4) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            try:
                return error.code, json.load(error)
            except ValueError:
                return error.code, {}
    except (URLError, TimeoutError, ConnectionError, HTTPException, ValueError):
        return 0, {}


def wait(label, test, seconds=60):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        if test():
            print("PASS", label, flush=True)
            return
        time.sleep(1)
    raise RuntimeError(f"Timed out waiting for {label} after {seconds}s")


class Lab:
    def __init__(self):
        self.project = "rdlab" + secrets.token_hex(6)
        self.events = []
        self.report = Path.home() / "RelayDesk-reports" / (self.project + ".json")

    def compose(self, *args, **kwargs):
        return docker("compose", "-p", self.project, "-f", "compose.yaml", *args, **kwargs)

    def event(self, name, **fields):
        self.events.append(dict(time=utc(), event=name, **fields))
        print(name, fields, flush=True)
        self.report.write_text(json.dumps(dict(project=self.project, events=self.events),
                                          indent=2), encoding="utf-8")

    def query(self, expression):
        code, body = get(self.prom, "/api/v1/query?" + urlencode({"query": expression}))
        rows = body.get("data", {}).get("result", []) if code == 200 else []
        return rows[0]["value"][1] if len(rows) == 1 else None

    def alert(self):
        code, body = get(self.prom, "/api/v1/rules")
        if code == 200:
            for group in body["data"]["groups"]:
                for rule in group["rules"]:
                    if rule["name"] == "RelayDeskScrapeDown" and rule["health"] == "ok":
                        return rule["state"]
        return None

    def healthy(self):
        return (get(self.app, "/health") == (200, {"status": "healthy"})
                and get(self.app, "/ready") == (200, {"status": "ready"}))

    def recovered(self):
        # RestartCount can advance before Docker publishes the new host port.
        raw = docker("inspect", "-f",
                     '{{.State.Status}} {{json (index .NetworkSettings.Ports "5000/tcp")}}',
                     self.app_id, timeout=8)
        state, _, data = raw.partition(" ")
        bindings = json.loads(data) or []
        self.last_http = {"container": state, "bindings": bindings}
        if state != "running" or not bindings:
            return False
        if len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
            raise RuntimeError("Unexpected app binding, expected loopback only")
        port = int(bindings[0]["HostPort"])
        if not 1 <= port <= 65535:
            return False
        url = f"http://127.0.0.1:{port}"
        if url != self.app:
            self.event("app port changed", previous=self.app, current=url)
            self.app = url
        health = get(url, "/health")
        ready = get(url, "/ready")
        for key, (code, body) in (("health", health), ("ready", ready)):
            self.last_http[key] = {"code": code, "status": body.get("status")
                                   if isinstance(body, dict) else None}
        return health == (200, {"status": "healthy"}) and ready == (200, {"status": "ready"})

    def probe(self):
        return self.query('probe_success{job="relaydesk-readiness"}')

    def baseline(self):
        return (self.healthy() and self.probe() == "1"
                and self.query('up{job="relaydesk"}') == "1"
                and self.alert() == "inactive")

    def degraded(self):
        return (get(self.app, "/health") == (200, {"status": "healthy"})
                and get(self.app, "/ready") == (503, {"status": "unavailable"})
                and self.probe() == "0")

    def setup(self):
        self.compose("up", "-d", "--wait", "db", timeout=180)
        self.compose("exec", "-T", "db", "psql", "-X", "-U", "relaydesk_dev",
                     "-d", "relaydesk", "-v", "ON_ERROR_STOP=1", "--single-transaction",
                     "-f", "-", sql=baseline_sql())
        self.event("lab schema initialized")
        self.compose("up", "-d", timeout=240)
        self.compose("exec", "-T", "app", "python", "-m", "flask", "--app", "app", "db-check")
        self.event("app database check passed")
        self.app = "http://" + self.compose("port", "app", "5000")
        self.prom = "http://" + self.compose("port", "prometheus", "9090")
        if not all(x.startswith("http://127.0.0.1:") for x in (self.app, self.prom)):
            raise RuntimeError("Expected local port bindings")
        self.app_id = self.compose("ps", "-q", "app")
        self.db_id = self.compose("ps", "-q", "db")
        wait("initial HTTP, Prometheus, probe and alert checks", self.baseline, 90)

    def restarts(self):
        return int(docker("inspect", "-f", "{{.RestartCount}}", self.app_id))

    def exercise(self, case):
        wait("healthy baseline", self.baseline)
        self.event("begin", case=case)
        if case == "restart":
            before = self.restarts()
            # Terminate the server process inside the disposable container.
            # Docker's restart policy handles this exit without a start command.
            start = time.monotonic()
            self.compose("exec", "-T", "app", "python", "-c",
                         "import subprocess,sys; subprocess.Popen([sys.executable,'-c',"
                         "'import os,time; time.sleep(1); os.kill(1,15)'],"
                         "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)")
            wait("Docker restarted the app", lambda: self.restarts() > before)
            self.event("Docker restart observed", restart_count=self.restarts())
        elif case == "alert":
            self.compose("stop", "-t", "10", "app")
            wait("failed probe and firing scrape alert",
                 lambda: self.probe() == "0" and self.alert() == "firing", 110)
            self.event("RelayDeskScrapeDown firing", probe_success=0)
            start = time.monotonic()
            self.compose("start", "app")
        else:
            network = self.project + "_default"
            if case == "database":
                self.compose("stop", "-t", "30", "db")
            else:
                docker("network", "disconnect", network, self.db_id)
            wait("live app, unavailable database and failed probe", self.degraded)
            self.event("dependency failure detected", health=200, ready=503, probe_success=0)
            start = time.monotonic()
            if case == "database":
                self.compose("start", "db")
            else:
                docker("network", "connect", "--alias", "db", network, self.db_id)
        self.last_http = {}
        try:
            wait("HTTP health and readiness restored", self.recovered, 90)
        except Exception:
            self.event("recovery diagnostics", case=case, **self.last_http)
            for name, check in (("probe", self.probe), ("alert", self.alert),
                                ("restart_count", self.restarts)):
                try:
                    self.event("diagnostic", check=name, value=check())
                except Exception as error:
                    self.event("diagnostic unavailable", check=name, reason=str(error))
            raise
        elapsed = round(time.monotonic() - start, 3)
        self.event("HTTP recovered", case=case, seconds=elapsed)
        wait("probe successful and scrape alert inactive", self.baseline, 90)
        self.event("passed", case=case, monitoring_seconds=round(time.monotonic() - start, 3))

    def run(self, cases):
        self.report.parent.mkdir(exist_ok=True)
        print("Report:", self.report, flush=True)
        with tempfile.TemporaryDirectory(prefix=self.project) as folder:
            env = Path(folder) / "postgres.env"
            env.write_text("POSTGRES_DB=relaydesk\nPOSTGRES_USER=relaydesk_dev\n"
                           "POSTGRES_PASSWORD=" + secrets.token_hex(24) + "\n", encoding="ascii")
            os.environ["DRILL_ENV"] = env.as_posix()
            self.compose("config", "--quiet")
            self.event("starting", cases=cases)
            try:
                self.setup()
                for case in cases:
                    self.exercise(case)
            except BaseException as exc:
                self.event("failed", reason=str(exc) or type(exc).__name__)
                raise
            finally:
                try:
                    self.compose("down", "--volumes", "--timeout", "10", timeout=120)
                except BaseException:
                    self.event("cleanup failed", project=self.project)
                    raise
                self.event("disposable stack removed")
            self.event("all requested checks passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=(*CASES, "all"), default="all")
    args = parser.parse_args()
    endpoint = os.environ.get("DOCKER_HOST") or docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("npipe://", "unix://")):
        raise SystemExit("Select a local Docker Desktop context first.")
    docker("image", "inspect", "--format", "{{.Id}}", "relaydesk:local")
    Lab().run(CASES if args.case == "all" else (args.case,))


if __name__ == "__main__":
    main()
