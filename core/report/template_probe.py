"""Smoke-test a verified template with a synthetic offline report."""
import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from .unified import document
from .unified_data import make_documents


def probe(resources):
    """Run only in the time-limited installer process, before activation."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_QUICK_BACKEND"] = "software"
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} --disable-background-networking --disable-gpu"
    from PySide6.QtCore import QEventLoop, QTimer, QUrl
    from PySide6.QtWebEngineCore import (
        QWebEnginePage, QWebEngineProfile, QWebEngineUrlRequestInterceptor,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    class Offline(QWebEngineUrlRequestInterceptor):
        blocked = False

        def interceptRequest(self, info):
            url = info.requestUrl()
            if url.scheme() in ("data", "about"):
                return
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                if path.is_relative_to(directory) and ".." not in path.parts:
                    return
            self.blocked = True
            info.block(True)

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    image = buf.getvalue()
    name = sha256(image).hexdigest() + ".png"
    fig = dict(id="curve", kind="DR/R", product="DR/R", title="Synthetic reflection",
               width=1, point="A", position="A", token="f"*64, versions=[dict(src="images/" + name)])
    report = dict(format="dptk-report", schema=1, report_id="synthetic", revision=1,
                  device="DEMO", title="Synthetic report", sections=[], status="running",
                  points=[dict(name="A", x=.4, y=.5), dict(name="B", x=.6, y=.5)],
                  figures=[fig, dict(fig, id="other", point="B", position="B")])
    index, device = make_documents(report)
    html = document(dict(report, assets="Example.assets", port=55433), index, device, resources)
    with TemporaryDirectory(prefix="dptk-template-probe-") as folder:
        directory = Path(folder).resolve()
        path = directory / "Example.assets" / "images" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(image)
        target = directory / "probe.html"
        target.write_text(html, encoding="utf-8")
        app = QApplication([])
        profile = QWebEngineProfile()
        guard = Offline(profile)
        profile.setUrlRequestInterceptor(guard)
        page = QWebEnginePage(profile)
        view = QWebEngineView()
        view.resize(1100, 800)
        view.setPage(page)
        view.show()
        loop = QEventLoop()
        timer = QTimer()
        timeout = QTimer()
        timeout.setSingleShot(True)
        passed = pending = False

        def on_result(value):
            nonlocal pending, passed
            pending = False
            if value:
                passed = True
                loop.quit()

        def inspect():
            nonlocal pending
            if not pending:
                pending = True
                page.runJavaScript(
                    """(() => {
                      const map = document.querySelector('.atlas-map button[data-spot="A"]');
                      if (!window.probeSelected && map
                          && document.querySelector('.measurement-status.running')
                          && document.querySelector('.dptk-filters')) {
                          window.probeSelected = true;
                          map.click();
                      }
                      const group = document.querySelector('.browse-groups button[data-group]');
                      if (window.probeSelected && !window.probeGroupSelected && group?.offsetWidth) {
                          window.probeGroupSelected = true;
                          group.click();
                      }
                      const chart = document.querySelector('.bv-stage img');
                      if (chart && !window.probeChartVisible) {
                          window.probeChartVisible = true;
                          chart.scrollIntoView();
                      }
                      const open = Array.from(document.querySelectorAll('.bv-stage .dptk-tools button'))
                        .find(b=>b.textContent.includes('Open latest in DPTK'));
                      if (window.probeSelected && chart?.naturalWidth===8 && open && !window.probeOpened) {
                          window.probeOpened = true;
                          const fetch = window.fetch.bind(window);
                          window.fetch = (url, request) => {
                              if (String(url)==='http://127.0.0.1:55433/open') {
                                  window.probeReopen = request.method==='POST' && request.body==='f'.repeat(64);
                                  return Promise.resolve({ok:true});
                              }
                              return fetch(url, request);
                          };
                          chart.dispatchEvent(new MouseEvent('dblclick', {bubbles:true}));
                      }
                      return !!window.probeReopen;
                    })()""", on_result)

        timer.timeout.connect(inspect)
        timeout.timeout.connect(loop.quit)
        page.load(QUrl.fromLocalFile(str(target)))
        timer.start(80)
        timeout.start(7000)
        loop.exec()
        timer.stop()
        timeout.stop()
        view.close()
        del view
        del page
        del profile
        app.processEvents()
        if not passed or guard.blocked:
            raise ValueError("The verified template did not pass the offline browser check")
