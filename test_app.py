import hashlib
import time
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

@pytest.fixture
def auth_user(app):
    password = "relaydesk-test-password"

    result = app.test_cli_runner().invoke(
        args=[
            "create-user",
            "--username", "auth-agent",
            "--role", "agent",
        ],
        input=f"{password}\n{password}\n",
    )

    assert result.exit_code == 0

    return {
        "username": "auth-agent",
        "password": password,
    }


def test_successful_login(client, auth_user):
    response = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["access_token"]
    assert data["token_type"] == "Bearer"
    assert data["expires_in"] == 3600
    assert data["user"]["username"] == "auth-agent"
    assert data["user"]["role"] == "agent"
    assert "id" in data["user"]
    assert "password" not in data["user"]
    assert "password_hash" not in data["user"]

    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"


def test_login_token_storage(app, client, auth_user):
    before = int(time.time())

    response = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    assert response.status_code == 200

    data = response.get_json()
    access_token = data["access_token"]

    expected_hash = hashlib.sha256(
        access_token.encode("utf-8")
    ).hexdigest()

    with app.app_context():
        token = get_db().execute(
            "SELECT * FROM auth_tokens"
        ).fetchone()

        assert token is not None
        assert token["token_hash"] == expected_hash
        assert token["token_hash"] != access_token
        assert token["user_id"] == data["user"]["id"]
        assert token["created_at"] >= before
        assert token["expires_at"] - token["created_at"] == 3600
        assert token["revoked_at"] is None

        user = get_db().execute(
            "SELECT password_hash FROM users WHERE id = ?",
            (token["user_id"],),
        ).fetchone()

        assert user["password_hash"] != auth_user["password"]
        assert check_password_hash(
            user["password_hash"],
            auth_user["password"],
        )


def test_login_incorrect_password(app, client, auth_user):
    response = client.post(
        "/api/auth/login",
        json={
            "username": auth_user["username"],
            "password": "incorrect-test-password",
        },
    )

    assert response.status_code == 401
    assert response.get_json() == {
        "error": "Invalid credentials"
    }

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM auth_tokens"
        ).fetchone()[0]

        assert count == 0


def test_login_unknown_user(app, client):
    response = client.post(
        "/api/auth/login",
        json={
            "username": "unknown-user",
            "password": "relaydesk-test-password",
        },
    )

    assert response.status_code == 401
    assert response.get_json() == {
        "error": "Invalid credentials"
    }

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM auth_tokens"
        ).fetchone()[0]

        assert count == 0


def test_login_inactive_user(app, client, auth_user):
    with app.app_context():
        db = get_db()

        db.execute(
            "UPDATE users SET is_active = 0 WHERE username = ?",
            (auth_user["username"],),
        )

        db.commit()

    response = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    assert response.status_code == 401
    assert response.get_json() == {
        "error": "Invalid credentials"
    }

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM auth_tokens"
        ).fetchone()[0]

        assert count == 0


def test_login_invalid_request(client):
    invalid_payloads = [
        [],
        {},
        {"username": "auth-agent"},
        {"password": "relaydesk-test-password"},
        {"username": 123, "password": "test-password"},
        {"username": "auth-agent", "password": 123},
    ]

    for payload in invalid_payloads:
        response = client.post(
            "/api/auth/login",
            json=payload,
        )

        assert response.status_code == 400
        assert "error" in response.get_json()


def test_login_username_normalization(client, auth_user):
    response = client.post(
        "/api/auth/login",
        json={
            "username": "  AUTH-AGENT  ",
            "password": auth_user["password"],
        },
    )

    assert response.status_code == 200
    assert response.get_json()["user"]["username"] == "auth-agent"


def test_login_generates_unique_tokens(app, client, auth_user):
    first = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    second = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    assert first.status_code == 200
    assert second.status_code == 200

    assert (
        first.get_json()["access_token"]
        != second.get_json()["access_token"]
    )

    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM auth_tokens"
        ).fetchone()[0]

        assert count == 2


@pytest.fixture
def auth_session(client, auth_user):
    response = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    assert response.status_code == 200

    data = response.get_json()

    return {
        "token": data["access_token"],
        "user": data["user"],
        "headers": {
            "Authorization": f"Bearer {data['access_token']}"
        },
    }


def test_authenticated_user(client, auth_session):
    response = client.get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 200
    assert response.get_json()["user"] == auth_session["user"]
    assert response.headers["Cache-Control"] == "no-store"


def test_missing_bearer_token(client):
    response = client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.get_json() == {
        "error": "Authentication required"
    }
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_malformed_authorization_header(client):
    invalid_headers = [
        "",
        "Bearer",
        "Bearer invalid-token",
        "Basic invalid-token",
        "Bearer token extra",
    ]

    for authorization in invalid_headers:
        response = client.get(
            "/api/auth/me",
            headers={"Authorization": authorization},
        )

        assert response.status_code == 401


def test_unknown_bearer_token(client):
    response = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {'x' * 43}"},
    )

    assert response.status_code == 401
    assert response.get_json() == {
        "error": "Authentication required"
    }


def test_expired_bearer_token(app, client, auth_session):
    token_hash = hashlib.sha256(
        auth_session["token"].encode("utf-8")
    ).hexdigest()

    now = int(time.time())

    with app.app_context():
        db = get_db()

        db.execute(
            """
            UPDATE auth_tokens
            SET created_at = ?, expires_at = ?
            WHERE token_hash = ?
            """,
            (now - 3600, now - 1, token_hash),
        )

        db.commit()

    response = client.get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 401


def test_revoked_bearer_token(app, client, auth_session):
    token_hash = hashlib.sha256(
        auth_session["token"].encode("utf-8")
    ).hexdigest()

    with app.app_context():
        db = get_db()

        db.execute(
            """
            UPDATE auth_tokens
            SET revoked_at = ?
            WHERE token_hash = ?
            """,
            (int(time.time()), token_hash),
        )

        db.commit()

    response = client.get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 401


def test_inactive_user_bearer_token(app, client, auth_session):
    with app.app_context():
        db = get_db()

        db.execute(
            "UPDATE users SET is_active = 0 WHERE id = ?",
            (auth_session["user"]["id"],),
        )

        db.commit()

    response = client.get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 401


def test_bearer_token_persistence(app, auth_session):
    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = restarted_app.test_client().get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 200
    assert response.get_json()["user"] == auth_session["user"]


def test_successful_logout(client, auth_session):
    response = client.post(
        "/api/auth/logout",
        headers=auth_session["headers"],
    )

    assert response.status_code == 204
    assert response.data == b""

    response = client.get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 401


def test_logout_without_authentication(client):
    response = client.post("/api/auth/logout")

    assert response.status_code == 401


def test_logout_revocation_storage(app, client, auth_session):
    response = client.post(
        "/api/auth/logout",
        headers=auth_session["headers"],
    )

    assert response.status_code == 204

    token_hash = hashlib.sha256(
        auth_session["token"].encode("utf-8")
    ).hexdigest()

    with app.app_context():
        token = get_db().execute(
            """
            SELECT revoked_at
            FROM auth_tokens
            WHERE token_hash = ?
            """,
            (token_hash,),
        ).fetchone()

        assert token["revoked_at"] is not None

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = restarted_app.test_client().get(
        "/api/auth/me",
        headers=auth_session["headers"],
    )

    assert response.status_code == 401


def test_logout_preserves_other_sessions(
    client, auth_user, auth_session
):
    second = client.post(
        "/api/auth/login",
        json=auth_user,
    )

    assert second.status_code == 200

    second_token = second.get_json()["access_token"]

    response = client.post(
        "/api/auth/logout",
        headers=auth_session["headers"],
    )

    assert response.status_code == 204

    response = client.get(
        "/api/auth/me",
        headers={
            "Authorization": f"Bearer {second_token}"
        },
    )

    assert response.status_code == 200


def test_repeated_logout(client, auth_session):
    first = client.post(
        "/api/auth/logout",
        headers=auth_session["headers"],
    )

    second = client.post(
        "/api/auth/logout",
        headers=auth_session["headers"],
    )

    assert first.status_code == 204
    assert second.status_code == 401
