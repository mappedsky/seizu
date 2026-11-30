"""Encrypted store for each user's delegated OAuth grants to external MCP gateways.

A grant is what one user authorized Seizu to hold for one gateway resource: the
refresh token, the current access token, and the client and endpoint that renew
them. The whole grant, endpoint and client ID included, is encrypted as one
value by ``encryption.delegated_token_cipher``; nothing that steers a refresh is
stored in the clear (STO-015).

Every ciphertext is bound by its associated data to the owner, proxy and
resource of its row. A ciphertext copied onto another user's row fails to
decrypt instead of being used as that user's grant.

Rotation contract: ``load`` returns the row's revision, a random value that
changes on every write and never repeats, so a grant deleted and connected again
cannot match a revision read before. A refresh first takes the grant's refresh
claim (``claim_refresh``), which at most one process holds at a time, reloads,
and writes the rotated grant back with ``replace(..., expected_revision=...)``.
``replace`` returns None when another writer replaced the grant first. That
caller must reload and use the winner's grant, and must not treat its own failed
refresh as a revoked grant until it has reloaded.

Grants are never written to logs or model context; ``list_grants`` returns
metadata only.

The vault also keeps Seizu's own dynamic client registrations with gateway
authorization servers (STO-016). A registration's secret is what spends every
refresh token issued to that client, so it is encrypted like a grant.

With KMS, each process keeps the values it opened or wrote in a small cache,
for ``DELEGATED_TOKEN_KMS_CACHE_SECONDS``, so repeated loads of an unchanged
row make no KMS call. The row is still read from the store on every load, and
an entry is used only for the exact ciphertext and associated data it was
made from: any write, a deletion, or a row moved to another owner misses it.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from typing import Any

from reporting import settings
from reporting.services import encryption, report_store

_AAD_PREFIX = b"seizu-delegated-token-v1\x00"
_CLIENT_AAD_PREFIX = b"seizu-oauth-client-v1\x00"


class VaultError(RuntimeError):
    """A stored grant exists but cannot be read: its key is gone, or the row was altered."""


@dataclass(frozen=True)
class DelegatedGrant:
    refresh_token: str
    token_endpoint: str
    client_id: str
    access_token: str | None = None
    # Unix seconds; None when the authorization server did not say.
    access_token_expires_at: int | None = None
    scope: str | None = None
    issuer: str | None = None
    revocation_endpoint: str | None = None
    # The protected resource the grant was issued for (RFC 8707), resent on refresh.
    resource: str | None = None


@dataclass(frozen=True)
class ClientRegistration:
    """Seizu's client at one authorization server, as that server registered it."""

    client_id: str
    redirect_uri: str
    client_secret: str | None = None
    # "none" for a public client, which proves itself with PKCE alone.
    token_endpoint_auth_method: str = "client_secret_basic"


@dataclass(frozen=True)
class StoredGrant:
    grant: DelegatedGrant
    revision: str
    key_id: str
    updated_at: str


@dataclass(frozen=True)
class GrantSummary:
    """What is safe to show the grant's owner: no token, endpoint or client ID."""

    proxy_name: str
    resource: str
    key_id: str
    created_at: str
    updated_at: str


# ── opened-value cache ──────────────────────────────────────────────────────
#
# Keyed by row identity, ("grant", user, proxy, resource) or ("client", issuer,
# client ID). A lookup with any other associated data or ciphertext than the
# entry was made from misses and replaces it.
_Identity = tuple[str, ...]


@dataclass(frozen=True)
class _Entry:
    aad: bytes
    sealed: bytes
    # Monotonic seconds.
    expires: float
    plaintext: bytes


_opened: OrderedDict[_Identity, _Entry] = OrderedDict()
# The cipher settings the cache was filled under; any change empties it.
_opened_under: tuple[str, ...] | None = None


def clear_cache() -> None:
    """Drop every opened value this process holds."""
    global _opened_under
    _opened.clear()
    _opened_under = None


def _cache_enabled() -> bool:
    """Only KMS-backed vaults cache: a keyring decrypt is local and costs nothing to repeat."""
    global _opened_under
    if not settings.DELEGATED_TOKEN_KMS_KEY_ID or settings.DELEGATED_TOKEN_KMS_CACHE_SECONDS <= 0:
        return False
    config = (
        settings.DELEGATED_TOKEN_KMS_KEY_ID,
        settings.DELEGATED_TOKEN_ENCRYPTION_KEYS,
        settings.SEIZU_DEPLOYMENT_ID,
        settings.ENCRYPTION_KMS_REGION,
        settings.ENCRYPTION_KMS_ENDPOINT_URL,
    )
    if config != _opened_under:
        _opened.clear()
        _opened_under = config
    return True


def _remember(identity: _Identity, sealed: bytes, aad: bytes, plaintext: bytes) -> None:
    if not _cache_enabled():
        return
    expires = time.monotonic() + settings.DELEGATED_TOKEN_KMS_CACHE_SECONDS
    _opened[identity] = _Entry(aad=aad, sealed=sealed, expires=expires, plaintext=plaintext)
    _opened.move_to_end(identity)
    while len(_opened) > max(1, settings.DELEGATED_TOKEN_KMS_CACHE_MAX_ENTRIES):
        _opened.popitem(last=False)


def _forget(identity: _Identity) -> None:
    _opened.pop(identity, None)


async def _open(cipher: encryption.Cipher, identity: _Identity, sealed: bytes, aad: bytes) -> bytes:
    """Decrypt ``sealed``, or return what this process opened or wrote for exactly these bytes."""
    if _cache_enabled():
        entry = _opened.get(identity)
        if entry is not None:
            if entry.aad == aad and entry.sealed == sealed and entry.expires > time.monotonic():
                _opened.move_to_end(identity)
                return entry.plaintext
            _forget(identity)
    plaintext = await cipher.decrypt(sealed, aad)
    _remember(identity, sealed, aad, plaintext)
    return plaintext


def _grant_identity(user_id: str, proxy_name: str, resource: str) -> _Identity:
    return ("grant", user_id, proxy_name, resource)


def _client_identity(issuer: str, client_id: str) -> _Identity:
    return ("client", issuer, client_id)


def _associated_data(user_id: str, proxy_name: str, resource: str) -> bytes:
    # A JSON array, so no choice of values can make two rows' data collide.
    return _AAD_PREFIX + json.dumps([user_id, proxy_name, resource], separators=(",", ":")).encode()


def _require(user_id: str, proxy_name: str, resource: str) -> None:
    if not (user_id and proxy_name and resource):
        raise ValueError("a delegated grant needs a user, a proxy and a resource")


def _parse_grant(plaintext: bytes) -> DelegatedGrant:
    data = json.loads(plaintext)
    if not isinstance(data, dict):
        raise ValueError("grant is not an object")
    grant = DelegatedGrant(**data)
    if not (grant.refresh_token and grant.token_endpoint and grant.client_id):
        raise ValueError("grant is missing its refresh token, token endpoint or client ID")
    return grant


@dataclass(frozen=True)
class _Sealed:
    record: dict[str, Any]
    sealed: bytes
    plaintext: bytes


async def _record(user_id: str, proxy_name: str, resource: str, grant: DelegatedGrant) -> _Sealed:
    _require(user_id, proxy_name, resource)
    if not (grant.refresh_token and grant.token_endpoint and grant.client_id):
        raise ValueError("a delegated grant needs a refresh token, a token endpoint and a client ID")
    cipher = encryption.delegated_token_cipher()
    plaintext = json.dumps(asdict(grant), separators=(",", ":")).encode()
    sealed = await cipher.encrypt(plaintext, _associated_data(user_id, proxy_name, resource))
    record = {
        "user_id": user_id,
        "proxy_name": proxy_name,
        "resource": resource,
        "key_id": cipher.key_id(sealed),
        "ciphertext": base64.b64encode(sealed).decode("ascii"),
        "revision": secrets.token_urlsafe(16),
    }
    return _Sealed(record=record, sealed=sealed, plaintext=plaintext)


def _remember_grant(user_id: str, proxy_name: str, resource: str, written: _Sealed) -> None:
    # Only once the store has the row: a write that lost must not be served.
    _remember(
        _grant_identity(user_id, proxy_name, resource),
        written.sealed,
        _associated_data(user_id, proxy_name, resource),
        written.plaintext,
    )


async def save(user_id: str, proxy_name: str, resource: str, grant: DelegatedGrant) -> str:
    """Store a newly authorized grant, replacing any earlier one; return its revision."""
    written = await _record(user_id, proxy_name, resource, grant)
    if not await report_store.put_delegated_token(written.record, expected_revision=None):
        raise RuntimeError("an unconditional grant write was not applied")
    _remember_grant(user_id, proxy_name, resource, written)
    return str(written.record["revision"])


async def replace(
    user_id: str, proxy_name: str, resource: str, grant: DelegatedGrant, *, expected_revision: str
) -> str | None:
    """Replace a grant only if it is still at ``expected_revision``; return the new revision, or None."""
    written = await _record(user_id, proxy_name, resource, grant)
    if not await report_store.put_delegated_token(written.record, expected_revision=expected_revision):
        return None
    _remember_grant(user_id, proxy_name, resource, written)
    return str(written.record["revision"])


async def claim_refresh(user_id: str, proxy_name: str, resource: str, *, lease_seconds: int) -> str | None:
    """Claim the right to refresh this grant for ``lease_seconds``; return the claim, or None.

    None means another process holds a live claim, or the grant is gone. A claim
    outlives a crashed holder only until its lease ends.
    """
    _require(user_id, proxy_name, resource)
    claimant = secrets.token_urlsafe(16)
    now = int(time.time())
    claimed = await report_store.claim_delegated_token_refresh(
        user_id, proxy_name, resource, claimant=claimant, expires_at=now + lease_seconds, now=now
    )
    return claimant if claimed else None


async def release_refresh(user_id: str, proxy_name: str, resource: str, claim: str) -> None:
    """Release a claim from ``claim_refresh``; a claim taken over after its lease is left alone."""
    await report_store.release_delegated_token_refresh(user_id, proxy_name, resource, claimant=claim)


async def load(user_id: str, proxy_name: str, resource: str) -> StoredGrant | None:
    """Return the user's grant for this resource, or None if they have not connected.

    Raises ``VaultError`` when a row exists but cannot be decrypted. The caller
    reports that as needing reconnection; the row is not deleted here.
    """
    _require(user_id, proxy_name, resource)
    row = await report_store.get_delegated_token(user_id, proxy_name, resource)
    if row is None:
        return None
    cipher = encryption.delegated_token_cipher()
    identity = _grant_identity(user_id, proxy_name, resource)
    try:
        sealed = base64.b64decode(row["ciphertext"], validate=True)
        plaintext = await _open(cipher, identity, sealed, _associated_data(user_id, proxy_name, resource))
        grant = _parse_grant(plaintext)
    except (binascii.Error, encryption.DecryptionError, ValueError, TypeError) as exc:
        _forget(identity)
        raise VaultError(f"stored grant for proxy {proxy_name!r} cannot be read") from exc
    return StoredGrant(grant=grant, revision=str(row["revision"]), key_id=row["key_id"], updated_at=row["updated_at"])


async def delete(user_id: str, proxy_name: str | None = None, resource: str | None = None) -> int:
    """Delete a user's grants, narrowed by proxy and resource; return how many were removed."""
    if not user_id:
        raise ValueError("deleting delegated grants needs a user")
    if resource is not None and proxy_name is None:
        raise ValueError("a resource is only meaningful with its proxy")
    removed = await report_store.delete_delegated_tokens(user_id, proxy_name, resource)
    for identity in [key for key in _opened if key[0] == "grant" and key[1] == user_id]:
        if (proxy_name is None or identity[2] == proxy_name) and (resource is None or identity[3] == resource):
            _forget(identity)
    return removed


async def list_grants(user_id: str) -> list[GrantSummary]:
    """List the user's grants without decrypting them."""
    return [
        GrantSummary(
            proxy_name=row["proxy_name"],
            resource=row["resource"],
            key_id=row["key_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
        for row in await report_store.list_delegated_tokens(user_id)
    ]


def _client_associated_data(issuer: str, client_id: str) -> bytes:
    return _CLIENT_AAD_PREFIX + json.dumps([issuer, client_id], separators=(",", ":")).encode()


async def _seal_client(issuer: str, registration: ClientRegistration) -> _Sealed:
    if not (issuer and registration.client_id and registration.redirect_uri):
        raise ValueError("a client registration needs an issuer, a client ID and a redirect URI")
    cipher = encryption.delegated_token_cipher()
    plaintext = json.dumps(asdict(registration), separators=(",", ":")).encode()
    sealed = await cipher.encrypt(plaintext, _client_associated_data(issuer, registration.client_id))
    record = {
        "issuer": issuer,
        "client_id": registration.client_id,
        "redirect_uri": registration.redirect_uri,
        "key_id": cipher.key_id(sealed),
        "ciphertext": base64.b64encode(sealed).decode("ascii"),
    }
    return _Sealed(record=record, sealed=sealed, plaintext=plaintext)


def _remember_client(issuer: str, client_id: str, written: _Sealed) -> None:
    aad = _client_associated_data(issuer, client_id)
    _remember(_client_identity(issuer, client_id), written.sealed, aad, written.plaintext)


async def save_client(issuer: str, registration: ClientRegistration) -> None:
    """Store a registration Seizu obtained from ``issuer``, replacing one with the same client ID."""
    written = await _seal_client(issuer, registration)
    await report_store.put_oauth_client(written.record)
    _remember_client(issuer, registration.client_id, written)


async def _open_client(row: dict[str, Any] | None) -> ClientRegistration | None:
    if row is None:
        return None
    cipher = encryption.delegated_token_cipher()
    identity = _client_identity(row["issuer"], row["client_id"])
    try:
        sealed = base64.b64decode(row["ciphertext"], validate=True)
        aad = _client_associated_data(row["issuer"], row["client_id"])
        data = json.loads(await _open(cipher, identity, sealed, aad))
        registration = ClientRegistration(**data)
    except (binascii.Error, encryption.DecryptionError, ValueError, TypeError) as exc:
        _forget(identity)
        raise VaultError(f"stored client registration for {row['issuer']!r} cannot be read") from exc
    if registration.client_id != row["client_id"] or registration.redirect_uri != row["redirect_uri"]:
        _forget(identity)
        raise VaultError(f"stored client registration for {row['issuer']!r} does not match its row")
    return registration


async def load_client(issuer: str, client_id: str) -> ClientRegistration | None:
    """Return the registration a grant's refresh needs, or None if it is gone."""
    return await _open_client(await report_store.get_oauth_client(issuer, client_id))


async def find_client(issuer: str, redirect_uri: str) -> ClientRegistration | None:
    """Return the newest registration with ``issuer`` for ``redirect_uri``, or None."""
    return await _open_client(await report_store.find_oauth_client(issuer, redirect_uri))


@dataclass(frozen=True)
class ResealResult:
    """What ``reseal_all`` did, by row kind. Unreadable rows are left in place."""

    current_key_id: str
    grants_resealed: int = 0
    grants_unreadable: int = 0
    # A refresh or reconnect rewrote the grant first, under the current key.
    grants_changed_meanwhile: int = 0
    clients_resealed: int = 0
    clients_unreadable: int = 0
    # The registration was rewritten or removed first.
    clients_changed_meanwhile: int = 0


async def current_key_id() -> str:
    """The key ID new grants are sealed under (``"kms"`` with KMS)."""
    cipher = encryption.delegated_token_cipher()
    return cipher.key_id(await cipher.encrypt(b"", _AAD_PREFIX))


async def reseal_all() -> ResealResult:
    """Re-seal every grant and client registration not under the current key.

    Run after moving the vault to KMS, or after prepending a keyring key, so
    the old key can be removed. Grants are rewritten conditionally on the
    revision read, and registrations on the ciphertext read, so a concurrent
    refresh or registration is never overwritten. A row that
    cannot be decrypted is counted and left alone (STO-015).
    Raises ``encryption.CipherUnavailable`` if the key service stops answering.
    """
    key_id = await current_key_id()
    counts = {
        "grants_resealed": 0,
        "grants_unreadable": 0,
        "grants_changed_meanwhile": 0,
        "clients_resealed": 0,
        "clients_unreadable": 0,
        "clients_changed_meanwhile": 0,
    }
    for row in await report_store.list_delegated_tokens_not_under(key_id):
        user_id, proxy_name, resource = row["user_id"], row["proxy_name"], row["resource"]
        try:
            stored = await load(user_id, proxy_name, resource)
        except VaultError:
            counts["grants_unreadable"] += 1
            continue
        if stored is None or stored.key_id == key_id:
            counts["grants_changed_meanwhile"] += 1
            continue
        if await replace(user_id, proxy_name, resource, stored.grant, expected_revision=stored.revision) is None:
            counts["grants_changed_meanwhile"] += 1
        else:
            counts["grants_resealed"] += 1
    for listed in await report_store.list_oauth_clients_not_under(key_id):
        issuer, client_id = listed["issuer"], listed["client_id"]
        client_row = await report_store.get_oauth_client(issuer, client_id)
        try:
            registration = await _open_client(client_row)
        except VaultError:
            counts["clients_unreadable"] += 1
            continue
        if client_row is None or registration is None or client_row["key_id"] == key_id:
            counts["clients_changed_meanwhile"] += 1
            continue
        written = await _seal_client(issuer, registration)
        if await report_store.replace_oauth_client(written.record, expected_ciphertext=client_row["ciphertext"]):
            _remember_client(issuer, client_id, written)
            counts["clients_resealed"] += 1
        else:
            counts["clients_changed_meanwhile"] += 1
    return ResealResult(current_key_id=key_id, **counts)
