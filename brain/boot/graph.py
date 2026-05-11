"""Bootstrap graph — seven-stage startup sequencer."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum

from brain.boot.env_guard import check_required_env


class StageName(str, Enum):
    ENV_LOAD = "env_load"
    CONFIG_LOAD = "config_load"
    VAULT_SCAN = "vault_scan"
    DB_MIGRATE = "db_migrate"
    PROVIDER_PROBE = "provider_probe"
    MCP_PREFETCH = "mcp_prefetch"
    PLUGIN_LOAD = "plugin_load"


@dataclass(frozen=True)
class StageResult:
    name: StageName
    ok: bool
    detail: str
    duration_ms: float
    skipped: bool = False


@dataclass(frozen=True)
class BootReport:
    stages: tuple[StageResult, ...]
    total_ms: float

    @property
    def all_ok(self) -> bool:
        return all(s.ok or s.skipped for s in self.stages)

    @property
    def failed(self) -> list[StageResult]:
        return [s for s in self.stages if not s.ok and not s.skipped]

    def to_dict(self) -> dict:
        return {
            "total_ms": self.total_ms,
            "all_ok": self.all_ok,
            "stages": [
                {
                    "name": s.name.value,
                    "ok": s.ok,
                    "detail": s.detail,
                    "duration_ms": s.duration_ms,
                    "skipped": s.skipped,
                }
                for s in self.stages
            ],
        }


def _time_stage(name: StageName, fn) -> StageResult:
    t0 = time.monotonic()
    try:
        ok, detail, skipped = fn()
    except Exception as exc:
        ok, detail, skipped = False, f"error: {exc}", False
    duration_ms = (time.monotonic() - t0) * 1000
    return StageResult(name=name, ok=ok, detail=detail, duration_ms=duration_ms, skipped=skipped)


class BootGraph:
    """Execute boot stages in dependency order, collecting StageResult per stage."""

    def run(self, *, skip_slow: bool = False) -> BootReport:
        t0 = time.monotonic()
        results: list[StageResult] = []

        results.append(_time_stage(StageName.ENV_LOAD, self._stage_env_load))
        results.append(_time_stage(StageName.CONFIG_LOAD, self._stage_config_load))
        results.append(_time_stage(StageName.VAULT_SCAN, self._stage_vault_scan))
        results.append(_time_stage(StageName.DB_MIGRATE, self._stage_db_migrate))

        if skip_slow:
            for name in (StageName.PROVIDER_PROBE, StageName.MCP_PREFETCH, StageName.PLUGIN_LOAD):
                results.append(
                    StageResult(name=name, ok=True, detail="skipped", duration_ms=0.0, skipped=True)
                )
        else:
            results.append(_time_stage(StageName.PROVIDER_PROBE, self._stage_provider_probe))
            results.append(_time_stage(StageName.MCP_PREFETCH, self._stage_mcp_prefetch))
            results.append(_time_stage(StageName.PLUGIN_LOAD, self._stage_plugin_load))

        total_ms = (time.monotonic() - t0) * 1000
        return BootReport(stages=tuple(results), total_ms=total_ms)

    # ── stage implementations ──────────────────────────────────────────────

    def _stage_env_load(self):
        result = check_required_env()
        n_ok = sum(1 for c in result.checks if c.ok)
        n_total = len(result.checks)
        missing = len(result.missing)
        placeholders = len(result.placeholders)
        parts = [f"{n_ok}/{n_total} providers ok"]
        if missing:
            parts.append(f"{missing} missing")
        if placeholders:
            parts.append(f"{placeholders} placeholder(s)")
        if not result.vault_ok:
            parts.append("vault missing")
        if not result.config_ok:
            parts.append("config missing")
        detail = "; ".join(parts)
        ok = result.all_ok or (missing == 0 and placeholders == 0)
        return ok, detail, False

    def _stage_config_load(self):
        try:
            from brain.config import get_config_path

            config_path = get_config_path()
            detail = str(config_path)
            return True, detail, False
        except Exception as exc:
            return False, f"config load failed: {exc}", False

    def _stage_vault_scan(self):
        try:
            from brain.config import get_vault_dir

            vault = get_vault_dir()
            if not vault.exists():
                return False, f"vault not found at {vault}", False
            count = sum(1 for _ in vault.rglob("*.md"))
            return True, f"{count} docs", False
        except Exception as exc:
            return False, f"vault scan failed: {exc}", False

    def _stage_db_migrate(self):
        try:
            from brain.config import get_settings
            from brain.state import run_migrations

            settings = get_settings()
            run_migrations(settings.paths.db_path)
            return True, "migrations ok", False
        except ImportError:
            return True, "skipped (brain.state unavailable)", True
        except Exception as exc:
            return False, f"migration failed: {exc}", False

    def _stage_provider_probe(self):
        try:
            from brain.config import get_settings
            from brain.providers import make_provider  # noqa: F401

            settings = get_settings()
            providers = list(settings.resilience.providers)
            detail = f"{len(providers)} provider(s) importable: {', '.join(providers[:3])}"
            return True, detail, False
        except ImportError as exc:
            return False, f"providers import failed: {exc}", False
        except Exception as exc:
            return True, f"provider probe partial: {exc}", False

    def _stage_mcp_prefetch(self):
        try:
            from brain.mcp.service import MCPService  # noqa: F401

            return True, "MCPService importable", False
        except ImportError as exc:
            return False, f"mcp import failed: {exc}", False
        except Exception as exc:
            return True, f"mcp partial: {exc}", False

    def _stage_plugin_load(self):
        try:
            import pkgutil

            import brain.cli as cli_pkg

            cli_path = list(getattr(cli_pkg, "__path__", []))
            modules: list[str] = []
            if cli_path:
                for info in pkgutil.iter_modules(cli_path):
                    if not info.name.startswith("_"):
                        modules.append(info.name)
            return True, f"{len(modules)} cli module(s) found", False
        except Exception as exc:
            return False, f"plugin load failed: {exc}", False


def run_boot_graph(*, skip_slow: bool = False) -> BootReport:
    """Convenience: create and run a BootGraph."""
    return BootGraph().run(skip_slow=skip_slow)


# Alias for external consumers
BootStage = StageName
