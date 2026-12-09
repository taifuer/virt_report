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


def mail_application_evidence(items: list[dict], root: str, *, fix_only: bool = False) -> dict:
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
    for item in items:
        if item is root_item or item.get("source") != "ml":
            continue
        body = item.get("body_text") or item.get("body_excerpt") or ""
        # A later withdrawal makes the earlier application insufficient.
        if re.search(r"^\s*(?:(?:but|however)[,\s]+)?(?:(?:I have|I've|I|we have|we)\s+)?"
                     r"(?:reverted|unapplied|dropped)\b", body, re.I | re.M):
            confirmed = {}
            continue
        if message_id(item.get("in_reply_to")) not in root_ids:
            continue  # Applying one patch cannot complete its whole series.
        if subject(item.get("subject")) != subject(root_item.get("subject")):
            continue
        if re.search(r"\bfw(?:d)?\s*:|forwarded message|original message|<blockquote",
                     (item.get("subject") or "") + "\n" + body, re.I):
            continue
        for line in body.splitlines():
            if line.startswith(("diff --git", "---", "+++", "@@")):
                break
            statement = line.strip()
            if fix_only:
                statement = statement.partition(".")[0] + "." if "." in statement else ""
            if (FIX_ONLY_REPLY if fix_only else APPLICATION_REPLY).fullmatch(statement):
                confirmed = {
                    "statement": statement, "author": item.get("author") or "",
                    "at": item.get("created_at") or "", "url": item.get("url") or "",
                }
                break
    return confirmed
