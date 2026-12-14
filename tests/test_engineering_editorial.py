"""Acceptance cases from the December editorial audit, plus counterexamples."""
import json
from pathlib import Path

import pytest

from virt_report.processing import architecture, engineering, events, rank
from virt_report.summarize import report


def test_review_pool_preserves_ranked_leads_and_protected_evidence():
    def candidate(i, project, tier=3, update=""):
        return dict(thread_key=str(i), software_project=project, revision_update=update,
                    engineering=dict(tier=tier, paths=["迁移"], parts={"effect": 2}))

    selected = [candidate(i, "kvm") for i in range(30)]
    selected[-1]["milestone"] = "已合并"
    selected[-2]["engineering"]["failure_record"] = {"status": "triggered"}
    extra = [candidate(30, "libvirt", update="A gentle ping."), candidate(31, "virtio", tier=1),
             candidate(32, "libvirt", tier=2), candidate(33, "virtio", tier=2)]
    ranked = selected + extra
    assert events._review_pool(ranked, selected, 30) == selected[:27] + selected[-2:] + [extra[2]]
    assert events._review_pool(ranked[:-2], selected, 30) == selected
    assert events._review_pool(ranked, selected, 31) == selected


@pytest.mark.parametrize("label", ["consider", "deprioritize"])
def test_december_archive_ranks_real_server_paths_above_peripheral_activity(label):
    annotated = json.loads((Path(__file__).parent / "fixtures/editorial_dec08.json").read_text())
    for title in annotated[label]:
        tier = rank.evaluate({"subject": title}, [])["tier"]
        assert (tier >= 2 if label == "consider" else tier == 0), title


def row(key, title, project="qemu-devel", *, messages=1, author="A <a@example.org>"):
    item = dict(thread_key=key, url="https://example.org/" + key, subject=title, project=project,
                message_count=messages, last_seen="2026-12-08", has_update=True, update_id=key)
    ev = events.series_key(project, title, author)
    if ev:
        item["event_key"], item["revision"] = ev
    item["engineering"] = rank.evaluate(item, [])
    item["salience_score"] = item["engineering"]["score"]
    return item


@pytest.mark.parametrize("title,path", [
    ("[PATCH net 0/2] vhost_net: do not spin on TX errors that a retry cannot fix", "网络"),
    ("[PATCH] KVM: SEV: Clear per-CPU ASID->VMCB tracking on vCPU free and VM migration", "CPU"),
    ("[PATCH 0/3] block: fix FUA flush ordering with write_gen", "磁盘"),
    ("[PATCH] KVM: arm64: Fix stale and duplicate guest S2 tracking entries", "内存"),
    ("[PATCH] KVM: x86: Don't lose ExtINT latched while LVT0 is masked", "中断"),
    ("[PATCH] VFIO: prevent IOVA reuse during vGPU migration rollback", "GPU"),
    ("[PATCH] KVM: Fix memslot rollback when the guest changes its address space", "内存"),
    ("[PATCH v2] KVM: Account dirty ring backing pages to the active memcg", "内存"),
    ("virtio: live migration from 11.0.4+ to 11.1.x fails with a vring size error", "直通与设备"),
])
def test_server_path_consequences_outrank_busy_peripheral(title, path):
    relevant = row("real", title)
    board = row("noise", "[PATCH qemu v3 0/7] hw/arm: Add STM32L496G-DISCO QuadSPI support", messages=400)
    assert relevant["engineering"]["tier"] == 3
    assert path in relevant["engineering"]["paths"]
    assert events.select([board, relevant], 1, {})[0][0]["thread_key"] == "real"


def test_architecture_only_breaks_comparable_impact_and_shared_io_still_wins():
    rows = [row(arch, f"[RFC] KVM: {arch}: support guest IRQ routing", messages=n)
            for arch, n in [("riscv", 90), ("arm64", 20), ("x86", 1)]]
    rows.append(row("net", "[PATCH] vhost-net: fix TX stall", project="kvm"))
    assert [r["thread_key"] for r in events.select(rows, 4, {})[0]] == ["net", "x86", "arm64", "riscv"]
    assert architecture.detect_architectures(["KVM: PPC: fix memslot rollback in H_SVM_INIT_START"]) == ["PowerPC"]
    assert engineering.assess("[PATCH] x86: fix a typo in VMX comments")["tier"] == 0
    assert engineering.assess("[PATCH] tests/tcg: fix QEMU build regression on x86",
                              "This blocks the QEMU build")["tier"] == 3


def test_prebudget_merge_preserves_revision_source_and_does_not_merge_backports_or_authors():
    title = "net: Don't assert when net_socket_send() hits\n EWOULDBLOCK"
    rows = [row("one", "[PATCH for-11.2] " + title), row("two", "[PATCH for-11.2 v2 0/2] " + title),
            row("three", "[PATCH for-11.2 v3 0/3] " + title),
            row("another", "[PATCH for-11.2] " + title, author="B <b@example.org>"),
            row("stable", "[PATCH 6.18.y v2] " + title),
            row("sub", "[PATCH for-11.2 v3 1/3] " + title)]
    rows[0]["crosspost_key"] = "same-complete-set"
    rows[0]["revision_update"] = "Original proposal\n> a quote"
    mirror = dict(rows[0], url="https://second.example/one", project="kvm", thread_key="mirror")
    selected, funnel = events.select([*rows, mirror], 8, {})
    assert funnel["crossposts"] == 1 and funnel["revisions"] == 2
    assert [r["thread_key"] for r in selected if r["related_versions"]] == ["three"]
    old = next(r for r in selected if r["thread_key"] == "three")["related_versions"]
    assert [r["version"] for r in old] == [2, 1] and old[-1]["update"] == "Original proposal"
    assert len(old[-1]["sources"]) == 2
    assert {r["thread_key"] for r in selected} == {"three", "another", "stable", "sub"}


def test_same_revision_with_distinct_reply_evidence_is_not_folded():
    a, b = (row(k, "[PATCH v2] vfio: fix migration file leak") for k in ("a", "b"))
    a["crosspost_key"], b["crosspost_key"] = "root-A", "root-B"
    selected, counts = events.select([a, b], 3, {})
    assert len(selected) == 2 and counts["events"] == 2
    assert not any(r["related_versions"] for r in selected)


def test_new_critical_event_uses_slot_even_if_a_lower_volume_source_is_unrepresented():
    a, b = row("a", "vhost-net: fix TX stall"), row("b", "virtio-blk: fix data loss")
    weak = row("c", "[RFC] libvirt: support a different XML name", "libvir-list", messages=30)
    assert {r["thread_key"] for r in events.select([weak, b, a], 2, {})[0]} == {"a", "b"}
    items = [{"ref": "T00" + str(i), "engineering": {"tier": 2}} for i in range(1, 4)]
    sections = report._limit_sections([{"items": items[:2]}, {"items": items[2:]}], 2)
    assert sections[0]["items"] == items[:2] and not sections[1]["items"]


def test_only_authored_increment_counts_and_critical_updates_survive_normal_update_budget():
    def mark(body):
        return events.progress_marker([{"source": "ml", "body_text": body}])
    assert not mark("Ping!\n> Reviewed-by: old reviewer")[1]
    assert mark("Reviewed-by: current reviewer")[1]
    assert mark("Retested the queue with two vCPUs.")[1]
    unchanged, urgent = row("old", "vhost-net: fix TX stall"), row("new", "virtio-blk: fix data loss")
    history = {unchanged["url"]: {"update_id": "old"}, urgent["url"]: {"update_id": "older"}}
    selected, counts = events.select([unchanged, urgent], 3, history, continuing_limit=0)
    assert counts["unchanged"] == 1 and selected[0]["thread_key"] == "new"


def test_monthly_highlights_proven_capability_transitions_not_every_merge_or_version_bump():
    facility = row("cap", "[PATCH] virtio-net: support queue resizing")
    simple = row("clean", "[PATCH] docs/qemu: fix a typo")
    facility["milestone"] = simple["milestone"] = "已合并"
    severe = row("fault", "vhost-net: fix TX stall")
    assert events.select([simple, severe, facility], 1, {}, period="daily")[0][0]["thread_key"] == "fault"
    assert events.select([simple, severe, facility], 1, {}, period="monthly")[0][0]["thread_key"] == "fault"
    del facility["milestone"]
    assert events.select([simple, severe, facility], 1, {}, period="monthly")[0][0]["thread_key"] == "fault"
