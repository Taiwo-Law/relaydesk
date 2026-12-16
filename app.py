
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import time
from functools import wraps
from pathlib import Path
from uuid import uuid4

import click
from flask import Flask, jsonify, request, g, current_app
from werkzeug.security import generate_password_hash, check_password_hash

TOKEN_LIFETIME_SECONDS = 3600

DUMMY_PASSWORD_HASH = generate_password_hash(
    secrets.token_urlsafe(32),
    method="scrypt",
)


def get_db():
    if "db" not in g:
        database = Path(current_app.config["DATABASE"])
        database.parent.mkdir(parents=True, exist_ok=True)

        g.db = sqlite3.connect(database, timeout=5)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")

    return g.db


def close_db(error=None):
    db = g.pop("db", None)

    if db is not None:
        db.close()



def init_db():
    db = get_db()

    with db:
        db.execute("BEGIN IMMEDIATE")

        db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
            )
        """)

        columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(tickets)"
            ).fetchall()
        }

        # Migration: add ticket priority if it does not exist
        if "priority" not in columns:
            db.execute("""
                ALTER TABLE tickets
                ADD COLUMN priority TEXT NOT NULL DEFAULT 'medium'
                CHECK (
                    priority IN (
                        'low', 'medium', 'high', 'critical'
                    )
                )
            """)


        # Migration: add ticket assignment if it does not exist
        if "assigned_to" not in columns:
            db.execute("""
                ALTER TABLE tickets
                ADD COLUMN assigned_to TEXT DEFAULT NULL
                CHECK (
                    assigned_to IS NULL
                    OR length(trim(assigned_to)) BETWEEN 1 AND 100
                )
            """)

        # Create the user accounts table
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY NOT NULL,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'requester'
                    CHECK (
                        role IN ('requester', 'agent', 'admin')
                    ),
                is_active INTEGER NOT NULL DEFAULT 1
                    CHECK (is_active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


        # Create the authentication tokens table
        db.execute("""
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token_hash TEXT PRIMARY KEY NOT NULL,
                user_id TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                revoked_at INTEGER DEFAULT NULL,
                FOREIGN KEY (user_id)
                    REFERENCES users(id)
                    ON DELETE CASCADE,
                CHECK (expires_at > created_at)
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS
                idx_auth_tokens_user_id
            ON auth_tokens(user_id)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS
                idx_auth_tokens_expires_at
            ON auth_tokens(expires_at)
        """)

def unauthorized():
    response = jsonify({
        "error": "Authentication required"
    })

    response.headers["WWW-Authenticate"] = "Bearer"
    response.headers["Cache-Control"] = "no-store"

    return response, 401


def require_auth(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        authorization = request.headers.get(
            "Authorization", ""
        )

        parts = authorization.split()

        if (
            len(parts) != 2
            or parts[0].lower() != "bearer"
        ):
            return unauthorized()

        access_token = parts[1]

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{43}", access_token
        ):
            return unauthorized()

        token_hash = hashlib.sha256(
            access_token.encode("utf-8")
        ).hexdigest()

        db = get_db()

        user = db.execute(
            """
            SELECT
                users.id,
                users.username,
                users.role
            FROM auth_tokens
            JOIN users
                ON auth_tokens.user_id = users.id
            WHERE auth_tokens.token_hash = ?
                AND auth_tokens.expires_at > ?
                AND auth_tokens.revoked_at IS NULL
                AND users.is_active = 1
            """,
            (token_hash, int(time.time())),
        ).fetchone()

        if user is None:
            return unauthorized()

        g.auth_user = dict(user)
        g.auth_token_hash = token_hash

        return view(*args, **kwargs)

    return wrapped_view




def create_app(test_config=None):
    application = Flask(__name__)

    application.config["RELAYDESK_ENV"] = os.getenv(
        "RELAYDESK_ENV", "development"
    )

    application.config["DATABASE"] = os.getenv(
        "RELAYDESK_DATABASE",
        os.path.join(application.instance_path, "relaydesk.db")
    )

    if test_config is not None:
        application.config.update(test_config)

    application.teardown_appcontext(close_db)

    @application.cli.command("init-db")
    def init_db_command():
        init_db()
        print("RelayDesk database initialized successfully.")


    @application.cli.command("create-user")
    @click.option("--username", required=True)
    @click.option(
        "--role",
        type=click.Choice(["requester", "agent", "admin"]),
        default="requester",
        show_default=True,
    )
    def create_user_command(username, role):
        username = username.strip().lower()

        if not re.fullmatch(r"[a-z0-9_.-]{3,50}", username):
            raise click.ClickException(
                "Username must contain 3-50 valid characters."
            )

        password = click.prompt(
            "Password",
            hide_input=True,
            confirmation_prompt=True,
        )

        if not 15 <= len(password) <= 128:
            raise click.ClickException(
                "Password must contain 15-128 characters."
            )

        password_hash = generate_password_hash(
            password,
            method="scrypt",
        )

        db = get_db()

        with db:
            result = db.execute(
                """
                INSERT INTO users (
                    id, username, password_hash, role
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(username) DO NOTHING
                """,
                (
                    str(uuid4()),
                    username,
                    password_hash,
                    role,
                ),
            )

            if result.rowcount == 0:
                raise click.ClickException(
                    "Username already exists."
                )

        click.echo(
            f"User '{username}' created successfully "
            f"with role '{role}'."
        )


    log_level = os.getenv("LOG_LEVEL", "INFO").upper()

    application.logger.setLevel(
        getattr(logging, log_level, logging.INFO)
    )

    @application.route("/")
    def home():
        return jsonify({
            "service": "RelayDesk",
            "status": "running",
            "version": "1.0.0",
        })

    @application.route("/health")
    def health():
        return jsonify({"status": "healthy"})

    @application.post("/api/tickets")
    def create_ticket():
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        title = data.get("title")
        description = data.get("description")
        priority = data.get("priority", "medium")

        if (
            not isinstance(priority, str)
            or priority not in {"low", "medium", "high", "critical"}
        ):
            return jsonify({
                "error": "Invalid ticket priority"
            }), 400

        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title.strip()) > 120
        ):
            return jsonify({
                "error": "Title must be 1-120 characters"
            }), 400

        if (
            not isinstance(description, str)
            or not description.strip()
            or len(description.strip()) > 2000
        ):
            return jsonify({
                "error": "Description must be 1-2000 characters"
            }), 400

        ticket = {
            "id": str(uuid4()),
            "title": title.strip(),
            "description": description.strip(),
            "status": "open",
            "priority": priority,
            "assigned_to": None,
        }

        db = get_db()

        db.execute(
            """
            INSERT INTO tickets (
                id, title, description, status, priority, assigned_to
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ticket["id"],
                ticket["title"],
                ticket["description"],
                ticket["status"],
                ticket["priority"],
                ticket["assigned_to"],
            ),
        )

        db.commit()

        return jsonify(ticket), 201, {
            "Location": f"/api/tickets/{ticket['id']}"
        }

    @application.get("/api/tickets")
    def list_tickets():
        db = get_db()

        rows = db.execute(
            """
            SELECT id, title, description, status, priority, assigned_to, priority
            FROM tickets
            ORDER BY rowid
            """
        ).fetchall()

        tickets = [dict(row) for row in rows]

        return jsonify({
            "tickets": tickets,
            "count": len(tickets),
        })

    @application.get("/api/tickets/<ticket_id>")
    def get_ticket(ticket_id):
        db = get_db()

        ticket = db.execute(
            """
            SELECT id, title, description, status, priority, assigned_to, priority
            FROM tickets
            WHERE id = ?
            """,
            (ticket_id,),
        ).fetchone()

        if ticket is None:
            return jsonify({
                "error": "Ticket not found"
            }), 404

        return jsonify(dict(ticket))

    @application.patch("/api/tickets/<ticket_id>/status")
    def update_ticket_status(ticket_id):
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        new_status = data.get("status")

        allowed_transitions = {
            "open": {"in_progress"},
            "in_progress": {"resolved"},
            "resolved": {"closed"},
            "closed": set(),
        }

        if (
            not isinstance(new_status, str)
            or new_status not in allowed_transitions
        ):
            return jsonify({
                "error": "Invalid ticket status"
            }), 400

        db = get_db()

        with db:
            db.execute("BEGIN IMMEDIATE")

            ticket = db.execute(
                """
                SELECT id, title, description, status, priority, assigned_to, priority
                FROM tickets
                WHERE id = ?
                """,
                (ticket_id,),
            ).fetchone()

            if ticket is None:
                return jsonify({
                    "error": "Ticket not found"
                }), 404

            current_status = ticket["status"]

            if (
                new_status != current_status
                and new_status not in allowed_transitions[current_status]
            ):
                return jsonify({
                    "error": "Invalid status transition"
                }), 409

            db.execute(
                """
                UPDATE tickets
                SET status = ?
                WHERE id = ?
                """,
                (new_status, ticket_id),
            )

            updated_ticket = dict(ticket)
            updated_ticket["status"] = new_status

        return jsonify(updated_ticket), 200

    @application.patch("/api/tickets/<ticket_id>/priority")
    def update_ticket_priority(ticket_id):
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        priority = data.get("priority")

        if (
            not isinstance(priority, str)
            or priority not in {"low", "medium", "high", "critical"}
        ):
            return jsonify({
                "error": "Invalid ticket priority"
            }), 400

        db = get_db()

        with db:
            result = db.execute(
                """
                UPDATE tickets
                SET priority = ?
                WHERE id = ?
                """,
                (priority, ticket_id),
            )

            if result.rowcount == 0:
                return jsonify({
                    "error": "Ticket not found"
                }), 404

            ticket = db.execute(
                """
                SELECT id, title, description, status, priority, assigned_to
                FROM tickets
                WHERE id = ?
                """,
                (ticket_id,),
            ).fetchone()

        return jsonify(dict(ticket)), 200


    @application.patch("/api/tickets/<ticket_id>/assignment")
    def update_ticket_assignment(ticket_id):
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        if "assigned_to" not in data:
            return jsonify({
                "error": "assigned_to is required"
            }), 400

        assigned_to = data["assigned_to"]

        if assigned_to is not None:
            if (
                not isinstance(assigned_to, str)
                or not assigned_to.strip()
                or len(assigned_to.strip()) > 100
            ):
                return jsonify({
                    "error": "Invalid agent identifier"
                }), 400

            assigned_to = assigned_to.strip()

        db = get_db()

        with db:
            result = db.execute(
                """
                UPDATE tickets
                SET assigned_to = ?
                WHERE id = ?
                """,
                (assigned_to, ticket_id),
            )

            if result.rowcount == 0:
                return jsonify({
                    "error": "Ticket not found"
                }), 404

            ticket = db.execute(
                """
                SELECT id, title, description, status,
                       priority, assigned_to
                FROM tickets
                WHERE id = ?
                """,
                (ticket_id,),
            ).fetchone()

        return jsonify(dict(ticket)), 200


    @application.post("/api/auth/login")
    def login():
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        username = data.get("username")
        password = data.get("password")

        if (
            not isinstance(username, str)
            or not isinstance(password, str)
        ):
            return jsonify({
                "error": "Username and password are required"
            }), 400

        username = username.strip().lower()

        if (
            not re.fullmatch(r"[a-z0-9_.-]{3,50}", username)
            or not 15 <= len(password) <= 128
        ):
            return jsonify({
                "error": "Invalid credentials"
            }), 401

        db = get_db()

        user = db.execute(
            """
            SELECT id, username, password_hash, role, is_active
            FROM users
            WHERE username = ?
            """,
            (username,),
        ).fetchone()

        password_hash = (
            user["password_hash"]
            if user is not None
            else DUMMY_PASSWORD_HASH
        )

        password_valid = check_password_hash(
            password_hash, password
        )

        if (
            user is None
            or not password_valid
            or not user["is_active"]
        ):
            return jsonify({
                "error": "Invalid credentials"
            }), 401

        access_token = secrets.token_urlsafe(32)

        token_hash = hashlib.sha256(
            access_token.encode("utf-8")
        ).hexdigest()

        created_at = int(time.time())
        expires_at = created_at + TOKEN_LIFETIME_SECONDS

        with db:
            db.execute(
                """
                INSERT INTO auth_tokens (
                    token_hash, user_id, created_at, expires_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    token_hash,
                    user["id"],
                    created_at,
                    expires_at,
                ),
            )

        response = jsonify({
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": TOKEN_LIFETIME_SECONDS,
            "user": {
                "id": user["id"],
                "username": user["username"],
                "role": user["role"],
            },
        })

        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"

        return response, 200

    @application.get("/api/auth/me")
    @require_auth
    def current_user():
        response = jsonify({
            "user": g.auth_user
        })

        response.headers["Cache-Control"] = "no-store"

        return response, 200

    @application.post("/api/auth/logout")
    @require_auth
    def logout():
        db = get_db()

        with db:
            db.execute(
                """
                UPDATE auth_tokens
                SET revoked_at = ?
                WHERE token_hash = ?
                    AND revoked_at IS NULL
                """,
                (int(time.time()), g.auth_token_hash),
            )

        return "", 204, {
            "Cache-Control": "no-store"
        }



    return application


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
