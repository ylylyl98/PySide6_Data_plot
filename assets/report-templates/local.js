/* Local DPTK bridge. Only the original page can choose the loopback port. */
let dptkModel = JSON.parse($('model').textContent);
const dptkPort = dptkModel.port;
const dptkLocal = location.protocol === 'file:';
const dptkLive = dom('div', null, 'dptk-live');
const dptkStatus = dom('span');
const dptkCheckButton = button('', dptkCheck);
dptkStatus.setAttribute('role', 'status');
dptkCheckButton.append(bilingual('立即检查', 'Check now'));
dptkLive.append(bilingual('每 10 秒检查本地报告', 'Checking this file every 10 s'), dptkStatus, dptkCheckButton);
if (dptkLocal) $('notice').before(dptkLive);

function dptkSource(id) {
    const match = typeof id === 'string' && /^media\/dptk-([a-f0-9]{64})\.png$/.exec(id);
    if (!match || !/^[^/\\:\x00-\x1f]+\.assets$/.test(dptkModel.assets)) throw Error('图像路径无效');
    return encodeURIComponent(dptkModel.assets) + '/images/' + match[1] + '.png';
}

// Count figure identities separately from version and full-range PNGs.
function dptkCounts(doc) {
    const items = doc.sections.flatMap(section => section.items);
    const figures = new Set(items.map(i => i.figureId)).size;
    const previews = items.reduce((n,i) => n + i.images.length,0);
    return bilingual(figures + ' 张图 · ' + items.length + ' 个版本 · ' + previews + ' 张预览图',
        figures + ' figures · ' + items.length + ' versions · ' + previews + ' previews');
}

// NAS separates earlier versions into another section. Add missing choices
// only inside the reader, keeping the catalog, filters and slot counts intact.
let dptkCacheDevice, dptkVersions;
function dptkViews(group) {
    const result = views(group);
    if (!group[0]?.dptk) return result;
    if (dptkCacheDevice !== device) {
        dptkCacheDevice = device;
        dptkVersions = new Map();
        for (const section of device.sections) {
            for (const item of section.items) {
                if (!item.dptk) continue;
                if (!dptkVersions.has(item.figureId)) dptkVersions.set(item.figureId, new Map());
                dptkVersions.get(item.figureId).set(item.versionIndex,item);
            }
        }
    }
    for (const id of new Set(group.map(i => i.figureId))) {
        const known = new Set(group.filter(i => i.figureId === id).map(i => i.versionIndex));
        for (const [n,item] of dptkVersions.get(id) || []) {
            if (!known.has(n)) result.push(...views([item]));
        }
    }
    return result;
}

function dptkLinked(choice) {
    if (!dptkLocal || !choice?.item?.dptk || dptkPort !== dptkModel.port ||
        !Number.isInteger(dptkPort) || dptkPort < 1024 || dptkPort > 65535) return;
    const {figureId, versionIndex} = choice.item;
    if (!Number.isSafeInteger(versionIndex) || versionIndex < 0 || !choice.item.images.includes(choice.id)) return;
    const fig = dptkModel.figures.find(f => f.id === figureId);
    const version = fig?.versions[versionIndex];
    if (!version || !/^[a-f0-9]{64}$/.test(fig.token)) return;
    if (!choice.id.startsWith('media/dptk-')) return;
    const src = 'images/' + choice.id.slice('media/dptk-'.length);
    if (src === version.src || src === version.full_src) return fig;
}

async function dptkOpen(choice) {
    const fig = dptkLinked(choice);
    if (!fig) return;
    const note = dom('div', null, 'dptk-feedback');
    note.setAttribute('role', 'status');
    note.append(bilingual('正在连接 DPTK…', 'Contacting DPTK…'));
    document.querySelector('.dptk-feedback')?.remove();
    ($('zoom').open ? $('zoom') : document.body).append(note);
    try {
        const response = await fetch('http://127.0.0.1:' + dptkPort + '/open', {
            method: 'POST', headers: {'Content-Type':'text/plain'}, body: fig.token,
            credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer',
            signal: AbortSignal.timeout(5000)
        });
        if (!response.ok) throw Error();
        note.replaceChildren(bilingual('已发送至 DPTK。', 'Sent to DPTK.'));
    } catch {
        note.replaceChildren(bilingual('连接失败，请启动 DPTK 并检查本机报告关联。',
            'Could not connect. Start DPTK and check the local report link.'));
    }
    setTimeout(() => note.remove(), 4500);
}

const dptkClicks = new WeakMap();
function dptkClick(node, choice) {
    const get = typeof choice === 'function' ? choice : () => choice;
    dptkClicks.get(node)?.();
    const single = node.onclick;
    let timer;
    dptkClicks.set(node, () => { clearTimeout(timer); node.onclick = single; });
    node.onclick = event => {
        if (!event.detail || node.closest(".atlas-picking") || !dptkLinked(get())) return single?.call(node, event);
        clearTimeout(timer);
        if (event.detail > 1) return;
        timer = setTimeout(() => { if (node.isConnected) single?.call(node, event); }, 340);
    };
    node.ondblclick = event => {
        if (node.closest('.atlas-picking') || !dptkLinked(get())) return;
        clearTimeout(timer);
        event.preventDefault();
        dptkOpen(get());
    };
}

function dptkControls(img, bar, choice, options, select) {
    if (!choice?.item?.dptk) return;
    const row = dom('span', null, 'dptk-tools');
    const item = choice.item;
    const action = (zh,en,fn) => {
        const b = button('', fn);
        b.append(bilingual(zh,en));
        row.append(b);
        return b;
    };
    if (item.versionCount > 1) {
        const step = (delta,zh,en) => {
            const candidates = options.filter(o => o.item.figureId === item.figureId &&
                o.item.versionIndex === item.versionIndex + delta);
            const target = candidates[item.images.indexOf(choice.id)] || candidates[0];
            action(zh,en,() => select(target)).disabled = !target;
        };
        step(-1,'↶ 撤销','↶ Undo');
        step(1,'↷ 重做','↷ Redo');
    }
    if (dptkLocal) action('刷新','Refresh',() => {
        // Polarization panes move the image outside .plot. Refresh it in place.
        if (!img.closest(".pol-pane")) select(choice);
        const next = img.id === 'full' ? img : bar.closest('figure')?.querySelector('img.photo');
        if (next) {
            images.unobserve(next);
            next.src = dptkSource(choice.id) + '?refresh=' + Date.now();
        }
        dptkCheck();
    });
    if (dptkLinked(choice)) {
        img.title = language === 'en' ? 'Double-click to open the latest version in DPTK' : '双击在 DPTK 中打开最新版本';
        action('在 DPTK 中打开最新版本','Open latest in DPTK',() => dptkOpen(choice));
    }
    dptkClick(img,choice);
    bar.append(row);
}
function dptkChart(chart,tabs,choices,n,change) {
    if (dptkLocal && choices[n].item.dptk) {
        // The HTML may arrive before its sibling PNG. Keep the image in
        // the DOM so that the next check can retry it without losing the card.
        chart.onerror = () => chart.classList.add('dptk-missing');
        chart.onload = () => chart.classList.remove('dptk-missing');
    }
    dptkControls(chart,tabs,choices[n],choices,o => change(choices.indexOf(o)));
}
function dptkZoom(choice,options,update) {
    const img = $('full'), bar = $('zoom-tools');
    dptkClicks.get(img)?.();
    img.removeAttribute('title');
    bar.querySelector('.dptk-tools')?.remove();
    dptkControls(img,bar,choice,options,o => update(o.id,o));
}

let dptkPending, dptkTimer;
function dptkFinish(zh,en) {
    clearTimeout(dptkPending.timer);
    dptkPending.frame.remove();
    dptkPending = null;
    dptkCheckButton.disabled = false;
    dptkStatus.replaceChildren(bilingual(zh,en));
}
function dptkCheck() {
    if (!dptkLocal || dptkPending) return;
    const frame = dom('iframe');
    const nonce = '?dptk_index=' + Date.now() + '&since=' + document.body.dataset.content;
    frame.hidden = true;
    frame.setAttribute('sandbox','allow-scripts');
    frame.src = location.href.split(/[?#]/)[0] + nonce;
    dptkCheckButton.disabled = true;
    dptkStatus.replaceChildren(bilingual('正在检查…','Checking…'));
    dptkPending = {frame,nonce,timer:setTimeout(() =>
        dptkFinish('暂时无法检查更新。','Update check unavailable.'),5000)};
    document.body.append(frame);
}
window.addEventListener('message', async event => {
    if (!dptkPending || event.source !== dptkPending.frame.contentWindow || event.origin !== 'null' ||
        event.data?.nonce !== dptkPending.nonce) return;
    const {unchanged,report,nas,content} = event.data;
    const time = new Date().toLocaleTimeString();
    if (unchanged) {
        for (const img of document.querySelectorAll('img[src]')) {
            if (img.complete && !img.naturalWidth) img.src = img.src;
        }
        return dptkFinish('已检查 ' + time,'Checked ' + time);
    }
    if (!report || report.report_id !== dptkModel.report_id || report.assets !== dptkModel.assets ||
        report.port !== dptkPort || !Number.isSafeInteger(report.revision) || !Array.isArray(report.figures) ||
        !report.figures.every(f => Array.isArray(f?.versions) && f.versions.length) ||
        report.device !== dptkModel.device || report.revision < dptkModel.revision ||
        nas?.index?.devices?.length !== 1 || nas.index.devices[0].id !== report.device ||
        nas.device?.id !== report.device || nas.device?.intro?.report_id !== report.report_id ||
        nas.device.intro.revision !== report.revision || !Array.isArray(nas.device.sections) || !/^\d+$/.test(content)) {
        return dptkFinish('报告已变更，请重新打开文件。','Report changed. Reopen the file.');
    }
    clearTimeout(dptkPending.timer);
    try {
        const y = window.scrollY;
        const chapter = document.querySelector('.group-tabs [aria-pressed=true] .chapter-name')?.textContent;
        $('zoom').close();
        $('panel').close();
        dptkModel = report;
        $('model').textContent = JSON.stringify(report);
        $('nas-data').textContent = JSON.stringify(nas);
        index = await getDoc('index','INDEX');
        $('updated').textContent = '更新于 ' + index.date.slice(0,16).replace('T',' ');
        listing();
        const previous = device;
        await load();
        if (!device || device === previous) throw Error();
        if (chapter) {
            const names = document.querySelectorAll('.group-tabs .chapter-name');
            Array.from(names).find(node => node.textContent === chapter)?.closest('button')?.click();
        }
        document.body.dataset.content = content;
        window.scrollTo(0,y);
        dptkFinish('已更新 ' + time,'Updated ' + time);
    } catch {
        dptkFinish('更新失败，请重新打开文件。','Update failed. Reopen the file.');
    }
});
function dptkResume() {
    clearInterval(dptkTimer);
    if (document.hidden) return;
    dptkCheck();
    dptkTimer = setInterval(dptkCheck,10000);
}
if (dptkLocal) {
    window.addEventListener('focus',dptkResume);
    document.addEventListener('visibilitychange',dptkResume);
    if (!document.hidden) dptkTimer = setInterval(dptkCheck,10000);
}

// The legend can expose even coincident spots without moving their coordinates.
function dptkSpot(row,mark) {
    row.tabIndex = 0;
    const update = () => mark.classList.toggle('dptk-highlight',row.matches(':hover,:focus'));
    for (const event of ['mouseenter','mouseleave','focus','blur']) row.addEventListener(event,update);
}
