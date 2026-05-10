"""Connector interfaces and built-in adapters."""

from .base import Connector, ConnectorEvent
from .file_connector import FileConnector
from .state import ConnectorStateStore

__all__ = [
    "Connector",
    "ConnectorEvent",
    "ConnectorStateStore",
    "FileConnector",
]
