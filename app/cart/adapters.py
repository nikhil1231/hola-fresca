"""One interface over the shops a basket can actually be pushed to.

The API used to be ``/api/ocado/*`` and reach straight into :mod:`app.ocado`.
That was honest while Ocado was the only shop with a cart; it stopped being so
the moment Sainsbury's grew a login and a trolley push, and copying the router
would have been the "search for hardcoded ocado" the repository's own rules warn
against.

So the differences are named here, once, and everything above this line asks for
a capability rather than a shop. What actually differs is smaller than it looks:

* **the auth ladder.** Ocado's drives a browser and can stop at an emailed code
  on any given day. Sainsbury's is HTTP and stops at a code roughly once ever.
  Both reduce to the same three states.
* **the cart payload.** Ocado nests lines three deep and states a live line
  price; Sainsbury's returns a flat list. :class:`CartSnapshot` is the shape the
  API renders from, so neither payload leaks upwards.
* **how a change is expressed.** Deltas at Ocado, absolute quantities at
  Sainsbury's - but that is settled inside each ``push_basket`` and never
  surfaces here.

Every method takes an ``account_id`` and none of them will invent one. It is the
key of a :class:`app.db.models.RetailerAccount` row, and the only way to hold one
is to have looked up the row belonging to the person making the request — which
is what stops a caller naming somebody else's trolley.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from sqlalchemy.orm import Session, sessionmaker

from app.cart.merge import CartLedger, PushPlan, PushResult
from app.planner.basket import Basket


@dataclass(frozen=True, slots=True)
class CartItem:
    """One line of the live cart, in the terms the API renders.

    ``cost`` is what the shop says this line costs *now*, where it says so at
    all. It is worth carrying separately from the planned price: a promotion that
    started since the plan was built is real money, and showing the planned
    figure next to a cart that will charge something else is the kind of small
    lie that makes a checkout screen untrustworthy.
    """

    sku: str
    quantity: int
    cost: float | None = None


@dataclass(frozen=True, slots=True)
class CartSnapshot:
    items: tuple[CartItem, ...] = ()
    #: The retailer's own payload, for the adapter that wants to hand it back to
    #: its own merge without paying for a second read. Never inspected above.
    raw: Any = None

    @property
    def quantities(self) -> dict[str, int]:
        return {item.sku: item.quantity for item in self.items if item.quantity > 0}

    @property
    def costs(self) -> dict[str, float]:
        return {item.sku: item.cost for item in self.items if item.cost is not None}


@dataclass(frozen=True, slots=True)
class AuthStatus:
    """Where the ladder stopped, in the states every shop shares."""

    account_id: str
    #: ``logged_out`` | ``needs_password`` | ``awaiting_otp`` | ``ready``
    status: str
    #: Free-text progress for a UI that shows what the ladder is doing. Ocado
    #: reports a rung; Sainsbury's climbs too fast for it to be worth watching.
    stage: str | None = None


class CartAdapter(ABC):
    """What the API needs of a shop that can be shopped at."""

    retailer: str

    # --- authentication ---

    @abstractmethod
    def status(self, account_id: str) -> AuthStatus:
        ...

    @abstractmethod
    def ensure_authenticated(
        self,
        account_id: str,
        *,
        email: str | None = None,
        password: str | None = None,
    ) -> AuthStatus:
        """Climb as far as possible.

        Full login is reachable only when both credentials are supplied. Calls
        without them are quiet and safe to make on page load or after a 401.
        """

    @abstractmethod
    def submit_otp(self, code: str, account_id: str) -> AuthStatus:
        ...

    @abstractmethod
    def logout(self, account_id: str) -> AuthStatus:
        """Forget the persisted session for one retailer account."""

    # --- the cart ---

    @abstractmethod
    def cart(self, account_id: str) -> CartSnapshot:
        ...

    @abstractmethod
    def plan_push(
        self,
        basket: Basket,
        *,
        ledger: CartLedger,
        owned_item_keys: set[str],
        account_id: str,
        snapshot: CartSnapshot | None = None,
    ) -> PushPlan:
        ...

    @abstractmethod
    def push_basket(
        self,
        basket: Basket,
        *,
        ledger: CartLedger,
        owned_item_keys: set[str],
        account_id: str,
        recover: Callable[[list[str]], Basket | None] | None = None,
    ) -> PushResult:
        ...

    @abstractmethod
    def clear_personal(
        self,
        account_id: str,
        *,
        ledger: CartLedger,
    ) -> dict[str, int]:
        """Remove every item the ledger does not claim.

        Returns ``{sku: removed_quantity}`` so the caller can report what
        changed.  Only your own items are touched — anything the ledger
        says HF put there stays.
        """

    # --- the catalogue behind it ---

    def refresh_stock(
        self,
        factory: sessionmaker[Session],
        skus: Sequence[str],
        *,
        account_id: str,
    ) -> None:
        """Best-effort live stock read before a push.

        Generic by default: :mod:`app.catalogue` already dispatches to whichever
        adapter the retailer registers. Ocado overrides it only to reuse the
        signed-in session it is already holding.
        """
        from app import catalogue

        catalogue.refresh_stock(factory, skus, retailer=self.retailer)

    def mark_unavailable(self, factory: sessionmaker[Session], skus: list[str]) -> int:
        from app import catalogue

        return catalogue.mark_unavailable(factory, skus, retailer=self.retailer)


class OcadoAdapter(CartAdapter):
    retailer = "ocado"

    def _runtime(self, account_id: str):
        from app.ocado.session import get_account_runtime

        return get_account_runtime(account_id)

    def _client(self, account_id: str):
        from app.ocado.client import OcadoClient

        return OcadoClient(self._runtime(account_id).session)

    def status(self, account_id: str) -> AuthStatus:
        runtime = self._runtime(account_id)
        return AuthStatus(
            account_id=runtime.account.id,
            status=str(runtime.auth.state),
            stage=str(runtime.auth.stage),
        )

    def ensure_authenticated(
        self,
        account_id: str,
        *,
        email: str | None = None,
        password: str | None = None,
    ) -> AuthStatus:
        runtime = self._runtime(account_id)
        state = runtime.auth.ensure_authenticated(
            runtime.session, email=email, password=password
        )
        return AuthStatus(
            account_id=runtime.account.id, status=str(state), stage=str(runtime.auth.stage)
        )

    def hand_in_otp(self, code: str, account_id: str) -> AuthStatus | None:
        """Give a typed code to a login still reading the mailbox, if one is.

        ``None`` means no login is waiting that way; use :meth:`submit_otp`.
        """
        runtime = self._runtime(account_id)
        state = runtime.auth.hand_in_code(code)
        if state is None:
            return None
        return AuthStatus(
            account_id=runtime.account.id, status=str(state), stage=str(runtime.auth.stage)
        )

    def submit_otp(self, code: str, account_id: str) -> AuthStatus:
        runtime = self._runtime(account_id)
        state = runtime.auth.submit_otp(code)
        return AuthStatus(
            account_id=runtime.account.id, status=str(state), stage=str(runtime.auth.stage)
        )

    def logout(self, account_id: str) -> AuthStatus:
        runtime = self._runtime(account_id)
        runtime.auth.forget(runtime.session)
        return AuthStatus(
            account_id=runtime.account.id,
            status=str(runtime.auth.state),
            stage=str(runtime.auth.stage),
        )

    def cart(self, account_id: str) -> CartSnapshot:
        from app.ocado.cart_payload import snapshot

        return snapshot(self._client(account_id).cart_view())

    def plan_push(
        self,
        basket: Basket,
        *,
        ledger: CartLedger,
        owned_item_keys: set[str],
        account_id: str,
        snapshot: CartSnapshot | None = None,
    ) -> PushPlan:
        from app.ocado.sync import plan_push

        client = self._client(account_id)
        return plan_push(
            client,
            basket,
            ledger=ledger,
            owned_item_keys=owned_item_keys,
            cart_payload=snapshot.raw if snapshot is not None else None,
        )

    def push_basket(
        self,
        basket: Basket,
        *,
        ledger: CartLedger,
        owned_item_keys: set[str],
        account_id: str,
        recover: Callable[[list[str]], Basket | None] | None = None,
    ) -> PushResult:
        from app.ocado.sync import push_basket

        return push_basket(
            self._client(account_id),
            basket,
            ledger=ledger,
            owned_item_keys=owned_item_keys,
            recover=recover,
        )

    def clear_personal(
        self,
        account_id: str,
        *,
        ledger: CartLedger,
    ) -> dict[str, int]:
        from app.ocado.sync import cart_quantities

        client = self._client(account_id)
        current = cart_quantities(client.cart_view())
        ledger_qty = ledger.quantities
        personal = {
            sku: max(0, qty - ledger_qty.get(sku, 0))
            for sku, qty in current.items()
        }
        personal = {sku: qty for sku, qty in personal.items() if qty > 0}
        if personal:
            deltas = {sku: -qty for sku, qty in personal.items()}
            client.apply_quantity(deltas)
        return personal

    def refresh_stock(
        self,
        factory: sessionmaker[Session],
        skus: Sequence[str],
        *,
        account_id: str,
    ) -> None:
        from app.ocado.availability import refresh_stock

        # Uses this account's signed-in session rather than the shared one, so a
        # refresh cannot be answered for a different login than the push.
        refresh_stock(factory, skus, session=self._runtime(account_id).session)


class SainsburysAdapter(CartAdapter):
    retailer = "sainsburys"

    def _session(self, account_id: str):
        from app.sainsburys.session import get_account_session

        return get_account_session(account_id)

    def _client(self, account_id: str):
        from app.sainsburys.client import SainsburysClient

        return SainsburysClient(self._session(account_id))

    def status(self, account_id: str) -> AuthStatus:
        return AuthStatus(
            account_id=account_id, status=str(self._session(account_id).state)
        )

    def ensure_authenticated(
        self,
        account_id: str,
        *,
        email: str | None = None,
        password: str | None = None,
    ) -> AuthStatus:
        session = self._session(account_id)
        return AuthStatus(
            account_id=account_id,
            status=str(session.ensure_authenticated(email=email, password=password)),
        )

    def submit_otp(self, code: str, account_id: str) -> AuthStatus:
        return AuthStatus(
            account_id=account_id, status=str(self._session(account_id).submit_otp(code))
        )

    def logout(self, account_id: str) -> AuthStatus:
        self._session(account_id).forget()
        return AuthStatus(account_id=account_id, status="logged_out")

    def cart(self, account_id: str) -> CartSnapshot:
        client = self._client(account_id)
        payload = client.basket()
        from app.sainsburys.client import basket_lines

        return CartSnapshot(
            items=tuple(
                CartItem(sku=line.sku, quantity=line.quantity, cost=line.price)
                for line in basket_lines(payload)
            ),
            raw=payload,
        )

    def plan_push(
        self,
        basket: Basket,
        *,
        ledger: CartLedger,
        owned_item_keys: set[str],
        account_id: str,
        snapshot: CartSnapshot | None = None,
    ) -> PushPlan:
        from app.sainsburys.sync import plan_push

        return plan_push(
            self._client(account_id),
            basket,
            ledger=ledger,
            owned_item_keys=owned_item_keys,
        )

    def push_basket(
        self,
        basket: Basket,
        *,
        ledger: CartLedger,
        owned_item_keys: set[str],
        account_id: str,
        recover: Callable[[list[str]], Basket | None] | None = None,
    ) -> PushResult:
        from app.sainsburys.sync import push_basket

        return push_basket(
            self._client(account_id),
            basket,
            ledger=ledger,
            owned_item_keys=owned_item_keys,
            recover=recover,
        )

    def clear_personal(
        self,
        account_id: str,
        *,
        ledger: CartLedger,
    ) -> dict[str, int]:
        client = self._client(account_id)
        lines = {line.sku: line for line in client.lines()}
        ledger_qty = ledger.quantities
        removed: dict[str, int] = {}
        for sku, line in lines.items():
            personal = max(0, line.quantity - ledger_qty.get(sku, 0))
            if personal > 0:
                target = ledger_qty.get(sku, 0)
                client.set_quantity(line, target)
                removed[sku] = personal
        return removed


_ADAPTERS: dict[str, CartAdapter] = {
    adapter.retailer: adapter for adapter in (OcadoAdapter(), SainsburysAdapter())
}


def get_adapter(retailer: str | None) -> CartAdapter:
    """The adapter for this shop.

    Raises ``KeyError`` for a retailer with no cart integration, which is the
    same answer :attr:`app.retailers.Retailer.shoppable` gives — a shop that can
    be priced but not pushed to is a shopping list, not a broken endpoint.
    """
    from app.retailers import DEFAULT_RETAILER

    return _ADAPTERS[retailer or DEFAULT_RETAILER]


def is_shoppable(retailer: str | None) -> bool:
    return (retailer or "") in _ADAPTERS
