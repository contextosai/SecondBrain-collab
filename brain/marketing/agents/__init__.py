"""Marketing sub-agents package.

Sub-agent IDs:
  agent.marketer.extractor
  agent.marketer.audience_planner
  agent.marketer.offer_eligibility
  agent.marketer.creative_studio
  agent.marketer.policy_guard
  agent.marketer.experiment_designer
  agent.marketer.execution_planner
  agent.marketer.evaluator
"""

from .audience import AudiencePlannerAgent
from .creative import CreativeStudioAgent
from .evaluator import EvaluatorAgent
from .execution import ExecutionPlannerAgent
from .experiment import ExperimentDesignerAgent
from .extractor import BriefExtractorAgent
from .offer import OfferAndEligibilityAgent
from .policy import PolicyGuardAgent

__all__ = [
    "BriefExtractorAgent",
    "AudiencePlannerAgent",
    "OfferAndEligibilityAgent",
    "CreativeStudioAgent",
    "PolicyGuardAgent",
    "ExperimentDesignerAgent",
    "ExecutionPlannerAgent",
    "EvaluatorAgent",
]
