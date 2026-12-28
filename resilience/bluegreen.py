"""Local parallel deployment and automatic traffic rollback drill."""
from collections import Counter
import json
import os
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError

from run import HERE, HTTP, Lab, docker, wait


def sample(base, path):
    try:
        try:
            response = HTTP.open(base + path, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return (response.status, response.headers.get("X-RelayDesk-Color"),
                    json.load(response).get("status"))
    except (OSError, ValueError, AttributeError, HTTPException):
        return 0, None, None


def ready(base, color):
    return (sample(base, "/health") == (200, color, "healthy")
            and sample(base, "/ready") == (200, color, "ready"))


def route_config(color):
    service = {"blue": "app", "green": "green"}[color]
    return f"""server {{
    listen 80;
    location / {{
        proxy_connect_timeout 2s;
        proxy_read_timeout 5s;
        proxy_pass http://{service}:5000;
    }}
}}
"""


class BlueGreen(Lab):
    def compose(self, *args, **kwargs):
        return docker("compose", "-p", self.project, "-f", "compose.yaml",
                      "-f", "bluegreen.yaml", *args, **kwargs)

    def address(self, service, port):
        address = self.compose("port", service, port)
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Expected local port binding")
        return "http://" + address

    def switch(self, color):
        self.compose("exec", "-T", "proxy", "sh", "-ec",
                     "cd /etc/nginx/conf.d && cat > next.tmp && "
                     "mv next.tmp default.conf && nginx -t && nginx -s reload",
                     sql=route_config(color))
        wait("proxy serving " + color, lambda: ready(self.proxy, color), 30)
        self.event("route verified", backend=color)

    def observe(self, stop, counts):
        while not stop.is_set():
            code, color, status = sample(self.proxy, "/health")
            valid = code == 200 and color in ("blue", "green") and status == "healthy"
            counts[color if valid else "errors"] += 1
            stop.wait(0.2)

    def monitor(self):
        failures = 0
        injected = 0
        for _ in range(20):
            result = sample(self.proxy, "/ready")
            if result == (200, "green", "ready"):
                failures = injected = 0
            else:
                failures += 1
                injected += int(result == (503, "green", "green-drill"))
                if failures == 3:
                    return injected == 3
            time.sleep(0.5)
        raise RuntimeError("Expected readiness failure was not detected")

    def exercise(self, case):
        self.proxy = self.address("proxy", "80")
        green = self.address("green", "5000")
        self.switch("blue")
        wait("green ready before promotion", lambda: ready(green, "green"), 45)
        stop, counts = threading.Event(), Counter()
        worker = threading.Thread(target=self.observe, args=(stop, counts), daemon=True)
        worker.start()
        try:
            wait("blue traffic", lambda: counts["blue"] >= 3, 15)
            try:
                self.switch("green")
                wait("green traffic", lambda: counts["green"] >= 3, 15)
                self.compose("exec", "-T", "green", "python", "-c",
                             "from pathlib import Path; Path('/tmp/bg-fault').touch()")
                expected = self.monitor()
                self.event("three consecutive readiness failures", injected=expected)
            finally:
                start = time.monotonic()
                if not ready(self.app, "blue"):
                    raise RuntimeError("Standby blue failed validation, rollback unsafe")
                self.switch("blue")
                elapsed = round(time.monotonic() - start, 3)
                before = counts["blue"]
                wait("blue traffic resumed", lambda: counts["blue"] >= before + 3, 15)
                self.event("traffic restored", seconds=elapsed)
            if not expected:
                raise RuntimeError("Unexpected failure triggered rollback")
            if self.compose("ps", "-q", "db") != self.db_id:
                raise RuntimeError("Database container changed")
            if self.compose("ps", "-q", "app") != self.app_id:
                raise RuntimeError("Blue container changed")
            wait("blue monitoring healthy", self.baseline, 45)
        finally:
            stop.set()
            worker.join(6)
            self.event("proxy health samples", blue=counts["blue"],
                       green=counts["green"], errors=counts["errors"])
        if counts["errors"] or worker.is_alive():
            raise RuntimeError("Health sampling failed during the drill")


def main():
    endpoint = os.environ.get("DOCKER_HOST") or docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("npipe://", "unix://")) or os.environ.get("DOCKER_CONTEXT"):
        raise SystemExit("Use local Docker Desktop without a DOCKER_CONTEXT override")
    lab = BlueGreen()
    tag = "relaydesk-lab:" + lab.project + "-bluegreen"
    os.environ["RD_BG_IMAGE"] = tag
    print("Building", tag, flush=True)
    docker("build", "-t", tag, str(HERE.parent), timeout=600)
    try:
        lab.run(("blue-green",))
    finally:
        docker("image", "rm", tag)


if __name__ == "__main__":
    main()
