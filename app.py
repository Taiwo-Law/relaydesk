
import logging
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

from flask import Flask, jsonify, request, g, current_app


def get_db():
    if "db" not in g:
        database = Path(current_app.config["DATABASE"])
        database.parent.mkdir(parents=True, exist_ok=True)

        g.db = sqlite3.connect(database, timeout=5)
        g.db.row_factory = sqlite3.Row

    return g.db


def close_db(error=None):
    db = g.pop("db", None)

    if db is not None:
        db.close()


def init_db():
    db = get_db()

    db.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            id TEXT PRIMARY KEY NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
        )
    """)

    db.commit()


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
        }

        db = get_db()

        db.execute(
            """
            INSERT INTO tickets (id, title, description, status)
            VALUES (?, ?, ?, ?)
            """,
            (
                ticket["id"],
                ticket["title"],
                ticket["description"],
                ticket["status"],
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
            SELECT id, title, description, status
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
            SELECT id, title, description, status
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

    return application


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
