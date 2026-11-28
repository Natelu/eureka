"""Trusted installation registration and readiness checks."""


def is_active_installation(conn, tenant: str, installation: str) -> bool:
    return conn.execute("""
        SELECT 1 FROM installations WHERE tenant_id=%s AND installation_id=%s AND active
    """, (tenant, installation)).fetchone() is not None


def register_installation(conn, tenant: str, installation: str) -> None:
    """Register the explicitly configured installation without reactivating an existing one."""
    if any(not isinstance(value, str) or not value or value != value.strip() or "\0" in value
           for value in (tenant, installation)):
        raise ValueError("invalid installation configuration")
    with conn.transaction():
        conn.execute("""
            INSERT INTO installations (tenant_id, installation_id, active) VALUES (%s,%s,true)
            ON CONFLICT (tenant_id, installation_id) DO NOTHING
        """, (tenant, installation))
        if not is_active_installation(conn, tenant, installation):
            raise PermissionError("installation is inactive")
