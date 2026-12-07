"""Explicit, additive migration of existing SQLite databases for remote compute."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from sqlalchemy import inspect
from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.schema import CreateIndex, CreateTable

from backend.app.models import entities  # noqa: F401 - resolve foreign keys when called by the CLI.
from backend.app.models.compute_entities import (
    ComputeAdminInvite, ComputeEnrollment, ComputeNode, ComputePlatformAccess, RemoteExecution,
)

ORIGINAL_TABLES = (ComputeNode.__table__, ComputeEnrollment.__table__, RemoteExecution.__table__)
INVITE_TABLES = (*ORIGINAL_TABLES, ComputeAdminInvite.__table__)
TABLES = (*INVITE_TABLES, ComputePlatformAccess.__table__)


def plan(connection):
    present = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not present:
        return "not_initialized"
    if not {"users", "datasets", "training_tasks", "auth_sessions"}.issubset(present):
        return "unsupported"
    expected = {table.name for table in TABLES}
    remote = present & expected
    known_versions = ({table.name for table in version} for version in (ORIGINAL_TABLES, INVITE_TABLES, TABLES))
    if remote and remote not in known_versions:
        return "unsupported"
    for table in TABLES:
        if table.name not in remote:
            continue
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table.name})")}
        indexes = {row[1] for row in connection.execute(f"PRAGMA index_list({table.name})")}
        if columns != set(table.columns.keys()) or not {index.name for index in table.indexes} <= indexes:
            return "unsupported"
    return "current" if remote == expected else "ready"


def require_compute_schema(connection):
    if inspect(connection).get_table_names() and plan(connection.connection.driver_connection) != "current":
        raise RuntimeError("Remote compute tables need explicit migration: python scripts/migrate_compute.py --check")


def migrate_compute(engine, data_dir, *, apply=False, services_stopped=False):
    if engine.dialect.name != "sqlite" or (apply and not services_stopped):
        raise ValueError("SQLite only; apply requires stopped services")
    database = engine.url.database
    if not database or not Path(database).is_file():
        return {"state": "not_initialized"}
    uri = Path(database).resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as connection:
        state = plan(connection)
        report = {"state": state}
        if not apply or state != "ready":
            return report
        root = Path(data_dir) / "backups"
        root.mkdir(mode=0o700, exist_ok=True, parents=True)
        backup = root / f"compute-before-migration-{uuid4()}.sqlite3"
        os.close(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(backup)) as destination:
            connection.backup(destination)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        try:
            if plan(connection) != "ready":
                raise RuntimeError("Schema changed during migration")
            present = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in TABLES:
                if table.name in present:
                    continue
                connection.execute(str(CreateTable(table).compile(dialect=dialect())))
                for index in table.indexes:
                    connection.execute(str(CreateIndex(index).compile(dialect=dialect())))
            if connection.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Foreign key check failed")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        return {"state": "applied", "backup": str(backup)}
