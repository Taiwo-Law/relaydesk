"""Run a weighted NGINX rollout and a separate failing canary in the lab."""
import os
import secrets
import time
from collections import Counter

from bluegreen import BlueGreen, ready, sample
from run import HERE, docker, get, wait

STAGES = (10, 25, 50, 100)


class CanaryRejected(RuntimeError):
    pass


def config(percent, generation):
    if percent not in (0, *STAGES) or not generation.isalnum():
        raise ValueError("Invalid rollout configuration")
    peers = []
    for service, weight in (("app", 100 - percent), ("green", percent)):
        if weight:
            peers.append(f"    server {service}:5000 weight={weight} max_fails=0;")
    return f"""upstream relaydesk {{
    zone rollout_{generation} 128k;
{chr(10).join(peers)}
}}
server {{
    listen 80;
    location = /__stage {{
        default_type application/json;
        return 200 '{{"generation":"{generation}"}}';
    }}
    location / {{
        proxy_connect_timeout 2s;
        proxy_read_timeout 5s;
        proxy_next_upstream off;
        proxy_pass http://relaydesk;
    }}
}}
"""


class Canary(BlueGreen):
    def route(self, percent):
        generation = secrets.token_hex(6)
        self.compose("exec", "-T", "proxy", "sh", "-ec",
                     "cd /etc/nginx/conf.d && cat > next.tmp && "
                     "mv next.tmp default.conf && nginx -t && nginx -s reload",
                     sql=config(percent, generation))
        wait(f"NGINX loaded {percent}% green", lambda: get(self.proxy, "/__stage")
             == (200, {"generation": generation}), 20)

    def measure(self, percent, phase):
        counts = Counter()
        for _ in range(100):
            code, color, status = sample(self.proxy, "/health")
            if code != 200 or status != "healthy" or color not in ("blue", "green"):
                self.event("health sample failed", phase=phase, target=percent, code=code)
                raise RuntimeError("Unhealthy or unidentified backend")
            counts[color] += 1
        self.event("traffic measured", phase=phase, target=percent,
                   blue=counts["blue"], green=counts["green"])
        tolerance = 0 if percent in (0, 100) else 2
        if abs(counts["green"] - percent) > tolerance:
            raise RuntimeError("Observed traffic outside allowed range")

    def gate(self):
        bad = good = 0
        for _ in range(60):
            result = sample(self.proxy, "/ready")
            if result == (200, "blue", "ready"):
                continue
            if result == (200, "green", "ready"):
                good += 1
                bad = 0
                if good == 3:
                    return
            elif result == (503, "green", "green-drill"):
                bad += 1
                good = 0
                if bad == 3:
                    raise CanaryRejected("Three consecutive green readiness failures")
            else:
                raise RuntimeError(f"Unexpected readiness result: {result}")
        raise RuntimeError("Insufficient consistent green readiness samples")

    def restore(self, reason):
        start = time.monotonic()
        if not ready(self.app, "blue"):
            raise RuntimeError("Blue standby unhealthy. Cannot safely restore traffic.")
        self.route(0)
        wait("blue ready through proxy", lambda: ready(self.proxy, "blue"), 20)
        seconds = round(time.monotonic() - start, 3)
        self.measure(0, reason)
        self.event("blue restored", reason=reason, seconds=seconds)

    def rollout(self, inject=False):
        phase = "failure" if inject else "healthy"
        try:
            for percent in STAGES:
                if not ready(self.green, "green") or not ready(self.app, "blue"):
                    raise RuntimeError("Pre-promotion checks failed")
                self.route(percent)
                self.measure(percent, phase)
                if inject and percent == 25:
                    self.compose("exec", "-T", "green", "python", "-c",
                                 "from pathlib import Path; Path('/tmp/bg-fault').touch()")
                    self.event("green fault injected", target=percent)
                self.gate()
                if inject and percent == 25:
                    raise RuntimeError("Fault went undetected")
                self.event("stage accepted", phase=phase, target=percent)
        except CanaryRejected:
            self.event("canary rejected", target=percent)
            self.restore("rollback")
            if not inject or percent != 25:
                raise
            return
        except Exception:
            self.restore("unexpected failure")
            raise
        self.restore("reset after healthy rollout")
        if inject:
            raise RuntimeError("Expected rollback did not occur")

    def exercise(self, case):
        self.proxy = self.address("proxy", "80")
        self.green = self.address("green", "5000")
        wait("green ready", lambda: ready(self.green, "green"), 45)
        self.restore("initial baseline")
        self.rollout()
        self.rollout(inject=True)
        if self.compose("ps", "-q", "db") != self.db_id:
            raise RuntimeError("Database identity changed")
        wait("blue monitoring healthy", self.baseline, 45)


def main():
    endpoint = os.environ.get("DOCKER_HOST") or docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("npipe://", "unix://")) or os.environ.get("DOCKER_CONTEXT"):
        raise SystemExit("Use local Docker Desktop without a DOCKER_CONTEXT override.")
    lab = Canary()
    tag = "relaydesk-lab:" + lab.project + "-canary"
    os.environ["RD_BG_IMAGE"] = tag
    print("Building", tag, flush=True)
    docker("build", "-t", tag, str(HERE.parent), timeout=600)
    try:
        lab.run(("canary",))
    finally:
        docker("image", "rm", tag)


if __name__ == "__main__":
    main()
