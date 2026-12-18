"""Which Seizu installation this is, wherever that needs saying outside it.

Imports nothing from ``reporting`` at module level, so modules kept free of
those imports can still use it.
"""

#: The id used when ``SEIZU_DEPLOYMENT_ID`` is unset. Installations that leave
#: it unset share this one identity, so set it whenever two of them share a
#: sandbox provider account or a graph.
DEFAULT_DEPLOYMENT_ID = "default"


def deployment_id() -> str:
    """This installation's identity: ``SEIZU_DEPLOYMENT_ID``, or the default."""
    from reporting import settings

    return settings.SEIZU_DEPLOYMENT_ID or DEFAULT_DEPLOYMENT_ID
