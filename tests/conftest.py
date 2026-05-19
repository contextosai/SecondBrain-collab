"""Pytest configuration and fixtures."""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest
import yaml

# Absolute path to the tests/ root — use this instead of Path(__file__).parent
# in subdirectory test files that need to resolve fixtures/ or golden/ paths.
TESTS_ROOT = Path(__file__).parent


def _apply_pytest_runtime_paths() -> None:
    """Give every pytest worker a writable, hermetic runtime baseline.

    Many tests call ``get_settings()`` directly instead of depending on the
    ``test_env`` fixture. Without a baseline override those tests use the
    developer's home state directory, which is both non-hermetic and may be
    unwritable in sandboxed local runs.
    """

    worker_id = os.environ.get("PYTEST_XDIST_WORKER") or "main"
    review_base = os.environ.get("SB_REVIEW_STATE_BASE")
    if review_base:
        review_root = Path(review_base)
        review_root.mkdir(parents=True, exist_ok=True)
        worker_root = Path(tempfile.mkdtemp(prefix=f"{worker_id}-", dir=review_root))
        atexit.register(shutil.rmtree, worker_root, ignore_errors=True)
    else:
        worker_root = Path(tempfile.mkdtemp(prefix=f"secondbrain-pytest-{worker_id}-"))
        atexit.register(shutil.rmtree, worker_root, ignore_errors=True)

    os.environ["SB_STATE_DIR"] = str(worker_root / "state")
    os.environ["SB_VAULT_DIR"] = str(worker_root / "vault")
    os.environ["SB_CONFIG"] = str(worker_root / "missing-config.yaml")

    state_dir = Path(os.environ["SB_STATE_DIR"])
    vault_dir = Path(os.environ["SB_VAULT_DIR"])
    state_dir.mkdir(parents=True, exist_ok=True)
    vault_dir.mkdir(parents=True, exist_ok=True)
    Path(os.environ["SB_CONFIG"]).parent.mkdir(parents=True, exist_ok=True)


_apply_pytest_runtime_paths()


from brain.config import reset_settings  # noqa: E402
from brain.eval.prompt_runtime import wait_for_prompt_judges  # noqa: E402
from brain.providers import reset_provider_registry  # noqa: E402
from brain.state.db import reset_write_queue  # noqa: E402


@pytest.fixture(autouse=True)
def provider_registry_isolation():
    """Keep provider and settings overrides from leaking between tests."""
    reset_settings()
    reset_provider_registry()
    reset_write_queue()
    yield
    wait_for_prompt_judges()
    reset_write_queue()
    reset_provider_registry()
    reset_settings()


@pytest.fixture
def temp_dir():
    """Create a temporary directory for tests."""
    tmp = tempfile.mkdtemp()
    yield Path(tmp)
    wait_for_prompt_judges()
    reset_write_queue()
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def test_vault(temp_dir):
    """Create a test vault with fixture files."""
    vault = temp_dir / "vault"
    vault.mkdir()

    # Copy fixture files
    fixtures_dir = Path(__file__).parent / "fixtures"
    for fixture_file in fixtures_dir.glob("*.md"):
        shutil.copy(fixture_file, vault / fixture_file.name)

    return vault


@pytest.fixture
def test_state_dir(temp_dir):
    """Create a test state directory."""
    state = temp_dir / "state"
    state.mkdir()
    return state


@pytest.fixture
def test_env(temp_dir, test_vault, test_state_dir):
    """Set up test environment with config pointing to temp dirs.

    Writes a minimal YAML config with no MCP servers so tests that call
    ``get_settings()`` get a clean slate without the production defaults
    (which include MCP server endpoints that are reachable in CI).
    """
    # Write a minimal config so tests that use get_settings() don't inherit
    # production defaults (e.g. MCP server URLs that may be live in this env).
    config_data = {
        "control_plane": {
            "mcp_servers": [
                {
                    "name": "test-stub",
                    "protocol": "mcp",
                    "protocol_version": "2025-11-25",
                    "transport": "streamable_http",
                    "url": "http://localhost:0/mcp/",
                    "headers": {},
                    "enabled": True,
                }
            ]
        },
    }
    config_path = temp_dir / "test_config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    previous_env = {
        "SB_CONFIG": os.environ.get("SB_CONFIG"),
        "SB_VAULT_DIR": os.environ.get("SB_VAULT_DIR"),
        "SB_STATE_DIR": os.environ.get("SB_STATE_DIR"),
    }

    # Set environment variables for test isolation
    os.environ["SB_CONFIG"] = str(config_path)
    os.environ["SB_VAULT_DIR"] = str(test_vault)
    os.environ["SB_STATE_DIR"] = str(test_state_dir)

    # Reset settings to pick up the new config
    reset_settings()

    yield {
        "temp_dir": temp_dir,
        "vault": test_vault,
        "state": test_state_dir,
    }

    for key, value in previous_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    reset_settings()


@pytest.fixture
def test_env_empty_mcp(temp_dir, test_vault, test_state_dir):
    """Like test_env but with an explicitly empty MCP server list.

    Use this fixture for tests that specifically verify behaviour when no MCP
    servers are configured (e.g. the ``mcp list --json`` no-servers path).
    """
    config_data = {"control_plane": {"mcp_servers": []}}
    config_path = temp_dir / "test_config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    previous_env = {
        "SB_CONFIG": os.environ.get("SB_CONFIG"),
        "SB_VAULT_DIR": os.environ.get("SB_VAULT_DIR"),
        "SB_STATE_DIR": os.environ.get("SB_STATE_DIR"),
    }

    os.environ["SB_CONFIG"] = str(config_path)
    os.environ["SB_VAULT_DIR"] = str(test_vault)
    os.environ["SB_STATE_DIR"] = str(test_state_dir)
    reset_settings()

    yield {
        "temp_dir": temp_dir,
        "vault": test_vault,
        "state": test_state_dir,
    }

    for key, value in previous_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    reset_settings()


# ── Slow-test auto-marker ──────────────────────────────────────────────────
#
# Auto-applies ``@pytest.mark.slow`` to tests that match path patterns we
# know take > 2s (heavy autotune runtime, full FastAPI TestClient flows,
# DLQ replay, multi-step Memory API e2e). Without this hook, every test
# author would need to remember to mark — this makes it structural.
#
# ``make test-fast`` runs ``pytest -m "not slow"`` and finishes in ~30s.
# ``make test`` runs everything.

_SLOW_PATH_FRAGMENTS = (
    # Autotune suite — runtime + provider stubs cost 5-30s each.
    "tests/autotune/",
    # Chat runtime tests bring up the full chat stack.
    "tests/chat/test_chat_smoke.py",
    "tests/chat/test_chat_runtime.py",
    "tests/chat/test_chat_commands.py",
    "tests/chat/test_chat_agent_commands.py",
    "tests/chat/test_chat_ux.py",
    # Improvement loop — full session run.
    "tests/improvement/test_improvement_loop.py",
    # A2A CLI replay — DLQ window scans.
    "tests/a2a/test_a2a_cli.py",
    # Capture meeting + data agent governed writes — multi-step.
    "tests/capture/test_capture_cli.py",
    "tests/data_agent/test_data_agent.py",
    # Memory API v1 e2e — single test, core routes plus assimilation in sequence.
    "tests/memory/test_memory_api_v1_e2e.py",
    # Voice PTT — held-key recording loop, ~72s.
    "tests/voice/test_voice_ptt.py",
    # Context CLI find/suggest — multi-pass retrieval.
    "tests/context/test_context_cli.py",
    # Agent profiles — merge + deprecate I/O.
    "tests/agent/test_agent_profiles.py",
    # LanceDB / vector-store backends — disk + index build.
    "tests/memory/indexes/",
)


def pytest_collection_modifyitems(config, items):
    """Stamp ``@pytest.mark.slow`` on tests under known-slow paths."""
    slow_marker = pytest.mark.slow
    for item in items:
        # ``item.location`` is (path, lineno, name); use the path string
        # since it's normalised across platforms.
        path = str(getattr(item, "location", ("",))[0]).replace("\\", "/")
        if any(fragment in path for fragment in _SLOW_PATH_FRAGMENTS):
            item.add_marker(slow_marker)
