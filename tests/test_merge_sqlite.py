"""The one-shot copy of rows the old SQLite file collected after the Postgres move."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import merge_sqlite
from app.db.models import (
    DataMerge, OcadoAuthEvent, Product, ProductDescription, Purchase, RetailerAccount,
)
from app.db.session import init_db, make_engine


def _engine(path):
    engine = make_engine(path)
    init_db(engine)
    return engine


def _account(db):
    return db.scalar(select(RetailerAccount).order_by(RetailerAccount.id))


def _count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def _seed(path, order_ids, ok_at):
    engine = _engine(path)
    with Session(engine) as db:
        acct = _account(db)
        if acct is None:
            raise AssertionError("seeded account missing")
        acct.status, acct.last_ok_at = "connected", ok_at
        for oid in order_ids:
            db.add(Purchase(user_id=acct.user_id, retailer="ocado", account_key=acct.key,
                            order_id=oid, sku="s1", quantity=1, delivered_on="2026-11-20"))
        db.add(Product(retailer="ocado", sku="s1", name="Milk"))
        db.add(ProductDescription(retailer="ocado", sku="s1", packaging="blue"))
        db.add(OcadoAuthEvent(account_id=acct.key, rung="probe", outcome="ok", trigger="heartbeat",
                              created_at=datetime(2026, 11, 25, 8)))
        db.add(OcadoAuthEvent(account_id=acct.key, rung="probe", outcome="ok", trigger="heartbeat",
                              created_at=datetime(2026, 11, 1, 8)))  # before the move: not copied
        db.commit()
    return engine


def test_merge_copies_missing_rows_once_and_never_duplicates(tmp_path):
    src = _seed(tmp_path / "src.db", ["A", "B", "C"], datetime(2026, 11, 26))
    dst = _seed(tmp_path / "dst.db", ["A"], datetime(2026, 11, 20))

    first = merge_sqlite.merge(src, dst)
    assert first["purchases"] == {"copied": 2, "skipped": 1}
    assert first["products"]["copied"] == 0 and first["product_descriptions"]["copied"] == 0
    assert first["retailer_accounts"]["copied"] == 1
    assert first["ocado_auth_events"]["copied"] == 0  # same event already there

    with Session(dst) as db:
        assert _count(db, Purchase) == 3
        assert _account(db).last_ok_at == datetime(2026, 11, 26)
        assert db.get(DataMerge, merge_sqlite.NAME) is not None


def test_merge_adds_new_events_products_and_is_idempotent(tmp_path):
    src = _seed(tmp_path / "src.db", ["A"], datetime(2026, 11, 26))
    with Session(src) as db:
        db.add(Product(retailer="ocado", sku="s2", name="Eggs"))
        db.add(OcadoAuthEvent(account_id=_account(db).key, rung="silent", outcome="ok", trigger="heartbeat",
                              created_at=datetime(2026, 11, 27, 8)))
        db.commit()
    dst = _engine(tmp_path / "dst.db")
    with Session(dst) as db:  # a destination account the file's purchases belong to
        assert _account(db) is not None

    first = merge_sqlite.merge(src, dst)
    assert first["products"]["copied"] == 2 and first["ocado_auth_events"]["copied"] == 2

    # Running the copy again (the marker normally prevents it) adds nothing.
    with Session(dst) as db:
        db.delete(db.get(DataMerge, merge_sqlite.NAME))
        db.commit()
    again = merge_sqlite.merge(src, dst)
    assert all(c["copied"] == 0 for t, c in again.items() if t != "retailer_accounts")
    with Session(dst) as db:
        assert _count(db, Product) == 2 and _count(db, Purchase) == 1


def test_run_once_does_nothing_without_database_url(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    (tmp_path / "x.db").write_bytes(b"")
    assert merge_sqlite.run_once(tmp_path / "x.db") is None
