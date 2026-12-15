"""RadSim learning through one event store and one retrieval service.

Exports are loaded lazily via PEP 562 so importing `radsim.learning` or
`radsim.agent` never pays the startup cost of the learning stack until a
learning function is actually called.
"""

from importlib import import_module

_EXPORTS = {
    ".events": (
        "LearningEvent",
        "ReflectionEngine",
        "TaskOutcome",
        "TaskOutcomeTracker",
        "TaskReflection",
        "get_improvement_opportunities",
        "get_reflection_engine",
        "record_revert",
        "reflect_on_completion",
    ),
    ".preference_learner": (
        "PreferenceLearner",
        "adjust_prompt_for_preferences",
        "get_learned_preferences",
        "get_preference_learner",
        "record_feedback",
    ),
    ".proposals": (
        "ImprovementProposal",
        "ProposalEngine",
        "SelfImprover",
        "analyze_and_propose_improvements",
        "approve_proposal",
        "get_pending_proposals",
        "get_self_improver",
        "reject_proposal",
    ),
    ".retrieval": (
        "ErrorAnalyzer",
        "FewShotAssembler",
        "TaskExample",
        "ToolExecution",
        "ToolOptimizer",
        "check_similar_error",
        "flush_tool_optimizer",
        "get_error_analyzer",
        "get_error_patterns",
        "get_examples_for_task",
        "get_few_shot_assembler",
        "get_tool_optimizer",
        "get_tool_rankings",
        "inject_examples_into_prompt",
        "rank_learning_events",
        "record_error",
        "suggest_tool_chain",
        "text_similarity",
        "tfidf_cosine_scores",
        "track_tool_execution",
        "verified_success_events",
    ),
    ".store": (
        "LearningAnalytics",
        "LearningStore",
        "export_learning_report",
        "get_analytics",
        "get_learning_stats",
        "get_learning_store",
        "reset_learning_category",
    ),
}

_LAZY_MAP = {
    name: module_path
    for module_path, names in _EXPORTS.items()
    for name in names
}

__all__ = sorted(_LAZY_MAP)


def __getattr__(name: str):
    module_path = _LAZY_MAP.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_path, package=__name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return __all__
