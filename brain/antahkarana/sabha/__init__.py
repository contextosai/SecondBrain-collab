"""Sabha layer — multi-agent consensus deliberation."""

from brain.antahkarana.sabha.agents import CuratorAgent, HistorianAgent
from brain.antahkarana.sabha.consensus import Sabha
from brain.antahkarana.sabha.debate import CounterArgument, DebateEngine, DebateRound
from brain.antahkarana.sabha.models import DissentRecord, SabhaVerdict

__all__ = [
    "Sabha",
    "SabhaVerdict",
    "DissentRecord",
    "HistorianAgent",
    "CuratorAgent",
    "DebateEngine",
    "DebateRound",
    "CounterArgument",
]
