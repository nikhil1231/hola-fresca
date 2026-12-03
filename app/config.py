"""Central configuration and filesystem paths for HolaFresca.

Everything is overridable via environment variables so tests can point at a
throwaway directory without touching the real data store.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Repository root (…/HolaFresca). This file lives at app/config.py.
ROOT_DIR = Path(__file__).resolve().parent.parent

# Load a repo-root .env (gitignored) so CLI jobs and the API both pick up secrets
# such as OPENAI_API_KEY without extra wiring.
load_dotenv(ROOT_DIR / ".env")

DATA_DIR = Path(os.environ.get("HOLAFRESCA_DATA_DIR", ROOT_DIR / "data"))
RAW_DIR = Path(os.environ.get("HOLAFRESCA_RAW_DIR", DATA_DIR / "raw"))
DB_PATH = Path(os.environ.get("HOLAFRESCA_DB_PATH", DATA_DIR / "holafresca.db"))

# HelloFresh CDN base for building absolute image URLs from stored image paths.
# Image paths are stored relative (e.g. "/image/foo.jpg"); the frontend can
# request whatever transformation size it needs.
HELLOFRESH_IMAGE_BASE = "https://img.hellofresh.com/hellofresh_s3"

# Cloudflare Access — who is allowed in, and who this request is. The app is
# published through a Cloudflare Tunnel; Access sits in front of it doing the
# Google sign-in and the email allowlist, and forwards a signed assertion of the
# identity. See app/api/access.py for how that assertion is checked.
#
# Leave ACCESS_TEAM_DOMAIN or ACCESS_AUD unset and none of it is enforced, which
# is what local dev and the test suite run as: every request is the bootstrap
# account, exactly as before this existed.
ACCESS_TEAM_DOMAIN = os.environ.get("HOLAFRESCA_ACCESS_TEAM_DOMAIN")
ACCESS_AUD = os.environ.get("HOLAFRESCA_ACCESS_AUD")
# The public hostname the tunnel serves. Requests arriving *for that name* must
# carry a valid assertion; requests to the LAN address are still let through as
# the bootstrap user, because the laptop keeps answering on 0.0.0.0:8100. Unset
# it and that distinction cannot be drawn — see app/api/access.py.
ACCESS_HOSTNAME = os.environ.get("HOLAFRESCA_ACCESS_HOSTNAME")

# The standalone shop has its own Access application, never the planner's
# audience. The exact registry key selects one shared session for every visitor.
OCADO_APP_HOSTNAME = os.environ.get(
    "HOLAFRESCA_OCADO_APP_HOSTNAME", "ocado.holafresca.uk"
).strip().lower()
OCADO_ACCESS_AUD = os.environ.get("HOLAFRESCA_OCADO_ACCESS_AUD")
OCADO_SHARED_ACCOUNT_KEY = os.environ.get(
    "HOLAFRESCA_OCADO_SHARED_ACCOUNT_KEY", "anuja"
).strip()

# The address that owns the existing data. The bootstrap user predates having an
# email, so the first sign-in by this address claims that row rather than making
# a second account and leaving the plan, hides and preferences behind.
ACCESS_OWNER_EMAIL = os.environ.get("HOLAFRESCA_ACCESS_OWNER_EMAIL")

# Browser requests to localhost/LAN do not pass through Access, so there is no
# Google identity for the account chrome to display. Give that path a plainly
# local presentation identity with the same name/email shape as production.
# It is never used to select or create a User row and is never trusted for
# authorization; get_current_user keeps resolving the bootstrap account.
LOCAL_USER_NAME = os.environ.get("HOLAFRESCA_LOCAL_USER_NAME", "Local User").strip() or "Local User"

#: Bearer token for ``GET /api/noodle/feed``, the read-only summary Noodle (the
#: owner's organiser) pulls over the LAN. Unset: only an Access service (below)
#: can read it.
NOODLE_FEED_TOKEN = os.environ.get("HOLAFRESCA_NOODLE_FEED_TOKEN") or None

#: Machines allowed in through Access with a service token, each acting as one
#: person: ``<client id>=<email>``, comma-separated. A service-token assertion
#: names the token (``common_name``, its client id) instead of an email, so this
#: is where it is given one. A token not listed here is refused even though
#: Access let it through.
ACCESS_SERVICES = {
    client_id.strip(): email.strip()
    for client_id, _, email in (
        part.partition("=") for part in os.environ.get("HOLAFRESCA_ACCESS_SERVICES", "").split(",")
    )
    if client_id.strip() and email.strip()
}
#: HelloFresh logins kept in the env file instead of typed into Settings, one per
#: person: whenever that person's HelloFresh session is missing or has lapsed past
#: refreshing, the next HelloFresh call for them restores it. Separate variables
#: per person, not one list, so a value can hold any character:
#:
#:   HOLAFRESCA_HELLOFRESH_EMAIL, _PASSWORD, _REFRESH_TOKEN     the owner's
#:   HOLAFRESCA_HELLOFRESH_2_FOR, _2_EMAIL, _2_PASSWORD, _2_REFRESH_TOKEN
#:       someone else's (FOR is their HolaFresca sign-in email), and _3_..., up to _9_.
#:
#: Either secret will do. Password login tries HTTP and falls back to Chromium
#: when challenged; refresh tokens avoid the login page entirely. A password is
#: tried only when there's no working token, and lives at rest in the env file
#: next to the other secrets.
#:
#: Maps a HolaFresca sign-in email (lowercase) to (HelloFresh email, password, refresh token).
def _hellofresh_logins() -> dict[str, tuple[str, str | None, str | None]]:
    logins = {}
    for prefix, default_for in [("HOLAFRESCA_HELLOFRESH_", ACCESS_OWNER_EMAIL)] + [
            (f"HOLAFRESCA_HELLOFRESH_{n}_", None) for n in range(2, 10)]:
        who = (os.environ.get(prefix + "FOR") or default_for or "").strip().lower()
        email = (os.environ.get(prefix + "EMAIL") or "").strip()
        password = os.environ.get(prefix + "PASSWORD") or None
        refresh = (os.environ.get(prefix + "REFRESH_TOKEN") or "").strip() or None
        if who and email and (password or refresh):
            logins[who] = (email, password, refresh)
    return logins


HELLOFRESH_LOGINS = _hellofresh_logins()

#: The people (their HolaFresca sign-in emails, comma-separated) who share one
#: household's shopping. Noodle's feed covers their accounts and nobody else's, and
#: any of them may manage an order on another's account, since one person's Ocado
#: often holds the shared shop. Unset: the owner alone. With no owner either (a
#: single-user LAN install), everyone, which is the same thing there.
HOUSEHOLD = {
    email.strip().lower()
    for email in (os.environ.get("HOLAFRESCA_HOUSEHOLD") or ACCESS_OWNER_EMAIL or "").split(",")
    if email.strip()
}
LOCAL_USER_EMAIL = (
    os.environ.get("HOLAFRESCA_LOCAL_USER_EMAIL")
    or ACCESS_OWNER_EMAIL
    or "local@holafresca.test"
).strip()

# OpenAI settings for the ingredient→product mapping proposal pass. The key is
# never committed — it lives in the gitignored .env. The model is overridable so
# a different id can be used without a code change.
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
OPENAI_MODEL = os.environ.get("HOLAFRESCA_OPENAI_MODEL", "gpt-5.6-luna")
COOK_MAP_MODEL = os.environ.get("HOLAFRESCA_COOK_MAP_MODEL", OPENAI_MODEL)
#: Reads product images into a line about the packaging (app.ocado.purchases).
VISION_MODEL = os.environ.get("HOLAFRESCA_VISION_MODEL", OPENAI_MODEL)
#: Turns what Noodle heard ("the other protein bread") into a change to the order
#: (app.ocado.resolver).
RESOLVER_MODEL = os.environ.get("HOLAFRESCA_RESOLVER_MODEL", OPENAI_MODEL)
RESOLVER_EFFORT = os.environ.get("HOLAFRESCA_RESOLVER_EFFORT", "low")
# The recipe audit asks one narrow question — per-100g composition for a short
# ingredient list — and does the arithmetic itself, so a small model is enough.
AUDIT_MODEL = os.environ.get("HOLAFRESCA_AUDIT_MODEL", "gpt-5.4-mini")

# Ocado login is deliberately isolated to the auth ladder; normal basket and
# slot calls use persisted account-specific session cookie jars.

# The mailbox the login codes are read from, so re-auth needs nobody at the
# keyboard. A dedicated account read over IMAP with an app-specific password;
# the real Ocado addresses forward their Ocado mail into it. See
# app/ocado/otp_mail.py for why it is not the address registered with Ocado.
# Leave the user or password unset and login falls back to asking for the code.
OCADO_OTP_IMAP_HOST = os.environ.get("OCADO_OTP_IMAP_HOST", "imap.gmail.com")
OCADO_OTP_IMAP_PORT = int(os.environ.get("OCADO_OTP_IMAP_PORT", "993"))
OCADO_OTP_IMAP_USER = os.environ.get("OCADO_OTP_IMAP_USER")
OCADO_OTP_IMAP_PASSWORD = os.environ.get("OCADO_OTP_IMAP_PASSWORD")
OCADO_OTP_IMAP_FOLDER = os.environ.get("OCADO_OTP_IMAP_FOLDER", "INBOX")
# How long a login waits for the code to land before handing back to the manual
# endpoint. Forwarding usually takes seconds; this is the ceiling, not the cost.
OCADO_OTP_WAIT_S = float(os.environ.get("OCADO_OTP_WAIT_S", "120"))
OCADO_OTP_POLL_S = float(os.environ.get("OCADO_OTP_POLL_S", "4"))

# Sainsbury's sign-in. One account, because that is what there is; if a second
# ever turns up this grows the same per-account prefix scheme Ocado uses.
#
# Unlike Ocado, no browser is involved: Sainsbury's identity service is a plain
# OAuth2/OIDC provider and the whole ladder is HTTP (see app/sainsburys/auth.py).
# What that costs instead is a one-time emailed code, and what it buys is a
# refresh token — so the code is asked for once, not once a week.
SAINSBURYS_EMAIL = os.environ.get("SAINSBURYS_EMAIL")
# The mailbox Sainsbury's login codes are read from, for an unattended login.
#
# Deliberately NOT defaulted to the Ocado OTP mailbox, even though the two could
# share one inbox. Inheriting it looks harmless and is not: reading that mailbox
# only works if the *Sainsbury's* account address forwards into it, and if it
# does not, every login spends the full OTP wait polling for a message that is
# never coming — silently, because a poll has nothing to report. Opting in is one
# line of config; the failure it prevents looks like a hang.
SAINSBURYS_OTP_IMAP_HOST = os.environ.get("SAINSBURYS_OTP_IMAP_HOST", OCADO_OTP_IMAP_HOST)
SAINSBURYS_OTP_IMAP_PORT = int(os.environ.get("SAINSBURYS_OTP_IMAP_PORT", str(OCADO_OTP_IMAP_PORT)))
SAINSBURYS_OTP_IMAP_USER = os.environ.get("SAINSBURYS_OTP_IMAP_USER")
SAINSBURYS_OTP_IMAP_PASSWORD = os.environ.get("SAINSBURYS_OTP_IMAP_PASSWORD")
SAINSBURYS_OTP_IMAP_FOLDER = os.environ.get("SAINSBURYS_OTP_IMAP_FOLDER", OCADO_OTP_IMAP_FOLDER)
SAINSBURYS_OTP_WAIT_S = float(os.environ.get("SAINSBURYS_OTP_WAIT_S", str(OCADO_OTP_WAIT_S)))
SAINSBURYS_OTP_POLL_S = float(os.environ.get("SAINSBURYS_OTP_POLL_S", str(OCADO_OTP_POLL_S)))


@dataclass(frozen=True, slots=True)
class OcadoAccountConfig:
    id: str
    label: str
    email: str | None = None
    #: Strings that identify this account's mail in the shared OTP mailbox.
    otp_markers: tuple[str, ...] = ()


_ACCOUNT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _account_env_prefix(account_id: str) -> str:
    return "OCADO_" + re.sub(r"[^A-Za-z0-9]", "_", account_id).upper()


def _otp_markers(account_id: str, email: str | None) -> tuple[str, ...]:
    """How this account's mail is recognised in the shared OTP mailbox.

    Two accounts forward into one inbox, so a code has to be tied back to an
    account before it is used. Both defaults are things that survive forwarding:
    the address Ocado sent to, and the plus-addressed destination it was
    forwarded to. An explicit override wins if a provider mangles both.
    """
    override = os.environ.get(f"{_account_env_prefix(account_id)}_OTP_MARKERS")
    if override is not None:
        return tuple(item.strip() for item in override.split(",") if item.strip())
    markers = [email] if email else []
    if OCADO_OTP_IMAP_USER:
        from app.ocado.otp_mail import plus_address

        markers.append(plus_address(OCADO_OTP_IMAP_USER, account_id))
    return tuple(markers)


def _configured_ocado_accounts() -> tuple[OcadoAccountConfig, ...]:
    account_ids = [
        item.strip()
        for item in os.environ.get("OCADO_ACCOUNTS", "").split(",")
        if item.strip()
    ]
    if not account_ids:
        email = os.environ.get("OCADO_EMAIL")
        return (
            OcadoAccountConfig(
                id="default",
                label=os.environ.get("OCADO_LABEL") or email or "Ocado",
                email=email,
                otp_markers=_otp_markers("default", email),
            ),
        )

    accounts: list[OcadoAccountConfig] = []
    seen: set[str] = set()
    for account_id in account_ids:
        if not _ACCOUNT_ID_RE.match(account_id):
            raise RuntimeError(
                f"Invalid Ocado account id {account_id!r}; use letters, numbers, underscores or hyphens"
            )
        if account_id in seen:
            raise RuntimeError(f"Duplicate Ocado account id {account_id!r}")
        seen.add(account_id)
        prefix = _account_env_prefix(account_id)
        email = os.environ.get(f"{prefix}_EMAIL")
        accounts.append(
            OcadoAccountConfig(
                id=account_id,
                label=os.environ.get(f"{prefix}_LABEL") or account_id,
                email=email,
                otp_markers=_otp_markers(account_id, email),
            )
        )
    return tuple(accounts)


OCADO_ACCOUNTS = _configured_ocado_accounts()
OCADO_ACCOUNT_IDS = tuple(account.id for account in OCADO_ACCOUNTS)
DEFAULT_OCADO_ACCOUNT_ID = OCADO_ACCOUNTS[0].id

# Login drives a real browser (Ocado's SSO runs reCAPTCHA, which no HTTP client
# can clear). Headless by default so it works on a box with no display; if
# reCAPTCHA starts challenging, run the server under `xvfb-run` and set this to 0
# for a headed browser, which is challenged less often.
OCADO_LOGIN_HEADLESS = os.environ.get("OCADO_LOGIN_HEADLESS", "1").lower() not in {
    "0",
    "false",
    "no",
}


def ocado_stored_login(account_id: str) -> tuple[str, str] | None:
    """The Ocado login kept in the env file for this account, if both halves are.

    ``OCADO_<ACCOUNT>_EMAIL`` and ``OCADO_<ACCOUNT>_PASSWORD``. With these and the
    OTP mailbox, a session that lapsed past the quiet refresh signs itself back in
    (rate-limited in the auth ladder), instead of waiting for someone to log in.
    """
    prefix = _account_env_prefix(account_id)
    email = (os.environ.get(f"{prefix}_EMAIL") or "").strip()
    password = os.environ.get(f"{prefix}_PASSWORD") or ""
    return (email, password) if email and password else None


def ocado_browser_cdp_url(account_id: str) -> str | None:
    """The CDP address of this account's own long-running browser, if it has one.

    ``OCADO_<ACCOUNT>_BROWSER_CDP_URL`` (e.g. ``http://ocado-browser-nikhil:9223``)
    points at a headed Chromium on a virtual display with a profile of its own,
    the same build as Dash's browser: Ocado's bot checks pass a real, long-lived
    browser far more often than a freshly launched headless one. Unset, login
    launches Playwright's Chromium against the local profile as before.
    """
    return os.environ.get(f"{_account_env_prefix(account_id)}_BROWSER_CDP_URL") or None


def db_url(path: Path | None = None) -> str:
    """The SQLAlchemy URL of the database: DATABASE_URL (Postgres, since 2026-11-18) unless a SQLite
    ``path`` is asked for (tests and tools that still read a SQLite file)."""
    url = os.environ.get("DATABASE_URL")
    if url and path is None:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return f"sqlite:///{(path or DB_PATH)}"


def ensure_dirs() -> None:
    """Create the data directories if they do not already exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
