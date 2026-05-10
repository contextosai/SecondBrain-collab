"""User profile module — reads vault/USER.md into a typed UserProfile."""

from brain.profile.model import UserProfile, load_profile

__all__ = ["UserProfile", "load_profile"]
