"""Period-local editorial events. Original threads, URLs and revision states stay independent."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from email.utils import parseaddr
from itertools import groupby

from virt_report.report_projects import project_of
from .engineering import original_prose
from . import ownership, revisions


def series_identity(subject: str) -> tuple[str, int] | None:
    subject = " ".join((subject or "").split())
    match = re.fullmatch(r"\[([^\]]+)\]\s*(.+)", subject)
    if not match or not re.search(r"\b(?:patch|rfc)\b", match[1], re.I):
        return None
    part = re.search(r"\b(\d+)/\d+\b", match[1])
    if part and int(part[1]):
        return None
    version = re.search(r"\bv(\d+)\b", match[1], re.I)
    return match[2].casefold(), int(version[1]) if version else 1


def series_key(project: str, subject: str, author: str) -> tuple[str, int] | None:
    revision = series_identity(subject)
    address = parseaddr(author or "")[1].casefold()
    if not revision or not address:
        return None
    # A backport and a mainline proposal may have the same author and title.
    bracket = subject.split("]",1)[0].lstrip("[").casefold()
    track = re.sub(r"\b(?:rfc|patch|resend|v\d+|\d+/\d+)\b"," ",bracket)
    identity = "\n".join([project_of(project.casefold())[0], address, " ".join(track.split()), revision[0]])
    return hashlib.sha256(identity.encode()).hexdigest(), revision[1]


def compatible_targets(rows: list[dict]) -> bool:
    """Known contradictory targets veto a title/author match; missing paths are unknown."""
    known = [set(r.get("architectures") or r.get("engineering", {}).get("architectures") or []) for r in rows]
    if any(a.isdisjoint(b) for i, a in enumerate(known) for b in known[i+1:] if a and b):
        return False
    proofs = [r.get("target_proof") or {} for r in rows]
    for i, left in enumerate(proofs):
        for right in proofs[i+1:]:
            a, b = left.get("paths"), right.get("paths")
            if a and b and set(a).isdisjoint(b):
                if not any(x.get("parent_id") and x["parent_id"] == y.get("submission_id")
                           for x, y in ((left, right), (right, left))):
                    return False
    return True


def target_basis(rows: list[dict]) -> str:
    paths = [set((r.get("target_proof") or {}).get("paths") or []) for r in rows]
    if not paths or not all(paths):
        return "author_track_title"
    return "patch_paths" if set.intersection(*paths) else "submission_lineage"


_PING = re.compile(r"(?:ping|any updates?|gentle reminder|thanks?(?: you)?|\+1|lgtm)[.!?\s]*", re.I)
_MILESTONE = re.compile(r"^(?:Reviewed|Tested|Acked)-by:|^(?:I(?:'ve| have)? )?(?:applied|pushed|withdrawn|reverted)\b", re.I | re.M)
_DEPLOYED = re.compile(r"\b(?:we|I) (?:have )?(?:deployed|rolled out) (?:this (?:patch|change|fix|series)|"
                       r"these patches) (?:to|in|across) our (?P<scope>production (?:hosts?|fleet|cluster|servers?))\b"
                       r"[^.!?\n]{0,90}?\b(?:on (?P<day>\d{4}-\d\d-\d\d)|today)\b", re.I)


def production_evidence(active: list[dict], start: str, end: str, root: dict | None = None) -> dict:
    """A dated, first-person rollout of this exact change, not 'production-ready' or CI."""
    for item in reversed(active):
        if not item.get("author") or not item.get("url"):
            continue
        body = original_prose(item.get("body_text") or item.get("body_excerpt") or "", 1800)
        for sentence in re.split(r"(?<=[.!?])\s+", body):
            match = _DEPLOYED.match(sentence)
            if not match or re.search(r"\b(?:if|unless|would|hypothetically|suppose|not deployed)\b|\?", sentence, re.I):
                continue
            stamp = item.get("created_at") or ""
            day = match["day"] or stamp[:10]
            if start[:10] <= day <= end[:10] and day <= stamp[:10] and start <= stamp < end:
                subject = item.get("subject")
                scope = revisions.target_scope(subject)
                if root and not revisions.addresses_submission(root, item) and scope != "partial":
                    continue
                return dict(statement=sentence, at=stamp, day=day, url=item["url"], author=item["author"],
                            revision=subject, patch_subject=subject, target_scope=scope, scope=match["scope"])
    return {}


def progress_marker(active: list[dict]) -> tuple[str, bool]:
    """Fingerprints authored updates, not quotes, refreshed metadata, or reply counts."""
    substantive = []
    for item in active:
        body = item.get("body_text") or item.get("body_excerpt") or ""
        prose = original_prose(body, 65536)
        # Trailers quoted by a reply do not describe new review.
        authored = re.split(r"(?m)^(?:---\s*$|diff --git |@@ )", body, maxsplit=1)[0]
        milestone = next((line.strip() for line in authored.splitlines()
                          if _MILESTONE.match(line.strip())), "")
        if item["source"] == "gitlab":
            raw = item.get("raw_json") or {}
            if isinstance(raw, str):
                raw = json.loads(raw)
            prose = "|".join((item.get("subject", ""), prose, str(raw.get("state", "")),
                              str(raw.get("merged", False))))
        if milestone or (prose and not _PING.fullmatch(prose)):
            substantive.append((prose, milestone))
    return (hashlib.sha256(repr(substantive).encode()).hexdigest(), bool(substantive))


def _review_pool(ranked: list[dict], selected: list[dict], limit: int) -> list[dict]:
    """Give less active projects a second look in a crowded week or month.

    Only rebalance the review pool, never the published items. Keep the leading
    90%, confirmed milestones and measured results in their original positions.
    """
    target = min(4, limit // 15)
    if not target or len(selected) != limit or len(ranked) <= limit:
        return selected
    counts = Counter(r["software_project"] for r in selected)
    seen = {r["thread_key"] for r in selected}
    replacements = []
    removed = set()
    for row in ranked:
        project = row["software_project"]
        evidence = row["engineering"]
        if (project not in {"qemu", "kvm", "libvirt", "virtio"} or counts[project] >= target
                or row["thread_key"] in seen or row.get("previous") or evidence["tier"] < 2
                or not (evidence.get("operations") or evidence.get("paths"))):
            continue
        update = original_prose(row.get("revision_update") or "", 500)
        if len(update) < 140 and re.search(r"\b(?:ping|gentle reminder|any updates?)\b", update, re.I):
            continue
        for pos in range(limit - 1, limit - limit // 10 - 1, -1):
            old = selected[pos]
            old_ev = old["engineering"]
            if (pos in removed or counts[old["software_project"]] <= target
                    or old.get("milestone") or old.get("previous")
                    or old_ev.get("measured_effect") or old_ev["parts"].get("effect", 0) >= 6
                    or (old_ev.get("failure_record") or {}).get("status") in {"triggered", "reproducible"}):
                continue
            counts[old["software_project"]] -= 1
            counts[project] += 1
            seen.add(row["thread_key"])
            removed.add(pos)
            replacements.append(row)
            break
    return [r for i, r in enumerate(selected) if i not in removed] + replacements


def select(rows: list[dict], limit: int, history: dict, *, continuing_limit: int = 5,
           period: str = "daily") -> tuple[list, dict]:
    """Merge exact events *before* spending slots. Balance sources only within equal-value bands."""
    groups: dict[str, list] = defaultdict(list)
    exact = []
    counts = Counter()
    for original in rows:
        row = dict(original)
        source = {"project": row["project"], "url": row["url"]}
        row["sources"] = [source]
        exact.append(row)
    for copies in ownership.copy_groups(exact):
        owner, sources, proof = ownership.resolve(copies)
        row = ownership.canonical_copy(copies, owner)
        row.update(software_project=owner, sources=sources, target_proof=proof)
        if row.get("series_author") and (identity := series_key(owner, row["subject"], row["series_author"])):
            row["event_key"], row["revision"] = identity
        counts["crossposts"] += len(copies)-1
        groups[row.get("event_key") or row["thread_key"]].append(row)

    candidates = []
    events = []
    for key, rows_by_key in groups.items():
        revisions = [r.get("revision", 0) for r in rows_by_key]
        # An ambiguous resend (same revision but non-identical archive evidence)
        # has no unique successor. Keep all sources and reviews independent.
        if len(set(revisions)) != len(revisions) or not compatible_targets(rows_by_key):
            events.extend((r["thread_key"], [r]) for r in rows_by_key)
        else:
            events.append((key, rows_by_key))
    for key, versions in events:
        versions.sort(key=lambda r: (r.get("revision", 0), r["last_seen"], r["thread_key"]), reverse=True)
        counts["revisions"] += len(versions) - 1
        row = next((r for r in versions if not r.get("window_carryover")), None)
        if row is None:
            counts["unchanged"] += 1
            continue
        row["series_basis"] = target_basis(versions)
        row["related_versions"] = [{"version": r["revision"], "subject": r["subject"], "url": r["url"],
                                    "time": r["last_seen"], "sources": r["sources"],
                                    "target_proof": r.get("target_proof"), "reviews": (r.get("editorial_context") or {}).get("reviews", []),
                                    "update": original_prose(r.get("revision_update", ""), 240)}
                                    for r in versions if r is not row and not r.get("window_carryover")]
        if not row["engineering"]["tier"]:
            counts["out_of_scope"] += 1
            continue
        previous = history.get(key) or next((history[s["url"]] for r in versions for s in r["sources"]
                                              if s["url"] in history), None)
        if previous:
            if not row["has_update"] or row["update_id"] == previous.get("update_id"):
                counts["unchanged"] += 1
                continue
            row["previous"] = previous
        candidates.append(row)

    def band(r: dict) -> tuple:
        parts = r["engineering"]["parts"]
        a = r["engineering"]
        stage = {"已应用": 1, "已合并": 2, "已发布": 3, "生产部署": 4}.get(r.get("milestone"), 0)
        mature = stage if period != "daily" and a["tier"] >= 2 and (a.get("paths") or a.get("operations")) else 0
        effect = parts.get("effect", 0)
        if (period != "daily" and a["tier"] == 3 and r.get("source") == "ml" and r.get("url")
                and series_identity(r["subject"])
                and (a.get("implementation_evidence") or {}).get("url") == r["url"]):
            # A current, attributable implementation is also a material event in
            # a roll-up. This only affects ranking within its existing impact tier;
            # it does not establish application, deployment, or an observed fault.
            effect = max(effect, 6)
        return parts["impact"], effect, mature, parts["operation"], parts["architecture"]

    candidates.sort(key=lambda r: (band(r), r["salience_score"], r["last_seen"], r["thread_key"]), reverse=True)
    selected, by_source = [], Counter()
    updates = 0
    for _, batch in groupby(candidates, key=band):
        queues = defaultdict(deque)
        for row in batch:
            queues[row["software_project"]].append(row)
        while queues and len(selected) < limit:
            name = min(queues, key=lambda k: (by_source[k], -queues[k][0]["salience_score"], k))
            row = queues[name].popleft()
            if not queues[name]:
                del queues[name]
            if row.get("previous") and updates >= continuing_limit and row["engineering"]["tier"] < 3:
                counts["continuing_budget"] += 1
                continue
            updates += bool(row.get("previous"))
            by_source[name] += 1
            selected.append(row)
    if period in {"weekly", "monthly"}:
        selected = _review_pool(candidates, selected, limit)
    counts["budget"] = len(candidates) - len(selected) - counts["continuing_budget"]
    return selected, dict(threads=len(rows), events=len(events), candidates=len(selected), **counts)
