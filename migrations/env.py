"""Local PostgreSQL migrations. Read passwords only from the ignored env file."""
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import URL, create_engine
from sqlalchemy.pool import NullPool

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

if context.is_offline_mode():
    raise RuntimeError("RelayDesk baseline checks require a live local database.")

path = Path(__file__).resolve().parents[1] / "instance" / "postgres.env"
values = {}
for line in path.read_text(encoding="utf-8-sig").splitlines():
    if not line.strip() or line.lstrip().startswith("#"):
        continue
    key, sep, value = line.partition("=")
    if not sep:
        raise ValueError("Expected KEY=value in instance/postgres.env")
    values[key.strip()] = value
for key in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"):
    if not values.get(key, "").strip():
        raise ValueError(f"Missing {key} in instance/postgres.env")

url = URL.create("postgresql+psycopg", username=values["POSTGRES_USER"],
                 password=values["POSTGRES_PASSWORD"], host="127.0.0.1",
                 port=55432, database=values["POSTGRES_DB"])
engine = create_engine(url, poolclass=NullPool, hide_parameters=True,
                       connect_args={"hostaddr": "127.0.0.1", "connect_timeout": 5,
                                     "options": "-csearch_path=public"})
with engine.connect() as connection:
    context.configure(connection=connection, version_table_schema="public")
    with context.begin_transaction():
        if connection.exec_driver_sql("SELECT current_schema()").scalar_one() != "public":
            raise RuntimeError("The public schema is unavailable.")
        context.run_migrations()
