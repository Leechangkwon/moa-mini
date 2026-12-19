"""Closed-loop Self-Evolution Engine: Signals, 5-Gate Shadow Eval, Circuit Breaker, and Memories."""

from apps.evolve.engine import (
    ALLOWED_SIGNAL_SOURCES,
    ALLOWED_SIGNAL_TAGS,
    create_and_evaluate_proposal,
    decide_proposal,
    list_memories,
    list_proposals,
    list_signals,
    seed_baseline_memories,
    submit_signal,
)

__all__ = [
    "ALLOWED_SIGNAL_SOURCES",
    "ALLOWED_SIGNAL_TAGS",
    "create_and_evaluate_proposal",
    "decide_proposal",
    "list_memories",
    "list_proposals",
    "list_signals",
    "seed_baseline_memories",
    "submit_signal",
]
