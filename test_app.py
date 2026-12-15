
import pytest

from app import create_app, init_db


@pytest.fixture
def app(tmp_path):
    application = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test.db"),
    })

    with application.app_context():
        init_db()

    return application


@pytest.fixture
def client(app):
    return app.test_client()


def test_home(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.get_json() == {
        "service": "RelayDesk",
        "status": "running",
        "version": "1.0.0",
    }


def test_health(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "healthy"
    }


def test_create_ticket(client):
    response = client.post(
        "/api/tickets",
        json={
            "title": "Printer offline",
            "description": "Office printer is unavailable",
        },
    )

    assert response.status_code == 201

    ticket = response.get_json()

    assert ticket["title"] == "Printer offline"
    assert ticket["description"] == "Office printer is unavailable"
    assert ticket["status"] == "open"
    assert "id" in ticket
    assert response.headers["Location"] == f"/api/tickets/{ticket['id']}"


def test_list_tickets(client):
    response = client.get("/api/tickets")

    assert response.status_code == 200
    assert response.get_json() == {
        "tickets": [],
        "count": 0,
    }

    created = client.post(
        "/api/tickets",
        json={
            "title": "Network outage",
            "description": "Office internet is unavailable",
        },
    )

    assert created.status_code == 201

    response = client.get("/api/tickets")

    assert response.status_code == 200
    assert response.get_json()["count"] == 1
    assert response.get_json()["tickets"] == [created.get_json()]


def test_get_ticket_by_id(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    )

    assert created.status_code == 201

    ticket = created.get_json()

    response = client.get(f"/api/tickets/{ticket['id']}")

    assert response.status_code == 200
    assert response.get_json() == ticket


def test_invalid_ticket(client):
    invalid_payloads = [
        {},
        {"title": "", "description": "Test"},
        {"title": "Printer issue", "description": ""},
        {"title": 123, "description": "Test"},
        {"title": "x" * 121, "description": "Test"},
        {"title": "Test", "description": "x" * 2001},
    ]

    for payload in invalid_payloads:
        response = client.post("/api/tickets", json=payload)

        assert response.status_code == 400
        assert "error" in response.get_json()

    assert client.get("/api/tickets").get_json()["count"] == 0


def test_ticket_not_found(client):
    response = client.get("/api/tickets/nonexistent-ticket")

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_ticket_persistence(app, client):
    response = client.post(
        "/api/tickets",
        json={
            "title": "Persistence test",
            "description": "Ticket must survive application restart",
        },
    )

    assert response.status_code == 201

    ticket = response.get_json()

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    restarted_client = restarted_app.test_client()

    response = restarted_client.get(
        f"/api/tickets/{ticket['id']}"
    )

    assert response.status_code == 200
    assert response.get_json() == ticket
