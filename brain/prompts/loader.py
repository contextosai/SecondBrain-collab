"""Load prompt specs from disk or package resources."""

from __future__ import annotations

import logging
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

import yaml

from .models import PromptSpec

logger = logging.getLogger(__name__)


PromptSpecRoot = Path | Traversable


def load_prompt_specs(root: PromptSpecRoot) -> list[tuple[PromptSpec, str]]:
    if not root.exists():
        return []
    loaded: list[tuple[PromptSpec, str]] = []
    for path in _iter_prompt_paths(root):
        if not path.is_file():
            continue
        path_name = Path(path.name)
        suffix_pair = (
            "".join(path_name.suffixes[-2:]) if len(path_name.suffixes) >= 2 else path_name.suffix
        )
        if (
            path_name.suffix != ".md"
            and path_name.suffix not in {".yaml", ".yml"}
            and suffix_pair
            not in {
                ".prompt.yaml",
                ".prompt.yml",
            }
        ):
            continue
        spec = load_prompt_spec(path)
        if spec is not None:
            loaded.append((spec, str(path)))
    return loaded


def load_prompt_spec(path: PromptSpecRoot) -> PromptSpec | None:
    path_name = Path(path.name)
    if path_name.suffix == ".md":
        payload = _load_markdown_spec(path)
    else:
        payload = _load_yaml(path)
    if payload is None:
        return None
    payload = _normalize_legacy_payload(payload)
    try:
        return PromptSpec.model_validate(payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Invalid prompt spec at %s: %s", path, exc)
        return None


def load_prompt_spec_payload(path: PromptSpecRoot) -> dict[str, Any] | None:
    if Path(path.name).suffix == ".md":
        return _load_markdown_spec(path)
    return _load_yaml(path)


def _load_yaml(path: PromptSpecRoot) -> dict[str, Any] | None:
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to parse prompt YAML %s: %s", path, exc)
        return None
    if isinstance(payload, dict):
        return payload
    logger.warning("Prompt YAML has invalid shape %s", path)
    return None


def _load_markdown_spec(path: PromptSpecRoot) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to read prompt markdown %s: %s", path, exc)
        return None
    if not raw.startswith("---\n"):
        logger.warning("Prompt markdown missing frontmatter %s", path)
        return None
    marker = "\n---\n"
    end = raw.find(marker, 4)
    if end == -1:
        logger.warning("Prompt markdown has malformed frontmatter %s", path)
        return None
    header = raw[4:end]
    body = raw[end + len(marker) :]
    try:
        payload = yaml.safe_load(header) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to parse prompt markdown frontmatter %s: %s", path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    payload.setdefault("id", _prompt_id_from_markdown_path(path))
    payload.setdefault("text", body.strip())
    return payload


def _iter_prompt_paths(root: PromptSpecRoot) -> list[PromptSpecRoot]:
    paths: list[PromptSpecRoot] = []
    for child in root.iterdir():
        if child.is_dir():
            paths.extend(_iter_prompt_paths(child))
        else:
            paths.append(child)
    return sorted(paths, key=lambda path: str(path))


def _normalize_legacy_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if "id" in payload:
        return payload
    prompt_id = payload.get("prompt_id")
    text = payload.get("text")
    if isinstance(prompt_id, str) and isinstance(text, str):
        return {
            "id": prompt_id,
            "version": str(payload.get("version", "override")),
            "text": text,
            "tags": list(payload.get("tags", [])) if isinstance(payload.get("tags"), list) else [],
            "status": "active",
            "kind": "text",
            "engine": "minimal",
            "description": str(payload.get("description", "")),
        }
    return payload


def _prompt_id_from_markdown_path(path: PromptSpecRoot) -> str:
    path_obj = Path(str(path))
    if len(path_obj.parts) >= 2 and path_obj.parent.name != "":
        try:
            prompts_root_index = path_obj.parts.index("_prompts")
            relative_parts = list(path_obj.parts[prompts_root_index + 1 :])
            if relative_parts:
                relative_parts[-1] = Path(relative_parts[-1]).stem
                return ".".join(part for part in relative_parts if part)
        except ValueError:
            pass
    return path_obj.stem
