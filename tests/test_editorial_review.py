"""Counterexamples for the December review of the engineering policy."""
import json
import pytest

from pathlib import Path

from scripts.audit_editorial import annotation_hits, title_replay
from virt_report import db
from virt_report.config import Config
from virt_report.processing import engineering, events, rank, review_context
from virt_report.processing.threads import rebuild_threads
from virt_report.summarize import prompts, report


@pytest.mark.parametrize("title", [
    "QEMU: fix stale reference in documentation",
    "virtio: add assertion to test fixture for packet loss",
    "vhost-net: rename stale test helper in unit tests",
    "KVM: fix memory leak in build script",
    "virtio-blk: refactor comments on flush ordering",
    "vfio: document migration rollback in README",
    "QEMU: fix a stale local variable name",
])
def test_maintenance_is_not_runtime_evidence(title):
    assert engineering.assess("[PATCH] " + title)["tier"] == 0


@pytest.mark.parametrize("title", ["[RFC] QEMU: add support", "virtio: fix stale reference",
                                   "KVM: discuss possible support for migration"])
def test_unsubstantiated_proposals_do_not_earn_an_engineering_slot(title):
    assert engineering.assess(title)["tier"] < 2


def message(n, body, author="reviewer"):
    return dict(subject="Re: extend state format", body_excerpt=body, author=author,
                url=f"https://example.org/{n}", created_at=f"2026-12-08T00:{n:02d}:00Z")


def test_middle_review_reveals_a_failure_hidden_by_a_final_ping():
    items = [message(1, "Add an optional field to the stream.", "author"),
             message(2, "Older guests cannot resume after migration; the destination rejects the new state."),
             message(3, "Thanks!")]
    assessment = rank.evaluate({"subject": "Extend state format"}, items)
    assert assessment["tier"] == 3 and "迁移" in assessment["operations"]


@pytest.mark.parametrize("body,expected", [
    ("Invalidate the x86 EPT mapping after changing permissions.", ["x86"]),
    ("The Arm GIC drops the pending interrupt on restore.", ["Arm"]),
    ("Flush the shared network queue.\n> on x86 VMX\n-- \nArm GIC team", []),
    ("We sell x86 and Arm servers.\nThe shared disk queue loses writes.", []),
])
def test_architecture_uses_authored_implementation_evidence(body, expected):
    assert rank.evaluate({"subject": "Update the state"}, [message(1, body)])["architectures"] == expected


def test_resolution_is_chronological_and_specific_to_the_authors_response():
    thread = [message(1, "Add state format.", "alice"), message(2, "There is a lock inversion on migration."),
              message(3, "This causes data corruption on the shared disk."),
              message(4, "I fixed the lock inversion in v3.", "alice"),
              message(5, "Is the data corruption fixed?", "alice"), message(6, "Thanks!")]
    ctx = review_context.extract(thread)
    by_issue = {r["issue"]: r for r in ctx["reviews"]}
    assert by_issue["locking"]["response"]["url"].endswith("/4")
    assert "response" not in by_issue["consistency"]
    assert ctx["latest"]["url"].endswith("/5")
    assert all(len(r["excerpt"]) <= 360 for r in ctx["reviews"])


def test_report_candidate_budget_uses_real_review_and_merges_revisions_before_source_balance(tmp_path):
    with db.connect(tmp_path / "history.db") as conn:
        def add(project, key, subject, text, n, author="author", parent=None, day=8):
            at = f"2026-12-{day:02d}T01:{n:02d}:00Z"
            db.upsert_item(conn, dict(source="ml", project=project, native_id=key, message_id=key,
                           thread_root=parent or key, in_reply_to=parent, author=author, subject=subject,
                           kind="discussion" if parent else "patch", created_at=at, updated_at=at,
                           url=f"https://example.org/{project}/{key}", body_excerpt=text, raw_json={}))
        add("qemu-devel", "old", "[PATCH] Extend state format", "Add a field.", 1)
        add("qemu-devel", "new", "[PATCH v2] Extend state format", "Add a field.", 2)
        add("qemu-devel", "middle", "Re: Extend state format", "Older guests cannot resume after migration: incompatible state.", 3, "reviewer", "new")
        add("qemu-devel", "last", "Re: Extend state format", "Ping!", 4, "editor", "new")
        add("qemu-devel", "future", "Re: Extend state format", "I fixed the incompatible state.", 1, "author", "new", day=9)
        for project in ("kvm", "qemu-devel"):
            add(project, "network", "[PATCH] vhost-net: fix TX stall", "Shared network backend.", 5)
        add("kvm", "disk", "[PATCH] virtio-blk: fix data loss", "Shared disk backend.", 6)
        add("qemu-devel", "board", "[PATCH] hw/arm: STM32 board emulation", "", 7)
        add("kvm", "doc", "virtio: fix stale reference in documentation", "", 8)
        for n in range(9, 19):
            add("kvm", f"reply{n}", "Re: virtio", "Thanks!", n, f"participant{n}", "doc")
        rebuild_threads(conn)
        args = (conn, Config(), "daily", "2026-12-08")
        rows, counts, _, end = report.candidate_pool(*args, budget=3)
        assert counts["revisions"] == counts["crossposts"] == 1
        assert {r["url"].split("/")[-1] for r in rows} == {"new", "network", "disk"}
        assert all(not r["engineering"]["architectures"] for r in rows)
        assert report.candidate_pool(*args, budget=1)[0][0]["url"].endswith("/new")
        card = next(c for c in report._build_threads_data(conn, rows, end_iso=end) if c["url"].endswith("/new"))
        prepared, = prompts.evidence_cards("daily", [card])
        assert prepared["DISCUSSION"][0]["url"].endswith("/middle") and "future" not in str(prepared)
        assert "response" not in prepared["DISCUSSION"][0] and "Ping!" not in str(prepared)


def test_maturity_orders_like_impacts_without_crossing_tiers():
    rows = []
    for stage in ["已应用", "已合并", "已发布", "生产部署"]:
        a = rank.evaluate({"subject": "virtio-net: support queue resizing"}, [])
        rows.append(dict(project="qemu-devel", thread_key=stage, url=stage, last_seen="2026-12-08",
                         subject="virtio-net: support queue resizing", engineering=a, salience_score=a["score"], milestone=stage))
    assert [r["milestone"] for r in events.select(rows, 4, {}, period="monthly")[0]] == [r["milestone"] for r in reversed(rows)]
    def proof(text):
        return events.production_evidence([message(1, text)], "2026-12-07", "2026-12-09")
    assert proof("We deployed this fix to our production fleet today.")["url"].endswith("/1")
    assert not proof("This patch is production-ready.")
    assert not proof("> We deployed this fix to our production fleet today.")
    assert not proof("We deployed this fix to our production fleet on 2026-10-01.")


def test_archived_december_top34_compares_the_same_pool_and_budget():
    result = title_replay(Path(__file__).parent / "fixtures", titles=True)
    assert (result["threads"], result["old_candidates"], result["new_candidates"]) == (168, 34, 34)
    assert result["annotated_classification"] == {"consider": 16, "deprioritize": 8}
    assert result["annotated_top_n"] == {"consider": [3, 16], "deprioritize": [5, 0]}
    assert any(r["before"] and r["after"] for r in result["changes"])


def test_replaced_issue_keeps_displaced_anchors_without_adding_editorial_items():
    from virt_report.report_links import report_item_anchor, revision_sources
    from virt_report.render.render import render_report_html
    old = dict(period="daily", sections=[dict(key="qemu", items=[
        dict(title="旧条目", url="https://example.org/old"), dict(title="保留", url="https://example.org/keep")])])
    new = dict(period="daily", period_key="2026-12-08", sections=[dict(key="qemu", name="QEMU", items=[
        dict(title="新标题", url="https://example.org/keep")])], overview=[], top_threads=[], stats={})
    former = revision_sources(old, new)
    assert [r["title"] for r in former] == ["旧条目"]
    page = render_report_html(Config(), dict(new, revision_sources=former))
    for url in ("old", "keep"):
        fragment = report_item_anchor("qemu", "https://example.org/" + url)
        assert page.count('id="' + fragment + '"') == 1


def test_real_draft_headlines_cannot_claim_an_unconfirmed_application():
    from virt_report.summarize.evidence import consistency_error
    pending = {"source": "ml", "kind": "patch", "state": "", "review_excerpt": "Reviewed-by: reviewer"}
    for title in ["TDX CPUID 可配置位校验系列已应用", "TDX KVM selftests v16 应用"]:
        assert consistency_error({"title": title}, pending) == "unverified_completion"
    assert consistency_error({"summary": "若已应用补丁，可进一步更新。"}, pending) is None


def test_direct_shared_path_failure_outranks_arch_specific_capability_at_equal_tier():
    rows = []
    for title in ("KVM: x86: add KVM API for confidential guest live migration",
                  "vhost_net: do not spin on TX errors that a retry cannot fix"):
        result = rank.evaluate({"subject": title}, [])
        assert result["tier"] == 3
        rows.append(dict(thread_key=title, url=title, subject=title, project="kvm",
                         engineering=result, salience_score=result["score"], last_seen="2026-12-08"))
    assert events.select(rows, 1, {})[0][0]["subject"].startswith("vhost_net")


def test_later_revision_application_inside_one_mail_thread_is_not_the_openings_progress():
    root = dict(message(1, "Write a value to the device queue.", "author"), subject="[PATCH] Extend queue")
    same = dict(message(2, "Reviewed the queue layout."), subject="Re: [PATCH] Extend queue")
    other = dict(message(3, "Applied to kvm-x86 generic, chunked across three separate patches."),
                 subject="Re: [PATCH v3] Extend queue")
    evidence = review_context.extract([root, same, other])
    assert evidence["latest"]["url"] == same["url"] and "Applied" not in str(evidence)


def test_saved_full_archive_baseline_is_not_the_title_projection():
    directory = Path(__file__).parent / "fixtures"
    before = json.loads((directory / "editorial_dec08_v1_top34.json").read_text())
    labels = json.loads((directory / "editorial_dec08.json").read_text())
    assert len(before) == len({r["id"] for r in before}) == 34
    assert annotation_hits(labels, before, before + before) == {"consider": [13, 13], "deprioritize": [0, 0]}
