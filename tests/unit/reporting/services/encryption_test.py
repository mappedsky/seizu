import base64
import os

import botocore.exceptions
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from reporting.services import encryption
from reporting.services.encryption import (
    AESGCMCipher,
    AESGCMKeyring,
    Cipher,
    CipherUnavailable,
    DecryptionError,
    KMSEnvelopeCipher,
    MigratingCipher,
    decode_key,
    parse_keyring,
)
from tests.unit.reporting.services.kms_fake import FakeKMS, client_error


def _key_text() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


# ── single-key cipher (the cookies' format) ────────────────────────────────


async def test_single_key_cipher_round_trips_and_needs_the_same_associated_data():
    cipher = AESGCMCipher(os.urandom(32))
    sealed = await cipher.encrypt(b"secret", b"purpose-a")
    assert await cipher.decrypt(sealed, b"purpose-a") == b"secret"
    with pytest.raises(DecryptionError):
        await cipher.decrypt(sealed, b"purpose-b")


async def test_single_key_cipher_keeps_the_existing_cookie_wire_format():
    """nonce || ciphertext_and_tag, so cookies issued before the refactor still open."""
    key = os.urandom(32)
    nonce = os.urandom(12)
    legacy = nonce + AESGCM(key).encrypt(nonce, b"payload", b"seizu-session-v1")
    assert await AESGCMCipher(key).decrypt(legacy, b"seizu-session-v1") == b"payload"

    sealed = await AESGCMCipher(key).encrypt(b"payload", b"seizu-session-v1")
    assert AESGCM(key).decrypt(sealed[:12], sealed[12:], b"seizu-session-v1") == b"payload"


async def test_single_key_cipher_rejects_short_and_tampered_input():
    cipher = AESGCMCipher(os.urandom(32))
    with pytest.raises(DecryptionError, match="too short"):
        await cipher.decrypt(b"short", b"")
    sealed = bytearray(await cipher.encrypt(b"secret", b""))
    sealed[-1] ^= 1
    with pytest.raises(DecryptionError, match="authentication"):
        await cipher.decrypt(bytes(sealed), b"")


async def test_single_key_cipher_names_no_key():
    cipher = AESGCMCipher(os.urandom(32))
    with pytest.raises(DecryptionError):
        cipher.key_id(await cipher.encrypt(b"x", b""))


def test_both_implementations_satisfy_the_cipher_protocol():
    assert isinstance(AESGCMCipher(os.urandom(32)), Cipher)
    assert isinstance(AESGCMKeyring([("k1", os.urandom(32))]), Cipher)


# ── keyring ────────────────────────────────────────────────────────────────


async def test_keyring_encrypts_with_the_first_key_and_records_its_id():
    keyring = AESGCMKeyring([("new", os.urandom(32)), ("old", os.urandom(32))])
    sealed = await keyring.encrypt(b"secret", b"row")
    assert keyring.current_key_id == "new"
    assert keyring.key_id(sealed) == "new"
    assert await keyring.decrypt(sealed, b"row") == b"secret"


async def test_keyring_rotation_keeps_old_ciphertexts_readable():
    old_key, new_key = os.urandom(32), os.urandom(32)
    sealed_before = await AESGCMKeyring([("old", old_key)]).encrypt(b"secret", b"row")
    rotated = AESGCMKeyring([("new", new_key), ("old", old_key)])
    assert await rotated.decrypt(sealed_before, b"row") == b"secret"
    assert rotated.key_id(await rotated.encrypt(b"secret", b"row")) == "new"


async def test_keyring_refuses_a_ciphertext_whose_key_was_removed():
    sealed = await AESGCMKeyring([("old", os.urandom(32))]).encrypt(b"secret", b"row")
    with pytest.raises(DecryptionError, match="'old', which is not configured"):
        await AESGCMKeyring([("new", os.urandom(32))]).decrypt(sealed, b"row")


async def test_keyring_header_is_authenticated():
    """Renaming the key ID in a ciphertext must not select a different key."""
    key = os.urandom(32)
    keyring = AESGCMKeyring([("aa", key), ("bb", key)])
    sealed = bytearray(await keyring.encrypt(b"secret", b"row"))
    assert keyring.key_id(bytes(sealed)) == "aa"
    sealed[2:4] = b"bb"
    with pytest.raises(DecryptionError, match="authentication"):
        await keyring.decrypt(bytes(sealed), b"row")


async def test_keyring_binds_associated_data():
    keyring = AESGCMKeyring([("k1", os.urandom(32))])
    sealed = await keyring.encrypt(b"secret", b"alice")
    with pytest.raises(DecryptionError):
        await keyring.decrypt(sealed, b"bob")


async def test_keyring_rejects_input_not_in_its_format():
    keyring = AESGCMKeyring([("k1", os.urandom(32))])
    with pytest.raises(DecryptionError, match="keyring format"):
        # Any first byte but the keyring's version. A real single-key ciphertext
        # starts with a random nonce, which is that version once in 256 runs.
        await keyring.decrypt(b"\x02" + os.urandom(40), b"")
    with pytest.raises(DecryptionError, match="too short"):
        await keyring.decrypt(b"\x01\x02k1", b"")


@pytest.mark.parametrize(
    "keys",
    [[], [("bad id", os.urandom(32))], [("k1", os.urandom(32)), ("k1", os.urandom(32))], [("k1", b"short")]],
)
def test_keyring_rejects_invalid_keys(keys):
    with pytest.raises(ValueError):
        AESGCMKeyring(keys)


# ── configuration parsing ──────────────────────────────────────────────────


def test_decode_key_names_the_setting_in_every_error():
    with pytest.raises(RuntimeError, match="SOME_KEY must be configured"):
        decode_key("", "SOME_KEY")
    with pytest.raises(RuntimeError, match="SOME_KEY must be valid base64"):
        decode_key("not base64!@#", "SOME_KEY")
    with pytest.raises(RuntimeError, match="SOME_KEY must decode to 32 bytes"):
        decode_key(base64.b64encode(b"short").decode(), "SOME_KEY")


def test_parse_keyring_preserves_order_and_tolerates_spaces():
    first, second = _key_text(), _key_text()
    keys = parse_keyring(f" 2026-11:{first} , 2026-05:{second} ", "KEYS")
    assert [key_id for key_id, _ in keys] == ["2026-11", "2026-05"]
    assert keys[0][1] == base64.b64decode(first)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "must be configured"),
        ("   ", "must be configured"),
        ("nocolon", "must be id:base64key"),
        ("bad id:{key}", "key IDs must be"),
        ("k1:{key},k1:{key}", "more than once"),
        ("k1:not-base64!", "key 'k1' must be valid base64"),
    ],
)
def test_parse_keyring_rejects_bad_configuration(raw, message):
    with pytest.raises(RuntimeError, match=message):
        parse_keyring(raw.format(key=_key_text()), "KEYS")


# ── factories ──────────────────────────────────────────────────────────────


async def test_vault_and_session_ciphers_use_separate_keys(mocker):
    mocker.patch("reporting.settings.SESSION_TOKEN_ENCRYPTION_KEY", _key_text())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"k1:{_key_text()}")
    session = encryption.session_cipher()
    vault = encryption.delegated_token_cipher()
    assert isinstance(session, AESGCMCipher)
    assert isinstance(vault, AESGCMKeyring)
    sealed = await vault.encrypt(b"grant", b"row")
    with pytest.raises(DecryptionError):
        await session.decrypt(sealed[4:], b"row")


def test_vault_cipher_requires_its_own_setting(mocker):
    mocker.patch("reporting.settings.SESSION_TOKEN_ENCRYPTION_KEY", _key_text())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", "")
    with pytest.raises(RuntimeError, match="DELEGATED_TOKEN_ENCRYPTION_KEYS must be configured"):
        encryption.delegated_token_cipher()


# ── KMS envelope cipher ────────────────────────────────────────────────────


@pytest.fixture
def kms():
    return FakeKMS("key-1", "key-2", aliases={"alias/seizu": "key-1"})


def _kms_cipher(kms, key_id="alias/seizu", purpose="session", deployment="prod"):
    return KMSEnvelopeCipher(key_id, purpose, client_factory=lambda: kms, deployment=deployment)


async def test_kms_cipher_round_trips_and_binds_associated_data(kms):
    cipher = _kms_cipher(kms)
    sealed = await cipher.encrypt(b"secret", b"row-a")
    assert sealed[0] == 2
    assert cipher.key_id(sealed) == "kms"
    assert await cipher.decrypt(sealed, b"row-a") == b"secret"
    with pytest.raises(DecryptionError, match="authentication"):
        await cipher.decrypt(sealed, b"row-b")


async def test_kms_cipher_sends_purpose_and_deployment_but_never_the_associated_data(kms):
    cipher = _kms_cipher(kms)
    await cipher.decrypt(await cipher.encrypt(b"secret", b"user-alice"), b"user-alice")
    contexts = [params["EncryptionContext"] for _, params in kms.calls]
    assert contexts == [{"seizu:purpose": "session", "seizu:deployment": "prod"}] * 2
    assert "alice" not in repr(kms.calls)


def test_kms_cipher_omits_an_unset_deployment(kms):
    assert _kms_cipher(kms, deployment="").encryption_context == {"seizu:purpose": "session"}


async def test_kms_cipher_decrypt_always_names_the_configured_key(kms):
    cipher = _kms_cipher(kms)
    await cipher.decrypt(await cipher.encrypt(b"secret", b""), b"")
    assert [params["KeyId"] for _, params in kms.calls] == ["alias/seizu", "alias/seizu"]


async def test_kms_cipher_refuses_a_data_key_wrapped_under_another_key(kms):
    """A row written with a data key from a key the writer controls must not open."""
    foreign = await _kms_cipher(kms, key_id="key-2").encrypt(b"forged grant", b"row")
    with pytest.raises(DecryptionError):
        await _kms_cipher(kms).decrypt(foreign, b"row")


@pytest.mark.parametrize(("purpose", "deployment"), [("delegated-token", "prod"), ("session", "staging")])
async def test_kms_ciphertexts_do_not_cross_purposes_or_deployments(kms, purpose, deployment):
    sealed = await _kms_cipher(kms).encrypt(b"secret", b"")
    with pytest.raises(DecryptionError):
        await _kms_cipher(kms, purpose=purpose, deployment=deployment).decrypt(sealed, b"")


async def test_kms_cipher_header_is_authenticated(kms):
    cipher = _kms_cipher(kms)
    sealed = bytearray(await cipher.encrypt(b"secret", b""))
    sealed[-1] ^= 1
    with pytest.raises(DecryptionError):
        await cipher.decrypt(bytes(sealed), b"")


@pytest.mark.parametrize(
    "sealed",
    [b"", b"\x02", b"\x02\x00\x00" + b"x" * 40, b"\x02\xff\xff" + b"x" * 40, b"\x01\x02k1" + b"x" * 40],
)
async def test_kms_cipher_rejects_malformed_input_without_calling_kms(kms, sealed):
    with pytest.raises(DecryptionError):
        await _kms_cipher(kms).decrypt(sealed, b"")
    assert kms.calls == []


@pytest.mark.parametrize(
    "failure",
    [
        client_error("ThrottlingException", "Decrypt"),
        client_error("AccessDeniedException", "Decrypt"),
        client_error("DisabledException", "Decrypt"),
        client_error("KMSInternalException", "Decrypt"),
        botocore.exceptions.EndpointConnectionError(endpoint_url="https://kms.test"),
        botocore.exceptions.NoCredentialsError(),
    ],
)
async def test_kms_outages_are_unavailable_never_bad_ciphertext(kms, failure):
    cipher = _kms_cipher(kms)
    sealed = await cipher.encrypt(b"secret", b"")
    kms.fail_with = failure
    with pytest.raises(CipherUnavailable):
        await cipher.decrypt(sealed, b"")
    with pytest.raises(CipherUnavailable):
        await cipher.encrypt(b"secret", b"")


async def test_kms_unknown_key_is_unavailable(kms):
    with pytest.raises(CipherUnavailable, match="NotFoundException"):
        await _kms_cipher(kms, key_id="alias/missing").encrypt(b"secret", b"")


async def test_kms_check_round_trips_and_reports_failures(kms):
    await _kms_cipher(kms).check()
    kms.fail_with = client_error("AccessDeniedException", "GenerateDataKey")
    with pytest.raises(CipherUnavailable, match="AccessDenied"):
        await _kms_cipher(kms).check()


def test_kms_cipher_satisfies_the_cipher_protocol(kms):
    assert isinstance(_kms_cipher(kms), Cipher)
    assert isinstance(MigratingCipher(_kms_cipher(kms), None), Cipher)


# ── moving the vault to KMS ────────────────────────────────────────────────


async def test_migrating_cipher_opens_keyring_ciphertexts_and_seals_new_ones_under_kms(kms):
    keyring = AESGCMKeyring([("k1", os.urandom(32))])
    before = await keyring.encrypt(b"old grant", b"row")
    cipher = MigratingCipher(_kms_cipher(kms, purpose="delegated-token"), keyring)
    assert cipher.key_id(before) == "k1"
    assert await cipher.decrypt(before, b"row") == b"old grant"
    after = await cipher.encrypt(b"new grant", b"row")
    assert cipher.key_id(after) == "kms"
    assert await cipher.decrypt(after, b"row") == b"new grant"


async def test_migrating_cipher_without_a_keyring_refuses_keyring_ciphertexts(kms):
    before = await AESGCMKeyring([("k1", os.urandom(32))]).encrypt(b"old grant", b"row")
    cipher = MigratingCipher(_kms_cipher(kms, purpose="delegated-token"), None)
    with pytest.raises(DecryptionError, match="local key"):
        await cipher.decrypt(before, b"row")
    with pytest.raises(DecryptionError):
        cipher.key_id(before)


# ── KMS factories ──────────────────────────────────────────────────────────


@pytest.fixture
def kms_settings(mocker, kms):
    mocker.patch("reporting.settings.SESSION_TOKEN_KMS_KEY_ID", "alias/seizu")
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "alias/seizu")
    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "prod")
    mocker.patch("reporting.services.encryption.kms_client", return_value=kms)
    return kms


async def test_kms_factories_share_a_key_but_not_a_purpose(kms_settings, mocker):
    mocker.patch("reporting.settings.SESSION_TOKEN_ENCRYPTION_KEY", "")
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", "")
    session = encryption.session_cipher()
    vault = encryption.delegated_token_cipher()
    assert isinstance(session, KMSEnvelopeCipher)
    assert isinstance(vault, MigratingCipher)
    with pytest.raises(DecryptionError):
        await session.decrypt(await vault.encrypt(b"grant", b"row"), b"row")
    with pytest.raises(DecryptionError):
        await vault.decrypt(await session.encrypt(b"cookie", b"row"), b"row")


async def test_kms_vault_factory_keeps_the_keyring_for_existing_grants(kms_settings, mocker):
    raw = f"k1:{_key_text()}"
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "")
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", raw)
    before = await encryption.delegated_token_cipher().encrypt(b"grant", b"row")
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "alias/seizu")
    assert await encryption.delegated_token_cipher().decrypt(before, b"row") == b"grant"


async def test_check_kms_checks_only_the_purposes_a_process_uses(kms_settings):
    await encryption.check_kms(session=False, delegated_token=True)
    purposes = {params["EncryptionContext"]["seizu:purpose"] for _, params in kms_settings.calls}
    assert purposes == {"delegated-token"}


async def test_check_kms_names_the_failing_setting(kms_settings):
    kms_settings.fail_with = client_error("AccessDeniedException", "GenerateDataKey")
    with pytest.raises(CipherUnavailable, match="SESSION_TOKEN_KMS_KEY_ID"):
        await encryption.check_kms(session=True, delegated_token=False)


async def test_check_kms_is_a_no_op_without_kms_settings(mocker):
    client = mocker.patch("reporting.services.encryption.kms_client")
    await encryption.check_kms(session=True, delegated_token=True)
    client.assert_not_called()


def test_kms_client_uses_the_emulator_settings(mocker):
    mocker.patch("reporting.settings.ENCRYPTION_KMS_REGION", "us-east-1")
    mocker.patch("reporting.settings.ENCRYPTION_KMS_ENDPOINT_URL", "http://kms:8080")
    mocker.patch("reporting.settings.ENCRYPTION_KMS_CA_BUNDLE", "")
    mocker.patch("reporting.settings.ENCRYPTION_KMS_ACCESS_KEY_ID", "fake")
    mocker.patch("reporting.settings.ENCRYPTION_KMS_SECRET_ACCESS_KEY", "fake")
    encryption._kms_client.cache_clear()
    try:
        client = encryption.kms_client()
        assert client.meta.endpoint_url == "http://kms:8080"
        assert client.meta.region_name == "us-east-1"
        assert encryption.kms_client() is client
    finally:
        encryption._kms_client.cache_clear()
