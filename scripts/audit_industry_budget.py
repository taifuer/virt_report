"""Replay a saved industry desk without fetching sources, calling a model or writing data."""
import argparse
import json
from pathlib import Path

from virt_report import industry_auto as auto, industry_watch as watch
from virt_report.config import load_config


def audit(config, desk: Path) -> dict:
    material = json.loads((desk / "research.json").read_text())
    for row in material["candidates"]:
        row["score"] = watch._score(row["title"], row.get("excerpt", ""))
    use, rejected = watch.writer_candidates(config, material, auto.EVIDENCE)
    output = auto.budget_audit(config, material, use, rejected, {}, writer_ran=False)
    result = {"week": material["week"], "raw": len(material["candidates"]), "replay": output, "historical": None}
    selection = desk / "selection.json"
    if selection.exists():
        saved = json.loads(selection.read_text())
        # The original audit logged collection gates before writing; after a
        # completed run the remaining reasons are writer or validation decisions.
        gates = {"往期已刊登", "未进入输入预算", "没有本期事件日或发布日期", "缺少可引用的官方材料",
                 "例行地域、价格或报名通知", "摘要缺少官方订阅来源、独立链接或发布日期", "摘要只有标题或缺少可引用的变化",
                 "链接不属于该来源收录的官方渠道", "同一公告的重复来源", "待选"}
        historical = {}
        for k in ("engineering", "observation"):
            records = [saved[r["id"]] for r in material["candidates"] if r["id"] in saved and
                       (r["score"] >= 8) == (k == "engineering") and saved[r["id"]].get("reason") not in gates]
            n = sum(r.get("reason") == "入选" for r in records)
            historical[k] = dict(input=len(records), published=n, publication_rate=n / len(records) if records else None,
                                 writer_picks=(sum(bool(r.get("writer_selected")) for r in records)
                                               if any("writer_selected" in r for r in saved.values()) else None))
        result["historical"] = historical
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desk", type=Path, nargs="+", help="Saved desk or its revision subdirectory")
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()
    for desk in args.desk:
        print(json.dumps(audit(load_config(args.config), desk), ensure_ascii=False))
