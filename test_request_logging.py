import json

from app import create_app, init_db


def test_request_log_correlates_without_credentials(tmp_path, monkeypatch):
    log = tmp_path / "requests.jsonl"
    monkeypatch.setenv("RELAYDESK_REQUEST_LOG", str(log))
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    application = create_app({
        "TESTING": True,
        "DATABASE_BACKEND": "sqlite",
        "DATABASE": str(tmp_path / "test.db"),
    })
    with application.app_context():
        init_db()
    with application.test_client() as client:
        ready = client.get("/ready?token=private-query",
                           headers={"Authorization": "Bearer private-header"})
        missing = client.get("/__relaydesk_log_check__")
    raw = log.read_text(encoding="utf-8")
    assert "private-query" not in raw and "private-header" not in raw
    assert "__relaydesk_log_check__" not in raw
    events = [json.loads(line) for line in raw.splitlines()]
    assert [(e["request_id"], e["status"], e["route"]) for e in events] == [
        (ready.headers["X-Request-ID"], 200, "/ready"),
        (missing.headers["X-Request-ID"], 404, "unmatched"),
    ]
