"""Ahamkara — SelfModel dataclass and identity helpers."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Role:
    """A role the user currently holds."""

    name: str
    active: bool = True
    context: str = ""


@dataclass
class SelfModel:
    """In-memory representation of the user's identity profile."""

    user_id: str
    name: str = ""
    roles: list[Role] = field(default_factory=list)
    current_themes: list[str] = field(default_factory=list)
    long_term_ambitions: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    taste_profile: dict[str, float] = field(default_factory=dict)
    project_ownership: dict[str, str] = field(default_factory=dict)
    ego_attachment: float = 0.5

    # ------------------------------------------------------------------
    # Derived helpers
    # ------------------------------------------------------------------

    def layer_boosts(self) -> dict[str, float]:
        """Return context-layer weight boosts based on active themes."""
        boosts: dict[str, float] = {}
        if any("code" in t.lower() or "engineer" in t.lower() for t in self.current_themes):
            boosts["CODE_ENRICHMENT"] = 1.3
        if any("meeting" in t.lower() or "team" in t.lower() for t in self.current_themes):
            boosts["INSTITUTIONAL"] = 1.2
        if self.values:
            boosts["MEMORY"] = 1.1
        return boosts

    def relevance_to_me(self, content: str) -> float:
        """0-1 score: how relevant is *content* to my identity?"""
        content_lower = content.lower()
        fields = (
            self.current_themes
            + self.values
            + [r.name for r in self.roles if r.active]
            + list(self.project_ownership.keys())
        )
        if not fields:
            return 0.0
        matches = sum(1 for f in fields if f.lower() in content_lower)
        return min(1.0, matches / max(len(fields) * 0.3, 1))

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id,
            "name": self.name,
            "roles": [
                {"name": r.name, "active": r.active, "context": r.context} for r in self.roles
            ],
            "current_themes": self.current_themes,
            "long_term_ambitions": self.long_term_ambitions,
            "values": self.values,
            "constraints": self.constraints,
            "taste_profile": self.taste_profile,
            "project_ownership": self.project_ownership,
            "ego_attachment": self.ego_attachment,
        }
