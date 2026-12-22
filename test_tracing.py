import json

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBased, ALWAYS_ON
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app import create_app, init_db


@pytest.fixture
def traced(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAYDESK_METRICS_ENABLED", "1")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=ParentBased(ALWAYS_ON))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    application = create_app({"TESTING": True, "TRACE_PROVIDER": provider,
                              "DATABASE": str(tmp_path / "traced.db")})
    try:
        yield application, exporter
    finally:
        provider.shutdown()


def test_trace_links_request_log_and_database(traced, capsys):
    application, exporter = traced
    with application.app_context():
        init_db()
    tid = "1" * 32
    result = application.test_client().get("/ready?key=private-query", headers={
        "traceparent": f"00-{tid}-2222222222222222-01",
        "Authorization": "Bearer private-credential",
    })
    assert result.status_code == 200
    assert result.headers["X-Trace-ID"] == tid
    db, http = exporter.get_finished_spans()
    assert http.context.trace_id == db.context.trace_id == int(tid, 16)
    assert http.parent.span_id == int("2" * 16, 16)
    assert db.parent.span_id == http.context.span_id
    assert db.name == "db.readiness"
    assert http.name == "GET /ready"
    log = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert log["trace_id"] == tid
    assert log["request_id"] == http.attributes["relaydesk.request_id"]
    for secret in ("private-query", "private-credential", "SELECT "):
        assert secret not in http.to_json() + db.to_json()


def test_database_failure_has_no_exception_details(traced):
    application, exporter = traced
    assert application.test_client().get("/ready").status_code == 503
    db, http = exporter.get_finished_spans()
    for span in (db, http):
        assert span.status.status_code == StatusCode.ERROR
        assert not span.events
        assert span.status.description is None


def test_metrics_and_disabled_tracing(traced):
    application, exporter = traced
    assert application.test_client().get("/metrics").status_code == 200
    assert not exporter.get_finished_spans()
    plain = create_app({"TESTING": True})
    assert "X-Trace-ID" not in plain.test_client().get("/health").headers


def test_unmatched_trace_omits_raw_path(traced):
    application, exporter = traced
    response = application.test_client().get("/secret-path")
    assert response.status_code == 404
    span, = exporter.get_finished_spans()
    assert span.name == "GET unmatched"
    assert "secret-path" not in span.to_json()
