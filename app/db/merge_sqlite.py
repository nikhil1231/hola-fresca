"""One-shot copy of what the old SQLite file collected after the 2026-11-18 move to Postgres.

The Ocado heartbeat kept writing ``holafresca.db`` (``config.DB_PATH``) until it was pointed at
``DATABASE_URL``. This copies those rows into the live database, keyed on each table's natural unique
key so nothing duplicates, and records a ``data_merges`` row so it runs once. Existing Postgres rows
are never overwritten, apart from an account's check status when the file's is newer.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, insert, select, update
from sqlalchemy.engine import Engine

from app import config
from app.db.models import (
    DataMerge, OcadoAuthEvent, Product, ProductDescription, Purchase, RetailerAccount,
)

log = logging.getLogger(__name__)

NAME = "sqlite-after-2026-11-18"
#: Auth events older than this were in the Postgres copy already (deduped anyway, this bounds the scan).
EVENTS_SINCE = datetime(2026, 11, 18)


def _rows(src, table):
    cols = {c["name"] for c in inspect(src).get_columns(table.name)}
    keep = [c for c in table.c if c.name in cols]
    return keep, src.execute(select(*keep)).mappings()


def _copy_missing(src, dst, model, key: tuple[str, ...], tweak=None, where=None) -> dict:
    table = model.__table__
    if not inspect(src).has_table(table.name):
        return {"copied": 0, "skipped": 0}
    have = {tuple(r) for r in dst.execute(select(*[table.c[k] for k in key]))}
    keep, rows = _rows(src, table)
    copied = skipped = 0
    batch = []
    for row in rows:
        values = {k: v for k, v in row.items() if k != "id"}
        if where is not None and not where(values):
            continue
        if tuple(values[k] for k in key) in have:
            skipped += 1
            continue
        if tweak is not None:
            values = tweak(values)
            if values is None:
                skipped += 1
                continue
        have.add(tuple(values[k] for k in key))
        batch.append(values)
        copied += 1
    if batch:
        dst.execute(insert(table), batch)
    return {"copied": copied, "skipped": skipped}


def _merge_accounts(src, dst) -> dict:
    """Account check status: take the file's when it saw a good check later than Postgres did."""
    table = RetailerAccount.__table__
    if not inspect(src).has_table(table.name):
        return {"copied": 0, "skipped": 0}
    updated = skipped = 0
    for row in src.execute(select(table.c.key, table.c.status, table.c.last_ok_at, table.c.last_login_at)):
        cur = dst.execute(
            select(table.c.last_ok_at, table.c.last_login_at).where(table.c.key == row.key)
        ).first()
        newer = cur is not None and row.last_ok_at is not None and (cur.last_ok_at is None or row.last_ok_at > cur.last_ok_at)
        if not newer:
            skipped += 1
            continue
        login = max([d for d in (cur.last_login_at, row.last_login_at) if d is not None], default=None)
        dst.execute(update(table).where(table.c.key == row.key).values(
            status=row.status, last_ok_at=row.last_ok_at, last_login_at=login))
        updated += 1
    return {"copied": updated, "skipped": skipped}


def merge(src: Engine, dst: Engine) -> dict:
    """Copy into ``dst`` what ``src`` has and ``dst`` lacks. One transaction; returns per-table counts."""
    out: dict = {}
    with src.connect() as s, dst.begin() as d:
        user_of = {k: u for k, u in d.execute(select(RetailerAccount.key, RetailerAccount.user_id))}
        users = {u for (u,) in d.execute(select(RetailerAccount.user_id))}

        def purchase(values):
            # Whose it is is decided by the account in Postgres, not by the file's user id.
            user = user_of.get(values["account_key"])
            if user is None:
                return None
            return {**values, "user_id": user}

        out["products"] = _copy_missing(s, d, Product, ("retailer", "sku"))
        out["product_descriptions"] = _copy_missing(s, d, ProductDescription, ("retailer", "sku"))
        out["purchases"] = _copy_missing(s, d, Purchase, ("retailer", "order_id", "sku"), tweak=purchase)
        out["retailer_accounts"] = _merge_accounts(s, d)
        out["ocado_auth_events"] = _copy_missing(
            s, d, OcadoAuthEvent, ("account_id", "rung", "outcome", "trigger", "created_at"),
            where=lambda v: v["created_at"] is not None and v["created_at"] >= EVENTS_SINCE)
        d.execute(insert(DataMerge.__table__).values(
            name=NAME, done_at=datetime.now(timezone.utc).replace(tzinfo=None), summary=json.dumps(out)))
    return out


def run_once(db_path: Path | None = None) -> dict | None:
    """Startup hook: merge the SQLite file into the configured database, once. Never raises."""
    path = db_path or config.DB_PATH
    try:
        if not os.environ.get("DATABASE_URL") or not Path(path).exists():
            return None
        from app.db.session import make_engine

        dst = make_engine()
        if dst.dialect.name == "sqlite":
            return None
        with dst.connect() as c:
            if c.execute(select(func.count()).select_from(DataMerge).where(DataMerge.name == NAME)).scalar():
                return None
        src = create_engine(f"sqlite:///file:{path}?mode=ro&uri=true", future=True)
        try:
            result = merge(src, dst)
        finally:
            src.dispose()
        for table, counts in result.items():
            log.warning("sqlite merge: %s copied=%d skipped=%d", table, counts["copied"], counts["skipped"])
        return result
    except Exception:  # noqa: BLE001 - startup must not depend on this
        log.exception("sqlite merge failed; will retry at next start")
        return None
