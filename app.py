
import logging
import os
from uuid import uuid4

from flask import Flask, jsonify, request


def create_app(test_config=None):
    application = Flask(__name__)

    application.config["RELAYDESK_ENV"] = os.getenv(
        "RELAYDESK_ENV", "development"
    )

    if test_config is not None:
        application.config.update(test_config)

    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    application.logger.setLevel(
        getattr(logging, log_level, logging.INFO)
    )

    # Temporary in-memory ticket storage
    tickets = {}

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

        tickets[ticket["id"]] = ticket

        return jsonify(ticket), 201, {
            "Location": f"/api/tickets/{ticket['id']}"
        }

    @application.get("/api/tickets")
    def list_tickets():
        return jsonify({
            "tickets": list(tickets.values()),
            "count": len(tickets),
        })

    @application.get("/api/tickets/<ticket_id>")
    def get_ticket(ticket_id):
        ticket = tickets.get(ticket_id)

        if ticket is None:
            return jsonify({
                "error": "Ticket not found"
            }), 404

        return jsonify(ticket)

    return application


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
