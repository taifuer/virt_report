"""Evidence of an application reply to a particular patch, not an upstream release."""
from __future__ import annotations

import json
import re


APPLICATION_REPLY = re.compile(
    r"(?:applied(?:[,.!]\s*(?:thanks|thank you))?[.!]?|"
    r"applied to kvm-x86 [\w/-]+(?:,\s*(?:thanks|thank you)!?|,\s*with the tweaked comment in patch \d+\.\s*thanks!)?[.!]?|"
    r"(?:and |I have |I've )?pushed to git[.!]?)", re.I,
)
FIX_ONLY_REPLY = re.compile(r"applied (?:only )?the fix to kvm-x86 [\w/-]+\.", re.I)


def application_status(items: list[dict], root: str) -> dict:
    """Recognize a direct application reply, never infer a release from mail."""
    def message_id(value: str | None) -> str:
        return (value or "").strip().strip("<>")

    def is_root(item: dict) -> bool:
        if message_id(root) in {message_id(item.get("native_id")),
                               message_id(item.get("message_id"))}:
            return True
        # HyperKitty groups by the root's archive hash but stores Message-ID
        # in native_id. Use collector metadata, not list order or a guessed ID.
        try:
            raw = item.get("raw_json") or {}
            raw = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return False
        return (isinstance(raw, dict) and raw.get("official_api") is True
                and raw.get("message_hash") == root == raw.get("thread_hash"))

    root_item = next((item for item in items if is_root(item)), None)
    if not root_item or root_item.get("source") != "ml":
        return {}
    root_ids = {message_id(root_item.get(field)) for field in ("native_id", "message_id")}
    root_ids.discard("")
    def subject(value: str | None) -> str:
        value = re.sub(r"^(?:\s*re:\s*)+", "", value or "", flags=re.I)
        return " ".join(value.split()).casefold()

    confirmed = {}
    children = {message_id(m.get("message_id") or m.get("native_id")): m for m in items
                if not re.match(r"\s*re:", m.get("subject") or "", re.I)
                and re.search(r"\[[^\]]*\b[1-9]\d*/\d+\]", m.get("subject") or "")}
    confirmation_targets = {}
    for item in sorted(items, key=lambda r: (r.get("created_at") or "", r.get("id", 0))):
        if item is root_item or item.get("source") != "ml":
            continue
        body = item.get("body_text") or item.get("body_excerpt") or ""
        parent = message_id(item.get("in_reply_to"))
        target = root_item if parent in root_ids else children.get(parent) or confirmation_targets.get(parent)
        if not target or subject(item.get("subject")) != subject(target.get("subject")):
            continue
        if re.search(r"\bfw(?:d)?\s*:|forwarded message|original message|<blockquote",
                     (item.get("subject") or "") + "\n" + body, re.I):
            continue
        lines = [l.strip() for l in re.split(r"(?m)^\s*(?:---\s*$|-- $|diff --git |@@ )", body, 1)[0].splitlines()
                 if l.strip() and not l.lstrip().startswith(">") and not re.match(r"On .+ wrote:", l.strip(), re.I)]
        text = "\n".join(lines)
        withdrawal = re.search(r"(?:^|[.!;]\s*|\n)(?:(?:but|however)[,\s]+)?(?:(?:I|we|this|it|the (?:patch|series))\s+(?:(?:have|has|was|is|been)\s+)*)?(?:reverted|unapplied|dropped)\b", text, re.I)
        if not text or re.search(r"\b(?:if|would|hypothetically)\b[^.\n]*(?:appl(?:y|ied)|revert)", text, re.I):
            continue
        if parent in confirmation_targets and not withdrawal:
            continue
        partial = re.search(r"\b(?:only|except|all but|excluding)\b[^.!\n]*(?:patch(?:es)?\s*[\d,/ –-]*|fix|selftest)|\b(?:patch\s*\d+|selftests?)\b[^.!\n]*still needs? review", text, re.I)
        fix = next((s.partition(".")[0]+"." for s in lines if FIX_ONLY_REPLY.fullmatch(s.partition(".")[0]+".")), "")
        statement = next((s for line in lines for s in [line, *re.split(r"(?<=[.!])\s+",line)]
                          if APPLICATION_REPLY.fullmatch(s)), "") or fix
        if not withdrawal and not statement and not (partial and re.match(r"applied\b", text, re.I)):
            continue
        local = re.search(r"\b(?:local(?:ly)?|my (?:local )?test tree)\b", text, re.I)
        scope = (("reverted" if target is root_item and not partial else "partial-reverted") if withdrawal else "local" if local else
                 "partial" if partial or fix or target is not root_item else "series")
        if not withdrawal and re.search(r"\b(?:not applied|did not apply)\b", text, re.I) and not partial:
            continue
        branch = re.search(r"\bto (kvm-x86 [\w/-]+|[\w/-]+ tree)\b", text, re.I)
        confirmed = dict(scope=scope, action="reverted" if withdrawal else "applied",
                         statement=statement or text, original=text, author=item.get("author") or "",
                         at=item.get("created_at") or "", url=item.get("url") or "", revision=root_item.get("subject"),
                         target=target.get("url") or "", patch_scope=(partial[0] if partial else target.get("subject")),
                         branch=branch[1] if branch else "", fix_only=bool(fix))
        for field in ("message_id", "native_id"):
            if mid := message_id(item.get(field)):
                confirmation_targets[mid] = target
    return confirmed


def mail_application_evidence(items: list[dict], root: str, *, fix_only: bool = False) -> dict:
    proof = application_status(items, root)
    return proof if proof.get("scope") == ("partial" if fix_only else "series") else {}
