"""Re-seal every stored delegated grant and client registration under the current key.

Usage, with the same settings as the web service::

    python -m reporting.commands.reseal_vault

Run it after setting ``DELEGATED_TOKEN_KMS_KEY_ID`` (with
``DELEGATED_TOKEN_ENCRYPTION_KEYS`` still set, so existing rows open), or after
prepending a key to ``DELEGATED_TOKEN_ENCRYPTION_KEYS``. When it reports no
unreadable rows, the old key can be removed. It is safe to run while Seizu is
serving, and safe to run again. Exits non-zero if any row could not be read.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from reporting import setup_logging  # noqa: F401
from reporting.services import report_store, token_vault

logger = logging.getLogger(__name__)


async def _run() -> token_vault.ResealResult:
    await report_store.initialize()
    return await token_vault.reseal_all()


def main() -> None:
    result = asyncio.run(_run())
    logger.info(
        "Re-sealed the token vault under key %r: %d grants, %d client registrations; "
        "%d grants and %d registrations changed meanwhile; %d grants and %d registrations could not be read",
        result.current_key_id,
        result.grants_resealed,
        result.clients_resealed,
        result.grants_changed_meanwhile,
        result.clients_changed_meanwhile,
        result.grants_unreadable,
        result.clients_unreadable,
    )
    if result.grants_unreadable or result.clients_unreadable:
        sys.exit(1)


if __name__ == "__main__":
    main()
