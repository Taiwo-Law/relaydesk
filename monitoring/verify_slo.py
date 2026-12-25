"""Read-only check of the live probe, rule groups and Grafana provisioning."""
import math
from urllib.parse import urlencode
from urllib.request import urlopen
import json
from verify_logs import grafana, wait


def prom(path):
    with urlopen("http://127.0.0.1:9090/api/v1/" + path, timeout=8) as r:
        return json.load(r)["data"]


def value(expr):
    rows = prom("query?" + urlencode({"query": expr}))["result"]
    return float(rows[0]["value"][1]) if rows else None


def evaluated():
    groups = [g for g in prom("rules")["groups"] if g["name"].startswith("relaydesk-slo-")]
    rules = [r for g in groups for r in g["rules"]]
    for rule in rules:
        if rule.get("lastError"):
            raise SystemExit(rule["name"] + " " + rule["lastError"])
    return len(groups) == 2 and len(rules) == 19 and all(r["health"] == "ok" for r in rules)


if __name__ == "__main__":
    wait("Readiness probe returned HTTP 200 and ready JSON",
         lambda: value('probe_success{job="relaydesk-readiness"}') == 1)
    wait("Both SLO rule groups evaluated", evaluated)
    wait("Readiness history available", lambda: value("relaydesk:availability_30d") is not None)
    wait("Grafana reliability dashboard", lambda: len(
        grafana("/api/dashboards/uid/relaydesk-slo")["dashboard"]["panels"]) == 9)
    for metric in ("probe_coverage_30d", "availability_30d", "availability_budget_remaining",
                   "latency_30d", "latency_budget_remaining"):
        result = value("relaydesk:" + metric)
        if result is None:
            print(metric, "No data yet")
        elif not math.isfinite(result):
            raise SystemExit("Invalid result for " + metric)
        else:
            print(metric, f"{result:.4%}")
    print("http://127.0.0.1:3000/d/relaydesk-slo/relaydesk-reliability")
