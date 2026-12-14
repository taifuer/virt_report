"""Stable report-item links shared by rendering and offline indexes."""
from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from urllib.parse import urlsplit, urlunsplit

from virt_report.report_projects import OVERVIEW_PROJECTS, in_project_order


def canonical_project(value: object) -> str:
    """Normalize collector IDs and display names without fuzzy matching."""
    key = str(value or "").strip().casefold()
    return {"qemu-devel": "qemu", "libvir-list": "libvirt", "vhost-user": "qemu",
            "virtio-dev": "virtio", "virtio-comment": "virtio"}.get(key, key)


def source_url(value: object) -> str:
    """Only allow public HTTP(S) links, never script or credential-bearing URLs."""
    value = str(value or "").strip()
    if not value or any(character.isspace() or ord(character) < 32 for character in value):
        return ""
    try:
        parts = urlsplit(value)
        if (parts.scheme.lower() not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None):
            return ""
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                           parts.path, parts.query, ""))
    except ValueError:
        return ""


def report_item_anchor(project: object, url: object) -> str:
    """Keep an item address unchanged when its title, rank or T-number changes."""
    project_key, trusted_url = canonical_project(project), source_url(url)
    if project_key not in {"qemu", "kvm", "libvirt", "virtio"} or not trusted_url:
        return ""
    identity = f"{project_key}\n{trusted_url}".encode("utf-8")
    return "item-" + hashlib.sha256(identity).hexdigest()[:20]


def report_item_href(period: str, period_key: str, project: object, url: object) -> str:
    """Build a root-relative-in-the-export href for a known report selection."""
    patterns = {"daily": r"\d{4}-\d{2}-\d{2}", "weekly": r"\d{4}-W\d{2}",
                "monthly": r"\d{4}-\d{2}"}
    if period not in patterns or not re.fullmatch(patterns[period], period_key):
        return ""
    anchor = report_item_anchor(project, url)
    base = f"{period}/{period_key}.html"
    return f"{base}#{anchor}" if anchor else base


def selected_item_source(item: dict, section: dict, evidence: dict) -> tuple[str, str]:
    """Prefer collector-backed evidence over model-supplied item fields."""
    source = evidence.get(item.get("ref"))
    if source is not None:
        return canonical_project(source.get("software_project") or source.get("project")), source_url(source.get("url"))
    return canonical_project(section.get("key") or section.get("name")), source_url(item.get("url"))


def visible_report_anchors(content: dict) -> set[str]:
    """Mirror historical display limits before emitting exact index backlinks.

    New reports are already limited at publication. Older stored reports can
    contain more entries than current rendering exposes; their extra search
    references must point to the report page, not a nonexistent fragment.
    """
    from virt_report.summarize.report import ITEM_LIMIT, LEGACY_ITEM_LIMIT, enrich_architectures

    sections = content.get("sections", [])
    limit = (ITEM_LIMIT if content.get("editorial_policy") else LEGACY_ITEM_LIMIT).get(content.get("period"))
    if limit and sum(len(section.get("items", [])) for section in sections) > limit:
        sections = enrich_architectures(deepcopy(content)).get("sections", [])
    evidence = {item.get("ref"): item for item in content.get("top_threads", [])
                if isinstance(item, dict) and item.get("ref")}
    return {anchor for section in sections for item in section.get("items", [])
            if (anchor := report_item_anchor(*selected_item_source(item, section, evidence)))}


def revision_sources(previous: dict, current: dict) -> list[dict]:
    """Keep a former permalink useful even when a revised issue drops that story."""
    evidence = {t.get("ref"): t for t in previous.get("top_threads", [])}
    old_visible = visible_report_anchors(previous)
    links = list(previous.get("revision_sources", []))
    for s in previous.get("sections", []):
        for i in s.get("items", []):
            project, url = selected_item_source(i, s, evidence)
            if report_item_anchor(project, url) in old_visible:
                links.append(dict(project=project, url=url, title=i.get("title") or url))
    active = visible_report_anchors(current)
    result = {}
    for link in links:
        url = source_url(link.get("url"))
        anchor = report_item_anchor(link.get("project"), url)
        if anchor and anchor not in active:
            result[anchor] = dict(anchor=anchor, title=link["title"], url=url, project=canonical_project(link["project"]))
    return list(result.values())


def edition_snapshot(content: dict) -> dict:
    """Immutable reader projection; keep unpublished candidate inputs out of public history."""
    items = []
    for sec in content.get("sections", []):
        for it in sec.get("items", []):
            items.append(dict(project=sec.get("name") or sec.get("key"), url=source_url(it.get("url")),
                              **{k: it.get(k) or "" for k in ("title","original_title","summary","impact","status","time","category_label")}))
    refs = {it.get("ref") for sec in content.get("sections", []) for it in sec.get("items", [])}
    for field in ("watchlist", "overview", "period_analysis"):
        for note in content.get(field, []):
            refs.update(re.findall(r"\bT\d{3,}\b", str(note)))
    sources = [{"ref": c["ref"], "title": c.get("subject", ""), "url": source_url(c.get("url"))}
               for c in content.get("top_threads", []) if c.get("ref") in refs and source_url(c.get("url"))]
    return dict(headline=content.get("headline") or "", items=items, sources=sources,
                stats=content.get("stats") or {}, model=content.get("model") or "",
                overview=content.get("overview") or [], watchlist=content.get("watchlist") or [],
                progress=content.get("period_analysis") or [])


def reference_parts(value: object, evidence: dict, selected: dict, labels: dict | None = None) -> list[dict]:
    """Tokenize references for autoescaped templates; never produce trusted HTML."""
    text = str(value or "")
    parts, position = [], 0
    for match in re.finditer(r"(?<![A-Za-z0-9_])(?:\[(T\d{3,})\]|(T\d{3,}))(?![A-Za-z0-9_])", text):
        source = evidence.get(match.group(1) or match.group(2))
        if not source or not source.get("subject") or not source_url(source.get("url")):
            continue
        if match.start() > position:
            parts.append({"text": text[position:match.start()]})
        anchor = report_item_anchor(source.get("software_project") or source.get("project"), source.get("url"))
        internal = bool(anchor and anchor in selected)
        ref = match.group(1) or match.group(2)
        parts.append({"text": (labels or {}).get(ref, source["subject"]),
                      "href": f"#{anchor}" if internal else source_url(source["url"]),
                      "external": not internal})
        position = match.end()
    if position < len(text):
        parts.append({"text": text[position:]})
    return parts


def _daily_notes(watchlist: list, sections: list, evidence: dict, selected: dict) -> None:
    """Attach earlier editions' attributable, additional details to the rendered copy."""
    from virt_report.summarize.evidence import consistency_error

    def compact(text):
        return "".join(re.findall(r"\w+", text.casefold()))

    def vocabulary(text):
        # Preserve identifiers, versions and measurements when comparing Chinese paraphrases.
        terms = set(re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[<>≤≥]=?|[%％]", text.casefold()))
        pairs = set(re.findall(r"(?=([\u3400-\u9fff]{2}))", text))
        return terms, pairs

    if not watchlist:
        return
    rows = [(canonical_project(section.get("key") or section.get("name")), item)
            for section in sections for item in section["items"]]
    anchor = None
    additions = {}
    for note in watchlist:
        if not isinstance(note, dict) or not isinstance(reason := note.get("reason"), str) or not reason.strip():
            continue
        ref, project = note.get("ref"), canonical_project(note.get("project", ""))
        topic = str(note.get("topic") or "").strip()
        matches = [item for key, item in rows if (not project or key == project) and
                   (item.get("ref") == ref if ref else
                    topic and project and topic in (item.get("title"), item.get("original_title")))]
        if len(matches) != 1:
            continue
        item, reason = matches[0], reason.strip()
        if anchor is None:
            anchor = item
        if (card := evidence.get(item.get("ref"))) and consistency_error({"summary": reason}, card):
            continue
        body = " ".join(str(item.get(k) or "") for k in ("title", "summary", "impact"))
        body += " " + " ".join(additions.get(id(item), []))
        known_terms, known_pairs = vocabulary(body)
        for clause in re.findall(r"[^。；;，,]+[。；;，,]?", reason):
            # An archive always retains the complete observation. Borrow only
            # a concrete new identity/result, never a loosely related paraphrase.
            terms, pairs = vocabulary(clause)
            if (compact(clause) not in compact(body) and
                    (terms - known_terms or (len(pairs) >= 5 and
                     len(pairs & known_pairs) < len(pairs) / 4 and
                     re.search(r"验证|测试|等待|待定|未定|待确认", clause)))):
                additions.setdefault(id(item), []).append(clause.rstrip("，,；;。") + "。")
    if rows:
        (anchor if anchor is not None else rows[0][1])["old_watch_anchor"] = True
    for _key, item in rows:
        if notes := additions.get(id(item)):
            item["daily_note_parts"] = reference_parts(" ".join(notes), evidence, selected)


def _daily_rows(content: dict, sections: list[dict], evidence: dict) -> list[dict]:
    """Give each project a reading even for editions without model summaries."""
    stored = {str(o.get("project", "")).casefold(): o for o in content.get("overview", [])
              if isinstance(o, dict) and isinstance(o.get("summary"), str)}
    rows = []
    for key, name, _ in OVERVIEW_PROJECTS:
        items = [i for section in sections if section.get("key") == key for i in section["items"]]
        row = stored.get(key, {})
        text = row.get("summary", "").strip()
        refs = row.get("refs") or []
        if (row.get("summary_source") == "items" or text.rstrip("。") in
                {"本期未观察到显著动态", "本期暂无显著动态", "本期未收录该项目的议题"}
                or re.search(r"关闭(?:状态)?(?:不代表|不自动等于)", text)
                or (content.get("editorial_policy") and not refs)
                or not isinstance(refs, list)
                or not all(isinstance(r, str) and r in evidence and canonical_project(
                    evidence[r].get("software_project") or evidence[r].get("project")) == key for r in refs)):
            text = ""
        if not text and items:
            # Use complete, published sentences only. Never expose candidate
            # excerpts or strip conditions off a technical claim.
            lines = []
            for item in items[:2]:
                summary = (item.get("summary") or "").strip()
                line = summary if 0 < len(summary) <= 80 else item.get("title") or ""
                if line and line not in lines:
                    lines.append(line if line.endswith(("。", "？", "！")) else line + "。")
            text = "".join(lines)
        rows.append(dict(project=name, key=key, count=len(items), summary=text))
    return rows


def prepare_report_links(content: dict) -> dict:
    """Decorate report data without mutating stored historical AI text."""
    prepared = dict(content)
    evidence = {item.get("ref"): item for item in content.get("top_threads", [])
                if isinstance(item, dict) and item.get("ref")}
    # Older published reports can carry sanitized analysis evidence without the
    # original candidate list. Retain their source links, but never use this
    # fallback to override a collector-backed candidate list.
    if "top_threads" not in content:
        for analysis in content.get("period_analysis", []):
            for item in analysis.get("evidence", []):
                if item.get("ref") and source_url(item.get("url")):
                    evidence.setdefault(item["ref"], dict(item, subject=item.get("title", "")))
    selected = {}
    sections = []
    for section in content.get("sections", []):
        entries = []
        for item in section.get("items", []):
            project, url = selected_item_source(item, section, evidence)
            anchor = report_item_anchor(project, url)
            entry = dict(item, url=url, anchor=anchor if anchor not in selected else "",
                         latest_version_url=source_url(item.get("latest_version_url")))
            if content.get("editorial_policy"):
                card = evidence.get(item.get("ref"), {})
                entry["revision_links"] = [
                    {"version": r["version"], "url": href}
                    for r in card.get("related_versions", [])
                    if isinstance(r.get("version"), int) and (href := source_url(r.get("url")))
                ]
            if anchor:
                selected.setdefault(anchor, entry)
            entries.append(entry)
        sections.append(dict(section, items=entries))
    # Direct renders and old exports may bypass generation-time normalization.
    # TOC, filters and body share this sequence; editorial leads keep their own rank.
    prepared["sections"] = in_project_order(sections, "key")
    prepared["selected_count"] = sum(len(section["items"]) for section in sections)
    prepared["other_count"] = sum((item.get("category") or "other") == "other"
                                  for section in sections for item in section["items"])
    # Lead references still drive archive previews, not a duplicate reading list.
    prepared.pop("highlights", None)
    for field, text_fields in (("overview", ("summary",)), ("watchlist", ("reason",)),
                               ("period_analysis", ("progress", "unresolved"))):
        values = []
        daily = content.get("period") == "daily"
        entries = content.get(field, [])
        if daily and field == "overview":
            entries = _daily_rows(content, prepared["sections"], evidence)
        elif daily:
            if field == "watchlist":
                _daily_notes(content.get("watchlist", []), prepared["sections"], evidence, selected)
                prepared["archived_observations"] = [w for w in content.get("watchlist", []) if isinstance(w,dict) and w.get("reason")]
                prepared["archived_overview"] = [o for o in content.get("overview", []) if isinstance(o,dict)
                                                 and o.get("summary") and o["summary"].rstrip("。") != "本期未观察到显著动态"
                                                 and not any(o["summary"] == r["summary"] for r in prepared["overview"])]
            prepared[field] = []
            continue
        for item in entries:
            if (not daily and field == "overview" and content.get("editorial_policy") and not content.get("fallback")
                    and content.get("generation_status") != "no_activity"
                    and prepared["selected_count"] == 1):
                continue
            entry = dict(item)
            for text_field in text_fields:
                refs = item.get("refs") or [e.get("ref") for e in item.get("evidence", [])]
                labels = {ref: f"〔{n}〕" for n, ref in enumerate(dict.fromkeys(refs),1)} if field=="period_analysis" else None
                entry[text_field + "_parts"] = reference_parts(item.get(text_field), evidence, selected, labels)
            if field == "period_analysis":
                refs = item.get("refs") or [value.get("ref") for value in item.get("evidence", [])]
                entry["evidence"] = []
                for ref in dict.fromkeys(refs):
                    source = evidence.get(ref)
                    if not source or not source.get("subject") or not source_url(source.get("url")):
                        continue
                    owner = source.get("software_project") or source.get("project")
                    anchor = report_item_anchor(owner, source["url"])
                    internal = bool(anchor and anchor in selected)
                    entry["evidence"].append({"title": source["subject"], "label": labels[ref],
                                              "project": {"qemu": "QEMU", "kvm": "KVM", "libvirt": "Libvirt"}.get(
                                                  canonical_project(owner), owner),
                                              "url": f"#{anchor}" if internal else source_url(source["url"]),
                                              "external": not internal})
            values.append(entry)
        prepared[field] = values
    return prepared
