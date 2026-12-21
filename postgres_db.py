"""RelayDesk PostgreSQL schema and connections for the local Compose service."""

import os
import re
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL UNIQUE
            CHECK (username = lower(username)),
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'requester'
            CHECK (role IN ('requester', 'agent', 'admin')),
        is_active INTEGER NOT NULL DEFAULT 1
            CHECK (is_active IN (0, 1)),
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tickets (
        id TEXT PRIMARY KEY,
        sequence_id BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open'
            CHECK (
                status IN (
                    'open', 'in_progress', 'resolved', 'closed'
                )
            ),
        priority TEXT NOT NULL DEFAULT 'medium'
            CHECK (
                priority IN (
                    'low', 'medium', 'high', 'critical'
                )
            ),
        assigned_to TEXT REFERENCES users(id),
        created_by TEXT REFERENCES users(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS auth_tokens (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL
            REFERENCES users(id) ON DELETE CASCADE,
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        revoked_at BIGINT,
        CHECK (expires_at > created_at)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ticket_audit (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        ticket_id TEXT NOT NULL REFERENCES tickets(id),
        actor_id TEXT NOT NULL REFERENCES users(id),
        action TEXT NOT NULL
            CHECK (
                action IN ('ticket.created', 'ticket.updated')
            ),
        field TEXT,
        old_value TEXT,
        new_value TEXT,
        created_at BIGINT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tickets_status
    ON tickets(status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tickets_priority
    ON tickets(priority)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tickets_assigned_to
    ON tickets(assigned_to)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tickets_created_by
    ON tickets(created_by)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_auth_tokens_user_id
    ON auth_tokens(user_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_auth_tokens_expires_at
    ON auth_tokens(expires_at)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ticket_audit_ticket_id
    ON ticket_audit(ticket_id, id)
    """,
)


def connect_postgres(conninfo="", **kwargs):
    return psycopg.connect(
        conninfo,
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=5,
        **kwargs,
    )


def connect_local_postgres(env_file, *, schema="public"):
    """Read the three unquoted KEY=value entries used by RelayDesk locally."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise ValueError("Invalid PostgreSQL schema name")

    try:
        lines = Path(env_file).read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        raise RuntimeError("Missing local instance/postgres.env file") from None

    settings = {}
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise ValueError("Expected KEY=value in instance/postgres.env")
        settings[key.strip()] = value

    for key in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"):
        if not settings.get(key, "").strip():
            raise ValueError(f"Missing {key} in instance/postgres.env")

    # A single schema prevents a missing test table from resolving to public.
    return connect_postgres(
        host=os.getenv("RELAYDESK_POSTGRES_HOST", "127.0.0.1"),
        port=int(os.getenv("RELAYDESK_POSTGRES_PORT", "55432")),
        dbname=settings["POSTGRES_DB"],
        user=settings["POSTGRES_USER"],
        password=settings["POSTGRES_PASSWORD"],
        options=f"-csearch_path={schema}",
    )


def initialize_postgres(connection):
    with connection.transaction():
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
