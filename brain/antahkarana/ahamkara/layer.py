"""Ahamkara — identity layer (LayerHandler implementation)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from brain.antahkarana.ahamkara.model import Role, SelfModel
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import get_connection
from brain.antahkarana.prompting import complete_json_prompt


class AhamkaraLayer:
    """Manages the user's self-model and social graph in SQLite."""

    layer_id = LayerID.AHAMKARA

    def __init__(self, db_path: Path | str, config: AntahkaranaConfig | None = None) -> None:
        self._db_path = str(db_path)
        self._config = config or AntahkaranaConfig()
        self.self_model: SelfModel = self.load_model()

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _connect(self):
        """Return a WAL-mode connection context manager."""
        return get_connection(self._db_path)

    # ------------------------------------------------------------------
    # Model load / save
    # ------------------------------------------------------------------

    def load_model(self, user_id: str = "default") -> SelfModel:
        """Assemble a SelfModel from ahamkara_profile rows."""
        model = SelfModel(user_id=user_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT field, content, confidence FROM ahamkara_profile "
                "WHERE user_id = ? AND active = 1 "
                "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
                (user_id,),
            ).fetchall()

        scalar_seen: set[str] = set()
        for row in rows:
            field_type = row["field"]
            content = row["content"]
            if field_type == "name":
                if field_type in scalar_seen:
                    continue
                scalar_seen.add(field_type)
                model.name = content
            elif field_type == "role":
                try:
                    data = json.loads(content)
                    model.roles.append(
                        Role(
                            name=data.get("name", content),
                            active=data.get("active", True),
                            context=data.get("context", ""),
                        )
                    )
                except (json.JSONDecodeError, TypeError):
                    model.roles.append(Role(name=content))
            elif field_type == "theme":
                model.current_themes.append(content)
            elif field_type == "ambition":
                model.long_term_ambitions.append(content)
            elif field_type == "value":
                model.values.append(content)
            elif field_type == "constraint":
                model.constraints.append(content)
            elif field_type == "taste":
                try:
                    data = json.loads(content)
                    for key, value in data.items():
                        model.taste_profile.setdefault(key, value)
                except (json.JSONDecodeError, TypeError):
                    pass
            elif field_type == "project":
                try:
                    data = json.loads(content)
                    for key, value in data.items():
                        model.project_ownership.setdefault(key, value)
                except (json.JSONDecodeError, TypeError):
                    pass
            elif field_type == "ego_attachment":
                if field_type in scalar_seen:
                    continue
                scalar_seen.add(field_type)
                try:
                    model.ego_attachment = float(content)
                except ValueError:
                    pass

        return model

    def save_model(self, model: SelfModel) -> None:
        """Upsert the entire SelfModel into ahamkara_profile (one row per item)."""
        with self._connect() as conn:
            # Deactivate existing rows for this user
            conn.execute(
                "UPDATE ahamkara_profile SET active = 0 WHERE user_id = ?",
                (model.user_id,),
            )

            def _insert(field: str, content: str, source: str = "save_model") -> None:
                conn.execute(
                    "INSERT INTO ahamkara_profile (id, user_id, field, content, confidence, source, active) "  # noqa: E501
                    "VALUES (?, ?, ?, ?, ?, ?, 1)",
                    (uuid.uuid4().hex[:16], model.user_id, field, content, 0.5, source),
                )

            if model.name:
                _insert("name", model.name)
            for role in model.roles:
                _insert(
                    "role",
                    json.dumps({"name": role.name, "active": role.active, "context": role.context}),
                )
            for theme in model.current_themes:
                _insert("theme", theme)
            for ambition in model.long_term_ambitions:
                _insert("ambition", ambition)
            for value in model.values:
                _insert("value", value)
            for constraint in model.constraints:
                _insert("constraint", constraint)
            if model.taste_profile:
                _insert("taste", json.dumps(model.taste_profile))
            if model.project_ownership:
                _insert("project", json.dumps(model.project_ownership))
            _insert("ego_attachment", str(model.ego_attachment))

            conn.commit()

        self.self_model = model

    def update_field(self, field: str, content: str, source: str = "explicit") -> None:
        """Insert a single profile field row."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO ahamkara_profile (id, user_id, field, content, confidence, source, active) "  # noqa: E501
                "VALUES (?, ?, ?, ?, ?, ?, 1)",
                (uuid.uuid4().hex[:16], self.self_model.user_id, field, content, 0.5, source),
            )
            conn.commit()
        # Refresh in-memory model
        self.self_model = self.load_model(self.self_model.user_id)

    # ------------------------------------------------------------------
    # Social graph
    # ------------------------------------------------------------------

    def add_person(
        self,
        person: str,
        relationship: str,
        strength: float = 0.5,
        context: str = "",
    ) -> None:
        """Insert a person into the social graph."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO ahamkara_social_graph (id, person, relationship, strength, last_interaction, context) "  # noqa: E501
                "VALUES (?, ?, ?, ?, datetime('now'), ?)",
                (uuid.uuid4().hex[:16], person, relationship, strength, context),
            )
            conn.commit()

    def get_social_graph(self) -> list[dict]:
        """Return all social graph entries."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT person, relationship, strength, last_interaction, context "
                "FROM ahamkara_social_graph ORDER BY strength DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Enrich impulse payload with identity context."""
        model = self.self_model

        # Phase 5: Ego Attachment via Triguna
        from brain.antahkarana.contracts import Guna

        impulse_guna = getattr(impulse, "guna", None)
        if impulse_guna in (Guna.TAMAS, Guna.RAJAS):
            model.ego_attachment = min(1.0, model.ego_attachment + 0.02)
        elif impulse_guna == Guna.SATTVA:
            model.ego_attachment = max(0.0, model.ego_attachment - 0.05)

        # Background persist to limit load
        self.update_field("ego_attachment", str(model.ego_attachment), "ego_engine")

        payload_text = json.dumps(impulse.payload) if impulse.payload else ""
        relevance = model.relevance_to_me(payload_text)
        active_roles = [r.name for r in model.roles if r.active]
        values = list(model.values)
        constraints = list(model.constraints)
        self_name = model.name or model.user_id
        reasons = []
        if active_roles:
            reasons.append(f"roles={', '.join(active_roles)}")
        if model.current_themes:
            reasons.append(f"themes={', '.join(model.current_themes)}")
        if values:
            reasons.append(f"values={', '.join(values)}")
        i_sense = f"{self_name}: " + "; ".join(reasons) if reasons else self_name

        identity_context = {
            "relevance": relevance,
            "active_roles": active_roles,
            "current_themes": model.current_themes,
            "values": values,
            "constraints": constraints,
            "ambitions": list(model.long_term_ambitions),
            "project_ownership": dict(model.project_ownership),
            "layer_boosts": model.layer_boosts(),
            "i_sense": i_sense,
        }
        prompt_invocation = complete_json_prompt(
            "antahkarana.ahamkara.enrichment",
            variables={
                "conversation_json": json.dumps(
                    [
                        {
                            "role": "user",
                            "content": impulse.payload.get("content")
                            or impulse.payload.get("raw_text")
                            or "",
                        }
                    ],
                    default=str,
                ),
                "current_model_json": json.dumps(model.to_dict(), default=str),
            },
            ctx=ctx,
        )
        prompt_response = prompt_invocation.response or {}
        updates = prompt_response.get("updates", [])

        # Ego Rigidity Filter
        if model.ego_attachment > 0.8:
            updates = []  # Ego is too rigid to accept new identity learning

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue={
                "identity_context": identity_context,
                "i_sense": i_sense,
                "suggested_identity_updates": updates,
                "ego_attachment": model.ego_attachment,
                "prompt_id": prompt_invocation.prompt_id,
                "prompt_render_hash": prompt_invocation.render_hash,
            },
            confidence=max(0.5, relevance),
        )

    def health(self) -> dict[str, Any]:
        """Return a summary of the self-model state."""
        m = self.self_model
        return {
            "layer": self.layer_id.value,
            "user_id": m.user_id,
            "name": m.name,
            "roles_count": len(m.roles),
            "themes_count": len(m.current_themes),
            "values_count": len(m.values),
            "social_graph_size": len(self.get_social_graph()),
            "ego_attachment": m.ego_attachment,
        }
