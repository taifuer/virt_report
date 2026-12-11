"""Resolve archival reply trees into submissions; a reply belongs to its nearest submission."""
from __future__ import annotations

import re

_TAG = re.compile(r"^\s*\[(?=[^\]]*\b(?:PATCH|RFC|PULL)\b)([^\]]+)\]", re.I)


def mid(value: str | None) -> str:
    return (value or "").strip().strip("<>")


def patch_part(subject: str | None) -> tuple[int, int, int] | None:
    """Return revision, part, total from the submission tag (zero denotes a cover)."""
    tag = _TAG.match(re.sub(r"^(?:\s*re:\s*)+", "", subject or "", flags=re.I))
    if tag and (part := re.search(r"\b(\d+)/(\d+)\b", tag[1])):
        version = re.search(r"\bv(\d+)\b", tag[1], re.I)
        return int(version[1]) if version else 1, int(part[1]), int(part[2])
    return None


def target_scope(subject: str | None) -> str:
    part = patch_part(subject)
    return "partial" if part and part[1] > 0 else "series"


def addresses_submission(root: dict, message: dict) -> bool:
    """The comment names this submission, rather than one patch in its series."""
    def topic(item):
        return " ".join(re.sub(r"^(?:\s*re:\s*)+", "", item.get("subject") or "", flags=re.I).casefold().split())
    return mid(root.get("native_id")) == mid(message.get("native_id")) or topic(root) == topic(message)


def split(root: dict, messages: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Keep cover/singleton submissions distinct, even within one archive thread."""
    roots = {}
    parents = {}
    for m in messages:
        key = mid(m["native_id"])
        tag = _TAG.match(" ".join((m.get("subject") or "").split()))
        part = re.search(r"\b(\d+)/\d+\b", tag[1]) if tag else None
        submission = m.get("kind") in {"patch", "rfc"} or (tag and "pull" in tag[1].casefold())
        fragment = patch_part(m.get("subject"))
        new_fragment_root = fragment and fragment[1] == 1 and not any(
            (p := patch_part(h.get("subject"))) and p[0] == fragment[0] and p[2] == fragment[2]
            for h in roots.values())
        if m is root or (submission and tag and (not part or not int(part[1]) or new_fragment_root)):
            roots[key] = m
        for identifier in (key, mid(m.get("message_id"))):
            if identifier:
                parents[identifier] = m
    members = {k: [] for k in roots}
    for m in messages:
        current, seen = m, set()
        while mid(current["native_id"]) not in roots:
            parent = parents.get(mid(current.get("in_reply_to")))
            if parent is None or mid(parent["native_id"]) in seen:
                current = root
                break
            seen.add(mid(parent["native_id"]))
            current = parent
        part = patch_part(m.get("subject"))
        inherited = patch_part(current.get("subject"))
        if part and (not inherited or inherited[0] != part[0]):
            # Some senders thread every revision under the first cover. Only
            # use a unique same-version cover/first part within this tree.
            matches = [h for h in roots.values() if (p := patch_part(h.get("subject")))
                       and p[0] == part[0] and p[2] == part[2]]
            if len(matches) == 1:
                current = matches[0]
        members[mid(current["native_id"])].append(m)
    return [(r, [r, *(m for m in members[k] if m is not r)]) for k, r in roots.items()]
