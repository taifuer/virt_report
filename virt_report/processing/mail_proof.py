"""Evidence of an application reply to a particular patch, not an upstream release."""
from __future__ import annotations

import json
import re
from . import revisions
from .review_context import same_revision


# A destination describes a maintainer branch, not an upstream release.
# Match the whole receipt so that qualifications cannot be truncated.
_BRANCH = (r"(?:fixes|[\w-]+[.-](?:next|fixes)|(?:the )?(?!(?:my|test|private|local)\b)[\w/-]+(?: next)? branch"
           r"(?: for v\d+(?:\.\d+)+)?)")
APPLICATION_REPLY = re.compile(
    r"(?:applied(?:[,.!]\s*(?:thanks|thank you))?[.!]?|"
    rf"applied to {_BRANCH}(?:,\s*(?:thanks|thank you))?[.!]?|"
    r"applied to kvm-x86 [\w/-]+(?:,\s*(?:thanks|thank you)!?|,\s*with the tweaked comment in patch \d+\.\s*thanks!)?[.!]?|"
    r"(?:and |I have |I've )?pushed to git[.!]?|(?:I (?:have )?)?applied (?:the (?:entire|whole) series|all (?:the )?patches)(?: to [\w/-]+)?[.!]?)", re.I,
)
FIX_ONLY_REPLY = re.compile(r"applied (?:only )?the fix to kvm-x86 [\w/-]+\.", re.I)
_WITHDRAWAL = re.compile(
    r"(?:(?:but|however)[, ]+)?(?:(?:I|we|this|it|the (?:patch|series))\s+(?:(?:have|has|was|is|been)\s+)*)?"
    r"(?:reverted|unapplied|dropped)(?:\s+(?:(?:this|the) (?:change|patch|(?:whole |entire )?series)|"
    r"(?P<member>patch\s+[0-9]+(?:/[0-9]+)?)|it))?(?:\s+afterwards)?[.!]?", re.I)
_COMMIT_LIST = re.compile(r"(?m)^\[(\d+)/(\d+)\]\s*([^\n]+)\n\s*(https://[^\s<>]+/commit/[0-9a-f]{7,64})\s*$", re.I)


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

    confirmed, applied_parts = {}, {}
    children = {message_id(m.get("message_id") or m.get("native_id")): m for m in items
                if not re.match(r"\s*re:", m.get("subject") or "", re.I)
                and revisions.target_scope(m.get("subject")) == "partial"}
    confirmation_targets = {}
    for item in sorted(items, key=lambda r: (r.get("created_at") or "", r.get("id", 0))):
        if item is root_item or item.get("source") != "ml" or not same_revision(root_item, item):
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
        # A soft line break before "reverted?" is part of a review question.
        # A past design decision ("we dropped this from the last revision")
        # is not a withdrawal of the patch under review.
        sentences = re.split(r"(?<=[.!?;])\s+", " ".join(text.split()))
        withdrawal = next((m for s in sentences if (m := _WITHDRAWAL.fullmatch(s))), None)
        if not text or re.search(r"\b(?:if|would|hypothetically)\b[^.\n]*(?:appl(?:y|ied)|revert)", text, re.I):
            continue
        if parent in confirmation_targets and not withdrawal:
            continue
        partial = re.search(r"\b(?:only|except|all but|excluding)\b[^.!\n]*(?:patch(?:es)?\s*[\d,/ –-]*|fix|selftest)|\b(?:patch\s*\d+|selftests?)\b[^.!\n]*still needs? review", text, re.I)
        fix = next((s.partition(".")[0]+"." for s in lines if FIX_ONLY_REPLY.fullmatch(s.partition(".")[0]+".")), "")
        statement = next((s for line in lines for s in [line, *re.split(r"(?<=[.!])\s+",line)]
                          if APPLICATION_REPLY.fullmatch(s)), "") or fix
        # A destination receipt can describe a modified series. A rejected
        # member is not an application of all submitted patches.
        omitted = re.search(r"\bpatch\s+\d+(?:/\d+)?\s+(?:can't|cannot|could not|couldn't) be applied\b",
                            text, re.I)
        if omitted:
            destination = next((line.split(", ", 1)[-1] for line in lines
                                if re.fullmatch(rf"(?:thanks, )?applied to {_BRANCH}[.!]?", line, re.I)), "")
            if not withdrawal and not (destination or statement):
                continue
            partial = omitted
            statement = destination or statement
        if not withdrawal and not statement and not (partial and re.match(r"applied\b", text, re.I)):
            continue
        # Numbered commit subjects (e.g. "Sync CR8 to the local APIC") are
        # not qualifications of the destination. Keep prose after the list.
        receipt = "\n".join(line for line in lines
                            if not re.match(r"^\[\d+/\d+\]\s+[\w./-]+:\s+", line))
        local = re.search(r"\b(?:local(?:ly)?|my (?:local )?test tree)\b", receipt, re.I)
        whole = bool(re.search(r"(?:the (?:entire|whole) series|all (?:the )?patches)", statement, re.I) or
                     (withdrawal and re.search(r"\bseries\b",withdrawal[0],re.I)))
        member_scope = "series" if whole else revisions.target_scope(target.get("subject"))
        if withdrawal and withdrawal["member"]:
            number = int(re.search(r"\d+",withdrawal["member"])[0])
            named = [m for m in children.values() if (p := revisions.patch_part(m["subject"])) and p[1]==number
                     and same_revision(root_item,m)]
            if len(named)==1:
                target=named[0]
        limited = partial or fix or member_scope == "partial" or (withdrawal and withdrawal["member"])
        scope = (("partial-reverted" if limited else "reverted") if withdrawal else "local" if local else
                 "partial" if limited else "series")
        if not withdrawal and re.search(r"\b(?:not applied|did not apply)\b", text, re.I) and not partial:
            continue
        branch = re.search(rf"\bto (kvm-x86 [\w/-]+|[\w/-]+ tree|{_BRANCH})\b", statement, re.I)
        record = dict(scope=scope, action="reverted" if withdrawal else "applied",
                         statement=withdrawal[0] if withdrawal else statement or text, original=text, author=item.get("author") or "",
                         at=item.get("created_at") or "", url=item.get("url") or "", revision=root_item.get("subject"),
                         target=target.get("url") or "", target_scope="partial" if limited else "series",
                         patch_scope=(partial[0] if partial else target.get("subject")),
                         branch=branch[1] if branch else "", fix_only=bool(fix))
        part = revisions.patch_part(target.get("subject"))
        if part and part[1] and withdrawal:
            applied_parts.pop(part, None)
        elif part and part[1] and scope == "partial" and not partial and not fix:
            applied_parts[part] = record
            # A reply to 1/N can explicitly document every sibling. Require each
            # ordinal, submitted subject and distinct commit receipt before promotion.
            listed = {}
            for n,total,title,url in _COMMIT_LIST.findall(text):
                key = (part[0],int(n),int(total))
                matches = [m for m in children.values() if revisions.patch_part(m["subject"]) == key
                           and subject(re.sub(r"^\s*\[[^\]]+\]\s*", "", m["subject"])) == subject(title)]
                if len(matches)==1 and key not in listed:
                    listed[key] = dict(record,target=matches[0]["url"],commit_url=url)
            if len(listed)==part[2] and len({v["commit_url"] for v in listed.values()})==len(listed):
                applied_parts.update(listed)
        if scope == "reverted":
            applied_parts.clear()
        confirmed = record if scope != "partial" or confirmed.get("scope") != "series" else confirmed
        if part and part[2] > 0 and len(applied_parts) >= part[2] and scope == "partial":
            members = [applied_parts.get((part[0], n, part[2])) for n in range(1, part[2]+1)]
            if all(m and m["url"] and m["at"] for m in members):
                confirmed = dict(record, scope="series", target_scope="series", members=members)
        for field in ("message_id", "native_id"):
            if mid := message_id(item.get(field)):
                confirmation_targets[mid] = target
    return confirmed


def mail_application_evidence(items: list[dict], root: str, *, fix_only: bool = False) -> dict:
    proof = application_status(items, root)
    return proof if proof.get("scope") == ("partial" if fix_only else "series") else {}
