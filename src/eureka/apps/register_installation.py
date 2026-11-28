"""Explicit administrative entry point for one configured installation."""
import os

import psycopg

from eureka.identity.installations import register_installation


def main():
    try:
        tenant = os.environ["DINGTALK_TENANT_ID"]
        installation = os.environ["DINGTALK_INSTALLATION_ID"]
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
            register_installation(conn, tenant, installation)
    except (KeyError, ValueError):
        raise SystemExit("Missing or invalid registration configuration") from None
    except PermissionError:
        raise SystemExit("Installation is inactive") from None
    except psycopg.Error:
        raise SystemExit("Registration database unavailable") from None
    print("Installation is active")


if __name__ == "__main__":
    main()
