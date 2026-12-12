"""Merged articles retain old bookmarks without duplicating the catalogue."""
import io
import json
import re
import shutil
import subprocess
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import pytest

from virt_report import editorial_search, mechanisms, server
from virt_report.config import Config, Render
from virt_report.render import render


MERGES = {
    'live-upgrade-overview': 'qemu-cpr-transfer',
    'qemu-pcie-hotplug': 'hotplug',
    'libvirt-rpc': 'libvirt-internals',
    'kvm-vcpu-requests': 'kvm-vcpu-run',
    "virtio-gpu-rendering": "virtio-gpu",
    "vm-startup": "libvirt-domain-start",
    "live-upgrade": "qemu-cpr-transfer",
    "kvm-internals": "kvm-vcpu-run",
    "cpu-execution": "cpu-virtualization",
    "memory-access": "memory-virtualization",
    "interrupt-delivery": "interrupt-virtualization",
    "kvm-virtio-interrupt": "interrupt-virtualization",
    "qemu-network-tx": "network-io",
    "virtio-net-rx": "network-io",
    "virtio-blk-read": "qemu-virtio-blk",
    "virtio-gpu-execution": "virtio-gpu",
    "migration": "qemu-memory-migration",
}
OLD_ANCHORS = {
    'live-upgrade-overview': {'preface', 'scope', 'qemu', 'kvm', 'handoff', 'vfio',
                              'evaluation', 'history', 'sources'},
    'qemu-pcie-hotplug': {'preface', 'evolution', 'topology', 'addition', 'removal',
                          'structures', 'failure', 'implementation', 'summary', 'sources'},
    'libvirt-rpc': {'preface', 'layers', 'framing', 'dispatch', 'responses', 'summary', 'sources'},
    'kvm-vcpu-requests': {'preface', 'design', 'example', 'kick', 'ordering', 'completion',
                          'evaluation', 'summary', 'sources'},
    "virtio-gpu-rendering": {"preface", "transport", "render", "video-support",
                             "decode", "encode", "completion", "evolution", "sources"},
    "vm-startup": {"preface", "state", "process", "example", "evolution",
                   "evaluation", "reading", "sources"},
    "live-upgrade": {"preface", "state", "process", "example", "evolution",
                     "evaluation", "reading", "sources"},
    "kvm-internals": {"preface", "objects", "execution", "resources",
                      "coordination", "evolution", "summary", "reading", "sources"},
    "cpu-execution": {"preface", "walkthrough", "comparison", "evolution", "sources"},
    "memory-access": {"preface", "walkthrough", "address-routing", "comparison", "evolution", "sources"},
    "interrupt-delivery": {"preface", "walkthrough", "comparison", "evolution", "sources"},
    "kvm-virtio-interrupt": {"preface", "notification", "msix", "delivery", "structures",
                             "irqfd", "implementation", "evolution", "sources"},
    "qemu-network-tx": {"preface", "interfaces", "virtqueue", "flow", "notification",
                         "implementation", "evolution", "evaluation", "sources"},
    "virtio-net-rx": {"preface", "ownership", "receive", "napi", "races", "implementation",
                       "evolution", "sources"},
    "virtio-blk-read": {"preface", "walkthrough", "comparison", "persistence", "verification", "sources"},
    "virtio-gpu-execution": {"preface", "walkthrough", "completion", "sources"},
    "migration": {"preface", "state", "process", "example", "evolution",
                  "evaluation", "reading", "sources", "process-part-1", "process-part-2"},
}


class LinksAndIds(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.links = []
        self.scripts = []
        self.canonical = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "a":
            self.links.append(attrs.get("href", ""))
        if tag == "script":
            self.scripts.append(attrs)
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical.append(attrs.get("href"))


def _forbid_database(*_args, **_kwargs):
    pytest.fail("Mechanism redirects and article exports must not open the database")


@pytest.fixture
def no_database(monkeypatch):
    monkeypatch.setattr(server.db, "connect", _forbid_database)
    monkeypatch.setattr(server.db, "connect_readonly", _forbid_database)


def _request(path, method):
    handler = object.__new__(server.make_handler(Config()))
    handler.path = path
    handler.headers = {}
    handler.wfile = io.BytesIO()
    statuses = []
    headers = {}
    handler.send_response = statuses.append
    handler.send_header = lambda name, value: headers.__setitem__(name, value)
    handler.end_headers = lambda: None
    getattr(handler, f"do_{method}")()
    assert len(statuses) == 1
    return statuses[0], headers, handler.wfile.getvalue()


def test_consolidated_catalogue_has_unique_canonical_articles():
    slugs = [article["slug"] for article in mechanisms.articles()]
    assert len(slugs) == len(set(slugs)) == 54
    assert set(slugs).isdisjoint(MERGES)
    assert {entry["slug"]: entry["target"] for entry in mechanisms.redirects()} == MERGES
    catalogue = LinksAndIds(render.render_mechanisms_html(Config()))
    article_links = [link.removeprefix("mechanisms/").removesuffix(".html")
                     for link in catalogue.links
                     if re.fullmatch(r"mechanisms/[a-z0-9-]+\.html", link)]
    assert Counter(article_links) == Counter(slugs)
    assert len(catalogue.ids) == len(set(catalogue.ids))


def test_removed_articles_are_not_indexed_as_results_or_related_reading():
    removed = {'cpu-model-migration', 'qemu-qcow2', 'qemu-virtio-mem',
               'qemu-live-block-operations', 'virtio-balloon'}
    assert all(mechanisms.get_article(slug) is None for slug in removed)
    documents = editorial_search._editorial_documents()
    assert removed.isdisjoint(document['slug'] for document in documents)
    for article in mechanisms.articles():
        page = render.render_mechanisms_html(Config(), article['slug'])
        assert all(f'{slug}.html' not in page for slug in removed)


def test_export_includes_legacy_redirects_without_touching_reports(tmp_path, no_database):
    output = tmp_path / "site"
    reports = {}
    for relative in ("daily/2026-10-18.html", "weekly/2026-W42.html",
                     "monthly/2026-09.html", "index.html"):
        path = output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"historical snapshot: {relative}".encode())
        reports[path] = (path.read_bytes(), path.stat().st_mtime_ns)
    config = Config(render=Render(output_dir=output))
    retired = [output / "mechanisms" / "virtio-balloon.html",
               output / "assets" / "balloon-page-handoff.svg"]
    for path in retired:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("retired export", encoding="utf-8")
    paths = render.render_mechanisms(config)
    assert not any(path.exists() for path in retired)
    assert len(paths) == len(set(paths)) == (
        1 + len(mechanisms.articles()) + len(MERGES) + 1
    )
    for old, target in MERGES.items():
        path = output / "mechanisms" / f"{old}.html"
        assert path in paths
        parsed = LinksAndIds(path.read_text(encoding="utf-8"))
        assert parsed.canonical == [f"{target}.html"]
        assert f"{target}.html" in parsed.links
        assert len(parsed.scripts) == 1
        script = dict(parsed.scripts[0])
        assert json.loads(script.pop('data-anchors')) == mechanisms.get_redirect(old)['anchors']
        assert script == {
            "src": "../assets/mechanism-redirect.js",
            "data-target": f"{target}.html", "defer": None,
        }
        assert (output / "mechanisms" / f"{target}.html").is_file()
    assert (output / "assets" / "mechanism-redirect.js").is_file()
    kvm_redirect = (output / 'kvm' / 'index.html').read_text(encoding='utf-8')
    assert LinksAndIds(kvm_redirect).canonical == ['../mechanisms.html#kvm-internals']
    assert 'http-equiv="refresh" content="0; url=../mechanisms.html#kvm-internals"' in kvm_redirect
    assert 'mechanism-book-chapter' not in kvm_redirect
    assert not (output / 'mechanisms' / 'cpu-model-migration.html').exists()
    assert not (output / 'mechanisms' / 'qemu-qcow2.html').exists()
    assert not (output / 'mechanisms' / 'qemu-virtio-mem.html').exists()
    assert not (output / 'mechanisms' / 'qemu-live-block-operations.html').exists()
    for path, (body, modified) in reports.items():
        assert path.read_bytes() == body
        assert path.stat().st_mtime_ns == modified


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("old,target", MERGES.items())
def test_http_legacy_routes_use_308_without_database(old, target, method, no_database):
    status, headers, body = _request(f"/mechanisms/{old}.html", method)
    assert status == 308
    assert headers["Location"] == f"/mechanisms/{target}.html"
    assert headers["Content-Length"] == "0"
    assert body == b""


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
def test_http_redirect_retains_interactive_state(method, no_database):
    status, headers, body = _request('/mechanisms/cpu-execution.html?scenario=mmio&step=exit', method)
    assert status == 308
    assert headers['Location'] == '/mechanisms/cpu-virtualization.html?scenario=mmio&step=exit'
    assert body == b''


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
@pytest.mark.parametrize('path', ['/kvm', '/kvm/', '/kvm/index.html', '/kvm.html'])
def test_old_kvm_entry_redirects_to_the_shared_catalogue(path, method, no_database):
    status, headers, body = _request(path, method)
    assert status == 308
    assert headers['Location'] == '/mechanisms.html#kvm-internals'
    assert headers['Content-Length'] == '0'
    assert body == b''


@pytest.mark.parametrize("slug", ["unknown-article", "base", "qemu-cpr-transfer-old",
                                 "cpu-model-migration", "qemu-qcow2", "qemu-virtio-mem",
                                 "qemu-live-block-operations", "virtio-balloon"])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_unregistered_articles_are_not_redirected(slug, method, no_database):
    assert mechanisms.get_redirect(slug) is None
    assert render.render_mechanisms_html(Config(), slug) is None
    status, headers, body = _request(f"/mechanisms/{slug}.html", method)
    assert status == 404
    assert "Location" not in headers
    if method == "GET":
        assert "页面不存在" in body.decode() and b'href="/search.html"' in body
    else:
        assert body == b""


@pytest.mark.parametrize("old,target", MERGES.items())
def test_legacy_bookmark_anchors_survive_near_relevant_sections(old, target):
    html = render.render_mechanisms_html(Config(), target)
    parsed = LinksAndIds(html)
    assert len(parsed.ids) == len(set(parsed.ids))
    assert OLD_ANCHORS[old] <= set(parsed.ids)
    redirect = mechanisms.get_redirect(old)
    sections = {section["id"] for section in mechanisms.get_article(target)["sections"]}
    for legacy, destination in redirect["anchors"].items():
        assert destination in sections
        alias = re.search(r'<span\b(?=[^>]*\bid="' + re.escape(legacy)
                          + r'")(?=[^>]*\baria-hidden="true")[^>]*></span>', html)
        assert alias is not None, (old, legacy, destination)
        following = html[alias.end():]
        # Several old anchors may point to the same section, but no unrelated
        # content should separate the bookmark from its destination heading.
        following = re.sub(r'^(?:\s*<span\b(?=[^>]*\baria-hidden="true")'
                           r'[^>]*></span>)*',
                           '', following).lstrip()
        assert following.startswith(f'<section id="{destination}"'), (
            old, legacy, destination,
        )


def test_all_internal_article_links_and_fragments_resolve():
    pages = {"/mechanisms.html": render.render_mechanisms_html(Config())}
    pages.update({f"/mechanisms/{article['slug']}.html":
                  render.render_mechanisms_html(Config(), article["slug"])
                  for article in mechanisms.articles()})
    pages.update({f"/mechanisms/{old}.html": render.render_mechanisms_html(Config(), old)
                  for old in MERGES})
    parsed = {path: LinksAndIds(html) for path, html in pages.items()}
    for source, document in parsed.items():
        for link in document.links:
            resolved = urlsplit(urljoin(f"https://example.test{source}", link))
            if resolved.netloc != "example.test":
                continue
            if not (resolved.path.startswith("/mechanisms/")
                    or resolved.path == "/mechanisms.html" or resolved.path == '/kvm/'):
                continue
            assert resolved.path in parsed, (source, link, resolved.path)
            target_path = resolved.path
            slug = target_path.rsplit("/", 1)[-1].removesuffix(".html")
            if slug in MERGES:
                target_path = f"/mechanisms/{MERGES[slug]}.html"
            if resolved.fragment:
                assert unquote(resolved.fragment) in parsed[target_path].ids, (
                    source, link, target_path,
                )


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is optional")
def test_static_redirect_preserves_query_and_bookmark_and_rejects_external_target():
    script = render.ASSETS_DIR / "mechanism-redirect.js"
    program = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
for (const target of ['libvirt-domain-start.html', 'qemu-cpr-transfer.html',
                       'kvm-vcpu-run.html', 'virtio-gpu.html',
                       'https://evil.test/', '../base.html']) {
  const calls = [];
  vm.runInNewContext(source, {
    document: {querySelector: () => ({dataset: {target}})},
    window: {location: {search: '?from=bookmark', hash: '#process',
                       replace: value => calls.push(value)}}
  });
  const expected = /^[a-z0-9-]+\.html$/.test(target)
    ? [target + '?from=bookmark#process'] : [];
  assert.deepEqual(calls, expected);
}
"""
    result = subprocess.run(["node", "-e", program, str(script)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
