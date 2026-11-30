"""Authenticated encryption behind a swappable cipher interface.

Every purpose that encrypts a secret gets its cipher from a factory in this
module: ``session_cipher`` for the BFF session and OAuth state cookies,
``delegated_token_cipher`` for the token vault. A factory is the only place
that knows where key material comes from: a local AES-256-GCM key from the
environment, or AWS KMS envelope encryption when the purpose's
``*_KMS_KEY_ID`` setting is set. Callers never see a key.

``associated_data`` is authenticated but not encrypted. Callers use it to bind
a ciphertext to its purpose and, for stored records, to the record it was made
for, so a ciphertext presented for another purpose or copied onto another row
fails to decrypt instead of being accepted.

The interface is asynchronous because a remote provider makes a network call
per operation; the local AES-GCM implementations do not await anything.

Two failures are distinct. ``DecryptionError`` means the ciphertext itself is
bad, and callers may treat it as gone. ``CipherUnavailable`` means the key
service could not answer (unreachable, throttled, denied, key disabled), and
says nothing about the ciphertext: a caller must not delete, clear or replace
anything because of it.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

import botocore.config
import botocore.exceptions
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from reporting import settings
from reporting.services import get_boto_session

logger = logging.getLogger(__name__)

KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16

_KEYRING_FORMAT_VERSION = 1
_KMS_FORMAT_VERSION = 2
# KMS's own bound on a CiphertextBlob; the header stores its length in two bytes.
_KMS_MAX_WRAPPED_KEY_BYTES = 6144
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_GENERATE_HINT = "python -c 'import base64,os;print(base64.b64encode(os.urandom(32)).decode())'"


class DecryptionError(ValueError):
    """A ciphertext is malformed, was altered, or was made for other associated data."""


class CipherUnavailable(RuntimeError):
    """The key service could not complete the operation; the ciphertext may be fine."""


@runtime_checkable
class Cipher(Protocol):
    async def encrypt(self, plaintext: bytes, associated_data: bytes) -> bytes:
        """Return a ciphertext that only ``decrypt`` with the same associated data opens."""

    async def decrypt(self, sealed: bytes, associated_data: bytes) -> bytes:
        """Return the plaintext, or raise ``DecryptionError``."""

    def key_id(self, sealed: bytes) -> str:
        """Name the key that produced ``sealed``, for rotation bookkeeping.

        Raises ``DecryptionError`` when the ciphertext does not say.
        """


def decode_key(raw: str, setting: str) -> bytes:
    """Decode one base64 AES-256 key from the setting called ``setting``.

    Raises ``RuntimeError`` naming the setting when it is empty or invalid, so a
    misconfiguration fails at the first use rather than producing bad ciphertext.
    """
    if not raw:
        raise RuntimeError(f"{setting} must be configured ({KEY_BYTES} random bytes, base64-encoded)")
    try:
        key = base64.b64decode(raw, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise RuntimeError(f"{setting} must be valid base64") from exc
    if len(key) != KEY_BYTES:
        raise RuntimeError(f"{setting} must decode to {KEY_BYTES} bytes (got {len(key)})")
    return key


def parse_keyring(raw: str, setting: str) -> list[tuple[str, bytes]]:
    """Parse ``id:base64key[,id:base64key...]``; the first entry is the current key.

    Key IDs are 1-64 characters of ``[A-Za-z0-9._-]`` and must be unique.
    """
    if not raw.strip():
        raise RuntimeError(
            f"{setting} must be configured as id:base64key[,id:base64key...]; generate a key with {_GENERATE_HINT}"
        )
    keys: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for entry in raw.split(","):
        key_id, sep, encoded = entry.strip().partition(":")
        if not sep:
            raise RuntimeError(f"{setting} entries must be id:base64key")
        if not _KEY_ID_RE.match(key_id):
            raise RuntimeError(f"{setting} key IDs must be 1-64 characters of letters, digits, '.', '_' or '-'")
        if key_id in seen:
            raise RuntimeError(f"{setting} names key ID {key_id!r} more than once")
        seen.add(key_id)
        keys.append((key_id, decode_key(encoded.strip(), f"{setting} key {key_id!r}")))
    return keys


class AESGCMCipher:
    """One AES-256-GCM key, producing ``nonce || ciphertext_and_tag`` with no header.

    This is the session and OAuth state cookies' existing wire format. It names
    no key, so rotating the key invalidates every outstanding ciphertext.
    """

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError(f"AES-256-GCM keys are {KEY_BYTES} bytes")
        self._aead = AESGCM(key)

    async def encrypt(self, plaintext: bytes, associated_data: bytes) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext, associated_data)

    async def decrypt(self, sealed: bytes, associated_data: bytes) -> bytes:
        if len(sealed) < NONCE_BYTES + TAG_BYTES:
            raise DecryptionError("ciphertext is too short")
        try:
            return self._aead.decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], associated_data)
        except InvalidTag as exc:
            raise DecryptionError("ciphertext failed authentication") from exc

    def key_id(self, sealed: bytes) -> str:
        raise DecryptionError("single-key ciphertexts do not name their key")


class AESGCMKeyring:
    """AES-256-GCM over several named keys: encrypts with the first, decrypts with any.

    Output is ``version || len(key_id) || key_id || nonce || ciphertext_and_tag``.
    The header is authenticated as part of the associated data, so changing the
    named key ID fails decryption rather than selecting another key.

    Rotation: prepend a new key and keep the old ones until nothing sealed with
    them remains; ``key_id`` reports which key each stored ciphertext uses.
    """

    def __init__(self, keys: Sequence[tuple[str, bytes]]) -> None:
        if not keys:
            raise ValueError("a keyring needs at least one key")
        self._current = keys[0][0]
        self._aeads: dict[str, AESGCM] = {}
        for key_id, key in keys:
            if not _KEY_ID_RE.match(key_id):
                raise ValueError(f"invalid key ID {key_id!r}")
            if key_id in self._aeads:
                raise ValueError(f"duplicate key ID {key_id!r}")
            if len(key) != KEY_BYTES:
                raise ValueError(f"AES-256-GCM keys are {KEY_BYTES} bytes")
            self._aeads[key_id] = AESGCM(key)

    @property
    def current_key_id(self) -> str:
        return self._current

    @staticmethod
    def _header(key_id: str) -> bytes:
        encoded = key_id.encode("ascii")
        return bytes((_KEYRING_FORMAT_VERSION, len(encoded))) + encoded

    @staticmethod
    def _split(sealed: bytes) -> tuple[str, bytes, bytes]:
        """Return ``(key_id, header, body)`` from a keyring ciphertext."""
        if len(sealed) < 2 or sealed[0] != _KEYRING_FORMAT_VERSION:
            raise DecryptionError("ciphertext is not in the keyring format")
        header_length = 2 + sealed[1]
        if len(sealed) < header_length + NONCE_BYTES + TAG_BYTES:
            raise DecryptionError("ciphertext is too short")
        try:
            key_id = sealed[2:header_length].decode("ascii")
        except UnicodeDecodeError as exc:
            raise DecryptionError("ciphertext names an invalid key ID") from exc
        return key_id, sealed[:header_length], sealed[header_length:]

    async def encrypt(self, plaintext: bytes, associated_data: bytes) -> bytes:
        header = self._header(self._current)
        nonce = os.urandom(NONCE_BYTES)
        return header + nonce + self._aeads[self._current].encrypt(nonce, plaintext, header + associated_data)

    async def decrypt(self, sealed: bytes, associated_data: bytes) -> bytes:
        key_id, header, body = self._split(sealed)
        aead = self._aeads.get(key_id)
        if aead is None:
            raise DecryptionError(f"ciphertext was made with key {key_id!r}, which is not configured")
        try:
            return aead.decrypt(body[:NONCE_BYTES], body[NONCE_BYTES:], header + associated_data)
        except InvalidTag as exc:
            raise DecryptionError("ciphertext failed authentication") from exc

    def key_id(self, sealed: bytes) -> str:
        return self._split(sealed)[0]


# Errors that say the ciphertext (or the context it was presented with) is bad.
# Everything else KMS or botocore raises is the service failing to answer.
_KMS_BAD_CIPHERTEXT_CODES = frozenset({"InvalidCiphertextException", "IncorrectKeyException"})


class KMSEnvelopeCipher:
    """AES-256-GCM under a fresh KMS data key per ciphertext.

    ``encrypt`` asks KMS for a data key and seals locally; ``decrypt`` asks KMS
    to unwrap it. Output is ``version || len(wrapped) (2 bytes) || wrapped ||
    nonce || ciphertext_and_tag``, with the header authenticated as part of the
    associated data.

    The KMS encryption context is ``{"seizu:purpose": purpose,
    "seizu:deployment": SEIZU_DEPLOYMENT_ID}`` (the deployment only when set).
    It is what key policies and IAM conditions can match to separate one
    purpose or deployment from another on a shared key. CloudTrail records it
    in clear text, so it never carries the caller's associated data, which can
    name users; that stays in the local AES-GCM seal.

    ``decrypt`` always names the configured key. A ciphertext whose data key
    was wrapped under any other key, including one an attacker controls and
    lets this role use, is refused (STO-017). KMS rotates the key's backing
    material itself, so rotation needs no configuration here.
    """

    def __init__(
        self,
        key_id: str,
        purpose: str,
        *,
        client_factory: Callable[[], Any] | None = None,
        deployment: str | None = None,
    ) -> None:
        if not key_id:
            raise ValueError("a KMS cipher needs a key ID")
        if not purpose:
            raise ValueError("a KMS cipher needs a purpose")
        self._key_id = key_id
        self._client_factory = client_factory or kms_client
        deployment = settings.SEIZU_DEPLOYMENT_ID if deployment is None else deployment
        context = {"seizu:purpose": purpose}
        if deployment:
            context["seizu:deployment"] = deployment
        self._context: Mapping[str, str] = context

    @property
    def encryption_context(self) -> Mapping[str, str]:
        return dict(self._context)

    async def _call(self, operation: str, **params: Any) -> dict[str, Any]:
        client = self._client_factory()
        try:
            return dict(await asyncio.to_thread(getattr(client, operation), **params))
        except botocore.exceptions.ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if operation == "decrypt" and code in _KMS_BAD_CIPHERTEXT_CODES:
                raise DecryptionError("KMS refused the ciphertext") from exc
            logger.warning("KMS %s failed: %s", operation, code or type(exc).__name__)
            raise CipherUnavailable(f"KMS {operation} failed ({code or 'error'})") from exc
        except botocore.exceptions.BotoCoreError as exc:
            logger.warning("KMS %s failed: %s", operation, type(exc).__name__)
            raise CipherUnavailable(f"KMS {operation} failed ({type(exc).__name__})") from exc

    @staticmethod
    def _split(sealed: bytes) -> tuple[bytes, bytes, bytes]:
        """Return ``(wrapped_key, header, body)`` from a KMS envelope ciphertext."""
        if len(sealed) < 3 or sealed[0] != _KMS_FORMAT_VERSION:
            raise DecryptionError("ciphertext is not in the KMS envelope format")
        wrapped_length = int.from_bytes(sealed[1:3], "big")
        header_length = 3 + wrapped_length
        if wrapped_length == 0 or len(sealed) < header_length + NONCE_BYTES + TAG_BYTES:
            raise DecryptionError("ciphertext is too short")
        return sealed[3:header_length], sealed[:header_length], sealed[header_length:]

    async def encrypt(self, plaintext: bytes, associated_data: bytes) -> bytes:
        response = await self._call(
            "generate_data_key",
            KeyId=self._key_id,
            KeySpec="AES_256",
            EncryptionContext=dict(self._context),
        )
        wrapped = bytes(response["CiphertextBlob"])
        data_key = bytes(response["Plaintext"])
        if len(data_key) != KEY_BYTES or not 0 < len(wrapped) <= _KMS_MAX_WRAPPED_KEY_BYTES:
            raise CipherUnavailable("KMS returned an unexpected data key")
        header = bytes((_KMS_FORMAT_VERSION,)) + len(wrapped).to_bytes(2, "big") + wrapped
        nonce = os.urandom(NONCE_BYTES)
        return header + nonce + AESGCM(data_key).encrypt(nonce, plaintext, header + associated_data)

    async def decrypt(self, sealed: bytes, associated_data: bytes) -> bytes:
        wrapped, header, body = self._split(sealed)
        response = await self._call(
            "decrypt",
            CiphertextBlob=wrapped,
            KeyId=self._key_id,
            EncryptionContext=dict(self._context),
        )
        data_key = bytes(response["Plaintext"])
        if len(data_key) != KEY_BYTES:
            raise DecryptionError("the wrapped data key is not an AES-256 key")
        try:
            return AESGCM(data_key).decrypt(body[:NONCE_BYTES], body[NONCE_BYTES:], header + associated_data)
        except InvalidTag as exc:
            raise DecryptionError("ciphertext failed authentication") from exc

    def key_id(self, sealed: bytes) -> str:
        self._split(sealed)
        return "kms"

    async def check(self) -> None:
        """Seal and open a probe, so a wrong key, region or policy fails at startup.

        Raises ``CipherUnavailable`` naming what failed.
        """
        probe = b"seizu-kms-startup-check"
        try:
            opened = await self.decrypt(await self.encrypt(probe, probe), probe)
        except DecryptionError as exc:
            raise CipherUnavailable("KMS could not open a ciphertext it just made") from exc
        if opened != probe:
            raise CipherUnavailable("KMS round trip returned the wrong plaintext")


class MigratingCipher:
    """Encrypts with KMS, and still opens what an earlier local keyring sealed.

    Each ciphertext's first byte names its format, so a stored value is opened
    by whichever cipher made it and rewritten under KMS the next time it is
    saved. Without a legacy keyring, keyring ciphertexts fail to decrypt.
    """

    def __init__(self, current: KMSEnvelopeCipher, legacy: AESGCMKeyring | None) -> None:
        self._current = current
        self._legacy = legacy

    def _cipher_for(self, sealed: bytes) -> KMSEnvelopeCipher | AESGCMKeyring:
        if sealed[:1] == bytes((_KEYRING_FORMAT_VERSION,)):
            if self._legacy is None:
                raise DecryptionError("ciphertext was made with a local key, and none is configured")
            return self._legacy
        return self._current

    async def encrypt(self, plaintext: bytes, associated_data: bytes) -> bytes:
        return await self._current.encrypt(plaintext, associated_data)

    async def decrypt(self, sealed: bytes, associated_data: bytes) -> bytes:
        return await self._cipher_for(sealed).decrypt(sealed, associated_data)

    def key_id(self, sealed: bytes) -> str:
        return self._cipher_for(sealed).key_id(sealed)


@functools.cache
def _kms_client(
    region: str,
    endpoint_url: str,
    ca_bundle: str,
    access_key_id: str,
    secret_access_key: str,
    timeout: int,
) -> Any:
    session = get_boto_session(
        region or None,
        aws_access_key_id=access_key_id or None,
        aws_secret_access_key=secret_access_key or None,
    )
    config = botocore.config.Config(
        connect_timeout=timeout,
        read_timeout=timeout,
        retries={"mode": "standard", "max_attempts": 3},
    )
    return session.client("kms", endpoint_url=endpoint_url or None, verify=ca_bundle or None, config=config)


def kms_client() -> Any:
    """The process's KMS client, built once from the ``ENCRYPTION_KMS_*`` settings."""
    return _kms_client(
        settings.ENCRYPTION_KMS_REGION,
        settings.ENCRYPTION_KMS_ENDPOINT_URL,
        settings.ENCRYPTION_KMS_CA_BUNDLE,
        settings.ENCRYPTION_KMS_ACCESS_KEY_ID,
        settings.ENCRYPTION_KMS_SECRET_ACCESS_KEY,
        settings.ENCRYPTION_KMS_TIMEOUT_SECONDS,
    )


SESSION_PURPOSE = "session"
DELEGATED_TOKEN_PURPOSE = "delegated-token"


def session_cipher() -> Cipher:
    """The cipher for the session and OAuth state cookies.

    KMS under ``SESSION_TOKEN_KMS_KEY_ID`` when it is set, otherwise
    ``SESSION_TOKEN_ENCRYPTION_KEY``. Cookies made by one do not open under the
    other, so switching signs every browser out once.
    """
    if settings.SESSION_TOKEN_KMS_KEY_ID:
        return KMSEnvelopeCipher(settings.SESSION_TOKEN_KMS_KEY_ID, SESSION_PURPOSE)
    return AESGCMCipher(decode_key(settings.SESSION_TOKEN_ENCRYPTION_KEY, "SESSION_TOKEN_ENCRYPTION_KEY"))


def delegated_token_cipher() -> Cipher:
    """The cipher for the token vault.

    KMS under ``DELEGATED_TOKEN_KMS_KEY_ID`` when it is set, still opening
    grants sealed under ``DELEGATED_TOKEN_ENCRYPTION_KEYS`` while that is set;
    otherwise that keyring alone. Deliberately never the session key or
    purpose: the Temporal worker needs this one and must not be able to open or
    forge browser sessions (STO-015).
    """
    if settings.DELEGATED_TOKEN_KMS_KEY_ID:
        legacy = None
        if settings.DELEGATED_TOKEN_ENCRYPTION_KEYS.strip():
            legacy = AESGCMKeyring(
                parse_keyring(settings.DELEGATED_TOKEN_ENCRYPTION_KEYS, "DELEGATED_TOKEN_ENCRYPTION_KEYS")
            )
        return MigratingCipher(KMSEnvelopeCipher(settings.DELEGATED_TOKEN_KMS_KEY_ID, DELEGATED_TOKEN_PURPOSE), legacy)
    return AESGCMKeyring(parse_keyring(settings.DELEGATED_TOKEN_ENCRYPTION_KEYS, "DELEGATED_TOKEN_ENCRYPTION_KEYS"))


async def check_kms(*, session: bool, delegated_token: bool) -> None:
    """Round-trip each named purpose that is configured for KMS; a no-op for the others.

    A process checks only the purposes it uses, so a worker whose role may not
    use the session purpose still starts. Raises ``CipherUnavailable``.
    """
    checks: list[tuple[str, str, str]] = []
    if session and settings.SESSION_TOKEN_KMS_KEY_ID:
        checks.append(("SESSION_TOKEN_KMS_KEY_ID", settings.SESSION_TOKEN_KMS_KEY_ID, SESSION_PURPOSE))
    if delegated_token and settings.DELEGATED_TOKEN_KMS_KEY_ID:
        checks.append(("DELEGATED_TOKEN_KMS_KEY_ID", settings.DELEGATED_TOKEN_KMS_KEY_ID, DELEGATED_TOKEN_PURPOSE))
    for setting, key_id, purpose in checks:
        try:
            await KMSEnvelopeCipher(key_id, purpose).check()
        except CipherUnavailable as exc:
            raise CipherUnavailable(f"{setting}: {exc}") from exc
        logger.info("KMS encryption is usable for %s", purpose)
