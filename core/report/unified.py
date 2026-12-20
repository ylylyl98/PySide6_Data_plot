"""Versioned local NAS viewer. Only verified local code may run in a live report."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from functools import lru_cache
import json
import os
import re
from zipfile import BadZipFile
import logging
from pathlib import Path

from .check_update import ARCHIVE_LIMIT, DIGEST, open_regular
from .render import _INDEX, _payload
from .template_store import MEMBERS, MIN_VERSION, cached_templates, runtime_files

_LOG = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[2] / "assets" / "report-templates"
PACKAGE_VERSION = MIN_VERSION
VERSION = f"nas-v{PACKAGE_VERSION}+local.1"
# The NAS runtime is supplied by the operator through local configuration.
_RUNTIME = MEMBERS


def _configured_package():
    path = Path(os.environ.get("DPTK_REPORT_TEMPLATE_ZIP", ""))
    digest = os.environ.get("DPTK_REPORT_TEMPLATE_SHA256", "")
    if (path.is_absolute() and not str(path).startswith(("//", "\\\\"))
            and path.name == f"DPTK-NAS-UI-v{PACKAGE_VERSION}.zip"
            and DIGEST.fullmatch(digest)):
        return path, digest
    return None


@lru_cache(maxsize=1)
def _verified_package(path, expected_digest):
    """Load only the verified runtime without extracting or executing the ZIP."""
    with open_regular(path) as (stream, size):
        if size < 1 or size > ARCHIVE_LIMIT:
            raise ValueError("Invalid template archive size")
        data = stream.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != expected_digest:
        raise ValueError("Template archive digest mismatch")
    return runtime_files(data)


def _resource(name):
    if name in _RUNTIME:
        package = _configured_package()
        if package is None:
            raise ValueError("Configure a reviewed local NAS template package")
        return _verified_package(*package)[name]
    return (_ROOT / name).read_text(encoding="utf-8")


def wants_migration(current):
    # Only the first explicit v17 opt-in migrates an unchanged classic page.
    # Signed updates take effect on a regular render or an explicit refresh.
    return current is None and _configured_package() is not None


def _replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError("Incompatible NAS template")
    return text.replace(old, new)


def _function(js, start, end, replacement):
    """Adapt only the pinned viewer's IO functions. Fail closed on changes."""
    old = js[js.index(start):js.index(end, js.index(start))]
    return _replace(js, old, replacement + "\n")


def _scripts(resources=None):
    # Don't start a second app in the short-lived, opaque polling frame.
    reader = _replace(_INDEX, "report:unchanged", """nas:unchanged ? null : JSON.parse(document.getElementById('nas-data').textContent),
            report:unchanged""")
    # The NAS ZIP downloader contains site-only path rules and is never
    # needed for an image-only local document. Verify it without embedding it.
    def resource(name):
        return resources[name] if resources is not None else _resource(name)

    resource("offline.js")
    js = resource("app.js")
    # Use only this report's title/note/translation pairs. The site dictionary
    # contains prose and source paths for unrelated measurements.
    js = _function(js, "const narrativeTranslations = new Map([", "function narrative(text)",
                   "const narrativeTranslations = new Map();")
    js = _function(js, "function getDoc(path,key){", "function listing(){", """
async function getDoc(path,key){
 const data=JSON.parse($('nas-data').textContent);
 if(key==='INDEX' && path==='index'){
  const entry=data.index.devices[0];
  entry.figures=dptkModel.figures.length;
  entry.structure=data.device.intro.title;
  return data.index;
 }
 if(key==='DEVICE' && path==='data/'+data.device.id){dptkFilterPanel();return data.device;}
 throw Error('Unknown offline report');
}""")
    js = _function(js, "function source(id){", "function preview(id){",
                   "function source(id){return dptkSource(id)}")
    # A local document has no server, no second viewer or NAS file list.
    js = _function(js, "function viewerPath(d){", "function dptkImagePath(src,id){",
                   "function viewerPath(){return null}")
    js = _replace(js, "const local=location.protocol==='file:', host=!local && location.pathname.startsWith('/reports/');",
                  "const local=true, host=false;")
    fallback, = re.findall(r"const id=route\.id\|\|'[^'\n]+';", js)
    js = _replace(js, fallback, "const id=index.devices[0].id;")
    js = _function(js, "const validDeviceId=id=>", "const validFigureId=id=>",
                   "const validDeviceId=id=>id===index.devices[0].id;")
    js = _replace(js, "dom('div',material(d.structure),'material')", "dom('div',d.structure,'material')")
    js = _replace(js, "all.length?unit(all)+' 处理数据':'暂无可核实的处理数据'", "''")
    js = _replace(js, "if(host)info.append(link('查询原始文件 ↗',originalFilesURL(d)));",
                  "info.append(dptkCounts(d));")
    for parent in ("desc", "text"):
        js = _replace(js, f";{parent}.append(row)\n  }}", f";{parent}.append(row);dptkSpot(row,mark)\n  }}")
    # Anchor the local controls to the item & version, never to PNG bytes.
    for anchor, inserted in (
        ("const enlarged=views(group),normal=", "const enlarged=dptkViews(group),normal="),
        ("body.replaceChildren(chart,evidenceUI([i]),tools(i));",
         "body.replaceChildren(chart,evidenceUI([i]),tools(i));dptkChart(chart,tabs,choices,n,change);"),
        ("$('full').src=source(key);", "$('full').src=source(key);dptkZoom(choice,options,update);"),
        ("img.onclick=()=>zoom(pos);", "img.onclick=()=>zoom(pos);dptkClick(img,current(k));"),
        ("const single=tile.onclick;", "dptkClick(tile,()=>current(k));const single=tile.onclick;"),
        ("img.onclick=null;tile.append(img,dom('span',caption(item)));",
         "img.onclick=null;tile.append(img,dom('span',caption(item)));dptkClick(tile,views([item])[0]);"),
        ("zoomPhoto(current(k).id,[],", "zoomPhoto(current(k).id,[current(k)],"),
        ("zoomPhoto(list[pos].item.images[0],[],", "zoomPhoto(list[pos].item.images[0],[views([list[pos].item])[0]],"),
    ):
        js = _replace(js, anchor, inserted)
    start = "init().catch(e=>{$('content').textContent='报告索引无法读取。'+e.message});"
    js = _replace(js, start, "")
    return "\n".join(("(() => {", "'use strict';", reader,
                      js, _resource("local.js"), _resource("filters.js"), start, "})();"))


def document(model, index, device, resources=None, version=VERSION):
    """One offline HTML entry, two inert JSON blocks, one data-independent script."""
    payload = _payload(model)
    nas = json.dumps(dict(index=index, device=device), ensure_ascii=False,
                     separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    html = resources["index.html"] if resources is not None else _resource("index.html")
    site_style = resources["app.css"] if resources is not None else _resource("app.css")
    style = site_style + "\n" + _resource("local.css") + "\n" + _resource("filters.css")
    script = _scripts(resources)
    if "</script" in script.lower() or "</style" in style.lower():
        raise ValueError("Invalid inline template boundary")
    digest = b64encode(sha256(script.encode()).digest()).decode()
    policy = ("default-src 'none'; base-uri 'none'; form-action 'none'; "
              f"script-src 'sha256-{digest}'; style-src 'unsafe-inline'; img-src file: 'self'; frame-src file:;")
    port = model.get("port")
    if type(port) is int and 1024 <= port <= 65535:
        policy += f" connect-src http://127.0.0.1:{port}/open;"
    meta = f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
    html = _replace(html, '<link rel="stylesheet" href="app.css">', meta + f"<style>{style}</style>")
    html = _replace(html, '<script defer src="offline.js"></script><script defer src="app.js"></script>', "")
    html = _replace(html, "LAB DATA / LOCAL NAS", "DPTK / OFFLINE")
    html = _replace(html, '<button id="review">', '<button hidden id="review">')
    ident = int(sha256((version + payload + nas).encode()).hexdigest()[:24], 16)
    html = _replace(html, "<body>", f'<body data-revision="{int(model["revision"])}" '
                    f'data-content="{ident}" data-template="{version}">')
    return _replace(html, "</body>", f'<script type="application/json" id="model">{payload}</script>'
                    f'<script type="application/json" id="nas-data">{nas}</script>'
                    f'<script>{script}</script></body>')


def validate_runtime(resources):
    """Check the offline shell and every hook required by the local adapter."""
    if resources.keys() != set(MEMBERS) or not all(resources.values()):
        raise ValueError("Incomplete offline runtime")
    document(dict(revision=1, figures=[], assets="Example.assets"), {}, {}, resources)


def _templates():
    for release, resources in cached_templates():
        yield f"nas-v{release.version}+local.1", resources
    if _configured_package() is not None:
        yield VERSION, None


def render_local(report, model):
    """A missing/incompatible template must not block collection or sharing."""
    from itertools import chain

    templates = iter(_templates())
    first = next(templates, None)
    if first is None:
        return None, None
    from .public import public_report
    from .unified_data import local_documents

    try:
        public = public_report(report)
        index, device = local_documents(public, report.experiment_root, report.data["figures"])
        # Use the same redacted prose in both JSON blocks. Only the local
        # editor block can carry opaque figure bindings, never source paths.
        for row, original in zip(public["figures"], model["figures"], strict=True):
            if row["id"] != original["id"]:
                raise ValueError("Inconsistent local figure identity")
            if original.get("token"):
                row["token"] = original["token"]
        live = dict(public, assets=model["assets"], port=model.get("port"))
        for version, resources in chain((first,), templates):
            try:
                return document(live, index, device, resources, version), version
            except (OSError, BadZipFile, ValueError, TypeError, KeyError, IndexError, RuntimeError):
                _LOG.warning("Local NAS template is incompatible. Trying the previous viewer.")
    except (OSError, BadZipFile, ValueError, TypeError, KeyError, IndexError, OverflowError, RuntimeError) as error:
        _LOG.warning("Local NAS template unavailable (%s). Using the built-in viewer.", type(error).__name__)
    return None, None
