"""Content-addressed presentation data, also loadable directly from file://."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from virt_report import mechanisms


def bundle(name: str, values: dict) -> tuple[str, bytes]:
    # External script (not inline HTML); no fetch/CORS dependency in offline exports.
    data = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    body = ("for(const [id,value] of Object.entries(" + data + ")){"
            "const node=document.getElementById(id);if(node)node.textContent=JSON.stringify(value);}\n").encode()
    digest = hashlib.sha256(body).hexdigest()[:16]
    return f"{name}-{digest}.js", body


def write(assets: Path, payload: tuple[str, bytes]) -> None:
    from virt_report.industry import write_text
    name, body = payload
    path = assets / name
    if not path.exists() or path.read_bytes() != body:
        write_text(path, body.decode("utf-8"))


@lru_cache(maxsize=32)
def article(slug: str) -> tuple[str, bytes] | None:
    entry = mechanisms.get_article(slug)
    if not entry or not entry.get("execution_demo"):
        return None
    if entry.get("flow") == "virtio-blk-read":
        values = {"virtio-blk-read-data": mechanisms.get_flow(entry["flow"]),
                  "block-io-scenarios-data": mechanisms.get_io_scenarios()}
    else:
        from virt_report.execution_demos import get_demo
        values = {"execution-demo-data": get_demo(entry["execution_demo"])}
    return bundle("lab-" + slug, values)
