"""Token vault tests against the real SQL store on in-memory SQLite."""

import asyncio
import base64
import os
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from reporting.services import encryption, report_store, token_vault
from reporting.services.report_store.sql import SQLModelReportStore
from reporting.services.token_vault import DelegatedGrant, VaultError
from tests.unit.reporting.services.kms_fake import FakeKMS, client_error

GATEWAY = "https://whoami-a.gateway.test"


def _key_text() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


@pytest.fixture(autouse=True)
def _vault_key(mocker):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"k1:{_key_text()}")


@pytest.fixture(autouse=True)
async def _store():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    store = SQLModelReportStore()
    with (
        patch("reporting.services.report_store.sql._get_engine", return_value=engine),
        patch.object(report_store, "get_store", return_value=store),
    ):
        yield store
    await engine.dispose()


def _grant(refresh: str = "rt-1", access: str | None = "at-1") -> DelegatedGrant:
    return DelegatedGrant(
        refresh_token=refresh,
        token_endpoint=f"{GATEWAY}/.pomerium/mcp/token",
        client_id="seizu-client",
        access_token=access,
        access_token_expires_at=2_000_000_000,
        scope="mcp",
        issuer=GATEWAY,
    )


async def test_save_then_load_round_trips_the_grant():
    revision = await token_vault.save("alice", "corp", GATEWAY, _grant())
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None
    assert stored.grant == _grant()
    assert stored.revision == revision
    assert stored.key_id == "k1"


async def test_load_returns_none_before_the_user_connects():
    assert await token_vault.load("alice", "corp", GATEWAY) is None


async def test_no_secret_is_stored_in_the_clear(_store):
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-secret", access="at-secret"))
    row = await _store.get_delegated_token("alice", "corp", GATEWAY)
    stored = repr(row)
    for secret in ("rt-secret", "at-secret", "seizu-client", ".pomerium/mcp/token"):
        assert secret not in stored
        assert secret.encode() not in base64.b64decode(row["ciphertext"])


async def test_grants_are_owner_scoped():
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-alice"))
    await token_vault.save("bob", "corp", GATEWAY, _grant(refresh="rt-bob"))
    alice = await token_vault.load("alice", "corp", GATEWAY)
    bob = await token_vault.load("bob", "corp", GATEWAY)
    assert alice is not None and alice.grant.refresh_token == "rt-alice"
    assert bob is not None and bob.grant.refresh_token == "rt-bob"


async def test_a_ciphertext_copied_to_another_users_row_does_not_decrypt(_store):
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-alice"))
    await token_vault.save("bob", "corp", GATEWAY, _grant(refresh="rt-bob"))
    alice_row = await _store.get_delegated_token("alice", "corp", GATEWAY)
    await _store.put_delegated_token({**alice_row, "user_id": "bob"}, expected_revision=None)
    with pytest.raises(VaultError):
        await token_vault.load("bob", "corp", GATEWAY)


async def test_a_ciphertext_moved_to_another_resource_does_not_decrypt(_store):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    row = await _store.get_delegated_token("alice", "corp", GATEWAY)
    await _store.put_delegated_token({**row, "resource": "https://other.gateway.test"}, expected_revision=None)
    with pytest.raises(VaultError):
        await token_vault.load("alice", "corp", "https://other.gateway.test")


async def test_replace_succeeds_only_at_the_expected_revision():
    first = await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    second = await token_vault.replace("alice", "corp", GATEWAY, _grant(refresh="rt-2"), expected_revision=first)
    assert second is not None and second != first
    # A second writer that also read the first revision loses and must reload.
    assert await token_vault.replace("alice", "corp", GATEWAY, _grant(refresh="rt-x"), expected_revision=first) is None
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None
    assert stored.grant.refresh_token == "rt-2"
    assert stored.revision == second


async def test_concurrent_rotations_have_exactly_one_winner():
    first = await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    results = await asyncio.gather(
        *(
            token_vault.replace("alice", "corp", GATEWAY, _grant(refresh=f"rt-{i}"), expected_revision=first)
            for i in range(2, 6)
        )
    )
    winners = [revision for revision in results if revision is not None]
    assert len(winners) == 1
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.revision == winners[0]


async def test_replace_never_recreates_a_deleted_grant():
    revision = await token_vault.save("alice", "corp", GATEWAY, _grant())
    await token_vault.delete("alice", "corp", GATEWAY)
    assert (
        await token_vault.replace("alice", "corp", GATEWAY, _grant(refresh="rt-2"), expected_revision=revision) is None
    )
    assert await token_vault.load("alice", "corp", GATEWAY) is None


async def test_a_stale_refresh_cannot_overwrite_a_reconnected_grant():
    # A worker reads the grant, the user disconnects and connects again, then
    # the worker's refresh lands: it must not replace the new connection.
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-old"))
    stale = await token_vault.load("alice", "corp", GATEWAY)
    assert stale is not None
    await token_vault.delete("alice", "corp", GATEWAY)
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-reconnected"))
    written = await token_vault.replace(
        "alice", "corp", GATEWAY, _grant(refresh="rt-stale-rotation"), expected_revision=stale.revision
    )
    assert written is None
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant.refresh_token == "rt-reconnected"


async def test_save_overwrites_with_a_new_revision():
    first = await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    assert await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-reconnected")) != first
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant.refresh_token == "rt-reconnected"


async def test_a_refresh_claim_is_held_by_one_claimant_at_a_time():
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    claim = await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30)
    assert claim is not None
    assert await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30) is None
    # Other grants are claimed independently.
    await token_vault.save("bob", "corp", GATEWAY, _grant())
    assert await token_vault.claim_refresh("bob", "corp", GATEWAY, lease_seconds=30) is not None
    await token_vault.release_refresh("alice", "corp", GATEWAY, claim)
    assert await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30) is not None


async def test_concurrent_claims_have_exactly_one_winner():
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    claims = await asyncio.gather(
        *(token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30) for _ in range(5))
    )
    assert len([claim for claim in claims if claim is not None]) == 1


async def test_an_expired_claim_is_taken_over_and_its_late_release_is_ignored(mocker):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    clock = mocker.patch("reporting.services.token_vault.time.time", return_value=1_000)
    crashed = await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30)
    assert crashed is not None
    clock.return_value = 1_029
    assert await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30) is None
    clock.return_value = 1_030
    successor = await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30)
    assert successor is not None
    # The original holder waking up must not release its successor's claim.
    await token_vault.release_refresh("alice", "corp", GATEWAY, crashed)
    assert await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30) is None


async def test_a_claim_needs_a_stored_grant_and_leaves_the_revision_alone():
    assert await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30) is None
    revision = await token_vault.save("alice", "corp", GATEWAY, _grant())
    claim = await token_vault.claim_refresh("alice", "corp", GATEWAY, lease_seconds=30)
    assert claim is not None
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.revision == revision


async def test_rotation_keeps_old_grants_readable_and_rewrites_with_the_new_key(mocker):
    old = _key_text()
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"old:{old}")
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"new:{_key_text()},old:{old}")
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.key_id == "old"
    await token_vault.replace("alice", "corp", GATEWAY, _grant(refresh="rt-2"), expected_revision=stored.revision)
    rewritten = await token_vault.load("alice", "corp", GATEWAY)
    assert rewritten is not None and rewritten.key_id == "new"
    assert [summary.key_id for summary in await token_vault.list_grants("alice")] == ["new"]


async def test_a_grant_whose_key_was_removed_is_reported_not_deleted(mocker):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"other:{_key_text()}")
    with pytest.raises(VaultError, match="cannot be read"):
        await token_vault.load("alice", "corp", GATEWAY)
    assert len(await token_vault.list_grants("alice")) == 1


async def test_list_grants_returns_metadata_only():
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    await token_vault.save("alice", "corp", "https://whoami-b.gateway.test", _grant())
    await token_vault.save("bob", "corp", GATEWAY, _grant())
    summaries = await token_vault.list_grants("alice")
    assert [(s.proxy_name, s.resource) for s in summaries] == [
        ("corp", GATEWAY),
        ("corp", "https://whoami-b.gateway.test"),
    ]
    assert not hasattr(summaries[0], "grant")


async def test_listing_grants_never_reads_the_ciphertext(_store):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    rows = await _store.list_delegated_tokens("alice")
    assert rows and all(set(row) == {"proxy_name", "resource", "key_id", "created_at", "updated_at"} for row in rows)


async def test_delete_narrows_by_proxy_and_resource():
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    await token_vault.save("alice", "corp", "https://whoami-b.gateway.test", _grant())
    await token_vault.save("alice", "other", GATEWAY, _grant())
    await token_vault.save("bob", "corp", GATEWAY, _grant())
    assert await token_vault.delete("alice", "corp", GATEWAY) == 1
    assert await token_vault.delete("alice", "corp") == 1
    assert await token_vault.delete("alice") == 1
    assert await token_vault.list_grants("alice") == []
    assert len(await token_vault.list_grants("bob")) == 1


async def test_delete_refuses_a_resource_without_its_proxy():
    with pytest.raises(ValueError):
        await token_vault.delete("alice", resource=GATEWAY)


@pytest.mark.parametrize("missing", ["refresh_token", "token_endpoint", "client_id"])
async def test_save_refuses_an_incomplete_grant(missing):
    grant = DelegatedGrant(**{**_grant().__dict__, missing: ""})
    with pytest.raises(ValueError):
        await token_vault.save("alice", "corp", GATEWAY, grant)


async def test_the_vault_fails_closed_without_its_key(mocker):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", "")
    with pytest.raises(RuntimeError, match="DELEGATED_TOKEN_ENCRYPTION_KEYS"):
        await token_vault.save("alice", "corp", GATEWAY, _grant())


# ── client registrations ───────────────────────────────────────────────────

ISSUER = "https://gateway.test"


def _registration(client_id: str = "client-1", redirect: str = "https://seizu.test/callback"):
    return token_vault.ClientRegistration(client_id=client_id, redirect_uri=redirect, client_secret="s3cret")


async def test_client_registrations_round_trip_by_id_and_by_redirect(_store):
    await token_vault.save_client(ISSUER, _registration())
    assert await token_vault.load_client(ISSUER, "client-1") == _registration()
    assert await token_vault.find_client(ISSUER, "https://seizu.test/callback") == _registration()
    assert await token_vault.find_client(ISSUER, "https://elsewhere.test/callback") is None
    assert await token_vault.load_client("https://other-issuer.test", "client-1") is None
    row = await _store.get_oauth_client(ISSUER, "client-1")
    assert b"s3cret" not in base64.b64decode(row["ciphertext"])


async def test_a_registration_moved_to_another_issuer_does_not_decrypt(_store):
    await token_vault.save_client(ISSUER, _registration())
    row = await _store.get_oauth_client(ISSUER, "client-1")
    await _store.put_oauth_client({**row, "issuer": "https://impostor.test"})
    with pytest.raises(VaultError):
        await token_vault.load_client("https://impostor.test", "client-1")


async def test_a_registration_whose_row_was_repointed_is_refused(_store):
    await token_vault.save_client(ISSUER, _registration())
    row = await _store.get_oauth_client(ISSUER, "client-1")
    await _store.put_oauth_client({**row, "redirect_uri": "https://attacker.test/callback"})
    with pytest.raises(VaultError, match="does not match"):
        await token_vault.load_client(ISSUER, "client-1")


# ── moving to KMS and re-sealing ───────────────────────────────────────────


@pytest.fixture
def kms(mocker):
    fake = FakeKMS("key-1")
    mocker.patch("reporting.services.encryption.kms_client", return_value=fake)
    return fake


async def test_grants_sealed_under_kms_round_trip(mocker, kms):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant == _grant() and stored.key_id == "kms"
    assert [summary.key_id for summary in await token_vault.list_grants("alice")] == ["kms"]


async def test_reseal_moves_every_keyring_row_to_kms(mocker, kms, _store):
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-a"))
    await token_vault.save("bob", "corp", GATEWAY, _grant(refresh="rt-b"))
    await token_vault.save_client(ISSUER, _registration())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")

    result = await token_vault.reseal_all()

    assert result == token_vault.ResealResult(current_key_id="kms", grants_resealed=2, clients_resealed=1)
    for user, refresh in (("alice", "rt-a"), ("bob", "rt-b")):
        stored = await token_vault.load(user, "corp", GATEWAY)
        assert stored is not None and stored.key_id == "kms" and stored.grant.refresh_token == refresh
    assert (await _store.get_oauth_client(ISSUER, "client-1"))["key_id"] == "kms"
    # Once nothing uses it, the local keyring can go.
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", "")
    assert await token_vault.load_client(ISSUER, "client-1") == _registration()
    assert await token_vault.reseal_all() == token_vault.ResealResult(current_key_id="kms")


async def test_reseal_also_completes_a_keyring_rotation(mocker):
    old = _key_text()
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"old:{old}")
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"new:{_key_text()},old:{old}")
    result = await token_vault.reseal_all()
    assert result.current_key_id == "new" and result.grants_resealed == 1
    assert [summary.key_id for summary in await token_vault.list_grants("alice")] == ["new"]


async def test_reseal_counts_unreadable_rows_and_leaves_them(mocker, kms):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    await token_vault.save_client(ISSUER, _registration())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"other:{_key_text()}")
    result = await token_vault.reseal_all()
    assert (result.grants_unreadable, result.clients_unreadable, result.grants_resealed) == (1, 1, 0)
    assert [summary.key_id for summary in await token_vault.list_grants("alice")] == ["k1"]


async def test_reseal_never_overwrites_a_grant_rewritten_meanwhile(mocker, kms):
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    real_load = token_vault.load

    async def load_then_refresh(*args):
        stored = await real_load(*args)
        await token_vault.replace(*args, _grant(refresh="rt-2"), expected_revision=stored.revision)
        return stored

    mocker.patch.object(token_vault, "load", side_effect=load_then_refresh)
    result = await token_vault.reseal_all()
    assert (result.grants_resealed, result.grants_changed_meanwhile) == (0, 1)
    stored = await real_load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant.refresh_token == "rt-2"


async def test_reseal_never_overwrites_a_registration_rewritten_meanwhile(mocker, kms):
    await token_vault.save_client(ISSUER, _registration())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    rotated = token_vault.ClientRegistration(
        client_id="client-1", redirect_uri="https://seizu.test/callback", client_secret="rotated"
    )
    real_open = token_vault._open_client

    async def open_then_reregister(row):
        registration = await real_open(row)
        await token_vault.save_client(ISSUER, rotated)
        return registration

    opener = mocker.patch.object(token_vault, "_open_client", side_effect=open_then_reregister)
    result = await token_vault.reseal_all()
    assert (result.clients_resealed, result.clients_changed_meanwhile) == (0, 1)
    mocker.stop(opener)
    token_vault.clear_cache()
    assert await token_vault.load_client(ISSUER, "client-1") == rotated


async def test_a_kms_outage_is_not_reported_as_an_unreadable_grant(mocker, kms):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    token_vault.clear_cache()  # as a process that has not opened it sees it
    kms.fail_with = client_error("ThrottlingException", "Decrypt")
    with pytest.raises(encryption.CipherUnavailable):
        await token_vault.load("alice", "corp", GATEWAY)


# ── the opened-value cache ─────────────────────────────────────────────────


def _decrypts(kms: FakeKMS) -> int:
    return sum(1 for operation, _ in kms.calls if operation == "Decrypt")


@pytest.fixture
def kms_vault(mocker, kms):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    return kms


async def _rewrite_elsewhere(user_id: str, grant: DelegatedGrant) -> None:
    """Write the row as another process would, leaving this process's cache alone."""
    written = await token_vault._record(user_id, "corp", GATEWAY, grant)
    assert await report_store.put_delegated_token(written.record, expected_revision=None)


async def test_loading_an_unchanged_grant_again_makes_no_kms_call(kms_vault):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    token_vault.clear_cache()
    for _ in range(5):
        stored = await token_vault.load("alice", "corp", GATEWAY)
        assert stored is not None and stored.grant == _grant()
    assert _decrypts(kms_vault) == 1


async def test_a_grant_this_process_wrote_is_not_decrypted_again(kms_vault):
    revision = await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    assert await token_vault.replace("alice", "corp", GATEWAY, _grant(refresh="rt-2"), expected_revision=revision)
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant.refresh_token == "rt-2"
    assert _decrypts(kms_vault) == 0


async def test_a_replace_that_lost_is_never_served(kms_vault):
    revision = await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    await _rewrite_elsewhere("alice", _grant(refresh="rt-winner"))
    assert (
        await token_vault.replace("alice", "corp", GATEWAY, _grant(refresh="rt-loser"), expected_revision=revision)
        is None
    )
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant.refresh_token == "rt-winner"


async def test_a_grant_rewritten_by_another_process_is_read_fresh(kms_vault):
    await token_vault.save("alice", "corp", GATEWAY, _grant(refresh="rt-1"))
    assert (await token_vault.load("alice", "corp", GATEWAY)).grant.refresh_token == "rt-1"
    await _rewrite_elsewhere("alice", _grant(refresh="rt-2"))
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant.refresh_token == "rt-2"
    assert _decrypts(kms_vault) == 1


async def test_a_grant_deleted_elsewhere_is_gone_at_once(kms_vault, _store):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    await _store.delete_delegated_tokens("alice", "corp", GATEWAY)
    assert await token_vault.load("alice", "corp", GATEWAY) is None


async def test_deleting_drops_the_opened_values_it_names(kms_vault):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    await token_vault.save("alice", "other", GATEWAY, _grant())
    await token_vault.save("bob", "corp", GATEWAY, _grant())
    await token_vault.delete("alice", "corp")
    assert set(token_vault._opened) == {("grant", "alice", "other", GATEWAY), ("grant", "bob", "corp", GATEWAY)}
    await token_vault.delete("alice")
    assert set(token_vault._opened) == {("grant", "bob", "corp", GATEWAY)}


async def test_an_opened_ciphertext_copied_to_another_row_still_does_not_decrypt(kms_vault, _store):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    assert await token_vault.load("alice", "corp", GATEWAY) is not None
    await token_vault.save("mallory", "corp", GATEWAY, _grant(refresh="rt-mallory"))
    alice_row = await _store.get_delegated_token("alice", "corp", GATEWAY)
    mallory_row = await _store.get_delegated_token("mallory", "corp", GATEWAY)
    assert await _store.put_delegated_token(
        {**mallory_row, "ciphertext": alice_row["ciphertext"], "revision": "copied"},
        expected_revision=None,
    )
    with pytest.raises(VaultError):
        await token_vault.load("mallory", "corp", GATEWAY)


async def test_a_ciphertext_under_another_key_is_still_refused(mocker, kms_vault, _store):
    # The cache never vouches for bytes it did not open, so Decrypt stays pinned.
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    foreign = FakeKMS("attacker-key")
    mocker.patch("reporting.services.encryption.kms_client", return_value=foreign)
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "attacker-key")
    forged = await token_vault._record("alice", "corp", GATEWAY, _grant(refresh="rt-forged"))
    mocker.patch("reporting.services.encryption.kms_client", return_value=kms_vault)
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    assert await _store.put_delegated_token(forged.record, expected_revision=None)
    with pytest.raises(VaultError):
        await token_vault.load("alice", "corp", GATEWAY)


async def test_an_opened_grant_expires_after_the_configured_time(mocker, kms_vault):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_CACHE_SECONDS", 60)
    clock = mocker.patch("reporting.services.token_vault.time.monotonic", return_value=1_000.0)
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    clock.return_value = 1_059.0
    await token_vault.load("alice", "corp", GATEWAY)
    assert _decrypts(kms_vault) == 0
    clock.return_value = 1_061.0
    await token_vault.load("alice", "corp", GATEWAY)
    assert _decrypts(kms_vault) == 1


async def test_an_opened_grant_still_loads_during_a_kms_outage(kms_vault):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    kms_vault.fail_with = client_error("ThrottlingException", "Decrypt")
    stored = await token_vault.load("alice", "corp", GATEWAY)
    assert stored is not None and stored.grant == _grant()


async def test_the_cache_is_bounded_least_recently_used_first(mocker, kms_vault):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_CACHE_MAX_ENTRIES", 2)
    for user in ("alice", "bob"):
        await token_vault.save(user, "corp", GATEWAY, _grant())
    await token_vault.load("alice", "corp", GATEWAY)
    await token_vault.save("carol", "corp", GATEWAY, _grant())
    assert [identity[1] for identity in token_vault._opened] == ["alice", "carol"]


async def test_zero_seconds_decrypts_on_every_load(mocker, kms_vault):
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_CACHE_SECONDS", 0)
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    for _ in range(3):
        await token_vault.load("alice", "corp", GATEWAY)
    assert _decrypts(kms_vault) == 3 and not token_vault._opened


async def test_a_keyring_vault_caches_nothing():
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    await token_vault.load("alice", "corp", GATEWAY)
    assert not token_vault._opened


async def test_changing_the_cipher_settings_empties_the_cache(mocker, kms_vault):
    await token_vault.save("alice", "corp", GATEWAY, _grant())
    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "staging")
    with pytest.raises(VaultError):
        await token_vault.load("alice", "corp", GATEWAY)


async def test_client_registrations_are_cached_like_grants(kms_vault, _store):
    await token_vault.save_client(ISSUER, _registration())
    for _ in range(3):
        assert await token_vault.load_client(ISSUER, "client-1") == _registration()
        assert await token_vault.find_client(ISSUER, "https://seizu.test/callback") == _registration()
    assert _decrypts(kms_vault) == 0
    row = await _store.get_oauth_client(ISSUER, "client-1")
    await _store.put_oauth_client({**row, "redirect_uri": "https://evil.test/callback"})
    with pytest.raises(VaultError, match="does not match"):
        await token_vault.load_client(ISSUER, "client-1")
