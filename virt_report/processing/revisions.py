"""Resolve archival reply trees into submissions; a reply belongs to its nearest submission."""
from __future__ import annotations

import re

_TAG = re.compile(r"^\s*\[(?=[^\]]*\b(?:PATCH|RFC|PULL)\b)([^\]]+)\]", re.I)


def mid(value: str | None) -> str:
    return (value or "").strip().strip("<>")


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
        if m is root or (submission and tag and (not part or not int(part[1]))):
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
        members[mid(current["native_id"])].append(m)
    return [(r, [r, *(m for m in members[k] if m is not r)]) for k, r in roots.items()]
