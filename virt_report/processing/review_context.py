"""Bounded, chronological, source-linked engineering evidence before candidate selection."""
from __future__ import annotations

import re
from email.utils import parseaddr

from .engineering import fault_records, original_prose

_ISSUES = {k: re.compile(v, re.I) for k, v in {
    "compatibility": r"compatib|older (?:guest|host|version)|old migration stream|cannot (?:resume|restore|migrate)|ABI break",
    "locking": r"deadlock|lock inversion|lock order|race condition",
    "lifetime": r"use.after.free|double.free|lifetime|prematurely freed|file descriptor leak",
    "consistency": r"data (?:loss|corruption)|lost writes?|stale (?:mapping|entr)|inconsistent state|drops? (?:the )?pending interrupt",
    "recovery": r"rollback|failure recovery|fails? to (?:resume|restore)|unrecoverable",
    "execution": r"\b(?:crash(?:es|ed)?|hangs?|stalls?|migration (?:fails?|failure))\b",
}.items()}
_RESPONSE = re.compile(r"\b(?:I(?:'ve| have)? |we (?:have )?)?(?:fixed|addressed|corrected|resolved|restored)\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:not|isn't|wasn't|will|could|should|if|might|whether|unresolved)\b|\?", re.I)
_NOISE = re.compile(r"(?:thanks?(?: you)?(?:,? (?:all|everyone))?|ping|any updates?|\+1|lgtm|gentle reminder)[.!?\s]*", re.I)


def same_revision(root: dict, reply: dict) -> bool:
    """In-reply-to can join distinct patch versions; their status is not interchangeable."""
    def version(item):
        match = re.search(r"\[(?=[^\]]*\b(?:PATCH|RFC)\b)([^\]]*)\]", item.get("subject") or "", re.I)
        if match:
            rev = re.search(r"\bv(\d+)\b", match[1], re.I)
            return int(rev[1]) if rev else 1
        return None
    first, other = version(root), version(reply)
    return first is None or other is None or first == other


def _span(prose: str, match: re.Match | None, limit: int) -> str:
    if len(prose) <= limit:
        return prose
    start = max(0, min(len(prose) - limit, match.start() - limit // 4)) if match else 0
    return prose[start:start + limit]


def extract(items: list[dict], root: dict | None = None) -> dict:
    """Caller supplies only as-of messages. Related author replies are not verified fixes."""
    if not items:
        return {"opening": {}, "reviews": [], "latest": {}}
    root = root or items[0]
    def author(item):
        return parseaddr(item.get("author") or "")[1].casefold()

    def card(item, text):
        return dict(excerpt=text, url=item.get("url") or "", at=item.get("activity_at") or item.get("created_at") or "",
                    author=item.get("author") or "")

    def prose(item):
        return original_prose(item.get("body_text") or item.get("body_excerpt") or "", 12500)

    design = prose(root)
    constraint = re.search(r"\brequires?\b|deadlock|corrupt\w*|incompatib\w*|not safe", design[450:], re.I)
    opening_text = design[:900]
    if constraint and constraint.end() + 450 > 850:
        start = max(300, min(450 + constraint.start() - 80, len(design) - 590))
        opening_text = design[:300] + "\n[…]\n" + design[start:start + 590]
    opening = card(root, opening_text)
    if design != opening_text:
        detail = next((r["statement"] for r in fault_records(design, "opening")
                       if r["status"] in {"observed", "triggered", "reproducible"}), "")
        if detail:
            opening["fault_statement"] = detail
    latest, concerns, source_ids = {}, {}, {}
    for item in items:
        if item is root or not same_revision(root, item):
            continue
        body = prose(item)
        if not body or _NOISE.fullmatch(body):
            continue
        hits = [(kind, m) for kind, pattern in _ISSUES.items() if (m := pattern.search(body))]
        latest = card(item, _span(body, hits[0][1] if hits else None, 600))
        owner = author(root) and author(item) == author(root)
        if owner:
            for kind, match in hits:
                prior = concerns.get(kind)
                # Match a specific issue in the author's affirmative statement, not an
                # unrelated fix elsewhere in a long mail or a promise for a future v2.
                sentence = next((s for s in re.split(r"(?<=[.;!?])\s+", body)
                                 if _ISSUES[kind].search(s) and _RESPONSE.search(s) and not _UNCERTAIN.search(s)), "")
                parent = (item.get("in_reply_to") or "").strip("<>")
                if prior and sentence and (not parent or parent in source_ids.get(prior["url"], set())):
                    prior["response"] = card(item, _span(sentence, _ISSUES[kind].search(sentence), 240))
            continue
        source_ids[item.get("url") or ""] = {(item.get(k) or "").strip("<>") for k in ("message_id", "native_id")}
        if not hits:
            fact = next((r for r in fault_records(body, "review")
                         if r["status"] in {"observed", "reproducible", "triggered"}), None)
            if fact:
                concerns["runtime"] = {**card(item, fact["statement"][:360]), "issue": "runtime",
                                       "fault_statement": fact["statement"]}
                continue
        if not hits:
            match = re.search(r"\b(?:EPT|NPT|GIC|SMMU|VMCS|VMCB|virtqueue|IOVA)\b", body, re.I)
            if match and re.search(r"\b(?:invalidat\w*|flush\w*|mapp?ing|inject\w*|restore|routing)\b", body, re.I):
                hits = [("mechanism", match)]
        for kind, match in hits:
            concerns[kind] = {**card(item, _span(body, match, 360)), "issue": kind}
    # Prefer outstanding issues, then recency; do not spend both cards on one reply.
    chosen = {}
    for entry in sorted(concerns.values(), key=lambda c: (c["issue"] != "mechanism", "response" not in c, c["at"]), reverse=True):
        chosen.setdefault((entry["url"], entry["at"], entry["excerpt"]), entry)
        if len(chosen) == 2:
            break
    return dict(opening=opening, reviews=sorted(chosen.values(), key=lambda c: c["at"]), latest=latest)
