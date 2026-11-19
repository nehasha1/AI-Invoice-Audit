"""PostgreSQL access for the mock ERP: reads only the `erp` schema."""

import logging
import os

from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

log = logging.getLogger("mock_erp.db")


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value


def build_conninfo() -> str:
    return make_conninfo(
        host=_require("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_require("DB_NAME"),
        user=_require("POSTGRES_USER"),
        password=_require("POSTGRES_PASSWORD"),
        connect_timeout=5,
        application_name="mock-erp",
    )


def open_pool() -> ConnectionPool:
    """Open the pool and verify the ERP tables are readable.

    Raises RuntimeError (causing the service to exit) if the database
    is unreachable or the schema check fails.
    """
    timeout = float(os.environ.get("DB_CONNECT_TIMEOUT", "30"))
    host = os.environ.get("DB_HOST", "?")

    pool = ConnectionPool(
        build_conninfo(),
        min_size=1,
        max_size=5,
        kwargs={"row_factory": dict_row},
        open=False,
        name="erp",
    )

    try:
        pool.open(wait=True, timeout=timeout)
        with pool.connection(timeout=5) as conn:
            conn.execute("SELECT 1 FROM erp.vendors LIMIT 1")
    except PoolTimeout as exc:
        pool.close()
        raise RuntimeError(
            f"Cannot connect to PostgreSQL at {host} within {timeout:.0f}s; refusing to start"
        ) from exc
    except Exception as exc:
        pool.close()
        raise RuntimeError(
            f"Database check failed ({type(exc).__name__}: {exc}); refusing to start"
        ) from exc

    log.info("Connected to PostgreSQL at %s; erp schema is readable", host)
    return pool
