const dptkFilters = new Map();
let dptkByDate = false;
const dptkFields = {
    point:['测点','Point'], position:['位置','Position'], temperature:['温度','Temperature'],
    field:['磁场','Magnetic field'], angle:['角度','Angle'], scan:['扫描','Scan'],
    gate:['栅压','Gate'], workflow:['工作流','Workflow'], product:['产品','Product'],
    date:['日期','Date'], section:['章节','Section']
};
const dptkFilterBox = dom('section',null,'dptk-filters');
dptkFilterBox.setAttribute('translate','no');
$('notice').before(dptkFilterBox);
const dptkFilterValue = (f,key) => String(f[key] ?? '');
const dptkFilterLabel = (zh,en) => language === 'en' ? en : zh;

// This independent index never modifies the NAS document or calls load().
function dptkFilterPanel() {
    const rows = dptkModel.figures.filter(f =>
        [...dptkFilters].every(([k,v]) => dptkFilterValue(f,k) === v));
    const count = rows.length, total = dptkModel.figures.length;
    const open = dptkFilterBox.querySelector('details')?.open || false;
    const by = dom('div',null,'dptk-grouping');
    for (const [date,zh,en] of [[false,'原顺序','Original order'],[true,'按日期','By date']]) {
        const b = button('',() => {
            if (date === dptkByDate) return;
            dptkByDate = date;
            dptkFilterPanel();
        });
        b.dataset.group = date ? 'date' : 'experiment';
        b.setAttribute('aria-pressed',String(dptkByDate === date));
        b.append(bilingual(zh,en));
        by.append(b);
    }
    const panel = dom('details'), summary = dom('summary'), grid = dom('div',null,'dptk-fields');
    panel.open = open;
    summary.append(bilingual('本地图卡检索','Local figure search'));
    if (dptkFilters.size) summary.append(' (' + dptkFilters.size + ')');
    panel.append(summary,grid);
    for (const [key,caption] of Object.entries(dptkFields)) {
        const values = new Set(dptkModel.figures.map(f => dptkFilterValue(f,key)));
        if (values.size < 2 && !dptkFilters.has(key)) continue;
        if (dptkFilters.has(key)) values.add(dptkFilters.get(key));
        const label = dom('label'), select = dom('select');
        select.name = key;
        select.add(new Option(dptkFilterLabel('全部','All'),''));
        const ordered = [...values].sort((a,b) => a.localeCompare(b,undefined,{numeric:true}));
        if (key === 'date') ordered.reverse();
        for (const value of ordered) {
            const section = key === 'section' && value &&
                dptkModel.sections?.find(s => s.anchor === value);
            const title = section?.title || value;
            const zh = key === 'section' && Object.hasOwn(dptkModel.zh || {},title) ? dptkModel.zh[title] : title;
            select.add(new Option(value ? dptkFilterLabel(zh,title) : dptkFilterLabel('未注明','Unspecified'),value));
        }
        // Index zero means "all". An empty field is independently selectable.
        select.selectedIndex = dptkFilters.has(key) ? ordered.indexOf(dptkFilters.get(key)) + 1 : 0;
        select.onchange = () => {
            if (select.selectedIndex) dptkFilters.set(key,select.value);
            else dptkFilters.delete(key);
            dptkFilterPanel();
        };
        label.append(bilingual(...caption),select);
        grid.append(label);
    }
    const reset = button('',() => { dptkFilters.clear(); dptkFilterPanel(); },'dptk-clear');
    reset.append(bilingual('清除筛选','Clear filters'));
    reset.hidden = !dptkFilters.size;
    panel.hidden = !total;
    const status = dom('span',null,'dptk-count');
    status.setAttribute('role','status');
    status.append(!count && total ? bilingual('没有符合条件的图','No matching plots') :
        bilingual(count+' / '+total+' 张图',count+' / '+total+' plots'));

    const results = dom('div',null,'dptk-results');
    panel.append(by,status,reset,results);
    dptkFilterBox.replaceChildren(panel);
    function populate() {
        if (!panel.open || results.childElementCount) return;
        if (dptkByDate) rows.sort((a,b) => dptkFilterValue(b,'date').localeCompare(
            dptkFilterValue(a,'date'),undefined,{numeric:true}));
        let day;
        for (const f of rows) {
            const date = dptkFilterValue(f,'date');
            if (dptkByDate && date !== day) {
                day = date;
                results.append(dom('strong',day || dptkFilterLabel('日期未知','Unknown date')));
            }
            const title = [dptkByDate ? '' : date,f.point,f.title || f.id].filter(Boolean).join(' · ');
            results.append(button(title,() => {
                const item = device.sections.flatMap(s => s.items).find(i =>
                    i.figureId === f.id && i.versionIndex + 1 === i.versionCount);
                if (!item) return;
                const choices = dptkViews([item]);
                zoomPhoto(choices[0].id,choices,null,choices[0]);
            }));
        }
    }
    panel.ontoggle = populate;
    populate();
}
new MutationObserver(dptkFilterPanel).observe(document.documentElement,
    {attributes:true,attributeFilter:['lang']});
