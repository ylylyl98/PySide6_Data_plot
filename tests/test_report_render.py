"""Security boundaries and an isolated file:// browser exercise for the offline report."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from core.report.render import nas_viewer_template, render_html


def _model():
    def entry(i, angle, gate, date):
        return dict(id=str(i), point="a", position="pa", temperature="3.6 K", angle=angle,
                    scan=gate, workflow="PL", title=f"Scan {i}", source="sweep.csv", date=date,
                    token="d"*64, png="local/private.png", versions=[
                        dict(src="images/" + k*64 + ".png", when="2026-12-18") for k in "ab"
                    ])
    return dict(report_id="a"*32, revision=1, title="Gate sweeps", assets="Sample 1.assets",
                device="Sample 1", map="images/"+"c"*64+".png", port=55433,
                points=[dict(name="a", x=.35, y=.5, layers=["Graphene", "BN"])],
                figures=[entry(1, "30°", "TG", "2026-12-12"), entry(2, "75°", "TG", "2026-12-12"),
                         entry(3, "30°", "BG", "2026-12-10")])


class ReportRenderTests(unittest.TestCase):
    def test_data_is_inert_and_not_an_executable_template(self):
        attack = '</script><img src=x onerror="alert(1)">'
        model = _model()
        model.update(title=attack, sections=[dict(title=attack, note=attack)],
                     zh={attack: attack, "Hidden caption": "private note"})
        model["figures"][0]["note"] = attack
        html = render_html(model)
        self.assertNotIn(attack, html)
        self.assertNotIn("local/private.png", html)
        self.assertNotIn("private note", html)
        self.assertNotIn("innerHTML", html)
        payload = html.split('id="model">')[1].split("</script>")[0]
        self.assertEqual(json.loads(payload)["figures"][0]["note"], attack)
        self.assertEqual(json.loads(payload)["zh"], {attack: attack})
        script, = re.findall(r"<script>(.*?)</script>", html, re.S)
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", html)

    def test_snapshot_has_no_live_channel(self):
        html = render_html(dict(_model(), standalone=True, zh={"Hidden title": "d"*64}))
        for forbidden in ("d"*64, "Sample 1.assets", "iframe", "postMessage", "fetch(", "127.0.0.1", "55433",
                          "data-content"):
            self.assertNotIn(forbidden, html)
        self.assertIn("img-src data:", html)

    def test_content_identifies_pages_that_share_a_revision(self):
        first, same, other = (re.search(r'<body data-revision="1" data-content="(\d+)">',
                                        render_html(dict(_model(), title=title))).group(1)
                              for title in ("Gate sweeps", "Gate sweeps", "Other PC"))
        self.assertEqual(first, same)
        self.assertNotEqual(first, other)

    def test_scope_of_local_link(self):
        for path in ("../root.assets", "C:\\root.assets", "http://host/root.assets", "root"):
            with self.assertRaises(ValueError):
                render_html(dict(_model(), assets=path))
        html = render_html(dict(_model(), port="55433/open"))
        self.assertNotIn("connect-src", html)
        self.assertNotIn("55433/open", html)

    def test_card_views_follow_the_product_filter(self):
        html = render_html(_card_model())
        figures = json.loads(html.split('id="model">')[1].split("</script>")[0])["figures"]
        self.assertEqual([f.get("card") for f in figures], ["k", "k", "k", None, "p", "p"])

    def test_offline_browser(self, scenario="--browser"):
        # Run in a fresh process. WebEngine must initialize before any existing Qt application.
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
        proc = subprocess.run([sys.executable, "-m", "tests.test_report_render", scenario],
                              env=env, capture_output=True, timeout=35)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_cards_in_offline_browser(self):
        self.test_offline_browser("--cards")

    def test_portal_viewer_in_sandbox(self):
        self.test_offline_browser("--portal")

    def test_fixed_gate_voltage_reaches_the_page_as_a_number(self):
        model = _order_model()
        model["figures"][1].update(gate="5")
        model["figures"][2].update(gate=float("nan"))
        figures = json.loads(render_html(model).split('id="model">')[1].split("</script>")[0])["figures"]
        self.assertEqual([f.get("gate") for f in figures[:5]], [None, None, None, 5, -5])

    def test_order_in_offline_browser(self):
        self.test_offline_browser("--order")


def _order_model():
    def plot(key, position, point, **changes):
        return dict(dict(id=key, device="Sample 1", point=point, position=position, temperature="3.6 K",
                         field="9 T", scan="TG+BG", workflow="DRR", product="DR/R", title=key, source=key + ".csv",
                         date="2026-12-18", versions=[dict(src="images/" + "a"*64 + ".png", when="2026-12-18")]),
                    **changes)
    # The fixed gate voltages were measured out of order, and -5 V at 75° before 30°.
    return dict(report_id="a"*32, revision=1, title="Order", assets="Sample 1.assets", device="Sample 1",
                map="", port=55433, points=[],
                sections=[dict(title="Point a"), dict(title="Field at a"), dict(title="Point x")],
                figures=[plot("s1", "pa", "a", section="Point a", field=""),
                         plot("s2", "pan1", "a", section="Field at a", angle="In 30°", gate=0, priority=0),
                         plot("s3", "px", "x", section="Point x", angle="In 75°"),
                         plot("late", "pan1", "a", section="Field at a", angle="In 30°", gate=5),
                         plot("early", "pan1", "a", section="Field at a", angle="In 30°", gate=-5),
                         plot("other", "pan1", "a", section="Field at a", angle="In 30°", gate=0, scan="TG-BG"),
                         plot("x1", "pxn1", "x", angle="In 75°"),
                         plot("p5", "pan1", "a", angle="In 30°", gate=5, date="2026-12-16"),
                         plot("p10", "pan1", "a", angle="In 75°", gate=10, date="2026-12-16"),
                         plot("m5b", "pan1", "a", angle="In 75°", gate=-5, date="2026-12-17"),
                         plot("m5a", "pan1", "a", angle="In 30°", gate=-5, date="2026-12-18"),
                         plot("m10", "pan1", "a", angle="In 30°", gate=-10, date="2026-12-19"),
                         plot("z", "pz", "z", angle="In 75°")])


def _exercise_order():
    from PIL import Image
    from PySide6.QtCore import QUrl

    app, browser, page, js, wait_for = _browser()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        model = _order_model()
        images = root / model["assets"] / "images"
        images.mkdir(parents=True)
        Image.new("RGB", (24, 16), "blue").save(images / ("a"*64 + ".png"))
        path = root / "Sample 1.html"
        path.write_text(render_html(model), encoding="utf-8")
        page.load(QUrl.fromLocalFile(str(path)))
        wait_for("document.querySelectorAll('article').length===13")
        order = ("[...document.querySelectorAll('section')].map(s => [...s.querySelectorAll('article h3')]"
                 ".map(h => h.textContent).join(',')).join(' | ')")
        # Plots without a section follow the section of their position, or else of their point.
        # A series reads by fixed gate voltage, then angle, and only then by date.
        # The series along the other gate axis is not mixed into it.
        assert js(order) == "s1 | s2,other,early,late | m10,m5a,m5b,p5,p10 | s3 | x1 | z", js(order)
        assert js("[...document.querySelectorAll('section h2')].map(h => h.textContent).slice(0,2).join()"
                  ) == "Point a,Field at a"
        # A filter that empties a section leaves the plots that followed it in place.
        js("document.querySelector('#toggle').click(); window.sel=[...document.querySelectorAll('#filters select')]"
           ".find(s=>[...s.options].some(o=>o.value==='In 75°')); sel.value='In 75°'; sel.onchange()")
        assert js(order) == "m5b,p10 | s3 | x1 | z", js(order)
        # Same measurement, two saved windows and a distinct self background.
        model = _card_model()
        model["synced_utc"] = "2025-05-12T13:30:00+00:00"
        raw, d2e = model["figures"][:2]
        model["figures"] = [dict(item, card=group, id=group+item["id"], drr_background=bg,
                                  average_count=count, date=date, **extra)
                            for group, bg, count, date, extra in [
                                ("old", "N", 1, "2025-05-11", dict(earlier_for="main")),
                                ("main", "N", 12, "2025-05-12", {}),
                                ("self", "Last", 12, "2025-05-12", {})]
                            for item in (raw, d2e)]
        path.write_text(render_html(model), encoding="utf-8")
        page.load(QUrl.fromLocalFile(str(path)))
        wait_for("document.querySelector('details.earlier')!==null")
        js("window.q=s=>document.querySelector(s)")
        assert js("q('#synced').textContent.includes('2025') && !q('.earlier').open"), (
            js("q('#synced').textContent"), js("q('.earlier').open")
        )
        assert js("document.querySelectorAll('section > .pair article').length===2"
                  " && q('article .meta').textContent.includes('avg12')"
                  " && q('.background').textContent==='N background'"
                  " && q('article:nth-child(2) .background').textContent.includes('Self')")
        js("q('.earlier summary').click(); q('.earlier [data-view=\"kindDR/R\"]').click()")
        assert js("q('.earlier').open && q('.earlier article .meta').textContent.includes('avg1')"
                  " && q('.earlier .views [aria-pressed=true]').textContent==='DR/R'")
        js("q('#language').click()")
        assert js("q('.earlier').open && q('.earlier summary').textContent.includes('其他结果')"
                  " && q('#synced').textContent.includes('上次同步')")
        js("q('#date').click()")
        assert js("!q('.earlier') && document.querySelectorAll('section > .pair article').length===3")
        js("q('#live button').click()")
        wait_for("q('#live').textContent.includes('已检查本地报告')")
        browser.close()
        page.deleteLater()
        app.processEvents()


def _card_model():
    def view(key, product, images, **changes):
        return dict(dict(id=key, card="k", point="a", position="pa", temperature="3.6 K", scan="TG",
                         workflow="DRR", product=product, title="Top gate", source="sweep.csv", date="2026-12-12",
                         token=key*64, versions=[dict(src="images/" + k*64 + ".png", when="2026-12-18")
                                                 for k in images]), **changes)
    alone = view("4", "DR/R", "e", title="Alone", scan="BG", date="2026-12-13")
    del alone["card"]
    return dict(report_id="a"*32, revision=1, title="Cards", assets="Sample 1.assets", device="Sample 1",
                map="", port=55433, points=[],
                figures=[view("1", "DR/R", "ad"), view("2", "d²(DR/R)/dE²", "b"),
                         view("3", "d²(DR/R)/dE² · 2×", "c"), alone,
                         view("6", "Linear", "a", card="p", workflow="PL"),
                         view("7", "Log", "b", card="p", workflow="PL")])


def _browser():
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
    from PySide6.QtWebEngineWidgets import QWebEngineView

    app = QApplication([])
    profile = QWebEngineProfile(app)
    browser = QWebEngineView()
    page = QWebEnginePage(profile, browser)
    browser.setPage(page)
    browser.resize(980,600)
    browser.show()
    loop = QEventLoop()

    def js(code):
        result = []
        page.runJavaScript(code, lambda value: (result.append(value), loop.quit()))
        loop.exec()
        return result[0]

    def wait_for(expr):
        for _ in range(60):
            if js(expr):
                return
            QTimer.singleShot(60, loop.quit)
            loop.exec()
        raise AssertionError((expr, js("document.body.innerText")))

    return app, browser, page, js, wait_for


def _exercise_portal():
    from contextlib import ExitStack
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from PIL import Image
    from PySide6.QtCore import QUrl

    app, browser, page, js, wait_for = _browser()
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        root = Path(folder)
        model = _card_model()
        model["figures"][0]["versions"][-1]["full_src"] = "images/"+"f"*64+".png"
        images = root / "images"
        images.mkdir()
        for k in "abcdef":
            Image.new("RGB", (48 if k=="c" else 24, 16), "blue").save(images / (64*k+".png"))
        page_html = render_html(model, relative_images=True)
        payload = page_html.split('id="model">')[1].split('</script>')[0]
        template = nas_viewer_template()
        assert template.count("__DPTK_MODEL_JSON__")==1
        assert page_html.split("<script>")[1] == template.split("<script>")[1]
        assert "127.0.0.1" not in template and "fetch(" not in template
        (root / "viewer.html").write_text(template.replace("__DPTK_MODEL_JSON__", payload), encoding="utf-8")
        host = root / "host.html"
        host.write_text('<script>window.received=[];onmessage=e=>received.push(e.data)</script>'
                        '<iframe src="viewer.html#zh-CN" sandbox="allow-scripts"></iframe>', encoding="utf-8")
        # An opaque file: subframe cannot load local images. Exercise the
        # production HTTP sandbox with a tiny synthetic report on loopback.
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0),
                                    partial(SimpleHTTPRequestHandler, directory=str(root))))
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        page.load(QUrl(f"http://127.0.0.1:{server.server_port}/host.html"))
        wait_for("document.readyState==='complete' && document.querySelector('iframe')!==null")
        frame = page.mainFrame().children()[0]

        def drive(code):
            frame.runJavaScript(code, 0)

        def check(item, version=0, extent="focus"):
            wait_for("received.length>0")
            message = json.loads(js("JSON.stringify(received.shift())"))
            assert message == dict(type="dptk-select", device=model["device"], revision=1,
                                   id=item, version=version, range=extent), message

        drive("window.q=s=>document.querySelector(s);const img=q('article img');img.scrollIntoView();"
              "img.decode().then(()=>{if(document.documentElement.lang==='zh-CN' && !q('article [data-view=width2]')"
              " && img.naturalWidth===24) img.click()})")
        check("2")
        drive("q('dialog [data-view=width2]').click()")
        check("3")
        drive("q('#close').click();q('article [data-view=\"kindDR/R\"]').click()")
        check("1", 1)
        drive("q('article [data-view=rangefull]').click()")
        check("1", 1, "full")
        drive("q('article .history button').click()")
        check("1")
        browser.close()
        page.deleteLater()
        app.processEvents()


def _exercise_cards():
    from PIL import Image
    from PySide6.QtCore import QUrl

    app, browser, page, js, wait_for = _browser()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        model = _card_model()
        images = root / model["assets"] / "images"
        images.mkdir(parents=True)
        for k, color in zip("abcde", ("blue", "red", "green", "orange", "purple")):
            Image.new("RGB", (24, 16), color).save(images / (64*k+".png"))
        path = root / "Sample 1.html"

        def check(expression, expected=True):
            value = js(expression)
            assert value == expected, (expression, value)

        def update():
            model["revision"] += 1
            path.write_text(render_html(model), encoding="utf-8")
            js("one('#live button').click()")

        path.write_text(render_html(model), encoding="utf-8")
        page.load(QUrl.fromLocalFile(str(path)))
        wait_for("document.querySelectorAll('article').length===3")
        js("window.one = q=>document.querySelector(q);window.count=q=>document.querySelectorAll(q).length;"
           "window.src = q=>one(q).getAttribute('src').slice(-30,-10);"
           "window.names = q=>[...document.querySelectorAll(q)].map(b=>b.textContent).join(' ');"
           "window.pressed = q=>names(q+' .views [aria-pressed=true]');"
           "window.press = (q,text)=>{const b=[...document.querySelectorAll(q+' .views button')]"
           ".find(b=>b.textContent===text); b.focus(); b.click();};"
           "window.card=one('article'); window.K='section:first-child article:first-child';window.pl='section:nth-child(2) article'")
        # One card per measurement shows the preferred product at the ordinary width and loads nothing else.
        check("one('#eyebrow').textContent", "Sample 1 · 6 plots on 3 cards")
        check("count('article img')===3 && count('section')===2 && !names('section h2').includes('DR/R')")
        check("src('article img')+' '+pressed(K)+' | '+names(K+' .views button')", "b"*20 + " D2E | D2E DR/R")
        check("count('article:nth-child(2) .views button')", 0)
        check("src(pl+' img')+' '+names(pl+' .views button')+' '+pressed(pl)", "b"*20 + " Log Linear Log")
        # A single-product card still offers the range selector. History without a
        # full image falls back to the original without losing the preference.
        alone = model["figures"][3]["versions"]
        alone.insert(0, dict(src="images/"+"a"*64+".png", when="2026-12-17"))
        alone[-1]["full_src"] = "images/"+"c"*64+".png"
        js("window.single='article:nth-child(2)'")
        update()
        wait_for("pressed(single)==='Focus'")
        check("src(single+' img')", "e"*20)
        js("press(single,'Full X')")
        wait_for("src(single+' img')==='c'.repeat(20)")
        js("one(single+' img').click()")
        wait_for("pressed('dialog')==='Full X'")
        js("one('#controls .history button').click()")
        check("pressed('dialog')==='' && src('#view img')==='a'.repeat(20)")
        js("one('#controls .history button:nth-child(2)').click()")
        check("pressed('dialog')==='Full X' && src('#view img')==='c'.repeat(20)")
        js("press('dialog','Focus'); one('#close').click()")
        wait_for("!one('dialog').open && pressed(single)==='Focus'")
        alone[-1]["full_src"] = "images/"+"f"*64+".png"
        update()
        wait_for("!one('iframe')")
        js("press(single,'Full X')")
        wait_for("pressed(single)==='' && src(single+' img')==='e'.repeat(20)")
        Image.new("RGB", (24, 16), "blue").save(images / ("f"*64+".png"))
        js("one('#live button').click()")
        wait_for("pressed(single)==='Full X' && one(single+' img').naturalWidth===24")
        alone.pop(0)
        del alone[-1]["full_src"]
        update()
        wait_for("one(single+' select').disabled")
        # Each view keeps its own history, and the keyboard focus stays on the pressed button.
        js("press(K,'DR/R')")
        check("src('article img')+' '+pressed(K)+' '+document.activeElement.textContent",
              "d"*20 + " DR/R DR/R")
        check("one('article h3').textContent+' '+one('article details p').textContent.split('\\n')[0]",
              "Top gate Point a · pa · DRR · DR/R")
        js("one('article .history button').click()")
        check("src('article img')", "a"*20)
        js("press(K,'D2E')")
        check("src('article img')+' '+pressed(K)", "b"*20 + " D2E")
        js("press(K,'DR/R')")
        check("src('article img')+' '+one('article .history select').selectedIndex", "a"*20 + " 0")
        js("press(K,'D2E')")
        # A wide image is offered where it can be read. The card keeps the ordinary width.
        js("one('article img').click()")
        wait_for("one('dialog').open")
        check("src('#view img')+' '+pressed('#controls')+' '+one('#caption').textContent", "b"*20 + " D2E 1× Top gate")
        check("[...document.querySelectorAll('#controls [role=group]')].map(g=>g.getAttribute('aria-label')).join()",
              "Product,Image width")
        js("press('#controls','2×')")
        check("src('#view img')+src('article img')+' '+pressed('#controls')+' '+pressed(K)", "c"*20 + "b"*20 + " D2E 2× D2E")
        # The link opens the view on screen in DPTK.
        js("window.fetch=async (url,opts)=>{window.opened=opts.body;return {ok:true}};"
           "one('#view img').dispatchEvent(new MouseEvent('dblclick'))")
        check("opened", "3"*64)
        js("one('#close').click()")
        wait_for("!one('dialog').open")
        js("one('article img').click()")
        wait_for("one('dialog').open")
        check("src('#view img')+' '+pressed('#controls')", "c"*20 + " D2E 2×")
        # Another PC adds a view and a version. The reader keeps the view, version and zoom on screen.
        js("one('#zoom').click(); window.large=one('#view img')")
        model["figures"][0]["versions"].append(dict(src="images/" + "e"*64 + ".png", when="2026-12-19"))
        model["figures"].insert(1, dict(model["figures"][0], id="5", product="DR/R · 2×", token="5"*64,
                                        versions=[dict(src="images/" + "e"*64 + ".png")]))
        update()
        wait_for("one('#eyebrow').textContent==='Sample 1 · 7 plots on 3 cards'")
        check("one('article')===card && one('#view.large img')===large && one('dialog').open")
        check("src('#view img')+src('article img')+' '+pressed('#controls')+' '+pressed(K)", "c"*20 + "b"*20 + " D2E 2× D2E")
        # The other product opens at the chosen width, with the version the reader was looking at on its card.
        js("one('#view img').dispatchEvent(new MouseEvent('dblclick')); press('#controls','DR/R')")
        check("src('#view img')+src('article img')+' '+pressed('#controls')+' '+pressed(K)",
              "e"*20 + "a"*20 + " DR/R 2× DR/R")
        check("one('#view.large img')===large && one('#controls').contains(document.activeElement)"
              " && document.activeElement.textContent==='DR/R'")
        # The message about the plot sent to DPTK belonged to the previous view.
        check("one('#caption').textContent", "Top gate")
        js("one('#view img').dispatchEvent(new MouseEvent('dblclick'))")
        check("opened", "5"*64)
        js("press('#controls','1×')")
        check("src('#view img')+' '+pressed('#controls')+' '+one('#controls select').selectedIndex+' '+names(K+' .views button')",
              "a"*20 + " DR/R 1× 0 D2E DR/R")
        # A change that keeps the same plots repaints the card in place.
        model["figures"][0]["title"] = "Renamed"
        update()
        wait_for("one('article h3').textContent==='Renamed'")
        check("one('article')===card && one('#view img').alt==='Renamed' && src('#view img')", "a"*20)
        # Averaging another repeat changes the identity of a card, not what the reader chose on it.
        for f in model["figures"]:
            if f.get("card") == "k":
                f.update(card="k after another repeat", title="Averaged")
        update()
        wait_for("one('article h3').textContent==='Averaged'")
        check("(one('article')===card)+' '+count('article')+' '+pressed(K)+' '+pressed('#controls')+' '+src('#view img')",
              "true 3 DR/R DR/R 1× " + "a"*20)
        js("one('#close').click()")
        wait_for("!one('dialog').open")
        # A product filter shows that view of each card that has one.
        js("one('#toggle').click(); window.sel=[...document.querySelectorAll('#filters select')]"
           ".find(s=>[...s.options].some(o=>o.value==='d²(DR/R)/dE²')); sel.value='d²(DR/R)/dE²'; sel.onchange()")
        check("count('article')===1 && one('article')===card && count('article .views button')===0")
        check("src('article img')+' '+one('#eyebrow').textContent", "b"*20 + " Sample 1 · 1 of 7 plots")
        js("[...document.querySelectorAll('#filters button')].pop().click()")
        check("count('article')+' '+src('article img')+' '+pressed(K)", "3 " + "a"*20 + " DR/R")
        js("one('#language').click()")
        check("names(pl+' .views button')+' '+pressed(K)+' '+one('#eyebrow').textContent",
              "对数 线性 DR/R Sample 1 · 7 张图，3 张图卡")
        # The same setting follows the product and image width. Retain this
        # version for the HTTP check as well as the standalone snapshot.
        for f, code in zip(model["figures"][:4], "cfed"):
            f["versions"][-1]["full_src"] = "images/" + code*64 + ".png"
        path.write_text(render_html(model), encoding="utf-8")
        # A shared snapshot carries each full range image only once.
        model["standalone"] = True
        model["previews"] = {}
        for f in model["figures"]:
            for v in f["versions"]:
                v["src"] = "data:image/png;base64," + base64.b64encode(
                    (images / v["src"].split("/")[1]).read_bytes()).decode()
                if full := v.get("full_src"):
                    model["previews"][full] = "data:image/png;base64," + base64.b64encode(
                        (images / full.split("/")[1]).read_bytes()).decode()
        snapshot = root / "Share.html"
        snapshot.write_text(render_html(model), encoding="utf-8")
        page.load(QUrl.fromLocalFile(str(snapshot)))
        wait_for("document.querySelector('article img')?.src.startsWith('data:') && "
                 "document.querySelectorAll('article').length===3 && document.querySelector('article img').naturalWidth===24")
        js("window.shown=()=>document.querySelector('article img').src;window.first=shown();"
           "document.querySelector('article [data-view=rangefull]').click()")
        wait_for("shown()!==first && shown().startsWith('data:image/png') && document.querySelector('article img').naturalWidth===24")
        js("window.d2eFull=shown();"
           "[...document.querySelectorAll('article .views button')].find(b=>b.textContent==='DR/R').click()")
        wait_for("shown()!==d2eFull && document.querySelector('article [data-view=rangefull]').ariaPressed==='true'")
        js("window.rawFull=shown();document.querySelector('article [data-view=rangefocus]').click()")
        wait_for("shown()!==rawFull && document.querySelector('article img').naturalWidth===24")
        # A same-origin HTTP report can display relative assets but has no desktop channel.
        from functools import partial
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread

        handler = partial(SimpleHTTPRequestHandler, directory=str(root))
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                page.load(QUrl(f"http://127.0.0.1:{server.server_port}/Sample%201.html"))
                wait_for("location.protocol==='http:' && document.querySelector('article img')?.naturalWidth===24")
                js("window.one=q=>document.querySelector(q); window.called=false; window.fetch=()=>{called=true};"
                   "one('article [data-view=rangefull]').click()")
                wait_for("one('article img').src.endsWith('e'.repeat(64)+'.png') && one('article img').naturalWidth===24")
                js("one('article img').dispatchEvent(new MouseEvent('dblclick')); one('article img').click()")
                wait_for("one('dialog').open")
                js("one('dialog [data-view=width2]').click()")
                wait_for("one('#view img').src.endsWith('d'.repeat(64)+'.png') && one('#view img').naturalWidth===24")
                check("one('article img').src.endsWith('e'.repeat(64)+'.png')")
                check("!called && one('#openPlot').hidden && !one('#live button') && !one('#live [role=status]')")
                check("document.querySelectorAll('article .history button').length===6")
            finally:
                server.shutdown()
                thread.join()
        browser.close()
        page.deleteLater()
        app.processEvents()


def _exercise_browser():
    from PIL import Image
    from PySide6.QtCore import QUrl

    app, browser, page, js, wait_for = _browser()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        model = _model()
        model.update(description="Sample description", zh={"Gate sweeps":"栅压扫描", "Sample description":"样品描述",
                     "Scan 1":"第一组", "sweep.csv":"Must not translate a filename"})
        model["figures"][0].update(note="User text", average_count=4)
        images = root / model["assets"] / "images"
        images.mkdir(parents=True)
        for k in "abc":
            Image.new("RGB", (24, 16), "blue").save(images / (64*k+".png"))
        path = root / "Sample 1.html"
        path.write_text(render_html(model), encoding="utf-8")
        # Open the same HTML and assets from a different absolute path. No
        # original image remains at the sender's location.
        moved = root / "Another PC #2"
        moved.mkdir()
        images.parent.rename(moved / model["assets"])
        images = moved / model["assets"] / "images"
        path = path.rename(moved / path.name)
        page.load(QUrl.fromLocalFile(str(path)))
        wait_for("document.querySelector('.map img')?.naturalWidth===24")
        js("window.one = q=>document.querySelector(q);window.count=q=>document.querySelectorAll(q).length")
        assert js("count('section')===1 && count('article')===3 && one('.dot').style.left==='35%'")
        assert js("one('#language').textContent==='中文' && document.documentElement.lang==='en'")
        js("window.mapImage=one('.map img'); one('#language').click()")
        assert js("one('#language').textContent==='English' && document.documentElement.lang==='zh-CN'"
                  " && one('h1').textContent==='栅压扫描' && one('#description').textContent==='样品描述'"
                  " && one('.map img')===mapImage && one('section h2').textContent.includes('测点 a')"
                  " && one('#filters').textContent.includes('温度') && one('.history').innerText.includes('撤销')")
        assert js("localStorage.getItem('dptk.report.language')==='zh-CN'")
        js("one('#language').click()")
        js("one('#date').click()")
        assert js("count('section')===2 && one('section h2').textContent==='2026-12-12'")
        js("one('#measure').click(); one('#toggle').click();"
           "let sel = [...document.querySelectorAll('#filters select')].find(s=>s.innerText.includes('TG'));"
           "sel.value='TG'; sel.onchange();")
        assert js("count('article')===2")
        js("one('article button').click(); one('article img').click()")
        wait_for("one('dialog').open")
        assert js("one('#view img').src.includes('aaaa') && one('article:nth-child(2) img').src.includes('bbbb')")
        js("one('#zoom').click();window.originalImage=one('article img');window.largeImage=one('#view img');"
           "window.cx=one('#view').scrollLeft;window.cy=one('#view').scrollTop;"
           "window.topBefore=originalImage.getBoundingClientRect().top; one('dialog #language').click()")
        assert js("one('#view.large img')===largeImage && one('article img')===originalImage"
                  " && one('#view').scrollLeft===cx && one('#view').scrollTop===cy"
                  " && Math.abs(originalImage.getBoundingClientRect().top-topBefore)<2"
                  " && one('#caption').textContent==='第一组' && one('article .note').textContent==='User text'"
                  " && one('article details p').textContent.includes('sweep.csv')"
                  " && one('article .meta').textContent.includes('3.6 K') && one('article .meta').textContent.includes('平均 4 次')"
                  " && one('#controls select').selectedIndex===0 && count('article')===2")
        js("window.fetch=async (url,opts)=>{window.opened=[url,opts.method,opts.body];return {ok:true}};"
           "one('#view img').dispatchEvent(new MouseEvent('dblclick'))")
        assert js("opened.join(' ')") == f"http://127.0.0.1:55433/open POST {'d'*64}"
        js("window.opened=null; one('#openPlot').click()")
        assert js("!one('#openPlot').hidden && opened[2]") == 'd'*64
        assert js("one('#caption').textContent==='已发送至 DPTK。'")
        model["revision"] += 1
        model["figures"][0]["versions"].append(dict(src=model["map"]))
        model["figures"].append(dict(model["figures"][0], id="4", title="New plot", section="Manual"))
        model["sections"] = [dict(title="Manual", note="Handwritten note", caption="My caption", details="My details")]
        model["zh"].update({"Manual":"手工章节", "Handwritten note":"手写说明", "My caption":"自定义图注",
                           "My details":"详情", "Scan 1":"第一组（更新）"})
        path.write_text(render_html(model), encoding="utf-8")
        js("one('#live button').click()")
        wait_for("count('article')===3 && one('section h2').textContent==='手工章节'")
        assert js("one('section > details p').textContent==='详情' && one('section > .note').textContent==='自定义图注'"
                  " && originalImage.alt==='第一组（更新）' && one('#view img')===largeImage && one('.map img')===mapImage")
        assert js("one('dialog').open && one('#view.large img').src.includes('aaaa') && originalImage.isConnected")
        js("one('#controls button:nth-child(2)').click()")
        assert js("one('#view img').src.includes('bbbb') && originalImage.src.includes('bbbb')")
        js("one('#controls button:nth-child(2)').click()")
        assert js("one('#view img').src.includes('cccc') && originalImage.src.includes('cccc')")
        js("one('#controls button:nth-child(3)').click()")
        assert js("originalImage.src.includes('?refresh=') && !one('article img').src.includes('?refresh=')")
        js("one('#close').click(); one('.dot').click()")
        wait_for("!one('dialog').open")
        wait_for("one('nav #language')!==null")
        # Switching back to a visible Dropbox page should pick up a changed
        # image without replacing the section or other cards.
        wait_for("!one('iframe')")
        js("window.sectionBefore=one('section');window.heldImage=one('article img');"
           "window.hiddenTab=true;Object.defineProperty(document,'hidden',{get:()=>hiddenTab,configurable:true});"
           "document.dispatchEvent(new Event('visibilitychange'))")
        model["revision"] += 1
        model["figures"][0]["versions"].append(dict(src="images/"+"b"*64+".png", average_count=8))
        path.write_text(render_html(model), encoding="utf-8")
        assert js("window.dispatchEvent(new Event('focus'));!one('iframe') && originalImage.src.includes('cccc')")
        js("window.hiddenTab=false;document.dispatchEvent(new Event('visibilitychange'))")
        wait_for("originalImage.src.includes('bbbb') && !one('iframe')")
        assert js("sectionBefore===one('section') && heldImage===one('article img') && originalImage.isConnected"
                  " && originalImage.closest('article').querySelector('.meta').textContent.includes('平均 8 次')")

        def publish(title, legacy=False):
            model["figures"][0]["title"] = title
            html = render_html(model)
            # A page written by an earlier DPTK carries only its revision.
            path.write_text(re.sub(r' data-content="\d+"', "", html) if legacy else html, encoding="utf-8")
            js("one('#live button').click()")
            wait_for("!one('iframe')")
            return js("originalImage.alt")

        # Two PCs can publish different pages under the same revision number.
        assert publish("Other PC") == "Other PC"
        assert publish("Ignored", legacy=True) == "Other PC"
        model["revision"] += 1
        assert publish("Earlier DPTK", legacy=True) == "Earlier DPTK"
        assert publish("Ignored", legacy=True) == "Earlier DPTK"
        assert publish("Current DPTK") == "Current DPTK"
        js("delete document.hidden")
        js("window.saved=window.localStorage; Object.defineProperty(window,'localStorage',{get(){throw Error()}});"
           "one('#language').click()")
        assert js("one('section h2').textContent==='Manual' && document.documentElement.lang==='en'")
        browser.resize(360,640)
        model["standalone"] = True
        model["map"] = "data:image/png;base64," + base64.b64encode(next(images.iterdir()).read_bytes()).decode()
        for f in model["figures"]:
            f["versions"] = [dict(src=model["map"])]
        snapshot = root / "Share.html"
        snapshot.write_text(render_html(model), encoding="utf-8")
        page.load(QUrl.fromLocalFile(str(snapshot)))
        wait_for("document.querySelector('.map img')?.src.startsWith('data:') && "
                 "document.querySelector('.map img').naturalWidth===24")
        assert js("document.querySelectorAll('article').length===4")
        js("document.getElementById('language').click()")
        assert js("document.querySelector('nav').scrollWidth<=innerWidth && document.documentElement.lang==='en'")
        browser.close()
        page.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    if "--browser" in sys.argv:
        _exercise_browser()
    elif "--cards" in sys.argv:
        _exercise_cards()
    elif "--portal" in sys.argv:
        _exercise_portal()
    elif "--order" in sys.argv:
        _exercise_order()
    else:
        unittest.main()
