"""Connector framework for pull/push adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class ConnectorEvent:
    source: str
    event_type: str
    payload: dict


class Connector(Protocol):
    name: str

    def pull(self) -> list[ConnectorEvent]: ...

    def push(self, event: ConnectorEvent) -> bool: ...
