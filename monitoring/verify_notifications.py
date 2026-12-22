"""Exercise local email delivery with an intentional RelayDesk app outage."""
import json
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose"]
for name in ("postgres", "app", "metrics", "monitoring"):
    COMPOSE.extend(["-f", f"compose.{name}.yaml"])


def request(port, path):
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=4) as response:
        return json.load(response)


def wait_for(label, check, seconds=60):
    deadline = time.monotonic() + seconds
    reason = "condition not met"
    while time.monotonic() < deadline:
        try:
            if check():
                print("PASS", label, flush=True)
                return
        except (URLError, TimeoutError, ConnectionError) as exc:
            reason = str(exc)
        time.sleep(3)
    raise RuntimeError(f"{label} timed out ({reason})")


def inbox():
    return request(8025, "/api/v1/messages")["messages"]


def healthy():
    if request(5000, "/ready").get("status") != "ready":
        return False
    data = request(9090, "/api/v1/rules")["data"]
    return any(
        rule["name"] == "RelayDeskScrapeDown"
        and rule["health"] == "ok" and rule["state"] == "inactive"
        for group in data["groups"] for rule in group["rules"]
    )


def connected():
    request(9093, "/api/v2/status")
    targets = request(9090, "/api/v1/alertmanagers")["data"]
    return any("://alertmanager:9093/" in item["url"]
               for item in targets["activeAlertmanagers"])


def compose(action):
    subprocess.run([*COMPOSE, action, "app"], check=True, cwd=ROOT)


def expect_email(state, previous, seconds):
    subject = f"[{state}] RelayDeskScrapeDown"
    wait_for(subject, lambda: any(
        item["ID"] not in previous and item["Subject"] == subject
        for item in inbox()
    ), seconds)


def main():
    wait_for("Alertmanager connected", connected)
    wait_for("RelayDesk ready and rule inactive", healthy)
    previous = {item["ID"] for item in inbox()}
    print("Stopping local app for the notification test", flush=True)
    try:
        compose("stop")
        expect_email("FIRING", previous, 150)
        previous.update(item["ID"] for item in inbox())
    finally:
        compose("start")
        wait_for("RelayDesk ready and rule inactive after restart", healthy)
    expect_email("RESOLVED", previous, 90)


if __name__ == "__main__":
    main()
