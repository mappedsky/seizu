"""An in-process stand-in for the KMS client calls ``encryption.KMSEnvelopeCipher`` makes.

It enforces what real KMS does for symmetric keys: a data key is bound to its
key and its encryption context, ``Decrypt`` with another ``KeyId`` is
``IncorrectKeyException``, an unknown key is ``NotFoundException``, and a
context mismatch or altered blob is ``InvalidCiphertextException``. Aliases
resolve to their key. ``fail_with`` makes every later call raise, to exercise
outage handling.
"""

from __future__ import annotations

import json
import os
from typing import Any

import botocore.exceptions
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def client_error(code: str, operation: str) -> botocore.exceptions.ClientError:
    return botocore.exceptions.ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeKMS:
    def __init__(self, *key_ids: str, aliases: dict[str, str] | None = None) -> None:
        self._keys = {key_id: AESGCM(os.urandom(32)) for key_id in key_ids or ("key-1",)}
        self._aliases = dict(aliases or {})
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_with: Exception | None = None

    def _resolve(self, key_id: str, operation: str) -> str:
        resolved = self._aliases.get(key_id, key_id)
        if resolved not in self._keys:
            raise client_error("NotFoundException", operation)
        return resolved

    def _record(self, operation: str, params: dict[str, Any]) -> None:
        self.calls.append((operation, params))
        if self.fail_with is not None:
            raise self.fail_with

    def generate_data_key(self, **params: Any) -> dict[str, Any]:
        self._record("GenerateDataKey", params)
        key = self._resolve(params["KeyId"], "GenerateDataKey")
        assert params["KeySpec"] == "AES_256"
        data_key = os.urandom(32)
        nonce = os.urandom(12)
        context = json.dumps(params.get("EncryptionContext", {}), sort_keys=True).encode()
        blob = json.dumps({"key": key, "nonce": nonce.hex()}).encode() + b"\n"
        blob += self._keys[key].encrypt(nonce, data_key, context)
        return {"KeyId": f"arn:aws:kms:us-east-1:111122223333:key/{key}", "Plaintext": data_key, "CiphertextBlob": blob}

    def decrypt(self, **params: Any) -> dict[str, Any]:
        self._record("Decrypt", params)
        key = self._resolve(params["KeyId"], "Decrypt")
        head, _, sealed = bytes(params["CiphertextBlob"]).partition(b"\n")
        try:
            meta = json.loads(head)
        except ValueError:
            raise client_error("InvalidCiphertextException", "Decrypt") from None
        if meta.get("key") != key:
            raise client_error("IncorrectKeyException", "Decrypt")
        context = json.dumps(params.get("EncryptionContext", {}), sort_keys=True).encode()
        try:
            plaintext = self._keys[key].decrypt(bytes.fromhex(meta["nonce"]), sealed, context)
        except (InvalidTag, KeyError, ValueError):
            raise client_error("InvalidCiphertextException", "Decrypt") from None
        return {"KeyId": f"arn:aws:kms:us-east-1:111122223333:key/{key}", "Plaintext": plaintext}
