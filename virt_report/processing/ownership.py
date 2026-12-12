"""Software ownership is independent of the archive carrying a patch."""
from __future__ import annotations

import re
import hashlib
import json
from email.utils import parseaddr
from virt_report.report_projects import project_of
from .revisions import mid, patch_part


def _authored(body: str) -> str:
    lines = []
    changes = False
    for line in body.splitlines():
        if re.match(r"^(?:[- ]*(?:original|forwarded) message[- ]*|On .+ wrote:)", line.strip(), re.I) or line.rstrip() == "--":
            break
        if re.match(r"^changes in v\d+\s*:", line.strip(), re.I):
            changes = True
        if line.startswith("diff --git ") or line.strip() == "---":
            changes = False
        if not changes and not line.lstrip().startswith(">"):
            lines.append(line)
    return "\n".join(lines)

_PATHS = {
    "qemu": re.compile(r"^(?:target/|hw/|accel/|qapi/|include/(?:qemu|hw)/|system/|migration/|block/|tests/qtest/)"),
    "kvm": re.compile(r"^(?:arch/[^/]+/(?:kvm|kernel)/|virt/kvm/|drivers/|kernel/|mm/|tools/testing/selftests/kvm/|include/(?:linux|uapi/linux)/)"),
    "libvirt": re.compile(r"^(?:src/(?:qemu|conf|remote|libvirt|hypervisor)|tests/qemuxml|include/libvirt/)"),
}


def target(subject: str, body: str, *, channel: str = "") -> dict:
    body = _authored(body)
    paths = sorted(set(re.findall(r"(?m)^diff --git a/([\w./-]+) b/", body)
                       + re.findall(r"(?m)^\+\+\+ b/([\w./-]+)\s*$", body)
                       + re.findall(r"(?m)^[ \t]+([\w./-]+)[ \t]+\|[ \t]+\d+", body)))
    projects = {key for key, rule in _PATHS.items() if any(rule.match(p) for p in paths)}
    if len(projects) == 1:
        key = projects.pop()
        return dict(project=key, basis="patch_path", value=next(p for p in paths if _PATHS[key].match(p)), paths=paths)
    if len(projects) > 1:
        return dict(project="unassigned", basis="multiple_targets", value=", ".join(sorted(projects)), paths=paths)
    for m in re.finditer(r"https?://(?:github\.com|gitlab\.com)/[\w.-]+/(qemu|linux|libvirt)/(?:tree|-/tree|commit|-/commit)/", body, re.I):
        return dict(project={"linux":"kvm"}.get(m[1].lower(), m[1].lower()), basis="source_tree", value=m[0])
    name = re.sub(r"^(?:\s*(?:Re:|\[[^\]]+\]))+\s*", "", subject, flags=re.I)
    # Libvirt names its driver "qemu:". On a short archived excerpt the
    # driver prefix alone must not override the list, unlike a source path.
    if channel in {"libvir-list", "libvirt"} and re.match(r"qemu:", name, re.I):
        return {}
    for key, prefix in (("kvm", r"(?:KVM|(?:x86|arm64)/kvm\w*):"), ("qemu", r"(?:QEMU|(?:i386/sev|target/\w+|hw/[\w/-]+)):"), ("libvirt", r"(?:libvirt|qemuDomain\w+|qemuMigration\w+):")):
        if re.match(prefix, name, re.I):
            return dict(project=key, basis="subsystem", value=name.split(":",1)[0])
    return {}


def submission(head: dict, members: list[dict]) -> dict:
    """Ownership comes from submitted files in this revision, not replies or list names."""
    from .review_context import same_revision
    proofs = []
    for m in [head, *members]:
        title = m.get("subject") or ""
        if m is not head and (not patch_part(title) or re.match(r"\s*re:", title, re.I)
                              or not same_revision(head, m)):
            continue
        proof = target(title, m.get("body_text") or m.get("body_excerpt") or "",
                       channel=m.get("project") or head.get("project", ""))
        # A child can be prefixed "qemu:" in libvirt's QEMU driver. Its
        # subsystem name alone is not evidence for reassigning the cover.
        if proof and (m is head or proof["basis"] != "subsystem"):
            proofs.append((proof, m.get("url") or ""))
    if not proofs:
        return {}
    order = {"patch_path": 0, "multiple_targets": 0, "source_tree": 1, "subsystem": 2}
    best = min(order[p["basis"]] for p, _ in proofs)
    selected = [(p, u) for p, u in proofs if order[p["basis"]] == best]
    projects = {p["project"] for p, _ in selected}
    proof = dict(min((p for p, _ in selected), key=lambda p: p["value"]))
    if len(projects) > 1 or "unassigned" in projects:
        proof.update(project="unassigned", basis="multiple_targets")
    proof["paths"] = sorted({s for p, _ in selected for s in p.get("paths", [])})
    proof["sources"] = sorted({u for _, u in selected if u})
    proof["submission_id"] = mid(head.get("message_id") or head.get("native_id"))
    proof["parent_id"] = mid(head.get("in_reply_to"))
    return proof


def copy_key(subject: str, message_ids: list[str]) -> str:
    """An exact archival copy carries the same submission and complete reply set."""
    if not message_ids or not all(message_ids):
        return ""
    parts = [" ".join(subject.casefold().split()), sorted({i.strip().strip("<>") for i in message_ids})]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def copy_groups(rows: list[dict]) -> list[list[dict]]:
    """Archive mirrors may expose only a display name; never join two conflicting addresses."""
    by_id = {}
    for i, r in enumerate(rows):
        by_id.setdefault(r.get("crosspost_key") or ("single", i), []).append(r)
    groups = []
    for copies in by_id.values():
        addresses, names, bare = {}, {}, []
        for row in copies:
            raw = row.get("author") or row.get("series_author") or ""
            display, email = parseaddr(raw)
            if "@" in email:
                addresses.setdefault(email.casefold(), []).append(row)
                if display:
                    names.setdefault(display.strip().casefold(), set()).add(email.casefold())
            else:
                bare.append((raw.strip().casefold(), row))
        for name, row in bare:
            linked = names.get(name, set())
            key = next(iter(linked)) if len(linked) == 1 else ("display", name)
            addresses.setdefault(key, []).append(row)
        groups.extend(addresses.values())
    return groups


def canonical_copy(copies: list[dict], owner: str) -> dict:
    """Use the same primary archive permalink in candidates, writer cards and topic pages."""
    return min(copies, key=lambda r: (project_of(r.get("archive_channel") or r["project"])[0] != owner,
                                      r.get("url") or "", r.get("thread_key") or ""))


def resolve(rows: list[dict]) -> tuple[str, list[dict], dict]:
    sources = {(s["project"], s["url"]) for r in rows for s in
               (r.get("sources") or r.get("crossposts") or [{"project":r["project"], "url":r.get("url","")}])}
    proofs = sorted((r["target_proof"] for r in rows if r.get("target_proof")
                     and r["target_proof"].get("basis") not in {"channel", "ambiguous"}),
                    key=lambda p: (p["project"], p["basis"], p.get("value","")))
    proved = {p["project"] for p in proofs}
    channels = {project_of(p)[0] for p, _ in sources}
    possible = proved or channels
    key = next(iter(possible)) if len(possible) == 1 else "unassigned"
    proof = next((p for p in proofs if p["project"] == key), {"project":key, "basis":"channel" if len(channels)==1 else "ambiguous"})
    return key, [dict(project=p,url=u) for p,u in sorted(sources)], proof
