"""Local daemon API for SecondBrain desktop/UI integrations."""

from .app import create_serve_app
from .auth import ensure_local_auth_token

__all__ = ["create_serve_app", "ensure_local_auth_token"]
