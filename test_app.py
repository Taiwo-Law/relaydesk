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



def seed_test_user(db, user_id, role, active=1):
    from app import DUMMY_PASSWORD_HASH

    db.execute(
        """
        INSERT INTO users (
            id, username, password_hash, role, is_active
        )
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO NOTHING
        """,
        (user_id, user_id, DUMMY_PASSWORD_HASH, role, active),
    )


def make_role_client(application, role, user_id):
    import secrets

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    now = int(time.time())

    with application.app_context():
        db = get_db()

        with db:
            seed_test_user(db, user_id, role)

            db.execute(
                """
                INSERT INTO auth_tokens (
                    token_hash, user_id, created_at, expires_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (token_hash, user_id, now, now + 3600),
            )

    authenticated = application.test_client()
    authenticated.environ_base["HTTP_AUTHORIZATION"] = (
        f"Bearer {token}"
    )

    return authenticated


def make_ticket_client(application):
    with application.app_context():
        db = get_db()

        with db:
            seed_test_user(db, "agent-001", "agent")
            seed_test_user(db, "agent-002", "agent")

    return make_role_client(
        application, "admin", "ticket-test-admin"
    )


@pytest.fixture
def ticket_client(app):
    return make_ticket_client(app)


def test_create_ticket(ticket_client):
    response = ticket_client.post(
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


def test_list_tickets(ticket_client):
    response = ticket_client.get("/api/tickets")

    assert response.status_code == 200
    assert response.get_json() == {
        "tickets": [],
        "count": 0,
    }

    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Network outage",
            "description": "Office internet is unavailable",
        },
    )

    assert created.status_code == 201

    response = ticket_client.get("/api/tickets")

    assert response.status_code == 200
    assert response.get_json()["count"] == 1
    assert response.get_json()["tickets"] == [created.get_json()]


def test_get_ticket_by_id(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    )

    assert created.status_code == 201

    ticket = created.get_json()

    response = ticket_client.get(f"/api/tickets/{ticket['id']}")

    assert response.status_code == 200
    assert response.get_json() == ticket


def test_invalid_ticket(ticket_client):
    invalid_payloads = [
        {},
        {"title": "", "description": "Test"},
        {"title": "Printer issue", "description": ""},
        {"title": 123, "description": "Test"},
        {"title": "x" * 121, "description": "Test"},
        {"title": "Test", "description": "x" * 2001},
    ]

    for payload in invalid_payloads:
        response = ticket_client.post("/api/tickets", json=payload)

        assert response.status_code == 400
        assert "error" in response.get_json()

    assert ticket_client.get("/api/tickets").get_json()["count"] == 0


def test_ticket_not_found(ticket_client):
    response = ticket_client.get("/api/tickets/nonexistent-ticket")

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_ticket_persistence(app, ticket_client):
    response = ticket_client.post(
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

    restarted_client = make_ticket_client(restarted_app)

    response = restarted_client.get(
        f"/api/tickets/{ticket['id']}"
    )

    assert response.status_code == 200
    assert response.get_json() == ticket


def test_ticket_status_lifecycle(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Network outage",
            "description": "Internet connection unavailable",
        },
    )

    assert created.status_code == 201

    ticket_id = created.get_json()["id"]

    for status in ["in_progress", "resolved", "closed"]:
        response = ticket_client.patch(
            f"/api/tickets/{ticket_id}/status",
            json={"status": status},
        )

        assert response.status_code == 200
        assert response.get_json()["status"] == status

        stored = ticket_client.get(f"/api/tickets/{ticket_id}")

        assert stored.status_code == 200
        assert stored.get_json()["status"] == status


def test_invalid_ticket_status(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer not responding",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    for status in ["invalid", "", 123, None]:
        response = ticket_client.patch(
            f"/api/tickets/{ticket_id}/status",
            json={"status": status},
        )

        assert response.status_code == 400
        assert "error" in response.get_json()

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")
    assert stored.get_json()["status"] == "open"


def test_invalid_status_transition(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "closed"},
    )

    assert response.status_code == 409

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")

    assert stored.get_json()["status"] == "open"


def test_status_update_ticket_not_found(ticket_client):
    response = ticket_client.patch(
        "/api/tickets/nonexistent-ticket/status",
        json={"status": "in_progress"},
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_repeat_ticket_status(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Email issue",
            "description": "Unable to send email",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "open"},
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "open"


def test_status_persistence(app, ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Database issue",
            "description": "Database connection unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert response.status_code == 200

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = make_ticket_client(restarted_app).get(
        f"/api/tickets/{ticket_id}"
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "in_progress"


def test_default_ticket_priority(ticket_client):
    response = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer not responding",
        },
    )

    assert response.status_code == 201
    assert response.get_json()["priority"] == "medium"


def test_valid_ticket_priorities(ticket_client):
    for priority in ["low", "medium", "high", "critical"]:
        response = ticket_client.post(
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

        stored = ticket_client.get(f"/api/tickets/{ticket['id']}")

        assert stored.status_code == 200
        assert stored.get_json()["priority"] == priority


def test_invalid_ticket_priority(ticket_client):
    for priority in ["urgent", "", 123, None, [], {}]:
        response = ticket_client.post(
            "/api/tickets",
            json={
                "title": "Support request",
                "description": "Testing invalid priority",
                "priority": priority,
            },
        )

        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid ticket priority"

    assert ticket_client.get("/api/tickets").get_json()["count"] == 0


def test_priority_preserved_during_status_update(ticket_client):
    response = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Server outage",
            "description": "Production server unavailable",
            "priority": "critical",
        },
    )

    assert response.status_code == 201
    ticket_id = response.get_json()["id"]

    updated = ticket_client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert updated.status_code == 200
    assert updated.get_json()["status"] == "in_progress"
    assert updated.get_json()["priority"] == "critical"

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")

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

    ticket_client = make_ticket_client(application)

    response = ticket_client.get("/api/tickets/legacy-ticket")


    assert response.get_json() == {
        "id": "legacy-ticket",
        "title": "Existing ticket",
        "description": "Created before migration",
        "status": "open",
        "priority": "medium",
        "assigned_to": None,
    }


    assert ticket_client.get("/api/tickets").get_json()["count"] == 1

def test_ticket_priority_update(ticket_client):
    created = ticket_client.post(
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
        response = ticket_client.patch(
            f"/api/tickets/{ticket_id}/priority",
            json={"priority": priority},
        )

        assert response.status_code == 200

        expected = {**ticket, "priority": priority}
        assert response.get_json() == expected

        stored = ticket_client.get(f"/api/tickets/{ticket_id}")

        assert stored.status_code == 200
        assert stored.get_json() == expected


def test_invalid_priority_update(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    for priority in ["urgent", "", 123, None, [], {}]:
        response = ticket_client.patch(
            f"/api/tickets/{ticket_id}/priority",
            json={"priority": priority},
        )

        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid ticket priority"

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")

    assert stored.status_code == 200
    assert stored.get_json()["priority"] == "medium"


def test_priority_update_invalid_request(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Email issue",
            "description": "Email service unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json=["critical"],
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "A JSON object is required"

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json={},
    )

    assert response.status_code == 400

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")
    assert stored.get_json()["priority"] == "medium"


def test_priority_update_ticket_not_found(ticket_client):
    response = ticket_client.patch(
        "/api/tickets/nonexistent-ticket/priority",
        json={"priority": "high"},
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_repeat_ticket_priority(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop running slowly",
            "priority": "high",
        },
    )

    assert created.status_code == 201
    ticket = created.get_json()

    response = ticket_client.patch(
        f"/api/tickets/{ticket['id']}/priority",
        json={"priority": "high"},
    )

    assert response.status_code == 200
    assert response.get_json() == ticket


def test_priority_update_persistence(app, ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Server issue",
            "description": "Server is unreachable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json={"priority": "critical"},
    )

    assert response.status_code == 200

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = make_ticket_client(restarted_app).get(
        f"/api/tickets/{ticket_id}"
    )

    assert response.status_code == 200
    assert response.get_json()["priority"] == "critical"


def test_default_ticket_assignment(ticket_client):
    response = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Printer issue",
            "description": "Printer unavailable",
        },
    )

    assert response.status_code == 201
    assert response.get_json()["assigned_to"] is None


def test_ticket_assignment_lifecycle(ticket_client):
    created = ticket_client.post(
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
        response = ticket_client.patch(
            f"/api/tickets/{ticket_id}/assignment",
            json={"assigned_to": agent},
        )

        assert response.status_code == 200

        expected = {**ticket, "assigned_to": agent}
        assert response.get_json() == expected

        stored = ticket_client.get(f"/api/tickets/{ticket_id}")

        assert stored.status_code == 200
        assert stored.get_json() == expected


def test_invalid_ticket_assignment(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Laptop issue",
            "description": "Laptop will not start",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    for agent in ["", "   ", 123, True, [], {}, "x" * 101]:
        response = ticket_client.patch(
            f"/api/tickets/{ticket_id}/assignment",
            json={"assigned_to": agent},
        )

        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid agent identifier"

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")

    assert stored.status_code == 200
    assert stored.get_json()["assigned_to"] is None


def test_assignment_invalid_request(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Email issue",
            "description": "Email service unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json=["agent-001"],
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "A JSON object is required"

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={},
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "assigned_to is required"


def test_assignment_ticket_not_found(ticket_client):
    response = ticket_client.patch(
        "/api/tickets/nonexistent-ticket/assignment",
        json={"assigned_to": "agent-001"},
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "error": "Ticket not found"
    }


def test_assignment_persistence(app, ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Server issue",
            "description": "Server is unreachable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    response = ticket_client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={"assigned_to": "agent-001"},
    )

    assert response.status_code == 200

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    response = make_ticket_client(restarted_app).get(
        f"/api/tickets/{ticket_id}"
    )

    assert response.status_code == 200
    assert response.get_json()["assigned_to"] == "agent-001"


def test_assignment_preserved_during_updates(ticket_client):
    created = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Database outage",
            "description": "Database connection unavailable",
        },
    )

    assert created.status_code == 201
    ticket_id = created.get_json()["id"]

    assigned = ticket_client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={"assigned_to": "  agent-001  "},
    )

    assert assigned.status_code == 200
    assert assigned.get_json()["assigned_to"] == "agent-001"

    status_update = ticket_client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert status_update.status_code == 200
    assert status_update.get_json()["assigned_to"] == "agent-001"

    priority_update = ticket_client.patch(
        f"/api/tickets/{ticket_id}/priority",
        json={"priority": "critical"},
    )

    assert priority_update.status_code == 200
    assert priority_update.get_json()["assigned_to"] == "agent-001"

    stored = ticket_client.get(f"/api/tickets/{ticket_id}")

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

def test_ticket_endpoints_require_authentication(client):
    requests = [
        ("GET", "/api/tickets"),
        ("POST", "/api/tickets"),
        ("GET", "/api/tickets/example"),
        ("PATCH", "/api/tickets/example/status"),
        ("PATCH", "/api/tickets/example/priority"),
        ("PATCH", "/api/tickets/example/assignment"),
    ]

    for method, path in requests:
        response = client.open(path, method=method)
        assert response.status_code == 401


def test_requester_ticket_ownership(app):
    first = make_role_client(app, "requester", "requester-one")
    second = make_role_client(app, "requester", "requester-two")

    response = first.post(
        "/api/tickets",
        json={
            "title": "Private support request",
            "description": "Testing ownership",
            "created_by": "requester-two",
        },
    )

    assert response.status_code == 201
    ticket_id = response.get_json()["id"]

    assert first.get("/api/tickets").get_json()["count"] == 1
    assert second.get("/api/tickets").get_json()["count"] == 0

    assert first.get(
        f"/api/tickets/{ticket_id}"
    ).status_code == 200

    assert second.get(
        f"/api/tickets/{ticket_id}"
    ).status_code == 404


def test_requester_cannot_modify_tickets(app):
    requester = make_role_client(
        app, "requester", "requester-one"
    )

    response = requester.post(
        "/api/tickets",
        json={
            "title": "Support request",
            "description": "Testing permissions",
        },
    )

    assert response.status_code == 201
    ticket_id = response.get_json()["id"]

    updates = [
        ("status", {"status": "in_progress"}),
        ("priority", {"priority": "critical"}),
        ("assignment", {"assigned_to": "agent-001"}),
    ]

    for endpoint, payload in updates:
        response = requester.patch(
            f"/api/tickets/{ticket_id}/{endpoint}",
            json=payload,
        )

        assert response.status_code == 403

    stored = requester.get(
        f"/api/tickets/{ticket_id}"
    ).get_json()

    assert stored["status"] == "open"
    assert stored["priority"] == "medium"
    assert stored["assigned_to"] is None


def test_agent_can_update_only_assigned_tickets(app):
    admin = make_ticket_client(app)
    agent = make_role_client(app, "agent", "agent-001")
    other = make_role_client(app, "agent", "agent-002")

    response = admin.post(
        "/api/tickets",
        json={
            "title": "Server outage",
            "description": "Testing agent permissions",
        },
    )

    assert response.status_code == 201
    ticket_id = response.get_json()["id"]
    url = f"/api/tickets/{ticket_id}"

    assert agent.get(url).status_code == 200
    assert agent.get("/api/tickets").get_json()["count"] == 1

    assert agent.patch(
        f"{url}/status",
        json={"status": "in_progress"},
    ).status_code == 403

    assert agent.patch(
        f"{url}/assignment",
        json={"assigned_to": "agent-001"},
    ).status_code == 403

    assert admin.patch(
        f"{url}/assignment",
        json={"assigned_to": "agent-001"},
    ).status_code == 200

    assert agent.patch(
        f"{url}/status",
        json={"status": "in_progress"},
    ).status_code == 200

    assert agent.patch(
        f"{url}/priority",
        json={"priority": "critical"},
    ).status_code == 200

    assert other.patch(
        f"{url}/priority",
        json={"priority": "low"},
    ).status_code == 403

    assert other.patch(
        f"{url}/status",
        json={"status": "resolved"},
    ).status_code == 403

    assert admin.patch(
        f"{url}/assignment",
        json={"assigned_to": "agent-002"},
    ).status_code == 200

    assert agent.patch(
        f"{url}/status",
        json={"status": "resolved"},
    ).status_code == 403

    assert other.patch(
        f"{url}/status",
        json={"status": "resolved"},
    ).status_code == 200


def test_admin_assignment_requires_active_agent(app):
    admin = make_ticket_client(app)

    with app.app_context():
        db = get_db()

        with db:
            seed_test_user(db, "requester-one", "requester")
            seed_test_user(db, "disabled-agent", "agent", 0)

    response = admin.post(
        "/api/tickets",
        json={
            "title": "Assignment test",
            "description": "Validate agent identity",
        },
    )

    assert response.status_code == 201
    ticket_id = response.get_json()["id"]
    url = f"/api/tickets/{ticket_id}/assignment"

    for user_id in [
        "unknown-agent",
        "requester-one",
        "disabled-agent",
        "ticket-test-admin",
    ]:
        response = admin.patch(
            url,
            json={"assigned_to": user_id},
        )

        assert response.status_code == 400

    assert admin.patch(
        url,
        json={"assigned_to": "agent-001"},
    ).status_code == 200

    assert admin.patch(
        url,
        json={"assigned_to": None},
    ).status_code == 200


def test_legacy_ticket_visibility(app):
    requester = make_role_client(
        app, "requester", "requester-one"
    )

    admin = make_ticket_client(app)

    with app.app_context():
        db = get_db()

        with db:
            db.execute(
                """
                INSERT INTO tickets (id, title, description)
                VALUES (?, ?, ?)
                """,
                ("legacy", "Old ticket", "No recorded owner"),
            )

    assert requester.get(
        "/api/tickets/legacy"
    ).status_code == 404

    assert requester.get(
        "/api/tickets"
    ).get_json()["count"] == 0

    assert admin.get(
        "/api/tickets/legacy"
    ).status_code == 200


def test_ticket_access_revoked_on_logout(app):
    requester = make_role_client(
        app, "requester", "requester-one"
    )

    assert requester.get("/api/tickets").status_code == 200
    assert requester.post("/api/auth/logout").status_code == 204
    assert requester.get("/api/tickets").status_code == 401


def test_ticket_access_disabled_account(app):
    requester = make_role_client(
        app, "requester", "requester-one"
    )

    with app.app_context():
        db = get_db()

        with db:
            db.execute(
                "UPDATE users SET is_active = 0 WHERE id = ?",
                ("requester-one",),
            )

    assert requester.get("/api/tickets").status_code == 401


@pytest.fixture
def sample_tickets(ticket_client):
    records = [
        ("Printer offline", "Office printer unavailable", "low"),
        ("Server outage", "Production unavailable", "critical"),
        ("Network issue", "Connection unstable", "high"),
        ("Email issue", "Unable to send email", "high"),
        ("Laptop issue", "Device running slowly", "medium"),
    ]

    tickets = []

    for title, description, priority in records:
        response = ticket_client.post(
            "/api/tickets",
            json={
                "title": title,
                "description": description,
                "priority": priority,
            },
        )

        assert response.status_code == 201
        tickets.append(response.get_json())

    return tickets


def test_filter_tickets_by_priority(
    ticket_client, sample_tickets
):
    response = ticket_client.get(
        "/api/tickets?priority=high"
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 2

    assert all(
        ticket["priority"] == "high"
        for ticket in response.get_json()["tickets"]
    )


def test_filter_tickets_by_status(
    ticket_client, sample_tickets
):
    ticket_id = sample_tickets[0]["id"]

    updated = ticket_client.patch(
        f"/api/tickets/{ticket_id}/status",
        json={"status": "in_progress"},
    )

    assert updated.status_code == 200

    response = ticket_client.get(
        "/api/tickets?status=in_progress"
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 1
    assert response.get_json()["tickets"][0]["id"] == ticket_id


def test_filter_tickets_by_assignment(
    ticket_client, sample_tickets
):
    ticket_id = sample_tickets[0]["id"]

    updated = ticket_client.patch(
        f"/api/tickets/{ticket_id}/assignment",
        json={"assigned_to": "agent-001"},
    )

    assert updated.status_code == 200

    response = ticket_client.get(
        "/api/tickets?assigned_to=agent-001"
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 1
    assert response.get_json()["tickets"][0]["id"] == ticket_id


def test_ticket_search(ticket_client, sample_tickets):
    for query in ["PRINTER", "office printer"]:
        response = ticket_client.get(
            "/api/tickets",
            query_string={"q": query},
        )

        assert response.status_code == 200
        assert response.get_json()["count"] == 1

        assert (
            response.get_json()["tickets"][0]["title"]
            == "Printer offline"
        )


def test_combined_ticket_filters(
    ticket_client, sample_tickets
):
    response = ticket_client.get(
        "/api/tickets?status=open&priority=high&q=network"
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 1

    assert (
        response.get_json()["tickets"][0]["title"]
        == "Network issue"
    )


def test_ticket_pagination(ticket_client, sample_tickets):
    first = ticket_client.get(
        "/api/tickets?limit=2&offset=0"
    )

    second = ticket_client.get(
        "/api/tickets?limit=2&offset=2"
    )

    third = ticket_client.get(
        "/api/tickets?limit=2&offset=4"
    )

    for response in [first, second, third]:
        assert response.status_code == 200
        assert response.headers["X-Total-Count"] == "5"
        assert response.headers["X-Limit"] == "2"

    assert first.headers["X-Offset"] == "0"
    assert second.headers["X-Offset"] == "2"
    assert third.headers["X-Offset"] == "4"

    combined = (
        first.get_json()["tickets"]
        + second.get_json()["tickets"]
        + third.get_json()["tickets"]
    )

    assert combined == sample_tickets


def test_invalid_ticket_filters(ticket_client):
    invalid_queries = [
        "status=unknown",
        "priority=urgent",
        "assigned_to=",
        "limit=0",
        "limit=101",
        "limit=abc",
        "offset=-1",
        "offset=1000001",
        "q=" + "x" * 201,
    ]

    for query in invalid_queries:
        response = ticket_client.get(
            f"/api/tickets?{query}"
        )

        assert response.status_code == 400


def test_search_respects_ticket_ownership(app):
    first = make_role_client(
        app, "requester", "search-user-one"
    )

    second = make_role_client(
        app, "requester", "search-user-two"
    )

    for requester in [first, second]:
        response = requester.post(
            "/api/tickets",
            json={
                "title": "Private server issue",
                "description": "Confidential support request",
                "priority": "high",
            },
        )

        assert response.status_code == 201

    response = first.get(
        "/api/tickets?q=server&priority=high"
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 1
    assert response.headers["X-Total-Count"] == "1"


def test_ticket_search_sql_injection(
    ticket_client, sample_tickets
):
    response = ticket_client.get(
        "/api/tickets",
        query_string={"q": "' OR 1=1 --"},
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 0

    assert (
        ticket_client.get("/api/tickets")
        .get_json()["count"] == 5
    )


@pytest.fixture
def audited_ticket(ticket_client):
    response = ticket_client.post(
        "/api/tickets",
        json={
            "title": "Production outage",
            "description": "Server unavailable",
            "priority": "high",
        },
    )

    assert response.status_code == 201
    return response.get_json()


def test_ticket_creation_audit(ticket_client, audited_ticket):
    ticket_id = audited_ticket["id"]

    response = ticket_client.get(
        f"/api/tickets/{ticket_id}/audit"
    )

    assert response.status_code == 200
    assert response.get_json()["count"] == 1

    event = response.get_json()["events"][0]

    assert event["ticket_id"] == ticket_id
    assert event["actor_id"] == "ticket-test-admin"
    assert event["actor_username"] == "ticket-test-admin"
    assert event["action"] == "ticket.created"
    assert event["field"] is None
    assert event["created_at"] > 0


def test_ticket_update_audit(
    app, ticket_client, audited_ticket
):
    ticket_id = audited_ticket["id"]
    url = f"/api/tickets/{ticket_id}"

    response = ticket_client.patch(
        f"{url}/assignment",
        json={"assigned_to": "agent-001"},
    )

    assert response.status_code == 200

    agent = make_role_client(
        app, "agent", "agent-001"
    )

    response = agent.patch(
        f"{url}/priority",
        json={"priority": "critical"},
    )

    assert response.status_code == 200

    response = agent.patch(
        f"{url}/status",
        json={"status": "in_progress"},
    )

    assert response.status_code == 200

    response = ticket_client.get(f"{url}/audit")

    assert response.status_code == 200
    events = response.get_json()["events"]

    assert len(events) == 4

    expected = [
        (
            "assigned_to", None,
            "agent-001", "ticket-test-admin"
        ),
        (
            "priority", "high",
            "critical", "agent-001"
        ),
        (
            "status", "open",
            "in_progress", "agent-001"
        ),
    ]

    for event, values in zip(events[1:], expected):
        assert event["action"] == "ticket.updated"

        assert (
            event["field"],
            event["old_value"],
            event["new_value"],
            event["actor_id"],
        ) == values


def test_no_audit_for_unchanged_or_rejected_updates(
    ticket_client, audited_ticket
):
    ticket_id = audited_ticket["id"]
    url = f"/api/tickets/{ticket_id}"

    response = ticket_client.patch(
        f"{url}/priority",
        json={"priority": "high"},
    )

    assert response.status_code == 200

    response = ticket_client.patch(
        f"{url}/status",
        json={"status": "closed"},
    )

    assert response.status_code == 409

    response = ticket_client.patch(
        f"{url}/priority",
        json={"priority": "invalid"},
    )

    assert response.status_code == 400

    response = ticket_client.get(f"{url}/audit")

    assert response.get_json()["count"] == 1


def test_audit_access_permissions(
    app, client, ticket_client, audited_ticket
):
    ticket_id = audited_ticket["id"]
    url = f"/api/tickets/{ticket_id}/audit"

    requester = make_role_client(
        app, "requester", "audit-requester"
    )

    agent = make_role_client(
        app, "agent", "agent-001"
    )

    assert client.get(url).status_code == 401
    assert requester.get(url).status_code == 403
    assert agent.get(url).status_code == 403
    assert ticket_client.get(url).status_code == 200


def test_audit_ticket_not_found(ticket_client):
    response = ticket_client.get(
        "/api/tickets/nonexistent-ticket/audit"
    )

    assert response.status_code == 404


def test_audit_persistence(
    app, ticket_client, audited_ticket
):
    ticket_id = audited_ticket["id"]
    url = f"/api/tickets/{ticket_id}"

    response = ticket_client.patch(
        f"{url}/priority",
        json={"priority": "critical"},
    )

    assert response.status_code == 200

    original = ticket_client.get(
        f"{url}/audit"
    ).get_json()

    restarted_app = create_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
    })

    restarted_client = make_ticket_client(
        restarted_app
    )

    response = restarted_client.get(f"{url}/audit")

    assert response.status_code == 200
    assert response.get_json() == original


def test_audit_pagination(
    ticket_client, audited_ticket
):
    ticket_id = audited_ticket["id"]
    url = f"/api/tickets/{ticket_id}"

    response = ticket_client.patch(
        f"{url}/priority",
        json={"priority": "critical"},
    )

    assert response.status_code == 200

    first = ticket_client.get(
        f"{url}/audit?limit=1&offset=0"
    )

    second = ticket_client.get(
        f"{url}/audit?limit=1&offset=1"
    )

    assert first.status_code == 200
    assert second.status_code == 200

    assert first.get_json()["count"] == 1
    assert second.get_json()["count"] == 1

    assert (
        first.get_json()["events"][0]["action"]
        == "ticket.created"
    )

    assert (
        second.get_json()["events"][0]["action"]
        == "ticket.updated"
    )

    assert ticket_client.get(
        f"{url}/audit?limit=0"
    ).status_code == 400


def test_audit_transaction_rollback(
    app, ticket_client, audited_ticket
):
    ticket_id = audited_ticket["id"]

    with app.app_context():
        db = get_db()

        with db:
            db.execute("""
                CREATE TRIGGER reject_audit_insert
                BEFORE INSERT ON ticket_audit
                BEGIN
                    SELECT RAISE(ABORT, 'Audit failure');
                END
            """)

    with pytest.raises(sqlite3.IntegrityError):
        ticket_client.patch(
            f"/api/tickets/{ticket_id}/priority",
            json={"priority": "critical"},
        )

    stored = ticket_client.get(
        f"/api/tickets/{ticket_id}"
    )

    assert stored.status_code == 200
    assert stored.get_json()["priority"] == "high"

    with pytest.raises(sqlite3.IntegrityError):
        ticket_client.post(
            "/api/tickets",
            json={
                "title": "Rollback test",
                "description": "Audit insertion must succeed",
            },
        )

    assert ticket_client.get(
        "/api/tickets"
    ).get_json()["count"] == 1
