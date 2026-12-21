"""Create or verify the original four RelayDesk tables."""
from uuid import uuid4
from alembic import op

revision = "0001_relaydesk"
down_revision = None
branch_labels = None
depends_on = None

# Frozen here so future changes to postgres_db.py cannot alter this revision.
DDL = (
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

TABLES = {"users", "auth_tokens", "tickets", "ticket_audit"}


def _signature(db, schema):
    # Both schemas are inspected with their own objects visible by name.
    db.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
    result = {}
    for table in sorted(TABLES):
        columns = db.exec_driver_sql("""
            SELECT a.attname, format_type(a.atttypid, a.atttypmod),
                   a.attnotnull, a.attidentity, a.attgenerated,
                   pg_get_expr(d.adbin, d.adrelid)
            FROM pg_attribute a
            LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped
            ORDER BY a.attname
        """, (schema + "." + table,)).all()
        constraints = db.exec_driver_sql("""
            SELECT pg_get_constraintdef(oid), convalidated
            FROM pg_constraint WHERE conrelid=%s::regclass
            ORDER BY 1, 2
        """, (schema + "." + table,)).all()
        indexes = db.exec_driver_sql("""
            SELECT replace(pg_get_indexdef(indexrelid), ' ON ' || %s::text || '.', ' ON '),
                   indisvalid
            FROM pg_index WHERE indrelid=%s::regclass ORDER BY 1, 2
        """, (schema, schema + "." + table)).all()
        result[table] = (columns, constraints, indexes)
    return result


def upgrade():
    db = op.get_bind()
    found = set(db.exec_driver_sql("""
        SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relkind='r' AND relname IN ('tickets','users','auth_tokens','ticket_audit')
    """).scalars())
    if not found:
        for stmt in DDL:
            db.exec_driver_sql(stmt.replace("IF NOT EXISTS ", ""))
        return
    if found != TABLES:
        raise RuntimeError("Incomplete schema. Missing " + ", ".join(sorted(TABLES - found)))
    reference = "relaydesk_reference_" + uuid4().hex
    db.exec_driver_sql(f'CREATE SCHEMA "{reference}"')
    db.exec_driver_sql(f'SET LOCAL search_path TO "{reference}"')
    for stmt in DDL:
        db.exec_driver_sql(stmt)
    expected = _signature(db, reference)
    actual = _signature(db, "public")
    differences = [name for name in sorted(TABLES) if expected[name] != actual[name]]
    if differences:
        raise RuntimeError("Schema differs from baseline in " + ", ".join(differences))
    db.exec_driver_sql(f'DROP SCHEMA "{reference}" CASCADE')


def downgrade():
    raise RuntimeError("Cannot remove the baseline. Restore a verified backup if required.")
