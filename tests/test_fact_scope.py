"""9306b18 review: exercise facts at their consumer, not just the identifying regex."""
import json
from datetime import datetime, timezone

import pytest

from virt_report import db, industry_watch as watch, search
from virt_report.config import Config
from virt_report.processing import category, engineering, events, ownership, topics
from virt_report.processing.threads import rebuild_threads
from virt_report.report_links import prepare_report_links, report_item_anchor
from virt_report.summarize import evidence, prompts, report


def put(conn, mid, subject, body, *, who="owner", channel="qemu-devel", parent=None, minute=0):
    at = f"2026-12-08T02:{minute:02d}:00Z"
    db.upsert_item(conn, dict(source="ml", project=channel, native_id=mid, message_id=mid,
        subject=subject, author=who+"@example.org", kind="discussion" if subject.startswith("Re:") else "patch",
        in_reply_to=parent, created_at=at, updated_at=at, body_text=body, body_excerpt=body[:300],
        url=f"https://example.org/{channel}/{mid}", raw_json={}))


def cards(conn, limit=50):
    rebuild_threads(conn)
    rows, _, _, cutoff = report.candidate_pool(conn, Config(), "daily", "2026-12-08", budget=limit)
    return report._build_threads_data(conn, rows, end_iso=cutoff)


@pytest.mark.parametrize("text,scope,status,high", [
    ("The host does not crash.", "negated", "negated", False),
    ("The guest does not hang.", "negated", "negated", False),
    ("This is not a regression.", "negated", "negated", False),
    ("The driver never loses the page.", "negated", "negated", False),
    ("The issue is no longer reproducible.", "negated", "negated", False),
    ("The host no longer crashes.", "negated", "negated", False),
    ("We cannot reproduce the crash.", "negated", "negated", False),
    ("This is not a crash.", "negated", "negated", False),
    ("The crash can be reproduced on x86.", "stated", "reproducible", True),
    ("If the crash can be reproduced on x86, collect the trace.", "conditional", "possible", False),
    ("Can the crash be reproduced on x86?", "conditional", "possible", False),
    ("The VMM cannot stall a query indefinitely.", "negated", "negated", False),
    ("Hot-plugging a VFIO device with a second backend attached aborts QEMU.", "stated", "observed", True),
    ("The guest can hang whenever the queue is reset.", "stated", "triggered", True),
    ("The host does not crash but the guest hangs on shutdown.", "stated", "observed", True),
    ("The guest might hang if the queue were reset.", "conditional", "possible", False),
])
def test_predicate_reaches_budget_and_writer(text, scope, status, high):
    result = engineering.assess("[PATCH] virtio-blk: update queue state", text)
    pool = [dict(ref="T001", subject="virtio-blk", category="feature", engineering=result)]
    pool += [dict(ref=f"T{i:03d}") for i in range(2, 14)]
    assert result["failure_scope"] == scope and result["failure_record"]["status"] == status
    assert result["direct_effect"] is high
    assert (result["tier"] == 3) == (high or status == "possible")
    assert bool(engineering.priority_review(pool, "daily")) is high


def test_discussion_survives_selection_excerpts_and_publication(tmp_path):
    conn = db.connect(tmp_path/"discussion.db")
    for i, where in enumerate(("opening", "review", "update", "addressed", "quoted")):
        title = f"[PATCH] virtio-blk: add queue mode {i}"
        body = "The guest hangs whenever the queue is reset."
        put(conn, where, title, body if where == "opening" else "Add a queue mode.")
        if where in {"review", "addressed"}:
            put(conn, where+"r", "Re: "+title, "I reproduced data corruption on the guest disk.",
                parent=where, who="reviewer", minute=1)
            if where == "addressed":
                put(conn, where+"a", "Re: "+title, "I fixed the data corruption in this patch.",
                    parent=where+"r", minute=2)
            put(conn, where+"p", "Re: "+title, "Ping!", parent=where, minute=3)
        if where == "update":
            put(conn, where+"u", "Re: "+title, "The guest crashes on queue reset.", parent=where, minute=1)
        if where == "quoted":
            put(conn, where+"q", "Re: "+title, "> "+body+"\n-- \n"+body, parent=where, minute=1)
    for i in range(15):
        put(conn, "fill"+str(i), f"[PATCH] virtio-net: add optional queue field {i}", "Adds a field.")
    pool = cards(conn)
    assert len(pool) > report.ITEM_LIMIT["daily"]
    protected = engineering.priority_review(pool, "daily")
    actual = {c["url"].split("/")[-1]: c for c in pool}
    assert {c["url"].split("/")[-1] for c in pool if c["ref"] in protected} == {"opening","review","update"}
    for name in ("opening","review","update","addressed"):
        c = actual[name]
        assert c["category"] == "feature"
        prepared, = prompts.evidence_cards("daily", [c])
        assert prepared["FAULT"]["url"].startswith(c["url"]) and prepared["FAULT"]["statement"]
    c = actual["addressed"]
    assert c["engineering"]["failure_record"]["response"]["url"].endswith("/addresseda")
    assert evidence.consistency_error({"summary":"该问题仍然存在。"}, c) == "addressed_review_presented_as_open"
    assert not evidence.consistency_error({"summary":"作者报告已修正评审发现的数据损坏。"}, c)


@pytest.mark.parametrize("cover,reply_target,action,label", [
    (False, 1, "Applied, thanks.", "部分已应用"), (False, 2, "Applied, thanks.", "部分已应用"),
    (True, 0, "Applied, thanks.", "已应用"), (True, 2, "Applied, thanks.", "部分已应用"),
    (False, 1, "Applied the entire series.", "已应用"),
    (False, 1, "Applied, thanks. This has been reverted.", "子补丁已撤销"),
    (False, 1, "Applied, thanks. Only in my local test tree.", "本地测试树"),
])
def test_member_is_not_the_series_at_publication(tmp_path, cover, reply_target, action, label):
    conn = db.connect(tmp_path/"parts.db")
    subject = lambda i: f"[PATCH v2 {i}/2] virtio-net: migrate queue {i}"
    first = 0 if cover else 1
    for n in range(first, 3):
        put(conn, str(n), subject(n), "Restore the queue state during live migration.",
            parent=str(first) if n != first else None, minute=n)
    put(conn, "ack", "Re: "+subject(reply_target), action, who="maint", parent=str(reply_target), minute=4)
    put(conn, "roll", "Re: "+subject(2), "We deployed this fix to our production hosts today.",
        parent="2", who="operator", minute=5)
    c, = cards(conn)
    writer, = prompts.evidence_cards("daily",[c])
    assert writer["confirmed_status"] == label and writer["APPLICATION"]["url"].endswith("/ack")
    assert writer["PARTIAL_ROLLOUT"]["target_scope"] == "partial" and "ROLLOUT" not in writer
    assert evidence.consistency_error({"status":"生产部署"}, c)
    assert bool(evidence.consistency_error({"status":"已应用"}, c)) == (label != "已应用")


def diff(path):
    return f"diff --git a/{path} b/{path}\n+++ b/{path}"


@pytest.mark.parametrize("path,extra,expected", [
    ("hw/virtio/virtio-net.c","hw/net/virtio-net.c","qemu"),
    ("virt/kvm/kvm_main.c","arch/x86/kvm/x86.c","kvm"),
    ("hw/virtio/virtio-net.c","arch/x86/kvm/x86.c","unassigned"),
])
def test_child_paths_and_exact_copies_from_archive_to_topic(tmp_path, path, extra, expected):
    conn=db.connect(tmp_path/"targets.db")
    title="[PATCH v2 0/2] live migration: extend queue state"
    for channel in ("qemu-devel","kvm"):
        put(conn,"head",title,"Stable device state.",channel=channel)
        for n,p in enumerate((path,extra),1):
            put(conn,str(n),f"[PATCH v2 {n}/2] extend queue {n}",diff(p),channel=channel,parent="head",minute=n)
        put(conn,"rev","Re: "+title,"> "+diff("drivers/vfio/pci.c").replace("\n","\n> "),channel=channel,parent="head",who="reviewer",minute=3)
    pool=cards(conn)
    c,=pool
    assert c["software_project"]==expected and len(c["crossposts"])==2
    assert set(c["target_proof"]["paths"])=={path,extra}
    other=c["crossposts"][-1]["url"]
    topics.sync_topic_index(conn)
    mention=dict(url=other,period="weekly",period_key="2026-W50",href="weekly/2026-W50.html#item-test",
                 summary="该补丁为迁移期间的队列状态增加一个字段。")
    result,=topics._load_topic_items(conn,"migration","热迁移",{other:[mention]},datetime.now(timezone.utc))
    assert result["url"] == c["url"]
    assert {s["url"] for s in result["sources"]}=={s["url"] for s in c["crossposts"]}
    assert result["project"]=={"unassigned":"待归属","qemu":"QEMU","kvm":"KVM"}[expected]
    assert result["report_refs"][0]["href"]==mention["href"]
    put(conn,"unique","Re: "+title,"Different review on one list.",channel="kvm",who="reviewer",parent="head",minute=6)
    assert len(cards(conn))==2
    topics.sync_topic_index(conn)
    assert len(topics._load_topic_items(conn,"migration","热迁移",{},datetime.now(timezone.utc)))==2


def test_paths_bound_selection_topic_and_latest_revision_enrichment(tmp_path):
    conn=db.connect(tmp_path/"paths.db")
    for n,device in enumerate(("net","blk"),1):
        put(conn,str(n),f"[PATCH v{n}] live migration: preserve queue state",
            diff(f"hw/virtio/virtio-{device}.c"), minute=n)
    c=cards(conn)
    assert len(c)==2 and all(x["latest_known_version"]==x["series_version"] for x in c)
    topics.sync_topic_index(conn)
    items=topics._load_topic_items(conn,"migration","热迁移",{},datetime.now(timezone.utc))
    assert len(items)==2 and not any(i["earlier_revisions"] for i in items)
    clone = {"crosspost_key":ownership.copy_key("A",["id"])}
    assert len(ownership.copy_groups([dict(clone,author="Ada <b@e>"),dict(clone,author="Ada <c@e>")]))==2
    assert len(ownership.copy_groups([dict(clone,author="Ada"),dict(clone,author="Ada <c@e>")]))==1
    assert not ownership.copy_key("A",["id",""])
    assert not events.compatible_targets([dict(target_proof={"paths":["hw/net/a.c"]}),dict(target_proof={"paths":["hw/block/a.c"]})])


@pytest.mark.parametrize("body,expected", [
    ("Restore the dirty page mappings during live migration.",True),
    ("The guest hangs on the queue during live migration.",True),
    ("Topics: migration hotplug performance.",False),
    ("> Restore the dirty page mappings during live migration.",False),
    ("Status update.\n-- \nRestore the dirty page mappings during live migration.",False),
    ("Consider possible support for changing queue mappings during live migration.",False),
    ("Changes in v1:\nRestore the dirty page mappings during live migration.",False),
])
def test_prose_needs_an_authored_operation_and_consequence(body,expected):
    assert ("migration" in topics.classify_item(dict(title="Stable patch round-up",body_excerpt=body))) is expected


@pytest.mark.parametrize("period,key", [("weekly","2026-W50"),("monthly","2026-12")])
def test_virtio_permalink_reaches_report_topics_search_and_period_analysis(tmp_path,period,key):
    from virt_report.render.render import render_report_html
    url="https://example.org/virtio/queue"
    card=dict(ref="T001",project="virtio-dev",software_project="virtio",subject="virtio-blk: flush ordering",url=url)
    item=dict(ref="T001",title="块设备写入顺序",summary="设备确认写入后的完成顺序。",url=url)
    doc=dict(period=period,period_key=key,label="报告",sections=[dict(key="virtio",name="Virtio",items=[item])],
             stats={},top_threads=[card],period_analysis=[dict(topic="写入",progress="见 T001",refs=["T001"])])
    anchor=report_item_anchor("virtio",url)
    p=prepare_report_links(doc)
    assert anchor and p["period_analysis"][0]["evidence"][0]["url"]=="#"+anchor
    assert 'id="'+anchor+'"' in render_report_html(Config(),doc)
    conn=db.connect(tmp_path/"v.db")
    db.save_report(conn,period,key,doc,"Asia/Shanghai")
    assert topics._report_mentions(conn)[url][0]["href"].endswith("#"+anchor)
    search.refresh_index(conn)
    result=search.search(conn,"块设备写入顺序")
    assert result["items"][0]["report_refs"][0]["href"].endswith("#"+anchor)


def test_changelog_research_to_writer_and_legacy_history(monkeypatch):
    from virt_report import industry_discovery as web
    url="https://cloud.tencent.com/document/product/213/9999"
    def event(title,date):
        return dict(id=title, title="CVM · "+title, event_locator=title, date=date, source_date=date,
                    date_basis="发布日期",url=url, publisher="腾讯云", evidence="原文节选",
                    excerpt="腾讯云 CVM 热迁移支持跨宿主机保留虚拟网卡队列状态。在源端暂停队列后，目标虚机恢复队列中的请求，延续设备的完成通知与中断状态。")
    a,b,d=event("队列交接","2026-11-18"),event("磁盘状态迁移","2026-11-25"),event("中断状态迁移","2026-11-25")
    b.update(excerpt=b["excerpt"].replace("虚拟网卡","虚拟磁盘"))
    history=[dict(week="2026-W47",sources=[dict(url=url)],points=[dict(date=a["date"],title=a["title"],
        event="a",source_events=[watch.publication_identity(a)],refs=[dict(url=url)])])]
    rows=[a,b,d]
    monkeypatch.setattr(web,"discover",lambda *args: ([],rows))
    material=watch.research("2026-W48",history,web.WebTools(None),sources=[])
    candidates={c["id"]:c for c in material["candidates"]}
    assert all(c["previously_cited_page"] for c in candidates.values())
    assert candidates[a["id"]]["previously_published_event"]
    assert not any(candidates[i["id"]]["previously_published_event"] for i in (b,d))
    usable,_=watch.writer_candidates(Config(),material,"")
    assert set(usable)=={b["id"],d["id"]}
    for x in (b,d):
        assert watch.citation(x)["locator"]==x["event_locator"]
    del history[0]["points"][0]["source_events"]
    assert [c["previously_published_event"] for c in watch.research("2026-W48",history,web.WebTools(None),sources=[])["candidates"]] == [True,False,False]
    assert json.loads(watch.publication_identity(b))==[url,b["date"],b["event_locator"]]


def test_classification_keeps_generic_proposals_out_of_capabilities():
    assert category.classify_change("rfc","[RFC] discuss guest CPU models", passages=("Comments welcome.",))=="other"
    assert category.classify_change("patch","[PATCH] pcie: block DMA access", passages=("Devices can corrupt PCI configuration. To fix, restrict the mapping.",))=="bug"


@pytest.mark.parametrize("subject,opening,expected", [
    ("fixed PCI BAR placement", "This patch series introduces a mechanism to specify addresses.", "feature"),
    ("fixed size ring", "Switch to fixed length descriptors.", "other"),
    ("report completion event", "This series wires up completed job statistics.", "feature"),
    ("start services", "Consequently, the daemons skip autostarting VMs.", "bug"),
    ("log full range", "Only the first segment is logged.", "bug"),
    ("change logging", "If only the first page is logged, check the input.", "other"),
    ("walk tables", "This cannot trigger a NULL table dereference.", "other"),
    ("walk tables", "A pending request can trigger a NULL table dereference.", "bug"),
])
def test_submitter_evidence_controls_category(subject, opening, expected):
    assert category.classify_change("patch", subject, passages=(opening,)) == expected


def test_editorial_opening_is_not_excerpted_twice(tmp_path):
    with db.connect(tmp_path / "bounded.db") as conn:
        opening = ("A used-ring write spans two mappings. " * 7 +
                   "Only the first segment is logged. " + "Context. " * 44 +
                   "This requires two segments.")
        put(conn, "first", "[PATCH] vhost: log all segments of used-ring writes", opening)
        rebuild_threads(conn)
        rows, _, _, end = report.candidate_pool(conn, Config(), "daily", "2026-12-08")
        prepared, = report._build_threads_data(conn, rows, report.EXCERPT_LEN["daily"], end_iso=end)
        assert prepared["category"] == "bug"
        assert "Only the first segment is logged" in prompts.build_prompt("daily", "2026-12-08", [prepared])


@pytest.mark.parametrize("body,owner", [
    ("Migration fails when the guest CPU model changes.", "libvirt"),
    ("diff --git a/target/i386/cpu.c b/target/i386/cpu.c", "qemu"),
    ("diff --git a/src/qemu/qemu_process.c b/src/qemu/qemu_process.c", "libvirt"),
])
def test_libvirt_driver_prefix_is_not_a_source_tree(tmp_path, body, owner):
    with db.connect(tmp_path / "driver.db") as conn:
        put(conn, "driver", "[PATCH] qemu: fix CPU model on incoming migration", body, channel="libvir-list")
        card, = cards(conn)
        assert card["software_project"] == owner
        assert prompts.evidence_cards("daily", [card])[0]["project"] == owner


@pytest.mark.parametrize("period", ["weekly", "monthly"])
def test_cycle_disposition_keeps_storage_corruption_visible(period):
    def candidate(ref, origin, status):
        return dict(ref=ref, url=ref, engineering=dict(
            direct_effect=True, kind="correctness", operations=["迁移"],
            failure_record=dict(origin=origin, status=status, statement="disk data corruption")))

    pool = [candidate(f"T{i:03}", "review", "observed") for i in range(20)]
    pool.extend([candidate("T020", "title", "possible"), candidate("T021", "title", "observed")])
    protected = engineering.priority_review(pool, period)
    assert protected == ["T021"]
    draft = {"sections": [{"items": [{"ref": "T004"}]}]}
    assert report._priority_disposition(draft, protected, 1)[1] == "unaccounted_priority_refs: T021"


def test_public_prose_uses_components_instead_of_internal_refs():
    source = {"ref": "T001", "subject": "Report", "source": "ml", "project": "kvm",
              "time": "2026-12-08", "kind": "discussion", "url": "https://example.org/issue"}
    draft = {"sections": [{"items": [{"ref": "T001", "title": "CPU", "summary": "讨论中。"}]}],
             "period_analysis": [{"progress": "T001 提到启动回归。", "refs": ["T001"]}]}
    assert "内部引用" in report._validated_response(draft, [source])[1]
    draft["period_analysis"][0]["progress"] = "NVIDIA T1000 设备问题。"
    assert report._validated_response(draft, [source])[1] == ""


def test_feature_guard_does_not_displace_actual_feature_regression():
    cards = [dict(ref=f"T{i:03d}", category="feature") for i in range(13)]
    for card, text in zip(cards, ["QEMU aborts on any validation failure.",
                                  "QEMU aborts when the device queue is reset."]):
        card["engineering"] = engineering.assess("virtio-blk: add queue mode", text)
    assert engineering.priority_review(cards, "daily") == ["T001"]


def test_monthly_comparison_keeps_experiment_scope_and_original_date():
    measurement = "RAM disk, bs=4k: from 10k to 20k IOPS."
    card = dict(project="qemu-devel", kind="patch", subject="Add disk operation",
                ref="T001", msg_count=3, participants=2, time="2026-11-21",
                excerpt=measurement, opening_at="2026-10-10", latest_excerpt="Review feedback.",
                engineering=dict(tier=3, implementation_evidence={"statement": "New operation"},
                                 measured_comparison=measurement), category="feature")
    writer, = prompts.evidence_cards("monthly", [card])
    assert writer["implementation_update"] and writer["opening_comparison"] == measurement
    assert writer["opening_at"] == "2026-10-10"
    assert "opening_comparison" not in prompts.evidence_cards("monthly", [dict(card, excerpt="Other")])[0]
    assert "opening_comparison" not in prompts.evidence_cards("weekly", [card])[0]


def test_release_after_free_needs_corroborating_submission():
    detail = "The driver dereferences its saved pointer after the queue has been freed."
    assessment = dict(failure_record=dict(origin="update", status="observed",
                                          statement="A later completion triggers a KASAN use-after-free."))
    assert category.classify_change("patch", "Change cleanup", passages=[detail], assessment=assessment) == "bug"
    assert category.classify_change("patch", "Change cleanup", assessment=assessment) == "other"


def test_branch_receipt_does_not_promote_one_patch_to_a_release(tmp_path):
    with db.connect(tmp_path / "branch.db") as conn:
        put(conn, "root", "[PATCH 0/2] KVM: fix vCPU boot failure", "Guest fails to boot.")
        part = "[PATCH 1/2] KVM: fix first boot"
        put(conn, "child", part, "Fix CPU state.", parent="root", minute=1)
        put(conn, "ack", "Re: " + part, "Applied to fixes, thanks!", parent="child", who="maint", minute=2)
        card, = cards(conn)
        assert evidence.status_label(card) == "部分已应用"
        for title in ("系列已进入 vfio next 分支", "补丁进入 fixes", "已进主线"):
            assert evidence.consistency_error({"title": title}, card) == "unverified_completion"
        assert evidence.consistency_error({"summary": "若系列进入 fixes 分支，后续可回移。"}, card) is None


def test_two_real_release_headings_on_the_same_day_with_a_legacy_citation():
    url = "https://cloud.tencent.com/document/api/1814/124834"
    prior = [dict(week="2026-W47", sources=[dict(url=url)], points=[dict(date="2026-11-20",
        refs=[dict(url=url, title="Agent Runtime 更新历史：第 39 次发布")])])]
    rows = [dict(url=url, date="2026-11-20", event_locator=f"第 {n} 次发布") for n in (39, 40)]
    watch.stamp_history(rows, prior, "2026-W48")
    assert [r["previously_published_event"] for r in rows] == [True, False]


def test_specified_refusal_is_not_an_observed_failure():
    assert not engineering.fault_records("The user can abort a migration request.", "opening")
    assert not engineering.fault_records("When that happens, I hang on to the mm.git branch.", "review")
    opening = "Secure boot=on and verification failures are reported and abort the boot."
    a = engineering.assess("[RFC] Domain XML interface for secure boot", opening)
    assert not a.get("failure_evidence") and not a.get("direct_effect")
    b = engineering.assess("KVM guest migration", "Live migration from an older host fails consistently.")
    assert b["direct_effect"] and b["failure_scope"] == "stated"


def test_shortlogs_and_a_sibling_reply_do_not_supply_this_events_outcome(tmp_path):
    title = "[PATCH] virtio: extend device attributes"
    for heading in ("Changes since rc2:", "Example Maintainer (2):", "badf00d: another commit"):
        a = engineering.assess(title, "Add queue attributes.\n" + heading + "\nThe guest crashes on x86.")
        assert not a["failure_evidence"]
    conn = db.connect(tmp_path / "sibling.db")
    put(conn,"r",title,"Change the attributes.")
    put(conn,"s","Re: "+title,"Queue configuration discussion.",parent="r",who="reader",minute=1)
    put(conn,"o","Re: "+title,"I observed data corruption on the disk.",parent="r",who="other",minute=2)
    put(conn,"a","Re: "+title,"I fixed data corruption in the network buffer.",parent="s",minute=3)
    c = cards(conn)[0]
    assert c["engineering"]["failure_record"]["url"].endswith("/o")
    assert c["engineering"]["direct_effect"]


def test_long_period_uses_current_implementation_receipt_not_a_wish_or_rollout(tmp_path):
    conn = db.connect(tmp_path / "rollup.db")
    description = "This series implements hardware-assisted stage-2 dirty tracking for guest pages."
    put(conn,"code","[PATCH 0/3] KVM: add hardware dirty tracking",description)
    put(conn,"wish","[PATCH 0/4] KVM: consider dirty tracking","We might add hardware-assisted dirty tracking.")
    put(conn,"old","[PATCH] KVM: discuss mapping","> "+description)
    put(conn,"bug","[PATCH] virtio: fix queue state","The guest hangs on device reset.")
    rebuild_threads(conn)
    pool,_,_,end = report.candidate_pool(conn,Config(),"weekly","2026-W50",budget=2)
    result=report._build_threads_data(conn,pool,end_iso=end)
    assert {r["url"].rsplit("/",1)[-1] for r in result}=={"code","bug"}
    c=next(r for r in result if r["url"].endswith("/code"))
    assert c["engineering"]["implementation_evidence"]=={"url":c["url"],"statement":description}
    assert not c["engineering"]["direct_effect"] and not c.get("production_evidence")


def test_addressed_review_supersedes_only_the_same_opening_assertion():
    sentence="The guest hangs after queue reset."
    root=dict(excerpt=sentence, url="https://example.test/root")
    reply=dict(excerpt="I fixed the hang.",url="https://example.test/response")
    review=dict(excerpt="I confirmed that "+sentence,url="https://example.test/review",response=reply)
    ctx=dict(opening=root,reviews=[review],latest={})
    a=engineering.assess("virtio: add queue state",context=ctx)
    assert a["failure_scope"]=="addressed" and a["failure_record"]["response"]==reply and not a["direct_effect"]
    root["excerpt"]+=" The host crashes during shutdown."
    b=engineering.assess("virtio: add queue state",context=ctx)
    assert b["direct_effect"] and "host crashes" in b["failure_evidence"]


def test_measured_comparison_and_named_state_transfer_have_attributable_evidence():
    measured = "A disk fio workload shows a throughput improvement from 10k IOPS to 25k IOPS."
    assert engineering.assess("virtio-blk: add write support",measured)["measured_comparison"] == measured
    assert not engineering.assess("virtio-blk: add write support","A workload could improve throughput from 10k IOPS to 25k IOPS.")["measured_comparison"]
    defect = "KVM: live migration loses the guest ABC_DEF state."
    assert engineering.assess(defect)["direct_effect"]
    assert not engineering.assess("KVM guest migration", "The guest register state is preserved.")["direct_effect"]


@pytest.mark.parametrize("title,body,section", [
    ("vfio: queue cleanup", "Restore the device queue on PCI hot-unplug.", "hotplug"),
    ("KVM: restore state", "The guest hangs on the interrupt queue during resume.", "lifecycle"),
    ("VMM event update", "The queue can hang whenever live migration starts.", "migration"),
])
def test_body_only_operation_reaches_the_right_topic(title, body, section):
    assert section in topics.classify_item(dict(title=title, body_excerpt=body))
    assert section not in topics.classify_item(dict(title="round-up",body_excerpt="> "+body))


def test_changelog_prose_cannot_displace_the_attached_current_patch():
    proof = ownership.target("[PATCH] Move device queue", "Changes in v2:\n"
                             " drivers/net/old.c | 5 +++\n---\n"+diff("hw/net/a.c"))
    assert proof["project"] == "qemu" and proof["paths"] == ["hw/net/a.c"]


def test_all_fragments_need_individual_confirmations_then_one_can_be_withdrawn(tmp_path):
    conn=db.connect(tmp_path/"all-parts.db")
    for n in (1,2):
        s=f"[PATCH v2 {n}/2] virtio-net: extend queue {n}"
        put(conn,str(n),s,"Enable a queue.",parent="1" if n==2 else None,minute=n)
        put(conn,"ack"+str(n),"Re: "+s,"Applied, thanks.",who="maint",parent=str(n),minute=3+n)
    c,=cards(conn)
    assert evidence.status_label(c)=="已应用"
    assert {m["url"].rsplit("/",1)[-1] for m in c["application_evidence"]["members"]}=={"ack1","ack2"}
    put(conn,"withdraw","Re: "+s,"Reverted.",who="maint",parent="ack2",minute=7)
    c,=cards(conn)
    assert evidence.status_label(c)=="子补丁已撤销"


@pytest.mark.parametrize("message,state", [
    ("We dropped this from the last revision. The current patch looks good.", "none"),
    ("Can you reproduce this issue with it\nreverted?", "none"),
    ("I reverted patch 2/2.", "partial-reverted"),
])
def test_withdrawal_needs_a_current_declarative_target(tmp_path, message, state):
    from virt_report.processing import mail_proof
    conn=db.connect(tmp_path/"target.db")
    h="[PATCH 0/2] virtio: add a queue"
    put(conn,"h",h,"Add a queue.")
    for n in (1,2):
        put(conn,str(n),f"[PATCH {n}/2] queue part {n}","Add a queue.",parent="h",minute=n)
    put(conn,"r","Re: "+h,message,parent="h",who="maint",minute=4)
    proof=mail_proof.application_status([dict(r) for r in conn.execute("SELECT * FROM items ORDER BY id")],"h")
    assert proof.get("scope","none")==state
    if state!="none":
        assert proof["target"].endswith("/2")


@pytest.mark.parametrize("second,expected", [("queue operation 2","已应用"),("something else","部分已应用")])
def test_listed_commits_confirm_only_named_original_members(tmp_path,second,expected):
    conn=db.connect(tmp_path/"listed.db")
    for n in (1,2):
        put(conn,str(n),f"[PATCH {n}/2] queue operation {n}","Restore the virtio queue.",parent="1" if n==2 else None,minute=n)
    text="Applied, thanks!\n[1/2] queue operation 1\nhttps://example.org/tree/commit/abcdef123\n[2/2] "+second+"\nhttps://example.org/tree/commit/abcdef456"
    put(conn,"ack","Re: [PATCH 1/2] queue operation 1",text,parent="1",who="maint",minute=3)
    c,=cards(conn)
    assert evidence.status_label(c)==expected
