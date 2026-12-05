"""A pinned subject company. The rules now live in :mod:`sandbox_engine.scope`.

Kept so existing imports keep working; new code imports from ``scope``.
"""

from .scope import SCOPE_SAFE_INTENTS, normalise_scope, pinned_route

__all__ = ["SCOPE_SAFE_INTENTS", "normalise_scope", "pinned_route"]
