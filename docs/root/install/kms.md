# AWS KMS encryption

Seizu encrypts two kinds of secret:

- **Browser sessions.** The session cookie carries the identity provider's
  refresh token, and the OAuth state and gateway connect cookies use the same
  cipher.
- **The token vault.** Each user's delegated grants for external MCP gateways,
  and Seizu's client registrations with them, are stored in PostgreSQL
  ([External MCP proxies](external-mcp.md)).

By default each uses a local AES-256-GCM key from the environment
(`SESSION_TOKEN_ENCRYPTION_KEY`, `DELEGATED_TOKEN_ENCRYPTION_KEYS`). Either can
use an AWS KMS key instead. Every value is sealed under a fresh data key from
KMS, so no long-lived key material sits in Seizu's configuration. Every encrypt
and decrypt is one KMS call, checked against IAM and recorded in CloudTrail.

## Settings

| Setting | Service | Meaning |
| --- | --- | --- |
| `SESSION_TOKEN_KMS_KEY_ID` | web | Key for browser cookies. Replaces `SESSION_TOKEN_ENCRYPTION_KEY`. |
| `DELEGATED_TOKEN_KMS_KEY_ID` | web, Temporal worker | Key for the token vault. |
| `ENCRYPTION_KMS_REGION` | both | The keys' region. Empty uses the AWS default chain. |
| `DELEGATED_TOKEN_KMS_CACHE_SECONDS`, `DELEGATED_TOKEN_KMS_CACHE_MAX_ENTRIES` | web, Temporal worker | How long, and how many, opened vault values each process keeps (default 300 seconds, 1000 entries; `0` seconds disables). See "KMS call volume" below. |
| `ENCRYPTION_KMS_TIMEOUT_SECONDS` | both | Connect and read timeout per call (default 5). Up to three attempts in total. |
| `ENCRYPTION_KMS_ENDPOINT_URL`, `ENCRYPTION_KMS_CA_BUNDLE` | both | Endpoint override and its CA, for an emulator or a VPC endpoint with a private CA. |
| `ENCRYPTION_KMS_ACCESS_KEY_ID`, `ENCRYPTION_KMS_SECRET_ACCESS_KEY` | both | Emulator only. Leave empty against real KMS, so credentials come from the default chain (task role, instance profile, IRSA). |

A key setting takes a key ID, key ARN, `alias/<name>` or alias ARN of a
symmetric encryption key. Decryption always names that key: a ciphertext whose
data key came from any other key is refused, even one this role can use.

KMS rotates a key's backing material itself and keeps old ciphertexts readable,
so turn on automatic rotation and leave the setting unchanged.

## One key or several

Both settings may name the same key. Every call carries this encryption
context:

```text
{"seizu:purpose": "session" | "delegated-token", "seizu:deployment": "<SEIZU_DEPLOYMENT_ID>"}
```

`seizu:deployment` is omitted when `SEIZU_DEPLOYMENT_ID` is unset. A ciphertext
only opens with the context it was made with, so a cookie cannot be presented
as a grant, and staging cannot open production's values. Key policies and IAM
conditions can match the context, which is how one key is split between
services:

- **Web service:** both purposes.
- **Temporal worker:** `delegated-token` only. It never opens browser sessions,
  so it does not need the session purpose. It checks only the vault at startup.

```json
{
  "Sid": "SeizuWorkerVaultOnly",
  "Effect": "Allow",
  "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
  "Resource": "arn:aws:kms:us-east-1:111122223333:key/<key-id>",
  "Condition": {
    "StringEquals": {
      "kms:EncryptionContext:seizu:purpose": "delegated-token",
      "kms:EncryptionContext:seizu:deployment": "prod"
    },
    "ForAllValues:StringEquals": {
      "kms:EncryptionContextKeys": ["seizu:purpose", "seizu:deployment"]
    }
  }
}
```

The web service's statement is the same with
`"kms:EncryptionContext:seizu:purpose": ["session", "delegated-token"]`.
Grant only `kms:GenerateDataKey` and `kms:Decrypt`. **Any statement that grants
these actions without a `seizu:purpose` condition allows every purpose.**

You can use separate keys per purpose instead, for example to keep the session
key in another account. The context still applies.

CloudTrail records the context in clear text. Seizu never puts user IDs or
other row data in it; those stay in the locally authenticated part of the
ciphertext.

## Turning it on

**Sessions.** Set `SESSION_TOKEN_KMS_KEY_ID` on the web service. Cookies made
under the local key do not open under KMS, so every browser signs in once.
`SESSION_TOKEN_ENCRYPTION_KEY` is no longer read and can be removed.

**Vault.** Set `DELEGATED_TOKEN_KMS_KEY_ID` on the web service and the worker,
and keep `DELEGATED_TOKEN_ENCRYPTION_KEYS`. New grants are sealed under KMS,
existing grants still open, and each is re-sealed when it is next written. To
finish, re-seal what is left:

```bash
python -m reporting.commands.reseal_vault      # or `make reseal_vault` in dev
```

It is safe to run while Seizu is serving and safe to repeat. It never
overwrites a grant or client registration that was rewritten meanwhile, and it
exits non-zero if any row cannot be read. Once it reports none, remove
`DELEGATED_TOKEN_ENCRYPTION_KEYS`. The same command finishes a local keyring
rotation.

Each process seals and opens a probe at startup for the purposes it uses, and
refuses to start if KMS rejects the key, region or policy.

## When KMS is unavailable

A KMS outage, throttle or access denial is never treated as a bad ciphertext:

- `/api/v1/auth/*` answers `503` with `Retry-After`, and the session cookie is
  kept. The web app keeps retrying, backing off to once a minute, and signs
  the user back in without a login as soon as KMS answers. Logout still clears the
  cookie but skips revoking the refresh token at the identity provider.
- A tool call through a `user_oauth` gateway fails as temporarily unavailable,
  unless that process already holds the grant (see above). The grant is kept,
  and the user is not asked to reconnect. Disconnecting
  still deletes Seizu's copy.

## KMS call volume

Ordinary API and MCP requests never call KMS; they authenticate with the access
token. The session cookie is opened and resealed on each `/api/v1/auth/refresh`
(two calls, about once per access-token lifetime per open tab), and at login
and logout.

The vault is read on every call through a `user_oauth` gateway. Each process
keeps the grants it opened or wrote for `DELEGATED_TOKEN_KMS_CACHE_SECONDS`
(default 300), up to `DELEGATED_TOKEN_KMS_CACHE_MAX_ENTRIES` (default 1000). A
repeated call on an unchanged grant then makes no KMS call. The row is still
read from PostgreSQL every time, so a refresh, reconnect or disconnect in any
process takes effect at once. Grants a process already holds also keep working
through a short KMS outage. Set the TTL to `0` to decrypt on every call.

KMS cryptographic calls share a per-account, per-region quota with everything
else in the account. A throttled call is retried, then surfaces as the
temporary failure described below.

## Cookie size

A KMS-sealed cookie is about 250 characters longer than one sealed with a local
key, because it carries the wrapped data key. Browsers cap a cookie at about
4 KB, so a very large ID token can push the session cookie over that limit.

## Developing against a KMS emulator

`make kms_enable && make down && make up` runs
[local-kms](https://github.com/nsmithuk/local-kms) as the `kms` Compose profile.
It points both purposes at `alias/seizu-dev` and leaves
`DELEGATED_TOKEN_ENCRYPTION_KEYS` in place, so existing grants still open. The
key material is generated once into `.compose/kms/seed.yaml`. Ciphertexts
survive restarts while that file is kept, and deleting it makes them
unreadable. `make kms_disable` turns it off again.

The emulator enforces the key and the encryption context, but not key policies
or IAM. Test the purpose split against a real key.
