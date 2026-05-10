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

from .extractor import BriefExtractorAgent
from .audience import AudiencePlannerAgent
from .offer import OfferAndEligibilityAgent
from .creative import CreativeStudioAgent
from .policy import PolicyGuardAgent
from .experiment import ExperimentDesignerAgent
from .execution import ExecutionPlannerAgent
from .evaluator import EvaluatorAgent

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
