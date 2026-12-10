"""Software ownership is independent of the archive carrying a patch."""
from __future__ import annotations

import re
from virt_report.report_projects import project_of

_PATHS = {
    "qemu": re.compile(r"^(?:target/|hw/|accel/|qapi/|include/(?:qemu|hw)/|system/|migration/|block/|tests/qtest/)"),
    "kvm": re.compile(r"^(?:arch/[^/]+/(?:kvm|kernel)/|virt/kvm/|drivers/|kernel/|mm/|tools/testing/selftests/kvm/|include/(?:linux|uapi/linux)/)"),
    "libvirt": re.compile(r"^(?:src/(?:qemu|conf|remote|libvirt|hypervisor)|tests/qemuxml|include/libvirt/)"),
}


def target(subject: str, body: str) -> dict:
    paths = re.findall(r"(?m)^(?:diff --git a/|\+\+\+ b/|[ \t]+)([\w./-]+)(?= b/|\s*\||$)", body)
    projects = {key for key, rule in _PATHS.items() if any(rule.match(p) for p in paths)}
    if len(projects) == 1:
        key = projects.pop()
        return dict(project=key, basis="patch_path", value=next(p for p in paths if _PATHS[key].match(p)))
    if len(projects) > 1:
        return dict(project="unassigned", basis="multiple_targets", value=", ".join(sorted(projects)))
    for m in re.finditer(r"https?://(?:github\.com|gitlab\.com)/[\w.-]+/(qemu|linux|libvirt)/(?:tree|-/tree|commit|-/commit)/", body, re.I):
        return dict(project={"linux":"kvm"}.get(m[1].lower(), m[1].lower()), basis="source_tree", value=m[0])
    name = re.sub(r"^(?:\s*(?:Re:|\[[^\]]+\]))+\s*", "", subject, flags=re.I)
    for key, prefix in (("kvm", r"(?:KVM|(?:x86|arm64)/kvm\w*):"), ("qemu", r"(?:QEMU|(?:i386/sev|target/\w+|hw/[\w/-]+)):"), ("libvirt", r"(?:libvirt|qemuDomain\w+|qemuMigration\w+):")):
        if re.match(prefix, name, re.I):
            return dict(project=key, basis="subsystem", value=name.split(":",1)[0])
    return {}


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
