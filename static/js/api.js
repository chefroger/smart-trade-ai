// ═════════════════════ API ═════════════════════
let _authRecovering = false;

// 把请求体里 id 类字段的空字符串规范化为 null，避免后端 422 int_parsing
function normalizeBody(body) {
    if (!body || typeof body !== 'object') return body;
    var out = {};
    var idFields = ['library_id', 'customer_id', 'company_id'];
    for (var k in body) {
        if (body[k] === '' && (idFields.indexOf(k) >= 0 || /(^|_)(id|ids)$/i.test(k))) {
            out[k] = null;
        } else {
            out[k] = body[k];
        }
    }
    return out;
}

// #region trade-token-refresh
// 重连时只刷新会话，不重放聊天或其他业务请求。
async function refreshTradeToken(signal) {
    const fresh = await fetch('/trade?_=' + Date.now(), {cache:'no-store', signal});
    if (!fresh.ok) {
        if (signal) throw new Error('session unavailable');
        return false;
    }
    const html = await fresh.text();
    const match = html.match(/(?:const|let|var)\s+TOKEN\s*=\s*"([^"]+)"/);
    if (!match && signal) throw new Error('missing session');
    if (!match || match[1] === TOKEN) return false;
    TOKEN = match[1];
    const started = html.match(/TRADE_STARTED_AT\s*=\s*Number\("([\d.]+)"\)/);
    if (started && typeof TRADE_STARTED_AT !== 'undefined') TRADE_STARTED_AT = Number(started[1]);
    return true;
}

// #endregion trade-token-refresh

// 401 自动恢复：token 失效（服务重启）→ 重取新 token；公司缺失 → 重载公司列表
async function recoverAuth(method, path, body, extraHeaders) {
    if (_authRecovering) return null;
    _authRecovering = true;
    try {
        if (await refreshTradeToken()) {
            var retry = await api(method, path, body, extraHeaders);
            if (retry !== null) return retry;
        }
        // token 没变 → 可能是 X-Company-ID 缺失/失效 → 重载公司
        var prevCid = currentCompanyId;
        currentCompanyId = null;
        await loadCompanies();
        if (prevCid && !companies.find(function(c) { return String(c.id) === String(prevCid); })) {
            toast(t('toast.no_company'));
            return null;
        }
        if (currentCompanyId) {
            var retry2 = await api(method, path, body, extraHeaders);
            if (retry2 !== null) return retry2;
        }
        return null;
    } catch (e) {
        return null;
    } finally {
        _authRecovering = false;
    }
}

// #region api-opts —— 这段被 tests_js/api-opts.test.js 按标记整体抽取测试，勿删标记
// 构造请求选项：鉴权头 + body 编码。
// FormData（文件上传）必须原样透传且不设 Content-Type —— 否则会丢掉 multipart 的 boundary。
function _buildApiOpts(method, body, token, companyId, extraHeaders) {
    const opts = { method: method, headers: {} };
    if (token) opts.headers['X-Hermes-Session-Token'] = token;
    if (companyId) opts.headers['X-Company-ID'] = String(companyId);
    // 需要额外 header 的端点（如删除公司要 X-Confirm-Delete）走这里
    if (extraHeaders) Object.assign(opts.headers, extraHeaders);
    if (body instanceof FormData) {
        opts.body = body;
    } else if (body) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(normalizeBody(body));
    }
    return opts;
}
// #endregion api-opts

async function api(method, path, body, extraHeaders, options) {
    // options.silent：轮询等后台刷新失败时不弹 toast（仍返回 null，调用方自己决定）
    const silent = !!(options && options.silent);
    // options.onStatus(status)：把 HTTP 状态码交给调用方（如备忘录只在 403
    // 时计失败，网络错/500/429 不计）
    const onStatus = options && options.onStatus;
    const opts = _buildApiOpts(method, body, TOKEN, currentCompanyId, extraHeaders);
    const ctrl = new AbortController();
    const tid = setTimeout(() => ctrl.abort(), 120000);
    opts.signal = ctrl.signal;
    try {
        const r = await fetch(path, opts);
        clearTimeout(tid);
        if (!r.ok) {
            if (onStatus) onStatus(r.status);
            const err = await r.json().catch(() => ({}));
            const msg = err.detail || `请求失败 (${r.status})`;
            if (r.status === 401) {
                // 自动恢复一次：重取 token / 重载公司（透传 extraHeaders，避免丢 X-Confirm-Delete）
                const recovered = await recoverAuth(method, path, body, extraHeaders);
                if (recovered !== null) return recovered;
                if (!silent) toast(t('toast.no_company'));
            }
            else if (r.status === 402) { if (!silent) showLicenseExpired(msg); }
            else if (r.status === 404) { if (!silent) toast(msg); }
            else if (r.status === 409) { if (!silent) toast(msg); }
            // 5xx / 429 是「用户需要看清原因」的失败，常驻显示
            else if (!silent) toast(msg, {sticky: r.status >= 500 || r.status === 429});
            return null;
        }
        return r.json();
    } catch(e) {
        clearTimeout(tid);
        if (e.name === 'AbortError') { if (!silent) toast(t('toast.request_timeout')); return null; }
        throw e;
    }
}

// ── 许可证 ──

// #region license-gate
// 是否已付费激活（整机一份，见 trade/license.py）。
// 试用 / 到期 / tampered / license.json 被删 → activated=false，付费入口隐藏。
let _licenseActivated = false;
// 许可证状态读取失败/超时：付费界面 fail-open（可用性优先；界面隐藏不是安全边界）。
// 注意：license.json 被删时接口会正常返回 trial/expired，走成功分支，不会置这个标记。
let _licenseGateUnknown = false;

// 与左侧被 data-paid 隐藏的三组栏目保持一致：
// 销售转化（customers/suppliers/docs/docgen）、工具（osint/tasks）、历史（history）。
const _PAID_VIEWS = new Set(['customers', 'suppliers', 'tasks', 'history']);
const _PAID_CHAT_CTX = new Set(['docs', 'docgen', 'osint']);

function _isPaidDestination(view, chatCtx) {
    return _PAID_VIEWS.has(view) || (view === 'chat' && _PAID_CHAT_CTX.has(chatCtx || ''));
}

function _licenseGateAllowsPaid() {
    return _licenseActivated || _licenseGateUnknown;
}

/**
 * 按许可证状态开关付费功能的界面入口。
 * - 所有 [data-paid] 元素：默认 hidden，付费激活（或状态读取失败 fail-open）后显示；
 * - 「导入公司数据」那一行与公司列表「导出」按钮沿用同一判定；
 * - 状态变化时若公司弹窗正开着就重画一次。
 */
function _applyLicenseGates() {
    const showPaid = _licenseGateAllowsPaid();
    document.querySelectorAll('[data-paid]').forEach(el => {
        el.classList.toggle('hidden', !showPaid);
    });
    const row = document.getElementById('import-company-row');
    if (row) row.classList.toggle('hidden', !showPaid);
    const modal = document.getElementById('company-modal');
    if (modal && !modal.classList.contains('hidden')) loadCompanyListUI();
    // 运行中失去付费权限（例如 license.json 被删除后窗口重新聚焦）：如果当前正停在
    // 付费视图上，退回今日简报，避免内容继续可见。初始化阶段 currentCompanyId 还是
    // 空，不会在这里触发跳转。
    if (!showPaid
            && typeof currentCompanyId !== 'undefined' && currentCompanyId
            && typeof currentView !== 'undefined'
            && _isPaidDestination(currentView, currentChatContext)
            && typeof navToView === 'function') {
        navToView('chat', 'daily', '今日简报');
    }
}
// #endregion license-gate

// #region license-bar
/** 剩余多少天以内算「即将到期」（与后端 trade/license.py 同一口径）。 */
const LICENSE_EXPIRING_DAYS = 7;

/**
 * 许可证状态条文案（纯函数，不碰 DOM）。
 * 返回 { text: 内嵌 HTML, tone: 'ok'|'warn'|'danger'|'info' }；未知状态 text 为空。
 */
function _licenseBarText(data) {
    const d = data || {};
    const status = d.status || '';
    const days = (typeof d.days_remaining === 'number') ? d.days_remaining : 999;
    const expires = d.expires_at ? String(d.expires_at).slice(0, 10) : '';
    const isExpired = status === 'expired';
    const isTampered = status === 'tampered';
    const isExpiring = status === 'active' && days <= LICENSE_EXPIRING_DAYS;
    const codeBg = (isExpired || isTampered || (status === 'active' && days === 0))
        ? '#FEE2E2'
        : (days <= LICENSE_EXPIRING_DAYS ? '#FEF3C7' : '#DBEAFE');
    const reqCodeHtml = d.request_code
        ? ' · ' + t('license.req_code') + ': <code style="background:' + codeBg + ';padding:1px 6px;border-radius:3px;font-size:11px;user-select:all;cursor:text;" data-act="copySelf">' + esc(d.request_code) + '</code>'
        : '';

    if (isExpired) {
        // 软着陆：说明数据还在、只是起草暂停，并保留激活入口
        return {
            text: '⚠️ ' + t('license.expired') + ' · ' + t('license.expired_soft')
                + ' · <a href="#" data-act="showActivateModal" style="color:#DC2626;text-decoration:underline;">' + t('license.activate_btn') + '</a>' + reqCodeHtml,
            tone: 'danger',
        };
    }
    if (isExpiring) {
        return {
            text: '✅ ' + t('license.active') + ' · ' + t('license.expiring') + (expires ? ' ' + expires : '')
                + ' · <a href="#" data-act="showActivateModal" style="color:' + (days === 0 ? '#DC2626' : '#D97706') + ';text-decoration:underline;font-weight:600;">' + t('license.activate_btn') + '</a>' + reqCodeHtml,
            tone: days === 0 ? 'danger' : 'warn',
        };
    }
    if (status === 'active') {
        // >7 天：写「有效期至」，不再误标「即将到期」
        return {
            text: '✅ ' + t('license.active') + (expires ? ' · ' + t('license.valid_until') + ' ' + expires : ''),
            tone: 'ok',
        };
    }
    if (status === 'trial') {
        let text = '<span class="i i-16" style="--i:url(\'/static/icons/lucide-clock.svg\')"></span> ' + t('license.trial') + ' ' + t('license.days_left', { n: days })
            + ' · <a href="#" data-act="showActivateModal" style="color:' + (days <= LICENSE_EXPIRING_DAYS ? '#D97706' : '#2563EB') + ';text-decoration:underline;">' + t('license.activate_btn') + '</a>' + reqCodeHtml;
        // 第 20 天起显示价值小结（只报真实事件数，不估算）
        if (d.trial_summary) {
            const ts = d.trial_summary;
            text += '<div style="margin-top:4px;font-size:11px;opacity:.9;">📊 '
                + esc(t('license.trial_summary')
                    .replace('{drafts}', String(ts.drafts || 0))
                    .replace('{inquiries}', String(ts.inquiries || 0))
                    .replace('{lookups}', String(ts.product_lookups || 0)))
                + '</div>';
        }
        return { text: text, tone: days <= LICENSE_EXPIRING_DAYS ? 'warn' : 'info' };
    }
    if (isTampered) {
        return {
            text: '⚠️ License Error · <a href="#" data-act="showActivateModal" style="color:#DC2626;text-decoration:underline;font-weight:600;">Reactivate</a>' + reqCodeHtml,
            tone: 'danger',
        };
    }
    return { text: '', tone: 'info' };
}

/** tone → 状态条底色/文字色（保持改动前的配色）。 */
function _licenseBarStyle(tone) {
    if (tone === 'danger') return { background: '#FEF2F2', color: '#991B1B' };
    if (tone === 'warn') return { background: '#FFFBEB', color: '#92400E' };
    if (tone === 'ok') return { background: '#F0FDF4', color: '#166534' };
    return { background: '#EFF6FF', color: '#1E40AF' };
}
// #endregion license-bar

async function loadLicenseStatus() {
    const ctrl = new AbortController();
    // 本地接口正常是毫秒级；超时也不锁界面，走下面的 fail-open。
    // 2 秒：初始化会 await 这个调用，不能让许可证接口把整个界面拖住。
    const timeoutId = setTimeout(() => ctrl.abort(), 2000);
    try {
        const opts = _buildApiOpts('GET', null, TOKEN, currentCompanyId);
        opts.signal = ctrl.signal;
        const r = await fetch('/api/trade/license/status', opts);
        if (!r.ok) throw new Error('license status ' + r.status);
        const data = await r.json();
        _licenseActivated = !!data.activated;
        _licenseGateUnknown = false;
        const bar = document.getElementById('license-bar');
        if (!bar) return;

        const _lb = _licenseBarText(data);
        if (!_lb.text) { bar.style.display = 'none'; return; }
        bar.style.display = 'block';
        const _tone = _licenseBarStyle(_lb.tone);
        bar.style.background = _tone.background;
        bar.style.color = _tone.color;
        bar.innerHTML = _lb.text;
    } catch(e) {
        // 读不到状态（网络/401/超时）：付费 UI fail-open，不能因为本地接口抖动
        // 把付费用户的栏目全部藏掉。license.json 被删时接口正常返回 trial/expired，
        // 走上面的成功分支，会隐藏付费入口。
        _licenseGateUnknown = true;
    } finally {
        clearTimeout(timeoutId);
        _applyLicenseGates();
    }
}

function showLicenseExpired(msg) {
    const div = document.createElement('div');
    div.className = 'modal-backdrop';
    div.innerHTML = '<div class="modal" style="text-align:center;max-width:420px;">' +
        '<h3>⏰ ' + esc(msg || t('license.expired')) + '</h3>' +
        '<p style="margin:8px 0;color:var(--text-secondary);">' + (currentLang==='en'?'Contact Roger Lococo for activation':'请联系 Roger Lococo 获取激活码继续使用') + '</p>' +
        '<img src="/static/wechat-contact.jpeg" alt="WeChat QR" style="width:200px;border-radius:8px;margin:8px 0;">' +
        '<p style="font-size:11px;color:var(--text-muted);">' + (currentLang==='en'?'WeChat QR · Note "Trade"':'微信扫码 · 备注「Trade」') + '</p>' +
        '<p style="font-size:11px;color:var(--text-muted);">📧 lauroge@gmail.com</p>' +
        '<button class="btn btn-primary" data-act="showActivateModal">' + t('license.activate_btn') + '</button>' +
        '<button class="btn" data-act="closeBackdrop" style="margin-top:8px;">' + t('btn.close') + '</button>' +
    '</div>';
    document.body.appendChild(div);
}

async function showActivateModal() {
    _removeDynamicModals();
    var reqCode = '';
    try {
        var s = await fetch('/api/trade/license/status', _buildApiOpts('GET', null, TOKEN, currentCompanyId));
        var sd = await s.json();
        reqCode = sd.request_code || '';
    } catch(e) {}
    const div = document.createElement('div');
    div.className = 'modal-backdrop';
    div.innerHTML = '<div class="modal" style="text-align:center;">' +
        '<h3>🔑 ' + (currentLang==='en'?'Activate Trade Assistant':'激活 Trade Assistant') + '</h3>' +
        '<p style="margin:8px 0;color:var(--text-secondary);">' + (currentLang==='en'?'Send the code below to the author to get an activation code':'请将下方申请码发送给作者获取激活码') + '</p>' +
        (reqCode ? '<div style="background:var(--bg-secondary);padding:10px 14px;border-radius:var(--radius-sm);font-family:monospace;font-size:16px;letter-spacing:2px;margin:8px 0;cursor:pointer;user-select:all;" data-act="copySelf" title="' + (currentLang==='en'?'Click to copy':'点击复制') + '">' + reqCode + '</div>' : '') +
        '<input type="text" id="activate-code-input" aria-label="Activation code" placeholder="' + (currentLang==='en'?'Paste activation code':'粘贴作者提供的激活码') + '" style="width:100%;padding:10px;border:1px solid var(--border);border-radius:var(--radius-sm);font-family:monospace;font-size:14px;text-align:center;margin:12px 0;">' +
        '<button class="btn btn-primary" data-act="doActivate" style="margin-top:8px;">' + btnIcon('check') + ' ' + (currentLang==='en'?'Activate':'激活') + '</button>' +
        '<button class="btn" data-act="closeBackdrop">' + t('btn.cancel') + '</button>' +
        '<p id="activate-msg" style="margin-top:10px;font-size:12px;"></p>' +
    '</div>';
    document.body.appendChild(div);
    setTimeout(() => document.getElementById('activate-code-input')?.focus(), 100);
}

async function doActivate() {
    const input = document.getElementById('activate-code-input');
    const msg = document.getElementById('activate-msg');
    const code = input.value.trim();
    if (!code) { msg.textContent = currentLang === 'en' ? 'Please enter the activation code' : '请输入激活码'; msg.style.color = 'var(--accent-red)'; return; }
    try {
        const r = await fetch('/api/trade/license/activate',
            _buildApiOpts('POST', {code}, TOKEN, currentCompanyId));
        const data = await r.json();
        if (data.ok) {
            msg.textContent = data.message;
            msg.style.color = 'var(--accent-green)';
            setTimeout(() => {
                _removeDynamicModals();
                loadLicenseStatus();
            }, 1500);
        } else {
            msg.textContent = data.error || t('toast.activate_fail');
            msg.style.color = 'var(--accent-red)';
        }
    } catch(e) {
        msg.textContent = t('toast.network_retry');
        msg.style.color = 'var(--accent-red)';
    }
}

// ── 重启协调 ──
// 清理前端运行时缓存，但保留用户上下文（trade_cid 让重启后不必重新选公司）
function _clearRuntimeCaches() {
    try {
        // 清理视图缓存（DOM 引用 + 渲染状态），强制重启后重新拉取
        if (typeof viewCache === 'object') {
            for (const k of Object.keys(viewCache)) delete viewCache[k];
        }
        // 仅清理与服务端 schema 强耦合的会话状态，保留 trade_cid（公司选择）
        const preserveKeys = new Set(['trade_cid', '_trade_reload_state']);
        const ssKeys = [];
        for (let i = 0; i < sessionStorage.length; i++) ssKeys.push(sessionStorage.key(i));
        ssKeys.forEach(k => { if (!preserveKeys.has(k)) sessionStorage.removeItem(k); });
    } catch(_) { /* sessionStorage 在隐私模式下可能抛错，忽略 */ }
}

// ── 重启前状态保存 / 恢复（避免 hard reload 丢失阅读位置）──────────

function _saveReloadState() {
    try {
        const state = {
            view: currentView || 'chat',
            scrollY: window.scrollY || document.documentElement.scrollTop || 0,
            chatCtx: currentView === 'chat' ? (currentChatContext || '') : '',
            chatName: currentView === 'chat' ? (currentChatName || '') : '',
            ts: Date.now(),
        };
        sessionStorage.setItem('_trade_reload_state', JSON.stringify(state));
    } catch(_) {}
}

function _restoreReloadState() {
    try {
        const raw = sessionStorage.getItem('_trade_reload_state');
        if (!raw) return null;
        sessionStorage.removeItem('_trade_reload_state');
        const state = JSON.parse(raw);
        // 超过 5 分钟的旧状态丢弃（可能是残留）
        if (Date.now() - state.ts > 300000) return null;
        return state;
    } catch(_) { return null; }
}

// 通过 /api/status 的 started_at 时间戳检测进程是否已重启，然后 hard-reload
// 不依赖 DOWN→UP 序列：新进程启动快时 DOWN 瞬间无法捕捉
//
// maxSeconds：兜底等待秒数，默认 120（重启场景足够）。
// **重建运行环境必须传更大的值** —— 那一步要建 venv + 装全部依赖，5~10 分钟是常态，
// 用默认的 2 分钟会在真正成功之前就报「超时」，把用户吓去手动折腾。
async function _waitForRestartAndReload(onTimeout, maxSeconds) {
    let attempts = 0;
    const maxAttempts = maxSeconds || 120;   // 每 1 秒一次轮询
    // 保存当前 started_at，重启后新进程的时间戳会不同
    let oldStartedAt = -1;  // -1 = 无法获取（旧服务无此字段 / 请求失败）
    try {
        const r0 = await fetch('/api/status?_=' + Date.now(), { cache: 'no-store' });
        if (r0.ok) {
            const d0 = await r0.json();
            // 旧服务可能无此字段 → 存 -1，只要能获取到新值就视为重启成功
            oldStartedAt = (typeof d0.started_at === 'number') ? d0.started_at : -1;
        }
    } catch(_) {}

    console.log('[重启] 开始轮询 /api/status (old started_at=' + oldStartedAt + ') ...');
    const tick = async () => {
        attempts++;
        try {
            const r = await fetch('/api/status?_=' + Date.now(), { cache: 'no-store' });
            if (r.ok) {
                const d = await r.json();
                const cur = (typeof d.started_at === 'number') ? d.started_at : -1;
                // 检测到重启：started_at 从旧值变为新值（-1→数值也算）
                if (cur > 0 && cur !== oldStartedAt) {
                    console.log('[重启] 第 ' + attempts + ' 次 — 检测到新进程 (started_at=' + cur + ')，刷新页面');
                    _saveReloadState();  // 保存当前浏览位置，reload 后恢复
                    _clearRuntimeCaches();
                    try { sessionStorage.removeItem('_upgrade_in_progress'); } catch(_) {}
                    location.href = '/trade?_=' + Date.now();
                    return;
                }
            }
        } catch(_) { /* 旧进程已下线但新进程未就绪，继续等 */ }
        if (attempts >= maxAttempts) {
            console.error('[重启] 超时 (' + maxAttempts + ' 次轮询)，请手动刷新');
            toast(t('sys.restart_timeout'));
            if (typeof onTimeout === 'function') onTimeout();
            return;
        }
        setTimeout(tick, 1000);
    };
    setTimeout(tick, 500);
}

/**
 * 切换侧边栏按钮的「忙」态：忙时图标换成沙漏并禁用，闲时恢复原图标。
 *
 * 图标化之后不能再沿用旧写法（把 textContent 设成「更新中…」这样的文字）——
 * 那会把按钮上的图标直接抹掉，恢复时还得重新知道原图标长什么样。
 * 原图标记在 dataset 里，连续多次 busy 也不会把沙漏本身记成原图标。
 */
function _setBtnBusy(btn, busy) {
    if (!btn) return;
    if (busy) {
        // 存 innerHTML 而不是 textContent：图标按钮的 textContent 是空串，恢复时会把图标抹掉
        if (btn.dataset.idleHtml === undefined) btn.dataset.idleHtml = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = (typeof iconHtml === 'function')
            ? '<span class="i i-20 spin" style="--i:url(\'/static/icons/lucide-refresh-cw.svg\')"></span>'
            : '…';
    } else {
        btn.disabled = false;
        if (btn.dataset.idleHtml !== undefined) btn.innerHTML = btn.dataset.idleHtml;
    }
}

/** 长等待的内联样式（只用于系统更新/重启/Skills 更新这三处，不替换 _setBtnBusy）。 */
function _setBtnWait(btn, en, zh) {
    if (!btn) return function () {};
    if (typeof TradeWait !== 'undefined') {
        try { return TradeWait.inline(btn, { en: en, zh: zh }); } catch (e) { /* 回落 */ }
    }
    const prev = btn.innerHTML;
    const wasDisabled = btn.disabled;
    btn.disabled = true;
    btn.innerHTML = (typeof iconHtml === 'function')
        ? '<span class="i i-20 spin" style="--i:url(\'/static/icons/lucide-refresh-cw.svg\')"></span>'
        : '…';
    return function () { btn.disabled = wasDisabled; btn.innerHTML = prev; };
}

// ── 今日 token 用量与费用（仅展示，不拦截、不弹警告）──
// #region usage_line
/**
 * 拼装侧栏底部「今日用量与估算金额」纯文本（无副作用、不设 warn/over 样式）。
 *
 * 约定：
 * - 不论是否超过 limit，文案都不输出警告/拦截字样；
 * - cost_cny 为有效数值时追加「 · 约 ¥X.XX」，为 null/undefined 时不显示 ¥。
 */
function formatUsageLine(d, trFn) {
    const tr = typeof trFn === 'function' ? trFn : (typeof t === 'function' ? t : (k) => k);
    const data = d && typeof d === 'object' ? d : {};
    // 复审任务 7：后端用量读取失败时明确提示，不展示假 0
    if (data.read_failed) {
        const msg = tr('usage.read_failed');
        return msg && msg !== 'usage.read_failed' ? msg : '今日用量读取失败';
    }
    const used = Number(data.used) || 0;
    const limit = Number(data.limit) || 0;
    const fmt = (n) => Number(n).toLocaleString('en-US');
    let line = limit > 0
        ? tr('usage.today').replace('{used}', fmt(used)).replace('{limit}', fmt(limit))
        : tr('usage.unlimited').replace('{used}', fmt(used));
    if (data.cost_cny !== null && data.cost_cny !== undefined && data.cost_cny !== '') {
        const cny = Number(data.cost_cny);
        if (isFinite(cny)) {
            line += tr('usage.cost').replace('{cny}', cny.toFixed(2));
        }
    }
    return line;
}
// #endregion usage_line

/**
 * 打开「用量与估算费用」弹层（今日 / 近 7 天 / 近 30 天），仅只读展示。
 */
function openUsagePanel() {
    if (!currentCompanyId) return;
    const old = document.getElementById('usage-summary-modal');
    if (old) old.remove();

    const backdrop = document.createElement('div');
    backdrop.id = 'usage-summary-modal';
    backdrop.className = 'modal-backdrop';
    backdrop.addEventListener('click', (ev) => {
        if (ev.target === backdrop) backdrop.remove();
    });

    const box = document.createElement('div');
    box.className = 'modal-box usage-modal-box';

    const head = document.createElement('div');
    head.className = 'usage-modal-head';
    const title = document.createElement('h3');
    title.textContent = t('usage.panel_title');
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'usage-modal-close';
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', () => backdrop.remove());
    head.appendChild(title);
    head.appendChild(closeBtn);
    box.appendChild(head);

    const tabs = document.createElement('div');
    tabs.className = 'usage-modal-tabs';
    const periods = [
        { key: 'today', label: t('usage.tab_today') },
        { key: '7d', label: t('usage.tab_7d') },
        { key: '30d', label: t('usage.tab_30d') },
    ];
    const body = document.createElement('div');
    body.className = 'usage-modal-body';

    const foot = document.createElement('div');
    foot.className = 'usage-modal-foot';
    foot.textContent = '估算，以 DeepSeek 账单为准';

    const tabBtns = {};
    async function _loadPeriod(periodKey) {
        Object.keys(tabBtns).forEach((k) => {
            tabBtns[k].classList.toggle('active', k === periodKey);
        });
        body.textContent = t('usage.loading');
        try {
            const opts = _buildApiOpts('GET', null, TOKEN, currentCompanyId);
            opts.cache = 'no-store';
            const r = await fetch('/api/trade/usage/summary?period=' + encodeURIComponent(periodKey) + '&_=' + Date.now(), opts);
            if (!r.ok) {
                body.textContent = t('usage.empty');
                return;
            }
            const s = await r.json();
            body.textContent = '';
            const fmt = (n) => Number(n || 0).toLocaleString('en-US');
            const hitPct = (Number(s.cache_hit_rate || 0) * 100).toFixed(1) + '%';
            const costStr = (s.cost_cny !== null && s.cost_cny !== undefined && isFinite(Number(s.cost_cny)))
                ? ('¥' + Number(s.cost_cny).toFixed(2))
                : ('$' + Number(s.cost_usd || 0).toFixed(4));

            const grid = document.createElement('div');
            grid.className = 'usage-modal-grid';
            [
                [t('usage.tokens'), fmt(s.total_tokens)],
                [t('usage.calls'), fmt(s.calls)],
                [t('usage.hit_rate'), hitPct],
                [t('usage.est_cost'), costStr],
            ].forEach(([kLabel, vText]) => {
                const card = document.createElement('div');
                card.className = 'usage-stat-card';
                const kEl = document.createElement('div');
                kEl.className = 'usage-stat-k';
                kEl.textContent = kLabel;
                const vEl = document.createElement('div');
                vEl.className = 'usage-stat-v';
                vEl.textContent = vText;
                card.appendChild(kEl);
                card.appendChild(vEl);
                grid.appendChild(card);
            });
            body.appendChild(grid);

            const skills = Array.isArray(s.by_skill) ? s.by_skill : [];
            if (skills.length) {
                const sub = document.createElement('div');
                sub.className = 'usage-skill-title';
                sub.textContent = t('usage.by_skill');
                body.appendChild(sub);

                const tbl = document.createElement('table');
                tbl.className = 'usage-skill-table';
                const tb = document.createElement('tbody');
                skills.slice(0, 10).forEach((row) => {
                    const tr = document.createElement('tr');
                    const tdName = document.createElement('td');
                    tdName.textContent = String(row.skill || '');
                    const tdCalls = document.createElement('td');
                    tdCalls.textContent = fmt(row.calls) + ' 次';
                    const tdTok = document.createElement('td');
                    tdTok.textContent = fmt(row.tokens);
                    const tdCost = document.createElement('td');
                    tdCost.textContent = (row.cost_cny !== null && row.cost_cny !== undefined && isFinite(Number(row.cost_cny)))
                        ? ('¥' + Number(row.cost_cny).toFixed(2))
                        : ('$' + Number(row.cost_usd || 0).toFixed(4));
                    tr.appendChild(tdName);
                    tr.appendChild(tdCalls);
                    tr.appendChild(tdTok);
                    tr.appendChild(tdCost);
                    tb.appendChild(tr);
                });
                tbl.appendChild(tb);
                body.appendChild(tbl);
            } else {
                const emptyEl = document.createElement('div');
                emptyEl.className = 'usage-empty';
                emptyEl.textContent = t('usage.empty');
                body.appendChild(emptyEl);
            }

            const searchProviders = Array.isArray(s.search_by_provider) ? s.search_by_provider : [];
            if (searchProviders.length || Number(s.search_calls || 0) > 0) {
                const sTitle = document.createElement('div');
                sTitle.className = 'usage-skill-title';
                sTitle.textContent = t('usage.search_section');
                body.appendChild(sTitle);

                const sTbl = document.createElement('table');
                sTbl.className = 'usage-skill-table';
                const sTb = document.createElement('tbody');
                searchProviders.forEach((sp) => {
                    const tr = document.createElement('tr');
                    const tdProv = document.createElement('td');
                    const provName = String(sp.provider || '');
                    tdProv.textContent = sp.estimated
                        ? (provName + '（' + t('usage.tavily_est_note') + '）')
                        : provName;
                    const tdCnt = document.createElement('td');
                    tdCnt.textContent = fmt(sp.calls) + ' 次';
                    const tdCost = document.createElement('td');
                    tdCost.textContent = (sp.cost_cny !== null && sp.cost_cny !== undefined && isFinite(Number(sp.cost_cny)))
                        ? ('¥' + Number(sp.cost_cny).toFixed(2))
                        : ('$' + Number(sp.cost_usd || 0).toFixed(4));
                    tr.appendChild(tdProv);
                    tr.appendChild(tdCnt);
                    tr.appendChild(tdCost);
                    sTb.appendChild(tr);
                });
                sTbl.appendChild(sTb);
                body.appendChild(sTbl);
            }

            const unknownN = Number(s.unknown_model_calls || 0);
            const baseNote = String(s.cost_note || '估算，以 DeepSeek 账单为准');
            foot.textContent = unknownN > 0
                ? (baseNote + ' · ' + t('usage.unknown_models').replace('{n}', String(unknownN)))
                : baseNote;
        } catch (_) {
            body.textContent = t('usage.empty');
        }
    }

    periods.forEach((p) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'usage-tab-btn';
        b.textContent = p.label;
        b.addEventListener('click', () => _loadPeriod(p.key));
        tabBtns[p.key] = b;
        tabs.appendChild(b);
    });

    box.appendChild(tabs);
    box.appendChild(body);
    box.appendChild(foot);
    backdrop.appendChild(box);
    document.body.appendChild(backdrop);
    _loadPeriod('today');
}

/**
 * 刷新侧栏底部的「今日用量与估算金额」。
 *
 * 仅展示，不拦截、不弹警告；用裸 fetch 而不是 api()：失败时静默隐藏。
 */
// #region usage_today_poll
async function loadUsageToday() {
    if (typeof _companySwitchInFlight !== 'undefined' && _companySwitchInFlight) return;
    const el = $('usage-today');
    if (!el) return;
    if (!currentCompanyId) { el.hidden = true; return; }
    if (!el.dataset.usageClickBound) {
        el.dataset.usageClickBound = '1';
        el.addEventListener('click', openUsagePanel);
    }
    try {
        // 加时间戳 + no-store：额度与费用实时变化，禁止浏览器缓存旧响应
        const opts = _buildApiOpts('GET', null, TOKEN, currentCompanyId);
        opts.cache = 'no-store';
        const r = await fetch('/api/trade/usage/today?_=' + Date.now(), opts);
        if (!r.ok) { el.hidden = true; return; }
        const d = await r.json();
        const used = Number(d.used) || 0;
        const limit = Number(d.limit) || 0;
        el.hidden = false;
        if (d.read_failed) {
            // 复审任务 7：读取失败时显示提示文案，不误报超限也不显示假 0
            el.classList.remove('over');
            el.classList.add('warn');
            el.textContent = formatUsageLine(d, t);
            return;
        }
        // 保留原有的今日 token 上限颜色提示（仅提示不拦截）；新增金额展示不加警告样式
        el.classList.toggle('over', !!d.exceeded);
        el.classList.toggle('warn', !d.exceeded && limit > 0 && used >= limit * 0.8);
        el.textContent = formatUsageLine(d, t);
    } catch(_) {
        el.hidden = true;
    }
}
// #endregion usage_today_poll

// ── 系统更新 ──
let _pendingUpdateTarget = '';

/**
 * 更新前二次确认：展示当前版本 + 本次要安装的目标提交短 SHA。
 *
 * 目标 SHA 来自预览接口，并原样带到 /system/update —— 后端钉在这个提交上，
 * 保证"确认框看到的版本 = 实际安装的版本"（2026-10-28 口径）。
 * 预览失败时退回通用文案（确认本身不能因网络失败被跳过）。
 */
async function _confirmTradeUpdate() {
    let current = '';
    let target = '';
    _pendingUpdateTarget = '';
    try {
        const r = await fetch('/api/status?_=' + Date.now(), { cache: 'no-store' });
        if (r.ok) {
            const d = await r.json();
            current = d.version || '';
        }
    } catch(_) { /* 版本信息拿不到不影响确认 */ }
    try {
        const r = await fetch('/api/trade/system/update-preview?_=' + Date.now(), {
            cache: 'no-store',
            headers: {'X-Hermes-Session-Token': TOKEN},
        });
        if (r.ok) {
            const d = await r.json();
            // 打包态只提示版本与下载链接，不触发任何自动下载/替换
            if (d && d.packaged) {
                const msg = d.message || (d.has_update
                    ? '发现新版本，请前往下载页获取最新安装包。'
                    : '当前已是最新版本。');
                const full = d.download_url ? (msg + '\n下载地址：' + d.download_url) : msg;
                toast(full, {sticky: Boolean(d.has_update)});
                return false;
            }
            if (d.ok && d.sha) {
                _pendingUpdateTarget = d.sha;
                target = d.short || d.sha.slice(0, 8);
            }
        }
    } catch(_) { /* 预览失败：后端会临场取 main，确认照常进行 */ }
    const msg = (current || target)
        ? t('sys.update_confirm_current')
            .replace('{current}', current || '?')
            .replace('{target}', target || '?')
        : t('sys.update_confirm');
    return confirm(msg);
}

/**
 * 更新完成后露出「重启」按钮（更新不再自动重启）。
 *
 * 为什么不自动重启：新代码起不来时旧服务还在，用户可以先看到更新结果、
 * 再决定何时重启；这是 audit P1-10 明确允许的替代方案。
 */
function _showRestartPrompt() {
    const rb = $('system-restart-btn');
    // 升级进行中绝不露出：此时重启会把升级打断，按钮必须等升级结束才出现
    if (rb && !_tradeUpdateInFlight) rb.hidden = false;
}

// #region update-error-text
/**
 * 把升级失败结果拼成一段时间不会消失的提示文本。
 *
 * 优先保留 errors 与全部带 ❌ / ⚠ 的关键行，再附上最后 4 行（避免非关键刷屏把
 * 真正报错挤掉），末尾附上 log_path 方便排查。
 */
function _updateErrorText(resp) {
    const err = (resp && (resp.error || (resp.errors && resp.errors.join('; ')))) || '未知原因';
    let text = '❌ 更新失败：' + err;
    const msgs = (resp && resp.messages) || [];
    const lines = [];
    const seen = new Set();
    const pushUnique = (line) => {
        const s = String(line || '').trim();
        if (!s || seen.has(s)) return;
        seen.add(s);
        lines.push(s);
    };
    if (resp && Array.isArray(resp.errors)) {
        for (const e of resp.errors) pushUnique('❌ ' + e);
    }
    for (const m of msgs) {
        const s = String(m || '');
        if (s.includes('❌') || s.includes('⚠')) pushUnique(s);
    }
    for (const m of msgs.slice(-4)) {
        pushUnique(m);
    }
    if (lines.length) {
        text += '\n\n' + lines.join('\n');
    }
    if (resp && resp.log_path) {
        text += '\n\n详细日志：' + resp.log_path;
    }
    return text;
}
// #endregion update-error-text

// 更新与重启必须串行：升级请求还在跑时点重启，watchdog 会把跑升级的进程
// 一起杀掉，pip 安装 / 模板同步 / 数据库检查全部中断
// （2026-11-11 实测：用户在 Step 3/7 点了重启，升级只做了一半）。
let _tradeUpdateInFlight = false;
// 升级前重启按钮是否已经可见（Hermes 升级等场景会提前露出）——
// 升级期间先收起，升级失败时按原样恢复。
let _restartPromptBeforeUpdate = false;

function _setUpdateInFlight(active) {
    _tradeUpdateInFlight = active;
    const rb = document.getElementById('system-restart-btn');
    if (!rb) return;
    rb.disabled = active;
    if (active) {
        // 升级期间收起重启按钮：它属于「升级完成后」的动作。提前露出来
        // 用户就会在升级途中点它，把升级线程一起杀掉（2026-11-11 实测）。
        _restartPromptBeforeUpdate = !rb.hidden;
        rb.hidden = true;
    } else if (_restartPromptBeforeUpdate) {
        rb.hidden = false;
        _restartPromptBeforeUpdate = false;
    }
}

// #region update-job
let _updatePollTimer = null;
let _updatePollRestoreBtn = null;
let _updatePollFailCount = 0;

/**
 * 拉取一次升级状态（单次 10 秒超时，不设总超时，避免慢网把轮询掐断）。
 */
async function _fetchUpdateStatus(fetchFn) {
    const fn = fetchFn || fetch;
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const tid = ctrl ? setTimeout(() => ctrl.abort(), 10000) : null;
    try {
        const headers = {};
        if (typeof TOKEN !== 'undefined' && TOKEN) {
            headers['X-Hermes-Session-Token'] = TOKEN;
        }
        const r = await fn('/api/trade/system/update-status?_=' + Date.now(), {
            cache: 'no-store',
            headers: headers,
            signal: ctrl ? ctrl.signal : undefined,
        });
        if (!r || !r.ok) return null;
        return await r.json();
    } catch (_) {
        return null;
    } finally {
        if (tid) clearTimeout(tid);
    }
}

/**
 * 按后端返回的真实状态同步界面（按钮文字、重启按钮显隐、结果提示）。
 */
function _applyUpdateStatusUI(status, btn) {
    if (!status) return;
    const rb = document.getElementById('system-restart-btn');
    if (status.state === 'running') {
        _setUpdateInFlight(true);
        if (rb) rb.hidden = true;
        if (btn) {
            const msgs = status.messages || [];
            const lastMsg = msgs.length ? String(msgs[msgs.length - 1]).trim() : '';
            const stepLabel = status.step ? (status.step + (lastMsg ? ' · ' + lastMsg.slice(0, 28) : '')) : '更新中';
            const span = btn.querySelector('.btn-label') || btn;
            if (span && span.textContent !== undefined) {
                btn.title = lastMsg || stepLabel;
                if (btn.dataset) btn.dataset.updateStep = status.step || '';
            }
        }
        return;
    }

    // 终态：停止轮询并恢复更新按钮
    if (_updatePollTimer) {
        clearTimeout(_updatePollTimer);
        _updatePollTimer = null;
    }
    if (_updatePollRestoreBtn) {
        try { _updatePollRestoreBtn(); } catch (_) {}
        _updatePollRestoreBtn = null;
    }
    _setUpdateInFlight(false);

    if (status.state === 'succeeded') {
        if (status.restart_ready && rb) {
            rb.hidden = false;
            rb.disabled = false;
        }
        const appliedShort = (status.target_sha || _pendingUpdateTarget || '').slice(0, 8);
        const suffix = appliedShort ? '（目标 ' + appliedShort + '）' : '';
        toast(t('sys.update_done') + suffix);
        if (status.warnings && status.warnings.length) {
            toast('⚠️ 升级完成，但有 ' + status.warnings.length + ' 项警告：' + status.warnings.join('; '),
                {sticky: true});
        }
        return;
    }

    if (status.state === 'failed') {
        if (rb) rb.hidden = true;
        toast(_updateErrorText(status), {sticky: true});
    }
}

/**
 * 启动升级状态轮询（默认每 2 秒一次，不设总超时）。
 * 单次请求失败不算升级失败；连续失败 3 次提示「暂时连不上本机服务」但继续轮询。
 */
function _startUpdatePolling(opts) {
    const o = opts || {};
    const intervalMs = typeof o.intervalMs === 'number' ? o.intervalMs : 2000;
    const btn = o.btn || document.querySelector('#system-update-btn');
    const fetchFn = o.fetchFn || null;
    if (_updatePollTimer) {
        clearTimeout(_updatePollTimer);
        _updatePollTimer = null;
    }
    _updatePollFailCount = 0;

    async function tick() {
        const status = await _fetchUpdateStatus(fetchFn);
        if (!status) {
            _updatePollFailCount += 1;
            if (_updatePollFailCount === 3) {
                toast('⚠️ 暂时连不上本机服务，正在重试查询升级状态…');
            }
            _updatePollTimer = setTimeout(tick, intervalMs);
            return;
        }
        _updatePollFailCount = 0;
        _applyUpdateStatusUI(status, btn);
        if (status.state === 'running') {
            _updatePollTimer = setTimeout(tick, intervalMs);
        }
    }

    // 立即先查一次，随后按间隔轮询
    return tick();
}

/**
 * 页面加载后检查是否已有进行中或已完成待重启的升级任务。
 */
async function resumeUpdateStatusIfNeeded(opts) {
    const o = opts || {};
    const fetchFn = o.fetchFn || null;
    const btn = o.btn || document.querySelector('#system-update-btn');
    const status = await _fetchUpdateStatus(fetchFn);
    if (!status || status.state === 'idle') return status;
    if (status.state === 'running') {
        if (btn && !_updatePollRestoreBtn && typeof _setBtnWait === 'function') {
            _updatePollRestoreBtn = _setBtnWait(btn, 'UPDATING', '更新中');
        }
        _applyUpdateStatusUI(status, btn);
        _startUpdatePolling({ intervalMs: o.intervalMs, btn: btn, fetchFn: fetchFn });
    } else if (status.state === 'succeeded' && status.restart_ready) {
        const rb = document.getElementById('system-restart-btn');
        if (rb) {
            rb.hidden = false;
            rb.disabled = false;
        }
    }
    return status;
}

async function doTradeUpdate(e, opts) {
    const o = opts || {};
    // 用 currentTarget 或回退到事件对象，再不行直接查 DOM
    const btn = (e && (e.currentTarget || e.target)) || document.querySelector('#system-update-btn');
    if (!btn) return;
    if (!o.skipConfirm && !(await _confirmTradeUpdate())) return;
    if (!_updatePollRestoreBtn) {
        _updatePollRestoreBtn = _setBtnWait(btn, 'UPDATING', '更新中');
    }
    const restoreBtn = () => {
        if (_updatePollRestoreBtn) {
            _updatePollRestoreBtn();
            _updatePollRestoreBtn = null;
        }
    };
    _setUpdateInFlight(true);
    toast(t('sys.updating_now'));
    try {
        const resp = await api('POST', '/api/trade/system/update',
            {target_sha: _pendingUpdateTarget || null},
            {'X-Confirm-Update': 'yes'});
        if (!resp) {
            restoreBtn();
            _setUpdateInFlight(false);
            return;
        }
        if (resp.job_id && (resp.ok || resp.already_running)) {
            await _startUpdatePolling({ intervalMs: o.intervalMs, btn: btn, fetchFn: o.fetchFn });
            return;
        }
        if (resp.error || (resp.errors && resp.errors.length)) {
            toast(_updateErrorText(resp), {sticky: true});
        } else {
            toast(t('sys.update_unknown'));
        }
    } catch (_) {
        toast(t('sys.update_network'));
    }
    restoreBtn();
    _setUpdateInFlight(false);
}
// #endregion update-job

// ── 数据备份 ──
async function doRestartTrade(e) {
    const btn = (e && (e.currentTarget || e.target)) || document.querySelector('#system-restart-btn');
    if (!btn) return;
    // 升级还在跑：重启会中断升级。后端同样会 409，这里提前拦下少一次往返。
    if (_tradeUpdateInFlight) {
        toast(t('sys.restart_busy_update'));
        return;
    }
    const restoreBtn = _setBtnWait(btn, 'RESTARTING', '重启中');
    toast(t('sys.restart_toast'));
    let triggered = true;
    try {
        const resp = await api('POST', '/api/trade/system/restart');
        if (resp && resp.ok) {
            toast(t('sys.restart_ok'));
        } else if (resp) {
            toast(t('sys.restart_fail') + (resp.error || ''));
            triggered = false;
        } else {
            // api() 已经 toast 过具体原因（如 409 更新中）；服务没动，
            // 不能空等重启 —— 否则 120 秒后再弹一条误导性的「重启超时」。
            triggered = false;
        }
    } catch(e) {
        // 连接被掐断通常说明重启已经开始了
        toast(t('sys.restart_wait'));
    }
    if (!triggered) {
        restoreBtn();
        return;
    }
    _waitForRestartAndReload(() => {
        restoreBtn();
    });
}

