"""Publication metadata shared by the HTTP service and offline exports."""
from __future__ import annotations

import html
import re
from pathlib import Path
from xml.etree import ElementTree as ET

LANDINGS = {"about", "versions", "conferences", "conference-papers", "academic-conferences",
            "mechanisms", "topics", "kvm-forum"}
ARCHIVES = {"daily", "weekly", "monthly", "industry"}
_STATUS = re.compile(r'<span class="foot-note"><a href="(?:[^"]*/)?metrics\.html">运行状态</a></span>')
_GENERATED_META = re.compile(r'<link rel="canonical" href="[^"]+"><meta property="og:url" content="[^"]+">'
                             r'<meta property="og:title" content="[^"]*">(?:<meta (?:property="og:(?:type|description)"|'
                             r'name="twitter:card") content="[^"]*">)*')


def canonical(path: str) -> str | None:
    path = path.strip("/")
    if path.endswith("/index.html"):
        path = path[:-11]
    if path in ("", "index.html"):
        return "/"
    if path in ARCHIVES:
        return f"/{path}/"
    name = path.removesuffix(".html")
    if name in LANDINGS:
        return f"/{name}.html"
    if re.fullmatch(r"topics/[a-z-]+", name):
        return f"/{name}/"
    if re.fullmatch(r"daily/\d{4}-\d{2}-\d{2}|weekly/\d{4}-W\d{2}|monthly/\d{4}-\d{2}|"
                    r"industry/(?:archive|overview|[0-9]{4}-W[0-9]{2})|"
                    r"mechanisms/[a-z0-9-]+|kvm-forum/[0-9]{4}", name):
        return f"/{name}.html"
    return None


def document(body: str, path: str, site_url: str, *, offline: bool = False) -> str:
    base = site_url.rstrip("/")
    if offline:
        status = f'<span class="foot-note"><a href="{html.escape(base, quote=True)}/metrics.html">运行状态</a></span>'
        body = _STATUS.sub(lambda _: status if base else "", body, count=1)
    public = canonical(path)
    head, sep, rest = body.partition("</head>")
    if not sep or "noindex" in head:
        return body
    head = _GENERATED_META.sub("", head, count=1)
    if not public or not base or 'rel="canonical"' in head:
        return head + sep + rest
    title = html.escape(html.unescape(head.partition("<title>")[2].partition("</title>")[0]), quote=True)
    url = html.escape(base + public, quote=True)
    meta = (f'<link rel="canonical" href="{url}"><meta property="og:url" content="{url}">'
            f'<meta property="og:title" content="{title}"><meta property="og:type" content="website">'
            '<meta name="twitter:card" content="summary">')
    desc = re.search(r'<meta name="description" content="([^"]*)"', head)
    if desc:
        value = html.escape(html.unescape(desc[1]), quote=True)
        meta += f'<meta property="og:description" content="{value}">'
    return head + meta + sep + rest


def write(config, path: Path, body: str) -> None:
    from virt_report.industry import write_text
    write_text(path, document(body, path.relative_to(config.output_dir).as_posix(),
                              config.render.site_url, offline=True))


def sitemap(base: str, paths) -> str:
    root = ET.Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    for path in sorted({p for raw in paths if (p := canonical(raw))}):
        ET.SubElement(ET.SubElement(root, "url"), "loc").text = base.rstrip("/") + path
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode()


def robots(base: str) -> str:
    return ("User-agent: *\nDisallow: /api/\nDisallow: /metrics\n"
            + (f"Sitemap: {base.rstrip('/')}/sitemap.xml\n" if base else ""))


def export_discovery(config) -> None:
    from virt_report.industry import write_text
    root, base = config.output_dir, config.render.site_url
    write_text(root / "robots.txt", robots(base))
    if base:
        paths = (p.relative_to(root).as_posix() for p in root.rglob("*.html")
                 if "noindex" not in p.read_text(encoding="utf-8").partition("</head>")[0])
        write_text(root / "sitemap.xml", sitemap(base, paths))
    else:
        (root / "sitemap.xml").unlink(missing_ok=True)
