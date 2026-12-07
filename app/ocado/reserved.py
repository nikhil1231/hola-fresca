"""One saved set of absolute quantities, applied once per Reserved delivery.

step() shares the shop's cross-process lock with all reads/edits and the queue.
A running row survives a crash and resumes with its original rules. Completed
and warning rows are terminal, even when settings or order contents change.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models import OcadoReservedRules, OcadoReservedRun, OcadoSharedQueue
from app.ocado import amend, orders, shared
from app.ocado.sync import cart_quantities

log = logging.getLogger(__name__)


def snapshot(db, account_id: int) -> dict:
    settings = db.scalar(select(OcadoReservedRules).where(OcadoReservedRules.account_id == account_id))
    runs = db.scalars(select(OcadoReservedRun).where(OcadoReservedRun.account_id == account_id)
                      .order_by(OcadoReservedRun.id.desc()).limit(30)).all()
    settings_revision = hashlib.sha256(f"{settings.enabled}:{settings.rules_json}".encode()).hexdigest() if settings else ""
    run_revision = f"{runs[0].id}:{runs[0].status}:{runs[0].updated_at.isoformat()}" if runs else ""
    return {"revision": f"{settings_revision}:{run_revision}" if settings or runs else None,
            "enabled": bool(settings and settings.enabled),
            "rules": json.loads(settings.rules_json) if settings else [],
            "runs": [{"order_id": row.order_id, "status": row.status, "warning": row.warning,
                      "updated_at": row.updated_at.isoformat()} for row in runs]}


def is_reserved(order: dict) -> bool:
    definition = order.get("recurringShoppingDefinition")
    return isinstance(definition, dict) and bool(definition.get("definitionId"))


def overview(db, account_id: int, client, *, now=None) -> dict:
    """Discovery is independent of whether automatic adjustments are enabled.

    A run records an attempted adjustment, not the existence of a delivery.
    Reading this page never claims a run or opens an order-edit session.
    """
    now = now or datetime.now(timezone.utc)
    result = snapshot(db, account_id)
    runs = {run["order_id"]: run for run in result["runs"]}
    pending = bool(db.scalar(select(OcadoSharedQueue.id).where(
        OcadoSharedQueue.account_id == account_id,
        OcadoSharedQueue.status.in_({"pending", "running", "failed"}))))
    deliveries = []
    for order in shared.upcoming_orders(client, now=now):
        if not is_reserved(order):
            continue
        summary = orders.summarise(order)
        run = runs.get(summary.order_id)
        cutoff = shared._date(summary.edit_until)
        if run:
            status = run["status"]
        elif not summary.editable or (cutoff and cutoff <= now):
            status = "closed"
        elif not result["rules"]:
            status = "no_rules"
        elif not result["enabled"]:
            status = "disabled"
        elif pending:
            status = "queued"
        else:
            status = "waiting"
        deliveries.append({**asdict(summary), "rule_status": status,
                           "warning": run["warning"] if run else None})
    return {**result, "deliveries": deliveries}


def _restore_separate_basket(client, separate: dict[str, int]) -> None:
    """Put back any separate-basket lines that confirming the order edit dropped."""
    if not separate:
        return
    try:
        present = cart_quantities(client.cart_view())
        missing = {sku: quantity for sku, quantity in separate.items() if present.get(sku, 0) < quantity}
        if missing:
            log.info("ocado reserved: restoring %d separate-basket line(s) after the order edit", len(missing))
            client.set_quantities(missing)
    except Exception:  # noqa: BLE001 - the order change itself succeeded
        log.warning("ocado reserved: couldn't check the separate basket after the order edit", exc_info=True)


def step(factory, *, client_factory=None, now=None) -> bool:
    now = now or datetime.now(timezone.utc)
    try:
        with shared.account_lock(blocking=False), factory() as db, shared.using_account(db):
            account = shared.find_account(db)
            if account is None:
                return False
            settings = db.scalar(select(OcadoReservedRules).where(OcadoReservedRules.account_id == account.id))
            if not settings or not settings.enabled:
                return False
            # Human edits take precedence, including failed or held batches.
            if db.scalar(select(OcadoSharedQueue.id).where(OcadoSharedQueue.account_id == account.id,
                         OcadoSharedQueue.status.in_({"pending", "running", "failed"}))):
                return False
            client = (client_factory or shared.make_client)(account.key)
            coming = shared.upcoming_orders(client, now=now)
            coming_ids = {str(order.get("orderId") or "") for order in coming}
            for order in coming:
                order_id = str(order.get("orderId") or "")
                cutoff = shared._date((order.get("dates") or {}).get("confirmOrderChangesBy"))
                if (not order_id or not is_reserved(order) or order.get("editStatus") != "EDITABLE"
                        or (cutoff and cutoff <= now)):
                    continue
                row = db.scalar(select(OcadoReservedRun).where(OcadoReservedRun.account_id == account.id,
                                                               OcadoReservedRun.order_id == order_id))
                if row and row.status != "running":
                    continue
                rules = json.loads(row.rules_json if row else settings.rules_json)
                if not rules:
                    continue
                # Never disturb an open edit session. Ocado assigns order ids even
                # to new carts; an id alone is no proof, an upcoming order's id is.
                cart = client.cart_view()
                open_edit = str((cart.get("activeCheckoutGroup") or {}).get("orderId") or "")
                if open_edit and open_edit != order_id and open_edit in coming_ids:
                    return False
                if row is not None and str((cart.get("activeCheckoutGroup") or {}).get("orderId") or "") == order_id:
                    # Only discard an edit positively tied to this interrupted
                    # run. A crash after checkout may have no edit to cancel.
                    client.cancel_order_edit(order_id, order["regionId"])
                    cart = client.cart_view()
                # A separate basket no longer blocks the rules: Ocado sets it aside
                # while the order is edited. change_order refuses if it gets
                # folded into the order, and it is put back if checkout drops it.
                separate = cart_quantities(cart)
                if row is None:
                    row = OcadoReservedRun(account_id=account.id, user_id=settings.user_id,
                                           order_id=order_id, rules_json=json.dumps(rules), status="running",
                                           updated_at=now)
                    db.add(row)
                    db.commit()  # durable claim BEFORE the first upstream mutation
                try:
                    saved = client.get_order(order_id)
                    if str(saved.get("orderId") or "") != order_id:
                        raise amend.OrderChangeError("Could not verify the Reserved order identity")
                    actual = {str(item["product"]): item["quantity"] for item in saved.get("items") or []}
                    quantities = {rule["sku"]: rule["quantity"] for rule in rules
                                  if actual.get(rule["sku"], 0) != rule["quantity"]}
                    if quantities:
                        amend.change_order(client, order_id, quantities=quantities, minimum_total=40,
                                           foreign_skus=set(separate) - set(actual))
                        _restore_separate_basket(client, separate)
                except Exception as exc:
                    row.status = "warning"
                    row.warning = f"Reserved order {order_id}: {exc}. Review this delivery; the rules will not run again automatically."
                else:
                    row.status, row.warning = "completed", None
                row.updated_at = now
                db.commit()
                return True
            return False
    except shared.SharedError:
        return False
