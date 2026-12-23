"""Upgrade a Eureka database through its published migrations in one transaction."""
import argparse
import os
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import create_engine, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.pool import NullPool

from eureka.apps.grant_runtime import grant_runtime

MIGRATIONS = Path(__file__).resolve().parent
LEGACY_HEAD = "0054_conversation_memory"
LEGACY_PARENT = "0053_private_write_status"


def migration_config(connection, *, include_legacy=False):
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    if include_legacy:
        config.set_main_option("path_separator", "os")
        config.set_main_option(
            "version_locations",
            os.pathsep.join(str(MIGRATIONS / name) for name in ("versions", "legacy_versions")),
        )
    config.attributes["connection"] = connection
    return config


def prepare_legacy_memory(connection):
    # Hold the affected tables through the downgrade, upgrade, and restoration.
    connection.exec_driver_sql("""
        LOCK TABLE public.event_inbox, public.reply_outbox IN ACCESS EXCLUSIVE MODE;
        CREATE TEMP TABLE eureka_legacy_clear_events ON COMMIT DROP AS
            SELECT tenant_id, installation_id, event_key
            FROM public.event_inbox WHERE command = 'clear_memory';
        CREATE TEMP TABLE eureka_legacy_clear_replies ON COMMIT DROP AS
            SELECT * FROM public.reply_outbox WHERE template = 'memory_cleared_v1';
    """)
    # The published downgrade reverses legacy DDL and removes its command and
    # reply values. Revision 0064 restores both from the transaction-local copies.
    command.downgrade(migration_config(connection, include_legacy=True), LEGACY_PARENT)


def upgrade_database(database_url, runtime_role=None):
    url = make_url(database_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "SELECT pg_advisory_xact_lock(hashtextextended('eureka/schema-upgrade', 0))"
        )
        heads = MigrationContext.configure(connection).get_current_heads()
        if LEGACY_HEAD in heads:
            if heads != (LEGACY_HEAD,):
                raise CommandError("The legacy memory revision must be the database's only current head")
            prepare_legacy_memory(connection)
        command.upgrade(migration_config(connection), "head")
        if runtime_role is not None:
            grant_runtime(connection.connection.driver_connection, runtime_role)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grant-runtime", action="store_true")
    args = parser.parse_args()
    try:
        runtime_role = os.environ["EUREKA_DATABASE_RUNTIME_ROLE"] if args.grant_runtime else None
        upgrade_database(os.environ["DATABASE_URL"], runtime_role)
    except (ArgumentError, KeyError, ValueError):
        raise SystemExit("Missing or invalid migration configuration") from None
    except PermissionError:
        raise SystemExit("Runtime role is missing or has incompatible privileges") from None
    except CommandError as error:
        raise SystemExit(f"Alembic upgrade failed: {error}") from None
    except (SQLAlchemyError, psycopg.Error) as error:
        original = getattr(error, "orig", error)
        state = getattr(original, "sqlstate", None)
        constraint = getattr(getattr(original, "diag", None), "constraint_name", None)
        detail = ", ".join(value for value in (state, constraint) if value)
        raise SystemExit(f"Database upgrade failed ({detail or type(original).__name__})") from None
    print("Database upgrade completed")


if __name__ == "__main__":
    main()
