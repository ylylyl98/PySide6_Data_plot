"""Offline HTML for a single report. Keep all executable code independent of user data."""

from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape
import json
import re


def _page_data(model: dict, *, live=False) -> dict:
    """Never include local paths, private app metadata or live credentials in a snapshot."""
    data = {k: model[k] for k in (
        "report_id", "revision", "title", "device", "description", "map", "synced_utc"
    ) if k in model}
    if model.get("status") in ("running", "finished"):
        data["status"] = model["status"]
    data["points"] = [
        {k: point[k] for k in ("name", "x", "y", "layers") if k in point}
        for point in model.get("points", [])
    ]
    data["sections"] = [
        {k: s[k] for k in ("title", "note", "anchor", "caption", "details") if k in s}
        for s in model.get("sections", [])
    ]
    data["figures"] = []
    if live:
        assets = model["assets"]
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+\.assets', assets):
            raise ValueError("Expected a sibling .assets directory.")
        data["assets"] = assets
        port = model.get("port")
        if type(port) is int and 1024 <= port <= 65535:
            data["port"] = port
    elif model.get("standalone") and model.get("previews"):
        data["previews"] = model["previews"]
    for fig in model["figures"]:
        public = {k: fig[k] for k in (
            "id", "device", "point", "position", "temperature", "field", "angle", "scan",
            "workflow", "product", "date", "date_source", "title", "source", "note", "section", "priority",
            "average_count", "card", "earlier_for", "drr_background"
        ) if k in fig}
        gate = fig.get("gate")
        if type(gate) in (int, float) and abs(gate) < 1e9:
            public["gate"] = gate
        public["versions"] = [
            {k: v[k] for k in ("src", "full_src", "when", "average_count", "source") if k in v} for v in fig["versions"]
        ]
        if live and re.fullmatch("[a-f0-9]{64}", fig.get("token") or ""):
            public["token"] = fig["token"]
        data["figures"].append(public)
    # A layout may contain translations for hidden figures. Only share text
    # that is actually present in this report, never the whole dictionary.
    translations = model.get("zh")
    if isinstance(translations, dict):
        visible = {data.get("title"), data.get("description")}
        for row in data["sections"] + data["figures"]:
            visible.update(row.get(k) for k in ("title", "note", "section", "caption", "details"))
        for point in data["points"]:
            visible.update(point.get("layers", []))
        data["zh"] = {k: v for k, v in translations.items() if k and k in visible and isinstance(v, str)}
    return data


def _payload(model: dict) -> str:
    data = _page_data(model, live=not model.get("standalone"))
    # An HTML parser recognizes </script> even inside a JSON string.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


def render_html(model: dict, *, relative_images=False) -> str:
    if relative_images:
        # The NAS copy references its own images/ folder, with no desktop
        # protocol, live credentials, iframe polling or embedded image bytes.
        model = dict(model, standalone=True, previews={})
    return _document(model, _payload(model), relative_images=relative_images)


def nas_viewer_template() -> str:
    """Data-free copy to bundle in the portal's trusted release.

    Inject a validated public model as JSON with literal '<' escaped, exactly
    once. The viewer script and its CSP digest never depend on report data.
    """
    return _document(dict(title="DPTK Report", standalone=True), "__DPTK_MODEL_JSON__", relative_images=True)


def _document(model, payload, *, relative_images):
    live = not model.get("standalone")
    policy = "style-src 'unsafe-inline'; img-src data:;"
    if relative_images:
        policy = "style-src 'unsafe-inline'; img-src file: 'self';"
    elif live:
        policy = "style-src 'unsafe-inline'; img-src file: 'self'; frame-src file:;"
        port = model.get("port")
        if type(port) is int and 1024 <= port <= 65535:
            policy += f" connect-src http://127.0.0.1:{port}/open;"
    script = "(() => {\n'use strict';\n" + (_INDEX if live else "") + _COMMON
    reader = _LIVE if live else (_RELATIVE if relative_images else _SNAPSHOT) + _READ_ONLY
    script += reader + "\nrender();\n})();\n"
    digest = b64encode(sha256(script.encode()).digest()).decode()
    csp = f"default-src 'none'; base-uri 'none'; form-action 'none'; script-src 'sha256-{digest}'; {policy}"
    body = f'<body data-revision="{int(model.get("revision", 0))}"'
    if live:
        # Two PCs can publish different pages under one revision number. Identify
        # the page by its content, in digits that earlier pages also accept.
        body += f' data-content="{int(sha256(payload.encode()).hexdigest()[:24], 16)}"'
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{escape(model.get("title", ""))}</title><style>{_STYLE}</style></head>'
        f'{body}>{_BODY}'
        f'<script type="application/json" id="model">{payload}</script>'
        f'<script>{script}</script></body></html>'
    )


_INDEX = r"""
// Read the same file in a disposable, opaque frame. Never start another reader inside it.
if (parent !== window) {
    if (location.protocol === 'file:' && /^\?dptk_index=\d+(&since=\d+)?$/.test(location.search)) {
        const content = document.body.dataset.content;
        const unchanged = new URLSearchParams(location.search).get('since')===content;
        parent.postMessage({nonce:location.search, unchanged, content,
            report:unchanged ? null : JSON.parse(document.getElementById('model').textContent)}, '*');
    }
    return;
}
"""


_BODY = """
<nav><div class="strip">
  <a href="#device" id="home">Device</a>
  <div class="modes"><button id="measure">By Measurement</button><button id="date">By Date</button></div>
  <button id="toggle" aria-controls="filters" aria-expanded="false">Filters</button>
  <select id="layout" aria-label="Plots per row">
    <option value="auto">Auto</option><option value="1">1 per row</option><option value="2">2 per row</option>
  </select>
  <button id="language" lang="zh-CN">中文</button>
</div><div id="filters" hidden></div></nav>
<main>
  <header id="device">
    <div class="intro">
      <div><div id="eyebrow"></div><h1></h1><p id="description"></p></div>
      <aside><div id="hint">Click a plot to enlarge it.</div><div id="synced"></div><div id="live"></div></aside>
    </div>
    <div id="structure"></div>
  </header>
  <div id="results"></div>
</main>
<div id="notice" role="status" hidden></div>
<dialog aria-labelledby="caption">
  <div class="bar"><strong id="caption"></strong><button id="zoom">Zoom in</button><button id="close">Close ×</button></div>
  <div id="controls"></div><div id="view"></div>
</dialog>
"""


_STYLE = """
:root{--ink:#102644;--teal:#076e74;--muted:#475f74;--line:#cfdee5;--cols:2;scroll-padding-top:76px}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:white;color:var(--ink);font:17px/1.5 Arial,sans-serif;overflow-wrap:anywhere}
main,.strip,#filters{width:min(93%,1420px);margin:auto}
main{padding-bottom:60px}
h1,h2,h3,p{margin:0}
button,select,a{color:var(--teal);cursor:pointer;font:inherit;font-weight:bold}
button{background:none;border:0;padding:5px 0}
button:disabled{color:#687b8d;cursor:default;font-weight:normal}
button:enabled:hover,a:hover{text-decoration:underline;text-underline-offset:4px}
a{text-decoration:none}
:focus-visible{outline:3px solid #128694;outline-offset:2px}
select{color:var(--ink);font-weight:normal;font-size:14px;max-width:100%;padding:6px;border:1px solid #b7cbd4;background:white;border-radius:5px}
nav{position:sticky;z-index:2;top:0;background:white;border-bottom:1px solid var(--line)}
.strip,.modes,.bar,#filters,.intro,.head,.history,.positions{display:flex;align-items:center;gap:18px}
.strip{min-height:61px;font-size:15px;gap:24px}
#language{flex:none;border:1px solid #80b6b8;border-radius:5px;padding:5px 10px;font-size:14px}
#home{font-size:18px;max-width:28%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink)}
.modes{margin-right:auto;border-radius:6px;background:#f0f5f7;padding:3px;gap:0}
.modes button{padding:6px 13px;font-size:14px;border-radius:4px}
.modes [aria-pressed=true]{color:white;background:var(--teal)}
#filters{flex-wrap:wrap;padding:0 0 12px;gap:9px 16px;font-size:14px;max-height:35vh;overflow:auto}
#filters label{display:grid;gap:3px;color:var(--muted);max-width:190px}
#filters button{align-self:flex-end}
.intro{justify-content:space-between;padding:24px 0}
#eyebrow{font-weight:bold;color:var(--teal);font-size:15px;margin-bottom:6px}
h1{font-size:clamp(32px,3.4vw,49px);line-height:1.1;letter-spacing:-.035em}
p{margin-top:8px;white-space:pre-wrap}
#description,.meta,aside,details,#empty{color:var(--muted)}
aside{font-size:14px;text-align:right;max-width:420px;flex:none}
#live button{margin-left:14px}
#synced:not(:empty){margin-top:6px;font-weight:bold;color:var(--ink)}
#notice{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);max-width:94vw;padding:12px 16px;
    background:var(--ink);color:white;z-index:3;font-size:15px;border-radius:6px;box-shadow:0 4px 18px #10264433}
#structure{display:grid;grid-template-columns:minmax(0,65fr) minmax(0,35fr);gap:clamp(20px,3vw,52px);align-items:center}
#structure:not(:empty){padding-bottom:26px}
#structure>:only-child{grid-column:1/-1}
.map{display:block;position:relative;container-type:inline-size}
img{display:block;width:100%;height:auto;cursor:zoom-in;user-select:none;-webkit-user-drag:none}
.dot{position:absolute;transform:translate(-50%,-50%);display:grid;place-items:center;min-width:3.4%;min-height:3.4cqw;padding:2px .5cqw;background:#086c76;color:white;border:2px solid white;border-radius:30px;font:bold clamp(11px,2.1cqw,36px)/1 Arial;box-shadow:0 1px 5px #10264466}
.stacks{display:grid;gap:23px;grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr))}
.stacks h2{font-size:clamp(21px,1.8vw,28px);margin-bottom:9px}
.layer{text-align:center;font-size:clamp(16px,1.3vw,20px);font-weight:bold;padding:6px;border-bottom:1px solid white;print-color-adjust:exact}
.positions{justify-content:center;flex-wrap:wrap;gap:4px 18px}
.positions button{text-decoration:underline;text-underline-offset:4px;text-decoration-color:#80b6b8}
section{border-top:1px solid var(--line);padding:25px 0}
h2{font-size:clamp(24px,2.2vw,34px);letter-spacing:-.025em;line-height:1.2}
.head{justify-content:space-between;align-items:baseline}
.head a{flex:none;font-size:14px}
.pair{display:grid;gap:23px 16px;grid-template-columns:repeat(var(--cols),minmax(0,1fr));margin-top:15px}
article{min-width:0;max-width:1200px;width:100%;justify-self:center;container-type:inline-size}
.pair article:only-child{grid-column:1/-1;max-width:930px}
h3{font-size:clamp(17px,1.5vw,21px);line-height:1.3}
.meta{font-size:15px;margin-top:4px}
.background{display:inline-block;padding:1px 7px;border-radius:4px;font-weight:bold;font-size:14px;color:#075d64;background:#e5f4f2;margin-right:8px}
.earlier{border-top:1px solid var(--line);margin-top:18px;padding-top:10px}
.earlier summary{font-weight:bold;font-size:15px}
.earlier .pair{font-size:17px;color:var(--ink)}
.plot{aspect-ratio:1200/930;object-fit:contain}
.history{margin-top:5px;gap:5px 14px;padding:5px 10px;background:#f3f7f9;font-size:14px;border-radius:6px;flex-wrap:wrap}
.history label{display:flex;align-items:center;gap:7px;margin-left:auto;color:var(--muted)}
.history select{max-width:min(235px,54vw)}
.history .past{color:#904709;font-weight:bold}
.views{display:flex;flex-wrap:wrap;gap:6px 12px;margin:6px 0;font-size:14px}
.views:empty{display:none}
.views div{display:flex;padding:3px;background:#f0f5f7;border-radius:6px}
.views button{padding:3px 12px;border-radius:4px}
.views [aria-pressed=true]{color:white;background:var(--teal)}
#controls .views{margin:0;padding:6px 18px 0}
#controls:has(.views:not(:empty))~#view:not(.large)>img{max-height:calc(97dvh - 150px)}
details{margin-top:10px;font-size:14px}
summary{cursor:pointer;color:var(--teal);width:fit-content}
#empty{border-top:1px solid var(--line);padding:24px 0}
dialog{border:0;padding:0;background:white;color:var(--ink);width:97vw;max-width:97vw;max-height:97dvh}
dialog[open]{display:flex;flex-direction:column}
dialog::backdrop{background:#071d32c9}
body:has(dialog[open]){overflow:hidden}
.bar{border-bottom:1px solid var(--line);padding:8px 18px;font-size:16px}
.bar strong{margin-right:auto;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar button{flex:none}
#controls .history{margin:0;border-radius:0;padding:6px 18px}
#view{display:flex;overflow:auto;overscroll-behavior:contain;overflow-anchor:none}
#view>*{margin:auto;flex:none}
#view>img{width:auto;max-width:100%;max-height:calc(97dvh - 110px);object-fit:contain}
#view .map{width:100%}
#view.large>*{width:max(1250px,135vw);max-width:none;max-height:none}
#view.large img{cursor:zoom-out}
@container(max-width:510px){.history{gap:6px}.history select{max-width:110px}}
@media(max-width:920px){
  .intro{flex-direction:column;align-items:start;gap:10px}
  aside{text-align:left;max-width:none}
  #structure{grid-template-columns:1fr}
  .stacks{grid-template-columns:repeat(auto-fit,minmax(min(155px,100%),1fr));gap:12px}
}
@media(max-width:820px){
  :root{--cols:1}
  .strip,.bar{font-size:14px;gap:11px}
  #home{font-size:16px}
  .modes button{padding:6px 8px}
  .head a{display:none}
}
@media(max-width:680px){
  .bar{gap:5px;padding:6px;flex-wrap:wrap}
  .bar strong{width:100%}
  .strip{flex-wrap:wrap;gap:5px 12px;padding:6px 0}
  #home{flex:1;min-width:0;margin-right:auto}
  #language{padding:5px 7px}
  .strip{column-gap:8px}
  .modes{order:3;width:100%}
  .modes button{flex:1}
  .intro{padding:16px 0}
  #filters label{max-width:44%}
}
@media print{
  nav,.head a,aside,.history,.views,details,dialog[open]{display:none}
  article,header{break-inside:avoid}
  main{width:100%}
  :root{--cols:2!important}
}
"""


_COMMON = r"""
const $ = selector => document.querySelector(selector);
function resolveSectionTitles(data) {
    const names = new Map((data.sections || []).filter(s => s.anchor).map(s => [s.anchor, s.title]));
    for (const f of data.figures) if (names.has(f.section)) f.section = names.get(f.section);
    return data;
}
let model = resolveSectionTitles(JSON.parse($('#model').textContent));
$('#model').remove();
const results = $('#results'), modal = $('dialog'), view = $('#view');
const cards = new Map(), selected = new Map(), filters = new Map(), choice = new Map();
let byDate = false, showing = null, clickTimer;
const languageKey = 'dptk.report.language';
let chinese = false;
try {chinese = localStorage.getItem(languageKey)==='zh-CN';} catch {}
const tr = (english,zh) => chinese ? zh : english;
const custom = text => text && chinese && model.zh && Object.hasOwn(model.zh,text)
    && typeof model.zh[text]==='string' ? model.zh[text] : text;
const pointName = name => tr('Point ','测点 ')+name;
const tagNames = {
    workflow:{Compare:'对比', Power:'功率', 'MCD Peak Shift':'MCD 峰位移动'},
    product:{Linear:'线性', Log:'对数', 'Power dependence':'功率依赖', Angular:'角度分布', Polar:'极坐标',
             Map:'二维图', Slice:'切片', Curve:'曲线'},
    scan:{Power:'功率', 'Magnetic field':'磁场', Angle:'角度', Gate:'栅压', 'Top gate':'顶栅', 'Bottom gate':'底栅'}
};
function tag(key,value) {
    if (!chinese || !value || !tagNames[key]) return value;
    const [label] = value.split(' · ');
    return Object.hasOwn(tagNames[key],label) ? tagNames[key][label]+value.slice(label.length) : value;
}
const figureTitle = f => custom(f.title) || tag('product',f.product) || f.source;
// Views of one measurement share a card. A plot on its own is its own card.
const keyOf = f => f.card || f.id;
const preferred = ['Log','d²(DR/R)/dE²'];
const shortNames = {'d²(DR/R)/dE²':'D2E', 'd(DR/R)/dE':'dE', 'd²(DR/R)/dXdY':'dXdY'};
function parts(f) {
    const [kind,width] = f.card ? (f.product || '').split(' · ') : [''];
    return {kind, width:parseFloat(width) || 1};
}
function kindsOf(members) {
    const kinds = [...new Set(members.map(f => parts(f).kind))];
    return [...preferred.filter(k => kinds.includes(k)), ...kinds.filter(k => !preferred.includes(k))];
}
// Without a choice, show the preferred kind. A wide image is unreadable at the width
// of a card, so a card shows the narrowest and only the enlarged view offers the others.
function pick(members,enlarged) {
    const want = choice.get(keyOf(members[0])) || {}, kinds = kindsOf(members);
    const kind = kinds.includes(want.kind) ? want.kind : kinds[0];
    const same = members.filter(f => parts(f).kind===kind).sort((a,b) => parts(a).width-parts(b).width);
    return enlarged && same.find(f => parts(f).width===want.width) || same[0];
}
function cardsIn(items) {
    const found = new Map();
    for (const f of items) {
        if (!found.has(keyOf(f))) found.set(keyOf(f),[]);
        found.get(keyOf(f)).push(f);
    }
    return [...found.values()];
}
const average = n => n && tr('avg'+n,'平均 '+n+' 次');
function background(f) {
    const name = f.drr_background;
    if (name==='First') return tr('Self · first frame','Self · 首帧');
    if (name==='Last') return tr('Self · last frame','Self · 末帧');
    if (name==='Fitted') return tr('Fitted background','拟合背景');
    return name ? tr(name+' background',name+' 背景') : '';
}
function syncLabel() {
    const sync = new Date(model.synced_utc);
    const value = model.synced_utc && Number.isFinite(sync.getTime())
        ? sync.toLocaleString(tr('en','zh-CN'),{dateStyle:'medium', timeStyle:'medium'}) : '';
    $('#synced').textContent = value ? tr('Report data last synced ','报告数据上次同步于 ')+value : '';
}
const sourceDates = {
    acquisition:'采集日期',filename:'从文件名提取',modified_utc:'源文件修改日期',
    created_utc:'导出日期',png_mtime:'图片修改日期'
};
const fieldNames = {
    device:'器件', point:'测点', position:'位置', temperature:'温度', field:'磁场',
    angle:'角度', scan:'扫描', workflow:'工作流', product:'结果类型', date:'日期', section:'章节'
};
const language = $('#language');
language.onclick = () => {
    const x = view.scrollLeft, y = view.scrollTop, filterY = $('#filters').scrollTop;
    chinese = !chinese;
    try {localStorage.setItem(languageKey,tr('en','zh-CN'));} catch {}
    render(model);
    view.scrollLeft = x;
    view.scrollTop = y;
    $('#filters').scrollTop = filterY;
};
function labels() {
    syncLabel();
    document.documentElement.lang = tr('en','zh-CN');
    language.lang = tr('zh-CN','en');
    language.textContent = tr('中文','English');
    $('#measure').textContent = tr('By Measurement','按测量分组');
    $('#date').textContent = tr('By Date','按日期分组');
    $('#layout').setAttribute('aria-label',tr('Plots per row','每行图数'));
    const options = $('#layout').options;
    options[0].text = tr('Auto','自动');
    options[1].text = tr('1 per row','每行 1 张');
    options[2].text = tr('2 per row','每行 2 张');
    $('#zoom').textContent = view.classList.contains('large') ? tr('Fit','适应窗口') : tr('Zoom in','放大');
    $('#close').textContent = tr('Close ×','关闭 ×');
    $('#hint').textContent = tr('Click a plot to enlarge it.','单击图片放大。');
    if (openPlot) liveLabels();
    if (modal.open && showing===null) $('#caption').textContent = tr('Device map','器件结构图');
    for (const img of document.querySelectorAll('.map img')) img.alt = tr('Device map','器件结构图');
    for (const dot of document.querySelectorAll('.dot')) dot.title = pointName(dot.textContent);
    const stacks = $('.stacks');
    if (stacks) {
        stacks.setAttribute('aria-label',tr('Local layer stacks from top to bottom','各测点材料堆栈，从上到下'));
        [...stacks.children].forEach((stack,i) => {
            const p = model.points[i];
            stack.querySelector('h2 button').textContent = pointName(p.name);
            stack.querySelectorAll('.layer').forEach((band,j) => band.textContent = custom(p.layers[j]));
        });
    }
}
const fields = {
    device:'Device', point:'Point', position:'Position', temperature:'Temperature', field:'Field',
    angle:'Angle', scan:'Scan', workflow:'Workflow', product:'Product', date:'Date', section:'Section'
};
const join = values => [...new Set(values.filter(Boolean))].join(' · ');
const byName = new Intl.Collator('en', {numeric:true, sensitivity:'base'}).compare;
function el(tag, css='', text='') {
    const node = document.createElement(tag);
    if (css) node.className = css;
    node.textContent = text;
    return node;
}
function button(text, action) {
    const b = el('button','',text);
    b.onclick = action;
    return b;
}
function sectionGroups(figures) {
    const groups = new Map();
    if (!byDate) for (const section of model.sections || []) {
        groups.set('section:'+section.title, {...section, items:[]});
    }
    for (const f of figures) {
        let key, title;
        if (byDate) {
            key = f.date || '';
            title = key || tr('Date unavailable','日期未知');
        } else if (f.section) {
            key = 'section:'+f.section;
            title = f.section;
        } else {
            // Only relax angle and the top/bottom gate distinction. Other conditions must agree.
            const scan = (f.scan || '').replace(/^(?:TG|BG|Top gate|Bottom gate)$/i, 'Gate');
            // A PL or DR/R product is a view of the same map and is chosen inside its card.
            const product = f.workflow==='PL' || f.workflow==='DRR' ? '' : f.product;
            key = JSON.stringify([f.device,f.point,f.position,f.temperature,f.field,f.workflow,product,scan]);
            title = join([f.point && pointName(f.point), f.position!==f.point && f.position,
                          tag('workflow',f.workflow),tag('product',product),tag('scan',scan)]) || tr('Measurements','测量结果');
        }
        if (!groups.has(key)) groups.set(key, {title,items:[]});
        groups.get(key).items.push(f);
    }
    if (byDate) return [...groups.keys()].sort((a,b) => !a ? 1 : !b ? -1 : byName(b,a)).map(k => groups.get(k));
    // Plots without a section follow the last section that shows their position, or failing that their point.
    // The filter does not move them: every plot of the report counts, shown or not.
    const titles = [...new Set([...(model.sections || []).map(s => s.title),
                                ...model.figures.map(f => f.section).filter(Boolean)])];
    const home = f => {
        for (const field of ['position','point']) {
            const at = f[field] ? titles.map(t => model.figures.some(g => g.section===t && g.device===f.device
                && g[field]===f[field])).lastIndexOf(true) : -1;
            if (at>=0) return at+.5;
        }
        return Infinity;
    };
    const ordered = [];
    for (const [key,group] of groups) {
        if (!group.items.length) continue;
        // A series at several fixed gate voltages reads in that order, each voltage by angle,
        // whenever its plots were measured. Series along different gate axes stay apart.
        // An order written in layout.json comes first.
        group.items.sort((a,b) => (a.priority ?? Infinity)-(b.priority ?? Infinity)
            || (a.gate!=null)-(b.gate!=null)
            || (a.gate==null ? 0 : byName(a.scan,b.scan) || a.gate-b.gate || byName(a.angle,b.angle))
            || byName(a.date,b.date) || byName(a.scan,b.scan) || byName(a.angle,b.angle));
        const first = group.items[0], section = key.startsWith('section:');
        if (!section) group.note = join([first.temperature,first.field]);
        ordered.push([section ? titles.indexOf(first.section) : home(first), group]);
    }
    return ordered.sort((a,b) => a[0]-b[0] || 0).map(pair => pair[1]);
}

function choose(key, value) {
    if (value) filters.set(key,value);
    else filters.delete(key);
    render();
    results.scrollIntoView();
}
function filterControls() {
    const bar = $('#filters');
    bar.replaceChildren();
    for (const [key,caption] of Object.entries(fields)) {
        const values = new Set(model.figures.map(f => f[key]).filter(Boolean));
        if (filters.has(key)) values.add(filters.get(key));
        if (!values.size) continue;
        const label = el('label','',tr(caption,fieldNames[key])), select = el('select');
        select.add(new Option(tr('All','全部'),''));
        for (const v of [...values].sort(byName)) select.add(new Option(key==='section'?custom(v):tag(key,v),v));
        select.value = filters.get(key) || '';
        select.onchange = () => choose(key,select.value);
        label.append(select);
        bar.append(label);
    }
    bar.append(button(tr('Clear filters','清除筛选'), () => {filters.clear(); choose();}));
    $('#toggle').textContent = tr('Filters','筛选')+(filters.size ? ' ('+filters.size+')' : '');
}
function measureHeader() {
    document.documentElement.style.scrollPaddingTop = ($('nav').offsetHeight+12)+'px';
}
new ResizeObserver(measureHeader).observe($('nav'));
$('#toggle').onclick = () => {
    $('#filters').hidden = !$('#filters').hidden;
    $('#toggle').setAttribute('aria-expanded', String(!$('#filters').hidden));
};
$('#layout').onchange = e => document.documentElement.style.setProperty('--cols',e.target.value==='auto'?'':e.target.value);
$('#date').onclick = () => {byDate = true; render(); results.scrollIntoView();};
$('#measure').onclick = () => {byDate = false; render(); results.scrollIntoView();};

function jump(name,position) {
    const matches = f => f.point === name && (!position || f.position === position);
    if (modal.open) modal.close();
    let match = model.figures.find(f => matches(f) && cards.get(keyOf(f))?.isConnected);
    if (!match) {
        match = model.figures.find(matches);
        if (!match) return;
        filters.clear();
        render();
    }
    const card = cards.get(match.earlier_for || keyOf(match));
    (card?.isConnected ? card : cards.get(keyOf(match))).scrollIntoView();
}
function mapView() {
    const wrap = el('div','map');
    const img = image(tr('Device map','器件结构图'),() => null);
    img.src = source(model.map);
    wrap.append(img);
    for (const p of model.points || []) {
        if (![p.x,p.y].every(x => Number.isFinite(x) && x>=0 && x<=1)) continue;
        const dot = button(p.name, () => jump(p.name));
        dot.className = 'dot';
        dot.title = pointName(p.name);
        dot.style.left = p.x*100+'%';
        dot.style.top = p.y*100+'%';
        wrap.append(dot);
    }
    return wrap;
}
function structure(keepMap) {
    const box = $('#structure'), stacks = el('div','stacks'), colors = new Map();
    const palette = ['#9dc3e6','#70d2eb','#ffd79e','#c3e2c6','#d9c7eb','#f6b7b2'];
    if (keepMap) box.querySelector('.stacks')?.remove();
    else {
        box.replaceChildren();
        if (model.map && source(model.map)) box.append(mapView());
    }
    for (const p of model.points || []) {
        const stack = el('div'), title = el('h2'), links = el('div','positions');
        const positions = new Set(model.figures.filter(f => f.point===p.name).map(f => f.position).filter(Boolean));
        title.append(button(pointName(p.name), () => jump(p.name)));
        stack.append(title);
        for (const layer of p.layers || []) {
            if (!colors.has(layer)) colors.set(layer,palette[colors.size % palette.length]);
            const band = el('div','layer',layer);
            band.style.background = colors.get(layer);
            stack.append(band);
        }
        for (const pos of positions) links.append(button(pos, () => jump(p.name,pos)));
        stack.append(links);
        stacks.append(stack);
    }
    if (stacks.childElementCount) box.append(stacks);
}

function current(id) {return model.figures.find(f => f.id===id);}
// which() names the plot an image shows at the time of a click. The map has none.
function image(label,which) {
    const img = el('img');
    img.alt = label;
    img.tabIndex = 0;
    img.setAttribute('role','button');
    img.draggable = false;
    const activate = () => modal.open ? zoom() : enlarge(which());
    img.onkeydown = ev => {
        if (ev.key==='Enter' || ev.key===' ') {ev.preventDefault(); activate();}
    };
    img.onclick = ev => {
        clearTimeout(clickTimer);
        if (ev.detail>1) return;
        if (linked(current(which()))) clickTimer = setTimeout(activate,320);
        else activate();
    };
    img.ondblclick = () => {
        clearTimeout(clickTimer);
        if (linked(current(which()))) openLatest(current(which()));
    };
    return img;
}
function zoom() {
    const large = view.classList.toggle('large');
    $('#zoom').textContent = large ? tr('Fit','适应窗口') : tr('Zoom in','放大');
    view.scrollLeft = (view.scrollWidth-view.clientWidth)/2;
    view.scrollTop = (view.scrollHeight-view.clientHeight)/2;
}
$('#zoom').onclick = zoom;
$('#close').onclick = () => modal.close();
modal.onclick = ev => {if (ev.target===modal) modal.close();};
modal.onclose = () => {
    if (openPlot && notice?.target===$('#caption')) notice = null;
    showing=null;
    view.replaceChildren();
    view.classList.remove('large');
    $('.strip').append(language);
};
function enlarge(id) {
    showing = id;
    if (openPlot) openPlot.hidden = true;
    $('#zoom').textContent = tr('Zoom in','放大');
    $('#controls').replaceChildren();
    if (id===null) {
        $('#caption').textContent = tr('Device map','器件结构图');
        view.replaceChildren(mapView());
    } else {
        const f = current(id);
        if (!f) return;
        showing = pick(cards.get(keyOf(f)).members,true).id;
        view.replaceChildren(image('',() => showing));
        $('#controls').append(el('div','views'),el('div','history'));
        display(current(showing));
    }
    $('#zoom').before(language);
    modal.showModal();
}
function historyBar(bar,f,index) {
    const latest = f.versions.length-1;
    const select = el('select');
    const change = i => {
        if (i===latest) selected.delete(f.id);
        else selected.set(f.id,i);
        display(f);
    };
    const undo = button(tr('↶ Undo','↶ 撤销'), () => change(index-1));
    const redo = button(tr('↷ Redo','↷ 重做'), () => change(index+1));
    undo.disabled = index===0;
    redo.disabled = index===latest;
    const label = el('label',index===latest?'':'past',tr('History','历史版本'));
    f.versions.forEach((v,i) => {
        const when = (v.when || '').replace('T',' ').slice(0,16);
        const name = i===latest ? tr('Latest','最新') : (i===0?tr('Original','原始'):tr('Version ','版本 ')+(i+1));
        select.add(new Option(join([name,average(v.average_count),when]),i));
    });
    select.selectedIndex = index;
    select.disabled = !latest;
    select.onchange = () => change(select.selectedIndex);
    label.append(select);
    bar.replaceChildren(undo,redo);
    addRefresh(bar,f);
    bar.append(label);
}
// Buttons for the views of a card. The card and the enlarged view share the choice of product.
function switcher(bar,card,f,enlarged,full) {
    const now = parts(f), key = keyOf(f);
    now.range = choice.get(key)?.range || 'focus';
    const focused = bar.contains(document.activeElement) && document.activeElement.dataset.view;
    const group = (values,label,field,name) => {
        if (values.length<2) return;
        const box = el('div');
        box.setAttribute('role','group');
        box.setAttribute('aria-label',name);
        for (const value of values) {
            const b = button(label(value), () => {
                choice.set(key,{...choice.get(key),kind:now.kind,[field]:value});
                show(card);
                if (showing!==null && keyOf(current(showing) || {})===key) {
                    // A message about the previous view must not stay as the caption of this one.
                    if (openPlot && notice?.target===$('#caption')) notice = null;
                    showing = pick(card.members,true).id;
                    display(current(showing));
                }
            });
            b.dataset.view = field+value;
            b.setAttribute('aria-pressed',String(now[field]===value));
            box.append(b);
        }
        bar.append(box);
    };
    bar.replaceChildren();
    group(kindsOf(card.members), kind => shortNames[kind] || tag('product',kind), 'kind', tr('Product','结果类型'));
    if (enlarged) group([...new Set(card.members.filter(m => parts(m).kind===now.kind).map(m => parts(m).width))]
        .sort((a,b) => a-b), width => width+'×', 'width', tr('Image width','图片宽度'));
    if (full) group(['focus','full'], value => value==='full' ? tr('Full X','完整 X 轴') : tr('Focus','聚焦'),
                    'range',tr('X range','X 轴范围'));
    // Rebuilding the buttons must not take the keyboard focus away from them.
    if (focused) [...bar.querySelectorAll('button')].find(b => b.dataset.view===focused)?.focus();
}
// Paint a plot wherever it is on screen. That is its card, the enlarged view or both.
const failedFull = new Map();
function display(f, force=false) {
    const card = cards.get(keyOf(f));
    const index = Math.min(selected.get(f.id) ?? Infinity,f.versions.length-1);
    const version = f.versions[index], full = source(version.full_src,f.id);
    const available = full && failedFull.get(f.id)!==full;
    const useFull = available && choice.get(keyOf(f))?.range==='full';
    const src = useFull ? full : source(version.src,f.id);
    const count = version.average_count || f.average_count;
    const paint = (img,bar) => {
        if (img.getAttribute('src')!==src || force) {
            img.onerror = useFull ? () => {
                if (img.getAttribute('src')!==full || !img.complete || img.naturalWidth) return;
                failedFull.set(f.id,full);
                const visible = current(f.id);
                if (visible) display(visible);
            } : null;
            if (src) img.src = src;
            else img.removeAttribute('src');
        }
        historyBar(bar,f,index);
    };
    if (card?.figure?.id===f.id) {
        const meta = card.querySelector('.meta');
        meta.textContent = join([f.position || f.point,f.temperature,f.field,f.angle,
                                 tag('scan',f.scan),average(count),f.date]);
        if (background(f)) meta.prepend(el('span','background',background(f)));
        card.querySelector('details p').textContent = [
            join([f.device,f.point && pointName(f.point),f.position,tag('workflow',f.workflow),tag('product',f.product)]),
            join([f.date, chinese && Object.hasOwn(sourceDates,f.date_source) ? sourceDates[f.date_source] : f.date_source]),
            version.source || f.source,
            tr('Undo, Redo and History only change the displayed image.','撤销、重做和历史版本仅切换当前显示的图片。')
        ].filter(Boolean).join('\n');
        switcher(card.querySelector('.views'),card,f,false,available);
        paint(card.querySelector('img'),card.querySelector('.history'));
    }
    if (showing===f.id) {
        if (openPlot) openPlot.hidden = !linked(f);
        view.querySelector('img').alt = figureTitle(f);
        if (!openPlot || notice?.target!==$('#caption')) $('#caption').textContent = join([figureTitle(f),background(f)]);
        if (card) switcher($('#controls .views'),card,f,true,available);
        else $('#controls .views').replaceChildren();
        paint(view.querySelector('img'),$('#controls .history'));
    }
}
function show(card) {
    const f = card.figure = pick(card.members);
    const title = figureTitle(f);
    card.querySelector('summary').textContent = tr('Measurement details and source','测量详情与来源');
    card.querySelector('h3').textContent = title;
    card.querySelector('img').alt = title;
    card.querySelector('.note').textContent = custom(f.note) || '';
    card.querySelector('.note').hidden = !f.note;
    display(f);
}
function plot(members) {
    const key = keyOf(members[0]);
    let card = cards.get(key);
    if (!card) {
        card = el('article');
        cards.set(key,card);
        const img = image('',() => card.figure.id);
        img.className = 'plot';
        img.loading = 'lazy';
        const details = el('details');
        details.append(el('summary'),el('p'));
        card.append(el('h3'),el('div','meta'),el('div','views'),img,
                    el('div','history'),el('p','note'),details);
    }
    if (card.chinese!==chinese || card.zh!==model.zh || card.members?.length!==members.length
        || members.some((f,i) => f!==card.members[i])) {
        card.members = members;
        card.chinese = chinese;
        card.zh = model.zh;
        show(card);
    }
    return card;
}

function render(previous) {
    const anchor = [...results.querySelectorAll('article')].find(n => n.getBoundingClientRect().bottom>0);
    const y = anchor?.getBoundingClientRect().top;
    document.title = $('h1').textContent = custom(model.title);
    $('#home').textContent = model.device || tr('Device','器件');
    $('#description').textContent = custom(model.description) || '';
    $('#measure').setAttribute('aria-pressed', String(!byDate));
    $('#date').setAttribute('aria-pressed', String(byDate));
    const keepMap = !previous ? $('#structure').hasChildNodes()
        : previous.map===model.map && JSON.stringify(previous.points)===JSON.stringify(model.points);
    if (!keepMap || previous && (previous.figures.length!==model.figures.length
        || model.figures.some((f,i) => f.point!==previous.figures[i].point || f.position!==previous.figures[i].position))) {
        structure(keepMap);
        if (!keepMap && modal.open && showing===null) {
            if (model.map) view.replaceChildren(mapView());
            else modal.close();
        }
    }
    filterControls();
    labels();
    const visible = model.figures.filter(f => [...filters].every(([key,v]) => f[key]===v));
    const expanded = new Set([...results.querySelectorAll('section > details[open]:not(.earlier)')].map(d => d.parentNode.groupTitle));
    const unfolded = new Set([...results.querySelectorAll('.earlier[open] article')].map(a => keyOf(a.figure)));
    let shown = 0, folded = 0;
    const next = document.createDocumentFragment();
    for (const group of sectionGroups(visible)) {
        const section = el('section'), head = el('div','head'), grid = el('div','pair');
        const existing = group.anchor && document.getElementById(group.anchor);
        if (group.anchor && /^[a-zA-Z][\w-]*$/.test(group.anchor) && (!existing || results.contains(existing))
            && !next.getElementById(group.anchor)) section.id = group.anchor;
        section.groupTitle = group.title;
        const top = el('a','',tr('Device ↑','器件 ↑'));
        top.href = '#device';
        head.append(el('h2','',byDate?group.title:custom(group.title)),top);
        section.append(head);
        if (group.note) section.append(el('p','',custom(group.note)));
        const grouped = cardsIn(group.items), available = new Set(group.items.map(keyOf));
        const earlier = [];
        for (const members of grouped) {
            // A date or product filter can remove the higher-count counterpart.
            // Always show the remaining match directly in that case.
            if (members[0].earlier_for && available.has(members[0].earlier_for)) {
                earlier.push(members);
            } else {
                grid.append(plot(members));
                shown++;
            }
        }
        section.append(grid);
        if (earlier.length) {
            folded += earlier.length;
            const details = el('details','earlier'), oldGrid = el('div','pair');
            details.open = earlier.some(members => unfolded.has(keyOf(members[0])));
            for (const members of earlier) oldGrid.append(plot(members));
            details.append(el('summary','',tr('Other results ('+earlier.length+')','其他结果（'+earlier.length+' 张图卡）')),oldGrid);
            section.append(details);
        }
        if (group.caption) section.append(el('p','note',custom(group.caption)));
        if (group.details) {
            const details = el('details');
            details.open = expanded.has(group.title);
            details.append(el('summary','',tr('Original analysis and sources','原始分析与来源')),el('p','',custom(group.details)));
            section.append(details);
        }
        next.append(section);
    }
    const merged = shown<visible.length;
    $('#eyebrow').textContent = join([model.device, tr((filters.size ? visible.length+' of ' : '')+model.figures.length+' plots'
        +(merged ? ' on '+shown+' cards' : '')+(folded ? ' + '+folded+' other results' : ''),
        (filters.size ? visible.length+' / ' : '')+model.figures.length+' 张图'+(merged ? '，'+shown+' 张图卡' : '')
        +(folded ? '，另有 '+folded+' 张其他结果' : ''))]);
    if (!visible.length) {
        const empty = el('p','',filters.size?tr('No plots match these filters. ','没有符合筛选条件的图片。'):
                         tr('No plots have been added.','尚未添加图片。'));
        empty.id = 'empty';
        if (filters.size) empty.append(button(tr('Clear filters','清除筛选'), () => {filters.clear(); choose();}));
        next.append(empty);
    }
    results.replaceChildren(next);
    if (previous) {
        const present = new Set(model.figures.map(f => f.id)), keys = new Set(model.figures.map(keyOf));
        for (const key of cards.keys()) if (!keys.has(key)) {cards.delete(key); choice.delete(key);}
        for (const id of selected.keys()) if (!present.has(id)) selected.delete(id);
        if (showing!==null) {
            // The enlarged plot can be a wider image than the one its card repaints.
            if (!present.has(showing)) modal.close();
            else display(current(showing));
        }
        if (scrollY>0 && anchor?.isConnected && y<innerHeight) scrollBy(0,anchor.getBoundingClientRect().top-y);
    }
}
"""


_SNAPSHOT = r"""
function source(path) {
    if (path?.startsWith('images/')) path = model.previews?.[path];
    return /^data:image\/(png|jpeg|webp);base64,/i.test(path) ? path : '';
}
"""

_RELATIVE = r"""
function source(path) {
    return typeof path==='string' && /^images\/[a-f0-9]{64}\.png$/.test(path) ? path : '';
}
document.body.dataset.revision = model.revision;
// Older public models stored the device only at the report level.
for (const f of model.figures) f.device ||= model.device;
if (parent !== window && ['file:','https:','http:'].includes(location.protocol)) {
    if (['#zh-CN','#en'].includes(location.hash)) chinese = location.hash==='#zh-CN';
    // Bubble after the view change. The control may have been rebuilt, so
    // use the original event path and read the selected view from its card.
    function reportSelection(event) {
        const path = event.composedPath();
        const card = path.find(node => node.tagName==='ARTICLE');
        if (!card && !path.includes(modal)) return;
        const target = event.target;
        if (!(target.tagName==='IMG' || target.dataset.view ||
              path.some(node => node.classList?.contains('history')))) return;
        const f = modal.open ? current(showing) : card?.figure;
        if (!f) return;
        const version = selected.get(f.id) ?? f.versions.length-1;
        const controls = modal.open ? modal : card;
        const full = controls.querySelector('[data-view=rangefull][aria-pressed=true]');
        parent.postMessage({type:'dptk-select',device:model.device,revision:model.revision,
            id:f.id,version,range:full?'full':'focus'},location.protocol==='file:'?'*':location.origin);
    }
    document.addEventListener('click',reportSelection);
    document.addEventListener('change',reportSelection);
    document.addEventListener('keydown',event => {
        if (event.target.tagName==='IMG' && ['Enter',' '].includes(event.key)) reportSelection(event);
    });
}
"""

_READ_ONLY = r"""
const openPlot = null;
function linked() {return false;}
function openLatest() {}
function addRefresh() {}
"""


_LIVE = r"""
const {assets,report_id,port} = model;
const localFile = location.protocol==='file:';
const bust = new Map();
const openPlot = button('', () => {
    const f = current(showing);
    if (linked(f)) openLatest(f);
});
openPlot.hidden = true;
openPlot.id = 'openPlot';
$('#zoom').before(openPlot);
const status = el('span');
const autoStatus = ['Checking this file every 10 s','每 10 秒检查本地报告'];
let noticeTimer, notice, stateText = autoStatus;
status.setAttribute('role','status');
const checkNow = button('',check);
if (localFile) $('#live').append(status,checkNow);
function liveLabels() {
    status.textContent = tr(...stateText);
    openPlot.textContent = tr('Open in DPTK','在 DPTK 中打开');
    checkNow.textContent = tr('Check now','立即检查');
    if (localFile) $('#hint').textContent += tr(' Double-click a linked plot to open its latest version in DPTK.',
                                 '双击已关联的图片，在 DPTK 中打开最新版本。');
    if (notice) notice.target.textContent = tr(...notice.text);
}
function source(path,id) {
    if (typeof path!=='string' || !/^images\/[a-f0-9]{64}\.png$/.test(path)) return '';
    return encodeURIComponent(assets)+'/'+path+(bust.get(id) || '');
}
function linked(f) {
    return localFile && f && Number.isInteger(port) && port>=1024 && port<=65535 && /^[a-f0-9]{64}$/.test(f.token);
}
async function openLatest(f) {
    if (!linked(f)) return;
    const message = modal.open ? $('#caption') : $('#notice');
    clearTimeout(noticeTimer);
    message.hidden = false;
    const show = (...text) => {
        if (message===$('#caption') && (showing!==f.id || !modal.open)) return;
        notice = {target:message,text};
        message.textContent = tr(...text);
    };
    show('Contacting DPTK…','正在连接 DPTK…');
    try {
        const response = await fetch('http://127.0.0.1:'+port+'/open', {
            method:'POST', headers:{'Content-Type':'text/plain'}, body:f.token, credentials:'omit',
            redirect:'error', referrerPolicy:'no-referrer', signal:AbortSignal.timeout(5000)
        });
        if (!response.ok) throw Error();
        show('Sent to DPTK.','已发送至 DPTK。');
    } catch {
        show('Could not connect. Start DPTK and check the local report link.','连接失败，请启动 DPTK 并检查本机报告关联。');
    }
    noticeTimer = setTimeout(() => {
        $('#notice').hidden = true;
        notice = null;
        if (message===$('#caption') && showing===f.id) {
            const item = current(f.id) || f;
            message.textContent=join([figureTitle(item),background(item)]);
        }
    },4500);
}
function addRefresh(bar,f) {
    if (!localFile) return;
    bar.append(button(tr('Refresh','刷新'), () => {
        bust.set(f.id,'?refresh='+Date.now());
        display(f,true);
        check();
    }));
}

let pending, content = document.body.dataset.content;
function finish(text) {
    clearTimeout(pending.timer);
    pending.frame.remove();
    pending = null;
    stateText = text;
    status.textContent = tr(...text);
}
function settle() {
    const now = new Date();
    finish(['File checked '+now.toLocaleTimeString('en'), '已检查本地报告 '+now.toLocaleTimeString('zh-CN')]);
    if (failedFull.size) {
        const retry = [...failedFull.keys()];
        failedFull.clear();
        for (const id of retry) {
            const f = current(id);
            if (f) display(f);
        }
    }
    // Dropbox can deliver an image after the new HTML arrives.
    for (const img of document.querySelectorAll('img[src]')) {
        if (img.complete && !img.naturalWidth) img.src = img.src;
    }
}
function check() {
    if (pending || location.protocol!=='file:') return;
    // A page from an earlier DPTK has no content ID and compares revisions.
    const frame = el('iframe'), nonce = '?dptk_index='+Date.now()+'&since='+(content || model.revision);
    frame.hidden = true;
    frame.setAttribute('sandbox','allow-scripts');
    frame.src = location.href.split(/[?#]/)[0]+nonce;
    pending = {frame,nonce,timer:setTimeout(() => finish(['Update check unavailable.','暂时无法检查更新。']),5000)};
    document.body.append(frame);
}
window.addEventListener('message',event => {
    if (!pending || event.source!==pending.frame.contentWindow || event.origin!=='null'
        || event.data?.nonce!==pending.nonce) return;
    if (event.data.unchanged) return settle();
    const next = event.data.report;
    if (!next || next.report_id!==report_id || next.assets!==assets || !Number.isSafeInteger(next.revision)
        || !Array.isArray(next.figures) || !next.figures.every(f => f && Array.isArray(f.versions)
            && f.versions.length)) {
        finish(['Report changed. Reopen the file.','报告已变更，请重新打开文件。']);
        return;
    }
    const id = event.data.content, identified = typeof id==='string' && /^\d+$/.test(id);
    if (identified ? id===content : next.revision<=model.revision) return settle();
    content = identified ? id : '';
    const when = new Date();
    finish(['Updated '+when.toLocaleTimeString('en'), '已更新 '+when.toLocaleTimeString('zh-CN')]);
    const before = model, old = new Map(before.figures.map(f => [f.id,f]));
    if (JSON.stringify(before.zh)===JSON.stringify(next.zh)) next.zh = before.zh;
    next.figures = next.figures.map(f => {
        const prior = old.get(f.id);
        if (JSON.stringify(prior)===JSON.stringify(f)) return prior;
        const viewed = prior?.versions[selected.get(f.id)];
        if (viewed) {
            const i = f.versions.findIndex(v => v.src===viewed.src && v.when===viewed.when);
            if (i>=0) selected.set(f.id,i);
        }
        return f;
    });
    // Averaging another repeat gives a card a new identity. Its plots are the same,
    // so it keeps its place on screen and the view the reader chose.
    for (const f of next.figures) {
        const from = old.has(f.id) && keyOf(old.get(f.id)), to = keyOf(f);
        if (from && from!==to && cards.has(from) && !cards.has(to)) {
            cards.set(to,cards.get(from));
            cards.delete(from);
            if (choice.has(from)) choice.set(to,choice.get(from));
            choice.delete(from);
        }
    }
    model = resolveSectionTitles(next);
    syncLabel();
    if (before.zh===next.zh && before.title===next.title && before.description===next.description && before.map===next.map
        && before.device===next.device && JSON.stringify(before.points)===JSON.stringify(next.points)
        && JSON.stringify(before.sections)===JSON.stringify(next.sections)
        && before.figures.length===next.figures.length && next.figures.every((f,i) => {
            const prior = before.figures[i];
            return prior===f || (prior.id===f.id && prior.priority===f.priority && prior.card===f.card
                && prior.earlier_for===f.earlier_for
                && Object.keys(fields).every(k => f[k]===prior[k]));
        })) {
        for (const card of cards.values()) {
            const members = card.members.map(f => current(f.id));
            if (members.some((f,i) => f!==card.members[i])) plot(members);
        }
        if (showing!==null) display(current(showing));
        return;
    }
    render(before);
});
let timer;
function resume() {
    clearInterval(timer);
    if (document.hidden) return;
    check();
    timer = setInterval(check,10000);
}
if (localFile) {
    window.addEventListener('focus',resume);
    document.addEventListener('visibilitychange',resume);
    if (!document.hidden) timer = setInterval(check,10000);
}
"""
