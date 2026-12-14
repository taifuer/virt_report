"""virt-report 基础逻辑测试 (不调 LLM/网络)。覆盖周期窗口、线程折叠、URL/时间解析、sanitize、分类。"""
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from virt_report import __version__, access, cli, conferences, db, kvm_forum
from virt_report import maintenance, metrics, rss
from virt_report.collectors import base, hyperkitty, mbox
from virt_report.config import Config, MailingListSource, Sources, Storage
from virt_report.processing import architecture, category, classify, events, threads, topics
from virt_report.render import render as html_render
from virt_report import server as web_server
from virt_report import scheduler
from virt_report.summarize import llm_provider, periods, prompts, report
from virt_report.versions import Document


def _site_css() -> str:
    return (html_render.ASSETS_DIR / "site.css").read_text(encoding="utf-8")


# ---------- version ----------
def test_cli_reports_package_version(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"virt-report {__version__}"


# ---------- periods ----------
def test_daily_window():
    s, e = periods.window("daily", "2026-07-12", "Asia/Shanghai")
    # 2026-07-12 00:00 CST = 2026-07-11 16:00 UTC; 次日 00:00 CST = 2026-07-12 16:00 UTC
    assert s.strftime("%Y-%m-%d %H:%M") == "2026-07-11 16:00"
    assert e.strftime("%Y-%m-%d %H:%M") == "2026-07-12 16:00"


def test_weekly_window():
    s, e = periods.window("weekly", "2026-W27", "Asia/Shanghai")
    assert s.strftime("%Y-%m-%d") == "2026-06-28"  # W27 周一 = 6/29 CST = 6/28 16:00 UTC
    assert (e - s).days == 7


def test_monthly_window():
    s, e = periods.window("monthly", "2026-06", "Asia/Shanghai")
    assert s.strftime("%Y-%m-%d") == "2026-05-31"  # 6/1 00:00 CST = 5/31 16:00 UTC
    assert e.strftime("%Y-%m-%d") == "2026-06-30"  # 7/1 00:00 CST = 6/30 16:00 UTC


def test_period_key_for():
    d = datetime(2026, 7, 12, 15, 0, tzinfo=timezone.utc)
    assert periods.period_key_for("daily", d) == "2026-07-12"
    assert periods.period_key_for("weekly", d) == "2026-W28"
    assert periods.period_key_for("monthly", d) == "2026-07"


def test_label():
    assert periods.label("daily", "2026-07-12") == "2026-07-12"
    assert "第 28 周" in periods.label("weekly", "2026-W28")
    assert "7 月" in periods.label("monthly", "2026-07")


def test_report_prompts_require_plain_language_without_losing_evidence_limits():
    for period in ("daily", "weekly", "monthly"):
        prompt = prompts.system_prompt(period, "")
        assert "直接说明改动、原因和影响" in prompt
        assert "避免“不是……而是……”式铺垫、反复设问" in prompt
        assert "写出具体测试条件、实测范围和仍待确认的状态" in prompt


def test_period_analysis_prompt_is_only_requested_for_weekly_and_monthly():
    daily = prompts.system_prompt("daily", "2026-08-03")
    weekly = prompts.system_prompt("weekly", "2026-W31")
    monthly = prompts.system_prompt("monthly", "2026-07")

    assert '"period_analysis": [' not in daily
    assert "日报不得输出 period_analysis 字段" in daily
    assert '"watchlist":' not in daily and '"overview":' in daily
    assert "本项目的依据 ref" in daily
    assert "对应条目的 summary" in daily
    assert '"period_analysis": [' in weekly and "周报最多 3 条" in weekly
    assert '"watchlist": [' not in weekly
    assert "周报不输出 watchlist" in weekly
    assert "无可核实关联时留空" in weekly
    assert '"period_analysis": [' in monthly and "月报最多 4 条" in monthly
    assert '"watchlist": [' not in monthly
    assert "月报不输出 watchlist" in monthly
    assert "只写有证据的阶段转变" in monthly


# ---------- base: 时间解析/规范化 ----------
def test_parse_dt_iso():
    assert base.parse_dt("2026-07-12T04:27:40Z").strftime("%Y-%m-%d %H:%M") == "2026-07-12 04:27"
    assert base.parse_dt(None) is None


def test_parse_dt_rfc822():
    # mail-archive RSS 用 RFC822; 修复前会返回 None -> 误标今天
    dt = base.parse_dt("Sun, 12 Jul 2026 07:42:05 GMT")
    assert dt is not None
    assert dt.strftime("%Y-%m-%d") == "2026-07-12"


def test_norm_utc_iso():
    assert base.norm_utc_iso("2026-07-12T10:30:00.123Z") == "2026-07-12T10:30:00Z"
    assert base.norm_utc_iso("2026-07-12T10:30:00Z") == "2026-07-12T10:30:00Z"
    assert base.norm_utc_iso(None) is None


# ---------- mbox: _strip_mid / URL ----------
def test_strip_mid_normal():
    assert mbox._strip_mid("<abc@example.com>") == "abc@example.com"


def test_strip_mid_empty():
    # 畸形 Message-ID 不应崩 (曾 IndexError)
    assert mbox._strip_mid("<>") is None
    assert mbox._strip_mid("   ") is None
    assert mbox._strip_mid(None) is None


def test_mbox_download_appends_verified_range(tmp_path, monkeypatch):
    dest = tmp_path / "month.mbox"
    original = b"old-mail\n" * 20
    addition = b"new-mail\n"
    dest.write_bytes(original)

    class Response:
        status_code = 206
        content = original + addition
        headers = {"Content-Range": f"bytes 0-{len(content)-1}/{len(content)}"}
        def iter_content(self, chunk_size):
            yield self.content
        def close(self):
            pass

    monkeypatch.setattr(base, "http_get", lambda *_args, **_kwargs: Response())
    assert mbox._download("https://example.test", "2026-07", dest) == (True, True)
    assert dest.read_bytes() == original + addition


def test_mbox_download_falls_back_when_prefix_changed(tmp_path, monkeypatch):
    dest = tmp_path / "month.mbox"
    dest.write_bytes(b"old-cache")

    class RangeResponse:
        status_code = 206
        content = b"different"
        headers = {"Content-Range": "bytes 0-8/9"}
        def iter_content(self, chunk_size):
            yield self.content
        def close(self):
            pass

    class FullResponse(RangeResponse):
        status_code = 200
        content = b"replacement"
        headers = {}

    responses = iter((RangeResponse(), FullResponse()))
    monkeypatch.setattr(base, "http_get", lambda *_args, **_kwargs: next(responses))
    assert mbox._download("https://example.test", "2026-07", dest) == (True, True)
    assert dest.read_bytes() == b"replacement"


# ---------- classify ----------
def test_classify_subject():
    assert base.classify_subject("[PATCH 0/2] foo") == "patch"
    assert base.classify_subject("[Stable-10.0.12 1/75] x") == "patch"
    assert base.classify_subject("[RFC v2] bar") == "rfc"
    assert base.classify_subject("Re: question") == "discussion"


def test_extract_topic():
    assert classify.extract_topic("[PATCH v3 5/9] hw/audio/virtio-sound: fix") == "hw/audio"
    assert classify.extract_topic("[Stable-10.0.12 38/75] hw/nvme: foo") == "hw/nvme"
    assert classify.extract_topic("Re: [PATCH] target/arm: x") == "target/arm"


def test_detect_architectures_from_subsystem_and_feature_names():
    assert architecture.detect_architectures(["[PATCH] target/i386: TDX fix"]) == ["x86"]
    assert architecture.detect_architectures(["KVM: arm64: update GICv4"]) == ["Arm"]
    assert architecture.detect_architectures(["target/riscv: vector update"]) == ["RISC-V"]
    assert architecture.detect_architectures(["target/hexagon: update HVX"]) == ["Hexagon"]
    assert architecture.detect_architectures(["loongarch64 user-only"]) == ["LoongArch"]
    assert architecture.detect_architectures(["harmless refactor"]) == []


def test_focus_architecture_priority():
    assert architecture.normalize_architectures(["ARM", "Arm", "x86"]) == ["Arm", "x86"]
    assert architecture.focus_priority(["ARM"]) == 1
    assert architecture.focus_priority(["x86", "RISC-V"]) == 0
    assert architecture.focus_priority(["RISC-V"]) == architecture.focus_priority([]) == 2
    assert architecture.detect_architectures(["KVM: support GICv5"]) == ["Arm"]


def test_change_category_is_conservative():
    assert category.classify_change("security", "anything") == "bug"
    assert category.classify_change("patch", "[PATCH] Fix buffer overflow") == "bug"
    assert category.classify_change("patch", "[PATCH] Add arm64 support") == "feature"
    assert category.classify_change("rfc", "[RFC] Discuss migration ABI") == "other"
    assert category.category_label("feature") == "功能"


def test_operation_topic_classification_can_overlap():
    item = {"title": "Improve live migration performance with zero-copy"}
    assert topics.classify_item(item) == ["migration", "performance"]


def test_source_code_migration_is_not_vm_migration():
    assert "migration" not in topics.classify_item({
        "title": ("target/ppc: PPC TCG Improvements "
                  "(decodetree migrations + ISA flag updates)"),
    })
    assert "migration" not in topics.classify_item({
        "title": "tests/tcg: migrate build definitions to meson",
    })
    assert "migration" in topics.classify_item({
        "title": "migration: improve multifd switchover latency",
    })


def test_topic_operations_are_scoped_to_virtual_machines():
    cases = {
        "build: bootstrap toolchain": [],
        "hw/acpi: reset device on guest write": [],
        "virtio-net: reset the guest queue": ["virtio"],
        "qemu: guest reset": ["lifecycle"],
        "KVM: resume guest after suspend": ["lifecycle"],
        "kexec handover: preserve IOMMU state": ["live-upgrade"],
        "hw: handle virtio-net hot-unplug": ["hotplug"],
        "migration: handle cpr-exec across re-exec": ["migration", "live-upgrade"],
    }
    for title, expected in cases.items():
        assert topics.classify_item({"title": title}) == expected, title


def test_board_firmware_boot_is_not_vm_lifecycle():
    item = {"title": "hw/arm: Add Cortex-M7 SoC firmware\nboot support"}
    assert "lifecycle" not in topics.classify_item(item)
    assert "lifecycle" in topics.classify_item({
        "title": "x86/fred: Fix early boot failures on SEV-SNP guests",
    })
    assert topics.classify_item({"title": "KVM: support memory hotplug"}) == ["hotplug"]
    assert topics.classify_item({"title": "QEMU runtime live update"}) == ["live-upgrade"]
    assert topics.classify_item({
        "title": "Stable patch round-up", "body_excerpt": "migration hotplug performance",
    }) == []


# ---------- report: _sanitize (防 LLM 输出缺字段) ----------
def test_sanitize_missing_items_key():
    # section 缺 items 键: 旧版会崩 (dict.items 方法); 现应补 []
    ov, secs = report._sanitize(
        [{"project": "QEMU", "summary": "x"}],
        [{"key": "features", "name": "新功能"},  # 无 items
         {"key": "bugfixes", "name": "Bug", "items": [{"title": "t", "url": "u"}]}])
    assert secs[0]["items"] == []
    assert secs[1]["items"][0]["title"] == "t"
    assert secs[1]["items"][0]["tag"] == ""


def test_sanitize_non_list_items():
    ov, secs = report._sanitize([], [{"key": "q", "name": "Q", "items": "not a list"}])
    assert secs[0]["items"] == []


def test_sanitize_overview():
    ov, _ = report._sanitize([{"project": "QEMU", "summary": "s"}, "bad", {}], [])
    assert len(ov) == 3  # 固定补齐 QEMU / KVM / Libvirt
    assert [o["project"] for o in ov] == ["QEMU", "KVM", "Libvirt"]


def test_sanitize_evidence_ref_controls_url_project_and_state():
    evidence = [{
        "ref": "T001", "project": "qemu", "subject": "Original",
        "url": "https://trusted.example/1", "time": "2026-07-12",
        "state": "closed", "topic": "security",
    }]
    _, secs = report._sanitize([], [{
        "key": "kvm", "name": "KVM", "items": [{
            "ref": "T001", "title": "Edited", "url": "https://fake.example/",
            "impact": "存在风险，需尽快修复", "status": "评审中",
        }],
    }], evidence)
    item = secs[0]["items"][0]  # qemu bucket, regardless of model section
    assert item["url"] == "https://trusted.example/1"
    assert item["status"] == "已关闭"
    assert "关闭结论" in item["impact"]
    assert secs[1]["items"] == []


def test_period_analysis_requires_distinct_current_refs_and_trusted_links():
    evidence = [
        {"ref": "T001", "project": "qemu-devel", "subject": "QEMU original",
         "url": "https://trusted.example/qemu"},
        {"ref": "T002", "project": "kvm", "subject": "KVM original",
         "url": "https://trusted.example/kvm"},
        {"ref": "T003", "project": "libvir-list", "subject": "Libvirt original",
         "url": "https://trusted.example/libvirt"},
    ]
    raw = [
        {
            "topic": "机密计算内存链路", "progress": "形成跨项目依赖关系。",
            "unresolved": "接口仍在评审。",
            "refs": ["T001", "T001", "T999", "T002"],
            "url": "https://fake.example/",
        },
        {
            "topic": "机密计算 内存链路", "progress": "重复主题。",
            "unresolved": "不应保留。", "refs": ["T002", "T003"],
        },
        {
            "topic": "另一个名称", "progress": "重复证据组。",
            "unresolved": "不应保留。", "refs": ["T002", "T001"],
        },
        {
            "topic": "证据不足", "progress": "只有一条有效证据。",
            "unresolved": "不应保留。", "refs": ["T003", "T404"],
        },
    ]

    sanitized = report._sanitize_period_analysis(raw, evidence, "weekly")

    assert len(sanitized) == 1
    assert sanitized[0]["refs"] == ["T001", "T002"]
    assert sanitized[0]["evidence"] == [
        {"ref": "T001", "project": "QEMU", "title": "QEMU original",
         "url": "https://trusted.example/qemu"},
        {"ref": "T002", "project": "KVM", "title": "KVM original",
         "url": "https://trusted.example/kvm"},
    ]
    assert report._sanitize_period_analysis(raw, evidence, "daily") == []
    assert report._sanitize_period_analysis("bad", evidence, "monthly") == []

    more_evidence = evidence + [
        {"ref": f"T00{index}", "project": "kvm",
         "subject": f"Evidence {index}",
         "url": f"https://trusted.example/{index}"}
        for index in range(4, 7)
    ]
    many = [{
        "topic": f"主题 {index}", "progress": "有明确关联进展。",
        "unresolved": "仍有待定事项。",
        "refs": [f"T00{index}", f"T00{index + 1}"],
    } for index in range(1, 6)]
    assert len(report._sanitize_period_analysis(
        many, more_evidence, "weekly"
    )) == 3
    assert len(report._sanitize_period_analysis(
        many, more_evidence, "monthly"
    )) == 4


def test_sanitize_uses_evidence_architecture_and_prioritizes_focus():
    evidence = [
        {"ref": "T001", "project": "kvm", "subject": "generic", "url": "u1",
         "time": "2026-07-12", "state": "", "topic": "", "architectures": []},
        {"ref": "T002", "project": "kvm", "subject": "x86", "url": "u2",
         "time": "2026-07-12", "state": "", "topic": "", "architectures": ["x86"]},
    ]
    _, sections = report._sanitize([], [{"items": [
        {"ref": "T001", "title": "generic"}, {"ref": "T002", "title": "x86"},
    ]}], evidence)
    assert [item["ref"] for item in sections[1]["items"]] == ["T002", "T001"]
    assert sections[1]["items"][0]["architectures"] == ["x86"]


def test_legacy_limit_keeps_project_coverage_and_focus_architectures():
    sections = [
        {"key": "qemu", "items": [
            {"ref": "T001", "architectures": []},
            {"ref": "T009", "architectures": ["x86"]},
        ]},
        {"key": "libvirt", "items": [{"ref": "T002", "architectures": []}]},
        {"key": "kvm", "items": [
            {"ref": "T003", "architectures": []},
            {"ref": "T010", "architectures": ["Arm"]},
        ]},
    ]
    limited = report._legacy_limit(sections, 4)
    refs = {item["ref"] for section in limited for item in section["items"]}
    assert {"T001", "T002", "T003"}.issubset(refs)
    assert refs.intersection({"T009", "T010"})
    assert sum(len(section["items"]) for section in limited) == 4
    assert report.LEGACY_ITEM_LIMIT["daily"] == 30


def test_enrich_architectures_upgrades_old_report_content():
    content = {
        "period": "daily",
        "top_threads": [{"ref": "T001", "subject": "KVM: arm64: GIC fix"}],
        "overview": [
            {"project": "Libvirt"}, {"project": "QEMU"}, {"project": "KVM"},
        ],
        "sections": [
            {"key": "libvirt", "items": []},
            {"key": "qemu", "items": []},
            {"key": "kvm", "items": [{"ref": "T001", "architectures": []}]},
        ],
    }
    enriched = report.enrich_architectures(content)
    assert enriched["top_threads"][0]["architectures"] == ["Arm"]
    assert [item["project"] for item in enriched["overview"]] == [
        "QEMU", "KVM", "Libvirt",
    ]
    assert [section["key"] for section in enriched["sections"]] == [
        "qemu", "kvm", "libvirt",
    ]
    assert enriched["sections"][1]["items"][0]["architectures"] == ["Arm"]


def test_enrich_report_completes_or_drops_empty_watchlist_reasons():
    content = {
        "period": "weekly",
        "top_threads": [],
        "watchlist": [
            {"project": "QEMU", "topic": "migration fast snapshot load", "reason": ""},
            {"project": "KVM", "topic": "unmatched topic", "reason": ""},
        ],
        "sections": [{"key": "qemu", "name": "QEMU", "items": [{
            "ref": "T001", "title": "migration: 实现快照快速加载",
            "original_title": "[PATCH v4] migration: fast snapshot load",
            "summary": "仅加载设备状态，RAM 页按需加载",
            "status": "评审中", "architectures": ["ARM"], "category": "feature",
        }]}],
    }

    enriched = report.enrich_architectures(content)

    assert enriched["sections"][0]["items"][0]["architectures"] == ["Arm"]
    assert enriched["watchlist"] == [{
        "project": "QEMU",
        "topic": "migration fast snapshot load",
        "reason": "仅加载设备状态，RAM 页按需加载。当前状态为评审中，后续版本与评审结论值得观察。",
    }]


def test_about_page_and_architecture_badge_render():
    config = Config()
    assert {config.llm.daily_model, config.llm.weekly_model,
            config.llm.monthly_model} == {"deepseek-flash"}
    about = html_render.render_about_html(config)
    assert "<title>关于 - virt-report</title>" in about
    assert "KVM Forum" in about
    assert "AI 模型更新" not in about and "DeepSeek-V4" not in about
    assert 'href="mailto:taifu@taifua.com"' in about
    assert "摘要偏差、分类错误、链接失效或其他问题" in about
    assert "线上站点使用百度统计了解总体访问情况" not in about
    assert "项目源码及自行部署默认不包含访问统计" not in about
    navs = {nav.attrs.get("class"): nav for nav in Document(about).root.find("nav")}
    assert [(a.text(), a.attrs["href"]) for a in navs["about-actions"].find("a")] == [
        ("虚拟化原理文章", "mechanisms.html"),
        ("虚拟化论文清单", "conference-papers.html"),
        ("社区活动趋势", "activity.html"),
    ]
    assert {"专题", "KVM Forum", "学术研究", "版本演进"} <= {a.text() for a in navs["main-nav"].find("a")}
    assert about.index('class="about-contact"') < about.index('class="about-actions"') < about.index('class="about-sections"')
    assert "<h2>版本记录</h2>" not in about
    assert "会议内容与检索" not in about
    assert '<details class="about-updates" open>' in about
    assert '<summary><h2>更新记录</h2></summary>' in about
    updates = about.split('<details class="about-updates" open>', 1)[1].split("</details>", 1)[0]
    assert "RSS 订阅" not in updates and "数据来源" not in updates
    items = Document(updates).root.find("li")
    dates = [item.find("time")[0].attrs["datetime"] for item in items]
    assert dates == sorted(dates, reverse=True)
    by_date = dict(zip(dates, items, strict=True))
    assert by_date["2026-12-12"].find("h3")[0].text() == "技术研究"
    assert by_date["2026-11-24"].find("h3")[0].text() == "业界动态"
    assert "原始来源" in by_date["2026-11-24"].text()
    assert by_date["2026-10-13"].find("h3")[0].text() == "虚拟化原理讲解"
    assert "交互演示" in by_date["2026-10-13"].find("p")[0].text()
    assert "原理讲解与交互演示" not in updates
    assert by_date["2026-09-05"].find("h3")[0].text() == "版本演进"
    assert "KVM 按 Linux 内核版本列出" in by_date["2026-09-05"].text()
    assert "收录会议" not in about and "USENIX Security" not in about
    assert "关注会议" not in about
    assert "KVM Forum" in by_date["2026-08-01"].text()
    assert "RSS 订阅" in about
    assert 'href="feed.xml"><span>全部报告</span><small>三类报告 · 最近 50 份</small>' in about
    assert 'href="daily/feed.xml"><span>日报</span><small>最近 30 期</small>' in about
    assert 'href="weekly/feed.xml"><span>周报</span><small>最近 26 期</small>' in about
    assert 'href="monthly/feed.xml"><span>月报</span><small>最近 24 期</small>' in about
    assert 'topics/security/feed.xml' not in about
    assert "RSS 提供近期报告更新，完整历史请查看对应报告归档" in about
    assert "漏洞告警源" not in about
    footer = about.split('<footer class="site-foot">', 1)[1].split("</footer>", 1)[0]
    assert ">RSS</a>" not in footer
    homepage, repo = Document(footer).root.find("a")
    assert (homepage.text(), homepage.attrs["href"]) == ("virt-report", "https://taifua.com/")
    assert (repo.attrs["aria-label"], repo.attrs["href"]) == ("GitHub 仓库", "https://github.com/taifuer/virt_report")
    assert footer.index("虚拟化动态") < footer.index('class="foot-github"')
    assert repo.find("img")[0].attrs["alt"] == ""
    assert all(a.attrs["target"] == "_blank" and "noopener" in a.attrs["rel"] for a in (homepage, repo))
    assert "运行状态" not in footer and "metrics.html" not in footer
    assert "虚拟化动态。" not in footer
    assert footer.count("<span") == 1
    assert ".foot-brand{display:flex;align-items:center;" in _site_css()
    assert ".foot-row a{white-space:nowrap}" in _site_css()
    assert ".about-hero header>p+p{margin-top:6px}" in _site_css()
    assert ".about-hero header>.about-contact{margin-top" not in _site_css()
    content = {
        "period": "daily", "period_key": "2026-07-12", "label": "2026-07-12",
        "headline": "", "fallback": False, "model": "test", "timezone": "Asia/Shanghai",
        "llm_usage": {"total_tokens": 12345},
        "window": {"start": "2026-07-11T16:00:00Z", "end": "2026-07-12T16:00:00Z"},
        "stats": {"total_threads": 1, "total_items": 1, "ml_patches": 1,
                  "ml_rfc": 0, "gl_issues_opened": 0, "gl_mrs_merged": 0,
                  "by_project": {"kvm": 1}},
        "overview": [{"project": "KVM", "summary": "x86 update"}], "watchlist": [],
        "sections": [{"key": "kvm", "name": "KVM", "items": [{
            "title": "x86 update", "url": "https://example.com", "architectures": ["x86"],
            "tag": "KVM", "status": "评审中", "source": "KVM 邮件列表", "time": "2026-07-12",
            "summary": "summary", "impact": "impact", "original_title": "",
        }]}],
    }
    page = html_render.render_report_html(Config(), content)
    assert "<title>2026-07-12 日报 - virt-report</title>" in page
    report_footer, = Document(page).root.find("footer")
    assert [a.attrs["href"] for a in report_footer.find("a")] == [
        "https://taifua.com/", "https://github.com/taifuer/virt_report"]
    assert 'class="dyn focus-arch"' in page
    assert 'class="tag arch focus">x86' in page
    assert '<div class="d-actions"><span class="tag kind-other">' in page
    assert '<div class="d-meta"><span class="tag arch focus">x86' in page
    assert 'data-item-filter="x86"' in page and 'data-item-filter="bug"' in page
    assert page.index('data-item-filter="feature"') < page.index('data-item-filter="x86"')
    assert 'data-item-filter="Arm">Arm</button>' in page
    assert 'data-architectures="x86"' in page
    assert "12,345 tokens" not in page
    assert "↗" not in page
    assert 'name="color-scheme" content="light"' in page
    assert "theme-toggle" not in page
    assert "prefers-color-scheme:dark" not in page
    css = _site_css()
    assert ".report-hero:before" not in css
    assert ".sec-title>span:first-child:before" not in css
    assert ".dyn.focus-arch{border-left" not in css
    assert "border-left:3px solid var(--brand)" not in css
    old_weekly = dict(content, period="weekly", period_key="2026-W28",
                      label="2026 年第 28 周")
    assert 'id="period-analysis"' not in html_render.render_report_html(
        Config(), old_weekly
    )
    weekly = dict(content, period="weekly", period_key="2026-W28",
                  label="2026 年第 28 周", period_analysis=[{
                      "topic": "机密计算内存链路",
                      "progress": "KVM 与 QEMU 的相关接口同步推进。",
                      "unresolved": "内存转换接口仍在评审。",
                      "evidence": [{
                          "ref": "T001", "project": "KVM",
                          "title": "guest_memfd 原位转换",
                          "url": "https://trusted.example/kvm",
                      }, {
                          "ref": "T002", "project": "QEMU",
                          "title": "RME Realm 支持",
                          "url": "https://trusted.example/qemu",
                      }],
                  }])
    weekly_page = html_render.render_report_html(Config(), weekly)
    assert "<title>2026 年第 28 周周报 - virt-report</title>" in weekly_page
    assert ('<h1 class="title weekly-title"><span>2026 年第 28 周</span>'
            '<span class="weekly-range">7.6–7.12</span></h1>') in weekly_page
    assert "（7.6–7.12） 社区动态</h1>" not in weekly_page
    assert '<section class="report-section" id="period-analysis">' in weekly_page
    assert weekly_page.index('id="overview"') < weekly_page.index(
        'id="stats"') < weekly_page.index('id="period-analysis"')
    assert "技术脉络" not in weekly_page
    assert "进展" in weekly_page and "本期变化：" in weekly_page
    assert "讨论中：" in weekly_page and "guest_memfd 原位转换" in weekly_page
    assert 'href="https://trusted.example/kvm"' in weekly_page
    assert '<a href="#period-analysis">进展' in weekly_page
    analysis_html = weekly_page.split('id="period-analysis"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "<details" not in analysis_html

    monthly = dict(weekly, period="monthly", period_key="2026-07",
                   label="2026 年 7 月")
    monthly_page = html_render.render_report_html(Config(), monthly)
    assert "<title>2026 年 7 月月报 - virt-report</title>" in monthly_page
    assert 'id="period-analysis"' in monthly_page

    daily_with_analysis = dict(content, period_analysis=weekly["period_analysis"])
    daily_page = html_render.render_report_html(Config(), daily_with_analysis)
    assert 'id="period-analysis"' not in daily_page
    assert 'href="#period-analysis"' not in daily_page


def test_weekly_progress_replaces_duplicate_watchlist():
    content = {
        "period": "weekly", "period_key": "2026-W28",
        "label": "2026 年第 28 周", "headline": "", "fallback": False,
        "model": "test", "timezone": "Asia/Shanghai",
        "stats": {"total_threads": 1, "total_items": 1, "ml_patches": 1,
                  "ml_rfc": 0, "gl_issues_opened": 0, "gl_mrs_merged": 0},
        "overview": [{"project": "KVM", "summary": "本周概览"}],
        "watchlist": [{"project": "KVM", "topic": "重复主题",
                       "reason": "后续值得观察。"}],
        "period_analysis": [{
            "topic": "重复主题", "progress": "本周已有推进。",
            "unresolved": "接口仍在讨论。", "evidence": [],
        }],
        "sections": [],
    }
    page = html_render.render_report_html(Config(), content)
    assert 'id="period-analysis"' in page
    assert 'id="watchlist"' not in page
    assert 'href="#watchlist"' not in page


def test_report_items_link_to_matching_topics():
    content = {
        "period": "daily", "period_key": "2026-08-01",
        "overview": [], "watchlist": [], "top_threads": [],
        "sections": [{"key": "qemu", "name": "QEMU", "items": [{
            "ref": "T001", "title": "Improve live migration with multifd",
            "original_title": "", "architectures": [], "category": "feature",
        }]}],
    }
    enriched = report.enrich_architectures(content)
    assert enriched["sections"][0]["items"][0]["topic_links"] == [{
        "key": "migration", "name": "热迁移",
    }]


def test_index_context_applies_home_report_limits(tmp_db):
    for index in range(1, 21):
        for period, key in (
            ("daily", f"2026-07-{index:02d}"),
            ("weekly", f"2026-W{index:02d}"),
            ("monthly", f"{2025 + (index - 1) // 12}-{(index - 1) % 12 + 1:02d}"),
        ):
            db.save_report(tmp_db, period, key, {"period": period, "period_key": key},
                           "Asia/Shanghai", item_count=1, model="test")
    context = web_server._index_context(tmp_db)
    assert len(context["daily"]) == 15
    assert len(context["weekly"]) == 9
    assert len(context["monthly"]) == 6
    assert context["daily"][0]["period_key"] == "2026-07-20"
    assert context["weekly"][-1]["period_key"] == "2026-W12"
    assert context["monthly"][-1]["period_key"] == "2026-03"
    assert context["archive"]["views"]["daily"]["initial"] == "2026-07"
    assert len(context["archive"]["daily"]) == 20
    assert len(context["archive"]["weekly"]) == 20
    assert len(context["archive"]["monthly"]) == 20


def test_readiness_reports_missing_and_fresh_sources(tmp_db):
    config = Config(sources=Sources(mailing_lists=[
        MailingListSource("qemu-devel", "mbox", "https://example.test"),
    ]))
    assert web_server._readiness(tmp_db, config)["status"] == "degraded"
    db.record_fetch_run(
        tmp_db, source="ml", project="qemu-devel", started_at=db.now_utc_iso(),
        success=True, complete=True, new_count=0,
        requested_since="2026-07-14T00:00:00Z",
    )
    payload = web_server._readiness(tmp_db, config)
    assert payload["status"] == "degraded"
    for period, state in payload["reports"].items():
        db.save_report(tmp_db, period, state["expected_key"], {
            "period": period, "period_key": state["expected_key"], "fallback": False,
        }, config.timezone, model="test")
    payload = web_server._readiness(tmp_db, config)
    assert payload["status"] == "ok"
    assert payload["sources"][0]["fresh"] is True


@pytest.mark.parametrize("optional_state", ["missing", "failed", "partial", "stale"])
def test_optional_feeds_keep_failures_visible_without_blocking_readiness(tmp_db, optional_state):
    config = Config(sources=Sources(mailing_lists=[
        MailingListSource("qemu-devel", "mbox", "https://example.test"),
        MailingListSource("virtio-dev", "lore_git", "https://example.test/git/0.git", required=False),
    ]))
    db.record_fetch_run(tmp_db, source="ml", project="qemu-devel", started_at=db.now_utc_iso(),
                        success=True, complete=True, new_count=0, requested_since=None)
    if optional_state != "missing":
        db.record_fetch_run(tmp_db, source="ml", project="virtio-dev", started_at=db.now_utc_iso(),
                            success=optional_state != "failed", complete=optional_state == "stale",
                            new_count=0, requested_since=None,
                            error="HTTP 403" if optional_state == "failed" else None)
        if optional_state == "stale":
            tmp_db.execute("UPDATE fetch_runs SET finished_at='2000-01-01T00:00:00Z' "
                           "WHERE project='virtio-dev'")
            tmp_db.commit()
    payload = web_server._readiness(tmp_db, config)
    assert payload["status"] == "degraded"  # Required reports are still missing.
    for period, state in payload["reports"].items():
        db.save_report(tmp_db, period, state["expected_key"], {
            "period": period, "period_key": state["expected_key"], "fallback": False,
        }, config.timezone, model="test")
    payload = web_server._readiness(tmp_db, config)
    assert payload["status"] == "ok"
    optional = next(source for source in payload["sources"] if source["project"] == "virtio-dev")
    assert optional["fresh"] is False and optional["required"] is False
    if optional_state == "failed":
        assert optional["error"] == "HTTP 403"
    config.sources.mailing_lists[1].required = True
    assert web_server._readiness(tmp_db, config)["status"] == "degraded"


def test_home_has_daily_weekly_monthly_archive_tabs():
    context = {
        "daily": [], "weekly": [], "monthly": [], "rendered_months": {"2026-07"},
        "cal": html_render.build_calendar("2026-07", set()),
    }
    page = html_render.render_index_html(Config(), context)
    assert page.count("data-archive-tab=") == 3
    assert "home-toolbar" not in page
    assert "index-2026-07.html" not in page
    assert "daily/index.html" in page
    assert "topics.html" in page
    assert page.count("data-home-report-tab=") == 3
    assert "home-version-link" not in page
    assert 'href="versions.html"' in page.split('</header>', 1)[0]
    assert 'href="versions.html"' not in page.split('<main', 1)[1]


def test_archive_and_topic_pages_render(tmp_db):
    archive = html_render.render_archive_html(Config(), "daily", [{
        "period_key": "2026-07-13", "item_count": 18,
        "model": "deepseek-v4-flash", "generated_at": "2026-07-14T00:00:00Z",
    }])
    assert "2026-07-13.html" in archive
    _insert(tmp_db, "topic-1", subject="Reduce live migration downtime with zero-copy",
            url="https://example.org/topic-1")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W28", ["https://example.org/topic-1"])
    groups = topics.build_topic_groups(tmp_db)
    page = html_render.render_topics_html(Config(), groups)
    assert "<title>社区专题 - virt-report</title>" in page
    assert [group["key"] for group in groups] == [
        "migration", "live-upgrade", "hotplug", "performance", "lifecycle",
        "vfio", "virtio", "confidential", "security",
    ]
    assert 'id="security" data-topic-group' not in page
    assert 'href="#security"' not in page
    assert ('aria-controls="topic-group-content-migration">热迁移</button>' in page
            and 'id="topic-group-content-migration" class="topic-group-content" '
                'data-topic-group-content>' in page)
    assert "热迁移" in page
    assert "资源与性能" in page
    assert page.count('href="https://example.org/topic-1"') == 1
    assert topics.build_topic_detail(tmp_db, "performance")["items"][0]["url"] == "https://example.org/topic-1"


def test_topic_snapshot_serves_overview_and_detail_without_recompute(tmp_db, monkeypatch):
    _insert(tmp_db, "snapshot-topic", subject="Improve live migration performance",
            url="https://example.org/snapshot-topic")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W28", [
        "https://example.org/snapshot-topic",
    ])
    counts = topics.refresh_topic_snapshots(tmp_db)
    assert counts["migration"] == 1
    assert tmp_db.execute("SELECT COUNT(*) FROM topic_snapshots").fetchone()[0] == len(
        topics.TOPIC_RULES
    )

    def fail_recompute(_conn):
        raise AssertionError("Web request must not recompute topic snapshots")

    monkeypatch.setattr(topics, "_compute_topic_payloads", fail_recompute)
    groups = topics.build_topic_groups(tmp_db, allow_rebuild=False)
    migration = next(group for group in groups if group["key"] == "migration")
    assert migration["total"] == 1
    assert "report_mentions" not in migration["items"][0]
    detail = topics.build_topic_detail(
        tmp_db, "migration", page=1, per_page=10, allow_rebuild=False,
    )
    assert detail["total"] == 1
    assert detail["items"][0]["url"] == "https://example.org/snapshot-topic"


def test_topic_request_does_not_rebuild_when_snapshot_is_missing(tmp_db, monkeypatch):
    def fail_recompute(_conn):
        raise AssertionError("Request path attempted an offline rebuild")

    monkeypatch.setattr(topics, "_compute_topic_payloads", fail_recompute)
    assert topics.build_topic_groups(tmp_db, allow_rebuild=False) is None
    assert topics.build_topic_detail(
        tmp_db, "migration", allow_rebuild=False,
    ) is None


@pytest.mark.parametrize("period,key,title", [
    ("daily", "2026-12-03", "2026 年 12 月 3 日"),
    ("weekly", "2026-W50", "2026 年第 50 周"),
    ("monthly", "2026-11", "2026 年 11 月"),
])
def test_issue_title_is_shared_across_home_archive_and_report(period, key, title):
    row = {"period_key": key, "item_count": 1, "model": "test"}
    cfg = Config()
    home = html_render.render_index_html(cfg, {period: [row]})
    archive = html_render.render_archive_html(cfg, period, [row])
    detail = html_render.render_report_html(cfg, dict(row, period=period, stats={}, sections=[]))
    assert f'class="r-title">{title}</div>' in home
    assert f'href="{period}/{key}.html"' in home
    assert f'href="{key}.html"' in archive
    assert title in archive and title in detail.partition("<h1")[2].partition("</h1>")[0]
    assert "1 条精选" in home and "1 条精选" in archive


def test_report_generated_date_uses_site_timezone():
    report_row = {
        "period_key": "2026-07-15", "item_count": 29,
        "model": "deepseek-v4-flash",
        "generated_at": "2026-07-15T16:16:05Z",
    }
    archive = html_render.render_archive_html(Config(), "daily", [report_row])
    assert "<title>社区日报 - virt-report</title>" in archive
    assert "2026-07-16 生成" in archive
    assert "2026-07-15 生成" not in archive
    context = {
        "daily": [report_row], "weekly": [], "monthly": [],
        "cal": html_render.build_calendar("2026-07", {"2026-07-15"}),
    }
    home = html_render.render_index_html(Config(), context)
    assert "<title>virt-report - 虚拟化动态</title>" in home
    assert "2026-07-16 生成" in home
    assert "2026-07-15 生成" not in home
    assert '<span class="brand-sub">虚拟化动态</span>' in home
    assert 'class="mobile-search-icon " aria-label="搜索" title="搜索"' in home
    assert (f'<img class="brand-mark" src="assets/brand-mark.png?v='
            f'{html_render.ASSET_VERSION}" alt="" '
            'width="31" height="31"><span>virt-report</span></a><span class="brand-sub">'
            '虚拟化动态</span>') in home
    assert (f'<link rel="shortcut icon" href="favicon.ico?v='
            f'{html_render.ASSET_VERSION}">') in home
    assert (f'<link rel="icon" type="image/png" sizes="32x32" '
            f'href="favicon-32.png?v={html_render.ASSET_VERSION}">') in home
    assert ('<div class="report-card-top"><div class="r-title">2026 年 7 月 15 日</div>'
            '<span class="type">日报</span></div>') in home
    css = _site_css()
    assert ".report-card-top{display:flex;align-items:flex-start" in css
    assert ".report-card .type{flex:0 0 auto;padding-top:1px;color:var(--brand);font-size:12px" in css
    assert ".brand-sub{display:none}" not in css
    assert "@media(max-width:620px)" in css
    assert (".brand-mark{position:absolute;left:0;top:50%;"
            "transform:translateY(-50%);width:28px;height:28px}" in css)
    assert ".mobile-head-tools,.mobile-search-icon,.site-menu-toggle{display:none}" in css
    assert (".main-nav .nav-search-icon{display:grid;width:34px;height:34px;"
            "place-items:center;padding:0;margin-left:1px;"
            "border:1px solid var(--line-soft);background:var(--surface-2)" in css)
    assert (".mobile-search-icon,.site-menu-toggle{display:flex;flex:0 0 40px;"
            "width:40px;height:40px;align-items:center;justify-content:center;"
            "border:1px solid var(--line-soft);border-radius:9px;"
            "background:var(--surface-2)" in css)
    assert '.site-head.menu-ready .head-actions:not(.is-open){display:none}' in css
    assert 'data-site-menu-toggle aria-label="展开主菜单" aria-expanded="false"' in home
    assert '.main-nav{order:3' not in css
    assert ".main-nav .nav-search-icon{display:none}" in css
    assert "select:not([multiple]){-webkit-appearance:none;appearance:none" in css
    assert "background-position:right 11px center" in css
    assert "select:not([multiple]):focus-visible{border-color:var(--brand)" in css
    assert "select:not([multiple]):disabled{background-color:var(--surface-2)" in css
    assert "select:not([multiple]){min-height:42px}" in css
    assert ".pagination .pagination-button{min-height:42px}" in css
    assert (f'<link rel="stylesheet" href="assets/site.css?v='
            f'{html_render.ASSET_VERSION}">') in home
    assert (f'<script defer src="assets/site.js?v={html_render.ASSET_VERSION}"></script>'
            in home)
    assert home.count('data-back-to-top') == 1
    assert ('class="back-to-top" type="button" data-back-to-top '
            'aria-label="返回顶部" title="返回顶部"') in home
    assert ('<svg viewBox="0 0 20 20" width="18" height="18" fill="none">'
            in home)
    report_page = html_render.render_report_html(Config(), {
            "period": "daily", "period_key": "2026-07-15",
            "label": "2026-07-15", "headline": "", "fallback": False,
            "model": "test", "timezone": "Asia/Shanghai",
            "window": {}, "stats": {}, "overview": [], "watchlist": [],
            "sections": [],
        })
    assert report_page.count('data-back-to-top') == 1
    assert 'class="back-top"' not in report_page
    assets = (html_render.ASSETS_DIR / "site.js").read_text(encoding="utf-8")
    assert "[data-back-to-top]" in assets
    assert ("document.documentElement.scrollHeight-window.innerHeight" in
            assets)
    assert "const longPage=scrollRange>0" in assets
    assert ("Math.min(Math.max(480,window.innerHeight*.75),scrollRange*.6)" in
            assets)
    assert "requestAnimationFrame(drawBackToTop)" in assets
    assert "document.querySelector('.site-foot')" in assets
    assert "Math.min(footerRect.height,window.innerHeight-footerRect.top)" in assets
    assert "--footer-offset" in assets
    assert "window.scrollTo({top:0,behavior:" in assets
    assert "prefers-reduced-motion:reduce" in assets
    assert "new ResizeObserver(requestBackToTopDraw).observe(document.body)" in assets
    assert ".back-to-top.is-visible{" in css
    assert ".back-to-top>span{display:grid;width:40px;height:40px" in css
    assert "border-radius:11px" in css
    assert "var(--footer-offset)" in css
    assert "--back-to-top-bottom:80px" in css
    assert "calc((100% - 1180px)/2 - 64px)" in css
    assert "max(calc(16px + env(safe-area-inset-right,0px))" in css
    assert "max(var(--back-to-top-bottom),calc(16px + var(--footer-offset)))" in css
    assert "@media(max-width:700px){.back-to-top{--back-to-top-bottom:60px}}" in css
    assert "safe-area-inset-bottom" in css
    assert "<style>" not in home


def test_brand_assets_export_with_static_site(tmp_path):
    html_render.export_brand_assets(tmp_path)
    mark = tmp_path / "assets" / "brand-mark.png"
    assert mark.read_bytes() == (
        html_render.ASSETS_DIR / "brand-mark.png"
    ).read_bytes()
    # The raster-first mark retains subtle perspective shading while staying small.
    assert mark.stat().st_size < 48_000
    for filename in ("site.css", "site.js", "github-mark.svg"):
        exported = tmp_path / "assets" / filename
        assert exported.read_bytes() == (html_render.ASSETS_DIR / filename).read_bytes()
    assert (tmp_path / "favicon-32.png").stat().st_size < 3_000
    assert (tmp_path / "favicon.ico").stat().st_size < 8_000


def test_dynamic_footer_serves_the_versioned_repository_icon():
    handler = object.__new__(web_server.make_handler(Config()))
    handler.path = f"/assets/github-mark.svg?v={html_render.ASSET_VERSION}"
    handler.headers = {}
    responses = []
    handler._send = lambda status, body, head, mime, **kw: responses.append((status, mime, body))
    handler._dispatch(head_only=False)
    assert responses == [(200, "image/svg+xml", (html_render.ASSETS_DIR / "github-mark.svg").read_bytes())]


def test_weekly_range_is_local_inclusive_natural_week():
    value = html_render._period_range("weekly", "2026-W28", "Asia/Shanghai")
    assert value["name"] == "2026 年第 28 周"
    assert value["label"] == "2026 年第 28 周（7.6–7.12）"
    assert value["full"] == "2026-07-06 至 2026-07-12"
    archive = html_render.render_archive_html(Config(), "weekly", [{
        "period_key": "2026-W28", "item_count": 27, "model": "test",
        "generated_at": "2026-07-13T00:00:00Z",
    }])
    assert 'class="archive-key weekly-key">2026 年第 28 周（7.6–7.12）' in archive


def test_archive_and_topic_detail_offer_pagination_over_ten_items(tmp_db):
    reports = [{
        "period_key": f"2026-07-{day:02d}", "item_count": 20,
        "model": "test", "generated_at": "2026-07-14T00:00:00Z",
    } for day in range(1, 12)]
    archive = html_render.render_archive_html(Config(), "daily", reports)
    assert 'data-pager data-default-size="10"><div class="archive-table">' in archive
    assert 'class="pagination"' in archive
    assert archive.count("data-page-item href") == 11
    assert archive.count("data-page-item href=\"2026-07-") == 11
    archive_rows = archive.split('class="archive-table">', 1)[1].split('</div>', 1)[0]
    assert archive_rows.count(" hidden") == 1
    assert '<option value="30">30</option>' in archive

    for index in range(11):
        _insert(tmp_db, f"migration-{index}", subject=f"migration: {index}",
                url=f"https://example.org/migration/{index}")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W28", [
        f"https://example.org/migration/{index}" for index in range(11)
    ])
    groups = topics.build_topic_groups(tmp_db)
    page = html_render.render_topics_html(Config(), groups)
    migration = next(group for group in groups if group["key"] == "migration")
    assert migration["total"] == 11
    assert migration["featured_count"] == 4
    assert "汇总 11 · 近期 0" in page
    assert ">查看全部条目</a>" in page
    assert 'aria-label="查看热迁移全部条目"' in page
    assert "查看相关研究" not in page and "内部索引" not in page
    assert "topics/migration/" in page
    detail = topics.build_topic_detail(tmp_db, "migration", page=2, per_page=10)
    assert detail["page"] == 2 and detail["pages"] == 2
    assert len(detail["items"]) == 1
    detail_page = html_render.render_topic_detail_html(Config(), detail)
    assert "<title>热迁移 - virt-report</title>" in detail_page
    assert "2 / 2" in detail_page
    assert 'data-pagination-server data-pagination-anchor="topic-list"' in detail_page
    assert '<option value="10" selected>10</option>' in detail_page
    assert 'page=1#topic-list">上一页</a>' in detail_page

    default_detail = topics.build_topic_detail(tmp_db, "migration")
    assert default_detail["per_page"] == 10
    assert default_detail["pages"] == 2
    assert len(default_detail["items"]) == 10
    assert topics.build_topic_detail(tmp_db, "migration", per_page=999)["per_page"] == 10

    assets = (html_render.ASSETS_DIR / "site.js").read_text(encoding="utf-8")
    assert "[data-topic-group]" in assets and "aria-expanded" in assets
    assert "[data-topic-nav]" in assets and "link.addEventListener('click'" in assets
    assert "hashchange" in assets and "expandTopicHash(window.location.hash)" in assets


def test_topic_assignment_requires_evidence_about_the_item_itself(tmp_db):
    _insert(tmp_db, "regression", mid="regression", subject="virtio: live migration fails with vring.num",
            url="https://e/regression")
    _insert(tmp_db, "reply", mid="reply", irt="regression", subject="Re: virtio: live migration fails with vring.num")
    tmp_db.execute("UPDATE items SET body_excerpt='Differing fixes for CVE-2026-50626 caused this.'")
    tmp_db.execute("UPDATE items SET body_excerpt='CVE: CVE-2026-22222' WHERE native_id='reply'")
    _insert(tmp_db, "direct", subject="pcie: block DMA access to ECAM", url="https://e/direct")
    tmp_db.execute("UPDATE items SET body_excerpt='CVE: CVE-2026-144214' WHERE native_id='direct'")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W28", ["https://e/regression", "https://e/direct"])
    topics.refresh_topic_snapshots(tmp_db)
    security, = topics.build_topic_detail(tmp_db, "security")["items"]
    assert security["cve_ids"] == ["CVE-2026-144214"]
    migration, = topics.build_topic_detail(tmp_db, "migration")["items"]
    assert not migration["cve_ids"]
    assert topics.classify_item({"title": "VFIO: live update support"}) == ["live-upgrade"]
    assert topics.classify_item({"title": "vfio/pci: Implement SR-IOV support"}) == ["vfio"]
    assert topics.classify_item({"title": "KVM: Add TDX support"}) == ["confidential"]
    for title in ("restore guest registers", "host shutdown", "restore PCI device state", "daemon startup"):
        assert "lifecycle" not in topics.classify_item({"title": title})
    for title in ("nVMX: Windows 11 with nested Hyper-V fails to boot",
                  "ACPI boot failure w/ microvm and precisely 2048 MB of memory"):
        assert "lifecycle" in topics.classify_item({"title": title})


def test_topic_unpublished_defects_require_direct_impact_or_identifier(tmp_db):
    for key, title in [
        ("unrelated", "qemu: double free in parser"),
        ("boundary", "guest-triggered host use-after-free in device cleanup"),
        ("label", "[Security][High] QEMU: double free in UEFI device"),
        ("roundup", "[Stable-11.1.3 00/73] Patch Round-up CVE-2026-12345"),
        ("variant", "qemu: buffer overflow (CVE-2024-6519 defect class, unfixed device)"),
    ]:
        _insert(tmp_db, key, subject=title, url=f"https://e/{key}")
    threads.rebuild_threads(tmp_db)
    topics.refresh_topic_snapshots(tmp_db)
    recent = topics.build_topic_detail(tmp_db, "security", scope="recent")["items"]
    assert {item["url"] for item in recent} == {"https://e/boundary", "https://e/label"}


def test_topic_repeated_revision_number_does_not_split_later_revisions():
    entries = [
        dict(title=f"[PATCH net-next v{v} 0/3] vsock/virtio: reduce RX per-packet socket overhead",
             author="author@example.org", url=f"https://e/{i}", project="KVM", report_mentions=[],
             status="评审中", thread_key=str(i), activity_at="2026-12-08")
        for i, v in enumerate([4, 5, 5, 6, 7, 8, 9])
    ]
    items = topics._merge_series(entries, "资源与性能")
    assert sorted(item["series_count"] for item in items) == [1, 1, 1, 4]
    current, = [item for item in items if item["series_version"] == 9]
    assert [r["version"] for r in current["earlier_revisions"]] == [8, 7, 6]


def test_security_topic_requires_raw_evidence_and_strict_cve(tmp_db):
    _insert(tmp_db, "cve", subject="KVM: fix CVE-2026-46113 use-after-free",
            url="https://example.org/cve")
    _insert(tmp_db, "placeholder", subject="QEMU: CVE-2026-XXXX placeholder",
            url="https://example.org/placeholder")
    _insert(tmp_db, "cca", subject="KVM: arm64: add Arm CCA support",
            url="https://example.org/cca")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W28", [
        "https://example.org/cve", "https://example.org/placeholder",
        "https://example.org/cca",
    ])
    assert topics.sync_topic_index(tmp_db) == 3
    assert topics.sync_topic_index(tmp_db) == 0
    security = next(group for group in topics.build_topic_groups(tmp_db)
                    if group["key"] == "security")
    by_title = {item["title"]: item for item in security["items"]}
    assert by_title["KVM: fix CVE-2026-46113 use-after-free"]["cve_ids"] == [
        "CVE-2026-46113"
    ]
    assert "QEMU: CVE-2026-XXXX placeholder" not in by_title
    assert "KVM: arm64: add Arm CCA support" not in by_title
    assert security["raw_total"] == 1
    assert security["curated_count"] == 1
    assert tmp_db.execute(
        "SELECT COUNT(*) FROM topic_entries WHERE topic_key='confidential' "
        "AND security_type='enhancement'"
    ).fetchone()[0] == 1


def test_security_topic_does_not_treat_generic_patch_replies_as_defects(tmp_db):
    _insert(tmp_db, "rmm", subject="firmware: arm_rmm: Add RMM v2.0 support")
    _insert(tmp_db, "memfd", subject="KVM: guest_memfd cleanups")
    _insert(tmp_db, "nsvm", subject="KVM: x86: optimize nSVM TLB flushes")
    _insert(tmp_db, "oob", subject="QEMU: fix out-of-bounds access", url="https://e/oob")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W28", ["u", "https://e/oob"])
    security = next(group for group in topics.build_topic_groups(tmp_db)
                    if group["key"] == "security")
    by_title = {item["title"]: item for item in security["items"]}
    assert "firmware: arm_rmm: Add RMM v2.0 support" not in by_title
    assert "KVM: guest_memfd cleanups" not in by_title
    assert "KVM: x86: optimize nSVM TLB flushes" not in by_title
    assert by_title["QEMU: fix out-of-bounds access"]["security_type"] == "defect"


def test_security_topic_excludes_enhancements_but_keeps_internal_index(tmp_db):
    _insert(tmp_db, "cve-feed", subject="KVM: CVE-2026-46113 use-after-free",
            url="https://e/cve", created="2026-07-20T00:00:00Z")
    _insert(tmp_db, "cca-feed", subject="KVM: arm64: add Arm CCA support",
            url="https://e/cca", created="2026-07-20T00:00:00Z")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "daily", "2026-07-20", [
        "https://e/cve", "https://e/cca",
    ])
    detail = topics.build_topic_detail(
        tmp_db, "security", page=1, per_page=20, sort="latest", scope="recent"
    )
    titles = {item["title"] for item in detail["items"]}
    assert "KVM: CVE-2026-46113 use-after-free" in titles
    assert "KVM: arm64: add Arm CCA support" not in titles
    assert tmp_db.execute(
        "SELECT COUNT(*) FROM topic_entries WHERE security_type='enhancement'"
    ).fetchone()[0] == 1


def test_topic_mobile_layout_wraps_controls_and_long_titles():
    css = _site_css()
    assert ".topic-page{min-width:0;max-width:100%}" in css
    assert ".topic-item-head>a{min-width:0;overflow-wrap:anywhere" in css
    assert ".topic-heading{display:flex;align-items:center;flex-wrap:wrap;" in css
    assert ".topic-controls>div{width:100%;min-width:0;flex-wrap:wrap}" in css


def test_report_mobile_layout_prevents_long_content_overflow():
    css = _site_css()
    assert "html{max-width:100%;overflow-x:clip" in css
    assert ".report-layout{display:grid;min-width:0;max-width:100%" in css
    assert ".d-title{min-width:0;overflow-wrap:anywhere" in css
    assert ".d-sum,.dyn details,.dyn details span{min-width:0;max-width:100%;overflow-wrap:anywhere" in css
    assert ".wrap{width:calc(100% - 24px);max-width:1180px}" in css


def test_home_mobile_uses_one_report_switch_and_visible_archive():
    context = {
        "daily": [], "weekly": [], "monthly": [],
        "cal": html_render.build_calendar("2026-07", set()),
    }
    page = html_render.render_index_html(Config(), context)
    css = _site_css()
    assert page.count("data-home-report-tab=") == 3
    assert '<div class="mobile-archive-head"><span>报告归档</span><span data-mobile-archive-label>日报</span></div>' in page
    assert 'class="report-group first mobile-active"' in page
    assert "[data-home-report-panel]{display:none;margin-top:0}" in css
    assert "[data-home-report-panel].mobile-active{display:block}" in css
    assert ".archive-row{grid-template-columns:minmax(0,1fr) auto;gap:5px 12px}" in css
    assert ".archive-key.weekly-key{white-space:normal;text-wrap:balance;" in css
    assert ".archive-browser{display:block" in css
    assert ".archive-tabs{display:none}" in css
    assert "data-mobile-archive-toggle" not in page
    assert ".report-card:nth-child(n+6)" not in css
    assert "scrollbar-width:thin" in css
    assert "assets/home-calendar.js?v=" in page
    script = (html_render.ASSETS_DIR / "home-calendar.js").read_text()
    assert "if(mobileReports.matches)selectArchive(button.dataset.homeReportTab)" in script
    assert "sessionStorage.getItem(reportTabStorageKey)" in script
    assert "sessionStorage.setItem(reportTabStorageKey,type)" in script


def test_topic_public_layers_use_curated_and_recent_report_evidence(tmp_db):
    _insert(tmp_db, "curated", subject="migration: curated", url="https://e/c",
            created="2026-06-01T00:00:00Z")
    _insert(tmp_db, "recent", subject="migration: recent", url="https://e/r",
            created="2026-07-20T00:00:00Z")
    _insert(tmp_db, "stale", subject="migration: stale", url="https://e/s",
            created="2026-06-01T00:00:00Z")
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(tmp_db, "weekly", "2026-W22", ["https://e/c"])
    _save_report_mentions(tmp_db, "daily", "2026-07-20", ["https://e/r", "https://e/s"])
    migration = next(group for group in topics.build_topic_groups(tmp_db)
                     if group["key"] == "migration")
    assert migration["raw_total"] == 3
    assert migration["curated_count"] == 1
    assert migration["recent_count"] == 1
    assert {item["url"] for item in migration["items"]} == {
        "https://e/c", "https://e/r",
    }


def test_topic_merges_patch_versions_and_keeps_curated_evidence(tmp_db):
    old_url = "https://e/live-update-v2"
    new_url = "https://e/live-update-v5"
    _insert(
        tmp_db, "live-v2",
        subject="[PATCH v2 00/22] vfio/pci: Base Live Update support for VFIO",
        url=old_url, created="2026-06-01T00:00:00Z",
    )
    _insert(
        tmp_db, "live-v5",
        subject="[PATCH v5 00/20] vfio/pci: Base Live Update support for VFIO",
        url=new_url, created="2026-07-20T00:00:00Z",
    )
    threads.rebuild_threads(tmp_db)
    _save_report_mentions(
        tmp_db, "monthly", "2026-06", [old_url],
        summary="v2 版本已经加入基础设备状态迁移流程",
    )
    _save_report_mentions(
        tmp_db, "daily", "2026-07-20", [new_url],
        summary="v5 版本已经调整设备状态迁移流程",
    )
    group = next(group for group in topics.build_topic_groups(tmp_db)
                 if group["key"] == "live-upgrade")
    assert group["total"] == 1
    assert group["items"][0]["url"] == new_url
    assert group["items"][0]["series_count"] == 2
    assert group["items"][0]["series_version"] == 5
    assert group["items"][0]["scope"] == "curated"
    assert group["items"][0]["summary"] == "v5 版本已经调整设备状态迁移流程"
    page = html_render.render_topics_html(Config(), [group])
    assert "迭代至 v5" in page


def test_security_fallback_names_component_risk_and_status():
    summary = topics._fallback_summary({
        "project": "QEMU",
        "title": "hw/virtio-rng: guest-triggered use-after-free during reset",
        "security_type": "defect",
        "status": "处理中",
    }, "安全与漏洞")
    assert "hw/virtio-rng" in summary
    assert "可由 guest 触发的释放后使用" in summary
    assert "当前状态为处理中" in summary
    assert "标题显示" not in summary


def test_topic_series_marks_summary_from_an_older_version():
    common = {
        "project": "QEMU", "thread_key": "thread", "author": "a@example.org", "salience_score": 1,
        "architectures": [], "cve_ids": [], "status": "评审中",
    }
    result = topics._merge_series([
        {
            **common, "title": "[PATCH v5] migration: improve switchover",
            "url": "https://e/v5", "activity_at": "2026-07-20T00:00:00Z",
            "report_mentions": [],
        },
        {
            **common, "title": "[PATCH v2] migration: improve switchover",
            "url": "https://e/v2", "activity_at": "2026-06-20T00:00:00Z",
            "report_mentions": [{
                "period": "monthly", "period_key": "2026-06",
                "generated_at": "2026-07-01T00:00:00Z", "url": "https://e/v2",
                "summary": "v2 调整了虚机迁移的切换处理流程", "impact": "",
            }],
        },
    ], "热迁移")[0]
    assert result["url"] == "https://e/v5"
    assert "切换处理流程" not in result["summary"]
    prior, = result["earlier_revisions"]
    assert prior["url"] == "https://e/v2" and prior["mentions"][0]["summary"].startswith("v2 调整了")


def test_cve_fallback_does_not_claim_more_than_the_title():
    summary = topics._fallback_summary({
        "project": "KVM",
        "title": "[PATCH] KVM: x86: fix use-after-free (CVE-2026-12345)",
        "security_type": "cve",
        "cve_ids": ["CVE-2026-12345"],
        "status": "评审中",
    }, "安全与漏洞")
    assert "KVM 正在修复 x86 中释放后使用（CVE-2026-12345）" in summary
    assert "影响范围以原始线程和上游公告为准" in summary


def test_daily_continuing_threads_are_capped_but_new_threads_remain():
    rows = [{
        "url": f"https://e/{index}", "thread_key": f"t{index}",
        "project": "qemu-devel", "salience_score": 100 - index,
        "engineering": {"tier": 2, "parts": {"impact": 200, "operation": 2, "architecture": 0}},
        "last_seen": "2026-07-12", "has_update": True, "update_id": "fresh",
    } for index in range(10)]
    history = {row["url"]: {"summary": "旧摘要"} for row in rows[:8]}
    selected, counts = events.select(rows, 10, history, continuing_limit=3)
    assert counts["continuing_budget"] == 5
    assert {row["url"] for row in rows[8:]}.issubset({row["url"] for row in selected})
    assert sum(row["url"] in history for row in selected) == 3


def test_rss_and_metrics_use_stored_report_usage(tmp_db):
    content = {
        "period": "daily", "period_key": "2026-07-15", "headline": "测试日报",
        "overview": [], "fallback": False,
        "llm_usage": {"prompt_tokens": 1000, "completion_tokens": 500,
                      "prompt_cache_hit_tokens": 200,
                      "prompt_cache_miss_tokens": 800},
    }
    db.save_report(tmp_db, "daily", "2026-07-15", content, "Asia/Shanghai",
                   item_count=1, model="deepseek-v4-flash")
    feed = rss.report_feed(tmp_db, Config(), "daily")
    assert '<rss xmlns:atom="http://www.w3.org/2005/Atom" version="2.0">' in feed
    assert "测试日报" in feed
    assert "<link>http://127.0.0.1:8090/</link>" in feed
    assert ('<atom:link href="http://127.0.0.1:8090/daily/feed.xml" '
            'rel="self" type="application/rss+xml"') in feed
    assert "<category>日报</category>" in feed
    assert "<generator>virt-report</generator>" in feed
    assert feed == rss.report_feed(tmp_db, Config(), "daily")
    headers = rss.feed_http_headers(feed)
    assert headers["ETag"].startswith('"') and headers["ETag"].endswith('"')
    assert headers["Last-Modified"] in feed
    assert rss.is_not_modified({"If-None-Match": headers["ETag"]}, headers)
    assert rss.is_not_modified({"If-Modified-Since": headers["Last-Modified"]}, headers)
    assert not rss.is_not_modified({"If-None-Match": '"stale"',
                                    "If-Modified-Since": headers["Last-Modified"]}, headers)
    values = metrics.build_metrics(tmp_db, Config())
    assert values["models"]["deepseek-v4-flash"]["total_tokens"] == 1500
    assert values["models"]["deepseek-v4-flash"]["calls"] == 1
    assert values["estimated_cost_cny"] > 0
    page = html_render.render_metrics_html(Config(), values)
    assert "<title>运行状态 - virt-report</title>" in page
    assert "built-in method" not in page
    assert ">0</strong><span>原始条目" in page


def test_rss_period_limits_are_explicit_and_security_feed_is_not_public():
    assert rss.FEED_LIMITS == {None: 50, "daily": 30, "weekly": 26, "monthly": 24}
    assert not hasattr(rss, "security_feed")


def test_daily_rss_keeps_the_latest_thirty_reports(tmp_db):
    for day in range(1, 32):
        content = {
            "period": "daily", "period_key": f"2026-07-{day:02d}",
            "headline": f"第 {day} 期", "overview": [],
        }
        db.save_report(tmp_db, "daily", content["period_key"], content,
                       "Asia/Shanghai", item_count=1, model="test")
    feed = rss.report_feed(tmp_db, Config(), "daily")
    assert feed.count("<item>") == 30


def test_metrics_access_accepts_bearer_and_signed_cookie():
    key = "test-only-long-access-key"
    token = access.issue_session(key, 12, now=1000)
    assert access.verify_session(token, key, now=1001)
    assert not access.verify_session(token, key, now=1000 + 12 * 3600 + 1)
    assert access.is_authorized({"Authorization": f"Bearer {key}"}, key)
    assert access.is_authorized({"Cookie": f"{access.COOKIE_NAME}={token}"}, key, now=1001)
    assert not access.is_authorized({"Authorization": "Bearer wrong"}, key)
    login = html_render.render_metrics_login_html(Config(), error=True)
    assert "<title>运行状态验证 - virt-report</title>" in login
    assert 'type="password"' in login and "密钥不正确" in login
    assert "该页面包含采集状态信息，请输入访问密钥。" in login
    assert "模型成本信息" not in login
    assert "<h1>运行状态</h1>" in login and ">运行状态</a>" not in login
    assert ">运行</a>" not in login


def test_kvm_forum_renders_newest_first_with_source_links():
    editions = [{
        "year": year, "url": f"https://example.com/{year}", "titles": ["Talk"],
        "analysis": {"headline": f"H{year}", "themes": ["KVM"], "summary": "S"},
    } for year in (2010, 2025)]
    analysis = {
        "headline": "趋势", "overview": "概述", "model": "test", "method": "标题分析。",
        "eras": [
            {"years": "2010—2013", "name": "早期", "summary": "A"},
            {"years": "2022—2025", "name": "近期", "summary": "B"},
        ],
    }
    page = html_render.render_kvm_forum_html(Config(), editions, analysis)
    assert "<title>KVM Forum - virt-report</title>" in page
    assert page.index('id="year-2025"') < page.index('id="year-2010"')
    assert page.index("2022—2025") < page.index("2010—2013")
    assert page.count('>原始议程</a>') == len(editions)
    for edition in editions:
        assert f'<h2>{edition["year"]}</h2>' in page
        assert page.count(f'href="{edition["url"]}"') == 1
    assert "年份和每年末尾的链接" not in page
    assert 'class="era-years"' in page and 'class="era-name"' in page
    assert "1 个议题" in page and "个标题" not in page
    assert "查看长期演进概述" not in page
    assert 'class="forum-overview-mobile"' not in page


def test_conference_catalogue_is_curated_and_renders_without_documents():
    content = conferences.load_content()
    assert content["paper_count"] > content["curated_count"] > 0
    assert content["years"] == list(range(2026, 2009, -1)) + [
        2008, 2007, 2006, 2005, 2003, 2002, 1997, 1974,
    ]
    # An original publisher PDF is a valid primary link, not a collection job.
    assert all(not paper["url"].lower().endswith((".ppt", ".pptx"))
               for paper in content["papers"])
    assert any(paper["venue"] == "vee" for paper in content["papers"])
    assert any("KVM" in paper["topics"] for paper in content["papers"])
    assert len(content["analysis"]["years"]) == len(content["years"])
    assert all(item["paper_count"] for item in content["analysis"]["years"])
    assert content["year_counts"] == {
        year: sum(paper["year"] == year for paper in content["papers"])
        for year in content["years"]
    }
    assert all(paper["institutions"] or paper.get("affiliation_note") for paper in content["papers"])
    blowfish = next(
        paper for paper in content["papers"] if paper["id"] == "osdi26-blowfish"
    )
    assert len(blowfish["institutions"]) == 4
    assert blowfish["institutions"].count("Peking University") == 1

    page = html_render.render_conferences_html(Config(), content)
    assert "<title>会议与出版物 - virt-report</title>" in page
    assert '<h1>会议与出版物</h1>' in page
    assert 'class="kicker"' not in page
    assert 'Conference Archive' not in page
    assert "学术会议" in page and "academic-conferences.html" in page
    assert "KVM Forum" not in page.split("<main", 1)[1]
    assert 'href="academic-conferences.html">研究趋势</a>' in page
    assert 'href="conference-papers.html">论文清单</a>' in page
    assert f'{len(content["paper_venues"])} 个来源' in page
    assert 'id="conference-sources"' in page
    for venue in content["paper_venues"]:
        assert (f'href="conference-papers.html?scope=all&amp;venue={venue["key"]}">'
                f'{venue["count_label"]}</a>') in page
    assert "国内技术活动" not in page
    assert "持续讨论与技术来源" not in page
    assert '<details class="conference-sources"' not in page
    assert "待严格筛选" not in page
    assert "data-conference-browser" not in page
    assert content["method"] in [p.text() for p in Document(page).root.find("p")
                                 if p.attrs.get("class") == "conference-method"]
    assert 'href="academic-conferences.html" class="on" aria-current="page">学术研究</a>' in page

    timeline = html_render.render_academic_conferences_html(Config(), content)
    assert "<title>学术研究 - virt-report</title>" in timeline
    assert '<h1>学术研究</h1>' in timeline
    assert content["analysis"]["coverage"] in timeline
    assert f'{content["article_count"]} 篇论文 · {content["monograph_count"]} 部专著' in timeline
    assert 'Academic Conference Review' not in timeline
    assert timeline.index('id="year-2026"') < timeline.index('id="year-2010"')
    assert "技术演进" not in timeline.split("<h1>", 1)[1].split("</h1>", 1)[0]
    assert f'{content["paper_count"]} 篇论文' not in timeline
    assert "查看 2026 年相关论文" in timeline
    assert 'aria-labelledby="papers-2026"' in timeline
    assert 'id="papers-2026">代表论文' in timeline
    assert '<span>SOSP</span>You Can Always Get What You Want' in timeline
    for year in content["analysis"]["years"]:
        count = year["paper_count"] - year["monograph_count"]
        assert (f'href="conference-papers.html?scope=all&amp;year={year["year"]}" '
                f'aria-label="查看 {year["year"]} 年相关论文">查看 {count} 篇论文') in timeline
    assert "查看当年论文" not in timeline
    assert 'href="conference-papers.html">查看全部相关论文</a>' not in timeline
    assert "查看长期演进概述" not in timeline
    assert 'class="forum-overview-mobile"' not in timeline

    papers = html_render.render_conference_papers_html(Config(), content)
    assert "<title>论文清单 - virt-report</title>" in papers
    assert '<h1>论文清单</h1>' in papers
    assert 'aria-label="会议目录"' not in papers
    assert 'research-index-link' not in papers
    assert 'research-nav' not in papers and 'Research Papers' not in papers
    assert "会议</a> · <a href=\"academic-conferences.html\">学术会议</a>" not in papers
    paper_tags = [part.split(">", 1)[0]
                  for part in papers.split("data-conference-item")[1:]]
    assert len(paper_tags) == content["paper_count"]
    # Native HTML exposes the full archive in order without JavaScript;
    # script enhancement applies the optional classic filter and pagination.
    assert all(" hidden" not in tag for tag in paper_tags)
    assert 'data-conference-additional' not in papers
    assert "data-conference-browser" in papers
    assert 'role="group" aria-label="论文筛选"' in papers
    assert papers.count(
        'value="" data-option-label="全部">全部</option>'
    ) == 2
    for venue in content["paper_venues"]:
        assert (f'value="{venue["key"]}" data-option-label="{venue["name"]}">'
                f'{venue["name"]}</option>') in papers
    for year in content["years"]:
        assert (f'value="{year}" data-option-label="{year}">'
                f'{year}</option>') in papers
    assert papers.count('aria-live="polite" aria-atomic="true"') == 1
    assert "编辑点评" not in papers and "<strong>点评</strong>" in papers
    assert "<strong>作者</strong>" not in papers
    assert papers.count("<strong>单位</strong>") == sum(
        bool(paper["institutions"]) for paper in content["papers"]
    )
    assert papers.count('class="paper-credit-more"') == sum(
        len(paper["institutions"]) > conferences.INSTITUTION_DISPLAY_LIMIT
        for paper in content["papers"]
    )
    assert "另 1 家单位" in papers and "另 2 家单位" in papers
    assert "精选与否不是论文质量的总排名" not in papers
    assert "conference-papers.html?year=2025" not in papers

    assets = (html_render.ASSETS_DIR / "site.js").read_text(encoding="utf-8")
    assert "new URLSearchParams(location.search)" in assets
    assert "matching.length" in assets and "data-conference-filter" in assets
    assert "syncFacets()" in assets
    assert "select.replaceChildren" in assets and "counts.has(option.value)" in assets
    assert "counts.get(option.value)" in assets
    assert "history.replaceState" in assets
    assert "url.searchParams.set" in assets and "url.searchParams.delete" in assets
    assert "[hidden]{display:none!important}" in _site_css()


def test_conference_title_filter_is_conservative():
    assert conferences.is_candidate_title(
        "Accelerating Nested Virtualization with HyperTurtle"
    )
    assert conferences.is_candidate_title(
        "A KVM Hypervisor for ARM"
    )
    assert not conferences.is_candidate_title(
        "Java Virtual Machine Garbage Collection"
    )
    assert not conferences.is_candidate_title(
        "A Virtual Reality Display"
    )


def test_conference_schema_separates_catalogue_and_editor_review(tmp_path):
    conn = db.connect(tmp_path / "conference.db")
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"conference_editions", "conference_papers",
            "conference_reviews"} <= tables
    assert conferences.import_editor_reviews(conn) >= 80
    assert conn.execute("SELECT COUNT(*) FROM conference_reviews").fetchone()[0] >= 80
    conn.close()


def test_conference_static_xml_parser_uses_complete_edition(monkeypatch):
    payload = b"""<bht><dblpcites><r><inproceedings key="conf/vee/T25">
      <author>Alice</author><title>A KVM Hypervisor.</title><year>2025</year>
      <ee>https://doi.org/10.1/test</ee><url>db/conf/vee/vee2025.html#T25</url>
    </inproceedings></r></dblpcites></bht>"""
    monkeypatch.setattr(conferences, "_get_dblp_xml", lambda _s, _u: payload)
    rows = conferences.fetch_dblp_edition(object(), "vee", 2025)
    assert rows and rows[0]["title"] == "A KVM Hypervisor"
    assert rows[0]["authors"] == ["Alice"]
    assert rows[0]["doi"] == "10.1/test"


def test_kvm_forum_uses_conference_navigation():
    editions = [{
        "year": 2025, "url": "https://example.com/2025", "titles": ["Talk"],
        "analysis": {"headline": "H", "themes": [], "summary": "S"},
    }]
    analysis = {"headline": "H", "overview": "O", "model": "M",
                "method": "标题分析。", "eras": []}
    page = html_render.render_kvm_forum_html(Config(), editions, analysis)
    assert 'href="kvm-forum.html" class="on" aria-current="page">KVM Forum</a>' in page
    assert "查看技术演进" not in page and "查看相关演讲" not in page
    assert 'id="forum-trends"' in page and 'id="forum-talks"' in page
    assert '<nav class="kicker" aria-label="面包屑">' not in page
    assert 'KVM Forum Review' not in page
    assert "会议</a> · Conference Archive" not in page


def test_kvm_wiki_parser_uses_title_columns_and_splits_lightning_talks():
    wiki = """
{| border="1"
! !! colspan="2"|Track 1 !! colspan="2"|Track 2 !! colspan="2"|Track 3
|-
! Time !! Title !! Speaker !! Title !! Speaker
|-
|1:00pm || Talk A || Alice || Talk B || Bob || Talk C || Carol
|-
|2:00pm || Lightning Talks: [[Media:a.pdf | Short A]] * [[Media:b.pdf | Short B]] || A/B || ||
|-
|3:00pm || colspan="4" align="center"|Break
|}
"""
    assert kvm_forum._parse_wiki_titles(wiki) == [
        "Talk A", "Talk B", "Talk C", "Short A", "Short B",
    ]


def test_kvm_wiki_list_parser_stops_before_page_appendices():
    wiki = """
== Videos and Slides ==
* Useful virtualization topic by Alice ([https://example.com/video video])
== Photos ==
* https://example.com/photo
== Blogs / News Reports ==
* https://example.com/blog
"""
    assert kvm_forum._parse_wiki_titles(wiki) == ["Useful virtualization topic"]


def test_scheduler_uses_just_finished_periods():
    tz = ZoneInfo("Asia/Shanghai")
    daily_now = datetime(2026, 7, 15, 0, 15, tzinfo=tz)
    assert ("daily", ["daily", "2026-07-14", "--no-fetch", "--require-ai"]) in scheduler.scheduled_commands(
        Config(), daily_now
    )
    weekly_now = datetime(2026, 7, 20, 0, 25, tzinfo=tz)
    commands = scheduler.scheduled_commands(Config(), weekly_now)
    assert any(name == "weekly" and "--no-fetch" in command and "--require-ai" in command
               for name, command in commands)
    assert scheduler.cron_matches("7 */4 * * *", datetime(
        2026, 7, 15, 8, 7, tzinfo=tz
    ))
    caught_up = scheduler.due_commands(
        Config(), datetime(2026, 7, 20, 0, 5, tzinfo=tz), weekly_now
    )
    assert {name for name, _command, _at in caught_up} == {"fetch", "daily", "weekly"}
    backup_now = datetime(2026, 7, 20, 1, 5, tzinfo=tz)
    assert Config().schedule.backup_keep_count == 1
    assert Config().schedule.backup_keep_days == 0
    assert any(name == "backup" and command[-2:] == ["--keep-count", "1"]
               for name, command in scheduler.scheduled_commands(Config(), backup_now))


def test_scheduler_retries_fallback_report_and_records_runs(tmp_path):
    config = Config(storage=Storage(db_path=tmp_path / "scheduler.db"))
    conn = db.connect(config.db_path)
    db.save_report(conn, "daily", "2026-07-14", {
        "period": "daily", "period_key": "2026-07-14", "fallback": True,
    }, config.timezone, model="test")
    conn.close()
    command = ["daily", "2026-07-14", "--no-fetch"]
    assert scheduler._report_exists(config, "daily", command) is False
    conn = db.connect(config.db_path)
    db.save_report(conn, "daily", "2026-07-14", {
        "period": "daily", "period_key": "2026-07-14", "fallback": False,
    }, config.timezone, model="test")
    run_id = db.start_scheduler_run(
        conn, identity="daily:2026-07-14", job_name="daily",
        scheduled_at="2026-07-15T00:15:00+08:00", attempt=1,
    )
    db.finish_scheduler_run(conn, run_id, status="success", exit_code=0)
    values = metrics.build_metrics(conn, config)
    conn.close()
    assert scheduler._report_exists(config, "daily", command) is True
    assert values["scheduler_runs"][0]["status"] == "success"


def test_stale_scheduler_runs_are_interrupted_on_restart(tmp_db):
    stale_id = db.start_scheduler_run(
        tmp_db, identity="fetch:stale", job_name="fetch",
        scheduled_at="2026-07-15T04:07:00+08:00", attempt=1,
    )
    completed_id = db.start_scheduler_run(
        tmp_db, identity="fetch:complete", job_name="fetch",
        scheduled_at="2026-07-15T08:07:00+08:00", attempt=1,
    )
    db.finish_scheduler_run(tmp_db, completed_id, status="success", exit_code=0)

    assert db.interrupt_stale_scheduler_runs(tmp_db) == 1
    stale = tmp_db.execute(
        "SELECT status,finished_at,exit_code,error FROM scheduler_runs WHERE id=?",
        (stale_id,),
    ).fetchone()
    completed = tmp_db.execute(
        "SELECT status FROM scheduler_runs WHERE id=?", (completed_id,),
    ).fetchone()
    assert stale["status"] == "interrupted"
    assert stale["finished_at"]
    assert stale["exit_code"] is None
    assert stale["error"] == "调度进程重启，原任务未完成"
    assert completed["status"] == "success"
    assert db.interrupt_stale_scheduler_runs(tmp_db) == 0


def test_report_generation_state_is_cleared_by_atomic_publish(tmp_db):
    db.set_report_generation_state(
        tmp_db, "daily", "2026-07-15", status="running", attempt=1,
        scheduled_at="2026-07-16T00:15:00+08:00",
    )
    assert db.get_report_generation_state(tmp_db, "daily", "2026-07-15")
    db.save_report(tmp_db, "daily", "2026-07-15", {
        "period": "daily", "period_key": "2026-07-15", "fallback": False,
    }, "Asia/Shanghai", model="deepseek-v4-flash")
    assert db.get_report_generation_state(tmp_db, "daily", "2026-07-15") is None


def test_pending_report_is_separate_from_published_lists_and_rss(tmp_db):
    db.set_report_generation_state(
        tmp_db, "daily", "2026-07-16", status="retry_wait", attempt=1,
        scheduled_at="2026-07-17T00:15:00+08:00",
        retry_at="2026-07-17T00:30:00+08:00",
    )
    context = web_server._index_context(tmp_db)
    assert context["daily"] == []
    assert context["generation_states"]["daily"][0]["title"] == "AI 点评正在重新生成"
    page = html_render.render_index_html(Config(), context)
    assert "2026-07-16 · AI 点评正在重新生成" in page
    assert "最近 0 期" in page
    assert "2026-07-16" not in rss.report_feed(tmp_db, Config(), "daily")

    state = web_server._generation_state_view(
        db.get_report_generation_state(tmp_db, "daily", "2026-07-16")
    )
    detail = html_render.render_report_pending_html(Config(), state)
    assert ("<title>2026-07-16 日报（AI 点评正在重新生成） - "
            "virt-report</title>") in detail
    assert '<meta name="robots" content="noindex, nofollow">' in detail
    assert "页面将在 60 秒后自动刷新" in detail
    archive = html_render.render_archive_html(Config(), "daily", [], [state])
    assert "共 0 期已发布报告" in archive
    assert "AI 点评正在重新生成" in archive


def test_legacy_fallback_is_not_public_or_used_as_topic_evidence(tmp_db):
    db.save_report(tmp_db, "daily", "2026-07-15", {
        "period": "daily", "period_key": "2026-07-15", "fallback": True,
        "headline": "模板摘要", "overview": [], "sections": [{
            "key": "qemu", "name": "QEMU", "items": [{
                "url": "https://example.com/fallback", "summary": "非 AI 摘要",
            }],
        }],
    }, "Asia/Shanghai", model="fallback")
    assert web_server._list_reports(tmp_db, "daily") == []
    assert "模板摘要" not in rss.report_feed(tmp_db, Config(), "daily")
    assert "https://example.com/fallback" not in topics._report_mentions(tmp_db)


def test_deferred_fallback_is_not_published(tmp_db, monkeypatch):
    monkeypatch.setattr(llm_provider, "get_provider", lambda _config: None)
    content = report.generate(
        tmp_db, Config(), "daily", "2026-07-12", publish_fallback=False,
    )
    assert content["fallback"] is True
    assert content["period_analysis"] == []
    assert db.get_report(tmp_db, "daily", "2026-07-12") is None
    weekly = report.generate(
        tmp_db, Config(), "weekly", "2026-W28", publish_fallback=False,
    )
    assert weekly["fallback"] is True
    assert weekly["period_analysis"] == []


def test_v4_flash_output_budgets_leave_room_for_reasoning():
    assert report.MAX_TOKENS == {
        "daily": 32768, "weekly": 49152, "monthly": 65536,
    }
    assert report.MAX_RETRY_TOKENS <= 384000
    assert report.EXCERPT_LEN == {"daily": 900, "weekly": 900, "monthly": 900}


def test_llm_usage_is_accumulated_across_json_retries():
    total = {}
    report._merge_usage(total, {
        "prompt_tokens": 100, "completion_tokens": 200,
        "prompt_tokens_details": {"cached_tokens": 40},
    })
    report._merge_usage(total, {
        "prompt_tokens": 80, "completion_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 30},
    })
    assert total == {
        "prompt_tokens": 180, "completion_tokens": 320,
        "prompt_tokens_details": {"cached_tokens": 70},
    }
    assert report._complete_llm_json({"sections": []}, "stop") is True
    assert report._complete_llm_json({"sections": []}, "length") is False


def test_scheduler_restore_marks_exhausted_report_completed(tmp_path):
    config = Config(storage=Storage(db_path=tmp_path / "scheduler-retry.db"))
    conn = db.connect(config.db_path)
    db.set_report_generation_state(
        conn, "daily", "2026-07-15", status="running",
        attempt=config.schedule.retry_limit,
        scheduled_at="2026-07-16T00:15:00+08:00",
    )
    conn.close()
    now = datetime(2026, 7, 16, 1, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    pending, exhausted = scheduler._restore_report_retries(
        config, ZoneInfo("Asia/Shanghai"), now,
    )
    assert pending == {}
    assert exhausted == {"daily:2026-07-15"}
    conn = db.connect(config.db_path)
    assert db.get_report_generation_state(
        conn, "daily", "2026-07-15"
    )["status"] == "failed"
    conn.close()


def test_database_backup_and_restore_roundtrip(tmp_path):
    db_path = tmp_path / "data.db"
    connection = db.connect(db_path)
    db.save_report(connection, "daily", "2026-07-14", {
        "period": "daily", "period_key": "2026-07-14",
    }, "Asia/Shanghai")
    connection.close()
    archive, digest = maintenance.backup_database(db_path, tmp_path / "seed.db.gz")
    assert len(digest) == 64 and archive.exists()

    connection = db.connect(db_path)
    db.save_report(connection, "daily", "2026-07-15", {
        "period": "daily", "period_key": "2026-07-15",
    }, "Asia/Shanghai")
    connection.close()
    previous, restored_digest = maintenance.restore_database(
        db_path, archive, expected_sha256=digest, force=True,
    )
    assert previous and previous.exists()
    assert restored_digest == digest
    connection = db.connect(db_path)
    assert db.get_report(connection, "daily", "2026-07-14") is not None
    assert db.get_report(connection, "daily", "2026-07-15") is None
    connection.close()


def test_prune_backups_only_removes_expired_automatic_files(tmp_path):
    old = tmp_path / "auto-2026-01-01.db.gz"
    current = tmp_path / "auto-2026-07-24.db.gz"
    manual = tmp_path / "virt-report.db.gz"
    for path in (old, current, manual):
        path.write_bytes(b"snapshot")
    os.utime(old, (1, 1))
    assert maintenance.prune_backups(tmp_path, 14) == [old]
    assert current.exists() and manual.exists()


# ---------- threads: 主题/系列折叠 (纯函数) ----------
def test_thread_key_series():
    # 同系列不同 patch 应同 key
    k1 = threads._thread_key("[RFC PATCH 115/134] foo", "AuthorA <a@x>", "2026-07-12")
    k2 = threads._thread_key("[RFC PATCH 116/134] bar", "AuthorA <a@x>", "2026-07-12")
    assert k1 == k2
    assert k1.startswith("series:")


def test_thread_key_series_different_author():
    k1 = threads._thread_key("[PATCH 1/9] x", "A <a@x>", "2026-07-12")
    k2 = threads._thread_key("[PATCH 2/9] x", "B <b@x>", "2026-07-12")
    assert k1 != k2  # 不同作者 -> 不同系列


def test_thread_key_subject():
    # 非系列按规范化 subject
    k1 = threads._thread_key("[PATCH] hw/nvme: fix X", None, "2026-07-12")
    k2 = threads._thread_key("Re: [PATCH] hw/nvme: fix X", None, "2026-07-12")
    assert k1 == k2


# ---------- threads: _compute_ml_roots (用临时 DB) ----------
@pytest.fixture
def tmp_db():
    with tempfile.TemporaryDirectory() as d:
        conn = db.connect(Path(d) / "t.db")
        yield conn
        conn.close()


def _insert(conn, nid, mid=None, irt=None, subject="s", author="a",
            created="2026-07-12T00:00:00Z", url="u"):
    db.upsert_item(conn, {
        "source": "ml", "project": "qemu-devel", "native_id": nid, "message_id": mid,
        "in_reply_to": irt, "thread_root": None, "author": author, "subject": subject,
        "kind": "patch", "created_at": created, "updated_at": created, "url": url,
        "body_excerpt": "e", "raw_json": {},
    })


def _save_report_mentions(conn, period, period_key, urls, summary=None):
    items = [{"url": url, "summary": summary or f"{period} 精选摘要", "impact": "影响说明"}
             for url in urls]
    db.save_report(conn, period, period_key, {
        "period": period, "period_key": period_key, "fallback": False,
        "sections": [{"key": "qemu", "items": items}],
    }, "Asia/Shanghai", item_count=len(items), model="test")


def test_compute_roots_inreplyto_chain(tmp_db):
    # A <- B <- C (in-reply-to 链)
    _insert(tmp_db, "A", mid="A", irt=None, subject="[PATCH 0/2] s")
    _insert(tmp_db, "B", mid="B", irt="A", subject="[PATCH 1/2] s")
    _insert(tmp_db, "C", mid="C", irt="B", subject="[PATCH 2/2] s")
    roots = threads._compute_ml_roots(tmp_db)
    assert roots[("qemu-devel", "B")] == "A"
    assert roots[("qemu-devel", "C")] == "A"  # C 回溯到根 A


def test_compute_roots_preset_hyperkitty(tmp_db):
    # hyperkitty 预设 thread_root (raw_json.thread_hash) 应被采用
    db.upsert_item(tmp_db, {
        "source": "ml", "project": "libvir-list", "native_id": "h1", "message_id": None,
        "in_reply_to": None, "thread_root": None, "author": "a", "subject": "s",
        "kind": "patch", "created_at": "2026-07-12T00:00:00Z", "updated_at": "2026-07-12T00:00:00Z",
        "url": "u", "body_excerpt": "e", "raw_json": {"thread_hash": "TH123"},
    })
    roots = threads._compute_ml_roots(tmp_db)
    assert roots[("libvir-list", "h1")] == "TH123"


# ---------- 数据身份 / 活动时间 ----------
def test_native_id_is_unique_per_project(tmp_db):
    common = {
        "source": "gitlab", "native_id": "issue:1", "message_id": None,
        "in_reply_to": None, "thread_root": "issue:1", "author": "a",
        "subject": "s", "kind": "issue", "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-07-12T00:00:00Z", "url": "u", "body_excerpt": "e",
        "raw_json": {"type": "issue"},
    }
    db.upsert_item(tmp_db, {**common, "project": "qemu"})
    db.upsert_item(tmp_db, {**common, "project": "libvirt"})
    assert tmp_db.execute(
        "SELECT COUNT(*) FROM items WHERE source='gitlab' AND native_id='issue:1'"
    ).fetchone()[0] == 2


def test_gitlab_thread_last_seen_uses_activity_time(tmp_db):
    db.upsert_item(tmp_db, {
        "source": "gitlab", "project": "qemu", "native_id": "issue:9",
        "message_id": None, "in_reply_to": None, "thread_root": "issue:9",
        "author": "a", "subject": "old issue active today", "kind": "issue",
        "created_at": "2024-01-01T00:00:00Z", "updated_at": "2026-07-12T03:00:00Z",
        "url": "u", "body_excerpt": "e",
        "raw_json": {"type": "issue", "user_notes_count": 1},
    })
    threads.rebuild_threads(tmp_db)
    row = tmp_db.execute(
        "SELECT first_seen,last_seen FROM threads WHERE project='qemu'"
    ).fetchone()
    assert row["first_seen"] == "2024-01-01T00:00:00Z"
    assert row["last_seen"] == "2026-07-12T03:00:00Z"


def test_activity_window_includes_recently_updated_issue(tmp_db):
    db.upsert_item(tmp_db, {
        "source": "gitlab", "project": "qemu", "native_id": "issue:10",
        "thread_root": "issue:10", "author": "a", "subject": "s", "kind": "issue",
        "created_at": "2024-01-01T00:00:00Z", "updated_at": "2026-07-12T03:00:00Z",
        "url": "u", "body_excerpt": "e", "raw_json": {"type": "issue"},
    })
    rows = db.get_activity_items_in_window(
        tmp_db, "2026-07-12T00:00:00Z", "2026-07-13T00:00:00Z"
    )
    assert [r["native_id"] for r in rows] == ["issue:10"]


# ---------- HyperKitty 官方 API 辅助 ----------
def test_hyperkitty_source_parts():
    origin, address, archive = hyperkitty._source_parts(
        "https://lists.libvirt.org/archives/list/devel@lists.libvirt.org/"
    )
    assert origin == "https://lists.libvirt.org"
    assert address == "devel@lists.libvirt.org"
    assert archive.endswith("/archives/list/devel@lists.libvirt.org/")


def test_hyperkitty_author_and_parent_hash():
    assert hyperkitty._author({
        "sender_name": "A User", "sender": {"address": "a (a) example.com"}
    }) == "A User <a@example.com>"
    assert hyperkitty._parent_hash(
        "https://host/archives/api/list/x/email/ABCDEFGHIJKLMNOPQRSTUVWX/?format=json"
    ) == "ABCDEFGHIJKLMNOPQRSTUVWX"


# ---------- 报表项目配额端到端 ----------
def test_report_selection_balances_sources_at_equal_engineering_value(tmp_db):
    created = "2026-07-12T00:00:00Z"
    projects = ["qemu-devel"] * 8 + ["libvir-list", "kvm"]
    for idx, project in enumerate(projects):
        native_id = f"m{idx}@example.com"
        db.upsert_item(tmp_db, {
            "source": "ml", "project": project, "native_id": native_id,
            "message_id": native_id, "in_reply_to": None,
            "thread_root": None, "author": f"a{idx}",
            "subject": f"[PATCH] change {idx}", "kind": "patch",
            "created_at": created, "updated_at": created, "url": f"u{idx}",
            "body_excerpt": f"body {idx}", "raw_json": {},
        })
    threads.rebuild_threads(tmp_db)
    config = Config()
    config.llm.daily_top_n = 4
    content = report.generate(tmp_db, config, "daily", "2026-07-12")
    selected = {t["project"] for t in content["top_threads"]}
    assert selected == {"qemu-devel", "libvir-list", "kvm"}
    assert len(content["top_threads"]) == 4
