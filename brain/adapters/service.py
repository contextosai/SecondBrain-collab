"""Read-only inventory service for normalized adapter manifests."""

from __future__ import annotations

from typing import Any

from .manifest_loader import load_adapter_manifests
from .models import AdapterManifest


class AdapterInventoryService:
    """Expose normalized adapter manifests for CLI and reporting surfaces."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings

    def list_manifests(self) -> list[AdapterManifest]:
        return load_adapter_manifests(self.settings)
