"""One FastAPI app per settings snapshot, shared by the route tests.

``create_app()`` re-analyses every route on each call, the costliest step of a
typical route test. The app it builds depends only on the settings it reads, so
tests that run under the same settings can share one.

The cache key is every setting in ``reporting.settings``, not a list of the ones
``create_app()`` reads today: a test that patches any setting before asking for
an app gets one built under that setting, including settings ``create_app()``
starts reading later.

Per-request lookups (patched services, ``report_store`` functions, settings read
inside a handler) behave as they do on a fresh app. What a test puts on the app
itself does not reset on its own: ``dependency_overrides`` is cleared after
every test by the ``_reset_cached_apps`` fixture in ``tests/unit/conftest.py``.
A test that needs two apps with different overrides *at the same time* must
call ``create_app()`` for the second; one after the other is fine.
"""

from collections import OrderedDict

from fastapi import FastAPI

from reporting import settings
from reporting.app import create_app

# Enough for every settings combination one test file uses; an evicted app is
# rebuilt on the next request for it.
_MAX_APPS = 8

_apps: OrderedDict[str, FastAPI] = OrderedDict()


def _settings_key() -> str:
    # Setting names are unique, so sorting never compares two values.
    return repr(sorted((name, value) for name, value in vars(settings).items() if name.isupper()))


def cached_app() -> FastAPI:
    """Return the app ``create_app()`` builds under the current settings, built once per snapshot."""
    key = _settings_key()
    app = _apps.get(key)
    if app is None:
        app = create_app()
        _apps[key] = app
        if len(_apps) > _MAX_APPS:
            _apps.popitem(last=False)
    else:
        _apps.move_to_end(key)
    return app


def reset_cached_apps() -> None:
    """Drop what tests put on the shared apps, so the next test starts clean."""
    for app in _apps.values():
        app.dependency_overrides.clear()
