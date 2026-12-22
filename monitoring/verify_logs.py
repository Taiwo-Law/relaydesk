"""Check fresh HTTP requests through the local Grafana-to-Loki connection."""
import base64
import json
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

GRAFANA = "http://127.0.0.1:3000"
APP = "http://127.0.0.1:5000"
DASHBOARD = "/api/dashboards/uid/relaydesk-logs"
PROXY = "/api/datasources/proxy/uid/relaydesk-loki/loki/api/v1/query_range"


def grafana(path):
    password = (Path.home() / ".relaydesk" / "grafana-password").read_text().strip()
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    req = Request(GRAFANA + path, headers={"Authorization": "Basic " + token})
    with urlopen(req, timeout=6) as response:
        return json.load(response)


def wait(label, check):
    end = time.monotonic() + 120
    reason = "no matching data yet"
    while time.monotonic() < end:
        try:
            result = check()
            if result:
                print("PASS", label, flush=True)
                return result
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise SystemExit("Check Grafana admin credentials") from exc
            reason = str(exc)
        except (URLError, TimeoutError, ConnectionError) as exc:
            reason = str(exc)
        time.sleep(3)
    raise SystemExit(f"{label} timed out ({reason}). Check Compose logs for app, alloy and loki.")


def probe(path, expected):
    try:
        response = urlopen(APP + path, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        rid = response.headers.get("X-Request-ID")
        if response.status != expected or not rid:
            raise SystemExit(f"Unexpected response for {path} ({response.status})")
        return rid


def find_events(expected):
    selector = '{service_name="relaydesk",environment="local"}'
    query = selector + ' |~ "' + '|'.join(expected) + '"'
    data = grafana(PROXY + "?" + urlencode({"query": query, "since": "10m"}))
    found = {}
    for stream in data["data"]["result"]:
        for _, line in stream["values"]:
            event = json.loads(line)
            if event.get("event") == "http_request":
                found[event["request_id"]] = event["status"]
    return all(found.get(key) == code for key, code in expected.items())


if __name__ == "__main__":
    board = wait("Grafana logs dashboard", lambda: grafana(DASHBOARD))
    ids = {probe("/ready", 200): 200, probe("/__relaydesk_log_check__", 404): 404}
    wait("HTTP 200 and 404 matched by request ID in Loki via Grafana",
         lambda: find_events(ids))
    print(GRAFANA + board["meta"]["url"])
