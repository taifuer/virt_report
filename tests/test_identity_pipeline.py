"""Reader-facing invariants for the 25296a6 editorial review."""
from copy import deepcopy

import pytest

from virt_report import db
from virt_report.config import Config
from virt_report.processing import engineering, topics
from virt_report.processing.threads import rebuild_threads
from virt_report.render.render import render_report_history_html, render_report_html
from virt_report.summarize import evidence, prompts, report


def mail(conn, key, title, text, day=8, *, parent=None, project="qemu-devel", minute=0):
    at = f"2026-12-{day:02d}T02:{minute:02d}:00Z"
    db.upsert_item(conn, dict(source="ml", project=project, native_id=key, message_id=key,
        subject=title, author=("Reviewer" if title.startswith("Re:") else "Author") + " <a@example.org>",
        kind="discussion" if title.startswith("Re:") else "patch", in_reply_to=parent,
        created_at=at, updated_at=at, body_text=text, body_excerpt=text[:300],
        url=f"https://example.org/{project}/{key}", raw_json={}))


def published(conn):
    rebuild_threads(conn)
    rows, _, _, end = report.candidate_pool(conn, Config(), "daily", "2026-12-08", budget=5)
    cards = report._build_threads_data(conn, rows, end_iso=end)
    _, sections = report._sanitize([], [dict(items=[dict(ref=c["ref"], title=c["subject"],
        summary=c["excerpt"]) for c in cards])], cards)
    content = dict(period="daily", period_key="2026-12-08", sections=sections,
                   top_threads=cards, stats={}, label="日报")
    db.save_report(conn, "daily", content["period_key"], content, "Asia/Shanghai")
    import json
    saved = json.loads(db.get_report(conn, "daily", content["period_key"])["content_json"])
    return cards, sections, render_report_html(Config(), report.enrich_architectures(saved))


@pytest.mark.parametrize("joined", [True, False])
def test_revision_drives_source_evidence_writer_and_reader(tmp_path, joined):
    conn = db.connect(tmp_path / "r.db")
    one, two = "[PATCH] virtio-blk: fix data loss", "[PATCH v2] virtio-blk: fix data loss"
    mail(conn, "old", one, "An incomplete write loses data.", day=7)
    mail(conn, "new", two, "Preserve incomplete disk writes.", parent="old" if joined else None)
    mail(conn, "reply", "Re: " + two, "Reviewed-by: R <r@example.org>\nApplied, thanks.",
         parent="new", minute=1)
    cards, sections, html = published(conn)
    assert len(cards) == 1
    card = cards[0]
    assert card["url"].endswith("/new") and card["series_version"] == 2
    assert card["application_evidence"]["url"].endswith("/reply")
    assert prompts.evidence_cards("daily", cards)[0]["confirmed_status"] == "已应用"
    assert sections[0]["items"][0]["original_title"] == two and card["url"] in html


@pytest.mark.parametrize("title,tier", [
    ("virtio-blk: fix data loss and add regression tests", 3),
    ("virtio-blk: fix data loss, add regression tests", 3),
    ("KVM: refactor memslot rollback to fix double-free", 3),
    ("KVM: fix double-free in memslot rollback", 3),
    ("virtio-net: reorder diagnostic output", 0),
    ("virtio-net: add tests for a historical crash", 0),
])
def test_change_and_consequence_not_punctuation(title, tier):
    text = "No data corruption or guest crashes occur. This only changes log formatting." if "diagnostic" in title else ""
    assert engineering.assess("[PATCH] " + title, text)["tier"] == tier


@pytest.mark.parametrize("qualifier,expected", [
    ("Only patch 1, the selftest still needs review.", "部分已应用"),
    ("Except patch 2, which still needs review.", "部分已应用"),
    ("But this is only in my local test tree.", "本地测试树"),
    ("This has been reverted.", "已撤销"),
])
def test_entire_message_qualifies_application(tmp_path, qualifier, expected):
    conn = db.connect(tmp_path / "st.db")
    title = "[PATCH v2 0/2] virtio-blk: fix data loss"
    mail(conn, "cover", title, "Fix data loss during live migration.")
    mail(conn, "apply", "Re: " + title, "Applied, thanks.\n" + qualifier, parent="cover", minute=2)
    cards, _, html = published(conn)
    card = cards[0]
    assert evidence.status_label(card) == prompts.evidence_cards("daily", cards)[0]["confirmed_status"] == expected
    assert expected in html and evidence.consistency_error({"summary": "该系列已应用。"}, card)


def test_if_clause_is_not_an_operational_rollout(tmp_path):
    conn = db.connect(tmp_path / "roll.db")
    title = "[PATCH] virtio-blk: fix data loss"
    mail(conn, "root", title, "Fix write ordering.")
    mail(conn, "conditional", "Re: "+title,
         "If we deployed this fix to our production fleet today, we would cause an outage.", parent="root", minute=1)
    cards, _, html = published(conn)
    assert not cards[0]["production_evidence"] and "生产部署" not in html
    assert not prompts.evidence_cards("daily", cards)[0].get("ROLLOUT")
    assert evidence.consistency_error({"summary": "该补丁已经投入生产。"}, cards[0])


def test_affirmative_rollout_keeps_its_source_revision_date_and_scope(tmp_path):
    conn=db.connect(tmp_path/"deployed.db")
    subject="[PATCH v2] virtio-blk: fix data loss"
    statement="We deployed this fix to our production fleet today."
    mail(conn,"head",subject,"Fix lost disk writes.")
    mail(conn,"deployment","Re: "+subject,statement,parent="head",minute=2)
    cards, _, html=published(conn)
    proof=cards[0]["production_evidence"]
    assert (proof["statement"],proof["day"],proof["scope"])==(statement,"2026-12-08","production fleet")
    assert proof["author"] and proof["url"].endswith("/deployment") and "v2" in proof["revision"]
    assert prompts.evidence_cards("daily",cards)[0]["ROLLOUT"]==proof
    assert evidence.status_label(cards[0])=="生产部署" and "生产部署" in html


def test_unresolved_crosspost_does_not_guess_an_owner(tmp_path):
    conn=db.connect(tmp_path/"unresolved.db")
    for p in ("qemu-devel","kvm"):
        mail(conn,"shared","[PATCH] fix a virtual CPU hang","Fix guest hangs during boot.",project=p)
    cards, sections, html=published(conn)
    assert len(cards)==1 and cards[0]["software_project"]=="unassigned"
    assert len(cards[0]["crossposts"])==2
    assert [s["key"] for s in sections if s["items"]]==["unassigned"] and "待归属" in html


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("owner,path", [("qemu", "target/i386/sev.c"), ("kvm", "arch/x86/kvm/vmx/vmx.c")])
def test_patch_target_wins_over_archive_order(tmp_path, reverse, owner, path):
    conn = db.connect(tmp_path / "proj.db")
    for p in sorted(("kvm", "qemu-devel"), reverse=reverse):
        mail(conn, "x", "[PATCH] fix vCPU hang", f"Fix a guest hang.\n---\n {path} | 3 ++-",
             project=p)
    cards, sections, _ = published(conn)
    assert len(cards) == 1 and [s["key"] for s in sections if s["items"]] == [owner]
    assert {s["project"] for s in cards[0]["crossposts"]} == {"qemu-devel", "kvm"}
    assert cards[0]["software_project"] == owner


def test_two_independent_devices_never_share_topic_evidence():
    def item(device, author, revision):
        return dict(thread_key=device, project="QEMU", title=f"[PATCH v{revision}] virtio-{device}: fix use-after-free during hot unplug",
                    author=author, url=f"https://example.org/{device}", activity_at="2026-12-08", report_mentions=[],
                    summary=device, architectures=[], cve_ids=[], salience_score=10)
    net, blk = item("net","net@example.org",2), item("blk","disk@example.org",3)
    for order in ([net,blk],[blk,net]):
        merged = topics._merge_series(deepcopy(order), "热插拔")
        assert {r["url"] for r in merged} == {net["url"],blk["url"]}


def test_child_withdrawal_and_deployment_have_patch_not_series_scope(tmp_path):
    conn = db.connect(tmp_path / "parts.db")
    head = "[PATCH v2 0/2] virtio-net: fix data loss during hot unplug"
    part = "[PATCH v2 1/2] virtio-net: preserve writes"
    mail(conn, "v2", head, "Preserve pending writes.")
    mail(conn, "part", part, "Only change the device queue.", parent="v2", minute=1)
    mail(conn, "apply", "Re: " + part, "Applied, thanks.", parent="part", minute=2)
    mail(conn, "withdraw", "Re: " + part, "This has been reverted.", parent="apply", minute=3)
    mail(conn, "rollout", "Re: " + part, "We deployed this fix to our production fleet today.", parent="part", minute=4)
    cards, _, html = published(conn)
    card, = cards
    assert card["application_status"]["action"] == "reverted" and card["application_status"]["target"].endswith("/part")
    assert not card["production_evidence"] and "子补丁已撤销" in html
    assert evidence.consistency_error({"summary":"该系列已应用。"}, card)


@pytest.mark.parametrize("title,opening,expected", [
    ("KVM: x86: refresh PML state", "The CPU records no PML entry and userspace can miss the page in the next dirty log.", "bug"),
    ("Add TLS-PSK support for migration", "Since I've stalled for so long with this I'll look into adding that.", "feature"),
    ("virtio-blk: fix data loss and add regression tests", "Repair the incomplete disk write.", "bug"),
])
def test_outcome_reaches_real_filter_and_saved_search(tmp_path,title,opening,expected):
    from virt_report import search
    conn = db.connect(tmp_path / "flow.db")
    mail(conn,"case","[PATCH] "+title,opening)
    cards, _, html = published(conn)
    assert cards[0]["category"] == expected and f'data-category="{expected}"' in html
    search.refresh_index(conn)
    info = conn.execute("SELECT * FROM search_documents WHERE url=?", (cards[0]["url"],)).fetchone()
    assert info["category"] == expected and info["project"] == cards[0]["software_project"]


@pytest.mark.parametrize("device,author,branch,arch,joined", [
    ("net","one","main","x86",True), ("blk","one","main","x86",False),
    ("net","two","main","x86",False), ("net","one","stable","x86",False),
    ("net","one","main","Arm",False),
])
def test_topic_evidence_stays_with_revision(device,author,branch,arch,joined):
    source = {"period":"monthly","period_key":"2026-11","href":"/monthly/2026-11.html#old",
              "url":"https://e.test/net-v2","summary":"网络队列 v2 专有的修复和测量结果。","impact":"仅影响发送队列。"}
    def record(n, dev, who, track, architecture, url):
        return dict(title=f"[PATCH {track} v{n}] virtio-{dev}: fix hot unplug", project="QEMU", author=who+"@example.org",
                    thread_key=str(n),url=url,activity_at="2026-12-08",architectures=[architecture],
                    salience_score=1,cve_ids=["CVE-old"] if n==2 else [],status="已应用" if n==2 else "评审中",
                    report_mentions=[source] if n==2 else [])
    old = record(2,"net","one","main","x86",source["url"])
    new = record(3,device,author,branch,arch,"https://e.test/current")
    bundle = topics._merge_series([new,old],"设备热插拔")
    assert len(bundle) == (1 if joined else 2)
    current, = [r for r in bundle if r["url"] == new["url"]]
    assert current["title"] == new["title"] and current["status"] == "评审中" and not current["cve_ids"]
    assert source["summary"] not in current["summary"] and not current["report_refs"] and not current["impact"]
    assert bool(current["earlier_revisions"]) == joined
    if joined:
        assert current["earlier_revisions"][0]["mentions"] == [source]
    else:
        assert next(r for r in bundle if r["url"] == old["url"])["summary"] == source["summary"]


def test_overwrite_keeps_old_edition_and_unique_observation(tmp_path):
    import hashlib
    import json
    conn = db.connect(tmp_path/"history.db")
    old = dict(period="daily",period_key="2026-07-15",label="日报", stats={},
               watchlist=[{"topic":"virtio-net live TAP migration v18","reason":"API: x-local-migration-supported"}],
               sections=[{"key":"qemu","items":[{"title":"第一版","status":"评审中","summary":"原来的实验条件",
                                                      "url":"https://example.org/old"}]}])
    db.save_report(conn,"daily",old["period_key"],old,"Asia/Shanghai")
    raw = db.get_report(conn,"daily",old["period_key"])["content_json"]
    new = dict(old,watchlist=[],sections=[{"key":"qemu","items":[{"title":"新的结论","url":"https://example.org/new"}]}])
    db.save_report(conn,"daily",old["period_key"],new,"Asia/Shanghai")
    version, = conn.execute("SELECT * FROM report_revisions")
    assert version["content_json"] == raw and version["digest"] == hashlib.sha256(raw.encode()).hexdigest()
    db.save_report(conn,"daily",old["period_key"],new,"Asia/Shanghai")
    saved = json.loads(db.get_report(conn,"daily",old["period_key"])["content_json"])
    assert len(saved["edition_history"]) == 1
    html = render_report_html(Config(),saved)
    assert "新的结论" in html and "revision-"+version["digest"] in html
    archive = render_report_history_html(Config(), saved)
    for text in ("原来的实验条件", "评审中", "x-local-migration-supported"):
        assert text not in html and text in archive


def test_priority_has_a_published_alternative_after_the_real_size_limit():
    cards = [dict(ref=f"T{i:03}", project="kvm", kind="patch", msg_count=1, participants=1,
                  time="2026-12-08", subject="[PATCH] KVM: Fix lost dirty ring entries",
                  excerpt="", category="bug", engineering=engineering.assess(
                      "[PATCH] KVM: Fix lost dirty ring entries")) for i in range(1, 14)]
    refs = engineering.priority_review(cards, "daily")
    assert refs and refs[0] == "T001" and refs[0] in prompts.build_prompt("daily", "2026-12-08", cards)
    draft = {"sections":[{"items":[{"ref":"T002"}, {"ref":"T003"}]}],
             "deferred":[{"ref":"T001", "instead_of":"T003", "reason":"本期优先刊登同一路径已经复现的另一项故障"}]}
    assert report._priority_disposition(draft, ["T001"], 1)[1] == "unaccounted_priority_refs: T001"
    draft["deferred"][0]["instead_of"] = "T002"
    recorded, error = report._priority_disposition(draft, ["T001"], 1)
    assert not error and recorded["T001"]["instead_of"] == "T002" and recorded["T001"]["reason"]


def test_v1_upgrade_preserves_published_bytes_and_can_archive_next_edition(tmp_path):
    import sqlite3
    import json
    path = tmp_path / "upgrade.db"
    # The v1 tables really lack the new columns and history; don't test a v2
    # database by changing only its version number.
    with sqlite3.connect(path) as original:
        original.row_factory = sqlite3.Row
        db._initialize_schema(original)
        assert original.execute("PRAGMA user_version").fetchone()[0] == 1
        raw = '{"headline":"第一版","sections":[]}'
        original.execute("INSERT INTO reports (period,period_key,tz,generated_at,content_json) VALUES (?,?,?,?,?)",
                         ("daily","2026-12-08","Asia/Shanghai","2026-12-09T00:00:00Z",raw))
    with db.connect(path) as upgraded:
        assert db.get_report(upgraded,"daily","2026-12-08")["content_json"] == raw
        db.save_report(upgraded,"daily","2026-12-08",{"headline":"已修订","sections":[]},"Asia/Shanghai")
        assert upgraded.execute("SELECT content_json FROM report_revisions").fetchone()[0] == raw
        assert json.loads(db.get_report(upgraded,"daily","2026-12-08")["content_json"])["edition_history"]


def test_source_actor_is_validated_before_publication(tmp_path):
    conn = db.connect(tmp_path / "actor.db")
    mail(conn,"atapi","[PATCH 0/2] hw/ide/atapi: fix SIGFPE in PIO after migration",
         "The QEMU process exits with SIGFPE following migration.")
    cards, _, _ = published(conn)
    def draft(impact):
        return {"sections":[{"items":[dict(ref=cards[0]["ref"],title="ATAPI PIO 读异常",
                 summary="QEMU 进程在恢复设备状态时收到 SIGFPE。",impact=impact)]}]}
    assert report._validated_response(draft("避免主机崩溃。"),cards)[1] == "unverified_host_kernel_failure"
    accepted, error = report._validated_response(draft("避免 QEMU 进程退出导致虚机中断。"),cards)
    assert not error
    assert "虚机中断" in render_report_html(Config(),dict(period="weekly",period_key="2026-W49",
                 label="周报", stats={}, top_threads=cards, sections=accepted["sections"]))


def test_independent_hot_unplug_series_survive_real_index_and_render(tmp_path):
    from virt_report.render import render
    conn = db.connect(tmp_path/"topics.db")
    for device, rev in (("net",2),("blk",3)):
        mail(conn,device,f"[PATCH v{rev}] virtio-{device}: fix use-after-free during hot unplug",
             f"Fix use-after-free in virtio-{device} on device hot unplug.")
        conn.execute("UPDATE items SET author=? WHERE native_id=?", (device+"@example.org",device))
    conn.commit()
    cards, sections, _ = published(conn)
    net = next(c for c in cards if "virtio-net" in c["subject"])
    item = next(i for s in sections for i in s["items"] if i["ref"]==net["ref"])
    item.update(summary="网络发送完成回调仍持有已释放的网络队列。",impact="影响网络设备热拔。")
    db.save_report(conn,"monthly","2026-12",dict(period="monthly",period_key="2026-12",label="月报",stats={},
        sections=[dict(key="qemu",name="QEMU",items=[item])],top_threads=cards),"Asia/Shanghai")
    topics.refresh_topic_snapshots(conn)
    group=topics.build_topic_detail(conn,"hotplug",allow_rebuild=False)
    recent=topics.build_topic_detail(conn,"hotplug",scope="recent",allow_rebuild=False)
    page=render.render_topic_detail_html(Config(), group)
    blk_page=render.render_topic_detail_html(Config(), recent)
    assert "网络发送完成回调" in page and "virtio-net:" in page and "#item-" in page
    assert "virtio-blk:" in blk_page and "网络发送完成回调" not in blk_page
    assert group["items"][0]["url"] == item["url"] and group["items"][0]["report_refs"][0]["period_key"]=="2026-12"
    # Resolve the rendered link from its real two-level URL, like a browser;
    # the archive fragment alone also matches a broken /topics/hotplug/monthly/ link.
    from urllib.parse import urljoin
    from scripts.refresh_static_presentation import Document
    assert group["scope"] == "all" and len(group["items"]) == 2
    assert {i["scope"] for i in group["items"]} == {"curated", "recent"}
    doc = Document(page)
    rows = [n for n in doc.nodes if n.has_class("topic-item")]
    assert len(rows) == 2
    net_row, = [row for row in rows if "virtio-net:" in doc.text(row)]
    assert "virtio-blk:" not in doc.text(net_row)
    href, = [n.attrs["href"] for n in doc.descendants(net_row)
             if n.tag == "a" and "#item-" in n.attrs.get("href", "")]
    assert urljoin("https://example.org/topics/hotplug/", href) == (
        "https://example.org/"+next(i for i in group["items"] if i["scope"] == "curated")["report_refs"][0]["href"])


def test_topic_refresh_reads_legacy_gitlab_observation_without_long_body(tmp_path):
    conn = db.connect(tmp_path/"gitlab.db")
    at="2026-12-08T12:15:00Z"
    db.upsert_item(conn,dict(source="gitlab",project="qemu",native_id="issue:22",thread_root="issue:22",
        subject="virtio-net: guest hangs on hot unplug", kind="issue", author="Reporter",
        created_at=at,updated_at=at,activity_at=at,body_excerpt="The guest hangs on hot unplug.",
        url="https://example.org/issues/22",raw_json={}))
    conn.execute("UPDATE item_activity_history SET payload_json=json_remove(payload_json,'$.body_text')")
    conn.commit()
    rebuild_threads(conn)
    topics.refresh_topic_snapshots(conn)
    result=topics.build_topic_detail(conn,"hotplug",scope="recent",allow_rebuild=False)
    assert any(i["url"].endswith("/22") and i["category"]=="bug" for i in result["items"])
