from app import app


def test_home():
    client = app.test_client()

    response = client.get("/")

    assert response.status_code == 200
    assert response.get_json() == {
        "service": "RelayDesk",
        "status": "running",
        "version": "1.0.0"
    }


def test_health():
    client = app.test_client()

    response = client.get("/health")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "healthy"
    }


from app import create_app


def test_create_ticket():
    client = create_app({"TESTING": True}).test_client()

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


def test_list_tickets():
    client = create_app({"TESTING": True}).test_client()

    response = client.get("/api/tickets")

    assert response.status_code == 200
    assert response.get_json() == {
        "tickets": [],
        "count": 0,
    }

    client.post(
        "/api/tickets",
        json={
            "title": "Network outage",
            "description": "Office internet is unavailable",
        },
    )

    response = client.get("/api/tickets")

    assert response.status_code == 200
    assert response.get_json()["count"] == 1


def test_get_ticket_by_id():
    client = create_app({"TESTING": True}).test_client()

    created = client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    ).get_json()

    response = client.get(f"/api/tickets/{created['id']}")

    assert response.status_code == 200
    assert response.get_json() == created


def test_invalid_ticket():
    client = create_app({"TESTING": True}).test_client()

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


def test_ticket_not_found():
    client = create_app({"TESTING": True}).test_client()

    response = client.get("/api/tickets/nonexistent-ticket")

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }
