import sqlite3
import pytest

from app import create_app, init_db, get_db
from werkzeug.security import check_password_hash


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


def test_ticket_status_lifecycle(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Network outage",
            "description": "Internet connection unavailable",
        },
    )

    assert created.status_code == 201

    ticket_id = created.get_json()["id"]

    for status in ["in_progress", "resolved", "closed"]:
        response = client.patch(
            f"/api/tickets/{ticket_id}/status",
            json={"status": status},
        )

        assert response.status_code == 200
        assert response.get_json()["status"] == status

        stored = client.get(f"/api/tickets/{ticket_id}")

        assert stored.status_code == 200
        assert stored.get_json()["status"] == status


def test_invalid_ticket_status(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer not responding",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    for status in ["invalid", "", 123, None]:
        response = client.patch(
            f"/api/tickets/{ticket_id}/status",
            json={"status": status},
        )

        assert response.status_code == 400
        assert "error" in response.get_json()

    stored = client.get(f"/api/tickets/{ticket_id}")
    assert stored.get_json()["status"] == "open"


def test_invalid_status_transition(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "closed"},
    )

    assert response.status_code == 409

    stored = client.get(f"/api/tickets/{ticket_id}")

    assert stored.get_json()["status"] == "open"


def test_status_update_ticket_not_found(client):
    response = client.patch(
        "/api/tickets/nonexistent-ticket/status",
        json={"status": "in_progress"},
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_repeat_ticket_status(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Email issue",
            "description": "Unable to send email",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "open"},
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "open"


def test_status_persistence(app, client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Database issue",
            "description": "Database connection unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert response.status_code == 200

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = restarted_app.test_client().get(
        f"/api/tickets/{ticket_id}"
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "in_progress"


def test_default_ticket_priority(client):
    response = client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer not responding",
        },
    )

    assert response.status_code == 201
    assert response.get_json()["priority"] == "medium"


def test_valid_ticket_priorities(client):
    for priority in ["low", "medium", "high", "critical"]:
        response = client.post(
            "/api/tickets",
            json={
                "title": "Support request",
                "description": "Testing ticket priority",
                "priority": priority,
            },
        )

        assert response.status_code == 201

        ticket = response.get_json()
        assert ticket["priority"] == priority

        stored = client.get(f"/api/tickets/{ticket['id']}")

        assert stored.status_code == 200
        assert stored.get_json()["priority"] == priority


def test_invalid_ticket_priority(client):
    for priority in ["urgent", "", 123, None, [], {}]:
        response = client.post(
            "/api/tickets",
            json={
                "title": "Support request",
                "description": "Testing invalid priority",
                "priority": priority,
            },
        )

        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid ticket priority"

    assert client.get("/api/tickets").get_json()["count"] == 0


def test_priority_preserved_during_status_update(client):
    response = client.post(
        "/api/tickets",
        json={
            "title": "Server outage",
            "description": "Production server unavailable",
            "priority": "critical",
        },
    )

    assert response.status_code == 201
    ticket_id = response.get_json()["id"]

    updated = client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert updated.status_code == 200
    assert updated.get_json()["status"] == "in_progress"
    assert updated.get_json()["priority"] == "critical"

    stored = client.get(f"/api/tickets/{ticket_id}")

    assert stored.get_json()["priority"] == "critical"


def test_priority_schema_migration(tmp_path):
    database = tmp_path / "legacy.db"

    db = sqlite3.connect(database)

    try:
        db.execute("""
            CREATE TABLE tickets (
                id TEXT PRIMARY KEY NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
            )
        """)

        db.execute(
            """
            INSERT INTO tickets (id, title, description, status)
            VALUES (?, ?, ?, ?)
            """,
            (
                "legacy-ticket",
                "Existing ticket",
                "Created before migration",
                "open",
            ),
        )

        db.commit()
    finally:
        db.close()

    application = create_app({
        "TESTING": True,
        "DATABASE": str(database),
    })

    with application.app_context():
        init_db()
        init_db()

    client = application.test_client()

    response = client.get("/api/tickets/legacy-ticket")


    assert response.get_json() == {
        "id": "legacy-ticket",
        "title": "Existing ticket",
        "description": "Created before migration",
        "status": "open",
        "priority": "medium",
        "assigned_to": None,
    }


    assert client.get("/api/tickets").get_json()["count"] == 1

def test_ticket_priority_update(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Network issue",
            "description": "Unstable internet connection",
        },
    )

    assert created.status_code == 201
    ticket = created.get_json()
    ticket_id = ticket["id"]

    for priority in ["high", "critical", "low", "medium"]:
        response = client.patch(
            f"/api/tickets/{ticket_id}/priority",
            json={"priority": priority},
        )

        assert response.status_code == 200

        expected = {**ticket, "priority": priority}
        assert response.get_json() == expected

        stored = client.get(f"/api/tickets/{ticket_id}")

        assert stored.status_code == 200
        assert stored.get_json() == expected


def test_invalid_priority_update(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    for priority in ["urgent", "", 123, None, [], {}]:
        response = client.patch(
            f"/api/tickets/{ticket_id}/priority",
            json={"priority": priority},
        )

        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid ticket priority"

    stored = client.get(f"/api/tickets/{ticket_id}")

    assert stored.status_code == 200
    assert stored.get_json()["priority"] == "medium"


def test_priority_update_invalid_request(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Email issue",
            "description": "Email service unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json=["critical"],
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "A JSON object is required"

    response = client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json={},
    )

    assert response.status_code == 400

    stored = client.get(f"/api/tickets/{ticket_id}")
    assert stored.get_json()["priority"] == "medium"


def test_priority_update_ticket_not_found(client):
    response = client.patch(
        "/api/tickets/nonexistent-ticket/priority",
        json={"priority": "high"},
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_repeat_ticket_priority(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop running slowly",
            "priority": "high",
        },
    )

    assert created.status_code == 201
    ticket = created.get_json()

    response = client.patch(
        f"/api/tickets/{ticket['id']}/priority",
        json={"priority": "high"},
    )

    assert response.status_code == 200
    assert response.get_json() == ticket


def test_priority_update_persistence(app, client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Server issue",
            "description": "Server is unreachable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json={"priority": "critical"},
    )

    assert response.status_code == 200

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = restarted_app.test_client().get(
        f"/api/tickets/{ticket_id}"
    )

    assert response.status_code == 200
    assert response.get_json()["priority"] == "critical"


def test_default_ticket_assignment(client):
    response = client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer unavailable",
        },
    )

    assert response.status_code == 201
    assert response.get_json()["assigned_to"] is None


def test_ticket_assignment_lifecycle(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Network outage",
            "description": "Internet connection unavailable",
            "priority": "high",
        },
    )

    assert created.status_code == 201
    ticket = created.get_json()
    ticket_id = ticket["id"]

    for agent in ["agent-001", "agent-002", "agent-002", None]:
        response = client.patch(
            f"/api/tickets/{ticket_id}/assignment",
            json={"assigned_to": agent},
        )

        assert response.status_code == 200

        expected = {**ticket, "assigned_to": agent}
        assert response.get_json() == expected

        stored = client.get(f"/api/tickets/{ticket_id}")

        assert stored.status_code == 200
        assert stored.get_json() == expected


def test_invalid_ticket_assignment(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    for agent in ["", "   ", 123, True, [], {}, "x" * 101]:
        response = client.patch(
            f"/api/tickets/{ticket_id}/assignment",
            json={"assigned_to": agent},
        )

        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid agent identifier"

    stored = client.get(f"/api/tickets/{ticket_id}")

    assert stored.status_code == 200
    assert stored.get_json()["assigned_to"] is None


def test_assignment_invalid_request(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Email issue",
            "description": "Email service unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json=["agent-001"],
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "A JSON object is required"

    response = client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "assigned_to is required"


def test_assignment_ticket_not_found(client):
    response = client.patch(
        "/api/tickets/nonexistent-ticket/assignment",
        json={"assigned_to": "agent-001"},
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_assignment_persistence(app, client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Server issue",
            "description": "Server is unreachable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={"assigned_to": "agent-001"},
    )

    assert response.status_code == 200

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = restarted_app.test_client().get(
        f"/api/tickets/{ticket_id}"
    )

    assert response.status_code == 200
    assert response.get_json()["assigned_to"] == "agent-001"


def test_assignment_preserved_during_updates(client):
    created = client.post(
        "/api/tickets",
        json={
            "title": "Database outage",
            "description": "Database connection unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    assigned = client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={"assigned_to": "  agent-001  "},
    )

    assert assigned.status_code == 200
    assert assigned.get_json()["assigned_to"] == "agent-001"

    status_update = client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert status_update.status_code == 200
    assert status_update.get_json()["assigned_to"] == "agent-001"

    priority_update = client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json={"priority": "critical"},
    )

    assert priority_update.status_code == 200
    assert priority_update.get_json()["assigned_to"] == "agent-001"

    stored = client.get(f"/api/tickets/{ticket_id}")

    assert stored.status_code == 200
    assert stored.get_json()["assigned_to"] == "agent-001"
    assert stored.get_json()["status"] == "in_progress"
    assert stored.get_json()["priority"] == "critical"

def test_create_user_account(app):
    runner = app.test_cli_runner()
    password = "relaydesk-test-password"

    result = runner.invoke(
        args=[
            "create-user",
            "--username", "test-admin",
            "--role", "admin",
        ],
        input=f"{password}\n{password}\n",
    )

    assert result.exit_code == 0
    assert "created successfully" in result.output
    assert password not in result.output

    with app.app_context():
        user = get_db().execute(
            "SELECT * FROM users WHERE username = ?",
            ("test-admin",),
        ).fetchone()

        assert user is not None
        assert user["role"] == "admin"
        assert user["is_active"] == 1
        assert user["password_hash"] != password
        assert user["password_hash"].startswith("scrypt:")

        assert check_password_hash(
            user["password_hash"], password
        )

        assert not check_password_hash(
            user["password_hash"], "incorrect-password"
        )


def test_default_user_role(app):
    runner = app.test_cli_runner()
    password = "relaydesk-test-password"

    result = runner.invoke(
        args=[
            "create-user",
            "--username", "test-requester",
        ],
        input=f"{password}\n{password}\n",
    )

    assert result.exit_code == 0

    with app.app_context():
        user = get_db().execute(
            "SELECT role FROM users WHERE username = ?",
            ("test-requester",),
        ).fetchone()

        assert user["role"] == "requester"


def test_duplicate_username(app):
    runner = app.test_cli_runner()
    password = "relaydesk-test-password"

    first = runner.invoke(
        args=[
            "create-user",
            "--username", "test-agent",
            "--role", "agent",
        ],
        input=f"{password}\n{password}\n",
    )

    assert first.exit_code == 0

    duplicate = runner.invoke(
        args=[
            "create-user",
            "--username", "TEST-AGENT",
            "--role", "admin",
        ],
        input=f"{password}\n{password}\n",
    )

    assert duplicate.exit_code != 0
    assert "Username already exists" in duplicate.output

    with app.app_context():
        users = get_db().execute(
            "SELECT username, role FROM users"
        ).fetchall()

        assert len(users) == 1
        assert users[0]["username"] == "test-agent"
        assert users[0]["role"] == "agent"


def test_invalid_username(app):
    runner = app.test_cli_runner()

    for username in ["ab", "invalid user", "x" * 51]:
        result = runner.invoke(
            args=[
                "create-user",
                "--username", username,
            ]
        )

        assert result.exit_code != 0
        assert "Username must contain" in result.output

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        assert count == 0


def test_invalid_password_length(app):
    runner = app.test_cli_runner()

    for password in ["x" * 14, "x" * 129]:
        result = runner.invoke(
            args=[
                "create-user",
                "--username", "test-user",
            ],
            input=f"{password}\n{password}\n",
        )

        assert result.exit_code != 0
        assert "Password must contain" in result.output

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        assert count == 0


def test_invalid_user_role(app):
    runner = app.test_cli_runner()

    result = runner.invoke(
        args=[
            "create-user",
            "--username", "test-user",
            "--role", "superuser",
        ]
    )

    assert result.exit_code != 0

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        assert count == 0
