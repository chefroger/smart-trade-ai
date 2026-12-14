// ═════════════════════ CUSTOMERS VIEW ═════════════════════
// s2 客户列表：筛选/星标/分页状态
let _custTier = '';
let _custStage = '';
let _custStarred = false;
let _custOverdueOnly = false;
let _custPage = 1;
const _CUST_PAGE_SIZE = 10;

async function renderCustomersViewInto(container) {
    // 每次进入客户列表重置筛选/分页状态
    _custTier = ''; _custStage = ''; _custStarred = false; _custOverdueOnly = false; _custPage = 1;
    const coName = currentCompanyId ? (companies.find(c => c.id === currentCompanyId)?.name || '') : '';
    container.innerHTML = `
        <div class="cust-page">
            <div class="cust-head">
                <h2 class="cust-title">${currentLang === 'en' ? 'Customers' : '客户列表'}<span class="cust-idx">ASSET INDEX</span>${coName ? '<span class="cust-co">'+esc(coName)+'</span>' : ''}</h2>
                <div id="cust-summary-bar" class="cust-summary"></div>
                <div class="cust-head-actions">
                    <button class="btn" id="cust-import-btn">${typeof iconHtml==='function'?iconHtml('download',15):''} ${currentLang==='en'?'Import CSV':'导入 CSV'}</button>
                    <input type="file" id="cust-bulk-file" accept=".csv" style="display:none;" data-onchange="bulkImportCustomers">
                    <button class="btn primary" data-act="showCustomerEditModal">＋ ${currentLang==='en'?'New customer':'新建客户'}</button>
                </div>
            </div>
            <div class="cust-filters">
                <input class="cust-search" id="cust-search" aria-label="搜索客户" placeholder="${t('customer.search')}" data-oninput="filterCustomers">
                <div class="cust-seg" id="cust-tier-seg" role="group" aria-label="分级">
                    <span class="seg-lbl">分级</span>
                    <button type="button" data-tier="" class="on">全部</button>
                    <button type="button" data-tier="A">A</button>
                    <button type="button" data-tier="B">B</button>
                    <button type="button" data-tier="C">C</button>
                    <button type="button" data-tier="none">${t('cust.field.tier_none')}</button>
                </div>
                <span class="flt-lbl">${currentLang==='en'?'Country':'国家'}</span>
                <select id="cust-country-filter" aria-label="国家" data-onchange="filterCustomers">
                    <option value="">${currentLang==='en'?'All Countries':'全部国家'}</option>
                </select>
                <span class="flt-lbl">${currentLang==='en'?'Buyer type':'买家类型'}</span>
                <select id="cust-buyer-filter" aria-label="买家类型" data-onchange="filterCustomers">
                    <option value="">${currentLang==='en'?'All Buyer Types':'全部类型'}</option>
                </select>
                <div class="cust-seg" id="cust-stage-seg" role="group" aria-label="商机阶段"></div>
                <button type="button" class="cust-star-toggle" id="cust-starred-toggle" data-act="toggleStarredFilter">${btnIcon('star')} ${currentLang==='en'?'Starred only':'只看星标'}</button>
                <button type="button" class="cust-star-toggle" id="cust-overdue-toggle" data-act="toggleOverdueFilter">${btnIcon('triangle-exclamation-point')} ${currentLang==='en'?'Overdue only':'只看逾期'}</button>
                <span class="flt-lbl">${currentLang==='en'?'Sort':'排序'}</span>
                <select id="cust-sort" aria-label="排序" data-onchange="filterCustomers">
                    <option value="follow_up">${currentLang==='en'?'Follow-up first':'待跟进优先'}</option>
                    <option value="name">${currentLang==='en'?'By name':'按名称排序'}</option>
                    <option value="updated_at">${currentLang==='en'?'Recently updated':'按最近跟进'}</option>
                </select>
            </div>
            <div class="cust-table-wrap">
                <table class="cust-table" id="customers-table">
                    <colgroup>
                        <col style="width:38px"><col style="width:230px"><col style="width:52px">
                        <col style="width:84px"><col style="width:92px"><col style="width:120px">
                        <col style="width:170px"><col style="width:66px"><col style="width:112px">
                        <col style="width:96px"><col><col style="width:62px">
                    </colgroup>
                    <thead><tr>
                        <th class="c-star"></th>
                        <th>客户 <span class="th-lbl">/ CUSTOMER</span></th>
                        <th class="c-tier">分级</th>
                        <th class="c-country">国家</th>
                        <th class="c-buyer">买家类型</th>
                        <th class="c-stage">商机阶段</th>
                        <th class="c-tags">标签</th>
                        <th class="c-num">订单数</th>
                        <th class="c-amt">订单总额</th>
                        <th class="c-date">最近联系</th>
                        <th class="c-follow">下次跟进</th>
                        <th class="c-act">${currentLang === 'en' ? 'Action' : '操作'}</th>
                    </tr></thead>
                    <tbody id="customers-tbody"></tbody>
                </table>
                <div id="customers-loading" class="loading-row hidden"><div class="spinner"></div>加载中...</div>
                <div id="customers-empty" class="empty-state hidden"><div class="empty-icon">👤</div><h2>暂无客户</h2><p>点击「新建客户」逐个添加，或用「导入 CSV」批量导入</p></div>
            </div>
            <div class="cust-foot" id="cust-foot"></div>
        </div>`;
    // 导入 CSV：选择文件直接上传
    const importBtn = $('cust-import-btn');
    if (importBtn) importBtn.addEventListener('click', function () { $('cust-bulk-file')?.click(); });
    // 分级 / 商机阶段 分段筛选（事件委托）
    const tierSeg = $('cust-tier-seg');
    if (tierSeg) tierSeg.addEventListener('click', function (e) {
        const b = e.target.closest('button[data-tier]');
        if (!b) return;
        _custTier = b.getAttribute('data-tier');
        Array.from(tierSeg.querySelectorAll('button')).forEach(function (x) { x.classList.toggle('on', x === b); });
        filterCustomers();
    });
    const stageSeg = $('cust-stage-seg');
    if (stageSeg) stageSeg.addEventListener('click', function (e) {
        const b = e.target.closest('button[data-stage]');
        if (!b) return;
        _custStage = b.getAttribute('data-stage');
        Array.from(stageSeg.querySelectorAll('button')).forEach(function (x) { x.classList.toggle('on', x === b); });
        filterCustomers();
    });
    await loadCustomersData();
}

let allCustomers = [];
let _customerSummary = null;
async function loadCustomersData() {
    if (!currentCompanyId) return;
    $('customers-loading').classList.remove('hidden');
    // 列表与顶栏汇总并行；汇总失败不阻断列表
    const [list, summary] = await Promise.all([
        api('GET', '/api/trade/customers'),
        api('GET', '/api/trade/customers/summary'),
    ]);
    allCustomers = list || [];
    _customerSummary = summary || null;
    _renderCustomerSummaryBar();
    // 侧栏「客户管理」逾期角标：随 summary 立即刷新（不等 30s 轮询）
    if (typeof _updateDailyBriefBadge === 'function') {
        _updateDailyBriefBadge(_customerSummary && _customerSummary.overdue);
    }
    // 直接复用列表聚合返回的 libraries，消除逐客户 N+1 串行请求
    for (const c of allCustomers) {
        if (Array.isArray(c.libraries)) {
            c._libraries = c.libraries;
        }
    }
    $('customers-loading').classList.add('hidden');
    _refreshCustomerFilterOptions();
    filterCustomers();
}

function _renderCustomerSummaryBar() {
    const el = $('cust-summary-bar');
    if (!el) return;
    const s = _customerSummary || {};
    const byCur = s.order_totals_by_currency || {};
    const curKeys = Object.keys(byCur);
    // 多币种不折算：主显示金额最大的币种，其余用「+N 种」
    let amtText = '—';
    if (curKeys.length) {
        curKeys.sort(function (a, b) { return (byCur[b] || 0) - (byCur[a] || 0); });
        const main = curKeys[0];
        const n = Number(byCur[main] || 0);
        const compact = n >= 1000
            ? (main + ' ' + (n / 1000).toFixed(n >= 10000 ? 0 : 1) + 'K')
            : (main + ' ' + n.toLocaleString('en-US'));
        amtText = compact + (curKeys.length > 1
            ? (' ' + t('cust.summary.plus_currencies', { n: curKeys.length - 1 }))
            : '');
    }
    // 币种来自订单表（用户/AI 可写），必须转义后再进 innerHTML
    const amtSafe = esc(amtText);
    el.innerHTML =
        '<span><b>' + t('cust.summary.total', { n: s.total || 0 }) + '</b></span>' +
        '<span>' + t('cust.summary.follow_up', { n: s.follow_up_pending || 0 }) + '</span>' +
        '<span>' + t('cust.summary.overdue', { n: s.overdue || 0 }) + '</span>' +
        '<span>' + t('cust.summary.orders', { amt: amtSafe }) + '</span>';
}

function _parseExtra1(c) { try { return JSON.parse(c.extra1||'{}'); } catch(e) { return {}; } }
function _parseExtra2(c) { try { return JSON.parse(c.extra2||'{}'); } catch(e) { return {}; } }
function _parseExtra3(c) { try { return JSON.parse(c.extra3||'{}'); } catch(e) { return {}; } }

// #region wall-followup-note
// 客户级跟进备注：只挂在主联系人卡片，单独一行并标明「客户级」，不混入人物 note
// （2026-11-18 口径 C：人物 note 保持空，客户级字段单独展示）
function _primaryFollowUpNoteHtml(note, isPrimary) {
    const text = String(note || '').trim();
    if (!isPrimary || !text) return '';
    return '<p class="muted wall-followup-note" title="' + esc(t('cust.followup_note_hint')) + '">' +
        '<span class="tagchip dim">' + esc(t('cust.followup_note')) + '</span> ' + esc(text) + '</p>';
}
// #endregion wall-followup-note

/** 下次跟进日：读 CRM 实列 next_follow_up_date（YYYY-MM-DD）。 */
function _customerFollowUpDate(c) {
    const d = String(c.next_follow_up_date || '').trim();
    return /^\d{4}-\d{2}-\d{2}/.test(d) ? d.slice(0, 10) : '';
}

/** 今天本地日期 YYYY-MM-DD。 */
function _todayYmd() {
    const n = new Date();
    const m = n.getMonth() + 1, d = n.getDate();
    return n.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (d < 10 ? '0' : '') + d;
}

function _isFollowUpOverdue(c) {
    const d = _customerFollowUpDate(c);
    return !!(d && d < _todayYmd());
}

/** 逾期天数（今天 − 跟进日，按本地日期；未逾期返回 0）。 */
function _followUpOverdueDays(c) {
    const d = _customerFollowUpDate(c);
    if (!d) return 0;
    const today = _todayYmd();
    if (d >= today) return 0;
    const a = new Date(d + 'T00:00:00');
    const b = new Date(today + 'T00:00:00');
    return Math.max(0, Math.round((b - a) / 86400000));
}

function _customerStage(c) {
    return String(c.stage || '询盘').trim();
}

function _customerStageAuto(c) {
    // stage_auto true / 缺省 = 自动推导；false = 手动 override
    return c && c.stage_auto !== false;
}

const _CRM_STAGES = ['询盘', '报价', '样品', '订单'];

// #region wall-inquiries
/** 列表 pill：有效阶段高亮；手动锁定时当前 pill 加「手」角标。 */
function _stagePillsHtml(stage, stageAuto, overdue) {
    return _CRM_STAGES.map(function (s) {
        const on = stage === s;
        let html = '<span class="pill' + (on ? ' on' : '') + (overdue && on ? ' hot' : '') +
            '" style="position:relative">' + esc(s);
        if (on && !stageAuto) {
            html += '<span class="stage-manual-badge" title="' + esc(t('inquiry.manual_title')) +
                '">' + esc(t('inquiry.manual_badge')) + '</span>';
        }
        return html + '</span>';
    }).join('');
}

/** 墙内询盘区 HTML（人物之下、订单之上）。 */
function renderWallInquiriesSection(inquiries, delayFn) {
    const list = Array.isArray(inquiries) ? inquiries : [];
    let html = '<div class="wsec"><div class="wsec-head"><h4>' + t('inquiry.section') +
        '</h4><span class="cnt">INQUIRIES // ' + list.length +
        '</span><span class="ddline" aria-hidden="true"></span></div>';
    html += '<div class="wgrid" id="wall-inq-list">';
    if (!list.length) {
        html += '<div class="wall-empty"' + delayFn() + '>' + t('inquiry.empty') + '</div>';
    } else {
        list.forEach(function (inq) {
            const st = String(inq.stage || '询盘');
            const stageOpts = _CRM_STAGES.map(function (s) {
                return '<option value="' + esc(s) + '"' + (st === s ? ' selected' : '') +
                    '>' + esc(s) + '</option>';
            }).join('');
            html += '<article class="wcard"' + delayFn() + ' data-inquiry-id="' +
                esc(String(inq.id)) + '">' +
                '<div class="wc-top"><span class="wc-name">' + esc(inq.title || '') +
                '</span><span class="pill on">' + esc(st) + '</span></div>' +
                '<div style="margin-top:8px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;">' +
                '<select class="wall-inq-stage" data-id="' + esc(String(inq.id)) + '">' +
                stageOpts + '</select>' +
                '<button type="button" class="btn-xs wall-inq-del" data-id="' +
                esc(String(inq.id)) + '">' + t('inquiry.delete') + '</button>' +
                '</div></article>';
        });
    }
    html += '</div>';
    html += '<div style="margin-top:8px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;">' +
        '<input type="text" id="wall-inq-title" placeholder="' + esc(t('inquiry.title_ph')) +
        '" style="flex:1;min-width:120px;font-size:12px;padding:4px 8px;" />' +
        '<select id="wall-inq-stage-new">' +
        _CRM_STAGES.map(function (s) {
            return '<option value="' + esc(s) + '"' + (s === '询盘' ? ' selected' : '') +
                '>' + esc(s) + '</option>';
        }).join('') +
        '</select>' +
        '<button type="button" class="btn-xs" id="wall-inq-create">' + t('inquiry.create') +
        '</button></div></div>';
    return html;
}
// #endregion wall-inquiries

/** 填充国家 / 买家类型筛选项（来自现有客户 extra）。 */
function _refreshCustomerFilterOptions() {
    const countries = new Set();
    const buyers = new Set();
    allCustomers.forEach(function (c) {
        const e1 = _parseExtra1(c);
        if (e1.country) countries.add(e1.country);
        if (e1.buyer_type) buyers.add(e1.buyer_type);
    });
    const cSel = $('cust-country-filter');
    const bSel = $('cust-buyer-filter');
    if (cSel) {
        const cur = cSel.value;
        cSel.innerHTML = '<option value="">' + (currentLang === 'en' ? 'All Countries' : '全部国家') + '</option>' +
            [...countries].sort().map(function (v) {
                return '<option value="' + esc(v) + '"' + (cur === v ? ' selected' : '') + '>' + esc(v) + '</option>';
            }).join('');
    }
    if (bSel) {
        const cur = bSel.value;
        bSel.innerHTML = '<option value="">' + (currentLang === 'en' ? 'All Buyer Types' : '全部买家类型') + '</option>' +
            [...buyers].sort().map(function (v) {
                return '<option value="' + esc(v) + '"' + (cur === v ? ' selected' : '') + '>' + esc(v) + '</option>';
            }).join('');
    }
}

function _custStageIndex(stage) {
    const i = ['询盘', '报价', '样品', '订单'].indexOf(stage);
    return i < 0 ? 0 : i + 1;
}
function _custFmtMoney(n) { return Number(n || 0).toLocaleString('en-US'); }
function _custShortDate(v) {
    const s = String(v || '');
    if (!s) return '—';
    return s.length >= 10 ? s.slice(5, 10).replace('-', '.') : s;
}

let _custFiltered = [];

function renderCustomersTable(data) {
    const tbody = $('customers-tbody');
    const empty = $('customers-empty');
    if (!tbody || !empty) return;
    _custFiltered = data;
    if (!data.length) {
        tbody.innerHTML = '';
        empty.classList.remove('hidden');
        _custRenderFoot(0, 0, 0, 1, $('cust-sort')?.value || 'follow_up');
        return;
    }
    empty.classList.add('hidden');

    const sortBy = ($('cust-sort')?.value) || 'follow_up';
    const today = _todayYmd();
    const sorted = [...data].sort((a, b) => {
        if (sortBy === 'updated_at') return (b.updated_at || '').localeCompare(a.updated_at || '');
        if (sortBy === 'follow_up') {
            const da = _customerFollowUpDate(a) || '9999-99-99';
            const db = _customerFollowUpDate(b) || '9999-99-99';
            const oa = da < today ? 0 : 1;
            const ob = db < today ? 0 : 1;
            if (oa !== ob) return oa - ob;
            if (da !== db) return da.localeCompare(db);
        }
        return (a.name || '').localeCompare(b.name || '');
    });

    const total = sorted.length;
    const pages = Math.max(1, Math.ceil(total / _CUST_PAGE_SIZE));
    if (_custPage > pages) _custPage = pages;
    if (_custPage < 1) _custPage = 1;
    const start = (_custPage - 1) * _CUST_PAGE_SIZE;
    const pageRows = sorted.slice(start, start + _CUST_PAGE_SIZE);

    tbody.innerHTML = pageRows.map((c) => {
        const ex1 = _parseExtra1(c);
        const ex2 = _parseExtra2(c);
        const tier = (ex1['tier'] || '').trim();
        const country = ex1['country'] || '';
        const buyer = ex1['buyer_type'] || '';
        const tags = (_parseExtra3(c).tags || []);
        const stage = _customerStage(c);
        const si = _custStageIndex(stage);
        const starred = Number(c.is_starred) === 1;
        const contact = c.contact || '';
        const title = ex2['title'] || '';
        const follow = _customerFollowUpDate(c);
        const overdue = !!(follow && follow < today);
        const od = overdue ? _followUpOverdueDays(c) : 0;
        const oc = Number(c.order_count || 0);
        const byCur = c.order_totals_by_currency || {};
        let amt = '—';
        if (c.order_total_amount != null && c.order_total_currency) {
            amt = esc(c.order_total_currency + ' ' + _custFmtMoney(c.order_total_amount));
        } else if (Object.keys(byCur).length > 1) {
            amt = currentLang === 'en' ? 'Multi' : '多币种';
        }
        let followHtml = '<span class="muted">—</span>';
        if (overdue) followHtml = '<span class="od">⚠ ' + (currentLang === 'en' ? 'Overdue ' : '逾期 ') + od + (currentLang === 'en' ? 'd' : ' 天') + '</span>';
        else if (follow) followHtml = '<span>' + esc(follow === today ? (currentLang === 'en' ? 'Today' : '今天') : _custShortDate(follow)) + '</span>';
        const processBtn = overdue
            ? (' <button type="button" class="cust-process" data-act="openFollowUpModal" data-stop="1" data-arg="' + c.id + '">' +
                (currentLang === 'en' ? 'Resolve' : '处理') + '</button>')
            : '';
        let dots = '';
        for (let i = 1; i <= 4; i++) dots += '<i class="' + (i <= si ? 'on' : '') + '"></i>';
        const tagHtml = tags.length
            ? tags.slice(0, 3).map(function (tg) { return '<span class="rtag">' + esc(tg) + '</span>'; }).join('')
            : '<span class="muted">—</span>';
        return '<tr class="cust-row' + (overdue ? ' overdue' : '') + '" data-act="openCustomerWall" data-arg="' + c.id + '">' +
            '<td class="c-star" data-stop="1"><button type="button" class="star-btn' + (starred ? ' on' : '') + '" data-act="toggleCustomerStar" data-event="1" data-arg="' + c.id + '" aria-label="星标">★</button></td>' +
            '<td class="c-customer"><div class="rname">' + esc(c.name) + '</div>' +
            '<div class="rsub">' + esc([contact, title].filter(Boolean).join(' · ') || '—') + '</div></td>' +
            '<td class="c-tier">' + (tier
                ? '<span class="tchip tier-' + esc(String(tier).toLowerCase()) + '">' + esc(tier) + '</span>'
                : '<span class="tchip none">' + (currentLang === 'en' ? 'n/a' : '未分级') + '</span>') + '</td>' +
            '<td>' + esc(country || '—') + '</td>' +
            '<td>' + esc(buyer || '—') + '</td>' +
            '<td class="c-stage"><span class="stage-dots">' + dots + '</span><span class="stage-tx">' + esc(stage) + '</span></td>' +
            '<td class="c-tags">' + tagHtml + '</td>' +
            '<td class="c-num">' + oc + '</td>' +
            '<td class="c-amt">' + amt + '</td>' +
            '<td class="c-date">' + esc(_custShortDate(c.last_contact_at)) + '</td>' +
            '<td class="c-follow">' + followHtml + processBtn + '</td>' +
            '<td class="c-act" data-stop="1"><button type="button" class="sp-lnk danger" data-act="openDeleteCustomerModal" data-stop="1" data-arg="' + c.id + '">' +
            (currentLang === 'en' ? 'Delete' : '删除') + '</button></td>' +
            '</tr>';
    }).join('');

    _custRenderFoot(start + 1, Math.min(start + _CUST_PAGE_SIZE, total), total, pages, sortBy);
    _custRenderStageSeg();
}

function _custRenderFoot(start, end, total, pages, sortBy) {
    const f = $('cust-foot');
    if (!f) return;
    if (!total) { f.innerHTML = '<span class="foot-range">' + (currentLang === 'en' ? 'No customers' : '暂无客户') + '</span>'; return; }
    const noteMap = {
        follow_up: currentLang === 'en' ? 'Follow-up first · overdue → today → next date' : '按「待跟进优先」· 逾期 → 今天 → 下次跟进日期',
        name: currentLang === 'en' ? 'Sorted by name' : '按名称排序',
        updated_at: currentLang === 'en' ? 'Recently updated' : '按最近跟进',
    };
    let pager = '';
    for (let p = 1; p <= pages; p++) {
        pager += '<button type="button" class="pg' + (p === _custPage ? ' on' : '') + '" data-act="_custGoPage" data-arg="' + p + '">' + p + '</button>';
    }
    f.innerHTML = '<span class="foot-range">' + (currentLang === 'en' ? ('Showing ' + start + '–' + end + ' / ' + total) : ('显示 ' + start + '–' + end + ' / ' + total)) + '</span>' +
        '<span class="foot-note">' + esc(noteMap[sortBy] || '') + '</span>' +
        '<span class="foot-pager">' + (pages > 1 ? pager : '') + '</span>';
}

function _custRenderStageSeg() {
    const seg = $('cust-stage-seg');
    if (!seg) return;
    const counts = { '': 0, '询盘': 0, '报价': 0, '样品': 0, '订单': 0 };
    allCustomers.forEach(function (c) {
        const st = _customerStage(c);
        counts['']++;
        if (counts[st] != null) counts[st]++;
    });
    const order = ['', '询盘', '报价', '样品', '订单'];
    const labels = { '': (currentLang === 'en' ? 'All' : '全部'), '询盘': '询盘', '报价': '报价', '样品': '样品', '订单': '订单' };
    seg.innerHTML = '<span class="seg-lbl">' + (currentLang === 'en' ? 'Stage' : '商机阶段') + '</span>' +
        order.map(function (k) {
            return '<button type="button" data-stage="' + esc(k) + '"' + (_custStage === k ? ' class="on"' : '') + '>' +
                esc(labels[k]) + ' <b>' + counts[k] + '</b></button>';
        }).join('');
}

function _custGoPage(p) { _custPage = p; renderCustomersTable(_custFiltered); }

function toggleStarredFilter() {
    _custStarred = !_custStarred;
    const b = $('cust-starred-toggle');
    if (b) { b.classList.toggle('on', _custStarred); b.innerHTML = btnIcon('star') + ' ' + (currentLang === 'en' ? 'Starred only' : '只看星标'); }
    filterCustomers();
}

function toggleOverdueFilter() {
    _custOverdueOnly = !_custOverdueOnly;
    const b = $('cust-overdue-toggle');
    if (b) {
        b.classList.toggle('on', _custOverdueOnly);
        b.innerHTML = btnIcon('triangle-exclamation-point') + ' ' + (currentLang === 'en' ? 'Overdue only' : '只看逾期');
    }
    filterCustomers();
}

function openFollowUpModal(cid) {
    /** 逾期跟进处理：设置下次跟进日或标记不再跟进，提交后该客户退出逾期。 */
    const c = allCustomers.find(function (x) { return x.id === cid; });
    if (!c) return;
    const follow = _customerFollowUpDate(c) || '—';
    const od = _followUpOverdueDays(c);
    document.querySelectorAll('#followup-modal').forEach(function (el) { el.remove(); });
    const bd = document.createElement('div');
    bd.className = 'modal-backdrop';
    bd.id = 'followup-modal';
    const today = _todayYmd();
    bd.innerHTML =
        '<div class="modal" style="width:520px;max-width:94vw;">' +
        '<h3 style="margin:0 0 6px;">' + (currentLang === 'en' ? 'Resolve follow-up' : '跟进处理') + '</h3>' +
        '<p class="muted" style="font-size:12.5px;margin:0 0 14px;">' + esc(c.name) +
        ' · ' + (currentLang === 'en' ? 'was due ' : '原跟进日 ') + esc(follow) +
        ' · ' + (currentLang === 'en' ? 'overdue ' : '逾期 ') + od + (currentLang === 'en' ? 'd' : ' 天') + '</p>' +
        '<label style="display:flex;align-items:center;gap:8px;font-size:13px;margin-bottom:10px;">' +
        '<input type="checkbox" id="fu-no-more"> ' + (currentLang === 'en' ? 'No more follow-up (clear date)' : '不再跟进（清空下次跟进日）') + '</label>' +
        '<div class="form-group"><label for="fu-date">' + (currentLang === 'en' ? 'Next follow-up date' : '下次跟进日') + '</label>' +
        '<input type="date" id="fu-date" value="' + esc(today) + '"></div>' +
        '<div class="form-group"><label for="fu-note">' + (currentLang === 'en' ? 'Note (optional)' : '本次跟进备注（可选）') + '</label>' +
        '<textarea id="fu-note" rows="3" style="width:100%;box-sizing:border-box;"></textarea></div>' +
        '<p class="muted" style="font-size:11.5px;margin:0 0 14px;">' +
        (currentLang === 'en' ? 'This customer then leaves the overdue list; a timeline event is recorded.' : '处理后该客户不再计入逾期；处理记录会出现在客户详情时间线。') + '</p>' +
        '<div style="display:flex;gap:8px;justify-content:flex-end;">' +
        '<button type="button" id="fu-cancel">' + (currentLang === 'en' ? 'Cancel' : '取消') + '</button>' +
        '<button type="button" class="primary" id="fu-submit">' + (currentLang === 'en' ? 'Save & resolve' : '保存并解决逾期') + '</button>' +
        '</div></div>';
    document.body.appendChild(bd);
    bd.addEventListener('click', function (e) { if (e.target === bd) bd.remove(); });
    function onEsc(e) { if (e.key === 'Escape') { bd.remove(); document.removeEventListener('keydown', onEsc); } }
    document.addEventListener('keydown', onEsc);
    const noMore = document.getElementById('fu-no-more');
    const dateEl = document.getElementById('fu-date');
    noMore.addEventListener('change', function () { dateEl.disabled = noMore.checked; });
    document.getElementById('fu-cancel').addEventListener('click', function () { bd.remove(); });
    document.getElementById('fu-submit').addEventListener('click', async function () {
        const resolved = noMore.checked;
        const nd = dateEl.value;
        const note = (document.getElementById('fu-note').value || '').trim();
        if (!resolved && !nd) { toast(currentLang === 'en' ? 'Pick a date or mark no follow-up' : '请选择下次跟进日，或勾选不再跟进'); return; }
        const btn = this;
        btn.disabled = true;
        btn.textContent = currentLang === 'en' ? 'Saving…' : '保存中…';
        const r = await api('POST', '/api/trade/customers/' + cid + '/follow-up', {
            next_follow_up_date: resolved ? null : nd,
            resolved: resolved,
            note: note,
        });
        if (!r) { btn.disabled = false; btn.textContent = currentLang === 'en' ? 'Save & resolve' : '保存并解决逾期'; return; }
        bd.remove();
        toast(currentLang === 'en' ? 'Resolved; overdue badge updated' : '已处理，逾期角标已更新');
        await loadCustomersData();
    });
}

async function toggleWallStar(ev, cid) {
    /** s3/s4 头顶星标：切换后按当前所在页重新渲染。 */
    if (ev) ev.stopPropagation();
    const c = allCustomers.find(function (x) { return x.id === cid; });
    if (!c) return;
    const next = Number(c.is_starred) === 1 ? 0 : 1;
    const r = await api('PUT', '/api/trade/customers/' + cid, { is_starred: next });
    if (!r) return;
    c.is_starred = next;
    const wall = document.getElementById('customer-wall');
    if (document.body.classList.contains('profile-open')) openCustomerProfile(cid);
    else if (wall && wall.classList.contains('open')) openCustomerWall(cid);
    else renderCustomersTable(_custFiltered);
}

async function toggleCustomerStar(ev, cid) {
    if (ev) ev.stopPropagation();
    const c = allCustomers.find(function (x) { return x.id === cid; });
    if (!c) return;
    const next = Number(c.is_starred) === 1 ? 0 : 1;
    const r = await api('PUT', '/api/trade/customers/' + cid, { is_starred: next });
    if (!r) return;
    c.is_starred = next;
    renderCustomersTable(_custFiltered);
}

function filterCustomers() {
    const search = ($('cust-search')?.value || '').toLowerCase();
    const country = $('cust-country-filter')?.value || '';
    const buyer = $('cust-buyer-filter')?.value || '';
    let filtered = allCustomers;
    if (search) {
        filtered = filtered.filter(c => {
            const e1 = _parseExtra1(c); const e2 = _parseExtra2(c);
            const tags = (_parseExtra3(c).tags || []).join(' ');
            const extras = (c.extra_contacts || []).map(function (x) {
                return [x.name, x.email].join(' ');
            }).join(' ');
            const blob = [c.name, c.contact, e1.country, e1.city, e1.buyer_type, e2.email, e2.title, c.note, tags, extras]
                .join(' ').toLowerCase();
            return blob.includes(search);
        });
    }
    if (_custTier) {
        filtered = filtered.filter(c => {
            const tt = _parseExtra1(c)['tier'] || c.tier || '';
            if (_custTier === 'none') return !tt;
            return tt === _custTier;
        });
    }
    if (country) filtered = filtered.filter(c => (_parseExtra1(c).country || '') === country);
    if (buyer) filtered = filtered.filter(c => (_parseExtra1(c).buyer_type || '') === buyer);
    if (_custStage) filtered = filtered.filter(c => _customerStage(c) === _custStage);
    if (_custStarred) filtered = filtered.filter(c => Number(c.is_starred) === 1);
    if (_custOverdueOnly) {
        const tday = _todayYmd();
        filtered = filtered.filter(c => {
            const f = _customerFollowUpDate(c);
            return f && f < tday;
        });
    }
    _custPage = 1;
    renderCustomersTable(filtered);
}

// ── 客户卡片墙（S-01）────────────────────────────────────────
let _wallEscBound = false;

function _wallAnimateCount(el, target, currency) {
    if (!el) return;
    if (target == null || isNaN(target)) { el.textContent = '—'; return; }
    const prefix = (currency || 'USD') + ' ';
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        el.textContent = prefix + Number(target).toLocaleString('en-US');
        return;
    }
    let start = null;
    const dur = 750;
    const goal = Number(target);
    function step(ts) {
        if (!start) start = ts;
        const p = Math.min((ts - start) / dur, 1);
        const v = Math.round(goal * (1 - Math.pow(1 - p, 3)));
        el.textContent = prefix + v.toLocaleString('en-US');
        if (p < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
}

function _orderProgress(status) {
    // 「已取消」不在 4 档进度里，返回 -1 让调用方画取消态
    const s = status || '';
    if (s === '已取消') return -1;
    if (s === '已完成') return 100;
    if (s === '已出货') return 75;
    if (s === '已下单') return 50;
    if (s === '报价中') return 25;
    return 15;
}

function closeCustomerWall() {
    const wall = $('customer-wall');
    if (!wall) return;
    wall.classList.remove('open');
    wall.setAttribute('inert', '');
    wall.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('wall-open');
    // 页内视图返回：恢复打开前的顶栏标题（不依赖当前视图是哪一个）
    const tt = document.getElementById('app-top-title');
    const tl = document.getElementById('app-top-lbl');
    if (tt && tl) {
        if (wall._prevTop) {
            tt.textContent = wall._prevTop.t;
            tl.textContent = wall._prevTop.l;
            wall._prevTop = null;
        } else if (typeof currentView !== 'undefined' && currentView === 'customers') {
            tt.textContent = currentLang === 'en' ? 'Customers' : '客户管理';
            tl.textContent = '/ CUSTOMERS';
        }
    }
}

function backFromCustomerWall() {
    /** 客户墙的「返回」：关闭覆盖层，并确保落回客户列表。

    客户墙是固定定位的覆盖层，主内容区可能停在别的视图上 ——
    例如「验厂计划 → 返回客户详情」只是打开墙，主内容区仍是验厂页。
    此时只关覆盖层会露出底下的验厂页（2026-11-20 用户反馈）。
    注意不能把这段放进 closeCustomerWall：navToView 开头也会调它，
    那样会递归导航；wall-edit / 跳邮箱等调用点也不该被带走。
    */
    closeCustomerWall();
    // 当前不在客户列表时切回列表，否则关闭后露出的是原视图
    if (typeof currentView !== 'undefined' && currentView !== 'customers') {
        navToView('customers');
    }
}

async function openCustomerWall(cid) {
    const wall = $('customer-wall');
    if (!wall) return;
    closeCustomerDetail();

    // 卡片墙：overview + 邮件 + 邮箱 + 时间线 + 画像（并行；画像失败不阻断）
    const [ov, mailRes, mailboxRes, timelineRes, factsRes, giftsRes, inqRes] = await Promise.all([
        api('GET', `/api/trade/customers/${cid}/overview`),
        api('GET', `/api/trade/customers/${cid}/emails`),
        api('GET', '/api/trade/mailboxes'),
        api('GET', `/api/trade/customers/${cid}/timeline?days=60`),
        api('GET', `/api/trade/customers/${cid}/facts`),
        api('GET', `/api/trade/customers/${cid}/gifts`),
        api('GET', `/api/trade/customers/${cid}/inquiries`),
    ]);
    if (!ov || !ov.customer) {
        toast(currentLang === 'en' ? 'Failed to load customer wall' : '加载客户详情失败');
        return;
    }
    const mailRecords = Array.isArray(mailRes)
        ? mailRes
        : ((mailRes && mailRes.emails) ? mailRes.emails : []);
    const mailboxes = Array.isArray(mailboxRes) ? mailboxRes : [];
    const mailboxBound = mailboxes.length > 0;
    const timelineApi = Array.isArray(timelineRes) ? timelineRes : null;
    const c = ov.customer;
    // 同步本地列表缓存（阶段/跟进日实列）
    const cached = allCustomers.find(function (x) { return x.id === cid; });
    if (cached) Object.assign(cached, c);
    editingCustomerData = c;

    const e1 = _parseExtra1(c);
    const e2 = _parseExtra2(c);
    const stage = _customerStage(c);
    const follow = _customerFollowUpDate(c);
    const overdue = _isFollowUpOverdue(c);
    const people = ov.people || [];
    const orders = ov.orders || [];
    const fileEmails = ov.emails || [];
    const emailDetails = ov.email_details || [];
    const keyChats = ov.key_talks || [];
    // 优先用独立 timeline 接口；失败时回退 overview 内联（旧形状 text）
    const timeline = timelineApi || ov.timeline || [];
    const stats = ov.stats || {};
    // 无 is_important 时后端用最近 5 条兜底——标题/统计不能仍写「重要对话」
    const talksAreImportant = keyChats.length > 0 && !keyChats.some(function (c) {
        return c.is_important_fallback;
    }) && keyChats.some(function (c) { return c.is_important; });
    const talksTitle = talksAreImportant
        ? (currentLang === 'en' ? 'Key talks' : '重要对话')
        : (currentLang === 'en' ? 'Recent talks' : '最近对话');
    const emailStatN = (stats.email_count != null) ? stats.email_count : (mailboxBound ? mailRecords.length : fileEmails.length);
    const talkStatN = (stats.key_talk_count != null) ? stats.key_talk_count : keyChats.length;
    const quoteCount = stats.quote_count || 0;
    const orderTotal = stats.order_total_amount;
    const orderCurrency = stats.order_total_currency || '';
    const byCurrency = stats.order_totals_by_currency || {};
    const multiCurrency = !orderCurrency && byCurrency && Object.keys(byCurrency).length > 1;
    const hasAmount = orderTotal != null && !isNaN(orderTotal);

    let seq = 0;
    function delay() { return ' style="animation-delay:' + ((seq++) * 0.06).toFixed(2) + 's"'; }
    function secHead(title, count) {
        return '<div class="wsec"><div class="wsec-head"><h4>' + title + '</h4><span class="cnt">' +
            count + '</span><span class="ddline" aria-hidden="true"></span></div>';
    }

    const overdueDays = overdue ? _followUpOverdueDays(c) : 0;

    const inquiries = Array.isArray(inqRes) ? inqRes : [];
    const wallTags = (_parseExtra3(c).tags || []).slice();
    const factsPayload = (factsRes && typeof factsRes === 'object') ? factsRes : { available: false, items: [] };
    const giftsPayload = (giftsRes && typeof giftsRes === 'object') ? giftsRes : { available: false, items: [] };

    // ── s3 页内卡片墙：header + 4格KPI + 三栏 + 横贯时间线 ──
    function sect(cls) { return '<div class="wsec ' + cls + '">'; }
    function chHead(title, lbl, icon) {
        const ic = icon && typeof iconHtml === 'function' ? iconHtml(icon, 16) : '';
        return '<div class="ch"><span class="t">' + ic + title + '</span><span class="ch-lbl">' + lbl + '</span></div>';
    }

    // 关联人物
    let peopleHtml = sect('sec-people') +
        '<div class="ch"><span class="t">' + (typeof iconHtml === 'function' ? iconHtml('user-round', 16) : '') + (currentLang === 'en' ? 'People' : '人物') + '</span>' +
        '<span class="ch-acts"><button type="button" class="lnk" id="wall-add-contact">' + t('contacts.add') + '</button></span>' +
        '<span class="ch-lbl">PERSONS · ' + people.length + '</span></div>';
    if (!people.length) {
        peopleHtml += '<div class="wall-empty">' + t('contacts.empty') + '</div>';
    } else {
        people.forEach(function (p) {
            const isPrimary = !!p.is_primary || p.id == null;
            const ini = String(p.name || '?').trim().slice(0, 2).toUpperCase();
            const role = ([(p.title || '').trim(), (p.responsibility || '').trim()].filter(Boolean).join(' · ')
                || p.function || (isPrimary ? (currentLang === 'en' ? 'Primary contact' : '主要联系人') : ''));
            const fname = (p.function || (isPrimary
                ? (currentLang === 'en' ? 'Decision maker' : '决策人')
                : (currentLang === 'en' ? 'Other' : '其他')));
            const acts = isPrimary
                ? ('<a href="#" class="lnk wall-edit-primary">' + t('contacts.edit') + '</a>')
                : ('<a href="#" class="lnk wall-edit-contact" data-id="' + esc(String(p.id)) + '">' + t('contacts.edit') + '</a>' +
                    '<a href="#" class="lnk wall-del-contact" data-id="' + esc(String(p.id)) + '" data-name="' + esc(p.name || '') + '">' + t('contacts.delete') + '</a>');
            peopleHtml += '<div class="person" data-contact-id="' + (p.id != null ? esc(String(p.id)) : '') + '" data-primary="' + (isPrimary ? '1' : '0') + '">' +
                '<span class="p-tag' + (isPrimary ? '' : ' o') + '">ASSET · ' + esc(fname) + '</span>' +
                '<div class="row1"><span class="avatar">' + esc(ini) + '</span><div>' +
                '<div class="nm">' + esc(p.name) + (isPrimary ? '<span class="zhu">主</span>' : '') + '</div>' +
                '<div class="role">' + esc(role) + '</div></div>' +
                '<span class="p-acts">' + acts + '</span></div>';
            const kv = [];
            if (p.email) kv.push('<span class="k">EMAIL</span><span class="v mono">' + esc(p.email) + '</span>');
            const phone = [p.phone, p.whatsapp ? 'WA ' + p.whatsapp : '', p.wechat ? 'WeChat ' + p.wechat : ''].filter(Boolean).join(' · ');
            if (phone) kv.push('<span class="k">PHONE</span><span class="v mono">' + esc(phone) + '</span>');
            if (kv.length) peopleHtml += '<div class="kv">' + kv.join('') + '</div>';
            // 口径 C：客户级跟进备注只挂在主联系人卡片（单独一行）
            peopleHtml += _primaryFollowUpNoteHtml(e2.follow_up_note, isPrimary);
            peopleHtml += '</div>';
        });
    }
    peopleHtml += '</div>';

    // 询盘（复用现有区块）
    const inqHtml = renderWallInquiriesSection(inquiries, delay);

    // 订单
    let ordersHtml = sect('sec-orders') +
        chHead(currentLang === 'en' ? 'Orders' : '订单', 'ORDERS · ' + orders.length, 'package');
    if (!orders.length) {
        ordersHtml += '<div class="wall-empty">' + (currentLang === 'en' ? 'No orders yet' : '暂无订单记录') + '</div>';
    } else {
        const steps = currentLang === 'en'
            ? ['Quote', 'Ordered', 'Shipped', 'Done'] : ['报价中', '已下单', '已出货', '已完成'];
        orders.forEach(function (o) {
            const prog = _orderProgress(o.status);
            const cancelled = prog < 0;
            const filled = cancelled ? 0 : Math.round(prog / 100 * 4);
            const amt = (o.total_amount != null && o.total_amount !== '')
                ? ((o.currency || 'USD') + ' ' + Number(o.total_amount).toLocaleString('en-US'))
                : (currentLang === 'en' ? 'Price TBD' : '金额待谈');
            const items = o.items || [];
            const product = items.length
                ? (items[0].product_name + (items.length > 1 ? ' 等' + items.length + '项' : ''))
                : (o.product_name || '');
            const qty = items.length
                ? items.map(function (it) { return (it.quantity || '') + (it.unit || ''); }).join(' / ')
                : ((o.quantity || '') + (o.unit || ''));
            const logistics = [[o.incoterm, o.port_of_loading].filter(Boolean).join(' '), o.payment_terms || '', o.lead_time_text || ''].filter(Boolean).join(' / ');
            const containerLine = [o.container, o.port_of_loading].filter(Boolean).join(' ');
            let shipLine = '';
            if (o.shipped_at) shipLine = String(o.shipped_at).slice(0, 7).replace('-', '.') + (currentLang === 'en' ? ' shipped' : ' 出货');
            else if (o.delivery_date) shipLine = o.delivery_date;
            let segs = '', labels = '';
            for (let i = 0; i < 4; i++) {
                segs += '<i class="' + (i < filled ? 'f' : '') + '"></i>';
                labels += '<span class="' + (i === filled - 1 || (filled === 4 && i === 3) ? 'on' : '') + '">' + esc(steps[i]) + '</span>';
            }
            const r3 = [logistics, containerLine, shipLine].filter(Boolean)
                .map(function (x) { return '<span>' + esc(x) + '</span>'; }).join('');
            ordersHtml += '<div class="ord">' +
                '<div class="r1"><span class="no">' + esc(o.order_no || ('#' + o.id)) + '</span>' +
                '<span class="chip k">' + esc(o.status || '') + '</span>' +
                '<span class="amt">' + esc(amt) + '</span></div>' +
                '<div class="pn">' + esc(product) + '<span>' + esc(qty) + '</span></div>' +
                (cancelled
                    ? '<div class="r3"><span>' + (currentLang === 'en' ? 'Cancelled' : '已取消') + '</span></div>'
                    : ('<div class="prog">' + segs + '</div><div class="prog-l">' + labels + '</div>')) +
                (r3 ? '<div class="r3">' + r3 + '</div>' : '') +
                '</div>';
        });
    }
    ordersHtml += '</div>';

    // 邮件
    let mailHtml = sect('sec-mail') + '<div class="ch"><span class="t">' + (typeof iconHtml === 'function' ? iconHtml('mail', 16) : '') + (currentLang === 'en' ? 'Email' : '邮件') + '</span>';
    if (mailboxBound) {
        mailHtml += '<span class="ch-acts"><button type="button" class="lnk" id="wall-email-refresh">' + (currentLang === 'en' ? 'Refresh' : '刷新') + '</button></span>';
    }
    mailHtml += '<span class="ch-lbl">MAIL · ' + (mailboxBound ? mailRecords.length : emailDetails.length) + '</span></div>';
    const addrList = emailDetails.length
        ? emailDetails
        : fileEmails.map(function (em, i) { return { address: em, is_primary: i === 0 }; });
    if (!mailboxBound) {
        if (addrList.length) {
            addrList.forEach(function (em) {
                const addr = typeof em === 'string' ? em : (em.address || '');
                const isPri = typeof em === 'object' && em.is_primary;
                mailHtml += '<div class="addr">' + (typeof iconHtml === 'function' ? iconHtml('mail', 16) : '') +
                    '<span class="mono">' + esc(addr) + '</span>' +
                    (isPri ? '<span class="chip k" style="margin-left:auto">' + (currentLang === 'en' ? 'Primary' : '主') + '</span>' : '') + '</div>';
            });
        } else {
            mailHtml += '<div class="wall-empty">' + (currentLang === 'en' ? 'No email on file' : '暂无邮箱') + '</div>';
        }
        mailHtml += '<div class="mail-note">' + (currentLang === 'en'
            ? 'Addresses only — bind a mailbox to read mail.' : '只显示邮箱地址，不读取邮箱') + '</div>' +
            '<button type="button" class="lnk" id="wall-goto-mailboxes" style="margin-top:6px;">' +
            (currentLang === 'en' ? 'Open Mailboxes' : '去绑定邮箱') + '</button>';
    } else if (!mailRecords.length) {
        mailHtml += '<div class="wall-empty">' + (currentLang === 'en' ? 'No synced emails yet.' : '暂无已同步的邮件记录') + '</div>';
    } else {
        mailHtml += '<div id="wall-email-grid">';
        mailRecords.forEach(function (m, idx) {
            const subj = m.subject || (currentLang === 'en' ? '(no subject)' : '（无主题）');
            const party = m.from_addr || '';
            const dt = (m.received_at || '').slice(0, 16).replace('T', ' ');
            mailHtml += '<div class="it wall-mail-card" data-mail-idx="' + idx + '" style="cursor:pointer;">' +
                '<div class="r1"><span>' + esc(subj) + '</span><span class="mono">' + esc(dt) + '</span></div>' +
                '<p class="mono">' + esc(party) + '</p>' +
                '<div class="wall-mail-body hidden"><p style="white-space:pre-wrap;margin:6px 0 0;">' + esc(m.body_text || m.snippet || '') + '</p></div></div>';
        });
        mailHtml += '</div>';
    }
    mailHtml += '</div>';

    // 对话
    let talksHtml = sect('sec-talks') + chHead(talksTitle, 'TALKS · ' + keyChats.length, 'message-circle');
    if (!keyChats.length) {
        talksHtml += '<div class="wall-empty">' + (currentLang === 'en' ? 'No conversations linked' : '暂无关联对话') + '</div>';
    } else {
        keyChats.forEach(function (conv) {
            const talkTitle = (conv.title || '').trim() || (conv.query || '').slice(0, 120);
            const talkSummary = (conv.summary || '').trim() || (conv.response || '').slice(0, 100);
            const dt = (conv.created_at || '').slice(5, 10).replace('-', '.');
            talksHtml += '<div class="it" data-conv-id="' + esc(String(conv.id || '')) + '" data-conv-summary="' + esc(conv.summary || '') + '">' +
                '<div class="r1"><span class="dot' + (conv.is_important ? '' : ' k') + '"></span><span class="wall-talk-title" style="cursor:text;" title="' +
                esc(currentLang === 'en' ? 'Double-click to edit' : '双击编辑标题') + '">' + esc(talkTitle) + '</span>' +
                '<span class="mono">' + esc(dt) + '</span></div>' +
                '<p class="wall-talk-summary">' + esc(talkSummary) + '</p></div>';
        });
    }
    talksHtml += '</div>';

    // 人物圈 / 喜好禁忌与往来（复用现有区块）
    const circleHtml = renderProfileCircleSection(cid, factsPayload, people, delay, mailboxBound);
    const prefsHtml = renderProfilePrefsSection(cid, factsPayload, giftsPayload, people, delay, mailboxBound);

    // 时间线
    // 时间线只展示最近 14 条（2 行网格）；邮件多时避免把三栏挤出屏幕
    const _TL_LIMIT = 14;
    const tlShown = timeline.slice(0, _TL_LIMIT);
    const tlLabel = 'TIMELINE · LAST 60 DAYS' + (timeline.length > _TL_LIMIT
        ? (currentLang === 'en' ? (' · LATEST ' + _TL_LIMIT) : (' · 最近 ' + _TL_LIMIT + ' 条'))
        : '');
    let timelineHtml = sect('sec-timeline') + chHead(currentLang === 'en' ? 'Timeline' : '互动时间线', tlLabel, 'clock') + '<div class="tl">';
    if (!timeline.length) {
        timelineHtml += '<div class="wall-empty">' + (currentLang === 'en' ? 'No activity yet' : '暂无互动记录') + '</div>';
    } else {
        tlShown.forEach(function (t) {
            const kind = t.kind || '';
            let mk = '';
            if (kind === 'follow_up_due') mk = ' r';
            else if (kind === 'order_status' || kind === 'order_created') mk = ' f';
            const at = String(t.at || '').slice(5, 10).replace('-', '.');
            const title = t.title || t.text || '';
            const detail = t.detail || '';
            timelineHtml += '<div class="ev' + (kind === 'follow_up_due' ? ' next' : '') + '">' +
                '<div class="mk' + mk + '"></div><div class="dt">' + esc(at) + '</div>' +
                '<div class="tx"><b>' + esc(title) + '</b>' + (detail ? ' · ' + esc(detail) : '') + '</div></div>';
        });
    }
    timelineHtml += '</div></div>';

    // header 标签 chips + threat
    const tierChip = e1.tier ? ('<span class="chip on">' + (currentLang === 'en' ? 'TIER ' : '客户分级 ') + esc(e1.tier) + '</span>') : '';
    const locVals = [e1.country, e1.city].filter(Boolean);
    const locChip = locVals.length ? ('<span class="chip k">' + esc(locVals.join(' · ')) + '</span>') : '';
    const btChip = e1.buyer_type ? ('<span class="chip k">' + esc(e1.buyer_type) + '</span>') : '';
    const stageChip = '<span class="chip k">' + (currentLang === 'en' ? 'Stage · ' : '商机阶段 · ') + esc(stage) + '</span>';
    const starred = Number(c.is_starred) === 1;
    const starHtml = '<span class="star' + (starred ? ' on' : '') + '" role="button" title="' +
        (currentLang === 'en' ? 'Toggle star' : '切换星标') + '" style="cursor:pointer;" data-act="toggleWallStar" data-event="1" data-arg="' + cid + '">' +
        (typeof iconHtml === 'function' ? iconHtml('star', 18) : '★') + '</span>';
    const threatHtml = overdue
        ? ('<span class="tri-d"></span>' + (currentLang === 'en' ? 'OVERDUE ' : '已逾期 ') + overdueDays + (currentLang === 'en' ? ' D' : ' 天'))
        : ('<span class="tri-d"></span>TODAY <span style="color:var(--muted)">→</span><span class="cn">' + esc(follow || (currentLang === 'en' ? 'Follow-up' : '待跟进')) + '</span>');

    // 4 格 KPI
    const statTotalHtml = multiCurrency
        ? esc(Object.keys(byCurrency).map(function (k) { return k + ' ' + Number(byCurrency[k]).toLocaleString('en-US'); }).join(' · '))
        : (hasAmount ? '0' : '—');
    const statsHtml = '<div class="stats">' +
        '<div><span class="n">' + (stats.people_count || people.length) + '</span><span class="d"><span class="lbl">PERSONS</span>' + (currentLang === 'en' ? 'People' : '关联人物') + '</span></div>' +
        '<div><span class="n">' + (stats.order_count || orders.length) + '</span><span class="d"><span class="lbl">ORDERS</span>' + (currentLang === 'en' ? 'Orders' : '订单数') + (quoteCount ? (' · ' + quoteCount + (currentLang === 'en' ? ' quoting' : ' 单报价中')) : '') + '</span></div>' +
        '<div><span class="n" id="wall-stat-total">' + statTotalHtml + '</span><span class="d"><span class="lbl">TOTAL · ' + esc(orderCurrency || (Object.keys(byCurrency)[0] || 'USD')) + '</span>' + (currentLang === 'en' ? 'Order total' : '订单总额') + '</span></div>' +
        '<div><span class="n">' + emailStatN + '<small>/</small>' + talkStatN + '</span><span class="d"><span class="lbl">MAIL / KEY TALKS</span>' + (currentLang === 'en' ? ('Mail ' + emailStatN + ' · talks ' + talkStatN) : ('邮件 ' + emailStatN + ' · 对话 ' + talkStatN)) + '</span></div>' +
        '</div>';

    wall.innerHTML =
        '<div class="det">' +
        '<div class="det-head">' +
        '<button type="button" class="wall-back" id="wall-back">' + (currentLang === 'en' ? '← Back to list' : '← 返回客户列表') + ' <kbd>ESC</kbd></button>' +
        '<div class="subject bracket">' + starHtml +
        '<span class="nm">' + esc(c.name) + '</span>' +
        '<div class="facts2">' + tierChip + locChip + btChip + stageChip +
        '<span class="tag-chips" id="wall-tags-chips"></span>' +
        '<input type="text" id="wall-tag-input" class="tag-in" placeholder="' + esc(t('contacts.tags_ph')) + '">' +
        '<button type="button" class="lnk" id="wall-tag-add">+</button>' +
        '</div>' +
        '<div class="threat">' + threatHtml + '</div>' +
        '</div>' +
        '</div>' +
        '<div class="det-actions">' +
        '<button type="button" class="primary" id="wall-edit">' + (currentLang === 'en' ? 'Edit profile' : '编辑档案') + '</button>' +
        '<button type="button" id="wall-open-profile">' + t('profile.open') + '</button>' +
        '<button type="button" id="wall-visit">' + (currentLang === 'en' ? 'Site visit' : '验厂') + '</button>' +
        '<button type="button" id="wall-add-order">' + (currentLang === 'en' ? 'Add order' : '添加订单') + '</button>' +
        '<label class="da-lbl">' + (currentLang === 'en' ? 'Stage' : '商机阶段') + ' <select id="wall-stage">' + (function () {
            const wallSel = _customerStageAuto(c) ? '自动' : stage;
            return _CRM_STAGES.map(function (s) {
                return '<option value="' + esc(s) + '"' + (wallSel === s ? ' selected' : '') + '>' + esc(s) + '</option>';
            }).join('') + '<option value="自动"' + (wallSel === '自动' ? ' selected' : '') + '>' + esc(t('inquiry.stage_auto')) + '</option>';
        })() + '</select></label>' +
        '<label class="da-lbl">' + (currentLang === 'en' ? 'Follow-up' : '下次跟进') + ' <input type="date" id="wall-follow" value="' + esc(follow) + '"></label>' +
        '<button type="button" id="wall-stage-save">' + (currentLang === 'en' ? 'Save' : '保存') + '</button>' +
        '<button type="button" class="danger" id="wall-delete-customer">' + (currentLang === 'en' ? 'Delete customer' : '删除客户') + '</button>' +
        '</div>' +
        statsHtml +
        '<div class="wall3">' +
        '<div class="col colL">' + peopleHtml + inqHtml + ordersHtml + '</div>' +
        '<div class="col colM">' + circleHtml + mailHtml + talksHtml + '</div>' +
        '<div class="col colR">' + prefsHtml + '</div>' +
        '</div>' +
        '<div class="wall-timeline">' + timelineHtml + '</div>' +
        '</div>';

    wall.classList.add('open');
    wall.removeAttribute('inert');
    wall.setAttribute('aria-hidden', 'false');
    document.body.classList.add('wall-open');
    const _tt = document.getElementById('app-top-title');
    const _tl = document.getElementById('app-top-lbl');
    if (_tt && _tl) {
        if (!wall._prevTop) wall._prevTop = { t: _tt.textContent, l: _tl.textContent };
        _tt.textContent = currentLang === 'en' ? 'Customer' : '客户详情';
        _tl.textContent = '/ ASSET PROFILE';
    }
    $('wall-back')?.focus();
    // 单一币种才数字滚动；多币种已在上方直接列出各币种金额
    if (hasAmount && !multiCurrency) {
        _wallAnimateCount($('wall-stat-total'), orderTotal, orderCurrency);
    }

    $('wall-back')?.addEventListener('click', backFromCustomerWall);
    $('wall-edit')?.addEventListener('click', function () { closeCustomerWall(); showCustomerDetail(cid); });
    $('wall-open-profile')?.addEventListener('click', function () { openCustomerProfile(cid); });
    $('wall-visit')?.addEventListener('click', function () { openVisitForCustomer(cid); });
    $('wall-add-order')?.addEventListener('click', function () { showOrderModal(cid); });
    $('wall-delete-customer')?.addEventListener('click', function () { openDeleteCustomerModal(cid); });
    _bindProfileCardActions(cid, wall, mailboxBound, function () {
        return _refreshProfileSections(cid, wall, people, mailboxBound);
    }, people);
    $('wall-add-contact')?.addEventListener('click', function () {
        _showContactModal(cid, null);
    });
    wall.querySelectorAll('.wall-edit-primary').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            closeCustomerWall();
            showCustomerEditModal(cid);
        });
    });
    // 双击重要对话标题 → 改 title/summary
    wall.querySelectorAll('.wall-talk-title').forEach(function (el) {
        el.addEventListener('dblclick', async function () {
            const card = el.closest('[data-conv-id]');
            const convId = card && card.getAttribute('data-conv-id');
            if (!convId) return;
            const curTitle = el.textContent || '';
            // 摘要默认值取库里真实 summary，不取卡片兜底显示的 AI 回复片段
            const curSummary = card ? (card.getAttribute('data-conv-summary') || '') : '';
            const title = window.prompt(
                currentLang === 'en' ? 'Talk title (max 60)' : '对话标题（最多 60 字）',
                curTitle
            );
            if (title == null) return;
            const summary = window.prompt(
                currentLang === 'en' ? 'Talk summary (max 200)' : '对话摘要（最多 200 字）',
                curSummary
            );
            if (summary == null) return;
            // 拼接而非模板插值：convId 来自 dataset 的整数 id；xss-guard 只认可转义插值
            const r = await api('PUT', '/api/trade/conversations/' + convId + '/note', {
                title: title.trim(), summary: summary.trim(),
            });
            if (!r) return;
            const nextTitle = title.trim() || curTitle;
            const nextSummary = summary.trim() || curSummary;
            el.textContent = nextTitle;
            if (card) {
                card.setAttribute('data-conv-summary', nextSummary);
                const sumEl = card.querySelector('.wall-talk-summary, .wall-talk-sum');
                if (sumEl) sumEl.textContent = nextSummary;
            }
            toast(currentLang === 'en' ? 'Saved' : '已保存');
        });
    });
    wall.querySelectorAll('.wall-edit-contact').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            const id = parseInt(a.getAttribute('data-id'), 10);
            const person = people.find(function (p) { return p.id === id; });
            _showContactModal(cid, person || { id: id });
        });
    });
    wall.querySelectorAll('.wall-del-contact').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const id = parseInt(a.getAttribute('data-id'), 10);
            const nm = a.getAttribute('data-name') || '';
            if (!confirm(t('contacts.delete_confirm').replace('{name}', nm))) return;
            const r = await api('DELETE', `/api/trade/customers/${cid}/contacts/${id}`);
            if (!r || !r.ok) return;
            toast(t('contacts.deleted'));
            openCustomerWall(cid);
        });
    });
    _bindWallTags(cid, wallTags);
    $('wall-stage-save')?.addEventListener('click', async function () {
        const nextStage = $('wall-stage')?.value || '询盘';
        const nextFollow = $('wall-follow')?.value || '';
        // stage 新语义：四值=override；「自动」=清 override
        const saved = await api('PUT', `/api/trade/customers/${cid}`, {
            stage: nextStage,
            next_follow_up_date: nextFollow,
        });
        if (!saved) return;
        if (cached) {
            cached.stage = saved.stage;
            cached.stage_auto = saved.stage_auto;
            cached.stage_override = saved.stage_override;
            cached.next_follow_up_date = saved.next_follow_up_date;
        }
        toast(t('toast.saved'));
        filterCustomers();
        openCustomerWall(cid);
    });
    $('wall-inq-create')?.addEventListener('click', async function () {
        const title = ($('wall-inq-title')?.value || '').trim();
        const st = $('wall-inq-stage-new')?.value || '询盘';
        const r = await api('POST', `/api/trade/customers/${cid}/inquiries`, {
            title: title, stage: st,
        });
        if (!r) return;
        toast(t('inquiry.created'));
        openCustomerWall(cid);
        filterCustomers();
    });
    wall.querySelectorAll('.wall-inq-stage').forEach(function (sel) {
        sel.addEventListener('change', async function () {
            const id = sel.getAttribute('data-id');
            const r = await api('PUT', '/api/trade/inquiries/' + id, { stage: sel.value });
            if (!r) return;
            toast(t('inquiry.updated'));
            openCustomerWall(cid);
            filterCustomers();
        });
    });
    wall.querySelectorAll('.wall-inq-del').forEach(function (btn) {
        btn.addEventListener('click', async function () {
            const id = btn.getAttribute('data-id');
            const r = await api('DELETE', '/api/trade/inquiries/' + id);
            if (!r || !r.ok) return;
            toast(t('inquiry.deleted'));
            openCustomerWall(cid);
            filterCustomers();
        });
    });

    $('wall-goto-mailboxes')?.addEventListener('click', function () {
        closeCustomerWall();
        navToView('mailboxes');
    });
    $('wall-email-grid')?.addEventListener('click', function (e) {
        const card = e.target.closest('.wall-mail-card');
        if (!card || e.target.closest('button')) return;
        const body = card.querySelector('.wall-mail-body');
        if (body) body.classList.toggle('hidden');
    });
    $('wall-email-refresh')?.addEventListener('click', async function () {
        const btn = $('wall-email-refresh');
        if (!btn || btn.disabled) return;
        btn.disabled = true;
        var restore = (typeof TradeWait !== 'undefined') ? TradeWait.inline(btn, {en: 'PULLING', zh: '拉取中'}) : null;
        try {
            if (!restore) btn.textContent = currentLang === 'en' ? 'Pulling…' : '拉取中…';
            await api('POST', '/api/trade/mailboxes/pull-all');
        } finally {
            if (restore) restore();
            btn.disabled = false;
        }
        openCustomerWall(cid);
    });

    if (!_wallEscBound) {
        _wallEscBound = true;
        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Escape') return;
            // 画像页打开时由它自己的监听逐层关闭（画像 → 墙 → 列表）
            const profile = document.getElementById('customer-profile');
            if (profile && profile.classList.contains('open')) return;
            // 编辑/跟进弹窗打开时让给它们，避免一次 ESC 连关两层
            if (_custEditorOpen()) return;
            // 走「返回」逻辑：从验厂等视图打开客户墙时，ESC 也要落回客户列表
            backFromCustomerWall();
        });
    }
}

// 编辑弹窗 / 侧滑详情 / 跟进弹窗 是否打开（ESC 让路用，避免一次关两层）
function _custEditorOpen() {
    const modal = document.getElementById('customer-modal');
    if (modal && !modal.classList.contains('hidden')) return true;
    return !!(document.getElementById('customer-detail-panel') ||
        document.getElementById('followup-modal'));
}

// 客户编辑两处 UI 的 ESC 关闭（编辑表单弹窗优先，其次侧滑详情面板）
let _custEditEscBound = false;
function _bindCustEditEsc() {
    if (_custEditEscBound) return;
    _custEditEscBound = true;
    document.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape') return;
        const modal = document.getElementById('customer-modal');
        if (modal && !modal.classList.contains('hidden')) { hideModal('customer-modal'); return; }
        if (document.getElementById('customer-detail-panel')) { closeCustomerDetail(); }
    });
}

// ── Customer Detail Slide Panel ────────────────────────────────
async function showCustomerDetail(cid) {
    _bindCustEditEsc();
    closeCustomerDetail();  // 先关闭旧面板，防止重复 id
    const c = allCustomers.find(x => x.id === cid);
    if (!c) return;
    editingCustomerData = c;

    const extra1 = _parseExtra1(c);
    const extra2 = _parseExtra2(c);
    const tier = extra1['tier'] || '';
    const buyerType = extra1['buyer_type'] || '';
    const mainCategory = extra1['main_category'] || '';
    const matchScore = extra1['match_score'] || 0;
    const country = extra1['country'] || '';
    const linkedin = extra1['linkedin_url'] || '';
    const website = extra1['company_website'] || '';
    const title = extra2['title'] || '';
    const email = extra2['email'] || '';
    const phone = extra2['phone'] || '';
    const whatsapp = extra2['whatsapp'] || '';
    const backupEmail = extra2['backup_email'] || '';
    const followUpNote = extra2['follow_up_note'] || '';

    const libs = c._libraries || await (async () => {
        const result = await api('GET', `/api/trade/customers/${cid}/libraries`) || [];
        if (c._libraries === undefined) c._libraries = result;
        return result;
    })();
    if (c._libraries === undefined) c._libraries = libs;

    // 加载该客户关联文档库的最近对话（每个库 3 条）
    let recentConvs = [];
    for (const lib of libs.slice(0, 3)) {
        const libConvs = await api('GET', `/api/trade/conversations?library_id=${lib.id}&limit=3`) || [];
        recentConvs = recentConvs.concat(libConvs);
    }
    // 去重 + 按时间排序 + 取最近 5 条
    const seen = new Set();
    recentConvs = recentConvs
        .filter(c => { const k = c.id; if (seen.has(k)) return false; seen.add(k); return true; })
        .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''))
        .slice(0, 5);

    // Backdrop
    const backdrop = document.createElement('div');
    backdrop.className = 'slide-panel-backdrop';
    backdrop.id = 'customer-detail-panel';
    backdrop.onclick = function(e) { if (e.target === backdrop) closeCustomerDetail(); };
    var scoreLabels = {1:currentLang==='en'?'Low':'低',3:currentLang==='en'?'Med':'中',5:currentLang==='en'?'High':'高'};
    // value 固定中文（与新建客户弹窗、后端既有数据一致），英文界面只翻译显示文本。
    // 旧版英文界面曾把 "Brand" 这类英文值写进 extra1，这里兼容读回（审计 P2-19）。
    var buyerTypeOptions = [
        ['品牌商', currentLang==='en'?'Brand':'品牌商'],
        ['分销商', currentLang==='en'?'Distributor':'分销商'],
        ['代理商', currentLang==='en'?'Agent':'代理商'],
        ['安装商', currentLang==='en'?'Installer':'安装商'],
        ['维保商', currentLang==='en'?'Maintenance':'维保商'],
        ['同行', currentLang==='en'?'Competitor':'同行'],
        ['其他', currentLang==='en'?'Other':'其他'],
    ];
    var _legacyBuyerType = {
        'Brand':'品牌商','Distributor':'分销商','Agent':'代理商','Installer':'安装商',
        'Maintenance':'维保商','Competitor':'同行','Other':'其他',
    };
    var buyerValue = _legacyBuyerType[buyerType] || buyerType;
    backdrop.innerHTML = `
    <div class="slide-panel">
        <div class="slide-panel-header">
            <h3>👤 ${esc(c.name)}</h3>
            <button class="slide-panel-close" data-act="closeCustomerDetail">×</button>
        </div>
        <div class="slide-panel-content">
        <div class="slide-panel-main">
        <div class="panel-section panel-basic">
            <div class="panel-section-title">${t('customer.detail.basic')}</div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-name">${t('cust.field.name')}</label><input type="text" value="${esc(c.name)}" id="detail-name"></div>
                <div class="panel-field"><label for="detail-title">${t('cust.field.title')}</label><input type="text" value="${esc(title)}" id="detail-title"></div>
            </div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-tier">${t('cust.field.tier')}</label><select id="detail-tier">
                    <option value="" ${!tier?'selected':''}>${t('cust.field.tier_none')}</option>
                    <option value="A" ${tier==='A'?'selected':''}>A</option>
                    <option value="B" ${tier==='B'?'selected':''}>B</option>
                    <option value="C" ${tier==='C'?'selected':''}>C</option>
                </select></div>
                <div class="panel-field"><label for="detail-buyer-type">${t('cust.field.buyer')}</label><select id="detail-buyer-type">
                    <option value="" ${!buyerValue?'selected':''}>${t('cust.field.buyer_none')}</option>
                    ${buyerTypeOptions.map(function(o){return '<option value="'+o[0]+'" '+(buyerValue===o[0]?'selected':'')+'>'+o[1]+'</option>';}).join('')}
                </select></div>
                <div class="panel-field"><label for="detail-country">${t('cust.field.country')}</label><input type="text" value="${esc(country)}" id="detail-country"></div>
            </div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-main-category">${t('cust.field.category')}</label><input type="text" value="${esc(mainCategory)}" id="detail-main-category"></div>
                <div class="panel-field"><label for="detail-match-score">${t('cust.field.score')}</label><select id="detail-match-score">
                    <option value="0" ${matchScore==0?'selected':''}>${t('cust.field.score_none')}</option>
                    ${[1,2,3,4,5].map(function(s){return '<option value="'+s+'" '+(matchScore==s?'selected':'')+'>'+s+(scoreLabels[s]?' - '+scoreLabels[s]:'')+'</option>';}).join('')}
                </select></div>
            </div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-email">${t('cust.field.email')}</label><input type="text" value="${esc(email)}" id="detail-email"></div>
                <div class="panel-field"><label for="detail-phone">${t('cust.field.phone')}</label><input type="text" value="${esc(phone)}" id="detail-phone"></div>
            </div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-whatsapp">WhatsApp</label><input type="text" value="${esc(whatsapp)}" id="detail-whatsapp"></div>
            </div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-linkedin">LinkedIn</label><input type="text" value="${esc(linkedin)}" id="detail-linkedin"></div>
                <div class="panel-field"><label for="detail-website">${t('cust.field.website')}</label><input type="text" value="${esc(website)}" id="detail-website"></div>
            </div>
            <div class="panel-field-row">
                <div class="panel-field"><label for="detail-backup-email">${t('cust.field.backup_email')}</label><input type="text" value="${esc(backupEmail)}" id="detail-backup-email"></div>
                <div class="panel-field"><label for="detail-contact">${t('cust.field.contact')}</label><input type="text" value="${esc(c.contact||'')}" id="detail-contact"></div>
            </div>
            <div class="panel-field"><label for="detail-note">${t('cust.field.note')}</label><textarea id="detail-note">${esc(c.note||'')}</textarea></div>
            <div class="panel-field"><label for="detail-follow-up-note">${t('cust.field.follow')}</label><textarea id="detail-follow-up-note">${esc(followUpNote)}</textarea></div>
            <button class="btn btn-primary" data-act="saveCustomerDetail" data-arg="${c.id}" style="width:100%;">${t('customer.detail.save')}</button>
        </div>
        </div>
        <div class="slide-panel-side">
        <div class="panel-section panel-libs">
            <div class="panel-section-title">${t('customer.detail.libs')} (${libs.length})</div>
            <div class="panel-linked-libs" id="detail-libs">
                ${libs.map(l => `
                <div class="panel-linked-lib">
                    📄 ${esc(l.name)}
                    <span class="unlink-btn" data-act="unlinkCustomerLib" data-arg="${c.id}" data-arg2="${l.id}" title="${currentLang==='en'?'Unlink':'取消关联'}">×</span>
                </div>`).join('')}
            </div>
            <div style="margin-top:8px;display:flex;gap:6px;">
                <select id="detail-link-lib" aria-label="关联文档库" style="flex:1;padding:7px;border:1px solid var(--border);border-radius:var(--radius-sm);font-size:12px;">
                    <option value="">${t('customer.detail.link_lib')}</option>
                </select>
                <button class="btn-xs primary" data-act="linkCustomerLib" data-arg="${c.id}">${t('customer.detail.link_btn')}</button>
            </div>
        </div>
        <div class="panel-section panel-orders">
            <div class="panel-section-title">${t('customer.detail.orders')} (<span id="detail-order-count">-</span>) <button class="btn-xs" style="margin-left:8px;" data-act="showOrderModal" data-arg="${c.id}">${t('customer.detail.add_order')}</button></div>
            <div id="detail-orders"><div class="loading-row"><div class="spinner"></div>${t('misc.loading_orders')}</div></div>
        </div>
        <div class="panel-section panel-convs">
            <div class="panel-section-title">${t('customer.detail.convs')} (${recentConvs.length})</div>
            <div id="detail-convs">
                ${recentConvs.length ? recentConvs.map(conv => `
                <div class="panel-conv-item" data-act="showConversationDetail" data-pre="closeCustomerDetail" data-arg="${conv.id}">
                    <div class="conv-time">${esc((conv.created_at||'').slice(0,16))}</div>
                    <div class="conv-query">${esc((conv.query||'').slice(0,80))}</div>
                </div>`).join('') : '<p style="color:var(--text-muted);font-size:12px;">'+t('customer.detail.no_convs')+'</p>'}
            </div>
        </div>
        </div>
        </div>
        <button class="btn btn-primary" style="width:100%;" data-chat-cust-id="${c.id}" data-chat-cust-name="${esc(c.name)}">${t('customer.detail.chat_btn')}</button>
        <button type="button" class="btn btn-danger" style="width:100%;margin-top:8px;" id="detail-delete-customer">${currentLang === 'en' ? 'Delete customer' : '删除客户'}</button>
    </div>`;
    document.body.appendChild(backdrop);

    // 绑定安全的事件监听（避免 onclick 中的 XSS 注入）
    backdrop.querySelector('[data-chat-cust-id]').addEventListener('click', function() {
        closeCustomerDetail();
        startChatWithCustomer(
            parseInt(this.getAttribute('data-chat-cust-id')),
            this.getAttribute('data-chat-cust-name')
        );
    });
    const delBtn = backdrop.querySelector('#detail-delete-customer');
    if (delBtn) delBtn.addEventListener('click', function () { openDeleteCustomerModal(cid); });

    // Load library options for linking
    const allLibs = await api('GET', '/api/trade/libraries') || [];
    const linkedIds = libs.map(l=>l.id);
    const sel = $('detail-link-lib');
    if (sel) sel.innerHTML = '<option value="">' + t('customer.detail.link_lib') + '</option>' +
        allLibs.filter(l=>!linkedIds.includes(l.id)).map(l=>`<option value="${l.id}">${esc(l.name)}</option>`).join('');
    // 异步加载订单
    loadOrdersForCustomer(cid);
}

function closeCustomerDetail() {
    const panel = $('customer-detail-panel');
    if (panel) panel.remove();
}

async function saveCustomerDetail(cid) {
    const name = $('detail-name')?.value?.trim();
    const contact = $('detail-contact')?.value?.trim()||'';
    const note = $('detail-note')?.value?.trim()||'';
    const country = $('detail-country')?.value?.trim()||'';
    const tier = $('detail-tier')?.value||'';
    const buyerType = $('detail-buyer-type')?.value||'';
    const mainCategory = $('detail-main-category')?.value?.trim()||'';
    const matchScore = parseInt($('detail-match-score')?.value) || 0;
    const linkedin = $('detail-linkedin')?.value?.trim()||'';
    const title = $('detail-title')?.value?.trim()||'';
    const email = $('detail-email')?.value?.trim()||'';
    const phone = $('detail-phone')?.value?.trim()||'';
    const whatsapp = $('detail-whatsapp')?.value?.trim()||'';
    const website = $('detail-website')?.value?.trim()||'';
    const backupEmail = $('detail-backup-email')?.value?.trim()||'';
    const followUpNote = $('detail-follow-up-note')?.value?.trim()||'';

    const saved = await api('PUT', `/api/trade/customers/${cid}`, {name, contact, note, country, tier, linkedin_url: linkedin,
        title, email, phone, whatsapp, company_website: website, backup_email: backupEmail, buyer_type: buyerType, follow_up_note: followUpNote, main_category: mainCategory, match_score: matchScore});
    // 失败时 api() 已 toast 原因；保留详情面板让用户看到自己填的内容
    if (!saved) return;
    toast(t('toast.saved'));
    closeCustomerDetail();
    await loadCustomersData();
}

async function linkCustomerLib(cid) {
    const lid = $('detail-link-lib')?.value;
    if (!lid) { toast(t('toast.select_library')); return; }
    const r = await api('POST', `/api/trade/customers/${cid}/libraries/${lid}`);
    if (r && r.ok) { toast('已关联'); closeCustomerDetail(); await loadCustomersData(); showCustomerDetail(cid); }
    else toast(r?.detail||'关联失败');
}

async function unlinkCustomerLib(cid, lid) {
    const r = await api('DELETE', `/api/trade/customers/${cid}/libraries/${lid}`);
    if (r && r.ok) { toast('已取消关联'); closeCustomerDetail(); await loadCustomersData(); showCustomerDetail(cid); }
}

function startChatWithCustomer(cid, name) {
    currentCustomerId = cid;
    currentChatContext = 'lead';
    currentChatName = '客户: ' + name;
    saveState();
    navToView('chat', 'lead', '客户: ' + name);
}

// ── Order List / Modal ─────────────────────────────────────

/** 单价展示文案：null = 待谈；0 = 旧数据（Batch 1 前 0 与"未填"混用）。 */
function _orderPriceText(o) {
    if (o.unit_price == null) return t('order.price_pending');
    if (Number(o.unit_price) === 0) return t('order.price_pending_legacy');
    return t('order.price') + ' ' + o.unit_price + ' ' + (o.currency || 'USD');
}

async function loadOrdersForCustomer(cid) {
    const container = $('detail-orders');
    if (!container) return;
    try {
        const orders = await api('GET', `/api/trade/customers/${cid}/orders`) || [];
        $('detail-order-count').textContent = orders.length;
        if (!orders.length) {
            container.innerHTML = '<p style="color:var(--text-muted);font-size:12px;">'+t('cust.field.no_orders')+'</p>';
            return;
        }
        container.innerHTML = orders.map(o => {
            const stColor = o.status==='已下单'?'var(--accent-green)':o.status==='已出货'?'var(--primary)':o.status==='已完成'?'var(--text-muted)':'var(--accent)';
            const items = o.items || [];
            // 多商品：首行品名 + 等N项；单价只对单行有意义，多行标「按行报价」
            const priceText = items.length > 1
                ? t('order.price_per_line')
                : _orderPriceText(items.length === 1 ? items[0] : o);
            const pendingTotal = o.total_amount == null && items.length > 0;
            return `<div style="padding:6px 0;border-bottom:1px solid var(--border-light);font-size:12px;cursor:pointer;" data-act="showOrderEditModal" data-arg="${o.id}">
                <span style="color:${stColor};font-weight:500;">● ${esc(o.status)}</span>
                <b>${
                    items.length > 1
                        ? esc(items[0].product_name) + ' ' + t('order.items_count', {n: items.length})
                        : esc(o.product_name)
                }</b>
                ${o.quantity ? '<span style="color:var(--text-secondary);">'+esc(o.quantity)+esc(o.unit||'')+'</span>' : ''}
                <span style="color:var(--text-muted);"> ${esc(priceText)}</span>
                ${pendingTotal
                    ? '<span style="color:var(--text-muted);"> '+t('order.total_pending')+'</span>'
                    : (o.total_amount ? '<span style="color:var(--accent);font-weight:500;"> '+esc(o.total_amount)+' '+esc(o.currency||'USD')+'</span>' : '')}
                ${o.order_no ? '<span style="color:var(--text-muted);margin-left:8px;">#'+esc(o.order_no)+'</span>' : ''}
            </div>`;
        }).join('');
    } catch(e) { container.innerHTML = '<p style="color:var(--accent-red);font-size:12px;">'+t('cust.field.order_fail')+'</p>'; }
}

function showOrderModal(cid) { showOrderEditModal(null, cid); }

function showOrderEditModal(oid, presetCid) {
    // 先清理旧的订单弹窗，防止重复 id
    const old = document.getElementById('order-modal-backdrop');
    if (old) old.remove();
    const isEdit = !!oid;
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop';
    backdrop.id = 'order-modal-backdrop';
    backdrop.onclick = e => { if (e.target===backdrop) backdrop.remove(); };
    // value 必须是后端 Literal 认的中文；翻译只用于显示文本。
    // 以前 option 文本即 value，英文界面提交 "Quoting" → 422（审计 P1-7）。
    var stValues = ['报价中','已下单','已出货','已完成','已取消'];
    var stKeys = ['quoting','ordered','shipped','done','cancelled'];
    var stOptions = stValues.map(function(v, i) {
        return '<option value="' + v + '">' + t('order.status_' + stKeys[i]) + '</option>';
    }).join('');
    backdrop.innerHTML = '<div class="modal" style="max-width:660px;width:95%;" data-stop="1">' +
        '<h3>' + (isEdit ? t('order.edit_title') : t('order.title')) + '</h3>' +
        '<input type="hidden" id="order-edit-id" value="'+(oid||'')+'">' +
        '<input type="hidden" id="order-cust-id" value="'+(presetCid||'')+'">' +
        '<div id="order-cust-row" style="display:'+((isEdit||presetCid)?'none':'block')+';">' +
            '<div class="form-group"><label for="order-cust-sel">'+t('order.cust_label')+'</label><select id="order-cust-sel"></select></div>' +
        '</div>' +
        (!isEdit ? '<div id="order-prefill-bar" style="display:none;margin:0 0 10px;padding:8px 10px;border:1px dashed var(--line-strong);font-size:12px;line-height:1.5;color:var(--muted);"></div>' : '') +
        '<div class="form-row">' +
            '<div class="form-group"><label for="order-no">'+t('order.no')+'</label><input type="text" id="order-no" placeholder="PO-2026-001"></div>' +
            '<div class="form-group"><label for="order-currency">'+t('order.currency')+'</label><select id="order-currency"><option>USD</option><option>EUR</option><option>CNY</option></select></div>' +
        '</div>' +
        '<div class="form-row">' +
            '<div class="form-group"><label for="order-status">'+t('order.status')+'</label><select id="order-status">'+stOptions+'</select></div>' +
            '<div class="form-group"><label for="order-delivery">'+t('order.delivery')+'</label><input type="date" id="order-delivery"></div>' +
        '</div>' +
        '<div class="form-row">' +
            '<div class="form-group"><label for="order-payment">'+t('order.payment')+'</label><input type="text" id="order-payment" placeholder="T/T 30/70"></div>' +
            '<div class="form-group"><label for="order-incoterm">'+t('order.incoterm')+'</label><input type="text" id="order-incoterm" placeholder="FOB / CIF"></div>' +
        '</div>' +
        '<div class="form-row">' +
            '<div class="form-group"><label for="order-port">'+t('order.port_loading')+'</label><input type="text" id="order-port" placeholder="'+t('order.port_ph')+'"></div>' +
            '<div class="form-group"><label for="order-container">'+t('order.container')+'</label><input type="text" id="order-container" placeholder="1×20GP"></div>' +
        '</div>' +
        '<div class="form-row">' +
            '<div class="form-group"><label for="order-lead-time">'+t('order.lead_time')+'</label><input type="text" id="order-lead-time" placeholder="'+t('order.lead_time_ph')+'"></div>' +
            '<div class="form-group"><label for="order-shipped-at">'+t('order.shipped_at')+'</label><input type="text" id="order-shipped-at" placeholder="'+t('order.shipped_ph')+'"></div>' +
        '</div>' +
        '<div class="form-group">' +
            '<label>'+t('order.items')+'</label>' +
            '<div id="order-items"></div>' +
            '<button type="button" class="btn-xs" style="margin-top:6px;" data-act="addOrderItemRow">'+t('order.add_line')+'</button>' +
        '</div>' +
        '<div class="form-group"><label for="order-notes">'+t('order.notes')+'</label><textarea id="order-notes" style="min-height:50px;" placeholder="Notes"></textarea></div>' +
        (isEdit ? '<div class="form-group" id="order-linked-pos-group"><label>关联采购单</label><div id="order-linked-pos"><span style="font-size:12px;color:var(--muted);">加载中...</span></div></div>' : '') +
        '<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">' +
            (isEdit?'<button class="btn btn-danger" data-act="deleteOrder" data-arg="'+oid+'">'+t('order.btn_delete')+'</button>':'') +
            '<button class="btn" data-act="closeBackdrop">'+t('btn.cancel')+'</button>' +
            '<button class="btn btn-primary" data-act="saveOrder">'+t('btn.save')+'</button>' +
        '</div>' +
    '</div>';
    document.body.appendChild(backdrop);

    // 新建默认给一行空明细；编辑拉回数据后整体替换
    setOrderItems([]);

    if (isEdit) {
        api('GET', `/api/trade/orders/${oid}`).then(o => {
            if (!o) return;
            // 订单归属客户在编辑里不改：回填隐藏字段并保持隐藏（旧 bug：下拉是空的）
            $('order-cust-id').value = o.customer_id || '';
            $('order-cust-row').style.display = 'none';
            $('order-no').value = o.order_no||'';
            $('order-currency').value = o.currency||'USD';
            $('order-status').value = o.status||'报价中';
            $('order-delivery').value = (o.delivery_date||'').slice(0,10);
            $('order-payment').value = o.payment_terms||'';
            $('order-incoterm').value = o.incoterm||'';
            $('order-port').value = o.port_of_loading||'';
            $('order-container').value = o.container||'';
            $('order-lead-time').value = o.lead_time_text||'';
            $('order-shipped-at').value = o.shipped_at||'';
            $('order-notes').value = o.notes||'';
            const items = (o.items && o.items.length)
                ? o.items
                : [{ // 迁移前数据 / 无明细：用头字段拼一行
                    product_name: o.product_name, quantity: o.quantity,
                    unit: o.unit, unit_price: o.unit_price,
                    total_amount: o.total_amount,
                }];
            setOrderItems(items);
        });
        const _hideLinkedPos = () => {
            const grp = $('order-linked-pos-group');
            if (grp) grp.style.display = 'none';
        };
        api('GET', `/api/trade/purchase-orders?order_id=${oid}`, null, undefined, { silent: true }).then(pos => {
            // 试用 402 或接口失败时 api() 返回 null：静默隐藏「关联采购单」区块，不弹错也不影响订单页其他内容
            if (!Array.isArray(pos)) {
                _hideLinkedPos();
                return;
            }
            const box = $('order-linked-pos');
            if (!box) return;
            if (typeof _spBuildOrderLinkedPosHtml === 'function') {
                box.innerHTML = _spBuildOrderLinkedPosHtml(pos);
            }
        }).catch(() => {
            _hideLinkedPos();
        });
    }
    // M6：新建模式下监听预填目标字段，用户一旦手改即标记 manual，绝不再被自动预填覆盖
    if (!isEdit) {
        ['order-payment', 'order-incoterm', 'order-port', 'order-lead-time'].forEach(function (fid) {
            const el = $(fid);
            if (!el) return;
            el.addEventListener('input', function () {
                el.dataset.manual = '1';
                delete el.dataset.prefilled;
            });
        });
        if (presetCid) {
            _loadOrderPrefill(presetCid);
        }
    }
    // 加载客户下拉
    if (!presetCid && !isEdit) {
        api('GET', '/api/trade/customers').then(list => {
            const sel = $('order-cust-sel');
            sel.innerHTML = '<option value="">'+t('order.cust_select')+'</option>' + (list||[]).map(c=>'<option value="'+c.id+'">'+esc(c.name)+'</option>').join('');
            sel.addEventListener('change', function () {
                _loadOrderPrefill(sel.value);
            });
        });
    }
}

// #region order-prefill
/**
 * M6：把客户档案预填字段写入新建订单表单（仅填空字段或此前自动预填过的字段，绝不覆盖手填）。
 * 返回本次实际预填的字段数量。
 */
function _applyOrderPrefillToFields(fields, fieldEls) {
    const src = fields || {};
    let filled = 0;
    Object.keys(fieldEls || {}).forEach(function (key) {
        const el = fieldEls[key];
        if (!el) return;
        const isManual = el.dataset && el.dataset.manual === '1';
        const isPrefilled = el.dataset && el.dataset.prefilled === '1';
        const curVal = String(el.value || '').trim();
        // 用户手填过的字段绝对不碰
        if (isManual) return;
        // 非空且非自动预填的字段也不碰
        if (curVal && !isPrefilled) return;
        const nextVal = String(src[key] || '').trim();
        if (nextVal) {
            el.value = nextVal;
            if (el.dataset) el.dataset.prefilled = '1';
            filled += 1;
        } else if (isPrefilled) {
            // 切换客户后新客户无该槽位，清掉上一个客户的预填值
            el.value = '';
            if (el.dataset) delete el.dataset.prefilled;
        }
    });
    return filled;
}

let _orderPrefillSeq = 0;

/** M6：拉取 /customers/{cid}/order-prefill 并预填新建订单空字段与只读参考条（C1/C2 竞态与失败清理）。 */
async function _loadOrderPrefill(custId) {
    const reqSeq = ++_orderPrefillSeq;
    const bar = $('order-prefill-bar');
    const cidNum = Number(custId);
    const fieldEls = {
        payment_terms: $('order-payment'),
        incoterm: $('order-incoterm'),
        port_of_loading: $('order-port'),
        lead_time_text: $('order-lead-time'),
    };
    // C2：发起请求或切换客户时立即清掉上一个客户的预填值与参考条，避免拉取失败或延迟时残留
    _applyOrderPrefillToFields({}, fieldEls);
    if (bar) { bar.style.display = 'none'; bar.innerHTML = ''; }
    if (!cidNum) return;

    let data = null;
    try {
        data = await api('GET', '/api/trade/customers/' + cidNum + '/order-prefill', null, undefined, { silent: true });
    } catch (_e) {
        data = null;
    }
    // C1：若已有更新的切换请求，或当前选中客户已变，或弹窗已关，一律丢弃过期响应
    if (reqSeq !== _orderPrefillSeq) return;
    const sel = $('order-cust-sel');
    // 仅在下拉已选值时校验当前选中客户（presetCid 模式下下拉隐藏且 value 为空，不误拦截）
    if (sel && sel.value && Number(sel.value) !== cidNum) return;
    if (!$('order-prefill-bar')) return;
    if (!data) {
        _applyOrderPrefillToFields({}, fieldEls);
        if (bar) { bar.style.display = 'none'; bar.innerHTML = ''; }
        return;
    }
    const filled = _applyOrderPrefillToFields(data.fields || {}, fieldEls);
    const extraTerms = Array.isArray(data.extra_terms) ? data.extra_terms : [];
    const latestRef = String(data.latest_order_ref || '').trim();
    if (!bar) return;
    const lines = [];
    const isEn = typeof currentLang !== 'undefined' && currentLang === 'en';
    if (filled > 0) {
        lines.push('<strong>' + (isEn
            ? ('Prefilled ' + filled + ' field(s) from confirmed customer terms (editable).')
            : ('已按客户档案预填 ' + filled + ' 项交易条款（可直接修改）。')) + '</strong>');
    }
    if (extraTerms.length) {
        const extraStr = extraTerms.map(function (it) {
            return esc(it.label || it.slot || '') + '：' + esc(it.content || '');
        }).join(' · ');
        lines.push((isEn ? 'Other confirmed terms: ' : '其他已确认要求：') + extraStr);
    }
    if (latestRef) {
        lines.push((isEn ? 'Latest order ref: ' : '最近成交参考：') + esc(latestRef));
    }
    if (lines.length) {
        bar.innerHTML = lines.join('<br>');
        bar.style.display = 'block';
    } else {
        bar.innerHTML = '';
        bar.style.display = 'none';
    }
}
// #endregion order-prefill

// ── 订单明细行（一单多商品）─────────────────────────────────────────────────

/** 输入框取数：空 → null（待谈/未填），否则数字。 */
function _numInput(el) {
    const raw = el ? String(el.value).trim() : '';
    if (!raw) return null;
    const n = parseFloat(raw);
    return Number.isFinite(n) ? n : null;
}

/** 新增一行商品；item 缺省 = 空行。 */
function addOrderItemRow(item) {
    const box = $('order-items');
    if (!box) return;
    const it = item || {};
    const pricePending = it.unit_price == null || Number(it.unit_price) === 0;
    const row = document.createElement('div');
    row.className = 'order-item-row';
    row.innerHTML =
        '<input type="text" class="oi-name" placeholder="'+t('order.product')+'">' +
        '<input type="number" class="oi-qty" step="any" min="0" placeholder="'+t('order.qty')+'">' +
        '<input type="text" class="oi-unit" placeholder="'+t('order.unit')+'">' +
        '<input type="number" class="oi-price" step="any" min="0" placeholder="'+t('order.price')+'">' +
        '<input type="number" class="oi-total" step="any" min="0" placeholder="'+t('order.line_total')+'">' +
        '<button type="button" class="btn-xs" title="'+t('order.remove_line')+'" data-act="removeOrderItemRow" data-from="this">×</button>';
    row.querySelector('.oi-name').value = it.product_name || '';
    row.querySelector('.oi-qty').value = it.quantity == null ? '' : it.quantity;
    row.querySelector('.oi-unit').value = it.unit || '';
    row.querySelector('.oi-price').value = pricePending ? '' : it.unit_price;
    if (pricePending) {
        // null / 0 都不回填数字：留空就是"待谈"，占位符把状态说清楚
        row.querySelector('.oi-price').placeholder = t('order.price_pending');
        row.querySelector('.oi-price').title = t('order.price_pending_legacy');
    }
    row.querySelector('.oi-total').value = it.total_amount == null ? '' : it.total_amount;
    row.querySelectorAll('.oi-qty, .oi-price').forEach(el => {
        el.addEventListener('input', _orderRowRecalc);
    });
    // 手填行总额后不再被 数量×单价 覆盖
    row.querySelector('.oi-total').addEventListener('input', e => {
        e.target.dataset.manual = '1';
    });
    box.appendChild(row);
}

/** 数量/单价变化时自动算行总额（用户手填过就不再覆盖）。 */
function _orderRowRecalc(e) {
    const row = e.target.closest('.order-item-row');
    if (!row) return;
    const totalEl = row.querySelector('.oi-total');
    if (!totalEl || totalEl.dataset.manual === '1') return;
    const qty = _numInput(row.querySelector('.oi-qty'));
    const price = _numInput(row.querySelector('.oi-price'));
    totalEl.value = (qty != null && price != null)
        ? String(Math.round(qty * price * 100) / 100) : '';
}

function removeOrderItemRow(btn) {
    const row = btn.closest('.order-item-row');
    const box = $('order-items');
    if (!row || !box) return;
    if (box.querySelectorAll('.order-item-row').length <= 1) {
        // 至少保留一行：清空内容而不是删掉
        row.querySelectorAll('input').forEach(el => {
            el.value = '';
            delete el.dataset.manual;
        });
        return;
    }
    row.remove();
}

/** 用给定明细整体重建行；空数组 = 一行空行。 */
function setOrderItems(items) {
    const box = $('order-items');
    if (!box) return;
    box.innerHTML = '';
    (items && items.length ? items : [{}]).forEach(addOrderItemRow);
}

/** 收集明细：整行空忽略；填了内容却没品名 → 返回 null（调用方提示）。 */
function _collectOrderItems() {
    const rows = Array.from(document.querySelectorAll('#order-items .order-item-row'));
    const out = [];
    for (const row of rows) {
        const name = row.querySelector('.oi-name').value.trim();
        const qty = _numInput(row.querySelector('.oi-qty'));
        const unit = row.querySelector('.oi-unit').value.trim();
        const price = _numInput(row.querySelector('.oi-price'));
        const total = _numInput(row.querySelector('.oi-total'));
        if (!name && qty == null && price == null && total == null) continue;
        if (!name) return null;
        out.push({
            product_name: name,
            quantity: qty,
            unit: unit,
            unit_price: price,   // null = 待谈，不是 0
            total_amount: total,
        });
    }
    return out;
}

async function saveOrder() {
    const editId = $('order-edit-id').value;
    const custId = $('order-cust-id').value || $('order-cust-sel').value;
    if (!custId) { toast(t('toast.cust_product_required')); return; }
    const items = _collectOrderItems();
    if (items === null) { toast(t('order.item_name_required')); return; }
    if (!items.length) { toast(t('order.items_required')); return; }
    const body = {
        customer_id: parseInt(custId),
        // 明细行是商品的事实来源；订单头只发订单级字段
        items: items,
        order_no: $('order-no').value.trim(),
        currency: $('order-currency').value,
        status: $('order-status').value,
        delivery_date: $('order-delivery').value,
        payment_terms: $('order-payment').value.trim(),
        incoterm: $('order-incoterm').value.trim(),
        port_of_loading: $('order-port').value.trim(),
        container: $('order-container').value.trim(),
        lead_time_text: $('order-lead-time').value.trim(),
        shipped_at: $('order-shipped-at').value.trim(),
        notes: $('order-notes').value.trim(),
    };
    const saved = editId
        ? await api('PUT', `/api/trade/orders/${editId}`, body)
        : await api('POST', '/api/trade/orders', body);
    // api() 失败返回 null 且已自行 toast 失败原因 —— 此时不能关弹窗，
    // 否则用户填的内容随弹窗一起消失，还会看到一个假的"已创建"提示。
    if (!saved) return;
    _closeOrderModal();
    loadOrdersForCustomer(custId);
    toast(editId ? t('order.updated') : t('order.created'));
}

async function deleteOrder(oid) {
    if (!confirm(t('order.confirm_delete'))) return;
    const gone = await api('DELETE', `/api/trade/orders/${oid}`);
    // 失败时 api() 已 toast 原因；订单还在列表里，不能弹"已删除"
    if (!gone) return;
    // 先读表单值再关弹窗 —— _closeOrderModal() 会移除整个 backdrop，
    // 之后 $('order-cust-id') 必为 null（审计：每次删除都抛 TypeError）
    const custId = $('order-cust-id')?.value;
    _closeOrderModal();
    if (custId) loadOrdersForCustomer(custId);
    toast(t('order.deleted'));
}

// ── Customer CRUD Modal ──────────────────────────────────────
/** 弹出删除客户二次确认弹窗；确认后调用 DELETE /api/trade/customers/{id} 并刷新列表。 */
function openDeleteCustomerModal(cid) {
    const id = Number(cid);
    if (!id) return;
    const c = allCustomers.find(function (x) { return Number(x.id) === id; });
    const name = (c && c.name) ? c.name : ('#' + id);
    // P2-4（C3 计数）：使用全部订单数（含报价中/已取消）与总联系人数，如实展示级联删除影响
    const orderCount = c && c.total_order_count != null
        ? Number(c.total_order_count)
        : (c && c.order_count != null ? Number(c.order_count) : null);
    const contactCount = c && c.contact_count != null
        ? Number(c.contact_count)
        : (c ? ((Array.isArray(c.extra_contacts) ? c.extra_contacts.length : 0) + (c.contact ? 1 : 0)) : null);
    const zhParts = [];
    const enParts = [];
    if (orderCount !== null) {
        zhParts.push('<b>' + esc(String(orderCount)) + '</b> 笔订单');
        enParts.push('<b>' + esc(String(orderCount)) + '</b> order(s)');
    }
    if (contactCount !== null) {
        zhParts.push('<b>' + esc(String(contactCount)) + '</b> 位联系人');
        enParts.push('<b>' + esc(String(contactCount)) + '</b> contact(s)');
    }
    const orderHintZh = zhParts.length ? ('（含 ' + zhParts.join('、') + '）') : '';
    const orderHintEn = enParts.length ? (' (including ' + enParts.join(', ') + ')') : '';
    const isEn = currentLang === 'en';
    document.querySelectorAll('#cust-del-modal').forEach(function (el) { el.remove(); });
    const bd = document.createElement('div');
    bd.id = 'cust-del-modal';
    bd.className = 'modal-backdrop';
    bd.innerHTML =
        '<div class="modal">' +
        '<h3>' + (isEn ? 'Delete Customer' : '确认删除客户') + '</h3>' +
        '<div class="sp-warn-box">' +
        (isEn
            ? ('Permanently delete customer <b>' + esc(name) + '</b>' + orderHintEn + ', cascading to all orders, contacts, inquiries, profile facts/gifts, and linked libraries. This cannot be undone.')
            : ('将永久删除客户 <b>' + esc(name) + '</b>' + orderHintZh + '，并级联删除其全部订单、联系人、询盘、画像事实与送礼记录、文档库关联，删除后不可恢复。')) +
        '</div>' +
        '<div class="form-actions">' +
        '<button type="button" class="btn" id="cd-cancel">' + (isEn ? 'Cancel' : '取消') + '</button>' +
        '<button type="button" class="btn btn-danger" id="cd-confirm">' + (isEn ? 'Confirm Delete' : '确认删除') + '</button>' +
        '</div></div>';
    document.body.appendChild(bd);
    function close() {
        bd.remove();
        document.removeEventListener('keydown', onEsc);
    }
    function onEsc(e) { if (e.key === 'Escape') close(); }
    document.addEventListener('keydown', onEsc);
    bd.addEventListener('click', function (e) { if (e.target === bd) close(); });
    bd.querySelector('#cd-cancel').addEventListener('click', close);
    bd.querySelector('#cd-confirm').addEventListener('click', async function () {
        const btn = bd.querySelector('#cd-confirm');
        if (btn) btn.disabled = true;
        const res = await api('DELETE', '/api/trade/customers/' + id);
        if (!res) {
            if (btn) btn.disabled = false;
            return;
        }
        close();
        // 从详情页、侧滑面板或画像页触发删除时，顺带退出已失效的视图
        if ($('customer-detail-panel')) closeCustomerDetail();
        if ($('customer-wall')?.classList.contains('open')) closeCustomerWall();
        if (typeof closeCustomerProfile === 'function' && $('customer-profile')?.classList.contains('open')) {
            closeCustomerProfile();
        }
        toast(isEn ? 'Customer deleted' : '已删除客户');
        loadCustomersData();
    });
}

function showCustomerEditModal(cid) {
    if (cid) {
        const c = allCustomers.find(x => x.id === cid);
        if (!c) return;
        const extra1 = _parseExtra1(c);
        const extra2 = _parseExtra2(c);
        $('customer-modal-title').textContent = '编辑客户';
        $('cust-edit-id').value = cid;
        $('cust-name').value = c.name||'';
        $('cust-title').value = extra2['title']||'';
        $('cust-function').value = extra2['function']||'其他';
        $('cust-responsibility').value = extra2['responsibility']||'';
        $('cust-country').value = extra1['country']||'';
        $('cust-city').value = extra1['city']||'';
        $('cust-email').value = extra2['email']||c.contact||'';
        $('cust-phone').value = extra2['phone']||'';
        $('cust-whatsapp').value = extra2['whatsapp']||'';
        $('cust-contact').value = c.contact||'';
        $('cust-linkedin').value = extra1['linkedin_url']||'';
        $('cust-website').value = extra1['company_website']||'';
        $('cust-tier').value = extra1['tier']||'';
        $('cust-buyer-type').value = extra1['buyer_type']||'';
        $('cust-main-category').value = extra1['main_category']||'';
        $('cust-match-score').value = extra1['match_score']||0;
        $('cust-backup-email').value = extra2['backup_email']||'';
        $('cust-follow-up-note').value = extra2['follow_up_note']||'';
        $('cust-note').value = c.note||'';
    } else {
        $('customer-modal-title').textContent = '添加客户';
        $('cust-edit-id').value = '';
        ['cust-name','cust-contact','cust-title','cust-responsibility','cust-country','cust-city','cust-email','cust-phone','cust-whatsapp','cust-linkedin','cust-website','cust-tier','cust-buyer-type','cust-main-category','cust-match-score','cust-backup-email','cust-note','cust-follow-up-note'].forEach(id => $(id).value='');
        if ($('cust-function')) $('cust-function').value = '其他';
    }
    _bindCustEditEsc();
    showModal('customer-modal');
}

async function saveCustomer() {
    const name = $('cust-name').value.trim();
    if (!name) { toast('请填写客户名称'); return; }
    const editId = $('cust-edit-id').value;
    const contact = ($('cust-contact')?.value?.trim() || '');
    const note = $('cust-note').value.trim();
    const country = $('cust-country').value.trim();
    const city = ($('cust-city')?.value || '').trim();
    const tier = $('cust-tier').value;
    const buyerType = $('cust-buyer-type').value;
    const mainCategory = $('cust-main-category').value.trim();
    const matchScore = parseInt($('cust-match-score').value) || 0;
    const linkedin = $('cust-linkedin').value.trim();
    const title = $('cust-title').value.trim();
    const functionVal = ($('cust-function')?.value || '其他').trim();
    const responsibility = ($('cust-responsibility')?.value || '').trim();
    const email = $('cust-email').value.trim();
    const phone = $('cust-phone').value.trim();
    const whatsapp = $('cust-whatsapp').value.trim();
    const website = $('cust-website').value.trim();
    const backupEmail = $('cust-backup-email').value.trim();
    const followUpNote = $('cust-follow-up-note').value.trim();

    const body = {name, contact, note, country, city, tier, linkedin_url: linkedin,
        title, function: functionVal, responsibility, email, phone, whatsapp,
        company_website: website, backup_email: backupEmail, buyer_type: buyerType,
        follow_up_note: followUpNote, main_category: mainCategory, match_score: matchScore};
    const saved = editId
        ? await api('PUT', `/api/trade/customers/${editId}`, body)
        : await api('POST', `/api/trade/customers`, body);
    // 失败时 api() 已 toast 原因；保留弹窗，用户填的内容不能跟着消失
    if (!saved) return;
    hideModal('customer-modal');
    await loadCustomersData();
    if (currentView === 'customers') renderCustomersTable(allCustomers);
    toast(editId ? '客户已更新' : '客户已添加');
}

// ── 批量导入 ───────────────────────────────────────────
async function bulkImportCustomers() {
    const fileInput = document.getElementById('cust-bulk-file');
    if (!fileInput || !fileInput.files.length) return;
    const file = fileInput.files[0];
    const formData = new FormData();
    formData.append('file', file);
    const btn = fileInput.nextElementSibling;
    btn.disabled = true;
    let restoreBtn = null;
    try {
        if (typeof TradeWait !== 'undefined') restoreBtn = TradeWait.inline(btn, {en: 'IMPORTING', zh: '导入中'});
        else btn.textContent = '导入中...';
        // 走 api() 统一封装：拿到 120s 超时与 401 自愈（原先裸 fetch 无超时）
        const result = await api('POST', '/api/trade/customers/bulk', formData);
        // result 为 null 时 api() 已经 toast 过失败原因，这里不重复提示
        if (result) {
            toast(`导入完成：新增 ${result.created} 条，跳过 ${result.skipped} 条（重复或空行）`);
            await loadCustomersData();
            if (currentView === 'customers') renderCustomersTable(allCustomers);
        }
    } catch (e) {
        toast('导入失败: ' + e.message);
    }
    if (restoreBtn) restoreBtn();
    btn.disabled = false; btn.innerHTML = btnIcon('upload') + ' 上传导入';
    fileInput.value = '';
}

// ── 下载管理表格 Excel ──────────────────────────────
async function downloadManagementTables() {
    try {
        const headers = {};
        if (TOKEN) headers['X-Hermes-Session-Token'] = TOKEN;
        if (currentCompanyId) headers['X-Company-ID'] = String(currentCompanyId);
        const resp = await fetch('/api/trade/templates/download', { headers });
        if (!resp.ok) { toast('下载管理表格失败'); return; }
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'trade-management-tables.xlsx';
        a.click();
        URL.revokeObjectURL(url);
        toast('✅ 管理表格下载完成');
    } catch(e) { toast('下载管理表格失败: ' + e.message); }
}

// ── 下载 CSV 模板（需携带 auth header） ─────────────
async function downloadCsvTemplate() {
    try {
        const headers = {};
        if (TOKEN) headers['X-Hermes-Session-Token'] = TOKEN;
        if (currentCompanyId) headers['X-Company-ID'] = String(currentCompanyId);
        const resp = await fetch('/api/trade/customers/template', { headers });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            toast(err.detail || '下载模板失败');
            return;
        }
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'trade-customer-template.csv';
        a.click();
        URL.revokeObjectURL(url);
    } catch(e) {
        toast('下载模板失败: ' + e.message);
    }
}

// ── 附加联系人弹窗 + 墙内标签 ───────────────────────
function _renderWallTagChips(tags) {
    const box = $('wall-tags-chips');
    if (!box) return;
    box.innerHTML = (tags || []).map(function (tag, idx) {
        return '<span class="tagchip" data-tag-idx="' + idx + '">' + esc(tag) +
            ' <a href="#" class="wall-tag-x" data-idx="' + idx + '" style="margin-left:4px;">×</a></span>';
    }).join('') || ('<span class="muted">' + esc(t('contacts.tags_empty')) + '</span>');
}

function _bindWallTags(cid, initialTags) {
    let tags = (initialTags || []).slice();
    _renderWallTagChips(tags);

    async function persist() {
        const saved = await api('PUT', `/api/trade/customers/${cid}`, { tags: tags });
        if (!saved) return false;
        const cached = allCustomers.find(function (x) { return x.id === cid; });
        if (cached) {
            try {
                const e3 = JSON.parse(cached.extra3 || '{}');
                e3.tags = tags;
                cached.extra3 = JSON.stringify(e3);
            } catch (e) {
                cached.extra3 = JSON.stringify({ tags: tags });
            }
        }
        return true;
    }

    $('wall-tags-chips')?.addEventListener('click', async function (e) {
        const a = e.target.closest('.wall-tag-x');
        if (!a) return;
        e.preventDefault();
        const idx = parseInt(a.getAttribute('data-idx'), 10);
        if (isNaN(idx)) return;
        tags.splice(idx, 1);
        _renderWallTagChips(tags);
        await persist();
    });

    async function addFromInput() {
        const input = $('wall-tag-input');
        if (!input) return;
        const raw = String(input.value || '');
        const parts = raw.split(/[,，]/).map(function (s) { return s.trim(); }).filter(Boolean);
        let changed = false;
        for (let i = 0; i < parts.length; i++) {
            const s = parts[i];
            if (Array.from(s).length > 20) {
                toast(t('contacts.tags_too_long'));
                continue;
            }
            const key = s.toLowerCase();
            if (tags.some(function (x) { return x.toLowerCase() === key; })) continue;
            if (tags.length >= 20) {
                toast(t('contacts.tags_too_many'));
                break;
            }
            tags.push(s);
            changed = true;
        }
        input.value = '';
        if (!changed) return;
        _renderWallTagChips(tags);
        await persist();
    }

    $('wall-tag-add')?.addEventListener('click', addFromInput);
    $('wall-tag-input')?.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ',') {
            e.preventDefault();
            addFromInput();
        }
    });
}

function _showContactModal(cid, person) {
    document.querySelectorAll('.contact-modal-backdrop').forEach(function (el) { el.remove(); });
    const isEdit = !!(person && person.id);
    const p = person || {};
    const funcs = ['决策人', '财务', '仓储', '其他'];
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop contact-modal-backdrop';
    backdrop.style.cssText = 'display:flex;position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:9999;align-items:center;justify-content:center;';
    backdrop.innerHTML =
        '<div class="modal" style="max-width:420px;width:92%;background:var(--bg);padding:16px;border:1px solid var(--line-strong);">' +
        '<h3 style="margin:0 0 12px;">' + esc(isEdit ? t('contacts.edit_title') : t('contacts.add_title')) + '</h3>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.name')) +
        '<input id="c-name" style="width:100%;margin-top:2px;" value="' + esc(p.name || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.function')) +
        '<select id="c-function" style="width:100%;margin-top:2px;">' +
        funcs.map(function (f) {
            return '<option value="' + esc(f) + '"' + ((p.function || '其他') === f ? ' selected' : '') + '>' + esc(f) + '</option>';
        }).join('') + '</select></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.title_f')) +
        '<input id="c-title" style="width:100%;margin-top:2px;" value="' + esc(p.title || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.responsibility')) +
        '<input id="c-responsibility" style="width:100%;margin-top:2px;" value="' +
        esc(p.responsibility || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.email')) +
        '<input id="c-email" style="width:100%;margin-top:2px;" value="' + esc(p.email || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.phone')) +
        '<input id="c-phone" style="width:100%;margin-top:2px;" value="' + esc(p.phone || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.whatsapp')) +
        '<input id="c-whatsapp" style="width:100%;margin-top:2px;" value="' + esc(p.whatsapp || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.wechat')) +
        '<input id="c-wechat" style="width:100%;margin-top:2px;" value="' + esc(p.wechat || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('contacts.note')) +
        '<input id="c-note" style="width:100%;margin-top:2px;" value="' + esc(p.note || '') + '" /></label>' +
        '<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">' +
        '<button type="button" id="c-cancel">' + esc(t('btn.cancel')) + '</button>' +
        '<button type="button" class="primary" id="c-save">' + esc(t('btn.save')) + '</button>' +
        '</div></div>';
    document.body.appendChild(backdrop);
    backdrop.querySelector('#c-cancel').addEventListener('click', function () { backdrop.remove(); });
    backdrop.addEventListener('click', function (e) {
        if (e.target === backdrop) backdrop.remove();
    });
    backdrop.querySelector('#c-save').addEventListener('click', async function () {
        const body = {
            name: ($('c-name')?.value || '').trim(),
            function: $('c-function')?.value || '其他',
            title: ($('c-title')?.value || '').trim(),
            responsibility: ($('c-responsibility')?.value || '').trim(),
            email: ($('c-email')?.value || '').trim(),
            phone: ($('c-phone')?.value || '').trim(),
            whatsapp: ($('c-whatsapp')?.value || '').trim(),
            wechat: ($('c-wechat')?.value || '').trim(),
            note: ($('c-note')?.value || '').trim(),
        };
        if (!body.name) {
            toast(t('contacts.name_required'));
            return;
        }
        let saved;
        if (isEdit) {
            saved = await api('PUT', `/api/trade/customers/${cid}/contacts/${person.id}`, body);
        } else {
            saved = await api('POST', `/api/trade/customers/${cid}/contacts`, body);
        }
        if (!saved) return;
        backdrop.remove();
        toast(t('contacts.saved'));
        openCustomerWall(cid);
    });
}


// ═════════════════════ 客户画像卡片（墙内 + W12 复用）═════════════════════

const _PROFILE_CIRCLE_CATS = ['家庭', '其他供应商或竞品'];
const _PROFILE_PREFS_CATS = ['交易条款', '喜好', '禁忌', '重要日期'];

// 分类 → 分组标题 i18n key（mockup：家庭 // FAMILY 这类双语小标题）
const _PROFILE_SEC_KEYS = {
    '交易条款': 'profile.sec.terms',
    '家庭': 'profile.sec.family',
    '其他供应商或竞品': 'profile.sec.suppliers',
    '喜好': 'profile.sec.prefs',
    '禁忌': 'profile.sec.taboos',
    '重要日期': 'profile.sec.dates',
    '礼物往来': 'profile.sec.gifts',
};

function _profileSecLbl(cat) {
    /** 画像卡内的分类分组标题；禁忌组用红色态。 */
    const isTaboo = cat === '禁忌';
    return '<div class="sec-lbl' + (isTaboo ? ' r' : '') + '">' +
        esc(t(_PROFILE_SEC_KEYS[cat] || cat)) + '</div>';
}

function _profilePersonLabel(item, people) {
    /** 挂人展示小字。 */
    const at = item.attach_to || 'none';
    if (at === 'primary') {
        const p = (people || []).find(function (x) { return x.id == null || x.is_primary; });
        const nm = p && p.name ? p.name : (currentLang === 'en' ? 'Primary' : '主联系人');
        return ' · ' + (currentLang === 'en' ? 'Primary ' : '主联系人 ') + nm;
    }
    if (at === 'contact' && item.contact_id != null) {
        const p = (people || []).find(function (x) { return x.id === item.contact_id; });
        return p && p.name ? (' · ' + p.name) : '';
    }
    return '';
}

const _PROFILE_ALL_CATS = ['家庭', '其他供应商或竞品', '喜好', '禁忌', '重要日期', '礼物往来'];
const _PROFILE_GIFT_DIRECTIONS = ['我方赠送', '客户赠送', '客户索要'];
// 编辑时用：卡片只渲染 HTML，编辑弹窗需要原始条目；按 kind:id 缓存最近一次 GET 的结果
const _PROFILE_ITEM_CACHE = {};

function _profileCacheItem(kind, item) {
    if (item && item.id != null) _PROFILE_ITEM_CACHE[kind + ':' + item.id] = item;
}

// #region profile-source
// 出处：来源类型 + 日期（source_at 由后端按 source_ref 推导，不落库）
function _profileSourceLabel(item) {
    const st = (item && item.source_type) || 'manual';
    if (st === 'chat') return t('profile.src_chat');
    if (st === 'email') return t('profile.src_email');
    if (st === 'visit') return t('profile.src_visit');
    return t('profile.src_manual');
}

function _profileSourceDate(item) {
    const s = String((item && item.source_at) || '').trim();
    return s ? s.slice(0, 10) : '';
}
// #endregion profile-source

// #region profile-attach
// 挂到下拉：不挂人 / 主联系人（有才出现）/ 每个附加联系人
function _profileAttachOptions(people) {
    const opts = [{ value: 'none', label: t('profile.attach_none') }];
    const list = people || [];
    const primary = list.find(function (p) { return p.id == null || p.is_primary; });
    if (primary) {
        opts.push({
            value: 'primary',
            label: t('profile.attach_primary', {
                name: primary.name || t('profile.attach_primary_default'),
            }),
        });
    }
    list.filter(function (p) { return p.id != null; }).forEach(function (p) {
        opts.push({ value: 'contact:' + p.id, label: p.name || t('profile.attach_contact_fallback') });
    });
    return opts;
}

function _profileAttachValue(item) {
    const at = item && item.attach_to;
    if (at === 'primary') return 'primary';
    if (at === 'contact' && item.contact_id != null) return 'contact:' + item.contact_id;
    return 'none';
}

function _profileAttachBody(value) {
    if (value === 'primary') return { attach_to: 'primary', contact_id: null };
    if (String(value || '').indexOf('contact:') === 0) {
        const id = parseInt(String(value).slice(8), 10);
        if (!isNaN(id)) return { attach_to: 'contact', contact_id: id };
    }
    return { attach_to: 'none', contact_id: null };
}

function _profileAttachSelectHtml(id, people, selected) {
    return '<select id="' + esc(id) + '" style="width:100%;margin-top:2px;">' +
        _profileAttachOptions(people).map(function (o) {
            return '<option value="' + esc(o.value) + '"' + (o.value === selected ? ' selected' : '') + '>' +
                esc(o.label) + '</option>';
        }).join('') + '</select>';
}
// #endregion profile-attach

function _profileFactCardsHtml(items, people, delayFn, termHistory) {
    /** 已确认事实卡片 HTML（交易条款卡片附历史变更折叠链；过期临时约束标提示）。 */
    const histBySlot = {};
    (termHistory || []).forEach(function (h) {
        const s = h && h.slot;
        if (!s) return;
        if (!histBySlot[s]) histBySlot[s] = [];
        histBySlot[s].push(h);
    });
    let html = '';
    (items || []).forEach(function (f) {
        _profileCacheItem('fact', f);
        const src = _profileSourceLabel(f);
        const srcDate = _profileSourceDate(f);
        const expTag = f.is_expired
            ? (' <span class="term-exp-badge">' + esc(t('profile.expired_tag')) + '</span>')
            : '';
        const slotHist = (f.category === '交易条款' && f.slot) ? (histBySlot[f.slot] || []) : [];
        let histHtml = '';
        if (slotHist.length) {
            histHtml = '<details class="term-hist-details"><summary>' +
                esc(t('profile.term_history', { n: slotHist.length })) + '</summary><ul>' +
                slotHist.map(function (h) {
                    const dt = (h.updated_at || h.created_at || '').slice(0, 10);
                    return '<li><span class="th-val">' + esc(h.content || '') + '</span>' +
                        (dt ? (' <span class="muted">(' + esc(dt) + ')</span>') : '') + '</li>';
                }).join('') + '</ul></details>';
        }
        html += '<article class="wcard profile-fact' + (f.category === '禁忌' ? ' taboo' : '') +
            (f.is_expired ? ' expired' : '') +
            '"' + delayFn() + ' data-fact-id="' + esc(String(f.id)) + '">' +
            '<div class="wc-name">' + esc(f.subject || f.category) + expTag + '</div>' +
            '<p>' + esc(f.content || '') + '</p>' +
            '<p class="muted profile-src">' + esc(src) + (srcDate ? ' · ' + esc(srcDate) : '') +
            '<span class="attach">' + esc(_profilePersonLabel(f, people)) + '</span>' +
            (f.source_quote ? (' · <a href="#" class="profile-toggle-quote">' + t('profile.show_quote') + '</a>') : '') +
            '</p>' +
            (f.source_quote ? ('<p class="profile-quote muted" hidden>' + esc(f.source_quote) + '</p>') : '') +
            histHtml +
            '<p class="muted"><a href="#" class="profile-edit-fact">' + t('profile.edit') + '</a> · ' +
            '<a href="#" class="profile-void-fact">' + t('profile.void') + '</a>' +
            (f.source_type === 'manual' ? (' · <a href="#" class="profile-del-fact">' + t('profile.delete') + '</a>') : '') +
            ' · <label class="profile-ai-lab"><input type="checkbox" class="profile-ai-vis"' +
            (f.ai_visible ? ' checked' : '') + '> <span class="ai-state" data-on="' +
            esc(t('profile.ai_on')) + '" data-off="' + esc(t('profile.ai_off')) + '"></span> ' +
            t('profile.ai_use') + '</label></p>' +
            '</article>';
    });
    return html;
}

function _profilePendingHtml(items, kind) {
    /** 待确认区：标题 + 分类 chip + 摘要 + 原句（mockup .pending / .pi）。 */
    const pending = (items || []).filter(function (x) { return x.status === '待确认'; });
    if (!pending.length) return '';
    let html = '<div class="profile-pending"><div class="ph">' +
        esc(t('profile.pending', { n: pending.length })) + '</div>';
    pending.forEach(function (f) {
        const idAttr = kind === 'gift'
            ? ('data-gift-id="' + esc(String(f.id)) + '"')
            : ('data-fact-id="' + esc(String(f.id)) + '"');
        const chip = kind === 'gift' ? t('profile.sec.gifts') : (f.category || '');
        const summary = kind === 'gift'
            ? [f.direction, f.item].filter(Boolean).join(' · ')
            : (f.content || f.subject || '');
        html += '<div class="pi" ' + idAttr + '>' +
            '<div class="row"><span class="chip">' + esc(chip) + '</span>' +
            '<span class="sum">' + esc(summary) + '</span>' +
            '<span class="acts"><a href="#" class="profile-confirm-' + kind + '">' + t('profile.confirm') + '</a>' +
            ' · <a href="#" class="profile-void-' + kind + '">' + t('profile.void') + '</a></span></div>' +
            (f.source_quote ? ('<div class="pq">' + esc(f.source_quote) + '</div>') : '') +
            '</div>';
    });
    html += '</div>';
    return html;
}

function renderProfileCircleSection(cid, factsPayload, people, delayFn, mailboxBound) {
    /** 「人物圈」区块 HTML。 */
    const avail = !!(factsPayload && factsPayload.available);
    const items = avail ? (factsPayload.items || []) : [];
    const confirmed = items.filter(function (f) {
        return f.status === '已确认' && _PROFILE_CIRCLE_CATS.indexOf(f.category) >= 0;
    });
    // 按挂人分组：primary → contact id → none
    confirmed.sort(function (a, b) {
        const ra = a.attach_to === 'primary' ? 0 : (a.attach_to === 'contact' ? 1 : 2);
        const rb = b.attach_to === 'primary' ? 0 : (b.attach_to === 'contact' ? 1 : 2);
        if (ra !== rb) return ra - rb;
        return (a.contact_id || 0) - (b.contact_id || 0);
    });
    let html = '<div class="wsec profile-circle" data-cid="' + cid + '"><div class="wsec-head"><h4>' +
        t('profile.circle') + '</h4><span class="ddline" aria-hidden="true"></span>' +
        '<span class="sec-acts">' +
        '<button type="button" class="btn-xs profile-add-fact" data-cats="circle">' + t('profile.add') + '</button>' +
        '<button type="button" class="btn-xs profile-extract-chat">' + t('profile.extract_chat') + '</button>' +
        (mailboxBound ? ('<button type="button" class="btn-xs profile-extract-email">' + t('profile.extract_email') + '</button>') : '') +
        '</span>' +
        '<span class="cnt">CIRCLE · ' + confirmed.length + '</span></div>';
    html += '<div class="wgrid">';
    if (!avail) {
        html += '<div class="wall-empty"' + delayFn() + '>' + t('profile.restart') + '</div>';
    } else if (!confirmed.length) {
        html += '<div class="wall-empty"' + delayFn() + '>' + t('profile.empty_circle') + '</div>';
    } else {
        // 按分类分组渲染（家庭 / 其他供应商或竞品），保持 mockup 的分区顺序
        _PROFILE_CIRCLE_CATS.forEach(function (cat) {
            const list = confirmed.filter(function (f) { return f.category === cat; });
            if (!list.length) return;
            html += _profileSecLbl(cat) + _profileFactCardsHtml(list, people, delayFn);
        });
    }
    html += '</div>';
    if (avail) html += _profilePendingHtml(items.filter(function (f) {
        return _PROFILE_CIRCLE_CATS.indexOf(f.category) >= 0;
    }), 'fact');
    html += '</div>';
    return html;
}

function renderProfilePrefsSection(cid, factsPayload, giftsPayload, people, delayFn, mailboxBound) {
    /** 「喜好禁忌与往来」区块 HTML。 */
    const fAvail = !!(factsPayload && factsPayload.available);
    const gAvail = !!(giftsPayload && giftsPayload.available);
    const facts = fAvail ? (factsPayload.items || []) : [];
    const termHistory = fAvail ? (factsPayload.term_history || []) : [];
    const gifts = gAvail ? (giftsPayload.items || []) : [];
    const confirmedFacts = facts.filter(function (f) {
        return f.status === '已确认' && _PROFILE_PREFS_CATS.indexOf(f.category) >= 0;
    });
    const confirmedGifts = gifts.filter(function (g) { return g.status === '已确认'; });
    const n = confirmedFacts.length + confirmedGifts.length;
    let html = '<div class="wsec profile-prefs" data-cid="' + cid + '"><div class="wsec-head"><h4>' +
        t('profile.prefs') + '</h4><span class="ddline" aria-hidden="true"></span>' +
        '<span class="sec-acts">' +
        '<button type="button" class="btn-xs profile-add-fact" data-cats="prefs">' + t('profile.add') + '</button>' +
        '<button type="button" class="btn-xs profile-add-gift">' + t('profile.add_gift') + '</button>' +
        '<button type="button" class="btn-xs profile-extract-chat">' + t('profile.extract_chat') + '</button>' +
        (mailboxBound ? ('<button type="button" class="btn-xs profile-extract-email">' + t('profile.extract_email') + '</button>') : '') +
        '</span>' +
        '<span class="cnt">PREFS · ' + n + '</span></div>';
    // 决策 #17：客户详情页事实区待确认条目置顶并高亮（含原话出处）
    const pendingPrefsHtml = fAvail ? _profilePendingHtml(facts.filter(function (f) {
        return _PROFILE_PREFS_CATS.indexOf(f.category) >= 0;
    }), 'fact') : '';
    if (pendingPrefsHtml) {
        html += pendingPrefsHtml.replace('class="profile-pending"', 'class="profile-pending top-highlight"');
    }
    html += '<div class="wgrid">';
    if (!fAvail && !gAvail) {
        html += '<div class="wall-empty"' + delayFn() + '>' + t('profile.restart') + '</div>';
    } else if (!n && !pendingPrefsHtml) {
        html += '<div class="wall-empty"' + delayFn() + '>' + t('profile.empty_prefs') + '</div>';
    } else if (n) {
        // 事实按 交易条款 / 喜好 / 禁忌 / 重要日期 分组；礼物单独成组
        _PROFILE_PREFS_CATS.forEach(function (cat) {
            const list = confirmedFacts.filter(function (f) { return f.category === cat; });
            if (!list.length) return;
            html += _profileSecLbl(cat) + _profileFactCardsHtml(list, people, delayFn, termHistory);
        });
        if (confirmedGifts.length) html += _profileSecLbl('礼物往来');
        confirmedGifts.forEach(function (g) {
            _profileCacheItem('gift', g);
            const isAsk = g.direction === '客户索要';
            const gDate = _profileSourceDate(g);
            // 金额：有值才显示「≈ 币种 数字」，与 mockup 的 .g-meta 第一格一致
            let gAmt = '';
            if (g.approx_value != null && g.approx_value !== '') {
                const num = Number(g.approx_value);
                gAmt = isNaN(num) ? String(g.approx_value) : num.toLocaleString('en-US');
                gAmt = '≈ ' + (g.currency || '—') + ' ' + gAmt;
            }
            const gMeta = [gAmt, g.gift_date || '', g.occasion || ''].filter(Boolean);
            html += '<article class="wcard profile-gift' + (isAsk ? ' solicit' : '') + '"' + delayFn() + ' data-gift-id="' + esc(String(g.id)) + '">' +
                '<div class="wc-name">' + (isAsk
                    ? ('⚠ ' + t('profile.ask') + ' · ' + esc(g.item || ''))
                    : ('<span class="g-dir">' + esc(g.direction || '') + '</span> ' + esc(g.item || ''))) +
                '</div>' +
                (gMeta.length
                    ? ('<div class="g-meta muted">' + gMeta.map(function (m) {
                        return '<span>' + esc(m) + '</span>';
                    }).join('') + '</div>')
                    : '') +
                (isAsk ? ('<div class="solicit-note">' + t('profile.solicit_note') + '</div>') : '') +
                '<p class="muted profile-src">' + esc(_profileSourceLabel(g)) +
                (gDate ? ' · ' + esc(gDate) : '') +
                '<span class="attach">' + esc(_profilePersonLabel(g, people)) + '</span>' +
                (g.source_quote ? (' · <a href="#" class="profile-toggle-quote">' + t('profile.show_quote') + '</a>') : '') +
                '</p>' +
                (g.source_quote ? ('<p class="profile-quote muted" hidden>' + esc(g.source_quote) + '</p>') : '') +
                '<p class="muted"><a href="#" class="profile-edit-gift">' + t('profile.edit') + '</a> · ' +
                '<a href="#" class="profile-void-gift">' + t('profile.void') + '</a>' +
                (g.source_type === 'manual' ? (' · <a href="#" class="profile-del-gift">' + t('profile.delete') + '</a>') : '') +
                ' · <span class="muted">敏感往来不发送给 AI</span>' +
                '</p></article>';
        });
    }
    html += '</div>';
    if (gAvail) html += _profilePendingHtml(gifts, 'gift');
    html += '<div class="profile-decisions-box" data-cid="' + esc(String(cid)) + '" style="margin-top:16px;padding-top:12px;border-top:1px dashed var(--line-strong);">' +
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">' +
        '<h4 style="margin:0;font-size:13px;">历史业务结论</h4>' +
        '<input type="search" class="profile-decisions-q" placeholder="搜索结论关键词…" style="max-width:200px;font-size:12px;padding:3px 8px;">' +
        '</div>' +
        '<div class="profile-decisions-list"><span class="muted" style="font-size:12px;">加载中…</span></div>' +
        '</div>';
    html += '</div>';
    return html;
}

/** M8：渲染并绑定客户画像页「历史业务结论」区块（支持中文实时搜索、展开原话与作废）。 */
async function _loadCustomerDecisionsSection(cid, root, query) {
    if (!root) return;
    const box = root.querySelector('.profile-decisions-box');
    const listEl = box ? box.querySelector('.profile-decisions-list') : null;
    if (!box || !listEl) return;
    const q = String(query || '').trim();
    const url = '/api/trade/customers/' + Number(cid) + '/decisions?status=visible' + (q ? ('&q=' + encodeURIComponent(q)) : '');
    const res = await api('GET', url, null, undefined, { silent: true });
    if (!res || res.available === false) {
        box.style.display = 'none';
        return;
    }
    const items = Array.isArray(res.items) ? res.items : [];
    if (!items.length) {
        listEl.innerHTML = '<p class="muted" style="font-size:12px;margin:4px 0;">' +
            (q ? '未找到匹配的历史结论' : '暂无已沉淀的历史业务结论（聊天与邮件敲定关键结论后自动记录）') + '</p>';
        return;
    }
    const pendingCount = items.filter(function (d) { return d.status === '待确认'; }).length;
    const bulkHtml = pendingCount >= 2
        ? ('<div style="margin:0 0 8px;font-size:12px;display:flex;align-items:center;justify-content:space-between;">' +
            '<span class="muted">有 ' + esc(String(pendingCount)) + ' 条待确认结论（确认后才提供给 AI 参考）</span>' +
            '<a href="#" class="pd-confirm-all">全部确认</a></div>')
        : '';
    listEl.innerHTML = bulkHtml + items.map(function (d) {
        const dt = String(d.happened_at || d.created_at || '').slice(0, 10);
        const srcTag = d.source_type === 'email' ? '邮件' : '对话';
        const isPending = d.status === '待确认';
        return '<article class="wcard profile-decision-card" data-decision-id="' + esc(String(d.id)) + '" style="margin-bottom:6px;padding:8px 10px;">' +
            '<div style="font-size:13px;font-weight:500;">' +
            (isPending ? '<span class="badge" style="margin-right:6px;font-size:11px;">待确认</span>' : '') +
            esc(d.summary || '') + '</div>' +
            '<p class="muted" style="font-size:11px;margin:4px 0 0;">' + esc(srcTag) + (dt ? (' · ' + esc(dt)) : '') +
            (d.source_quote ? ' · <a href="#" class="pd-toggle-quote">原话</a>' : '') +
            (isPending ? ' · <a href="#" class="pd-confirm">确认</a>' : '') +
            ' · <a href="#" class="pd-void">作废</a></p>' +
            (d.source_quote ? ('<p class="pd-quote muted" hidden style="font-size:11px;margin:4px 0 0;">' + esc(d.source_quote) + '</p>') : '') +
            '</article>';
    }).join('');
    const confirmAllBtn = listEl.querySelector('.pd-confirm-all');
    if (confirmAllBtn) {
        confirmAllBtn.addEventListener('click', async function (e) {
            e.preventDefault();
            const r = await api('POST', '/api/trade/customers/' + Number(cid) + '/decisions/confirm-pending');
            if (r) _loadCustomerDecisionsSection(cid, root, box.querySelector('.profile-decisions-q')?.value || '');
        });
    }
    listEl.querySelectorAll('.pd-toggle-quote').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            const qEl = a.closest('.profile-decision-card')?.querySelector('.pd-quote');
            if (qEl) qEl.hidden = !qEl.hidden;
        });
    });
    listEl.querySelectorAll('.pd-confirm').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const card = a.closest('.profile-decision-card');
            const did = Number(card?.dataset.decisionId || 0);
            if (!did) return;
            const r = await api('POST', '/api/trade/customers/' + Number(cid) + '/decisions/' + did + '/confirm');
            if (r) _loadCustomerDecisionsSection(cid, root, box.querySelector('.profile-decisions-q')?.value || '');
        });
    });
    listEl.querySelectorAll('.pd-void').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const card = a.closest('.profile-decision-card');
            const did = Number(card?.dataset.decisionId || 0);
            if (!did) return;
            const r = await api('POST', '/api/trade/customers/' + Number(cid) + '/decisions/' + did + '/void');
            if (r) _loadCustomerDecisionsSection(cid, root, box.querySelector('.profile-decisions-q')?.value || '');
        });
    });
}

async function _refreshProfileSections(cid, root, people, mailboxBound) {
    /** 只刷新两张画像区块，不整墙重载（确认/作废/编辑后调用）。 */
    if (!root) return;
    const [factsRes, giftsRes] = await Promise.all([
        api('GET', `/api/trade/customers/${cid}/facts`),
        api('GET', `/api/trade/customers/${cid}/gifts`),
    ]);
    // 两个都失败时保留现状（api() 已 toast），不要把区块替换成「重启后可用」
    if (!factsRes && !giftsRes) return;
    const factsPayload = (factsRes && typeof factsRes === 'object')
        ? factsRes : { available: false, items: [] };
    const giftsPayload = (giftsRes && typeof giftsRes === 'object')
        ? giftsRes : { available: false, items: [] };
    const noDelay = function () { return ''; };
    // 确认/作废后同步顶栏统计
    _setProfileStatus(factsPayload, giftsPayload);
    const circle = root.querySelector('.profile-circle');
    const prefs = root.querySelector('.profile-prefs');
    if (circle) {
        circle.outerHTML = renderProfileCircleSection(cid, factsPayload, people || [], noDelay, mailboxBound);
    }
    if (prefs) {
        prefs.outerHTML = renderProfilePrefsSection(
            cid, factsPayload, giftsPayload, people || [], noDelay, mailboxBound
        );
    }
    _bindProfileCardActions(cid, root, mailboxBound, function () {
        return _refreshProfileSections(cid, root, people, mailboxBound);
    }, people);
}

function _bindProfileCardActions(cid, root, mailboxBound, refreshFn, people) {
    /** 绑定画像卡上的确认/作废/提取及 M8 历史结论搜索操作。 */
    if (!root) return;
    // M8：在客户墙、画像页与局部刷新三处入口统一加载历史业务结论并绑定中文实时搜索
    const decInput = root.querySelector('.profile-decisions-q');
    if (decInput && !decInput._pdBound) {
        decInput._pdBound = true;
        let _pdTimer = null;
        decInput.addEventListener('input', function () {
            clearTimeout(_pdTimer);
            _pdTimer = setTimeout(function () {
                _loadCustomerDecisionsSection(cid, root, decInput.value);
            }, 200);
        });
    }
    if (root.querySelector('.profile-decisions-box')) {
        _loadCustomerDecisionsSection(cid, root, decInput ? decInput.value : '');
    }
    root.querySelectorAll('.profile-toggle-quote').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            const q = a.closest('.wcard')?.querySelector('.profile-quote');
            if (q) q.hidden = !q.hidden;
        });
    });
    root.querySelectorAll('.profile-edit-fact').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            const id = a.closest('[data-fact-id]')?.getAttribute('data-fact-id');
            const item = _PROFILE_ITEM_CACHE['fact:' + id];
            if (!item) return;
            _showProfileFactModal(cid, _PROFILE_ALL_CATS, {
                item: item, people: people, onSaved: refresh,
            });
        });
    });
    root.querySelectorAll('.profile-edit-gift').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            const id = a.closest('[data-gift-id]')?.getAttribute('data-gift-id');
            const item = _PROFILE_ITEM_CACHE['gift:' + id];
            if (!item) return;
            _showProfileGiftModal(cid, {
                item: item, people: people, onSaved: refresh,
            });
        });
    });
    async function refresh() {
        if (typeof refreshFn === 'function') refreshFn();
        else openCustomerWall(cid);
    }
    root.querySelectorAll('.profile-confirm-fact').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const id = a.closest('[data-fact-id]')?.getAttribute('data-fact-id');
            if (!id) return;
            const r = await api('POST', `/api/trade/customers/${cid}/facts/${id}/confirm`);
            if (r) { toast(t('profile.confirmed')); refresh(); }
        });
    });
    root.querySelectorAll('.profile-void-fact').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const id = a.closest('[data-fact-id]')?.getAttribute('data-fact-id');
            if (!id) return;
            const r = await api('POST', `/api/trade/customers/${cid}/facts/${id}/void`);
            if (r) refresh();
        });
    });
    root.querySelectorAll('.profile-del-fact').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            if (!confirm(t('profile.delete_confirm'))) return;
            const id = a.closest('[data-fact-id]')?.getAttribute('data-fact-id');
            if (!id) return;
            const r = await api('DELETE', `/api/trade/customers/${cid}/facts/${id}`);
            if (r) refresh();
        });
    });
    root.querySelectorAll('.profile-ai-vis').forEach(function (inp) {
        inp.addEventListener('change', async function () {
            const id = inp.closest('[data-fact-id]')?.getAttribute('data-fact-id');
            if (!id) return;
            await api('PUT', `/api/trade/customers/${cid}/facts/${id}`, { ai_visible: inp.checked ? 1 : 0 });
        });
    });
    root.querySelectorAll('.profile-confirm-gift').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const id = a.closest('[data-gift-id]')?.getAttribute('data-gift-id');
            if (!id) return;
            const r = await api('POST', `/api/trade/customers/${cid}/gifts/${id}/confirm`);
            if (r) { toast(t('profile.confirmed')); refresh(); }
        });
    });
    root.querySelectorAll('.profile-void-gift').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const id = a.closest('[data-gift-id]')?.getAttribute('data-gift-id');
            if (!id) return;
            const r = await api('POST', `/api/trade/customers/${cid}/gifts/${id}/void`);
            if (r) refresh();
        });
    });
    root.querySelectorAll('.profile-del-gift').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            if (!confirm(t('profile.delete_confirm'))) return;
            const id = a.closest('[data-gift-id]')?.getAttribute('data-gift-id');
            if (!id) return;
            const r = await api('DELETE', `/api/trade/customers/${cid}/gifts/${id}`);
            if (r) refresh();
        });
    });
    root.querySelectorAll('.profile-ai-vis-gift').forEach(function (inp) {
        inp.addEventListener('change', async function () {
            const id = inp.closest('[data-gift-id]')?.getAttribute('data-gift-id');
            if (!id) return;
            await api('PUT', `/api/trade/customers/${cid}/gifts/${id}`, { ai_visible: inp.checked ? 1 : 0 });
        });
    });
    root.querySelectorAll('.profile-extract-chat').forEach(function (btn) {
        btn.addEventListener('click', async function () {
            btn.disabled = true;
            var restore = (typeof TradeWait !== 'undefined') ? TradeWait.inline(btn, {en: 'EXTRACTING', zh: 'AI 提取中'}) : null;
            let r = null;
            try {
                r = await api('POST', `/api/trade/customers/${cid}/facts/extract`, { source: 'chat', limit: 20 });
            } finally {
                if (restore) restore();
                btn.disabled = false;
            }
            if (!r) return;
            toast(t('profile.extract_done', {
                f: r.added_facts || 0, g: r.added_gifts || 0, d: r.dropped_invalid || 0,
            }));
            refresh();
        });
    });
    root.querySelectorAll('.profile-extract-email').forEach(function (btn) {
        btn.addEventListener('click', async function () {
            btn.disabled = true;
            var restore = (typeof TradeWait !== 'undefined') ? TradeWait.inline(btn, {en: 'EXTRACTING', zh: 'AI 提取中'}) : null;
            let r = null;
            try {
                r = await api('POST', `/api/trade/customers/${cid}/facts/extract`, { source: 'email', limit: 20 });
            } finally {
                if (restore) restore();
                btn.disabled = false;
            }
            if (!r) return;
            toast(t('profile.extract_done', {
                f: r.added_facts || 0, g: r.added_gifts || 0, d: r.dropped_invalid || 0,
            }));
            refresh();
        });
    });
    root.querySelectorAll('.profile-add-fact').forEach(function (btn) {
        btn.addEventListener('click', function () {
            const mode = btn.getAttribute('data-cats') || 'prefs';
            const cats = mode === 'circle' ? _PROFILE_CIRCLE_CATS : _PROFILE_PREFS_CATS;
            _showProfileFactModal(cid, cats, { people: people, onSaved: refresh });
        });
    });
    root.querySelectorAll('.profile-add-gift').forEach(function (btn) {
        btn.addEventListener('click', function () {
            _showProfileGiftModal(cid, { people: people, onSaved: refresh });
        });
    });
}

function _showProfileFactModal(cid, cats, opts) {
    /** 添加 / 编辑事实弹窗：分类、对象、内容 + 挂到下拉。 */
    const o = opts || {};
    const item = o.item || null;
    const people = o.people || [];
    const onSaved = typeof o.onSaved === 'function'
        ? o.onSaved : function () { openCustomerWall(cid); };
    document.querySelectorAll('.profile-modal-backdrop').forEach(function (el) { el.remove(); });
    const catList = [];
    (cats || []).forEach(function (c) { if (catList.indexOf(c) < 0) catList.push(c); });
    if (item && item.category && catList.indexOf(item.category) < 0) catList.push(item.category);
    const curCat = (item && item.category) || catList[0] || '喜好';
    const curSlot = (item && item.slot) ? String(item.slot) : '';
    // P2-11：交易条款 9 个固定槽位，保留空值「其他/自定义」以不阻断非标条款录入
    const _TRADE_SLOT_OPTIONS = [
        ['', '其他 / 自定义（无固定槽位）'],
        ['payment_terms', '付款方式'],
        ['incoterm', '贸易术语'],
        ['lead_time', '交期'],
        ['port_of_loading', '装运港'],
        ['destination_port', '目的港'],
        ['target_price', '目标价'],
        ['moq', '起订量'],
        ['packaging', '包装/唛头'],
        ['certification', '认证要求'],
    ];
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop profile-modal-backdrop';
    backdrop.style.cssText = 'display:flex;position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:9999;align-items:center;justify-content:center;';
    backdrop.innerHTML =
        '<div class="modal" style="max-width:460px;width:92%;background:var(--bg);padding:16px;border:1px solid var(--line-strong);">' +
        '<h3 style="margin:0 0 12px;">' + esc(item ? t('profile.edit_fact') : t('profile.add_fact')) + '</h3>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.category')) +
        '<select id="pf-category" style="width:100%;margin-top:2px;">' +
        catList.map(function (c) {
            return '<option value="' + esc(c) + '"' + (c === curCat ? ' selected' : '') + '>' +
                esc(c) + '</option>';
        }).join('') + '</select></label>' +
        '<label id="pf-slot-wrap" style="display:' + (curCat === '交易条款' ? 'block' : 'none') + ';font-size:12px;margin-bottom:6px;">条款槽位' +
        '<select id="pf-slot" style="width:100%;margin-top:2px;">' +
        _TRADE_SLOT_OPTIONS.map(function (pair) {
            return '<option value="' + esc(pair[0]) + '"' + (pair[0] === curSlot ? ' selected' : '') + '>' +
                esc(pair[1]) + '</option>';
        }).join('') + '</select></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.subject')) +
        '<input id="pf-subject" maxlength="50" style="width:100%;margin-top:2px;" value="' +
        esc((item && item.subject) || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.content')) +
        '<textarea id="pf-content" maxlength="500" style="width:100%;margin-top:2px;min-height:80px;">' +
        esc((item && item.content) || '') + '</textarea></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.attach')) +
        _profileAttachSelectHtml('pf-attach', people, _profileAttachValue(item)) + '</label>' +
        '<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">' +
        '<button type="button" id="pf-cancel">' + esc(t('btn.cancel')) + '</button>' +
        '<button type="button" class="primary" id="pf-save">' + esc(t('btn.save')) + '</button>' +
        '</div></div>';
    document.body.appendChild(backdrop);
    const catSel = backdrop.querySelector('#pf-category');
    const slotWrap = backdrop.querySelector('#pf-slot-wrap');
    const slotSel = backdrop.querySelector('#pf-slot');
    const subjInp = backdrop.querySelector('#pf-subject');
    if (catSel && slotWrap) {
        catSel.addEventListener('change', function () {
            slotWrap.style.display = catSel.value === '交易条款' ? 'block' : 'none';
        });
    }
    if (slotSel && subjInp) {
        slotSel.addEventListener('change', function () {
            if (!subjInp.value.trim() && slotSel.value) {
                const hit = _TRADE_SLOT_OPTIONS.find(function (p) { return p[0] === slotSel.value; });
                if (hit) subjInp.value = hit[1];
            }
        });
    }
    backdrop.querySelector('#pf-cancel').addEventListener('click', function () { backdrop.remove(); });
    backdrop.addEventListener('click', function (e) {
        if (e.target === backdrop) backdrop.remove();
    });
    backdrop.querySelector('#pf-save').addEventListener('click', async function () {
        const chosenCat = backdrop.querySelector('#pf-category').value;
        const body = Object.assign({
            category: chosenCat,
            slot: chosenCat === '交易条款' ? (backdrop.querySelector('#pf-slot')?.value || '') : '',
            subject: (backdrop.querySelector('#pf-subject').value || '').trim(),
            content: (backdrop.querySelector('#pf-content').value || '').trim(),
        }, _profileAttachBody(backdrop.querySelector('#pf-attach').value));
        if (!body.content) {
            toast(t('profile.content_required'));
            return;
        }
        const r = item
            ? await api('PUT', `/api/trade/customers/${cid}/facts/${item.id}`, body)
            : await api('POST', `/api/trade/customers/${cid}/facts`, body);
        if (!r) return;
        backdrop.remove();
        toast(t('profile.saved'));
        onSaved();
    });
}

function _showProfileGiftModal(cid, opts) {
    /** 添加 / 编辑礼物弹窗：方向、物品、金额、币种、日期、场合、备注 + 挂到下拉。 */
    const o = opts || {};
    const item = o.item || null;
    const people = o.people || [];
    const onSaved = typeof o.onSaved === 'function'
        ? o.onSaved : function () { openCustomerWall(cid); };
    document.querySelectorAll('.profile-modal-backdrop').forEach(function (el) { el.remove(); });
    const curDir = (item && item.direction) || _PROFILE_GIFT_DIRECTIONS[0];
    const curVal = (item && item.approx_value != null) ? String(item.approx_value) : '';
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop profile-modal-backdrop';
    backdrop.style.cssText = 'display:flex;position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:9999;align-items:center;justify-content:center;';
    backdrop.innerHTML =
        '<div class="modal" style="max-width:460px;width:92%;background:var(--bg);padding:16px;border:1px solid var(--line-strong);">' +
        '<h3 style="margin:0 0 12px;">' + esc(item ? t('profile.gift_edit_title') : t('profile.gift_add_title')) + '</h3>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.direction')) +
        '<select id="pg-direction" style="width:100%;margin-top:2px;">' +
        _PROFILE_GIFT_DIRECTIONS.map(function (d) {
            return '<option value="' + esc(d) + '"' + (d === curDir ? ' selected' : '') + '>' +
                esc(d) + '</option>';
        }).join('') + '</select></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.item')) +
        '<input id="pg-item" maxlength="200" style="width:100%;margin-top:2px;" value="' +
        esc((item && item.item) || '') + '" /></label>' +
        '<div style="display:flex;gap:8px;">' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;flex:1;">' + esc(t('profile.approx_value')) +
        '<input id="pg-value" type="number" min="0" step="0.01" style="width:100%;margin-top:2px;" value="' +
        esc(curVal) + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;width:110px;">' + esc(t('profile.currency')) +
        '<input id="pg-currency" maxlength="3" placeholder="USD" style="width:100%;margin-top:2px;" value="' +
        esc((item && item.currency) || '') + '" /></label></div>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.gift_date')) +
        '<input id="pg-date" type="date" style="width:100%;margin-top:2px;" value="' +
        esc((item && item.gift_date) || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.occasion')) +
        '<input id="pg-occasion" maxlength="100" style="width:100%;margin-top:2px;" value="' +
        esc((item && item.occasion) || '') + '" /></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.note')) +
        '<textarea id="pg-note" maxlength="500" style="width:100%;margin-top:2px;min-height:60px;">' +
        esc((item && item.note) || '') + '</textarea></label>' +
        '<label style="display:block;font-size:12px;margin-bottom:6px;">' + esc(t('profile.attach')) +
        _profileAttachSelectHtml('pg-attach', people, _profileAttachValue(item)) + '</label>' +
        '<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">' +
        '<button type="button" id="pg-cancel">' + esc(t('btn.cancel')) + '</button>' +
        '<button type="button" class="primary" id="pg-save">' + esc(t('btn.save')) + '</button>' +
        '</div></div>';
    document.body.appendChild(backdrop);
    backdrop.querySelector('#pg-cancel').addEventListener('click', function () { backdrop.remove(); });
    backdrop.addEventListener('click', function (e) {
        if (e.target === backdrop) backdrop.remove();
    });
    backdrop.querySelector('#pg-save').addEventListener('click', async function () {
        const rawVal = (backdrop.querySelector('#pg-value').value || '').trim();
        let approx = null;
        if (rawVal) {
            approx = Number(rawVal);
            if (!isFinite(approx) || approx < 0) {
                toast(t('profile.invalid_amount'));
                return;
            }
        }
        const body = Object.assign({
            direction: backdrop.querySelector('#pg-direction').value,
            item: (backdrop.querySelector('#pg-item').value || '').trim(),
            approx_value: approx,
            currency: (backdrop.querySelector('#pg-currency').value || '').trim().toUpperCase(),
            gift_date: (backdrop.querySelector('#pg-date').value || '').trim(),
            occasion: (backdrop.querySelector('#pg-occasion').value || '').trim(),
            note: (backdrop.querySelector('#pg-note').value || '').trim(),
        }, _profileAttachBody(backdrop.querySelector('#pg-attach').value));
        if (!body.item) {
            toast(t('profile.item_required'));
            return;
        }
        const r = item
            ? await api('PUT', `/api/trade/customers/${cid}/gifts/${item.id}`, body)
            : await api('POST', `/api/trade/customers/${cid}/gifts`, body);
        if (!r) return;
        backdrop.remove();
        toast(t('profile.saved'));
        onSaved();
    });
}

// ── W12 独立画像页 ──────────────────────────────────────────────────────────

let _profileEscHandler = null;

function closeCustomerProfile() {
    /** 关闭画像页，回到卡片墙。 */
    const panel = $('customer-profile');
    if (!panel) return;
    panel.classList.remove('open');
    panel.setAttribute('inert', '');
    panel.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('profile-open');
    // 画像页关闭：等待状态重新接管顶栏（画像页 > 等待 > 轮播）
    if (typeof TradeWaitStatus !== 'undefined') TradeWaitStatus.refresh();
    // 恢复打开前的顶栏标题
    const tt = document.getElementById('app-top-title');
    const tl = document.getElementById('app-top-lbl');
    if (tt && tl && panel._prevTop) {
        tt.textContent = panel._prevTop.t;
        tl.textContent = panel._prevTop.l;
        panel._prevTop = null;
    }
    if (_profileEscHandler) {
        document.removeEventListener('keydown', _profileEscHandler);
        _profileEscHandler = null;
    }
}

function _profileStatusText(factsPayload, giftsPayload) {
    /** 画像页顶栏统计：已确认 / 待确认 / 索要（索要仅本机）。 */
    const facts = (factsPayload && factsPayload.items) || [];
    const gifts = (giftsPayload && giftsPayload.items) || [];
    const confirmed = facts.filter(function (f) { return f.status === '已确认'; }).length +
        gifts.filter(function (g) { return g.status === '已确认'; }).length;
    const pending = facts.filter(function (f) { return f.status === '待确认'; }).length +
        gifts.filter(function (g) { return g.status === '待确认'; }).length;
    const asked = gifts.filter(function (g) { return g.direction === '客户索要'; }).length;
    return currentLang === 'en'
        ? ('Confirmed ' + confirmed + ' · Pending ' + pending + ' · Asked ' + asked + ' (local only)')
        : ('已确认 ' + confirmed + ' · 待确认 ' + pending + ' · 索要 ' + asked + ' 仅本机');
}

function _setProfileStatus(factsPayload, giftsPayload) {
    const el = document.getElementById('app-top-status');
    if (el) el.textContent = _profileStatusText(factsPayload, giftsPayload);
}

async function openCustomerProfile(cid) {
    /** W12：独立画像页（两栏 dossier；窄屏单列）。 */
    const panel = $('customer-profile');
    if (!panel) return;
    const [ov, factsRes, giftsRes, mailboxRes] = await Promise.all([
        api('GET', `/api/trade/customers/${cid}/overview`),
        api('GET', `/api/trade/customers/${cid}/facts`),
        api('GET', `/api/trade/customers/${cid}/gifts`),
        api('GET', '/api/trade/mailboxes'),
    ]);
    if (!ov || !ov.customer) {
        toast(currentLang === 'en' ? 'Failed to load profile' : '加载客户画像失败');
        return;
    }
    const c = ov.customer;
    const e1 = _parseExtra1(c);
    const people = ov.people || [];
    const mailboxBound = (Array.isArray(mailboxRes) ? mailboxRes : []).length > 0;
    const factsPayload = (factsRes && typeof factsRes === 'object') ? factsRes : { available: false, items: [] };
    const giftsPayload = (giftsRes && typeof giftsRes === 'object') ? giftsRes : { available: false, items: [] };
    let seq = 0;
    function delay() { return ' style="animation-delay:' + ((seq++) * 0.05).toFixed(2) + 's"'; }

    // people-strip（s4：人物卡，带 ASSET·职能 标签 / 职务 / 邮箱电话 / 编辑删除）
    let strip = '<div class="profile-people">';
    people.forEach(function (p) {
        const isPrimary = !!p.is_primary || p.id == null;
        const ini = String(p.name || '?').trim().slice(0, 2).toUpperCase();
        const role = [(p.title || '').trim(), (p.responsibility || '').trim()].filter(Boolean).join(' · ') || p.function || '';
        const fn = p.function || (isPrimary
            ? (currentLang === 'en' ? 'Decision maker' : '决策人')
            : (currentLang === 'en' ? 'Other' : '其他'));
        const acts = isPrimary
            ? '<a href="#" class="lnk pf-edit-primary">' + t('contacts.edit') + '</a>'
            : ('<a href="#" class="lnk pf-edit-contact" data-id="' + esc(String(p.id)) + '">' + t('contacts.edit') + '</a>' +
                '<a href="#" class="lnk pf-del-contact" data-id="' + esc(String(p.id)) + '" data-name="' + esc(p.name || '') + '">' + t('contacts.delete') + '</a>');
        const kv = [];
        if (p.email) kv.push('<span class="k">EMAIL</span><span class="v mono">' + esc(p.email) + '</span>');
        const phone = [p.phone, p.whatsapp ? 'WA ' + p.whatsapp : '', p.wechat ? 'WeChat ' + p.wechat : ''].filter(Boolean).join(' · ');
        if (phone) kv.push('<span class="k">PHONE</span><span class="v mono">' + esc(phone) + '</span>');
        strip += '<div class="pf-card" data-contact-id="' + (p.id != null ? esc(String(p.id)) : '') + '">' +
            '<span class="p-tag' + (isPrimary ? '' : ' o') + '">ASSET · ' + esc(fn) + '</span>' +
            '<div class="row1"><span class="avatar">' + esc(ini) + '</span><div>' +
            '<div class="nm">' + esc(p.name || '') + (isPrimary ? '<span class="zhu">主</span>' : '') + '</div>' +
            '<div class="role">' + esc(role) + '</div></div>' +
            '<span class="p-acts">' + acts + '</span></div>' +
            (kv.length ? '<div class="kv">' + kv.join('') + '</div>' : '') +
            '</div>';
    });
    if (!people.length) strip += '<div class="wall-empty">' + t('contacts.empty') + '</div>';
    strip += '</div>';

    const left = renderProfileCircleSection(cid, factsPayload, people, delay, mailboxBound);
    const right = renderProfilePrefsSection(cid, factsPayload, giftsPayload, people, delay, mailboxBound);

    const pfTier = e1.tier ? '<span class="chip on">' + (currentLang === 'en' ? 'TIER ' : '客户分级 ') + esc(String(e1.tier)) + '</span>' : '';
    const pfLocVals = [e1.country, e1.city].filter(Boolean);
    const pfLoc = pfLocVals.length ? '<span class="chip k">' + esc(pfLocVals.join(' · ')) + '</span>' : '';
    const pfBuyer = e1.buyer_type ? '<span class="chip k">' + esc(e1.buyer_type) + '</span>' : '';
    const pfTags = (_parseExtra3(c).tags || []).map(function (tag) {
        return '<span class="chip k">' + esc(tag) + '</span>';
    }).join('');
    const pfStar = '<span class="star' + (c.is_starred ? ' on' : '') + '" role="button" style="cursor:pointer;" title="' +
        (currentLang === 'en' ? 'Toggle star' : '切换星标') + '" data-act="toggleWallStar" data-event="1" data-arg="' + cid + '">★</span>';

    panel.innerHTML =
        '<div class="det">' +
        '<div class="det-head">' +
        '<button type="button" class="wall-back" id="profile-back">' + t('profile.back_wall') + ' <kbd>ESC</kbd></button>' +
        '<div class="subject bracket">' + pfStar +
        '<span class="nm">' + esc(c.name) + '</span>' +
        '<div class="facts2">' + pfTier + pfLoc + pfBuyer + pfTags + '</div>' +
        '</div>' +
        '<button type="button" class="btn-xs profile-extract-chat profile-extract-head">' +
        t('profile.extract_chat') + '</button>' +
        '<button type="button" class="btn-xs btn-danger" id="profile-delete-customer">' +
        (currentLang === 'en' ? 'Delete customer' : '删除客户') + '</button>' +
        '</div>' +
        '<div class="wall-scroll profile-dossier">' + strip +
        '<div class="profile-cols">' + left + right + '</div></div>' +
        '</div>';

    panel.classList.add('open');
    panel.removeAttribute('inert');
    panel.setAttribute('aria-hidden', 'false');
    document.body.classList.add('profile-open');
    $('profile-delete-customer')?.addEventListener('click', function () { openDeleteCustomerModal(cid); });
    // 顶栏状态改为画像统计（fx.js 的状态轮播在 profile-open 时会跳过）
    _setProfileStatus(factsPayload, giftsPayload);
    if (typeof TradeWaitStatus !== 'undefined') TradeWaitStatus.refresh();
    const _pt = document.getElementById('app-top-title');
    const _pl = document.getElementById('app-top-lbl');
    if (_pt && _pl) {
        if (!panel._prevTop) panel._prevTop = { t: _pt.textContent, l: _pl.textContent };
        _pt.textContent = currentLang === 'en' ? 'Profile' : '客户画像';
        _pl.textContent = '/ ASSET DOSSIER';
    }
    // 画像页人物卡：编辑主联系人 / 编辑附加联系人 / 删除附加联系人
    panel.querySelectorAll('.pf-edit-primary').forEach(function (a) {
        a.addEventListener('click', function (e) { e.preventDefault(); showCustomerEditModal(cid); });
    });
    panel.querySelectorAll('.pf-edit-contact').forEach(function (a) {
        a.addEventListener('click', function (e) {
            e.preventDefault();
            const id = parseInt(a.getAttribute('data-id'), 10);
            const person = people.find(function (x) { return x.id === id; });
            _showContactModal(cid, person || { id: id });
        });
    });
    panel.querySelectorAll('.pf-del-contact').forEach(function (a) {
        a.addEventListener('click', async function (e) {
            e.preventDefault();
            const id = parseInt(a.getAttribute('data-id'), 10);
            const nm = a.getAttribute('data-name') || '';
            if (!confirm(t('contacts.delete_confirm').replace('{name}', nm))) return;
            const r = await api('DELETE', '/api/trade/customers/' + cid + '/contacts/' + id);
            if (!r || !r.ok) return;
            toast(t('contacts.deleted'));
            openCustomerProfile(cid);
        });
    });
    $('profile-back')?.addEventListener('click', closeCustomerProfile);
    _bindProfileCardActions(cid, panel, mailboxBound, function () {
        return _refreshProfileSections(cid, panel, people, mailboxBound);
    }, people);
    if (_profileEscHandler) document.removeEventListener('keydown', _profileEscHandler);
    _profileEscHandler = function (e) {
        if (e.key === 'Escape') {
            // 编辑/跟进弹窗打开时让给它们，避免一次 ESC 连关两层
            if (_custEditorOpen()) return;
            e.preventDefault();
            e.stopImmediatePropagation();
            closeCustomerProfile();
        }
    };
    document.addEventListener('keydown', _profileEscHandler);
}

// ══════════════════════ s5 验厂计划 ══════════════════════
let _visitPlans = [];
let _visitCurrent = null;
let _visitCustomerId = null;

/** 从客户详情打开验厂：只显示该客户的计划，并预置 customer_id。 */
function openVisitForCustomer(cid) {
    _visitCustomerId = cid;
    if (typeof viewCache !== 'undefined' && viewCache['visit']) {
        viewCache['visit'].element.remove();
        delete viewCache['visit'];
    }
    navToView('visit', undefined, '验厂计划');
}

async function renderVisitPlansViewInto(container) {
    if (!allCustomers.length) {
        try { allCustomers = (await api('GET', '/api/trade/customers')) || []; } catch (e) { /* 静默 */ }
    }
    const plans = (await api('GET', '/api/trade/visit-plans')) || [];
    const bound = _visitCustomerId;
    const boundName = bound ? ((allCustomers.find(function (c) { return c.id === bound; }) || {}).name || '') : '';
    _visitPlans = (Array.isArray(plans) ? plans : []).filter(function (p) {
        return !bound || Number(p.customer_id) === Number(bound);
    });
    if (!_visitCurrent || !_visitPlans.some(function (p) { return p.id === _visitCurrent.id; })) {
        _visitCurrent = _visitPlans[0] || null;
    }
    container.innerHTML =
        '<div class="visit-page">' +
        '<div class="visit-head">' +
        (bound ? '<button type="button" class="btn" id="visit-back">← ' +
            (currentLang === 'en' ? 'Back to customer' : '返回客户详情') + '</button>' : '') +
        '<h2 class="cust-title">验厂计划<span class="cust-idx">SITE VISIT</span>' +
        (boundName ? '<span class="cust-co">' + esc(boundName) + '</span>' : '') + '</h2>' +
        '<div class="visit-chips" id="visit-chips"></div>' +
        '<div class="visit-actions">' +
        '<button type="button" class="btn" id="visit-suggest">生成建议</button>' +
        '<button type="button" class="btn primary" id="visit-save">保存</button>' +
        '<button type="button" class="btn" id="visit-print-btn">打印 A4</button>' +
        '<button type="button" class="btn" id="visit-mobile">手机长图</button>' +
        '<button type="button" class="btn" id="visit-memo">私密备忘录</button>' +
        '<button type="button" class="btn" id="visit-new">＋ 新建一次来访</button>' +
        '</div></div>' +
        '<div class="visit-grid">' +
        '<div class="vcard"><h4>行程与来访人</h4>' +
        '<label>标题<input id="vp-title" type="text"></label>' +
        '<label>客户<select id="vp-customer"></select></label>' +
        '<label>日期<input id="vp-date" type="date"></label>' +
        '<label>天数<input id="vp-days" type="number" min="1" value="1"></label>' +
        '<label>地点<input id="vp-location" type="text"></label>' +
        '<label>来访人<textarea id="vp-visitors" rows="3"></textarea></label></div>' +
        '<div class="vcard"><h4>日程</h4><textarea id="vp-schedule" rows="8" placeholder="12-08 上午 参观车间…"></textarea></div>' +
        '<div class="vcard"><h4>人员与分工</h4><textarea id="vp-staff" rows="8" placeholder="接待：张三 / 技术：…"></textarea></div>' +
        '<div class="vcard"><h4>访前清单</h4><textarea id="vp-checklist" rows="8"></textarea></div>' +
        '<div class="vcard"><h4>内部风险</h4><textarea id="vp-risks" rows="8"></textarea></div>' +
        '<div class="vcard"><h4>对外说明</h4><textarea id="vp-summary" rows="8"></textarea></div>' +
        '</div></div>';
    _renderVisitChips();
    const custSel = $('vp-customer');
    if (custSel) {
        custSel.innerHTML = '<option value="">— 不关联客户 —</option>' + allCustomers.map(function (c) {
            return '<option value="' + c.id + '">' + esc(c.name) + '</option>';
        }).join('');
    }
    _fillVisitForm();
    // 从客户详情进入：锁定为该客户
    if (custSel && bound) { custSel.value = String(bound); custSel.disabled = true; }
    $('visit-suggest')?.addEventListener('click', function () { fillVisitSuggestions(false); });
    $('visit-save')?.addEventListener('click', saveVisitPlan);
    $('visit-print-btn')?.addEventListener('click', printVisitPlan);
    $('visit-mobile')?.addEventListener('click', openVisitLongImage);
    $('visit-memo')?.addEventListener('click', openCustomerMemo);
    $('visit-new')?.addEventListener('click', function () {
        _visitCurrent = null;
        _fillVisitForm();
        if (bound && $('vp-customer')) $('vp-customer').value = String(bound);
        _renderVisitChips();
        // 新建一次来访同样要带出建议（原先只有首次进入才填）
        if (bound) fillVisitSuggestions(true);
    });
    $('visit-back')?.addEventListener('click', function () {
        if (bound) openCustomerWall(bound);
    });
    // 新计划/空表单：按客户国家自动填入建议（只填空字段，不覆盖已写内容）
    if (bound) fillVisitSuggestions(true);
}

async function fillVisitSuggestions(silent) {
    const cid = _visitCustomerId || (_visitCurrent && _visitCurrent.customer_id) || '';
    const d = await api('GET', '/api/trade/visit-plans/suggest' + (cid ? ('?customer_id=' + cid) : ''));
    if (!d) return;
    let filled = false;
    const fill = function (id, val) {
        const el = $(id);
        if (el && !el.value.trim() && val) { el.value = val; filled = true; }
    };
    fill('vp-checklist', d.checklist);
    fill('vp-summary', d.summary);
    // 风险：空则整段填入；已有内容（旧计划/用户改过）只追加客户档案块，不覆盖
    const riskEl = $('vp-risks');
    if (riskEl) {
        const marker = '【客户档案提醒 · 内部】';
        if (!riskEl.value.trim()) {
            if (d.risks) { riskEl.value = d.risks; filled = true; }
        } else if (Array.isArray(d.profile_notes) && d.profile_notes.length &&
                   riskEl.value.indexOf(marker) === -1) {
            riskEl.value = riskEl.value.replace(/\s+$/, '') + '\n\n' + marker + '\n' + d.profile_notes.join('\n');
            filled = true;
        }
    }
    if (filled && !silent) toast('已填入建议（可自行修改）');
}

function _renderVisitChips() {
    const el = $('visit-chips');
    if (!el) return;
    el.innerHTML = _visitPlans.length
        ? _visitPlans.map(function (p) {
            return '<button type="button" class="visit-chip' + (_visitCurrent && _visitCurrent.id === p.id ? ' on' : '') +
                '" data-act="_visitSelect" data-arg="' + p.id + '">#' + p.id + ' ' + esc(p.visit_date || '') + '</button>';
        }).join('')
        : '<span class="muted">暂无来访计划</span>';
}

function _visitSelect(id) {
    _visitCurrent = _visitPlans.find(function (p) { return p.id === id; }) || null;
    _fillVisitForm();
    _renderVisitChips();
}

function _fillVisitForm() {
    const p = _visitCurrent || {};
    const pay = (p.payload && typeof p.payload === 'object') ? p.payload : {};
    if ($('vp-title')) $('vp-title').value = p.title || '';
    if ($('vp-customer')) $('vp-customer').value = p.customer_id != null ? String(p.customer_id) : '';
    if ($('vp-date')) $('vp-date').value = p.visit_date || '';
    if ($('vp-days')) $('vp-days').value = p.days || 1;
    if ($('vp-location')) $('vp-location').value = p.location || '';
    if ($('vp-visitors')) $('vp-visitors').value = pay.visitors || '';
    if ($('vp-schedule')) $('vp-schedule').value = pay.schedule || '';
    if ($('vp-staff')) $('vp-staff').value = pay.staff || '';
    if ($('vp-checklist')) $('vp-checklist').value = pay.checklist || '';
    if ($('vp-risks')) $('vp-risks').value = pay.risks || '';
    if ($('vp-summary')) $('vp-summary').value = pay.summary || '';
}

function _collectVisitPlan() {
    return {
        title: $('vp-title')?.value.trim() || '',
        customer_id: $('vp-customer')?.value || null,
        visit_date: $('vp-date')?.value || '',
        days: parseInt($('vp-days')?.value, 10) || 1,
        location: $('vp-location')?.value.trim() || '',
        payload: {
            visitors: $('vp-visitors')?.value || '',
            schedule: $('vp-schedule')?.value || '',
            staff: $('vp-staff')?.value || '',
            checklist: $('vp-checklist')?.value || '',
            risks: $('vp-risks')?.value || '',
            summary: $('vp-summary')?.value || '',
        },
    };
}

async function saveVisitPlan() {
    const body = _collectVisitPlan();
    let saved;
    if (_visitCurrent && _visitCurrent.id) {
        saved = await api('PUT', '/api/trade/visit-plans/' + _visitCurrent.id, body);
    } else {
        saved = await api('POST', '/api/trade/visit-plans', body);
    }
    if (!saved) return;
    toast('验厂计划已保存');
    const idx = _visitPlans.findIndex(function (p) { return p.id === saved.id; });
    if (idx >= 0) _visitPlans[idx] = saved; else _visitPlans.unshift(saved);
    _visitCurrent = saved;
    _renderVisitChips();
}

// 家庭成员称谓过滤（审计 P1-F / W13）：分类不可靠，打印/长图前按内容再滤一次。
// 词表与后端 trade/privacy_terms.py 相同；优先从 API 取，失败用内置兜底。
let _V_FAMILY_CJK = ['太太', '妻子', '老婆', '爱人', '丈夫', '老公', '配偶',
    '男朋友', '女朋友', '未婚夫', '未婚妻',
    '儿子', '女儿', '孩子', '宝宝', '小孩', '孙子', '孙女', '孙辈',
    '父母', '爸爸', '妈妈', '父亲', '母亲', '岳父', '岳母', '公公', '婆婆',
    '奶奶', '爷爷', '外公', '外婆', '女婿', '儿媳', '媳妇',
    '侄子', '侄女', '外甥', '外甥女', '叔叔', '阿姨', '舅舅', '姑姑',
    '兄弟', '姐妹', '哥哥', '弟弟', '姐姐', '妹妹',
    '妻', '奥さん', '息子', '家人', '家属'];
// O-新5 / O-新21：「先生/夫人」按所属语境识别，避免「王先生」被当成家庭信息
let _V_SPOUSE_TITLE = /(?:^|[我他她的\s：:，,。；;、和与跟陪])(?:先生|夫人)/;
// S4：「夫 / 娘」只在日语助词或所属语境下才算（避免 工夫/姑娘/老板娘）
let _V_CJK_KIN = /(?:^|[私僕俺彼女我他她前的和与跟陪])\s*(?:夫|娘)(?=$|[はがをにものでもさんですだ妻女\s，。、,\.：:])/;
// 用 [^A-Za-z] 而不是 \b：JS 的 \b 是 ASCII 口径，fiancé / jeune 这类带变音
// 符号的词在 \b 下边界判定不到（S4）。
let _V_FAMILY_EN = /(?:^|[^A-Za-z])(?:spouse|kid|kids|child|children|wife|husband|daughter|father|mother|sister|mom|mum|dad|grandson|granddaughter|grandmother|grandfather|girlfriend|boyfriend|fiancé|fiancée|fiance|fiancee|niece|nephew|in-law|in-laws|in law|esposa|esposo|hijo|hija|frau|sohn|tochter|жена|муж|сын|дочь|femme|mari|fils|fille|filho|filha|mujer|marido)(?![A-Za-z])/i;
// S4：partner/brother/son/family 只有所属语境才算；「我们的 partner 工厂」不算
// O-新27：「our son company / our brother company」是子公司，不是家庭成员
let _V_CONTEXT_EN = /(?:\b(?:my|his|her|their|our|your)\s+partner\b(?!\s+(?:factory|company|firm|plant|supplier))|\b(?:my|his|her|their|our|your)\s+(?:brother|son)\b(?!\s+(?:company|firm|business|factory|plant|subsidiary|brand))|\b(?:my|his|her|their|our|your)\s+family\b|[A-Za-z]+(?:'s|’s)\s+(?:partner|brother|son|family)\b|的\s*partner\b(?!\s*(?:工厂|公司|企业|集团|供应商|客户|经销商|渠道|厂家))|的\s*(?:brother|son|family)\b)/i;
let _vPrivacyTermsPromise = null;

function _ensurePrivacyTerms() {
    /** 从前端同源 API 取词表（与后端同一份）；失败静默用内置兜底。 */
    if (_vPrivacyTermsPromise) return _vPrivacyTermsPromise;
    _vPrivacyTermsPromise = api('GET', '/api/trade/profile/privacy-terms', null, null, {silent: true})
        .then(function (data) {
            if (!data) return;
            if (Array.isArray(data.cjk) && data.cjk.length) _V_FAMILY_CJK = data.cjk;
            if (Array.isArray(data.latin) && data.latin.length) {
                const words = data.latin.map(function (w) {
                    return String(w).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
                });
                _V_FAMILY_EN = new RegExp(
                    '(?:^|[^A-Za-z])(?:' + words.join('|') + ')(?![A-Za-z])', 'i');
            }
            if (Array.isArray(data.context_latin) && data.context_latin.length) {
                const ctx = data.context_latin.map(function (w) {
                    return String(w).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
                });
                _V_CONTEXT_EN = new RegExp(
                    '(?:\\b(?:my|his|her|their|our|your)\\s+partner\\b'
                    + '(?!\\s+(?:factory|company|firm|plant|supplier))'
                    + '|\\b(?:my|his|her|their|our|your)\\s+(?:brother|son)\\b'
                    + '(?!\\s+(?:company|firm|business|factory|plant|subsidiary|brand))'
                    + '|\\b(?:my|his|her|their|our|your)\\s+family\\b'
                    + "|[A-Za-z]+(?:'s|’s)\\s+(?:" + ctx.join('|') + ')\\b'
                    + '|的\\s*partner\\b(?!\\s*(?:工厂|公司|企业|集团|供应商|客户|经销商|渠道|厂家))'
                    + '|的\\s*(?:brother|son|family)\\b)', 'i');
            }
        })
        .catch(function () { /* 兜底词表已足够，不打扰用户 */ });
    return _vPrivacyTermsPromise;
}

function _vPrivateFilter(text) {
    return String(text || '').split('\n').filter(function (line) {
        if (_V_FAMILY_CJK.some(function (t) { return line.indexOf(t) >= 0; })) return false;
        if (_V_SPOUSE_TITLE.test(line)) return false;
        if (_V_CJK_KIN.test(line)) return false;
        if (_V_FAMILY_EN.test(line)) return false;
        return !_V_CONTEXT_EN.test(line);
    }).join('\n');
}

function _vsheetSec(title, text) {
    const safe = _vPrivateFilter(text);
    return safe ? '<h2>' + esc(title) + '</h2><p style="white-space:pre-wrap;">' + esc(safe) + '</p>' : '';
}

// W13：密语弹窗（替代 prompt()）+ 连续 5 次失败锁定 60 秒 + 解锁策略
let _memoFailCount = 0;
let _memoFailUntil = 0;
let _memoSessionPass = '';
let _memoUnlockMode = 'always';

function _memoLockedLeft() {
    return Math.max(0, Math.ceil((_memoFailUntil - Date.now()) / 1000));
}

function _memoNoteFailure() {
    _memoFailCount += 1;
    if (_memoFailCount >= 5) {
        _memoFailUntil = Date.now() + 60000;
        _memoFailCount = 0;
    }
}

function _memoPromptPassword(title, withConfirm) {
    return new Promise(function (resolve) {
        const left = _memoLockedLeft();
        if (left > 0) { toast('密语已锁定，请 ' + left + ' 秒后再试'); resolve(null); return; }
        const ov = document.createElement('div');
        // O-新7：与结果弹层同 id，navToView 的清理选择器才扫得到
        ov.id = 'memo-modal';
        ov.className = 'memo-modal';
        ov.innerHTML = '<div class="memo-box" style="max-width:380px;">' +
            '<div class="memo-head"><strong>' + esc(title) + '</strong></div>' +
            '<input type="password" id="memo-pass" autocomplete="off" ' +
            'placeholder="密语" style="width:100%;margin:10px 0;padding:8px;box-sizing:border-box;">' +
            (withConfirm
                ? '<input type="password" id="memo-pass2" autocomplete="off" ' +
                  'placeholder="再输入一次" style="width:100%;margin:0 0 10px;padding:8px;box-sizing:border-box;">'
                : '') +
            '<div style="display:flex;gap:8px;justify-content:flex-end;">' +
            '<button type="button" class="btn" id="memo-cancel">取消</button>' +
            '<button type="button" class="btn primary" id="memo-ok">确定</button></div></div>';
        document.body.appendChild(ov);
        const pass = ov.querySelector('#memo-pass');
        const pass2 = ov.querySelector('#memo-pass2');
        setTimeout(function () { pass.focus(); }, 0);
        function close(value) { ov.remove(); resolve(value); }
        function submit() {
            const value = pass.value || '';
            if (!value) { toast('请输入密语'); return; }
            if (withConfirm && value !== (pass2.value || '')) {
                toast('两次输入不一致');
                return;
            }
            close(value);
        }
        ov.querySelector('#memo-cancel').onclick = function () { close(null); };
        ov.querySelector('#memo-ok').onclick = submit;
        ov.addEventListener('keydown', function (e) { if (e.key === 'Enter') submit(); });
    });
}

/** 私密备忘录：本机密语校验后只读查看；不进 AI/打印/长图/导出（P1-F/W13）。 */
async function openCustomerMemo() {
    const sel = $('vp-customer');
    const cid = sel && sel.value ? Number(sel.value) : 0;
    if (!cid) { toast(currentLang === 'en' ? 'Select a customer first' : '请先选择客户'); return; }
    const locked = _memoLockedLeft();
    if (locked > 0) { toast('密语已锁定，请 ' + locked + ' 秒后再试'); return; }
    try {
        const st = await api('GET', '/api/trade/profile/memo/status');
        if (!st) return;
        _memoUnlockMode = st.unlock_mode === 'session' ? 'session' : 'always';
        let pass = '';
        if (!st.configured) {
            const first = await _memoPromptPassword('首次使用：设置私密备忘录密语（至少 4 位）', true);
            if (!first) return;
            if (first.length < 4) { toast('密语至少 4 位'); return; }
            const saved = await api('POST', '/api/trade/profile/memo/passphrase', {passphrase: first});
            if (!saved) return;
            pass = first;
        } else if (_memoUnlockMode === 'session' && _memoSessionPass) {
            pass = _memoSessionPass;
        } else {
            pass = await _memoPromptPassword('输入私密备忘录密语', false);
            if (!pass) return;
        }
        // O-新22：只有 403（密语错误）才计前端口令锁；网络错 / 500 / 429
        // 不计 —— 后端已是真正的防线，网络抖动不该把用户锁 60 秒。
        let memoStatus = 0;
        const memoStatusCb = function (s) { memoStatus = s; };
        let data = await api(
            'POST', '/api/trade/customers/' + cid + '/memo',
            {passphrase: pass}, null, {onStatus: memoStatusCb},
        );
        if (!data && _memoUnlockMode === 'session' && _memoSessionPass) {
            // 会话缓存的密语已失效：清掉并让用户重输一次
            _memoSessionPass = '';
            pass = await _memoPromptPassword('密语已失效，请重新输入', false);
            if (!pass) return;
            memoStatus = 0;
            data = await api(
                'POST', '/api/trade/customers/' + cid + '/memo',
                {passphrase: pass}, null, {onStatus: memoStatusCb},
            );
        }
        if (!data) {
            if (memoStatus === 403) _memoNoteFailure();
            return;
        }
        _memoFailCount = 0;
        if (_memoUnlockMode === 'session') _memoSessionPass = pass;
        document.querySelectorAll('#memo-modal').forEach(function (el) { el.remove(); });
        const ov = document.createElement('div');
        ov.id = 'memo-modal';
        const facts = (data.facts || []).map(function (f) {
            return '<li>[' + esc(f.category || '') + '] ' +
                esc((f.subject || '') + (f.content ? '：' + f.content : '')) + '</li>';
        }).join('');
        const gifts = (data.gift_requests || []).map(function (g) {
            return '<li>' + esc(g.item || '') +
                (g.approx_value ? '（' + esc(g.approx_value) + ' ' + esc(g.currency || '') + '）' : '') + '</li>';
        }).join('');
        ov.className = 'memo-modal';
        ov.innerHTML = '<div class="memo-box">' +
            '<div class="memo-head"><strong>私密备忘录</strong>' +
            '<select id="memo-mode" title="密语策略" style="margin:0 8px;padding:4px;">' +
            '<option value="always">每次输入密语</option>' +
            '<option value="session">本会话内有效</option></select>' +
            '<button type="button" class="btn" id="memo-close">关闭</button></div>' +
            '<h4>家庭 / 私密档案</h4><ul>' + (facts || '<li>无</li>') + '</ul>' +
            '<h4>客户索要</h4><ul>' + (gifts || '<li>无</li>') + '</ul>' +
            '<p class="muted">仅本机查看；不会进入 AI、打印、长图或导出。</p></div>';
        document.body.appendChild(ov);
        const modeSel = $('memo-mode');
        modeSel.value = _memoUnlockMode;
        modeSel.onchange = async function () {
            const mode = modeSel.value === 'session' ? 'session' : 'always';
            const saved = await api('POST', '/api/trade/profile/memo/prefs', {unlock_mode: mode});
            if (!saved) { modeSel.value = _memoUnlockMode; return; }
            _memoUnlockMode = mode;
            if (mode === 'always') _memoSessionPass = '';
            toast('密语策略已更新');
        };
        $('memo-close').onclick = function () { ov.remove(); };
    } catch (e) {
        toast('读取私密备忘录失败');
    }
}

function printVisitPlan() {
    /** s6：A4 打印预览（公开页 / 内部页可选），再调用系统打印。 */
    _ensurePrivacyTerms(); // W13：拿到与后端同一份词表（失败用内置兜底）
    const p = _collectVisitPlan();
    const pay = p.payload || {};
    const meta = [p.visit_date, (p.days || 1) + ' 天', p.location].filter(Boolean).join(' · ');
    document.querySelectorAll('#visit-print-preview').forEach(function (el) { el.remove(); });
    const ov = document.createElement('div');
    ov.id = 'visit-print-preview';
    ov.innerHTML =
        '<div class="vp-toolbar">' +
        '<label><input type="checkbox" data-sheet="public" checked> 公开页</label>' +
        // 内部页默认不勾选：公开页与内部页在同一次打印任务里，
        // 默认勾选等于把「内部风险」连同客户私密画像一起打出去
        // （2026-11-20 审计 P0-1）
        '<label><input type="checkbox" data-sheet="internal"> 内部页</label>' +
        '<span class="vp-hint">公开页给客户看；内部页只上内部，页头带「内部 · 勿外传」</span>' +
        '<button type="button" class="btn" id="vp-close">关闭</button>' +
        '<button type="button" class="btn primary" id="vp-do-print">打印</button>' +
        '</div>' +
        '<div class="vp-board">' +
        '<div class="vsheet-wrap" data-sheet="public"><div class="vsheet">' +
        '<div class="eb">SITE VISIT / 资料</div>' +
        '<h1>' + esc(p.title || '验厂计划') + '</h1>' +
        '<div class="meta">' + esc(meta) + '</div>' +
        _vsheetSec('来访人', pay.visitors) + _vsheetSec('日程', pay.schedule) +
        _vsheetSec('对外说明', pay.summary) +
        '<div class="foot">' + esc(p.location || '') + '</div>' +
        '</div></div>' +
        '<div class="vsheet-wrap" data-sheet="internal"><div class="vsheet internal">' +
        '<div class="ibar">内部 · 勿外传</div>' +
        '<h1>' + esc(p.title || '验厂计划') + '</h1>' +
        '<div class="meta">' + esc(meta) + '</div>' +
        _vsheetSec('人员与分工', pay.staff) + _vsheetSec('访前清单', pay.checklist) +
        _vsheetSec('内部风险', pay.risks) +
        '<div class="foot">INTERNAL</div>' +
        '</div></div>' +
        '</div>';
    document.body.appendChild(ov);
    function sync() {
        // 分页已改为尺寸驱动（每张 A4 固定高度），这里只负责显示/隐藏勾选的纸
        ov.querySelectorAll('input[data-sheet]').forEach(function (cb) {
            const wrap = ov.querySelector('.vsheet-wrap[data-sheet="' + cb.getAttribute('data-sheet') + '"]');
            if (wrap) wrap.style.display = cb.checked ? '' : 'none';
        });
    }
    ov.querySelectorAll('input[data-sheet]').forEach(function (cb) { cb.addEventListener('change', sync); });
    document.getElementById('vp-close').addEventListener('click', function () { ov.remove(); });
    document.getElementById('vp-do-print').addEventListener('click', function () { window.print(); });
    sync();
}

// ── s7 手机长图：Canvas 生成 1080 宽 PNG ──
function _vWrap(ctx, text, maxW) {
    const out = [];
    String(text || '').split('\n').forEach(function (line) {
        if (!line) { out.push(''); return; }
        let cur = '';
        for (const ch of line) {
            const test = cur + ch;
            if (ctx.measureText(test).width > maxW && cur) { out.push(cur); cur = ch; }
            else cur = test;
        }
        if (cur) out.push(cur);
    });
    return out;
}

function _vBuildLongImage(plan, includeInternal) {
    /** 手机长图：默认只画公开内容（来访人/日程/对外说明），勾选后才含内部四段。 */
    _ensurePrivacyTerms(); // W13：拿到与后端同一份词表（失败用内置兜底）
    const W = 1080, PAD = 72, LH = 44;
    const pay = plan.payload || {};
    // 长图同样按内容过滤家庭称谓（分类不可靠，P1-F）
    const pub = [['来访人', _vPrivateFilter(pay.visitors)], ['日程', _vPrivateFilter(pay.schedule)],
        ['对外说明', _vPrivateFilter(pay.summary)]];
    const intl = [['人员与分工', _vPrivateFilter(pay.staff)], ['访前清单', _vPrivateFilter(pay.checklist)],
        ['内部风险', _vPrivateFilter(pay.risks)]];
    const secs = (includeInternal ? [pub[0], pub[1], intl[0], intl[1], intl[2], pub[2]] : pub)
        .filter(function (s) { return String(s[1] || '').trim(); });
    const meta = [plan.visit_date, (plan.days || 1) + ' 天', plan.location].filter(Boolean).join(' · ');
    const canvas = document.createElement('canvas');
    canvas.width = W;
    const fontBody = '30px "Noto Sans SC","PingFang SC",sans-serif';
    const fontTitle = 'bold 54px "Noto Sans SC","PingFang SC",sans-serif';
    const fontMeta = '26px "Noto Sans SC",sans-serif';
    let ctx = canvas.getContext('2d');
    const maxW = W - PAD * 2;
    // 标题与 meta 也换行，避免超长标题画出画布
    ctx.font = fontTitle;
    const titleLines = _vWrap(ctx, plan.title || '验厂计划', maxW);
    ctx.font = fontMeta;
    const metaLines = _vWrap(ctx, meta, maxW).slice(0, 2);
    ctx.font = fontBody;
    const blocks = secs.map(function (s) {
        return { label: s[0], lines: _vWrap(ctx, s[1], maxW) };
    });
    const bandH = 168 + titleLines.length * 64 + (metaLines.length ? 26 : 0) + metaLines.length * 34 + 24;
    let h = bandH + 40;
    blocks.forEach(function (b) { h += 34 + b.lines.length * LH + 18; });
    canvas.height = h + 110;
    ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, W, canvas.height);
    ctx.fillStyle = '#0C0D0E'; ctx.fillRect(0, 0, W, bandH);
    ctx.fillStyle = '#B7BCC0'; ctx.font = '22px monospace';
    ctx.fillText(includeInternal ? 'SITE VISIT / 内部资料' : 'SITE VISIT / 验厂资料', PAD, 90);
    ctx.fillStyle = '#fff'; ctx.font = fontTitle;
    let ty = 168;
    titleLines.forEach(function (line) { ctx.fillText(line, PAD, ty); ty += 64; });
    if (metaLines.length) {
        ctx.fillStyle = '#E6E8EA'; ctx.font = fontMeta;
        metaLines.forEach(function (line) { ty += 34; ctx.fillText(line, PAD, ty); });
    }
    let y = bandH + 44;
    blocks.forEach(function (b) {
        ctx.fillStyle = '#777'; ctx.font = '22px monospace';
        ctx.fillText(b.label, PAD, y);
        y += 30;
        ctx.fillStyle = '#111'; ctx.font = fontBody;
        b.lines.forEach(function (line) { ctx.fillText(line, PAD, y); y += LH; });
        y += 18;
    });
    ctx.fillStyle = '#999'; ctx.font = '20px monospace';
    ctx.fillText(includeInternal ? 'TRADE · 内部资料 · 请勿外传' : 'TRADE · 验厂资料', PAD, canvas.height - 40);
    return canvas.toDataURL('image/png');
}

function openVisitLongImage() {
    const plan = _collectVisitPlan();
    document.querySelectorAll('#visit-longimage').forEach(function (el) { el.remove(); });
    const ov = document.createElement('div');
    ov.id = 'visit-longimage';
    ov.innerHTML =
        '<div class="vp-toolbar"><label><input type="checkbox" id="vl-internal"> 含内部信息</label>' +
        '<span class="vp-hint">默认公开版：来访人 / 日程 / 对外说明；勾选后加入人员 / 清单 / 内部风险</span>' +
        '<a class="btn primary" id="vl-download" href="#">下载长图</a>' +
        '<button type="button" class="btn" id="vl-close">关闭</button></div>' +
        '<div class="vl-body"><img alt="验厂长图" src=""></div>';
    document.body.appendChild(ov);
    const a = document.getElementById('vl-download');
    const img = ov.querySelector('.vl-body img');
    const cb = document.getElementById('vl-internal');
    function refresh() {
        const inc = !!(cb && cb.checked);
        let url;
        try { url = _vBuildLongImage(plan, inc); } catch (e) { toast('生成长图失败'); return; }
        a.href = url;
        a.download = (plan.visit_date || '验厂') + (inc ? '-内部' : '-公开') + '-长图.png';
        img.src = url;
    }
    if (cb) cb.addEventListener('change', refresh);
    document.getElementById('vl-close').addEventListener('click', function () { ov.remove(); });
    refresh();
}
