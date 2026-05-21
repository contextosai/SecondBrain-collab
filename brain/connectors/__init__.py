"""Connector interfaces and built-in adapters."""

from .base import Connector, ConnectorEvent
from .file_connector import FileConnector
from .microsoft365 import Microsoft365Connector, Microsoft365IngestItem
from .state import ConnectorStateStore

__all__ = [
    "Connector",
    "ConnectorEvent",
    "ConnectorStateStore",
    "FileConnector",
    "Microsoft365Connector",
    "Microsoft365IngestItem",
]
