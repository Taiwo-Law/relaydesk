import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from functools import wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from uuid import uuid4

from prometheus_client import (
    CollectorRegistry, Counter, Histogram, CONTENT_TYPE_LATEST, generate_latest,
)

import click
from flask import has_request_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBased, ALWAYS_ON
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from flask import Flask, jsonify, request, g, current_app
from werkzeug.security import generate_password_hash, check_password_hash

TOKEN_LIFETIME_SECONDS = 3600

DUMMY_PASSWORD_HASH = generate_password_hash(
    secrets.token_urlsafe(32),
    method="scrypt",
)


def get_db():
    if "db" in g:
        return g.db

    if current_app.config["DATABASE_BACKEND"] == "postgres":
        from postgres_db import connect_local_postgres

        g.db = connect_local_postgres(
            Path(current_app.instance_path) / "postgres.env",
            schema=current_app.config["POSTGRES_SCHEMA"],
        )
    else:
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


def configure_tracer(application):
    provider = application.config.get("TRACE_PROVIDER")
    if provider is None:
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        if not endpoint or application.testing:
            return None
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider = TracerProvider(
            resource=Resource.create({"service.name": "relaydesk"}),
            sampler=ParentBased(ALWAYS_ON),
        )
        exporter = OTLPSpanExporter(endpoint=endpoint, timeout=3)
        provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    application.extensions["relaydesk_tracing"] = provider
    return provider.get_tracer("relaydesk")


@contextmanager
def database_span(name):
    parent = g.get("http_span") if has_request_context() else None
    if parent is None:
        yield
        return
    system = "postgresql" if current_app.config["DATABASE_BACKEND"] == "postgres" else "sqlite"
    tracer = current_app.extensions["relaydesk_tracing"].get_tracer("relaydesk")
    # SQL, parameters and driver exception messages may contain private data.
    with tracer.start_as_current_span(
        name, context=trace.set_span_in_context(parent), kind=trace.SpanKind.CLIENT,
        attributes={"db.system.name": system}, record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield
        except Exception:
            span.set_status(trace.StatusCode.ERROR)
            raise


def execute_query(db, template, parameters):
    """Format only the driver's marker. Values always go through the driver."""
    marker = "?" if isinstance(db, sqlite3.Connection) else "%s"
    with database_span("db.query"):
        return db.execute(template.format(p=marker), parameters)


@contextmanager
def db_transaction(db, *, read_only=False):
    """Commit on success, roll back on failure, keep the request connection open."""
    if isinstance(db, sqlite3.Connection):
        with db:
            db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
            yield
    else:
        with db.transaction():
            if read_only:
                # The ticket count and page must describe the same snapshot.
                db.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
            yield


def valid_text(value):
    """PostgreSQL text excludes NUL, and both drivers require encodable Unicode."""
    return isinstance(value, str) and not re.search(r"[\x00\ud800-\udfff]", value)


def init_db():
    db = get_db()

    if not isinstance(db, sqlite3.Connection):
        from postgres_db import initialize_postgres

        initialize_postgres(db)
        return

    with db_transaction(db):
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

        # Migration: track ticket ownership
        if "created_by" not in columns:
            db.execute("""
                ALTER TABLE tickets
                ADD COLUMN created_by TEXT
                REFERENCES users(id)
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

        # Indexes for ticket filtering and ownership
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tickets_status
            ON tickets(status)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tickets_priority
            ON tickets(priority)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tickets_assigned_to
            ON tickets(assigned_to)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tickets_created_by
            ON tickets(created_by)
        """)

        # Create the ticket audit history table
        db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_audit (
                id INTEGER PRIMARY KEY,
                ticket_id TEXT NOT NULL
                    REFERENCES tickets(id),
                actor_id TEXT NOT NULL
                    REFERENCES users(id),
                action TEXT NOT NULL
                    CHECK (
                        action IN (
                            'ticket.created',
                            'ticket.updated'
                        )
                    ),
                field TEXT,
                old_value TEXT,
                new_value TEXT,
                created_at INTEGER NOT NULL
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_ticket_audit_ticket_id
            ON ticket_audit(ticket_id, id)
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

        user = execute_query(
            db,
            """
            SELECT
                users.id,
                users.username,
                users.role
            FROM auth_tokens
            JOIN users
                ON auth_tokens.user_id = users.id
            WHERE auth_tokens.token_hash = {p}
                AND auth_tokens.expires_at > {p}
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

    # Existing SQLite tests and local database paths stay isolated even when
    # a developer has enabled PostgreSQL in the surrounding shell.
    testing = test_config and test_config.get("TESTING")
    application.config["DATABASE_BACKEND"] = (
        "sqlite" if testing else os.getenv("RELAYDESK_DB_BACKEND", "sqlite")
    )
    application.config["POSTGRES_SCHEMA"] = "public"

    if test_config is not None:
        application.config.update(test_config)

    backend = application.config["DATABASE_BACKEND"]
    if backend not in ("sqlite", "postgres"):
        raise ValueError("RELAYDESK_DB_BACKEND must be sqlite or postgres")
    if application.testing and backend == "postgres":
        if not re.fullmatch(
            r"relaydesk_test_[0-9a-f]{32}", application.config["POSTGRES_SCHEMA"]
        ):
            raise ValueError("PostgreSQL tests require an isolated test schema")

    application.teardown_appcontext(close_db)

    @application.cli.command("init-db")
    def init_db_command():
        init_db()
        print("RelayDesk database initialized successfully.")

    def check_database():
        """Confirm the active connection and required columns without reading data."""
        db = get_db()
        db.execute(
            "SELECT id, username, password_hash, role, is_active FROM users LIMIT 0"
        )
        db.execute(
            "SELECT token_hash, user_id, created_at, expires_at, revoked_at "
            "FROM auth_tokens LIMIT 0"
        )
        db.execute(
            "SELECT id, title, description, status, priority, assigned_to, "
            "created_by FROM tickets LIMIT 0"
        )
        db.execute(
            "SELECT id, ticket_id, actor_id, action, field, old_value, new_value, "
            "created_at FROM ticket_audit LIMIT 0"
        )
        if backend == "postgres":
            db.execute("SELECT sequence_id FROM tickets LIMIT 0")

    @application.cli.command("db-check")
    def db_check_command():
        check_database()
        click.echo(f"RelayDesk {backend} check passed (4 tables).")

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

        with db_transaction(db):
            result = execute_query(
                db,
                """
                INSERT INTO users (
                    id, username, password_hash, role
                )
                VALUES ({p}, {p}, {p}, {p})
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

    # Optional file sink for the single-worker local logging stack.
    request_log = None
    if os.getenv("RELAYDESK_REQUEST_LOG"):
        request_log = logging.Logger("relaydesk.requests")
        request_log.addHandler(RotatingFileHandler(
            os.environ["RELAYDESK_REQUEST_LOG"], maxBytes=5 * 1024 * 1024,
            backupCount=3, encoding="utf-8", delay=True,
        ))

    registry = CollectorRegistry()
    requests_total = Counter(
        "relaydesk_http_requests", "Completed HTTP requests",
        ["method", "route", "status"], registry=registry,
    )
    latency = Histogram(
        "relaydesk_http_request_duration_seconds", "HTTP request duration",
        ["method", "route"], registry=registry,
    )

    tracer = configure_tracer(application)

    @application.before_request
    def start_request():
        g.request_id = uuid4().hex
        g.started = time.perf_counter()
        route = request.url_rule.rule if request.url_rule else "unmatched"
        method = request.method if request.method in {
            "GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"
        } else "OTHER"
        g.http_method = method
        g.http_route = route
        if tracer is None or request.endpoint == "metrics":
            return
        carrier = {"traceparent": request.headers.get("traceparent", "")}
        g.http_span = tracer.start_span(
            f"{method} {route}", kind=trace.SpanKind.SERVER,
            context=TraceContextTextMapPropagator().extract(carrier),
            attributes={"http.route": route, "http.request.method": method,
                        "relaydesk.request_id": g.request_id},
        )

    @application.teardown_request
    def finish_trace(error):
        span = g.pop("http_span", None)
        if span is not None:
            if error is not None:
                span.set_status(trace.StatusCode.ERROR)
            span.end()

    @application.after_request
    def observe(response):
        response.headers["X-Request-ID"] = g.request_id
        correlation = {}
        if (span := g.get("http_span")) is not None:
            span.set_attribute("http.response.status_code", response.status_code)
            if response.status_code >= 500:
                span.set_status(trace.StatusCode.ERROR)
            if span.is_recording():
                trace_id = trace.format_trace_id(span.get_span_context().trace_id)
                response.headers["X-Trace-ID"] = trace_id
                correlation["trace_id"] = trace_id
        method, route = g.http_method, g.http_route
        elapsed = time.perf_counter() - g.started
        if request.endpoint != "metrics":
            requests_total.labels(method, route, str(response.status_code)).inc()
            latency.labels(method, route).observe(elapsed)
        if application.logger.isEnabledFor(logging.INFO):
            line = json.dumps({
                **correlation,
                "event": "http_request", "timestamp": time.time(),
                "request_id": g.request_id, "method": method, "route": route,
                "status": response.status_code, "duration_ms": round(elapsed * 1000, 3),
            })
            print(line, flush=True)
            if request_log is not None:
                request_log.info(line)
        return response

    @application.get("/ready")
    def ready():
        try:
            with database_span("db.readiness"):
                check_database()
        except Exception as exc:
            application.logger.warning("Readiness failed request_id=%s error_type=%s",
                                       g.request_id, type(exc).__name__)
            result = jsonify(status="unavailable")
            result.status_code = 503
        else:
            result = jsonify(status="ready")
        result.headers["Cache-Control"] = "no-store"
        return result

    if os.getenv("RELAYDESK_METRICS_ENABLED") == "1":
        @application.get("/metrics")
        def metrics():
            return application.response_class(
                generate_latest(registry), content_type=CONTENT_TYPE_LATEST,
                headers={"Cache-Control": "no-store"},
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

    def record_ticket_audit(
        db,
        ticket_id,
        action,
        field=None,
        old_value=None,
        new_value=None,
    ):
        execute_query(
            db,
            """
            INSERT INTO ticket_audit (
                ticket_id, actor_id, action,
                field, old_value, new_value, created_at
            )
            VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})
            """,
            (
                ticket_id,
                g.auth_user["id"],
                action,
                field,
                old_value,
                new_value,
                int(time.time()),
            ),
        )

    def serialize_ticket(row):
        return {
            field: row[field]
            for field in (
                "id", "title", "description",
                "status", "priority", "assigned_to"
            )
        }

    def find_ticket(db, ticket_id, *, for_update=False):
        if not valid_text(ticket_id):
            return None
        statement = "SELECT * FROM tickets WHERE id = {p}"
        if for_update and backend == "postgres":
            statement += " FOR UPDATE"
        return execute_query(db, statement, (ticket_id,)).fetchone()

    @application.post("/api/tickets")
    @require_auth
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
            not valid_text(title)
            or not 1 <= len(title.strip()) <= 120
        ):
            return jsonify({
                "error": "Title must be 1-120 characters"
            }), 400

        if (
            not valid_text(description)
            or not 1 <= len(description.strip()) <= 2000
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

        with db_transaction(db):
            execute_query(
                db,
                """
                INSERT INTO tickets (
                    id, title, description, status,
                    priority, assigned_to, created_by
                )
                VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})
                """,
                (
                    ticket["id"],
                    ticket["title"],
                    ticket["description"],
                    ticket["status"],
                    ticket["priority"],
                    None,
                    g.auth_user["id"],
                ),
            )

            record_ticket_audit(
                db,
                ticket["id"],
                "ticket.created",
            )

        return jsonify(ticket), 201, {
            "Location": f"/api/tickets/{ticket['id']}"
        }

    @application.get("/api/tickets")
    @require_auth
    def list_tickets():
        status = request.args.get("status")
        priority = request.args.get("priority")
        assigned_to = request.args.get("assigned_to")
        search = request.args.get("q", "").strip()

        limit_value = request.args.get("limit", "50")
        offset_value = request.args.get("offset", "0")

        if (
            not re.fullmatch(r"[0-9]{1,3}", limit_value)
            or not re.fullmatch(r"[0-9]{1,7}", offset_value)
        ):
            return jsonify({
                "error": "Invalid pagination parameters"
            }), 400

        limit = int(limit_value)
        offset = int(offset_value)

        if not 1 <= limit <= 100 or offset > 1000000:
            return jsonify({
                "error": "Invalid pagination parameters"
            }), 400

        if status is not None and status not in {
            "open", "in_progress", "resolved", "closed"
        }:
            return jsonify({
                "error": "Invalid ticket status"
            }), 400

        if priority is not None and priority not in {
            "low", "medium", "high", "critical"
        }:
            return jsonify({
                "error": "Invalid ticket priority"
            }), 400

        if assigned_to is not None:
            assigned_to = assigned_to.strip()

            if not valid_text(assigned_to) or not 1 <= len(assigned_to) <= 100:
                return jsonify({
                    "error": "Invalid agent identifier"
                }), 400

        if not valid_text(search):
            return jsonify({"error": "Invalid search query"}), 400

        if len(search) > 200:
            return jsonify({
                "error": "Search query is too long"
            }), 400

        conditions = []
        parameters = []

        # Enforce requester ownership before applying filters
        if g.auth_user["role"] == "requester":
            conditions.append("created_by = {p}")
            parameters.append(g.auth_user["id"])

        if status is not None:
            conditions.append("status = {p}")
            parameters.append(status)

        if priority is not None:
            conditions.append("priority = {p}")
            parameters.append(priority)

        if assigned_to is not None:
            conditions.append("assigned_to = {p}")
            parameters.append(assigned_to)

        if search:
            # Literal substring search. Percent and underscore aren't wildcards.
            if backend == "postgres":
                conditions.append(
                    "(strpos(lower(title), lower({p})) > 0 "
                    "OR strpos(lower(description), lower({p})) > 0)"
                )
            else:
                conditions.append(
                    "(instr(lower(title), lower({p})) > 0 "
                    "OR instr(lower(description), lower({p})) > 0)"
                )
            parameters.extend([search, search])

        where_clause = ""

        if conditions:
            where_clause = " WHERE " + " AND ".join(conditions)

        db = get_db()

        order_by = (
            " ORDER BY sequence_id" if backend == "postgres" else " ORDER BY rowid"
        )
        with db_transaction(db, read_only=True):
            total = execute_query(
                db,
                "SELECT COUNT(*) AS total FROM tickets" + where_clause,
                parameters,
            ).fetchone()["total"]

            rows = execute_query(
                db,
                "SELECT * FROM tickets"
                + where_clause
                + order_by
                + " LIMIT {p} OFFSET {p}",
                parameters + [limit, offset],
            ).fetchall()

        tickets = [serialize_ticket(row) for row in rows]

        response = jsonify({
            "tickets": tickets,
            "count": len(tickets),
        })

        response.headers["X-Total-Count"] = str(total)
        response.headers["X-Limit"] = str(limit)
        response.headers["X-Offset"] = str(offset)
        response.headers["Cache-Control"] = "no-store"

        return response

    @application.get("/api/tickets/<ticket_id>")
    @require_auth
    def get_ticket(ticket_id):
        ticket = find_ticket(get_db(), ticket_id)

        if ticket is None or (
            g.auth_user["role"] == "requester"
            and ticket["created_by"] != g.auth_user["id"]
        ):
            return jsonify({
                "error": "Ticket not found"
            }), 404

        return jsonify(serialize_ticket(ticket))

    def change_ticket(ticket_id, field, value):
        db = get_db()
        role = g.auth_user["role"]

        statements = {
            "status": "UPDATE tickets SET status = {p} WHERE id = {p}",
            "priority": "UPDATE tickets SET priority = {p} WHERE id = {p}",
            "assigned_to": (
                "UPDATE tickets SET assigned_to = {p} WHERE id = {p}"
            ),
        }

        with db_transaction(db):
            # Check the assignment and allowed transition after locking the row.
            ticket = find_ticket(db, ticket_id, for_update=True)

            if ticket is None:
                return jsonify({
                    "error": "Ticket not found"
                }), 404

            if role == "agent" and (
                ticket["assigned_to"] != g.auth_user["id"]
            ):
                return jsonify({
                    "error": "Permission denied"
                }), 403

            if field == "status":
                transitions = {
                    "open": {"in_progress"},
                    "in_progress": {"resolved"},
                    "resolved": {"closed"},
                    "closed": set(),
                }

                current = ticket["status"]

                if (
                    value != current
                    and value not in transitions[current]
                ):
                    return jsonify({
                        "error": "Invalid status transition"
                    }), 409

            if field == "assigned_to" and value is not None:
                agent_query = """
                    SELECT id FROM users
                    WHERE id = {p}
                        AND role = 'agent'
                        AND is_active = 1
                """
                if backend == "postgres":
                    agent_query += " FOR SHARE"
                agent = execute_query(db, agent_query, (value,)).fetchone()

                if agent is None:
                    return jsonify({
                        "error": "Invalid or inactive support agent"
                    }), 400

            old_value = ticket[field]

            if old_value != value:
                execute_query(
                    db,
                    statements[field],
                    (value, ticket_id),
                )

                record_ticket_audit(
                    db,
                    ticket_id,
                    "ticket.updated",
                    field=field,
                    old_value=old_value,
                    new_value=value,
                )

            updated = serialize_ticket(
                find_ticket(db, ticket_id)
            )

        return jsonify(updated), 200

    @application.patch("/api/tickets/<ticket_id>/status")
    @require_auth
    def update_ticket_status(ticket_id):
        if g.auth_user["role"] not in {"agent", "admin"}:
            return jsonify({"error": "Permission denied"}), 403

        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        status = data.get("status")

        if (
            not isinstance(status, str)
            or status not in {
                "open", "in_progress", "resolved", "closed"
            }
        ):
            return jsonify({
                "error": "Invalid ticket status"
            }), 400

        return change_ticket(ticket_id, "status", status)

    @application.patch("/api/tickets/<ticket_id>/priority")
    @require_auth
    def update_ticket_priority(ticket_id):
        if g.auth_user["role"] not in {"agent", "admin"}:
            return jsonify({"error": "Permission denied"}), 403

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

        return change_ticket(ticket_id, "priority", priority)

    @application.patch("/api/tickets/<ticket_id>/assignment")
    @require_auth
    def update_ticket_assignment(ticket_id):
        if g.auth_user["role"] != "admin":
            return jsonify({"error": "Permission denied"}), 403

        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "error": "A JSON object is required"
            }), 400

        if "assigned_to" not in data:
            return jsonify({
                "error": "assigned_to is required"
            }), 400

        agent = data["assigned_to"]

        if agent is not None:
            if (
                not valid_text(agent)
                or not 1 <= len(agent.strip()) <= 100
            ):
                return jsonify({
                    "error": "Invalid agent identifier"
                }), 400

            agent = agent.strip()

        return change_ticket(ticket_id, "assigned_to", agent)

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

        user = execute_query(
            db,
            """
            SELECT id, username, password_hash, role, is_active
            FROM users
            WHERE username = {p}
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

        with db_transaction(db):
            execute_query(
                db,
                """
                INSERT INTO auth_tokens (
                    token_hash, user_id, created_at, expires_at
                )
                VALUES ({p}, {p}, {p}, {p})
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

        with db_transaction(db):
            execute_query(
                db,
                """
                UPDATE auth_tokens
                SET revoked_at = {p}
                WHERE token_hash = {p}
                    AND revoked_at IS NULL
                """,
                (int(time.time()), g.auth_token_hash),
            )

        return "", 204, {
            "Cache-Control": "no-store"
        }

    @application.get("/api/tickets/<ticket_id>/audit")
    @require_auth
    def get_ticket_audit(ticket_id):
        if g.auth_user["role"] != "admin":
            return jsonify({
                "error": "Permission denied"
            }), 403

        limit_value = request.args.get("limit", "50")
        offset_value = request.args.get("offset", "0")

        if (
            not re.fullmatch(r"[0-9]{1,3}", limit_value)
            or not re.fullmatch(r"[0-9]{1,7}", offset_value)
        ):
            return jsonify({
                "error": "Invalid pagination parameters"
            }), 400

        limit = int(limit_value)
        offset = int(offset_value)

        if not 1 <= limit <= 100 or offset > 1000000:
            return jsonify({
                "error": "Invalid pagination parameters"
            }), 400

        db = get_db()

        if find_ticket(db, ticket_id) is None:
            return jsonify({
                "error": "Ticket not found"
            }), 404

        rows = execute_query(
            db,
            """
            SELECT
                ticket_audit.id,
                ticket_audit.ticket_id,
                ticket_audit.actor_id,
                users.username AS actor_username,
                ticket_audit.action,
                ticket_audit.field,
                ticket_audit.old_value,
                ticket_audit.new_value,
                ticket_audit.created_at
            FROM ticket_audit
            JOIN users
                ON ticket_audit.actor_id = users.id
            WHERE ticket_audit.ticket_id = {p}
            ORDER BY ticket_audit.id
            LIMIT {p} OFFSET {p}
            """,
            (ticket_id, limit, offset),
        ).fetchall()

        events = [dict(row) for row in rows]

        response = jsonify({
            "events": events,
            "count": len(events),
        })

        response.headers["Cache-Control"] = "no-store"

        return response

    return application


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
