"""The shared shop's identity and serialized upstream operations.

Every entry point, including reads that temporarily edit an order, holds the
same advisory lock. The lock is on disk rather than just in memory: two server
processes must not edit the same upstream cart at once. It is automatically
released on process death, which also lets the queue detect orphaned claims.
"""
from __future__ import annotations

import fcntl
import logging
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, replace
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import config
from app.db.models import Product, RetailerAccount, User, OcadoSharedSettings
from app.api.cart import _push_lock
from app.ocado import amend, shop
from app.ocado.client import OcadoClient
from app.ocado.availability import fetch_statuses
from app.ocado.session import get_shared_session

log = logging.getLogger(__name__)


class SharedError(RuntimeError):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


_selection: ContextVar[tuple[str, int] | None] = ContextVar("ocado_shared_selection", default=None)


def account_key(session: Session | None = None) -> str:
    # Never infer an account from a caller, the legacy default, or row order.
    selected = _selection.get()
    if selected is not None:
        return selected[0]
    if session is not None:
        settings = session.get(OcadoSharedSettings, 1)
        if settings is not None:
            account = session.get(RetailerAccount, settings.account_id)
            if account is None or account.retailer != "ocado":
                raise SharedError("The selected Ocado account is unavailable", 503)
            return account.key
    key = config.OCADO_SHARED_ACCOUNT_KEY
    if not key or key != key.strip():
        raise SharedError("The shared Ocado account key is not configured correctly", 503)
    return key


def selection_version(session: Session) -> int:
    selected = _selection.get()
    if selected is not None:
        return selected[1]
    settings = session.get(OcadoSharedSettings, 1)
    return settings.version if settings is not None else 0


@contextmanager
def using_account(session: Session) -> Iterator[None]:
    # Keep this ORM row alive while resolving the key/version pair. The identity
    # map uses weak references; separate uncached reads could span a selection.
    settings = session.get(OcadoSharedSettings, 1)
    current = _selection.get()
    version = current[1] if current is not None else (settings.version if settings else 0)
    token = _selection.set((account_key(session), version))
    try:
        yield
    finally:
        _selection.reset(token)


@contextmanager
def account_lock(*, blocking: bool = True) -> Iterator[None]:
    # Switching accounts and executing any batch share one cross-process lock.
    digest = hashlib.sha256(b"shared-shop").hexdigest()
    directory = config.DATA_DIR / "ocado" / "shared-locks"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{digest}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise SharedError("The shared Ocado account is busy; try again when the current operation finishes") from exc
        try:
            # The planner can be configured to use this same registry key.
            # Its read/merge/write and temporary order edits must not overlap.
            lock = _push_lock("ocado")
            if not lock.acquire(blocking=blocking):
                raise SharedError("Ocado is busy applying another basket change")
            try:
                yield
            finally:
                lock.release()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def find_account(session: Session) -> RetailerAccount | None:
    return session.scalar(select(RetailerAccount).where(
        RetailerAccount.key == account_key(session), RetailerAccount.retailer == "ocado"
    ))


def connect_account(session: Session, email: str) -> RetailerAccount:
    """Only login creates the account, owned by a non-login shared identity."""
    account = find_account(session)
    if account is not None:
        return account
    digest = hashlib.sha256(account_key(session).encode()).hexdigest()
    owner = User(email=f"ocado-shared-{digest}@internal.invalid", name="Shared Ocado account", is_admin=0)
    account = RetailerAccount(user_id=0, retailer="ocado", key=account_key(session), email=email, status="never")
    try:
        session.add(owner)
        session.flush()
        account.user_id = owner.id
        session.add(account)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        # A concurrent first login may have won. A key owned by another retailer
        # is a configuration error, not permission to choose some other account.
        account = find_account(session)
        if account is None:
            raise SharedError("The configured shared account key is already in use", 503) from exc
    return account


def require_account(session: Session) -> RetailerAccount:
    account = find_account(session)
    if account is None:
        raise SharedError("Sign in to the shared Ocado account first", 404)
    return account


def make_client(key: str) -> OcadoClient:
    return OcadoClient(get_shared_session(key))


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except ValueError:
        return None


def upcoming_orders(client: OcadoClient, *, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    return sorted((order for order in client.orders(pending=True)
                   if (start := _date((order.get("dates") or {}).get("deliveryStartDate"))) is not None
                   and start >= now and order.get("status") not in {"CANCELLED", "DELIVERED"}),
                  key=lambda order: (_date((order.get("dates") or {}).get("deliveryStartDate")), str(order.get("orderId"))))


def target(client: OcadoClient, pinned: str | None = None, *, now: datetime | None = None) -> tuple[str, dict | None]:
    coming = client.orders(pending=True)
    if pinned is not None and pinned != "cart":
        order = next((o for o in coming if str(o.get("orderId")) == pinned
                      and o.get("status") not in {"CANCELLED", "DELIVERED"}), None)
        if order is None:
            raise SharedError("The queued delivery is no longer available; cancel the queue and refresh before choosing a new target")
        return pinned, order
    now = now or datetime.now(timezone.utc)
    booked = []
    for order in coming:
        start = _date((order.get("dates") or {}).get("deliveryStartDate"))
        if start is not None and start >= now and order.get("status") not in {"CANCELLED", "DELIVERED"}:
            booked.append((start, str(order.get("orderId")), order))
    if booked:
        _, order_id, order = min(booked, key=lambda item: (item[0], item[1]))
        if pinned == "cart":
            raise SharedError("A delivery has been booked since this cart was selected; cancel the queue and refresh")
        return order_id, order
    return "cart", None


def _names(client: OcadoClient, session: Session, skus: list[str], retailer: str) -> dict[str, str]:
    known = dict(session.execute(select(Product.sku, Product.name).where(
        Product.retailer == retailer, Product.sku.in_(skus)
    )).all()) if skus else {}
    missing = [sku for sku in skus if sku not in known]
    if missing:
        try:
            known.update({sku: status.name for sku, status in
                          fetch_statuses(missing, session=client.session).items() if status.name})
        except Exception as exc:
            log.info("Shared Ocado basket could not name %d products: %s", len(missing), exc)
    return known


def _amount(value) -> float | None:
    try:
        return float(value.get("amount")) if isinstance(value, dict) else float(value)
    except (TypeError, ValueError):
        return None


def basket(client: OcadoClient, session: Session, order: dict | None, *, retailer: str,
           name_products: bool = True) -> shop.Basket:
    if order is None:
        result = shop.basket(client.cart_view(), lambda skus: _names(client, session, skus, retailer) if name_products else {})
        return replace(result, lines=tuple(replace(line, name=line.name or line.sku) for line in result.lines))
    # Decorated order reads do not open an edit session or disturb the active cart.
    raw = client.get_order(str(order["orderId"]))
    if not raw or str(raw.get("orderId", order["orderId"])) != str(order["orderId"]):
        raise SharedError("Ocado could not read this delivery's basket", 502)
    rows = raw.get("items") or []
    decorated = {line.sku: line for line in shop.order_lines(raw)}
    skus = [str(row["product"]) for row in rows if row.get("product") is not None]
    names = _names(client, session, [sku for sku in skus if sku not in decorated], retailer) if name_products else {}
    lines = []
    for row in rows:
        sku = str(row.get("product") or "")
        quantity = int(row.get("quantity") or 0)
        if sku and quantity > 0:
            if sku in decorated and decorated[sku].quantity == quantity:
                lines.append(decorated[sku])
                continue
            price = row.get("totalPrice") or (row.get("totalPrices") or {}).get("finalPrice")
            lines.append(shop.Line(sku, names.get(sku) or row.get("name") or sku, quantity, _amount(price)))
    total = _amount((raw.get("orderTotals") or order.get("orderTotals") or {}).get("finalPrice"))
    return shop.Basket(tuple(lines), total, False, order_id=str(order["orderId"]))


def project(basket: shop.Basket, actions: list[dict]) -> shop.Basket:
    lines = {line.sku: line for line in basket.lines}
    for action in actions:
        if action["kind"] != "quantity":
            continue
        sku, quantity = action["sku"], action["quantity"]
        if not quantity:
            lines.pop(sku, None)
            continue
        old = lines.get(sku)
        # A changed line has no known live cost. In particular a new product is
        # never labelled free. Basket totals remain the upstream live estimate.
        cost = old.cost if old is not None and old.quantity == quantity else None
        lines[sku] = replace(old, quantity=quantity, cost=cost,
                             original_cost=old.original_cost if old.quantity == quantity else None) if old else shop.Line(sku, action.get("name") or sku, quantity, cost)
    return replace(basket, lines=tuple(lines.values()))


def remember_products(session: Session, products: list[dict], *, retailer: str) -> None:
    """Keep details already seen in search, even if a later bulk read fails.

    A product Ocado sent without a rating gets the catalogue's, in place, so a
    search or offer card still shows its stars."""
    if not products:
        return
    known = {p.sku: p for p in session.scalars(select(Product).where(
        Product.retailer == retailer, Product.sku.in_([p["sku"] for p in products])
    ))}
    for product in products:
        cached = known.get(product["sku"])
        if cached is None:
            cached = Product(retailer=retailer, sku=product["sku"], name=product["name"])
            session.add(cached)
            known[cached.sku] = cached
        for source, target in (("name", "name"), ("image_url", "image_url"),
                               ("category", "category"), ("pack", "pack_size_raw"),
                               ("price", "price"), ("base_price", "base_price"),
                               ("rating", "avg_rating"), ("ratings_count", "ratings_count")):
            if product.get(source) is not None or (source == "base_price" and source in product and product.get("price") is not None):
                setattr(cached, target, product[source])
        if product.get("rating") is None and cached.avg_rating is not None:
            product["rating"], product["ratings_count"] = cached.avg_rating, cached.ratings_count
    session.commit()


def decorate(basket: shop.Basket, client: OcadoClient, session: Session, *, retailer: str) -> shop.Basket:
    """Fill product details without replacing confirmed totals with unit prices."""
    if not basket.lines:
        return basket
    known = {p.sku: p for p in session.scalars(select(Product).where(
        Product.retailer == retailer, Product.sku.in_([line.sku for line in basket.lines])
    ))}
    missing = [line.sku for line in basket.lines
               if not line.image_url
               or not (line.category or (known[line.sku].category if line.sku in known else None))
               or (line.cost is None and line.price is None and not (line.sku in known and known[line.sku].price is not None))]
    found = {}
    try:
        if missing:
            found = {p.sku: p for p in shop.search_results({"products": client.products(missing)}, len(missing))}
    except Exception as exc:
        log.info("Shared basket decoration unavailable: %s", exc)
    if found:
        remember_products(session, [asdict(p) for p in found.values()], retailer=retailer)
    lines = []
    for line in basket.lines:
        product, cached = found.get(line.sku), known.get(line.sku)
        category = line.category or (product.category if product else None) or (cached.category if cached else None)
        category = shop.frozen_category(category, bool(cached and cached.is_frozen))
        price = product.price if product and product.price is not None else cached.price if cached else None
        lines.append(replace(line,
            name=product.name if product else line.name or (cached.name if cached else None),
            image_url=line.image_url or (product.image_url if product else None) or (cached.image_url if cached else None),
            pack=line.pack or (product.pack if product else None) or (cached.pack_size_raw if cached else None),
            offers=line.offers or (product.offers if product else ()), category=category,
            price=price if price is not None else line.price,
            rating=line.rating if line.rating is not None else product.rating if product and product.rating is not None
            else cached.avg_rating if cached else None))
    return replace(basket, lines=tuple(lines))


def promotion(client: OcadoClient, identifier: str) -> dict:
    raw = client.promotion(identifier)
    if str(raw.get("promoId")) != identifier:
        raise SharedError("This offer is no longer available", 404)
    groups = []
    for group in raw.get("promotionGroups") or []:
        products = shop.search_results({"products": group.get("products") or []}, 2000)
        groups.append({"quantity": group.get("quantity"), "products": [asdict(p) for p in products]})
    return {"id": identifier, "label": raw.get("description") or "Ocado offer",
            "description": raw.get("longDescription"), "groups": groups}


def slots(client: OcadoClient, order: dict | None) -> list[dict]:
    items = amend.slots_for(client, order) if order is not None else client.slots()
    return [{key: value for key, value in asdict(item).items() if key != "raw"} for item in items]


def checkout_cart(client: OcadoClient) -> None:
    """Real saved-card checkout; challenges and ambiguous results are failures."""
    cards = [card for card in client.wallet_items()
             if card.get("paymentMethodType") == "CARDS" and not card.get("expired") and card.get("walletItemId")]
    if len(cards) != 1:
        raise SharedError("New-cart checkout needs exactly one usable saved card; choose a card on ocado.com", 400)
    body = {"paymentMethod": {"group": "PAY_NOW", "type": "CARDS", "toSave": False,
                              "walletItemId": cards[0]["walletItemId"]}, "redirectUrl": amend.REDIRECT_URL}
    billing = client.default_billing_address_id()
    if billing:
        body["billingAddressId"] = billing
    client.checkout_start()
    group = (client.checkout_summary().get("activeCheckoutGroup") or {})
    restrictions = group.get("checkoutRestrictions") or []
    if restrictions or group.get("canCheckout") is not True:
        raise SharedError(f"Ocado cannot check out this basket: {', '.join(map(str, restrictions)) or 'basket not ready'}", 400)
    result = client.checkout(body)
    if result.get("type") != amend.CHECKOUT_DONE:
        raise SharedError("Ocado requires payment authentication or an unsupported checkout step. Check ocado.com before trying again", 400)
    order_id = result.get("orderId")
    if not order_id:
        raise SharedError("Checkout returned without a verifiable order. Check ocado.com before trying again", 502)
    saved = client.get_order(str(order_id))
    if not saved or str(saved.get("orderId")) != str(order_id) or saved.get("status") == "CANCELLED":
        raise SharedError("Checkout completed but the new order could not be verified. Check ocado.com before trying again", 502)


APPLIED, UNCHANGED, PARTIAL, UNKNOWN = "applied", "unchanged", "partial", "unknown"


def verify(client: OcadoClient, target_id: str, actions: list[dict]) -> str:
    """Read-only: did a failed batch land on Ocado, not land at all, or something between?"""
    return read_back(client, target_id, actions)[0]


def read_back(client: OcadoClient, target_id: str, actions: list[dict]) -> tuple[str, list[dict]]:
    """Read-only: what a failed batch left on Ocado, and which of its actions are still to send.

    ``unchanged`` means every quantity and the slot still match what the shop showed
    before the batch, so resubmitting it cannot double-apply anything. ``partial`` means
    each action either landed or still shows its old value (Ocado saved the edit but
    dropped an item it couldn't supply); the actions that didn't land come back, and
    resending only those can't double-apply anything either. A checkout of the plain
    cart can't be told apart from "nothing happened", so it is ``unknown``, as is any
    value that matches neither side.
    """
    unknown = (UNKNOWN, list(actions))
    quantities = [a for a in actions if a["kind"] == "quantity"]
    slots = [a for a in actions if a["kind"] == "slot"]
    slot = slots[-1] if slots else None
    try:
        target(client, target_id)  # the delivery itself moved on: resending can't be right
    except Exception:  # noqa: BLE001
        return unknown
    try:
        if target_id == "cart":
            if any(a["kind"] == "checkout" for a in actions):
                return unknown
            from app.ocado.sync import cart_quantities

            have = cart_quantities(client.cart_view())
            slot_now = None
            if slot is not None:
                return unknown  # a cart reservation isn't cheaply readable back
        else:
            order = client.get_order(target_id)
            have = {str(item["product"]): item["quantity"] for item in order.get("items") or []}
            slot_now = str(order.get("slotId")) if order.get("slotId") is not None else None
    except Exception:  # noqa: BLE001 - can't read it back: say so, never guess
        log.warning("ocado shared: couldn't read back target %s after a failed batch", target_id, exc_info=True)
        return unknown
    landed = [have.get(a["sku"], 0) == a["quantity"] for a in quantities]
    slot_landed = slot is None or slot_now == str(slot["slot_id"])
    if all(landed) and slot_landed:
        return APPLIED, []
    if any(a.get("original_quantity") is None for a in quantities) or (
            slot is not None and slot.get("original_slot_id") is None):
        return unknown
    untouched = [have.get(a["sku"], 0) == a["original_quantity"] for a in quantities]
    slot_untouched = slot is None or slot_now == str(slot["original_slot_id"])
    if all(untouched) and slot_untouched:
        return UNCHANGED, list(actions)
    if not all(done or same for done, same in zip(landed, untouched)) or not (slot_landed or slot_untouched):
        return unknown
    if any(a["kind"] not in {"quantity", "slot"} for a in actions):
        return unknown  # only quantities and the slot can be told apart one by one
    remaining = [a for a, done in zip(quantities, landed) if not done]
    if not slot_landed:
        remaining += slots
    return PARTIAL, remaining


def execute(client: OcadoClient, target_id: str, actions: list[dict]) -> None:
    _, order = target(client, target_id)
    quantities = {action["sku"]: action["quantity"] for action in actions if action["kind"] == "quantity"}
    slot = next((action["slot_id"] for action in reversed(actions) if action["kind"] == "slot"), None)
    checkout = any(action["kind"] == "checkout" for action in actions)
    if order is not None:
        if quantities or slot:
            # This already confirms payment for the existing order. Never make a
            # second checkout because an explicit checkout action was also queued.
            amend.change_order(client, target_id, quantities=quantities or None, slot_id=slot)
        return  # an untouched booked delivery is already checked out
    if quantities:
        from app.ocado.sync import cart_quantities

        client.set_quantities(quantities)
        actual = cart_quantities(client.cart_view())
        if any(actual.get(sku, 0) != quantity for sku, quantity in quantities.items()):
            raise SharedError("Ocado did not save all the requested quantities; inspect the basket before trying again", 502)
    if slot:
        reserved = client.reserve(slot)
        if str((reserved.get("slot") or {}).get("slotId")) != slot:
            raise SharedError("Ocado did not confirm the requested delivery slot", 502)
    if checkout:
        checkout_cart(client)
