import logging
import os
from contextlib import closing

import psycopg2
from fastapi import FastAPI, HTTPException
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Egypt Economic Intelligence Platform",
    description="API for Egyptian economic data and indicators.",
    version="0.2.0",
)

HEALTH_QUERY = "SELECT 1 FROM serving.v_latest_prices LIMIT 1"


def _database_targets():
    """Return the primary database followed by the optional demo snapshot."""
    connect_timeout = max(1, int(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "3")))
    primary = {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "5432")),
        "dbname": os.getenv("DB_NAME", "eco"),
        "user": os.getenv("DB_USER", "reader"),
        "password": os.getenv("DB_PASSWORD"),
        "connect_timeout": connect_timeout,
    }
    targets = [("primary", primary)]

    demo_host = os.getenv("DEMO_DB_HOST")
    if demo_host:
        demo = {
            "host": demo_host,
            "port": int(os.getenv("DEMO_DB_PORT", "5432")),
            "dbname": os.getenv("DEMO_DB_NAME", primary["dbname"]),
            "user": os.getenv("DEMO_DB_USER", primary["user"]),
            "password": os.getenv("DEMO_DB_PASSWORD", primary["password"]),
            "connect_timeout": connect_timeout,
        }
        targets.append(("demo_fallback", demo))

    return targets


def _query_database(connection_config, query: str, params=None):
    """Run one read-only query against a single database target."""
    with closing(psycopg2.connect(**connection_config)) as connection:
        connection.set_session(readonly=True)
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(query, params)
            return [dict(row) for row in cursor.fetchall()]


def fetch_all(query: str, params=None):
    """Read from primary first, then use the pre-restored demo snapshot on failure."""
    last_error = None
    for target_name, connection_config in _database_targets():
        try:
            return _query_database(connection_config, query, params)
        except psycopg2.Error as exc:
            last_error = exc
            logger.warning(
                "Read from %s database failed; trying the next configured target (%s)",
                target_name,
                type(exc).__name__,
            )

    raise HTTPException(
        status_code=503,
        detail="No configured database could serve this request",
    ) from last_error


def _database_is_available(connection_config):
    try:
        _query_database(connection_config, HEALTH_QUERY)
        return True
    except psycopg2.Error as exc:
        logger.debug("Database health probe failed (%s)", type(exc).__name__)
        return False


@app.get("/health")
def health_check():
    """Report primary/fallback readiness; keep the API healthy when demo data is available."""
    targets = _database_targets()
    availability = {
        target_name: _database_is_available(connection_config)
        for target_name, connection_config in targets
    }
    primary_available = availability.get("primary", False)
    demo_available = availability.get("demo_fallback", False)

    if not primary_available and not demo_available:
        raise HTTPException(
            status_code=503,
            detail="Primary and demo fallback databases are unavailable",
        )

    using_fallback = not primary_available and demo_available
    return {
        "status": "degraded" if using_fallback else "ok",
        "active_database": "demo_fallback" if using_fallback else "primary",
        "primary_available": primary_available,
        "demo_fallback_configured": len(targets) > 1,
        "demo_fallback_available": demo_available,
    }


@app.get("/prices/latest")
def get_latest_prices():
    return fetch_all(
        """
        SELECT *
        FROM serving.v_latest_prices
        ORDER BY product_id, source
        """
    )


@app.get("/products/{product_id}/history")
def get_product_history(product_id: str):
    return fetch_all(
        """
        SELECT *
        FROM serving.v_product_history
        WHERE product_id = %s
        ORDER BY price_date, source
        """,
        (product_id,),
    )


@app.get("/index")
def get_index():
    return fetch_all(
        """
        SELECT *
        FROM serving.v_basket_index
        ORDER BY index_date
        """
    )


@app.get("/pipeline/status")
def get_pipeline_status():
    return fetch_all(
        """
        SELECT *
        FROM serving.v_pipeline_status
        ORDER BY source
        """
    )
