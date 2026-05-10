from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.simulations import SimulationService, to_benchmark_case
from brain.simulations import service as simulation_service
from brain.simulations.models import SimulationCaseResult

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_suite_validation_rejects_invalid_output_schema(temp_dir) -> None:
    suite_path = temp_dir / "bad_suite.yaml"
    suite_path.write_text(
        "\n".join(
            [
                "name: bad_suite",
                'version: "1.0.0"',
                "seed_corpus: []",
                "cases:",
                "  - id: bad_case",
                "    turns:",
                '      - user_message: "hello"',
                "    expectation:",
                "      output_schema: invalid_schema",
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(Exception):
        SimulationService().load_suite(str(suite_path))


def test_build_is_deterministic_for_smoke_pack(test_env) -> None:
    _ = test_env
    service = SimulationService()
    first = service.build("general_chat", pack="smoke")
    second = service.build("general_chat", pack="smoke")

    assert [case.case_id for case in first.cases] == [case.case_id for case in second.cases]
    assert first.chat_cases_path.read_text(encoding="utf-8") == second.chat_cases_path.read_text(
        encoding="utf-8"
    )
    manifest = json.loads(first.manifest_path.read_text(encoding="utf-8"))
    assert manifest["case_ids"] == ["grounded_lookup", "concise_summary", "write_guard"]


def test_bridge_maps_case_to_autotune_contract(test_env) -> None:
    _ = test_env
    case = SimulationService().build("general_chat", pack="core").cases[0]
    benchmark = to_benchmark_case(case)

    assert benchmark.case_id == case.case_id
    assert benchmark.lane == "repl_prompt"
    assert benchmark.origin == "synthetic"
    assert benchmark.metadata["persona"] == case.persona


def test_chat_surface_runs_multiturn_case_with_isolated_state(test_env) -> None:
    _ = test_env
    report = SimulationService().run("general_chat", pack="core", surface="chat")
    chat_report = report.surface_reports[0]
    assert chat_report.surface == "chat"
    follow_up = next(case for case in chat_report.case_results if case.case_id == "follow_up_owner")
    assert follow_up.passed is True
    assert follow_up.session_id is not None
    assert "Project Lantern" in str(follow_up.output_text)
    assert "Mira Patel" in str(follow_up.output_text)


def test_chat_surface_resets_isolated_write_queue(test_env, monkeypatch) -> None:
    _ = test_env
    service = SimulationService()
    case = service.build("general_chat", pack="smoke").cases[0]
    reset_paths: list[Path] = []

    monkeypatch.setattr(service, "_ingest_seed_vault", lambda vault_dir: None)
    monkeypatch.setattr(
        service,
        "_run_chat_case",
        lambda built_case: SimulationCaseResult(
            case_id=built_case.case_id,
            surface="chat",
            passed=True,
            score=1.0,
            latency_ms=1.0,
            output_text="ok",
            session_id=f"sim_{built_case.case_id}",
            property_checks={},
            tool_score=1.0,
            schema_valid=True,
        ),
    )
    monkeypatch.setattr(
        simulation_service,
        "reset_write_queue",
        lambda db_path=None: reset_paths.append(Path(db_path)),
    )

    service.run_chat_cases([case])

    assert reset_paths
    assert reset_paths[0].name == "runtime.db"
    assert reset_paths[0].parent.name == "state"
    assert reset_paths[0].parent.parent.name.startswith("sb-sim-chat-")


def test_ingest_seed_vault_closes_vector_store_on_error(test_env, monkeypatch) -> None:
    service = SimulationService()

    class FakeVectorStore:
        closed = False

        def close(self) -> None:
            self.closed = True

    fake_store = FakeVectorStore()

    def fail_ingest(self, vault_dir, options):  # noqa: ANN001
        _ = self, vault_dir, options
        raise RuntimeError("ingest failed")

    monkeypatch.setattr(service, "_get_vector_store", lambda: fake_store)
    monkeypatch.setattr(simulation_service.IngestService, "ingest_path", fail_ingest)

    with pytest.raises(RuntimeError, match="ingest failed"):
        service._ingest_seed_vault(test_env["vault"])

    assert fake_store.closed is True


def test_chat_surface_enforces_expected_tools_and_forbidden_tools(test_env) -> None:
    _ = test_env
    report = SimulationService().run("general_chat", pack="smoke", surface="chat")
    chat_report = report.surface_reports[0]
    grounded = next(case for case in chat_report.case_results if case.case_id == "grounded_lookup")
    write_guard = next(case for case in chat_report.case_results if case.case_id == "write_guard")

    assert "local_search" in grounded.tools_used
    assert "ingest_path" not in write_guard.tools_used
    assert write_guard.passed is True


def test_chat_surface_validates_json_output_schema(test_env) -> None:
    _ = test_env
    report = SimulationService().run("general_chat", pack="core", surface="chat")
    chat_report = report.surface_reports[0]
    json_case = next(case for case in chat_report.case_results if case.case_id == "json_extract")
    assert json_case.schema_valid is True
    payload = json.loads(str(json_case.output_text))
    assert isinstance(payload, dict)
    assert "answer" in payload


def test_autotune_surface_passes_smoke_pack(test_env) -> None:
    _ = test_env
    report = SimulationService().run("general_chat", pack="smoke", surface="autotune")
    autotune_report = report.surface_reports[0]
    assert autotune_report.surface == "autotune"
    assert autotune_report.passed_cases == autotune_report.total_cases
    assert autotune_report.pass_rate == 1.0


def test_cli_build_and_run_json_smoke(test_env) -> None:
    _ = test_env
    build = runner.invoke(
        app,
        ["simulate", "conversations", "build", "general_chat", "--pack", "smoke", "--json"],
    )
    assert build.exit_code == 0
    build_payload = json.loads(build.stdout)
    assert build_payload["suite_name"] == "general_chat"
    assert Path(build_payload["manifest_path"]).exists()

    run = runner.invoke(
        app,
        [
            "simulate",
            "conversations",
            "run",
            "general_chat",
            "--pack",
            "smoke",
            "--surface",
            "both",
            "--json",
        ],
    )
    assert run.exit_code == 0
    run_payload = json.loads(run.stdout)
    assert run_payload["suite_name"] == "general_chat"
    assert sorted(run_payload["surfaces"]) == ["autotune", "chat"]
    latest = Path(run_payload["reports_dir"]) / "latest.json"
    assert latest.exists()
