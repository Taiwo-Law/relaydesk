"""Check a fresh local request in both Tempo and Loki using the Grafana proxy."""
import json
from urllib.parse import urlencode
from urllib.request import urlopen

from verify_logs import APP, PROXY, grafana, wait

TEMPO = "/api/datasources/proxy/uid/relaydesk-tempo"


def trace_matches(payload, request_id):
    spans = []
    for batch in payload.get("batches", payload.get("resourceSpans", [])):
        for scope in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
            spans.extend(scope.get("spans", []))
    for http in spans:
        if http.get("name") != "GET /ready" or not http.get("spanId"):
            continue
        attrs = {a["key"]: a["value"].get("stringValue") for a in http.get("attributes", [])}
        if attrs.get("relaydesk.request_id") != request_id:
            continue
        return any(s.get("name") == "db.readiness" and
                   s.get("parentSpanId") == http["spanId"] for s in spans)
    return False


def log_matches(trace_id, request_id):
    query = '{service_name="relaydesk"} |= "' + trace_id + '"'
    result = grafana(PROXY + "?" + urlencode({"query": query, "since": "10m"}))
    for stream in result["data"]["result"]:
        for _, line in stream["values"]:
            event = json.loads(line)
            if event.get("trace_id") == trace_id and event.get("request_id") == request_id:
                return True
    return False


if __name__ == "__main__":
    wait("Tempo data source", lambda: grafana("/api/datasources/uid/relaydesk-tempo"))
    wait("Tempo API via Grafana", lambda: isinstance(grafana(TEMPO + "/api/search/tags"), dict))
    with urlopen(APP + "/ready", timeout=8) as response:
        tid = response.headers.get("X-Trace-ID")
        rid = response.headers.get("X-Request-ID")
    if not tid or not rid:
        raise SystemExit("Missing trace or request ID. Rebuild app with compose.tracing.yaml.")
    print("Trace ID", tid)
    wait("HTTP request and child database span", lambda: trace_matches(
        grafana(TEMPO + "/api/traces/" + tid), rid))
    wait("Matching request and trace IDs in Loki", lambda: log_matches(tid, rid))
