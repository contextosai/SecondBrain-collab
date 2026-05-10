"""Dogfood eval — measure Memory API quality on SecondBrain's own docs+code.

Reproducible via :mod:`brain.evals.dogfood.runner` or ``make eval-dogfood``.
The goldens at ``brain/evals/fixtures/dogfood/sb_self_query.jsonl`` cover
~25 questions a real adopter might ask about SB itself.
"""

from .runner import DogfoodResult, run_dogfood_eval

__all__ = ["DogfoodResult", "run_dogfood_eval"]
