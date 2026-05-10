"""Chitta — keyword-based emotional tagging for memories."""

from __future__ import annotations

from dataclasses import dataclass

_POSITIVE_WORDS = frozenset(
    {
        "happy",
        "joy",
        "success",
        "great",
        "excellent",
        "love",
        "wonderful",
        "achieve",
        "win",
        "celebrate",
        "proud",
        "grateful",
        "excited",
        "thrilled",
        "awesome",
        "fantastic",
        "brilliant",
        "perfect",
        "amazing",
        "delighted",
    }
)

_NEGATIVE_WORDS = frozenset(
    {
        "sad",
        "fail",
        "error",
        "bad",
        "terrible",
        "hate",
        "awful",
        "regret",
        "loss",
        "frustrated",
        "angry",
        "disappointed",
        "anxious",
        "worried",
        "stress",
        "problem",
        "crisis",
        "broken",
        "wrong",
        "fear",
    }
)

_HIGH_AROUSAL_WORDS = frozenset(
    {
        "urgent",
        "critical",
        "emergency",
        "deadline",
        "asap",
        "immediately",
        "excited",
        "thrilled",
        "angry",
        "furious",
        "panic",
        "rush",
        "crisis",
        "breaking",
        "alert",
        "important",
        "now",
    }
)


@dataclass
class EmotionalTag:
    """Valence [-1, +1] and arousal [0, 1] for a piece of content."""

    valence: float  # -1 (negative) to +1 (positive)
    arousal: float  # 0 (calm) to 1 (intense)
    tags: list[str]


class EmotionalTagger:
    """Keyword-based emotional valence and arousal tagger."""

    def tag(self, content: str) -> EmotionalTag:
        words = set(content.lower().split())
        pos = len(words & _POSITIVE_WORDS)
        neg = len(words & _NEGATIVE_WORDS)
        high = len(words & _HIGH_AROUSAL_WORDS)

        total = pos + neg
        if total == 0:
            valence = 0.0
        else:
            valence = round((pos - neg) / total, 4)

        # Arousal: base 0.5, boosted by high-arousal word count
        arousal = min(1.0, round(0.3 + 0.15 * high, 4))

        tags: list[str] = []
        if valence > 0.3:
            tags.append("positive")
        elif valence < -0.3:
            tags.append("negative")
        else:
            tags.append("neutral")
        if arousal > 0.6:
            tags.append("high_arousal")

        return EmotionalTag(valence=valence, arousal=arousal, tags=tags)
