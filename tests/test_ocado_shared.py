"""Shared shopping and durable queue regressions; no browser or network calls."""
from __future__ import annotations

import copy
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import config
from app.api import deps, ocado_shared
from app.cart.adapters import AuthStatus
from app.db.models import OcadoSharedQueue, PlanSettings, Product, RetailerAccount, User
from app.ocado import shared
from app.ocado.client import Slot
from app.ocado.shared_queue import QueueStore, Worker

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


def booked(order_id="order", day=2):
    return {"orderId": order_id, "status": "FUTURE", "editStatus": "EDITABLE",
            "regionId": "region", "deliveryDestinationId": "address", "slotId": "old-slot",
            "dates": {"deliveryStartDate": f"2030-01-{day:02}T10:00:00Z",
                      "deliveryEndDate": f"2030-01-{day:02}T11:00:00Z",
                      "confirmOrderChangesBy": f"2030-01-{day - 1:02}T23:00:00Z"},
            "orderTotals": {"finalPrice": {"amount": "45.00", "currency": "GBP"}},
            "items": [{"product": "milk", "quantity": 2, "totalPrice": {"amount": "3.00"}}]}


class FakeSharedClient:
    """Reusable upstream fake for shared-app integration smoke tests."""

    def __init__(self):
        self.coming = []
        self.quantities = {"milk": 2}
        self.calls = []
        self.editing = None
        self.card_items = [{"walletItemId": "card", "paymentMethodType": "CARDS", "expired": False}]
        self.checkout_type = "checkout-result-response"
        self.restrictions = []
        self.fail_checkout = False
        self.checkout_body = None
        self.saved_order = None
        self.reserved = None

    def orders(self, pending=False):
        return copy.deepcopy(self.coming)

    def get_order(self, order_id):
        self.calls.append("get_order")
        return copy.deepcopy(next((o for o in self.coming if str(o["orderId"]) == order_id), {}))

    def cart_view(self):
        self.calls.append("cart_view")
        return {"activeCheckoutGroup": {"canCheckout": True, "checkoutRestrictions": []},
                "totals": {"itemPriceAfterPromos": {"amount": "3.00"}},
                "checkoutGroups": {"assignedCheckoutGroups": [{"itemGroups": [{"items": [
                    {"productId": sku, "quantity": quantity, "itemType": "BasketItem",
                     "totalPrices": {"finalPrice": {"amount": "3.00"}}}
                    for sku, quantity in self.quantities.items() if quantity
                ]}]}]}}

    def set_quantities(self, quantities):
        self.calls.append("quantities")
        self.quantities.update(quantities)

    def slots(self, ddid=None, region=None, days=7):
        self.calls.append("slots")
        return [Slot("new-slot", start="2030-01-03T10:00:00Z", available=True)]

    def reserve(self, slot_id, ddid=None, region=None):
        self.calls.append("reserve")
        self.reserved = slot_id
        return {"slot": {"slotId": slot_id}}

    def start_order_edit(self, order_id, region):
        self.calls.append("start_edit")
        self.editing = order_id

    def cancel_order_edit(self, order_id, region):
        self.calls.append("cancel_edit")
        self.editing = None

    def wallet_items(self):
        self.calls.append("wallet")
        return self.card_items

    def order_payments(self, order_id):
        return {"payments": [{"paymentMethod": {"type": "CARDS", "group": "PAY_NOW"}}]}

    def default_billing_address_id(self):
        return "billing"

    def checkout_start(self):
        self.calls.append("checkout_start")

    def checkout_summary(self):
        self.calls.append("summary")
        return {"activeCheckoutGroup": {"canCheckout": not self.restrictions,
                                        "checkoutRestrictions": self.restrictions}}

    def checkout(self, body, order_id=None):
        self.calls.append("checkout")
        self.checkout_body = body
        if self.fail_checkout:
            raise TimeoutError("Payment response lost")
        if self.checkout_type != "checkout-result-response":
            return {"type": self.checkout_type}
        order_id = self.editing or "new-order"
        order = next((o for o in self.coming if str(o["orderId"]) == order_id), None)
        if order is None:
            order = booked(order_id)
            self.coming.append(order)
        order["items"] = [{"product": sku, "quantity": qty} for sku, qty in self.quantities.items() if qty]
        if self.reserved:
            order["slotId"] = self.reserved
        self.saved_order = order_id
        self.editing = None
        return {"type": self.checkout_type, "orderId": order_id}

    def search(self, query, size=20):
        return {}


class FakeAdapter:
    def __init__(self):
        self.keys = []
        self.state = "logged_out"

    def status(self, key):
        self.keys.append(key)
        return AuthStatus(key, self.state, "idle")

    def ensure_authenticated(self, key, **credentials):
        self.keys.append(key)
        self.state = "ready"
        return AuthStatus(key, self.state, "ready")

    def submit_otp(self, code, key):
        return self.ensure_authenticated(key)

    def hand_in_otp(self, code, key):
        return None

    def logout(self, key):
        self.keys.append(key)
        self.state = "logged_out"
        return AuthStatus(key, self.state, "idle")


@pytest.fixture
def setup_shared(factory, monkeypatch):
    monkeypatch.setattr(config, "OCADO_SHARED_ACCOUNT_KEY", "household-shared")
    with factory() as db:
        first = db.scalar(select(User).order_by(User.id))
        second = User(email="second@example.com", name="Second")
        db.add(second)
        db.commit()
        people = (first.id, second.id)
        with shared.account_lock():
            account = shared.connect_account(db, "shared@shop.example")
        owner_id = account.user_id
    return factory, people, owner_id


@pytest.fixture
def shared_api(factory, monkeypatch):
    monkeypatch.setattr(config, "OCADO_SHARED_ACCOUNT_KEY", "household-shared")
    fake, adapter = FakeSharedClient(), FakeAdapter()
    monkeypatch.setattr(shared, "make_client", lambda key: fake)
    monkeypatch.setattr(shared, "fetch_statuses", lambda *args, **kwargs: {})
    with factory() as db:
        first = db.scalar(select(User).order_by(User.id))
        first.email = "nikhilkunde1231@gmail.com"
        second = User(email="other@example.com")
        db.add(second)
        db.commit()
        people = [first.id, second.id]
    current = [people[0]]

    def session():
        with factory() as db:
            yield db

    def person():
        with factory() as db:
            return db.get(User, current[0])

    app = FastAPI()
    app.include_router(ocado_shared.router)
    app.dependency_overrides[deps.get_session] = session
    app.dependency_overrides[deps.get_session_factory] = lambda: factory
    app.dependency_overrides[deps.get_current_user] = person
    app.dependency_overrides[ocado_shared.get_shared_adapter] = lambda: adapter
    with TestClient(app) as api:
        yield api, fake, adapter, current, people


def _post(api, path, **kwargs):
    scope = api.get("/api/ocado-shared/status").json()
    kwargs["json"] = {"account_id": scope.get("account_id"), "account_version": scope.get("account_version", 0),
                      **(kwargs.get("json") or {})}
    return api.post(path, **kwargs)


def _login(api):
    return _post(api, "/api/ocado-shared/login", json={"email": "shared@shop.example", "password": "secret"})


def _quantity(sku="milk", quantity=3):
    return {"kind": "quantity", "sku": sku, "quantity": quantity}


def test_reads_do_not_create_or_choose_an_arbitrary_personal_account(shared_api, factory):
    api, _, adapter, _, _ = shared_api
    with factory() as db:
        before = db.scalar(select(func.count()).select_from(User))
    assert api.get("/api/ocado-shared/status").json()["status"] == "logged_out"
    assert api.get("/api/ocado-shared/state").status_code == 404
    assert api.get("/api/ocado-shared/queue").json()["status"] == "idle"
    with factory() as db:
        assert shared.find_account(db) is None
        assert db.scalar(select(func.count()).select_from(User)) == before
        assert db.scalar(select(RetailerAccount).where(RetailerAccount.key == "default")) is not None
    assert adapter.keys == []


def test_owner_connects_and_all_users_read_exact_configured_account_with_dedicated_owner(shared_api, factory):
    api, _, adapter, current, people = shared_api
    assert _login(api).status_code == 200
    current[0] = people[1]
    assert api.get("/api/ocado-shared/status").json()["email"] == "shared@shop.example"
    assert _post(api, "/api/ocado-shared/session/refresh", json={}).status_code == 200
    with factory() as db:
        account = shared.find_account(db)
        assert account.key == "household-shared"
        assert account.user_id not in people
        owner = db.get(User, account.user_id)
        assert owner.email and owner.name and not owner.is_admin
        assert db.scalar(select(func.count()).select_from(RetailerAccount).where(
            RetailerAccount.key == "household-shared")) == 1
    assert set(adapter.keys) == {"household-shared"}


def test_booked_delivery_is_earliest_upcoming_and_read_does_not_open_edit(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.coming = [booked("later", 5), booked("sooner", 3)]
    state = api.get("/api/ocado-shared/state").json()
    assert state["order"]["order_id"] == "sooner"
    assert state["order"]["edit_until"] == "2030-01-02T23:00:00Z"
    assert state["queue"]["target_id"] == "sooner"
    assert state["basket"]["lines"][0]["quantity"] == 2
    assert "start_edit" not in fake.calls
    assert api.get("/api/ocado-shared/slots").status_code == 200
    assert fake.calls[-3:] == ["start_edit", "slots", "cancel_edit"]
    assert fake.editing is None


def test_shared_projected_quantities_and_cancel_are_visible_across_people(shared_api):
    api, _, _, current, people = shared_api
    _login(api)
    first = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity("milk", 4)}).json()
    current[0] = people[1]
    second = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity("bread", 2), "name": "Bread"}).json()
    assert {a["user_id"] for a in second["actions"]} == set(people)
    state = api.get("/api/ocado-shared/state").json()
    assert {line["sku"]: line["quantity"] for line in state["basket"]["lines"]} == {"milk": 4, "bread": 2}
    assert all(line["cost"] is None for line in state["basket"]["lines"])
    assert state["basket"]["total"] == 3.0  # live estimate, not fabricated projected pricing
    assert state["queue"] == second  # unchanged polls must not trigger another upstream basket read
    assert api.get("/api/ocado-shared/queue").json() == second
    assert second["due_at"] >= first["due_at"]
    assert _post(api, "/api/ocado-shared/queue/cancel", json={"target_id": "cart"}).json()["actions"] == []
    assert api.get("/api/ocado-shared/state").json()["basket"]["lines"][0]["quantity"] == 2


def test_stale_target_rejected_and_browser_selection_does_not_retarget_pending_changes(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.coming = [booked("pinned", 5)]
    assert _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity()}).status_code == 409
    assert _post(api, "/api/ocado-shared/actions", json={"target_id": "pinned", **_quantity()}).status_code == 200
    fake.coming.append(booked("new-earlier", 3))
    assert api.get("/api/ocado-shared/state?target_id=pinned").json()["order"]["order_id"] == "pinned"
    assert api.get("/api/ocado-shared/state").json()["order"]["order_id"] == "new-earlier"
    assert api.get("/api/ocado-shared/queue").json()["target_id"] == "pinned"
    fake.coming = [booked("new-earlier", 3)]
    assert _post(api, "/api/ocado-shared/actions", json={"target_id": "pinned", **_quantity()}).status_code == 409
    assert "quantities" not in fake.calls


@pytest.mark.parametrize("body", [
    {"target_id": "cart", "kind": "quantity", "sku": "milk", "quantity": -1},
    {"target_id": "cart", "kind": "quantity", "sku": "milk", "quantity": 51},
    {"target_id": "cart", "kind": "quantity", "sku": "milk", "quantity": True},
    {"kind": "quantity", "sku": "milk", "quantity": 2},
    {"target_id": "cart", "kind": "checkout", "confirm": False},
    {"target_id": "cart", "kind": "checkout"},
    {"target_id": "cart", "kind": "quantity", "sku": "milk", "quantity": 2, "account_key": "default"},
])
def test_actions_validate_target_confirmation_and_absolute_quantity(shared_api, body):
    api, fake, _, _, _ = shared_api
    _login(api)
    assert _post(api, "/api/ocado-shared/actions", json=body).status_code == 422
    assert "quantities" not in fake.calls and "checkout" not in fake.calls


def test_global_debounce_last_quantity_and_slot_win_at_exact_boundary(setup_shared):
    factory, people, owner_id = setup_shared
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(quantity=3), people[0], now=NOW)
    store.enqueue("cart", "cart", {"kind": "slot", "slot_id": "first"}, people[0], now=NOW + timedelta(seconds=5))
    store.enqueue("cart", "cart", _quantity(quantity=5), people[1], now=NOW + timedelta(seconds=30))
    final = store.enqueue("cart", "cart", {"kind": "slot", "slot_id": "last"}, people[1], now=NOW + timedelta(seconds=60))
    assert final["due_at"] == (NOW + timedelta(seconds=240)).isoformat()
    assert len(final["actions"]) == 2
    assert {a["user_id"] for a in final["actions"]} == {people[1]}
    assert next(a for a in final["actions"] if a["kind"] == "quantity")["quantity"] == 5
    assert next(a for a in final["actions"] if a["kind"] == "slot")["slot_id"] == "last"
    assert store.claim(now=NOW + timedelta(seconds=239, microseconds=999999)) is None
    assert store.claim(now=NOW + timedelta(seconds=240)) is not None
    with factory() as db:
        assert db.scalar(select(OcadoSharedQueue.user_id)) == owner_id


def test_atomic_claim_has_only_one_winner_and_does_not_accept_new_actions(setup_shared):
    factory, people, _ = setup_shared
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    gate = threading.Barrier(2)
    claims = []

    def claim():
        gate.wait()
        claims.append(QueueStore(factory).claim(now=NOW + timedelta(seconds=180)))

    threads = [threading.Thread(target=claim) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(batch is not None for batch in claims) == 1
    with pytest.raises(shared.SharedError, match="running"):
        store.enqueue("cart", "cart", _quantity(), people[1], now=NOW + timedelta(seconds=180))
    with pytest.raises(shared.SharedError, match="executing"):
        store.cancel()


def test_claim_cannot_win_after_other_user_extends_timer(setup_shared):
    factory, people, _ = setup_shared
    first, second = QueueStore(factory), QueueStore(factory)
    first.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    second.enqueue("cart", "cart", _quantity(quantity=4), people[1], now=NOW + timedelta(seconds=179))
    assert first.claim(now=NOW + timedelta(seconds=180)) is None
    batch = first.claim(now=NOW + timedelta(seconds=359))
    assert batch["actions"][0]["quantity"] == 4


def test_restart_keeps_pending_but_never_replays_orphaned_running_batch(setup_shared):
    factory, people, _ = setup_shared
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    assert Worker(factory).step(now=NOW + timedelta(seconds=179)) is False
    batch = store.claim(now=NOW + timedelta(seconds=180))
    assert batch
    constructed = []
    worker = Worker(factory, client_factory=lambda key: constructed.append(key))
    assert worker.step(now=NOW + timedelta(seconds=181)) is True
    failed = store.snapshot()
    assert failed["status"] == "failed" and failed["actions"]
    assert "may have completed" in failed["error"]
    assert constructed == []
    assert worker.step(now=NOW + timedelta(days=1)) is False
    with pytest.raises(shared.SharedError, match="cancel"):
        store.enqueue("cart", "cart", _quantity(), people[1], now=NOW)
    assert store.cancel()["status"] == "idle"
    assert store.enqueue("cart", "cart", _quantity(), people[1], now=NOW)["status"] == "pending"


def test_active_executor_blocks_another_process_worker_and_mutating_requests(shared_api, factory):
    api, fake, _, _, _ = shared_api
    _login(api)
    _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity()})
    due = datetime.fromisoformat(QueueStore(factory).snapshot()["due_at"])
    entered, release = threading.Event(), threading.Event()
    original = fake.set_quantities

    def pause(quantities):
        entered.set()
        assert release.wait(5)
        return original(quantities)

    fake.set_quantities = pause
    worker = Worker(factory, client_factory=lambda key: fake)
    thread = threading.Thread(target=lambda: worker.step(now=due))
    thread.start()
    try:
        assert entered.wait(5)
        assert api.get("/api/ocado-shared/status").json()["status"] == "ready"
        assert api.get("/api/ocado-shared/queue").json()["status"] == "running"
        assert Worker(factory, client_factory=lambda key: pytest.fail("double execution")).step(now=due) is False
        assert _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity()}).status_code == 409
        assert _post(api, "/api/ocado-shared/queue/cancel", json={}).status_code == 409
    finally:
        release.set()
        thread.join()
    assert QueueStore(factory).snapshot()["status"] == "succeeded"


def test_cart_quantities_then_slot_then_real_saved_card_checkout(setup_shared):
    factory, people, _ = setup_shared
    fake, store = FakeSharedClient(), QueueStore(factory)
    # Enqueue checkout first: execution order is semantic, not insertion order.
    store.enqueue("cart", "cart", {"kind": "checkout"}, people[0], now=NOW)
    store.enqueue("cart", "cart", {"kind": "slot", "slot_id": "new-slot"}, people[1], now=NOW)
    store.enqueue("cart", "cart", _quantity(quantity=4), people[1], now=NOW)
    assert Worker(factory, client_factory=lambda key: fake).step(now=NOW + timedelta(seconds=180))
    assert store.snapshot()["status"] == "succeeded"
    assert fake.calls.index("quantities") < fake.calls.index("reserve") < fake.calls.index("checkout_start") < fake.calls.index("checkout")
    assert fake.calls.count("checkout") == 1
    assert fake.checkout_body["paymentMethod"] == {"group": "PAY_NOW", "type": "CARDS", "toSave": False, "walletItemId": "card"}
    assert fake.checkout_body["billingAddressId"] == "billing"
    assert fake.saved_order == "new-order"
    assert fake.quantities["milk"] == 4


def test_booked_changes_use_one_existing_order_amend_and_recheckout(setup_shared):
    factory, people, _ = setup_shared
    fake, store = FakeSharedClient(), QueueStore(factory)
    fake.coming = [booked()]
    for action in [{"kind": "checkout"}, _quantity(quantity=4), {"kind": "slot", "slot_id": "new-slot"}]:
        store.enqueue("order", "order", action, people[0], now=NOW)
    Worker(factory, client_factory=lambda key: fake).step(now=NOW + timedelta(seconds=180))
    assert store.snapshot()["status"] == "succeeded"
    assert fake.calls.count("start_edit") == 1 and fake.calls.count("checkout") == 1
    assert fake.saved_order == "order"
    assert fake.coming[0]["slotId"] == "new-slot"


@pytest.mark.parametrize("failure", ["challenge", "uncertain", "restrictions", "multiple-cards"])
def test_checkout_failure_is_retained_visible_and_never_replayed(setup_shared, failure):
    factory, people, _ = setup_shared
    fake, store = FakeSharedClient(), QueueStore(factory)
    if failure == "challenge":
        fake.checkout_type = "payment-session-response"
    elif failure == "uncertain":
        fake.fail_checkout = True
    elif failure == "restrictions":
        fake.restrictions = ["MISSING_SLOT"]
    else:
        fake.card_items.append({"walletItemId": "other", "paymentMethodType": "CARDS"})
    store.enqueue("cart", "cart", {"kind": "checkout"}, people[0], now=NOW)
    worker = Worker(factory, client_factory=lambda key: fake)
    worker.step(now=NOW + timedelta(seconds=180))
    queue = store.snapshot()
    assert queue["status"] == "failed" and queue["error"] and queue["actions"]
    calls = list(fake.calls)
    assert worker.step(now=NOW + timedelta(days=1)) is False
    assert fake.calls == calls
    if failure in {"restrictions", "multiple-cards"}:
        assert "checkout" not in fake.calls


def test_vanished_pinned_delivery_fails_without_touching_replacement_cart(setup_shared):
    factory, people, _ = setup_shared
    fake, store = FakeSharedClient(), QueueStore(factory)
    store.enqueue("vanished", "vanished", _quantity(), people[0], now=NOW)
    fake.coming = [booked("replacement")]
    Worker(factory, client_factory=lambda key: fake).step(now=NOW + timedelta(seconds=180))
    assert store.snapshot()["status"] == "failed"
    assert "no longer available" in store.snapshot()["error"]
    assert fake.calls == []


def test_queue_survives_database_reopen(setup_shared):
    from app.db.session import make_engine, make_session_factory

    factory, people, _ = setup_shared
    QueueStore(factory).enqueue("cart", "cart", _quantity(quantity=6), people[1], now=NOW)
    second_factory = make_session_factory(make_engine(Path(factory.kw["bind"].url.database)))
    assert QueueStore(second_factory).snapshot()["actions"][0]["quantity"] == 6


def test_older_queue_snapshot_cannot_overwrite_a_new_generation(setup_shared):
    factory, people, _ = setup_shared
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    with factory() as stale:
        old = store._row(stale)
        store.enqueue("cart", "cart", _quantity(quantity=7), people[1], now=NOW + timedelta(seconds=1))
        with pytest.raises(shared.SharedError, match="changed"):
            store._cas(stale, old, status="running")
    assert store.snapshot()["actions"][0]["quantity"] == 7


def test_other_process_holding_upstream_lock_prevents_claim(setup_shared):
    import multiprocessing

    factory, people, _ = setup_shared
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    context = multiprocessing.get_context("fork")
    entered, release = context.Event(), context.Event()

    def hold_lock():
        with shared.account_lock():
            entered.set()
            release.wait(10)

    process = context.Process(target=hold_lock)
    process.start()
    try:
        assert entered.wait(5)
        worker = Worker(factory, client_factory=lambda key: pytest.fail("executed while another process owns the account"))
        assert worker.step(now=NOW + timedelta(seconds=180)) is False
        assert store.snapshot()["status"] == "pending"
    finally:
        release.set()
        process.join(5)
        if process.is_alive():
            process.terminate()
            process.join()
    assert process.exitcode == 0


def test_queue_polling_never_reads_upstream(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    api.get("/api/ocado-shared/state")
    before = list(fake.calls)
    assert api.get("/api/ocado-shared/queue").json()["target_id"] == "cart"
    assert fake.calls == before


def test_slot_fetch_failure_still_closes_booked_order_edit(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.coming = [booked()]

    def unavailable(**kwargs):
        raise RuntimeError("Slots unavailable")

    fake.slots = unavailable
    assert api.get("/api/ocado-shared/slots").status_code == 502
    assert fake.calls[-2:] == ["start_edit", "cancel_edit"]
    assert fake.editing is None


def test_new_booking_after_cart_selection_does_not_mutate_active_cart(setup_shared):
    factory, people, _ = setup_shared
    fake, store = FakeSharedClient(), QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    fake.coming = [booked("externally-booked")]
    Worker(factory, client_factory=lambda key: fake).step(now=NOW + timedelta(seconds=180))
    assert store.snapshot()["status"] == "failed"
    assert "booked since" in store.snapshot()["error"]
    assert fake.calls == []


def test_unverified_checkout_never_reports_success(setup_shared):
    factory, people, _ = setup_shared
    fake, store = FakeSharedClient(), QueueStore(factory)
    fake.get_order = lambda order_id: {}
    store.enqueue("cart", "cart", {"kind": "checkout"}, people[0], now=NOW)
    Worker(factory, client_factory=lambda key: fake).step(now=NOW + timedelta(seconds=180))
    assert fake.calls.count("checkout") == 1
    assert store.snapshot()["status"] == "failed"
    assert "could not be verified" in store.snapshot()["error"]


def test_shared_queue_migration_accepts_durable_actions_on_existing_database(setup_shared):
    from sqlalchemy import text
    from app.db.session import init_db

    factory, people, _ = setup_shared
    engine = factory.kw["bind"]
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE ocado_shared_queue"))
        connection.execute(text("UPDATE alembic_version SET version_num = '0017_purchases'"))
    init_db(engine)
    store = QueueStore(factory)
    accepted = store.enqueue("cart", "cart", _quantity(quantity=8), people[1], now=NOW)
    assert QueueStore(factory).snapshot() == accepted
    assert accepted["actions"][0]["user_id"] == people[1]


def test_planner_push_lock_prevents_shared_execution(setup_shared):
    from app.api.cart import _push_lock

    factory, people, _ = setup_shared
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    worker = Worker(factory, client_factory=lambda key: pytest.fail("overlapped planner push"))
    with _push_lock("ocado"):
        assert worker.step(now=NOW + timedelta(seconds=180)) is False
    assert store.snapshot()["status"] == "pending"


def test_shared_basket_uses_ocado_without_changing_personal_retailer(shared_api, factory):
    api, _, _, current, _ = shared_api
    _login(api)
    with factory() as db:
        db.add(PlanSettings(user_id=current[0], retailer="sainsburys", anchor_week_start="2030-01-07"))
        db.add_all([
            Product(retailer="ocado", sku="milk", name="Ocado whole milk"),
            Product(retailer="sainsburys", sku="milk", name="Different shop's milk"),
        ])
        db.commit()
    assert api.get("/api/ocado-shared/state").json()["basket"]["lines"][0]["name"] == "Ocado whole milk"
    with factory() as db:
        assert db.scalar(select(PlanSettings.retailer).where(PlanSettings.user_id == current[0])) == "sainsburys"


def _add_anuja(factory, people):
    with factory() as db:
        person = db.get(User, people[1])
        person.name = "Anuja"
        account = RetailerAccount(user_id=person.id, retailer="ocado", key="anuja", email="anuja@example.com", status="connected")
        db.add(account)
        db.commit()
        return account.id


def test_shared_account_defaults_to_anuja_and_lists_connections(shared_api, factory, monkeypatch):
    api, _, _, _, people = shared_api
    anuja = _add_anuja(factory, people)
    monkeypatch.setattr(config, "OCADO_SHARED_ACCOUNT_KEY", "anuja")
    status = api.get("/api/ocado-shared/status").json()
    assert status["account_id"] == anuja and status["account_version"] == 0
    assert next(a for a in status["accounts"] if a["id"] == anuja)["label"] == "Anuja"


def test_account_choice_is_shared_persisted_and_used_by_worker(shared_api, factory, monkeypatch):
    from app.db.models import OcadoSharedSettings
    from app.db.session import make_engine, make_session_factory
    api, fake, _, current, people = shared_api
    _login(api)
    anuja = _add_anuja(factory, people)
    chosen = _post(api, "/api/ocado-shared/account", json={"selected_account_id": anuja})
    assert chosen.status_code == 200
    assert chosen.json()["account_id"] == anuja and chosen.json()["account_version"] == 1
    current[0] = people[1]
    assert api.get("/api/ocado-shared/status").json()["account_id"] == anuja
    reopened = make_session_factory(make_engine(Path(factory.kw["bind"].url.database)))
    with reopened() as db:
        assert shared.find_account(db).key == "anuja"
        assert db.get(OcadoSharedSettings, 1).user_id == people[0]
    called = []
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    Worker(factory, client_factory=lambda key: called.append(key) or fake).step(now=NOW + timedelta(seconds=180))
    assert called == ["anuja"] and store.snapshot()["status"] == "succeeded"


@pytest.mark.parametrize("path,body", [
    ("actions", {"target_id": "cart", "kind": "quantity", "sku": "milk", "quantity": 4}),
    ("queue/cancel", {"target_id": "cart"}),
    ("session/refresh", {}), ("logout", {}), ("otp", {"code": "123456"}),
    ("login", {"email": "old@example.com", "password": "secret"}),
])
def test_account_switch_rejects_stale_writes_even_with_same_cart_target(shared_api, factory, path, body):
    api, fake, _, _, people = shared_api
    _login(api)
    old = api.get("/api/ocado-shared/status").json()
    stale = {k: old[k] for k in ("account_id", "account_version")}
    anuja = _add_anuja(factory, people)
    assert _post(api, "/api/ocado-shared/account", json={"selected_account_id": anuja}).status_code == 200
    assert _post(api, f"/api/ocado-shared/{path}", json={**body, **stale}).status_code == 409
    # Switching back does not make an old tab's generation valid again.
    assert _post(api, "/api/ocado-shared/account", json={"selected_account_id": old["account_id"]}).status_code == 200
    assert _post(api, f"/api/ocado-shared/{path}", json={**body, **stale}).status_code == 409
    assert fake.calls == []


@pytest.mark.parametrize("status", ["pending", "running", "failed"])
def test_account_switch_requires_resolving_active_queue(shared_api, factory, status):
    api, _, _, _, people = shared_api
    _login(api)
    anuja = _add_anuja(factory, people)
    store = QueueStore(factory)
    store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    with factory() as db:
        row = store._row(db)
        row.status = status
        db.commit()
    response = _post(api, "/api/ocado-shared/account", json={"selected_account_id": anuja})
    assert response.status_code == 409
    assert store.snapshot()["status"] == status
    with factory() as db:
        assert shared.find_account(db).key == "household-shared"


def test_account_switch_rejects_other_retailers_and_requires_selection_token(shared_api, factory):
    api, _, _, _, people = shared_api
    _login(api)
    with factory() as db:
        account = RetailerAccount(user_id=people[1], retailer="sainsburys", key="other-retailer", status="connected")
        db.add(account)
        db.commit()
        identifier = account.id
    assert _post(api, "/api/ocado-shared/account", json={"selected_account_id": identifier}).status_code == 404
    assert api.request("POST", "/api/ocado-shared/logout", json={}).status_code == 422


def test_shared_settings_migration_preserves_existing_queue(setup_shared):
    from sqlalchemy import text
    from app.db.session import init_db
    factory, people, _ = setup_shared
    store = QueueStore(factory)
    queued = store.enqueue("cart", "cart", _quantity(), people[0], now=NOW)
    engine = factory.kw["bind"]
    with engine.begin() as db:
        db.execute(text("DROP TABLE ocado_shared_settings"))
        db.execute(text("UPDATE alembic_version SET version_num='0018_ocado_shared_queue'"))
    init_db(engine)
    assert store.snapshot() == queued


OFFER_ID = "f1dec8f0-2754-412a-ab46-d4f793e94ee1"


def _offer_payload():
    return {"promoId": OFFER_ID, "description": "Buy any 3 for £12", "longDescription": "Subject to availability.",
            "promotionGroups": [{"quantity": 3, "products": [
                {"productId": sku, "name": name, "price": {"amount": "6.95"}, "available": True,
                 "image": {"src": "https://www.ocado.com/images-v3/fish.jpg"},
                 "promotions": [{"promoId": OFFER_ID, "description": "Buy any 3 for £12", "requiredProductQuantity": 3}]}
                for sku, name in [("bream", "Sea bream"), ("salmon", "Salmon")]
            ]}]}


def _offer_selection():
    return {"target_id": "cart", "offer_id": OFFER_ID, "items": [
        {"sku": "bream", "quantity": 2, "existing_quantity": 0},
        {"sku": "salmon", "quantity": 1, "existing_quantity": 0}]}


def test_decorated_order_keeps_photos_and_allocated_multibuy_prices(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    order = booked()
    order["items"] = [{"product": "bream", "quantity": 2}, {"product": "salmon", "quantity": 1}]
    order["groupedProducts"] = {"products": [
        {"productId": sku, "name": name, "quantity": quantity,
         "prices": {"retail": {"amount": retail}, "offered": {"amount": offered}},
         "image": {"src": "https://www.ocado.com/images-v3/fish.jpg"},
         "packInfo": {"packSizeDescription": "220g"},
         "promotions": [{"promotionId": OFFER_ID, "name": "Buy any 3 for £12"}]}
        for sku, name, quantity, retail, offered in [
            ("bream", "Sea bream", 2, "13.90", "8.08"), ("salmon", "Salmon", 1, "6.75", "3.92")]
    ]}
    fake.coming = [order]
    state = api.get("/api/ocado-shared/state").json()
    lines = state["basket"]["lines"]
    assert sum(line["cost"] for line in lines) == 12.0
    assert lines[0]["cost"] == 8.08 and lines[0]["original_cost"] == 13.9
    assert lines[0]["pack"] == "220g" and lines[0]["image_url"].endswith("fish.jpg")
    assert lines[0]["offers"][0]["id"] == OFFER_ID
    assert "start_edit" not in fake.calls
    _post(api, "/api/ocado-shared/actions", json={"target_id": "order", **_quantity("bream", 3)})
    projected = api.get("/api/ocado-shared/state").json()["basket"]["lines"][0]
    assert projected["quantity"] == 3 and projected["cost"] is None and projected["original_cost"] is None
    assert projected["image_url"] == lines[0]["image_url"] and projected["offers"] == lines[0]["offers"]


def test_offer_browsing_and_atomic_selection_share_existing_queue(shared_api):
    api, fake, _, current, people = shared_api
    _login(api)
    fake.promotion = lambda identifier: _offer_payload()
    offer = api.get(f"/api/ocado-shared/offers/{OFFER_ID}").json()
    assert offer["groups"][0]["quantity"] == 3
    assert offer["groups"][0]["products"][0]["offers"][0]["required_quantity"] == 3
    _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity("milk", 4)})
    current[0] = people[1]
    response = _post(api, "/api/ocado-shared/offer-items", json=_offer_selection())
    assert response.status_code == 200, response.text
    queue = response.json()
    assert {a["sku"]: a["quantity"] for a in queue["actions"]} == {"milk": 4, "bream": 2, "salmon": 1}
    assert {a["user_id"] for a in queue["actions"] if a["sku"] != "milk"} == {people[1]}
    assert api.get("/api/ocado-shared/queue").json() == queue
    assert not any(call in fake.calls for call in ("quantities", "checkout", "start_edit"))


@pytest.mark.parametrize("quantities", [(4, 2), (2, 0), (3, 1)])
def test_single_group_offer_takes_several_sets_or_extras(shared_api, quantities):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.promotion = lambda identifier: _offer_payload()
    body = _offer_selection()
    body["items"] = [{"sku": sku, "quantity": quantity, "existing_quantity": 0}
                     for sku, quantity in zip(["bream", "salmon"], quantities) if quantity]
    response = _post(api, "/api/ocado-shared/offer-items", json=body)
    assert response.status_code == 200, response.text
    assert {a["sku"]: a["quantity"] for a in response.json()["actions"]} == {
        sku: quantity for sku, quantity in zip(["bream", "salmon"], quantities) if quantity}


@pytest.mark.parametrize("case", ["incomplete", "unknown", "out-of-stock", "duplicate", "stale-quantity", "stale-target", "stale-account", "grouped", "overlap"])
def test_invalid_offer_selection_never_partially_queues(shared_api, case):
    api, fake, _, _, _ = shared_api
    _login(api)
    payload, body = _offer_payload(), _offer_selection()
    if case == "incomplete":  # one set of mains but two sides
        payload["promotionGroups"].append({"quantity": 1, "products": [{"productId": "side", "name": "Side dish", "available": True}]})
        body["items"].append({"sku": "side", "quantity": 2, "existing_quantity": 0})
    if case == "unknown": body["items"][1]["sku"] = "other"
    if case == "out-of-stock": payload["promotionGroups"][0]["products"][0]["available"] = False
    if case == "duplicate": body["items"][1]["sku"] = "bream"
    if case == "stale-quantity": body["items"][1]["existing_quantity"] = 1
    if case == "stale-target": body["target_id"] = "old"
    if case == "stale-account": body["account_version"] = 99
    if case == "grouped": payload["promotionGroups"].append({"quantity": 1, "products": [{"productId": "side", "name": "Side dish", "available": True}]})
    if case == "overlap": payload["promotionGroups"].append(copy.deepcopy(payload["promotionGroups"][0]))
    fake.promotion = lambda identifier: payload
    before = api.get("/api/ocado-shared/state").json()["queue"]
    response = _post(api, "/api/ocado-shared/offer-items", json=body)
    assert response.status_code == 409, response.text
    assert api.get("/api/ocado-shared/queue").json() == before


def test_multi_group_offer_requires_each_group(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    payload = _offer_payload()
    payload["promotionGroups"][0]["quantity"] = 2
    payload["promotionGroups"].append({"quantity": 1, "products": [{"productId": "side", "name": "Side dish", "available": True}]})
    fake.promotion = lambda identifier: payload
    body = _offer_selection()
    body["items"] = [{"sku": "bream", "quantity": 2, "existing_quantity": 0}, {"sku": "side", "quantity": 1, "existing_quantity": 0}]
    assert _post(api, "/api/ocado-shared/offer-items", json=body).status_code == 200


def test_active_cart_and_new_items_get_product_photos(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.products = lambda skus: [{"productId": sku, "name": sku.title(), "available": True,
                                  "image": {"src": f"https://www.ocado.com/{sku}.jpg"}}
                                 for sku in skus]
    _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity("bread", 1)})
    lines = api.get("/api/ocado-shared/state").json()["basket"]["lines"]
    assert all(line["image_url"] for line in lines)
    assert next(line for line in lines if line["sku"] == "bread")["cost"] is None


@pytest.mark.parametrize("sku,original,changed", [("bread", 0, 1), ("milk", 2, 5), ("milk", 2, 0)])
def test_reversing_item_edits_clears_queue_without_upstream_writes(shared_api, factory, sku, original, changed):
    api, fake, _, current, people = shared_api
    _login(api)
    first = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity(sku, changed)}).json()
    assert first["actions"][0]["original_quantity"] == original
    # A different household member and a fresh QueueStore still see the same
    # starting point; the comparison is durable rather than browser-local.
    current[0] = people[1]
    assert QueueStore(factory).snapshot()["actions"][0]["original_quantity"] == original
    reverted = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity(sku, original)}).json()
    assert reverted["status"] == "idle"
    assert reverted["actions"] == [] and reverted["due_at"] is None
    assert not Worker(factory, client_factory=lambda key: fake).step(now=NOW)
    assert "quantities" not in fake.calls and "checkout" not in fake.calls


def test_reversing_one_edit_keeps_only_other_net_changes(shared_api):
    api, _, _, _, _ = shared_api
    _login(api)
    for sku, quantity in [("bread", 1), ("milk", 3), ("milk", 4), ("milk", 2)]:
        response = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity(sku, quantity)})
        assert response.status_code == 200
    final = response.json()
    assert final["status"] == "pending"
    assert [(action["sku"], action["quantity"]) for action in final["actions"]] == [("bread", 1)]
    assert api.get("/api/ocado-shared/state").json()["confirmed_quantities"] == {"milk": 2}


def test_restoring_original_delivery_time_clears_only_slot_edit(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.coming = [booked()]
    _post(api, "/api/ocado-shared/actions", json={"target_id": "order", **_quantity("milk", 3)})
    for slot_id in ["new-slot", "another-slot", "old-slot"]:
        response = _post(api, "/api/ocado-shared/actions", json={"target_id": "order", "kind": "slot", "slot_id": slot_id})
        assert response.status_code == 200
    assert [action["kind"] for action in response.json()["actions"]] == ["quantity"]
    assert "reserve" not in fake.calls and "start_edit" not in fake.calls


def test_offer_items_can_be_fully_reversed(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.promotion = lambda identifier: _offer_payload()
    response = _post(api, "/api/ocado-shared/offer-items", json=_offer_selection())
    assert response.status_code == 200
    for action in response.json()["actions"]:
        assert action["original_quantity"] == 0
        reverted = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity(action["sku"], 0)})
        assert reverted.status_code == 200
    assert reverted.json()["actions"] == []
    assert reverted.json()["status"] == "idle"


@pytest.mark.parametrize("path,body", [
    ("account", {"selected_account_id": 1}),
    ("login", {"email": "other@ocado.example", "password": "secret"}),
    ("otp", {"code": "123456"}),
    ("logout", {}),
])
def test_only_named_owner_can_change_shared_settings(shared_api, factory, path, body):
    api, _, adapter, current, people = shared_api
    assert _login(api).status_code == 200
    assert api.get("/api/ocado-shared/status").json()["can_manage_settings"] is True
    current[0] = people[1]
    # Even a catalogue admin cannot access the owner's account settings.
    with factory() as db:
        db.get(User, people[1]).is_admin = 1
        db.commit()
    status = api.get("/api/ocado-shared/status").json()
    assert status["can_manage_settings"] is False and status["accounts"] == []
    before = list(adapter.keys)
    denied = api.post(f"/api/ocado-shared/{path}", json={
        "account_id": status["account_id"], "account_version": status["account_version"], **body})
    assert denied.status_code == 403
    assert adapter.keys == before
    # Shopping and shared session recovery still work for the household.
    assert api.get("/api/ocado-shared/state").status_code == 200
    assert _post(api, "/api/ocado-shared/session/refresh", json={}).status_code == 200



def test_delivery_selection_reads_the_requested_basket_without_persisting_it(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    first, later = booked("first", 3), booked("later", 5)
    later["items"] = [{"product": "bread", "quantity": 4}]
    fake.coming = [later, first]
    listed = api.get("/api/ocado-shared/deliveries").json()["items"]
    assert [item["order_id"] for item in listed] == ["first", "later"]
    selected = api.get("/api/ocado-shared/state?target_id=later").json()
    assert selected["target_id"] == "later"
    assert selected["order"]["order_id"] == "later"
    assert selected["earlier_delivery"]["order_id"] == "first"
    assert [item["order_id"] for item in selected["deliveries"]] == ["first", "later"]
    assert selected["confirmed_quantities"] == {"bread": 4}
    fresh = api.get("/api/ocado-shared/state").json()
    assert fresh["order"]["order_id"] == "first"
    assert fresh["earlier_delivery"] is None
    assert "start_edit" not in fake.calls


def test_selected_delivery_receives_changes_and_other_baskets_are_not_projected(shared_api, factory):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.coming = [booked("first", 3), booked("later", 5)]
    accepted = _post(api, "/api/ocado-shared/actions", json={"target_id": "later", **_quantity("milk", 5)})
    assert accepted.status_code == 200
    assert accepted.json()["target_id"] == "later"
    assert api.get("/api/ocado-shared/state?target_id=later").json()["basket"]["lines"][0]["quantity"] == 5
    first = api.get("/api/ocado-shared/state").json()
    assert first["target_id"] == "first"
    assert first["basket"]["lines"][0]["quantity"] == 2
    denied = _post(api, "/api/ocado-shared/actions", json={"target_id": "first", **_quantity("milk", 6)})
    assert denied.status_code == 409
    assert QueueStore(factory).snapshot()["actions"][0]["quantity"] == 5
    assert Worker(factory, client_factory=lambda key: fake).step(now=NOW)
    assert fake.saved_order == "later"
    assert fake.coming[0]["items"][0]["quantity"] == 2


@pytest.mark.parametrize("kind,extra", [("quantity", {"sku": "milk", "quantity": 3}),
                                       ("slot", {"slot_id": "new-slot"}),
                                       ("checkout", {"confirm": True})])
def test_closed_selected_delivery_rejects_every_edit_before_queueing(shared_api, kind, extra):
    api, fake, _, _, _ = shared_api
    _login(api)
    closed = booked("closed", 3)
    closed["dates"]["confirmOrderChangesBy"] = "2020-01-01T20:00:00Z"
    fake.coming = [closed, booked("later", 5)]
    response = _post(api, "/api/ocado-shared/actions", json={"target_id": "closed", "kind": kind, **extra})
    assert response.status_code == 409 and "closed" in response.json()["detail"]
    assert api.get("/api/ocado-shared/queue").json()["actions"] == []
    assert "start_edit" not in fake.calls and "quantities" not in fake.calls


def test_delivery_picker_excludes_past_cancelled_and_delivered_orders(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    past = booked("past", 3)
    past["dates"]["deliveryStartDate"] = "2020-01-01T10:00:00Z"
    cancelled, delivered = booked("cancelled", 4), booked("delivered", 5)
    cancelled["status"], delivered["status"] = "CANCELLED", "DELIVERED"
    fake.coming = [cancelled, delivered, past, booked("future", 6)]
    assert [item["order_id"] for item in api.get("/api/ocado-shared/deliveries").json()["items"]] == ["future"]
    for identifier in ["past", "cancelled", "delivered", "unknown"]:
        assert api.get(f"/api/ocado-shared/state?target_id={identifier}").status_code == 409


def test_basket_categories_use_current_retailer_even_when_photos_exist(factory):
    from app.ocado import shop

    with factory() as db:
        db.add_all([
            Product(retailer="ocado", sku="category-milk", name="Milk", category="Fresh & Chilled Food > Dairy"),
            Product(retailer="sainsburys", sku="category-milk", name="Milk", category="Wrong department"),
        ])
        db.commit()
        class NoFetch:
            def products(self, skus):
                assert skus == ["unknown"], "Only lines the catalogue has no aisle for need an upstream call"
                return []
        original = shop.Basket((shop.Line("category-milk", "Milk", 2, 3.0, image_url="milk.jpg"),
                                shop.Line("unknown", "Unknown", 1, 2.0, image_url="unknown.jpg")), 5.0, False)
        result = shared.decorate(original, NoFetch(), db, retailer="ocado")
        assert result.lines[0].category == "Fresh & Chilled Food > Dairy"
        assert result.lines[1].category is None
        assert result.lines[0].cost == 3.0
        assert result.lines[0].image_url == "milk.jpg"


def test_new_basket_lines_keep_live_product_categories(factory):
    from app.ocado import shop

    class Products:
        def products(self, skus):
            return [{"productId": "new-fruit", "name": "Apples", "category": "Fresh & Chilled Food > Fruit",
                     "image": {"src": "apples.jpg"}}]
    with factory() as db:
        original = shop.Basket((shop.Line("new-fruit", "Apples", 1, None),), None, False)
        result = shared.decorate(original, Products(), db, retailer="ocado")
        assert result.lines[0].category == "Fresh & Chilled Food > Fruit"
        assert result.lines[0].cost is None


def test_pictured_frozen_lines_without_an_aisle_are_filed_as_frozen(factory):
    from app.ocado import shop

    class Products:
        def products(self, skus):
            return [{"productId": "nuggets", "name": "Nuggets", "image": {"src": "n.jpg"},
                     "iconAttributes": [{"label": "Frozen", "file": "frozen"}]}]
    with factory() as db:
        original = shop.Basket((shop.Line("nuggets", "Nuggets", 1, 2.0, image_url="n.jpg"),), 2.0, False)
        result = shared.decorate(original, Products(), db, retailer="ocado")
        assert result.lines[0].category == "Frozen Food"


def test_undo_one_change_preserves_others_and_last_undo_empties_queue(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    first = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity()}).json()["actions"][0]
    queued = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity("bread", 1)}).json()
    before_calls = list(fake.calls)
    response = _post(api, "/api/ocado-shared/queue/undo", json={"target_id": "cart", "action_id": first["id"]})
    assert response.status_code == 200, response.text
    remaining = response.json()
    assert [action["sku"] for action in remaining["actions"]] == ["bread"]
    assert remaining["status"] == "pending" and remaining["due_at"]
    assert fake.calls == before_calls  # undo only drops queued work; no Ocado edit session
    last = _post(api, "/api/ocado-shared/queue/undo", json={"target_id": "cart", "action_id": remaining["actions"][0]["id"]}).json()
    assert last["status"] == "idle" and not last["actions"] and last["due_at"] is None
    assert api.get("/api/ocado-shared/state").json()["basket"]["lines"][0]["quantity"] == 2


@pytest.mark.parametrize("case", ["stale-action", "wrong-target", "wrong-account", "running", "failed"])
def test_undo_rejects_stale_or_started_changes(shared_api, factory, case):
    api, _, _, _, _ = shared_api
    _login(api)
    queued = _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity()}).json()
    body = {"target_id": "cart", "action_id": queued["actions"][0]["id"]}
    if case == "stale-action":
        _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity(quantity=4)})
    if case == "wrong-target": body["target_id"] = "other"
    if case == "wrong-account": body["account_version"] = 999
    if case in {"running", "failed"}:
        with factory() as db:
            row = db.scalar(select(OcadoSharedQueue))
            row.status = case
            db.commit()
    before = api.get("/api/ocado-shared/queue").json()
    response = _post(api, "/api/ocado-shared/queue/undo", json=body)
    assert response.status_code == 409, response.text
    assert api.get("/api/ocado-shared/queue").json() == before


def test_removed_product_picture_remains_available_in_change_details(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    order = booked()
    photo = "https://www.ocado.com/images-v3/milk.jpg"
    order["groupedProducts"] = {"products": [{"productId": "milk", "name": "Milk", "quantity": 2,
        "image": {"src": photo}, "prices": {"offered": {"amount": "3.00"}}}]}
    fake.coming = [order]
    _post(api, "/api/ocado-shared/actions", json={"target_id": "order", **_quantity(quantity=0)})
    state = api.get("/api/ocado-shared/state").json()
    assert state["basket"]["lines"] == []
    assert state["change_products"]["milk"]["image_url"] == photo
    assert state["confirmed_lines"][0]["sku"] == "milk"
    assert state["confirmed_lines"][0]["quantity"] == 2


def test_product_details_returns_compact_live_product_data(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.products = lambda skus: [{"productId": "milk", "retailerProductId": "123", "name": "Whole Milk",
                                  "packSizeDescription": "2 pints", "price": {"amount": "1.65"},
                                  "image": {"src": "milk.jpg"}, "guaranteedProductLife": {"quantity": 5, "unit": "DAY"},
                                  "promotions": [{"promoId": OFFER_ID, "description": "2 for £3"}]}]
    fake.product_description = lambda product_id: "Fresh whole milk" if product_id == "123" else None
    response = api.get("/api/ocado-shared/products/milk")
    assert response.status_code == 200, response.text
    product = response.json()["product"]
    assert product["name"] == "Whole Milk" and product["price"] == 1.65
    assert product["pack"] == "2 pints" and product["image_url"] == "https://www.ocado.com/milk.jpg"
    assert product["description"] == "Fresh whole milk"
    assert product["offers"][0]["label"] == "2 for £3"
    assert product["shelf_life_days"] == 5


def test_product_details_missing_description_preserves_basic_details(shared_api):
    api, fake, _, _, _ = shared_api
    _login(api)
    fake.products = lambda skus: [{"productId": "milk", "retailerProductId": "123", "name": "Milk"}]
    def fail(product_id):
        raise RuntimeError("Page unavailable")
    fake.product_description = fail
    product = api.get("/api/ocado-shared/products/milk").json()["product"]
    assert product["name"] == "Milk" and product["description"] is None
    assert product["description_unavailable"] is True
    assert product["shelf_life_days"] is None
    fake.products = lambda skus: [{"productId": "other", "name": "Wrong product"}]
    assert api.get("/api/ocado-shared/products/milk").status_code == 404

class _ReadBack:
    """Only what verify() reads: the order as Ocado shows it after a failed run."""

    def __init__(self, milk):
        self.milk = milk

    def get_order(self, order_id):
        return {**booked(order_id), "items": [{"product": "milk", "quantity": self.milk}]}

    def orders(self, pending=True):
        return [booked("order")]


def _failing_run(monkeypatch, factory, people, milk_after):
    store = QueueStore(factory)
    store.enqueue("order", "order", _quantity(quantity=3), people[0], now=NOW, quantities={"milk": 2})

    def boom(*_):
        raise RuntimeError("The payment provider rejected payment completion (HTTP 404)")
    monkeypatch.setattr(shared, "execute", boom)
    assert Worker(factory, client_factory=lambda _key: _ReadBack(milk_after)).step(now=NOW + timedelta(seconds=180))
    return store


def test_refused_batch_that_changed_nothing_stays_editable_and_is_not_resent(setup_shared, monkeypatch):
    factory, people, _owner = setup_shared
    store = _failing_run(monkeypatch, factory, people, milk_after=2)
    held = store.snapshot()
    assert held["status"] == "pending" and held["due_at"] is None and held["actions"]
    assert "nothing was changed" in held["error"] and "HTTP 404" in held["error"]
    assert store.claim(now=NOW + timedelta(days=1)) is None  # never retried by itself
    # Editing again resubmits the kept changes together with the new one.
    edited = store.enqueue("order", "order", _quantity(sku="eggs", quantity=1), people[1],
                           now=NOW + timedelta(minutes=10), quantities={"milk": 2, "eggs": 0})
    assert edited["error"] is None and edited["due_at"] and {a["sku"] for a in edited["actions"]} == {"milk", "eggs"}


def test_retry_sends_held_changes_now(setup_shared, monkeypatch):
    factory, people, _owner = setup_shared
    store = _failing_run(monkeypatch, factory, people, milk_after=2)
    later = NOW + timedelta(minutes=5)
    assert store.retry("order", now=later)["due_at"] == later.isoformat()
    assert store.claim(now=later) is not None


def test_refused_batch_that_landed_anyway_succeeds(setup_shared, monkeypatch):
    factory, people, _owner = setup_shared
    store = _failing_run(monkeypatch, factory, people, milk_after=3)
    assert store.snapshot()["status"] == "succeeded"


def test_refused_batch_in_an_unexplained_state_stays_failed_until_rechecked(setup_shared, monkeypatch):
    factory, people, _owner = setup_shared
    store = _failing_run(monkeypatch, factory, people, milk_after=7)
    assert store.snapshot()["status"] == "failed"
    with pytest.raises(shared.SharedError):
        store.recheck(lambda target, actions: shared.read_back(_ReadBack(7), target, actions))
    assert store.recheck(lambda target, actions: shared.read_back(_ReadBack(2), target, actions))["status"] == "pending"


class _Basket:
    """An order read back with the given item quantities."""

    def __init__(self, items):
        self.items = items

    def get_order(self, order_id):
        return {**booked(order_id), "items": [{"product": sku, "quantity": q} for sku, q in self.items.items()]}

    def orders(self, pending=True):
        return [booked("order")]


def _two_item_batch(monkeypatch, factory, people, after):
    """Remove houmous and add asparagus; the run raises, then Ocado shows ``after``."""
    store = QueueStore(factory)
    store.enqueue_many("order", "order", [_quantity("houmous", 0), _quantity("asparagus", 1)], people[0],
                       now=NOW, quantities={"houmous": 1, "asparagus": 0})

    def boom(*_):
        raise RuntimeError("Checkout completed but the order's basket differs from the requested quantities")
    monkeypatch.setattr(shared, "execute", boom)
    assert Worker(factory, client_factory=lambda _key: _Basket(after)).step(now=NOW + timedelta(seconds=180))
    return store


def test_partly_saved_batch_keeps_only_what_did_not_land(setup_shared, monkeypatch):
    factory, people, _owner = setup_shared
    store = _two_item_batch(monkeypatch, factory, people, after={})  # houmous gone, asparagus never added
    held = store.snapshot()
    assert held["status"] == "pending" and held["due_at"] is None
    assert [a["sku"] for a in held["actions"]] == ["asparagus"]
    assert "asparagus" in held["error"] and "saved some" in held["error"]
    assert store.claim(now=NOW + timedelta(days=1)) is None  # never resent by itself
    assert store.retry("order", now=NOW + timedelta(minutes=5))["actions"][0]["sku"] == "asparagus"


def test_check_resolves_a_batch_that_was_left_failed_after_landing_partly(setup_shared, monkeypatch):
    factory, people, _owner = setup_shared
    store = _two_item_batch(monkeypatch, factory, people, after={"houmous": 3})  # neither side: unexplained
    assert store.snapshot()["status"] == "failed"
    with pytest.raises(shared.SharedError):
        store.recheck(lambda target, actions: shared.read_back(_Basket({"houmous": 3}), target, actions))
    held = store.recheck(lambda target, actions: shared.read_back(_Basket({}), target, actions))
    assert held["status"] == "pending" and [a["sku"] for a in held["actions"]] == ["asparagus"]


def test_read_back_sorts_each_change():
    actions = [{**_quantity("houmous", 0), "original_quantity": 1}, {**_quantity("asparagus", 1), "original_quantity": 0}]
    assert shared.read_back(_Basket({"asparagus": 1}), "order", actions) == (shared.APPLIED, [])
    assert shared.read_back(_Basket({"houmous": 1}), "order", actions)[0] == shared.UNCHANGED
    assert shared.read_back(_Basket({}), "order", actions) == (shared.PARTIAL, [actions[1]])
    assert shared.read_back(_Basket({"houmous": 2}), "order", actions)[0] == shared.UNKNOWN
    assert shared.verify(_Basket({}), "order", actions) == shared.PARTIAL


def test_search_repeats_are_answered_from_memory_and_a_challenge_is_a_429(shared_api, monkeypatch):
    from app.api import ocado_shared as module
    from app.ocado.client import OcadoChallenged
    api, fake, _, _, _ = shared_api
    _login(api)
    module._search_cache.clear()
    calls = []
    outcome = [{}]

    def search(query, size=20):
        calls.append(query)
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return outcome[0]
    monkeypatch.setattr(fake, "search", search)

    assert api.get("/api/ocado-shared/search?q=Milk").status_code == 200
    assert api.get("/api/ocado-shared/search?q=%20milk%20").status_code == 200
    assert calls == ["Milk"]

    outcome[0] = OcadoChallenged("Ocado has paused searching after a browser check. Try again in 3 min.")
    refused = api.get("/api/ocado-shared/search?q=bread")
    assert refused.status_code == 429
    assert "browser check" in refused.json()["detail"]


def test_pending_additions_keep_search_details_when_bulk_lookup_fails(shared_api, monkeypatch):
    api, fake, _, _, _ = shared_api
    _login(api)
    ocado_shared._search_cache.clear()
    fake.search = lambda query, size=20: {"products": [{
        "productId": "seasoning", "name": "Schwartz Garlic Italian Seasoning Jar",
        "price": {"amount": "2.25"}, "packSizeDescription": "45g",
        "image": {"src": "seasoning.jpg"}, "category": "Food Cupboard > Herbs & Spices",
    }]}
    product = api.get("/api/ocado-shared/search?q=Italian%20seasoning").json()["products"][0]

    def unavailable(skus):
        raise RuntimeError("Bulk products temporarily unavailable")

    monkeypatch.setattr(fake, "products", unavailable, raising=False)
    _post(api, "/api/ocado-shared/actions", json={"target_id": "cart", **_quantity("seasoning", 2)})
    ocado_shared._search_cache.clear()  # Details survive a process/cache reset too.
    for _ in range(2):
        state = api.get("/api/ocado-shared/state").json()
        added = next(line for line in state["basket"]["lines"] if line["sku"] == "seasoning")
        assert added["price"] == 2.25 and added["cost"] is None
        assert added["image_url"] == product["image_url"]
        assert added["category"] == product["category"] and added["pack"] == "45g"
        assert added["quantity"] == 2
        assert state["basket"]["total"] == 3.0
        assert "start_edit" not in fake.calls and "checkout" not in fake.calls


def test_partial_live_details_do_not_erase_cached_metadata(factory):
    from app.ocado import shop
    with factory() as db:
        db.add(Product(retailer="ocado", sku="salt", name="Saxa Table Salt", image_url="salt.jpg",
                       category="Food Cupboard", price=1.2, pack_size_raw="750g"))
        db.add(Product(retailer="sainsburys", sku="salt", name="Other salt", price=99))
        db.commit()
        shared.remember_products(db, [{"sku": "salt", "name": "Saxa Table Salt", "image_url": None,
                                      "category": None, "price": 1.3}], retailer="ocado")
        class Products:
            def products(self, skus):
                return []
        result = shared.decorate(shop.Basket((shop.Line("salt", "Saxa Table Salt", 1, None),), 3, False),
                                 Products(), db, retailer="ocado")
        assert result.lines[0].image_url == "salt.jpg"
        assert result.lines[0].category == "Food Cupboard"
        assert result.lines[0].price == 1.3 and result.lines[0].cost is None


def test_a_code_typed_while_the_login_reads_the_mailbox_is_not_refused_as_busy(shared_api, monkeypatch):
    """The login holds the shop lock while it reads the OTP mailbox. A code
    typed meanwhile goes to that login rather than coming back as busy."""
    api, _, adapter, _, _ = shared_api
    assert _login(api).status_code == 200
    scope = {k: api.get("/api/ocado-shared/status").json()[k] for k in ("account_id", "account_version")}
    handed = []
    monkeypatch.setattr(adapter, "hand_in_otp", lambda code, key: handed.append(code) or AuthStatus(key, "ready", "idle"))
    with shared.account_lock():
        response = _post(api, "/api/ocado-shared/otp", json={"code": "123456", **scope})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ready"
    assert handed == ["123456"]


def test_a_typed_code_with_no_login_reading_the_mailbox_still_reports_busy(shared_api):
    api, _, _, _, _ = shared_api
    assert _login(api).status_code == 200
    scope = {k: api.get("/api/ocado-shared/status").json()[k] for k in ("account_id", "account_version")}
    with shared.account_lock():
        assert _post(api, "/api/ocado-shared/otp", json={"code": "123456", **scope}).status_code == 409


def test_basket_lines_take_the_rating_from_the_catalogue_and_search_remembers_it(factory):
    from app.ocado import shop
    with factory() as db:
        db.add(Product(retailer="ocado", sku="salt", name="Saxa Table Salt", image_url="salt.jpg",
                       category="Food Cupboard", price=1.2, avg_rating=4.6))
        db.commit()
        shared.remember_products(db, [{"sku": "milk", "name": "Milk", "rating": 3.8, "ratings_count": 12}], retailer="ocado")
        unrated = [{"sku": "salt", "name": "Saxa Table Salt", "rating": None}]
        shared.remember_products(db, unrated, retailer="ocado")
        assert unrated[0]["rating"] == 4.6
        class Products:
            def products(self, skus):
                return []
        result = shared.decorate(shop.Basket((shop.Line("salt", "Saxa Table Salt", 1, 1.2, image_url="salt.jpg"),
                                              shop.Line("milk", "Milk", 1, 1.0)), 2.2, False),
                                 Products(), db, retailer="ocado")
        assert [line.rating for line in result.lines] == [4.6, 3.8]
