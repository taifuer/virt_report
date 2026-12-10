"""Correct only the two reviewed editions, retaining the complete previous editions.

Dry run by default. Compare the stored bytes again under a write lock before
saving; a concurrently generated report is never replaced by this operation.
"""
import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from virt_report import db
from virt_report.config import load_config
from virt_report.processing.category import category_label
from virt_report.processing import events
from virt_report.report_links import revision_sources
from virt_report.report_projects import project_of
from virt_report.summarize import evidence, report

EXPECTED = {
    ("daily", "2026-12-09"): "e9537e20ff490c39c035790c2a9840362b527275ae884038edd34f06012c2f89",
    ("weekly", "2026-W49"): "24b6c4ffa79b106320c9a178786d108b3654895630c49014622699d1e63067c7",
}


def correct_daily(conn, cfg, doc):
    start, end = doc["window"]["start"], doc["window"]["end"]
    raw = db.get_top_threads(conn, start, end, -1)
    rows, _ = events.select(raw, len(raw), {}, period="daily")
    cards = report._build_threads_data(conn, rows, report.EXCERPT_LEN["daily"], end_iso=end)
    by_url = {}
    for card in cards:
        for url in {card["url"], *(s["url"] for s in card["crossposts"])}:
            by_url.setdefault(url, []).append(card)
    saved = {c["ref"]: c for c in doc["top_threads"]}
    groups = {}
    for section in doc["sections"]:
        for item in section["items"]:
            ref = item["ref"]
            matches = by_url.get(saved[ref]["url"], [])
            if len(matches) != 1 or matches[0]["subject"].split() != item["original_title"].split():
                raise ValueError(f"Correction has no unique original for {ref}")
            card = matches[0]
            saved[ref].update(dict(card, ref=ref, rank=saved[ref]["rank"],
                                   novelty=saved[ref].get("novelty"), previous_report=saved[ref].get("previous_report")))
            key, name = project_of(card["software_project"])
            item.update(category=card["category"], category_label=category_label(card["category"]),
                        url=card["url"], crossposts=card["crossposts"], status=evidence.status_label(card),
                        application_evidence=card["application_evidence"])
            groups.setdefault(key, dict(key=key, name=name, items=[]))["items"].append(item)
            if ref == "T012":
                item.update(summary="从 QEMU 11.0.4 及同分支后续版本迁移到 11.1.x 时，目标端恢复 virtio 队列失败：源端传来的 vring.num 为 1024，超过目标端已分配的上限。两条稳定分支处理队列大小的方式不同，固定 pc-q35-11.0 机型仍可复现。",
                            impact="在源端启动或复位过的虚机受影响；本期结束时，修复和规避方案均待确定。")
            if ref == "T017":
                item["title"] = "KVM 的 EFER 校验与 SNP 启动测量兼容性"
            if ref in {"T012", "T013", "T018", "T033"} and card["category"] != "bug":
                raise ValueError(f"Original runtime failure not classified as bug: {ref}")
            if ref in {"T008", "T031", "T036"} and key != "qemu":
                raise ValueError(f"Wrong target: {ref}")
    doc["sections"] = list(groups.values())
    # Both observations are now accounted for in the existing items. They are
    # retained in full in the immutable prior edition, including its old links.
    doc.update(watchlist=[], overview=[])


def correct_weekly(doc):
    items = {i["ref"]: i for s in doc["sections"] for i in s["items"]}
    if "SIGFPE" not in items["T043"]["original_title"]:
        raise ValueError("Wrong ATAPI item")
    items["T043"].update(
        summary="迁移或复位打断 ATAPI PIO 读时，cd_sector_size 可能为零。QEMU 继续计算扇区数会触发 SIGFPE，进程退出，它承载的虚机随之中断。",
        impact="补丁检查零扇区大小，避免 QEMU 进程退出。目标端要接续未完成的 PIO 读，还需要迁移相应的传输状态。")
    for ref, text in {
        "T013":"影响 aio=threads 下持久写的顺序和掉电一致性。补丁处于评审阶段。",
        "T017":"影响 GPU 零拷贝路径中的 hostmem 缓冲区；Issue 已关闭，修复版本待确认。",
        "T020":"阻止未交接设备状态的 vfio-user 设备在目标端恢复，并修正 BAR 分配失败时 QEMU 的空指针访问。维护者已发出 PULL 请求。",
    }.items():
        items[ref]["impact"] = text


def apply(conn, cfg, period, key, persist):
    record = db.get_report(conn, period, key)
    old = json.loads(record["content_json"])
    if old.get("editorial_correction", {}).get("review") == "25296a6-R1-R9":
        return old
    digest = hashlib.sha256(record["content_json"].encode()).hexdigest()
    if digest != EXPECTED[period, key]:
        raise ValueError(f"{key}: previous edition changed; refused to overwrite")
    content = deepcopy(old)
    if period == "daily":
        correct_daily(conn, cfg, content)
    else:
        correct_weekly(content)
    now = db.now_utc_iso()
    content.update(editorial_correction=dict(review="25296a6-R1-R9", previous=digest,
                   at=now, original_generated_at=old["generated_at"]), generated_at=now)
    content["revision_sources"] = revision_sources(old, content)
    if persist:
        conn.execute("BEGIN IMMEDIATE")
        try:
            latest = db.get_report(conn, period, key)
            if latest["content_json"] != record["content_json"]:
                raise ValueError(f"{key}: another writer published; no changes applied")
            db.save_report(conn, period, key, content, record["tz"], record["html_path"],
                           record["item_count"], record["model"])
        except Exception:
            conn.rollback()
            raise
    return content


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    cfg = load_config(args.config)
    with (db.connect if args.apply else db.connect_readonly)(args.db) as conn:
        for period, key in EXPECTED:
            value = apply(conn, cfg, period, key, args.apply)
            print(key, sum(len(s["items"]) for s in value["sections"]), "saved" if args.apply else "dry run OK")
