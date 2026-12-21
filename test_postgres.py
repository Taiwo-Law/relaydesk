import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from postgres_db import connect_local_postgres, initialize_postgres


pytestmark = pytest.mark.skipif(
    os.getenv("RELAYDESK_TEST_POSTGRES") != "1",
    reason="Local PostgreSQL integration tests not enabled",
)


@pytest.fixture
def postgres_connection():
    env_file = Path(__file__).resolve().parent / "instance" / "postgres.env"
    with connect_local_postgres(env_file) as connection:
        schema = f"test_{uuid4().hex}"

        with connection.transaction(force_rollback=True):
            connection.execute(
                sql.SQL("CREATE SCHEMA {}").format(
                    sql.Identifier(schema)
                )
            )

            connection.execute(
                sql.SQL("SET LOCAL search_path TO {}").format(
                    sql.Identifier(schema)
                )
            )

            initialize_postgres(connection)

            yield connection


def seed_user(connection, user_id="test-user"):
    connection.execute(
        """
        INSERT INTO users (
            id, username, password_hash, role
        )
        VALUES (%s, %s, %s, %s)
        """,
        (
            user_id,
            user_id,
            "test-placeholder-hash",
            "agent",
        ),
    )


def test_postgres_schema(postgres_connection):
    connection = postgres_connection

    initialize_postgres(connection)

    rows = connection.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = current_schema()
        """
    ).fetchall()

    assert {row["table_name"] for row in rows} == {
        "users",
        "tickets",
        "auth_tokens",
        "ticket_audit",
    }


def test_postgres_ticket_defaults(postgres_connection):
    connection = postgres_connection

    seed_user(connection)

    ticket = connection.execute(
        """
        INSERT INTO tickets (
            id, title, description, created_by
        )
        VALUES (%s, %s, %s, %s)
        RETURNING *
        """,
        (
            "test-ticket",
            "Printer issue",
            "Printer unavailable",
            "test-user",
        ),
    ).fetchone()

    assert ticket["status"] == "open"
    assert ticket["priority"] == "medium"
    assert ticket["assigned_to"] is None
    assert ticket["created_by"] == "test-user"
    assert ticket["sequence_id"] > 0


def test_postgres_database_constraints(
    postgres_connection
):
    connection = postgres_connection

    with pytest.raises(
        psycopg.errors.ForeignKeyViolation
    ):
        with connection.transaction():
            connection.execute(
                """
                INSERT INTO tickets (
                    id, title, description, assigned_to
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    "invalid-ticket",
                    "Test",
                    "Test",
                    "nonexistent-agent",
                ),
            )

    with pytest.raises(
        psycopg.errors.CheckViolation
    ):
        with connection.transaction():
            connection.execute(
                """
                INSERT INTO tickets (
                    id, title, description, priority
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    "invalid-priority",
                    "Test",
                    "Test",
                    "urgent",
                ),
            )

    count = connection.execute(
        "SELECT COUNT(*) AS total FROM tickets"
    ).fetchone()

    assert count["total"] == 0


def test_postgres_transaction_rollback(
    postgres_connection
):
    connection = postgres_connection

    seed_user(connection)

    with pytest.raises(RuntimeError):
        with connection.transaction():
            connection.execute(
                """
                INSERT INTO tickets (
                    id, title, description, created_by
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    "rollback-ticket",
                    "Rollback test",
                    "Testing atomicity",
                    "test-user",
                ),
            )

            connection.execute(
                """
                INSERT INTO ticket_audit (
                    ticket_id, actor_id, action, created_at
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    "rollback-ticket",
                    "test-user",
                    "ticket.created",
                    1,
                ),
            )

            raise RuntimeError("Simulated failure")

    for table in ["tickets", "ticket_audit"]:
        result = connection.execute(
            sql.SQL(
                "SELECT COUNT(*) AS total FROM {}"
            ).format(sql.Identifier(table))
        ).fetchone()

        assert result["total"] == 0
