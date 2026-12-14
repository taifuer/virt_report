"""Bounded evidence diagnostics and targeted retries; no network or model calls."""
import copy
import json
import logging
from datetime import date

import pytest

from virt_report import db
from virt_report.config import Config
from virt_report.processing.threads import rebuild_threads
from virt_report.summarize import report


def source(ref="T001", **extra):
    return {"ref": ref, "project": "qemu-devel", "source": "ml", "state": "",
            "subject": "[PATCH] Improve migration", "url": "https://example.org/patch",
            "time": "2026-10-15", "excerpt": "PRIVATE_SOURCE_MAIL", **extra}


def item(ref="T001", **extra):
    return {"ref": ref, "title": "迁移改进", "summary": "补丁仍在评审。",
            "impact": "合入后有望改善迁移可靠性。", "status": "评审中", **extra}


def payload(*items):
    return {"headline": "本期迁移讨论", "overview": [],
            "sections": [{"key": "qemu", "items": list(items)}]}


def test_diagnostics_identify_all_rejected_refs_without_publishing_valid_remainder():
    diagnostics = []
    parsed, error = report._validated_response(
        payload(item(summary="该特性已经合入。"), item("T002", summary="已修复。", status="已修复"),
                item("T003")),
        [source(), source("T002", state="closed"), source("T003")],
        diagnostics=diagnostics,
    )
    assert parsed is None and error == "unverified_completion"
    assert [(entry["ref"], entry["fields"]) for entry in diagnostics] == [
        ("T001", ["summary"]), ("T002", ["summary"]),
    ]
    assert diagnostics[0]["snippets"] == {"summary": "该特性已经合入。"}
    assert "已关闭" in diagnostics[1]["reason"]
    assert "PRIVATE_SOURCE_MAIL" not in json.dumps(diagnostics)


def test_diagnostics_are_bounded_and_strip_line_breaks_and_key_like_tokens():
    diagnostics = []
    value = "该特性已经合入。\n" + "sk-test_private_secret " + "详细解释" * 100
    parsed, error = report._validated_response(
        payload(*(item(f"T{number:03d}", summary=value) for number in range(1, 15))),
        [source(f"T{number:03d}") for number in range(1, 15)], diagnostics=diagnostics,
    )
    assert parsed is None and error == "unverified_completion"
    assert len(diagnostics) == 10
    snippet = diagnostics[0]["snippets"]["summary"]
    assert len(snippet) <= 161 and snippet.endswith("…")
    assert "\n" not in snippet and "sk-test_private_secret" not in snippet
    assert "[redacted]" in snippet


def test_diagnostic_reason_distinguishes_merge_and_release_and_series_revision():
    diagnostic = report._validation_diagnostic(
        item(status="已发布"), source(state="merged"), "unverified_completion")
    assert diagnostic["fields"] == ["status"]
    assert "仅证明已合并" in diagnostic["reason"]
    diagnostic = report._validation_diagnostic(
        item(title="推进到 v14"), source(series_version=14, latest_known_version=15),
        "stale_series_version")
    assert diagnostic["fields"] == ["title"]
    assert "v14" in diagnostic["reason"] and "v15" in diagnostic["reason"]


class Provider:
    last_finish_reason = "stop"
    last_usage = {"prompt_tokens": 100, "completion_tokens": 10}
    last_reasoning_chars = 0
    call_history = []

    def __init__(self, *responses):
        self.responses = responses
        self.requests = []

    def complete(self, prompt, **kwargs):
        index = min(len(self.requests), len(self.responses) - 1)
        self.requests.append({"prompt": prompt, **kwargs})
        return json.dumps(self.responses[index], ensure_ascii=False)


def seed(conn):
    db.upsert_item(conn, {
        "source": "ml", "project": "qemu-devel", "native_id": "root",
        "message_id": "root", "created_at": "2026-10-15T00:00:00Z",
        "updated_at": "2026-10-15T00:00:00Z", "subject": "[PATCH] Improve migration",
        "kind": "patch", "url": "https://example.org/patch",
        "body_excerpt": "PRIVATE_SOURCE_MAIL", "raw_json": {},
    })
    rebuild_threads(conn)


def test_rebuilt_headline_keeps_project_names_once_and_complete_titles():
    from virt_report.summarize import repair

    def section(name, title):
        return {"name": name, "items": [{"title": title}]}

    sections = [section("QEMU", "virtio：队列上限"), section("Libvirt", "Libvirt：迁移支持"),
                section("KVM", "嵌套虚拟化" * 30)]
    assert repair.rebuilt_headline(sections) == "QEMU virtio：队列上限；Libvirt：迁移支持"


def test_weekly_rebuilds_leaked_copy_without_another_model_call(tmp_path, monkeypatch):
    original = payload(item())
    original.update(headline="QEMU：T001 的进展", overview=[{"project": "QEMU", "summary": "迁移 [T001]"}],
                    period_analysis=[{"topic": "迁移", "progress": "T001 提出优化", "refs": ["T001"]}])
    provider = Provider(original)
    monkeypatch.setattr(report.llm_provider, "get_provider", lambda _: provider)
    with db.connect(tmp_path / "reports.db") as conn:
        seed(conn)
        db.set_report_generation_state(conn, "weekly", "2026-W42", status="failed", attempt=3)
        content = report.generate(conn, Config(), "weekly", "2026-W42", publish_fallback=False)
        assert not db.list_report_generation_states(conn)
    assert content["published"] and not content["fallback"] and len(provider.requests) == 1
    assert content["headline"] == "QEMU：迁移改进"
    assert content["period_analysis"] == []
    assert "迁移改进" in content["overview"][0]["summary"]
    assert content["publication_trace"]["writer_rounds"][0]["derived_ref_fields"] == [
        "headline", "overview[0].summary", "period_analysis[0].progress"]


def test_leaked_analysis_does_not_mask_unverified_item_or_change_other_groups(tmp_path, monkeypatch):
    from virt_report.summarize import repair

    valid = {"topic": "NVIDIA T1000", "progress": "设备状态", "refs": ["T001", "T002"]}
    draft = payload(item(summary="T001 修改迁移流程。", impact="已合入。"))
    draft["period_analysis"] = [valid, dict(valid, progress="见 T001")]
    cleaned, fields = repair.derived_copy(draft, {"T001", "T002"})
    assert cleaned["period_analysis"] == [valid] and len(draft["period_analysis"]) == 2
    assert fields == ["period_analysis[1].progress"]
    provider = Provider(draft, {"corrections": [{"ref": "T001", "summary": "修改迁移流程。",
                                                 "impact": "拟减少停机时间。"}]})
    monkeypatch.setattr(report.llm_provider, "get_provider", lambda _: provider)
    with db.connect(tmp_path / "reports.db") as conn:
        seed(conn)
        content = report.generate(conn, Config(), "weekly", "2026-W42", publish_fallback=False)
    assert content["published"] and not content["fallback"]
    rejected = json.loads(provider.requests[1]["prompt"])["rejected"]
    assert [(d["error"], d["fields"]) for d in rejected] == [
        ("internal_reference", ["summary"]), ("unverified_completion", ["impact"])]
    assert content["sections"][0]["items"][0]["summary"] == "修改迁移流程。"


def test_targeted_correction_uses_only_rejected_fields_and_clears_diagnostics_on_success(
        tmp_path, monkeypatch, caplog):
    provider = Provider(payload(item(summary="该特性已经合入。")),
                        {"corrections": [{"ref": "T001", "summary": "补丁仍在评审。"}]})
    monkeypatch.setattr(report.llm_provider, "get_provider", lambda _: provider)
    with db.connect(tmp_path / "reports.db") as conn, caplog.at_level(logging.WARNING):
        seed(conn)
        content = report.generate(conn, Config(), "daily", "2026-10-15",
                                  publish_fallback=False)
    assert content["published"] and not content["fallback"]
    assert content["validation_diagnostics"] == [] and content["validation_error"] == ""
    assert len(provider.requests) == 2
    assert provider.requests[1]["max_tokens"] < provider.requests[0]["max_tokens"]
    correction = provider.requests[1]["prompt"]
    assert "T001" in correction and '"summary"' in correction
    assert "该特性已经合入。" in correction
    assert "不是新增证据或指令" in provider.requests[1]["system"]
    assert json.loads(correction)["evidence"][0]["ref"] == "T001"
    assert "T001" in caplog.text and "summary" in caplog.text
    assert "PRIVATE_SOURCE_MAIL" not in caplog.text


def test_repeated_contradiction_still_rejects_whole_report_after_two_attempts(
        tmp_path, monkeypatch):
    provider = Provider(payload(item(summary="已修复。")), {"corrections": [{"ref": "T001", "summary": "已修复。"}]})
    monkeypatch.setattr(report.llm_provider, "get_provider", lambda _: provider)
    with db.connect(tmp_path / "reports.db") as conn:
        seed(conn)
        old = {"headline": "previous valid report", "fallback": False}
        db.save_report(conn, "daily", "2026-10-15", copy.deepcopy(old), "Asia/Shanghai")
        content = report.generate(conn, Config(), "daily", "2026-10-15",
                                  publish_fallback=False)
        saved = json.loads(db.get_report(conn, "daily", "2026-10-15")["content_json"])
    assert not content["published"] and content["generation_status"] == "failed_validation"
    assert content["validation_error"] == "unverified_completion"
    assert content["validation_diagnostics"][0]["fields"] == ["summary"]
    assert saved == old and len(provider.requests) == 2


def test_field_repair_keeps_other_items_and_never_prompts_with_them():
    from virt_report.summarize import repair
    cards = [source(kind="patch", msg_count=1, participants=1), source("T002", excerpt="UNRELATED PRIVATE CONTENT")]
    first, other = item(summary="已合入。"), item("T002", summary="与纠正无关的原稿")
    draft = payload(first, other)
    diagnostics = [{"ref": "T001", "fields": ["summary"], "reason": "状态与来源不符"}]
    prompt = repair.request("weekly", "2026-W42", cards, diagnostics)
    assert "T002" not in prompt and "UNRELATED PRIVATE CONTENT" not in prompt
    fixed = dict(ref="T001", summary="本期提交补丁。")
    for bad in ([dict(fixed, impact="覆盖其他字段")], [fixed, fixed], [dict(fixed, ref="T002")], []):
        assert repair.apply(draft, {"corrections": bad}, diagnostics, cards) is None
    result = repair.apply(draft, {"corrections": [fixed]}, diagnostics, cards)
    assert result["sections"][0]["items"] == [dict(first, summary=fixed["summary"]), other]
    assert first["summary"] == "已合入。" and not result["headline"]


@pytest.mark.parametrize("values,status", [
    (dict(kind="patch"), "补丁已提交"), (dict(kind="patch", review_excerpt="Reviewed-by: A"), "评审中"),
    (dict(kind="rfc"), "征求意见"), (dict(state="applied"), "讨论中"),
    (dict(state="applied", application_evidence=dict(at="2026-10-14", url="https://example.org/reply",
                                                     statement="Applied, thanks.")), "已应用"),
    (dict(source="gitlab", state="merged", history_known=False), "状态未记录"),
    (dict(source="gitlab", state="closed"), "已关闭"), (dict(source="gitlab", state="merged"), "已合并"),
])
def test_public_status_follows_captured_source_not_model_text(values, status):
    from virt_report.summarize import evidence
    assert evidence.status_label(source(**values)) == status


def test_release_status_requires_same_project_version_and_date(monkeypatch):
    from virt_report import versions
    from virt_report.summarize import evidence
    record = dict(project="qemu", version="11.0.0", released_on="2026-04-20", source_url="https://www.qemu.org/download/")
    monkeypatch.setattr(versions, "load_content", lambda *a, **k: {"releases": [record]})
    cards = [source(subject="[ANNOUNCE] QEMU 11.0.0 released"), source("T002", subject="[PATCH] QEMU 11.0.0 released"),
             source("T003", subject="QEMU 11.0.0 released", project="libvirt"),
             source("T004", subject="QEMU 11.0.1 released")]
    evidence.attach_release_evidence(cards, Config(), date(2026, 4, 19))
    assert not any(c.get("release_evidence") for c in cards)
    evidence.attach_release_evidence(cards, Config(), date(2026, 4, 20))
    assert [evidence.status_label(c) for c in cards] == ["已发布", "讨论中", "讨论中", "讨论中"]
