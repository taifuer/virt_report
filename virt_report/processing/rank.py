"""Explainable ranking; progress and discussion break ties, not the admission threshold."""
from __future__ import annotations

import math

from . import engineering
from .architecture import detect_architectures, focus_priority


def evaluate(thread: dict, items: list, *, opening: str = "", update: str = "") -> dict:
    title = thread.get("subject") or ""
    assessment = engineering.assess(title, opening, update)
    architectures = detect_architectures([title, thread.get("topic_tag"), *[it["subject"] for it in items]])
    tier = assessment["tier"]
    activity = min(0.35, 0.05 * math.log1p(thread.get("message_count", 0))
                   + 0.06 * math.log1p(thread.get("participant_count", 0)))
    # First compare impact, then a specific affected operation. The architecture
    # preference is bounded; evidence on a shared path need not name a processor.
    parts = {"impact": tier * 100, "operation": 2 if tier >= 2 and assessment["operations"] else 0,
             "architecture": (2 - focus_priority(architectures)) * 0.5 if tier >= 2 else 0,
             "activity": round(activity, 3)}
    return {**assessment, "architectures": architectures, "parts": parts,
            "score": round(sum(parts.values()), 3)}


def score(thread: dict, items: list) -> float:
    """Score the persistent thread index with the same policy as period-local ranking."""
    return evaluate(thread, items, opening=items[0]["body_excerpt"] if items else "",
                    update=items[-1]["body_excerpt"] if len(items) > 1 else "")["score"]
