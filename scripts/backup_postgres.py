"""Back up the local RelayDesk Compose database and perform a restore drill."""
from datetime import datetime, timezone
from pathlib import Path
import os
import subprocess
import sys
from uuid import uuid4

CONTAINER = "relaydesk-postgres"
ROLE = "relaydesk_dev"
SOURCE = "relaydesk"
TABLES = ("users", "tickets", "auth_tokens", "ticket_audit", "alembic_version")


def run(*args, stdin=None, stdout=subprocess.PIPE):
    command = ["docker", "exec"]
    if stdin is not None:
        command.append("-i")
    command.extend([CONTAINER, *args])
    return subprocess.run(command, stdin=stdin, stdout=stdout, check=True).stdout


def summary(database):
    queries = [
        f"SELECT '{name}', count(*)::text FROM public.{name}" for name in TABLES
    ]
    queries.append("SELECT 'revision', version_num FROM public.alembic_version")
    raw = run("psql", "-X", "-w", "-U", ROLE, "-d", database, "-At",
              "-v", "ON_ERROR_STOP=1", "-c", " UNION ALL ".join(queries))
    rows = sorted(raw.decode("utf-8").splitlines())
    if not any(row.startswith("revision|") for row in rows):
        raise RuntimeError("Missing Alembic revision")
    return rows


def main():
    folder = Path.home() / "RelayDesk-backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    suffix = uuid4().hex
    target = "relaydesk_restore_" + suffix
    archive = folder / f"relaydesk-{stamp}-{suffix[:8]}.dump"
    partial = archive.with_suffix(".partial")
    before = summary(SOURCE)
    try:
        with partial.open("xb") as output:
            run("pg_dump", "-w", "-U", ROLE, "-d", SOURCE, "-Fc", stdout=output)
        if not partial.stat().st_size:
            raise RuntimeError("Empty backup")
        partial.rename(archive)
    finally:
        partial.unlink(missing_ok=True)
    print("Backup saved to", archive, flush=True)
    run("createdb", "-w", "-U", ROLE, "-T", "template0", target)
    try:
        with archive.open("rb") as data:
            run("pg_restore", "-w", "-U", ROLE, "-d", target, "--no-owner",
                "--no-privileges", "--exit-on-error", "--single-transaction", stdin=data)
        restored = summary(target)
        if before != summary(SOURCE):
            raise RuntimeError("Source changed during verification. Retry when idle.")
        if before != restored:
            raise RuntimeError("Restored row counts or Alembic revisions differ")
        for row in restored:
            print(row.replace("|", " = ", 1))
    finally:
        print("Removing temporary database", target, flush=True)
        run("dropdb", "-w", "-U", ROLE, target)
    print("PASS - Backup restored. Row counts and Alembic revisions match.")


if __name__ == "__main__":
    if os.name == "posix":
        os.umask(0o077)
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"FAILED - {error}")
