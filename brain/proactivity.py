"""Proactivity level enum and helpers for SecondBrain.

Controls how autonomously the system acts on your behalf:
  OBSERVER  — logs and indexes only, never proacts
  ADVISOR   — generates briefings and suggestions, no side effects
  ASSISTANT — drafts and outputs ready for approval, sends on explicit --force
  PARTNER   — fully autonomous (heartbeat, auto-send, background actions)
"""

from __future__ import annotations

from enum import Enum


class ProactivityLevel(str, Enum):
    OBSERVER = "observer"
    ADVISOR = "advisor"
    ASSISTANT = "assistant"
    PARTNER = "partner"


_RANK: dict[ProactivityLevel, int] = {
    ProactivityLevel.OBSERVER: 0,
    ProactivityLevel.ADVISOR: 1,
    ProactivityLevel.ASSISTANT: 2,
    ProactivityLevel.PARTNER: 3,
}


def requires_confirmation(level: ProactivityLevel) -> bool:
    """Return True if a side-effectful action needs explicit user confirmation."""
    return _RANK[level] < _RANK[ProactivityLevel.PARTNER]


def can_auto_send(level: ProactivityLevel) -> bool:
    """Return True if the system may send messages/emails without prompting."""
    return level == ProactivityLevel.PARTNER


def can_generate_drafts(level: ProactivityLevel) -> bool:
    """Return True if the system may proactively draft messages."""
    return _RANK[level] >= _RANK[ProactivityLevel.ASSISTANT]


def can_write_briefings(level: ProactivityLevel) -> bool:
    """Return True if the system may write daily briefings."""
    return _RANK[level] >= _RANK[ProactivityLevel.ADVISOR]
