"""Export the public first pages of the indexed topics from one read-only transaction."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sys

from virt_report import db
from virt_report.config import load_config
from virt_report.processing import topics
from virt_report.render import render, public_pages


def capture(path):
    with closing(db.connect_readonly(path)) as conn:
        conn.execute("BEGIN")
        groups = topics.build_topic_groups(conn, allow_rebuild=False)
        if not groups:
            raise ValueError("Required indexed version is not available")
        return dict(rule=topics.RULE_VERSION, groups=groups,
                    detail=[topics.build_topic_detail(conn, g["key"],allow_rebuild=False) for g in groups])


def export(cfg, record):
    if record["rule"] != topics.RULE_VERSION:
        raise ValueError("Snapshot rules do not match renderer")
    root = cfg.output_dir.resolve()
    def write(target, html):
        # This compact checkout does not contain every online edition. Keep
        # its exact public permalink instead of generating a dead local link.
        def href(m):
            if not (target.parent / m[1].split("#")[0]).is_file():
                return 'href="' + cfg.render.site_url.rstrip("/") + "/" + m[1].lstrip("./") + '"'
            return m[0]
        html = re.sub(r'href="((?:\.\./)*(?:daily|weekly|monthly)/[\w-]+\.html(?:#[\w-]+)?)"', href, html)
        public_pages.write(cfg,target,html)
    write(cfg.output_dir/"topics.html",render.render_topics_html(cfg,record["groups"]))
    for t in record["detail"]:
        target = cfg.output_dir/"topics"/t["key"]/"index.html"
        if root not in target.resolve().parents:
            raise ValueError("Invalid topic path")
        write(target,render.render_topic_detail_html(cfg,t))


if __name__ == "__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode",choices=("capture","export"))
    ap.add_argument("path",type=Path)
    ap.add_argument("--config",type=Path,default=Path("config.yaml"))
    args=ap.parse_args()
    if args.mode=="capture":
        json.dump(capture(args.path),sys.stdout,ensure_ascii=False)
    else:
        export(load_config(args.config),json.loads(args.path.read_text()))
