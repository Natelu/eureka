"""Finish one deterministic help task and queue its public reply atomically."""
from uuid import UUID

from psycopg import Connection
from psycopg.pq import TransactionStatus

from eureka.tasks.leases import claim, finish_with_reply


def process_help(connection: Connection, tenant_id: str, installation_id: str) -> UUID | None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("worker requires its own transaction")
    with connection.transaction():
        lease = claim(connection, tenant_id, installation_id, command="help")
        if lease is None:
            return None
        finish_with_reply(connection, lease, template="help_v1")
        return lease.task_id
