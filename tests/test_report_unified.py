"""Local NAS viewer integration, without a running desktop app or NAS."""
import base64
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from core.report import unified
from core.report.project import Report
from core.report.public import public_report
from core.report.render import render_html


def fixture(folder):
    report = Report(folder, "Sample 1")
    sources = []
    for width in (24, 32, 40):
        with BytesIO() as buf:
            Image.new("RGB", (width, 24), "#008b80").save(buf, "PNG")
            sources.append(report.store(buf.getvalue()))

    def figure(key, point, day, versions):
        return dict(id=key, position=point, title="Scan " + key, workflow="DRR", product="DR/R",
                    source=key + ".csv", date=day, editable=True, versions=versions)

    report.data.update(status="running", port=55433, synced_utc="2026-01-01T14:00:00+00:00",
                       map=sources[2], figures=[
                           figure("first", "a", "2026-01-01", [
                               dict(src=sources[0], when="2026-01-01"),
                               dict(src=sources[1], full_src=sources[2], when="2026-01-02")]),
                           figure("second", "x", "2026-01-02", [dict(src=sources[1], when="2026-01-02")]),
                       ])
    report.layout.update(sections=[dict(title="Gate"), dict(title="Angle")],
                         figures=dict(first=dict(section="Gate"), second=dict(section="Angle")))
    return report


class TemplatePackageTests(unittest.TestCase):
    def test_missing_package_keeps_the_builtin_viewer(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "DPTK_REPORT_TEMPLATE_ZIP": "",
            "DPTK_REPORT_TEMPLATE_SHA256": "",
        }):
            report = fixture(folder)
            report.publish()
            original = report.html.read_bytes()
            self.assertNotIn(b'id="nas-data"', original)
            with patch.object(report, "render", side_effect=AssertionError("redundant render")):
                report.publish()
            self.assertEqual(original, report.html.read_bytes())

    def test_archive_requires_an_independently_pinned_digest(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"DPTK-NAS-UI-v{unified.PACKAGE_VERSION}.zip"
            with ZipFile(path, "w") as archive:
                for name in unified._RUNTIME:
                    archive.writestr("offline/" + name, name + "\r\n")
                archive.writestr("unrelated.txt", "Never loaded")
            digest = sha256(path.read_bytes()).hexdigest()
            variables = {"DPTK_REPORT_TEMPLATE_ZIP": str(path), "DPTK_REPORT_TEMPLATE_SHA256": digest}
            with patch.dict(os.environ, variables):
                self.assertEqual(unified._resource("index.html"), "index.html\n")
            with patch.dict(os.environ, dict(variables, DPTK_REPORT_TEMPLATE_SHA256="0" * 64)):
                with self.assertRaisesRegex(ValueError, "digest mismatch"):
                    unified._resource("index.html")


@unittest.skipUnless(unified._configured_package(), "Optional operator-provided NAS template")
class UnifiedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.report = fixture(tmp.name)

    def test_local_only_inert_data_and_script_hash(self):
        r = self.report
        attack = "</script><script>window.pwned=true</script>"
        r.data.update(description=attack)
        r.data["figures"][0]["source"] = r"C:\secret\one.csv"
        r.publish()
        html = r.html.read_text("utf-8")
        self.assertIn(f'data-template="{unified.VERSION}"', html)
        self.assertNotIn(attack, html)
        self.assertNotIn("secret", html.split('id="model">')[1].split("</script>")[0])
        self.assertNotIn("<script src=", html)
        for term in ("Initial Data/", "Processed Data/", "showDirectoryPicker"):
            self.assertNotIn(term, html)
        self.assertNotIn("link_seed", html)
        script, = re.findall("<script>(.*?)</script>", html, re.S)
        digest = base64.b64encode(sha256(script.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", html)
        self.assertIn("connect-src http://127.0.0.1:55433/open;", html)
        nas = html.split('id="nas-data">')[1].split("</script>")[0]
        self.assertNotIn(r.token("first"), nas)
        self.assertEqual(json.loads(nas)["device"]["intro"]["status"], "running")
        self.assertIn(r.token("first"), html)
        for other in (r.render(standalone=True).decode(), render_html(public_report(r), relative_images=True)):
            for forbidden in ("nas-data", "127.0.0.1", r.token("first"), "dptk-live", "Sample 1.assets"):
                self.assertNotIn(forbidden, other)

    def test_template_migration_only_once_and_fallback(self):
        r = self.report
        with patch.object(unified, "_configured_package", return_value=None):
            r.publish()
        before = public_report(r)
        self.assertNotIn("html_template", r.data)
        r = Report(r.folder, r.device)
        r.publish()
        self.assertEqual(public_report(r), before)
        self.assertEqual(r.data["html_template"], unified.VERSION)
        original = r.html.read_bytes(), r.catalog.read_bytes()
        with patch.object(r, "render", side_effect=AssertionError("redundant render")):
            r.publish()
        with patch.object(unified, "VERSION", "broken"), patch.object(
            unified, "_resource", side_effect=ValueError("bad template")
        ):
            with self.assertLogs(unified.__name__):
                page, version = unified.render_local(r, r._page_model())
                self.assertIsNone(page)
                self.assertIsNone(version)
                self.assertEqual((r.html.read_bytes(), r.catalog.read_bytes()), original)
                r.data["status"] = "finished"
                r.publish()
            self.assertNotIn(b'id="nas-data"', r.html.read_bytes())
            self.assertNotIn("html_template", r.data)
        r.publish()
        self.assertEqual(r.data["revision"], before["revision"] + 1)
        self.assertEqual(r.data["synced_utc"], before["synced_utc"])
        self.assertIn(b'id="nas-data"', r.html.read_bytes())
        self.assertEqual(r.data["html_sha256"], sha256(r.html.read_bytes()).hexdigest())

    def test_source_tree_includes_the_pinned_runtime(self):
        self.assertEqual(unified._ROOT, Path(__file__).resolve().parents[1] / "assets" / "report-templates")
        for name in (*unified._RUNTIME, "local.js", "local.css", "filters.js", "filters.css"):
            self.assertTrue(unified._resource(name))

    def test_shared_map_and_polarization(self):
        nas = unified._resource("app.js")
        script = unified._scripts()
        for start, end in (("function polarizationName(", "function polarizationEnergyLabels("),
                           ("function preparePolarization(", "function conditionBrowser("),
                           ("function atlasSpot(", "function atlasSpotInfo("),
                           ("function bundle(", "function plotPower("),
                           ("function views(", "function titleOf("),
                           ("const CENTER_STEP=", "function centerFileLabel("),
                           ("function browseParseHash(", "function browseViewer(")):
            self.assertIn(nas[nas.index(start):nas.index(end)], script)
        self.assertNotIn("dptkFilter(data.device)", script)

    def test_unregistered_empty_report_and_missing_metadata(self):
        r = Report(self.report.folder / "empty", "测试 1")
        r.publish()
        self.assertIn(b'id="nas-data"', r.html.read_bytes())
        self.report.experiment_root = self.report.folder / "not-present"
        self.report.publish()
        self.assertEqual(self.report.data["html_template"], unified.VERSION)

    def test_offline_browser(self):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
        proc = subprocess.run([sys.executable, "-m", "tests.test_report_unified", "--browser"],
                              env=env, capture_output=True, timeout=45)
        self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr).decode('utf8', errors='replace')[-3500:])


def exercise():
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEngineUrlRequestInterceptor
    from tests.test_report_render import _browser

    class Guard(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            if info.requestUrl().scheme() not in ("file", "data", "about", "qrc"):
                attempted.append(info.requestUrl().scheme())
                info.block(True)

    attempted = []
    app, browser, page, js, wait = _browser()
    guard = Guard()
    page.profile().setUrlRequestInterceptor(guard)
    with tempfile.TemporaryDirectory() as folder:
        r = fixture(folder)
        r.publish()
        page.load(QUrl.fromLocalFile(str(r.html)))
        wait("document.querySelector('.atlas-map button') && !!document.querySelector('.measurement-status.running')")
        js("""window.q=s=>document.querySelector(s);window.qa=s=>Array.from(document.querySelectorAll(s));
              window.tab=n=>qa('.atlas-chapter-list button')[n-1].click();
              window.chart=()=>qa('figure img.photo').find(i=>i.offsetWidth);
              window.cmd=s=>qa('figure .dptk-tools button').find(b=>b.offsetWidth&&b.textContent.includes(s));
              window.sent=[];window.fetch=async (u,o)=>{sent.push([u,o.method,o.body]);return {ok:true}};
              """)
        assert js("q('.atlas-map th[scope=col]:last-child').textContent.includes('DRR')")
        assert js("!q('.atlas-map').textContent.includes('Gate')")
        js("tab(1)")
        wait("chart()?.naturalWidth===32 && !!cmd('Undo')")
        js("cmd('Undo').click()")
        wait("chart()?.naturalWidth===24 && cmd('Redo') && !cmd('Redo').disabled")
        js("cmd('Redo').click()")
        wait("chart()?.naturalWidth===32")
        js("chart().dispatchEvent(new MouseEvent('dblclick'));chart().click()")
        wait("q('#zoom').open && q('#full').naturalWidth===32")
        js("q('#full').dispatchEvent(new MouseEvent('dblclick'));q('#zoom').close();tab(2)")
        wait("chart()?.naturalWidth===32")
        js("chart().dispatchEvent(new MouseEvent('dblclick'))")
        assert json.loads(js("JSON.stringify(sent)")) == [
            ["http://127.0.0.1:55433/open", "POST", r.token(key)] for key in ("first", "first", "second")]
        js("q('.dptk-filters summary').click();q('.dptk-filters [data-group=date]').click()")
        wait("q('.dptk-results')?.textContent.includes('2026-01-02')")
        js("""
              const s=q('.dptk-fields select[name=point]');s.value='x';s.dispatchEvent(new Event('change'))""")
        wait("q('.dptk-count').textContent.includes('1 / 2') && !q('.dptk-results').textContent.includes('2026-01-01') && chart()?.naturalWidth===32")
        js("q('.dptk-results button').click()")
        wait("q('#zoom').open && q('#full').naturalWidth===32 && !q('#zoom .condition-number')")
        js("q('#zoom').close()")
        js("q('.dptk-clear').click();q('#en').click()")
        wait("document.documentElement.lang==='en' && q('.dptk-count').textContent.includes('2 / 2')")
        js("q('[data-group=experiment]').click()")
        wait("q('.group-tabs').textContent.includes('Gate')")
        js("tab(1)")
        r.data["status"] = "finished"
        r.publish()
        js("q('.dptk-live button').click()")
        wait("q('.measurement-status.finished') && !q('iframe') && chart()?.naturalWidth===32")
        assert js("JSON.parse(q('#model').textContent).revision") == 2
        js("q('.dptk-live button').click()")
        wait("q('.dptk-live').textContent.includes('Checked') && !q('iframe')")
        # Exercise the shared page from explicit source channels. The same
        # inputs arrive out of order, and a missing channel keeps its own cell.
        from core.report.unified_data import make_documents
        for n in (4, 3):
            model = public_report(r)
            target = Path(folder) / f"channels-{n}.html"
            model["sections"] = [dict(title="Gate")]
            records, plots = {}, []
            for name in ("KpKp", "KK", "KpK", "KKp")[:n]:
                source = f"{name}_Sample_p1_700nmc_0.4sx10_TG-1BG=0_PIXIS.csv"
                records[source] = dict(batch="test", start="2026-01-01T00:00:00Z", status="completed")
                plot = dict(model["figures"][1], id=name, section="Gate", title="Gate sweep",
                            position="p1n1", point="p1", field="9 T", scan="TG+BG", source=source)
                plots.append(plot)
            model["figures"] = plots
            index, doc = make_documents(model, records)
            target.write_text(unified.document(dict(model, assets=r.assets.name), index, doc), encoding="utf8")
            page.load(QUrl.fromLocalFile(str(target)))
            wait(f"location.pathname.endsWith('channels-{n}.html') && !!document.querySelector('.group-tabs button')")
            js("document.querySelector('.atlas-chapter-list button').click()")
            wait("document.querySelectorAll('.section:not([hidden]) .pol-grid .cell').length===4")
            labels = json.loads(js("""JSON.stringify(Array.from(document.querySelectorAll('.pol-label'),
                b=>b.firstChild.textContent.split(' · ')[1]))"""))
            assert labels == ["KK", "KK′" if n == 4 else "", "K′K", "K′K′"], labels
            assert js("document.querySelectorAll('.pol-grid .pol-pane').length") == n
            assert js("/缺少对应测量|Missing measurement/.test(document.body.innerText)") == (n == 3)
        # Two completed averages with different representative CSV suffixes
        # supersede the single captures at the same gate. Another wavelength
        # is a separate pair. Keep the original records reachable.
        model = public_report(r)
        model["sections"] = [dict(title="Gate")]
        records, plots = {}, []
        for center, count, batch in ((700, 1, "old"), (700, 12, "new"), (665, 1, "other")):
            for angle in (30, 75):
                suffix = ("_rep01" if angle == 30 else "_rep06_001") if count == 12 else ""
                source = f"Test_p1n1_9T_3.6KREF_{center}nmc_0.4sx10_RotIn{angle}deg_TG-1BG=0_PIXIS{suffix}.csv"
                records[source] = dict(batch=batch, start="2026-01-01T00:00:00Z", status="completed")
                plot = dict(model["figures"][1], id=batch + str(angle), section="Gate", point="p1",
                            title=f"p1n1 · In {angle}° · TG−BG = 0 V", position="p1n1", angle=f"In {angle}°",
                            field="9 T", scan="TG+BG", gate=0, drr_background="N", source=source,
                            average_count=count, card=batch + str(angle))
                plot["versions"] = [dict(plot["versions"][-1], source=source, average_count=count)]
                plots.append(plot)
        model["figures"] = plots
        index, doc = make_documents(model, records)
        # The real reader supplies a batch only after verifying all members
        # of an average. Feed that resolved record to the synthetic viewer.
        for item in doc["sections"][0]["items"]:
            if item["average_count"] == 12:
                item["acquisition"] = records[item["source"]]
        target = Path(folder) / "averaged.html"
        target.write_text(unified.document(dict(model, assets=r.assets.name), index, doc), encoding="utf8")
        page.load(QUrl.fromLocalFile(str(target)))
        wait("location.pathname.endsWith('averaged.html') && !!document.querySelector('.bv-pair')")
        assert js("document.querySelector('.bv-pair').getAttribute('aria-pressed')") == "true"
        assert js("document.querySelector('.bv-pair-options [aria-pressed=true]').innerText") == "700 nm"
        assert js("document.querySelectorAll('.bv-stage .pol-pane img').length") == 2
        assert js("document.querySelector('.bv-stage .pol-rail select').options.length") == 1
        selected = "document.querySelector('.bv-stage .pol-rail select').selectedOptions[0]"
        assert js(selected + ".textContent.includes('new')")
        assert js("document.querySelector('.bv-history') !== null")
        labels = js("Array.from(document.querySelectorAll('.bv-stage .pol-label'), b=>b.innerText).join(' ')")
        assert "RotIn 30°" in labels and "RotIn 75°" in labels
        js("document.querySelector('.bv-history').click()")
        assert js("document.querySelector('.bv-stage .pol-rail select').options.length") == 2
        assert not attempted, attempted
        browser.close()
        page.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    if "--browser" in sys.argv:
        exercise()
    else:
        unittest.main()
