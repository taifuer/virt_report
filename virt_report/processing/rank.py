"""Explainable ranking; progress and discussion break ties, not the admission threshold."""
from __future__ import annotations

import math

from . import engineering, review_context
from .architecture import evidence_architectures, focus_priority


def evaluate(thread: dict, items: list, *, evidence: dict | None = None) -> dict:
    title = thread.get("subject") or ""
    ctx = evidence if evidence is not None else review_context.extract([dict(i) for i in items])
    opening, update = (ctx[k].get("excerpt", "") for k in ("opening", "latest"))
    responses = [r["response"]["excerpt"] for r in ctx["reviews"] if r.get("response")]
    assessment = engineering.assess(title, context=ctx)
    architectures = evidence_architectures([title, thread.get("topic_tag")],
        [opening, *[r["excerpt"] for r in ctx["reviews"]], *responses, update])
    tier = assessment["tier"]
    activity = min(0.35, 0.05 * math.log1p(thread.get("message_count", 0))
                   + 0.06 * math.log1p(thread.get("participant_count", 0)))
    # First compare impact, then a specific affected operation. The architecture
    # preference is bounded; evidence on a shared path need not name a processor.
    direct = assessment.get("direct_effect")
    # An established runtime consequence outranks an unqualified fault mention.
    # Both can originate in any dated source, not just the subject line.
    effect = (4 + int(bool((assessment.get("failure_record") or {}).get("consequence"))
                      or assessment.get("measured_effect", False))) if direct else 0
    if direct and (assessment.get("measured_comparison") or
                   (assessment.get("failure_record") or {}).get("status") == "reproducible"):
        effect += 1  # Two measured outcomes or an explicit reproduction carry stronger evidence.
    parts = {"impact": tier * 100, "effect": effect,
             "operation": 2 if tier >= 2 and assessment["operations"] else 0,
             "architecture": (2 - focus_priority(architectures)) * 0.5 if tier >= 2 else 0,
             "activity": round(activity, 3)}
    return {**assessment, "architectures": architectures, "parts": parts,
            "score": round(sum(parts.values()), 3)}


def score(thread: dict, items: list) -> float:
    """Score the persistent thread index with the same policy as period-local ranking."""
    return evaluate(thread, items)["score"]
