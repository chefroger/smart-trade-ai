'use strict';

/**
 * 终审工单 P3-J：将 2026-11-28 审计修复项改为真正的前端行为测试（零 npm 依赖）。
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { loadRegion } = require('./_extract');

const ROOT = path.resolve(__dirname, '..');

function makeCtx() {
    const gradient = { addColorStop() {} };
    return new Proxy({}, {
        get(target, prop) {
            if (prop === 'measureText') return () => ({ width: 40 });
            if (prop === 'createLinearGradient' || prop === 'createConicGradient') return () => gradient;
            if (prop === 'canvas') return null;
            if (prop in target) return target[prop];
            return () => {};
        },
        set(target, prop, value) { target[prop] = value; return true; },
    });
}

function _matchesSimpleSelector(el, sel) {
    const attrMatch = sel.match(/^(\.[A-Za-z0-9_-]+)?\[([A-Za-z0-9_-]+)="([^"]*)"\]$/);
    if (attrMatch) {
        const cls = attrMatch[1] ? attrMatch[1].slice(1) : null;
        const k = attrMatch[2];
        const v = attrMatch[3];
        const clsOk = !cls || String(el.className || '').split(/\s+/).includes(cls) || el.classList.contains(cls);
        return clsOk && el.getAttribute(k) === v;
    }
    if (sel.startsWith('.')) {
        const cls = sel.slice(1);
        return String(el.className || '').split(/\s+/).includes(cls) || el.classList.contains(cls);
    }
    return false;
}

function makeEl(tag) {
    const handlers = {};
    const el = {
        tagName: String(tag || 'div').toUpperCase(),
        children: [],
        parentNode: null,
        className: '',
        id: '',
        textContent: '',
        disabled: false,
        title: '',
        style: {},
        attrs: {},
        dataset: {},
        offsetWidth: 120,
        clientWidth: 480,
        clientHeight: 360,
        scrollTop: 0,
        scrollHeight: 0,
        classList: {
            _s: new Set(),
            add(c) { this._s.add(c); },
            remove(c) { this._s.delete(c); },
            toggle(c, on) { if (on === undefined ? !this._s.has(c) : on) this._s.add(c); else this._s.delete(c); },
            contains(c) { return this._s.has(c); },
        },
        appendChild(c) { this.children.push(c); c.parentNode = this; return c; },
        removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); c.parentNode = null; },
        insertBefore(c) { this.children.push(c); c.parentNode = this; return c; },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        removeAttribute(k) { delete this.attrs[k]; },
        getAttribute(k) { return this.attrs[k]; },
        addEventListener(type, fn) { (handlers[type] = handlers[type] || []).push(fn); },
        removeEventListener() {},
        focus() {},
        remove() { if (this.parentNode) this.parentNode.removeChild(this); },
        querySelectorAll(sel) {
            const out = [];
            const walk = (node) => {
                for (const ch of node.children || []) {
                    if (_matchesSimpleSelector(ch, sel)) out.push(ch);
                    walk(ch);
                }
            };
            walk(this);
            return out;
        },
        querySelector(sel) {
            const list = this.querySelectorAll(sel);
            return list.length ? list[0] : null;
        },
        getContext() { return makeCtx(); },
        _handlers: handlers,
        _click() { (handlers.click || []).forEach((fn) => fn({})); },
    };
    return el;
}

function loadWaitEnv() {
    const body = makeEl('body');
    const doc = {
        body,
        hidden: false,
        createElement: (tag) => makeEl(tag),
        createTextNode: (text) => { const e = makeEl('#text'); e.textContent = String(text); return e; },
        getElementById: () => null,
        addEventListener() {},
    };
    const win = {
        devicePixelRatio: 1,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame() {},
        addEventListener() {},
        removeEventListener() {},
        matchMedia: () => ({ matches: true }),
    };
    const { TradeWait } = loadRegion('wait', '{ TradeWait: global.TradeWait }', {
        window: win,
        global: win,
        document: doc,
        localStorage: { getItem: () => null, setItem() {} },
        setInterval: () => 1,
        clearInterval() {},
        performance: { now: () => 0 },
    });
    return { TradeWait, host: makeEl('div') };
}

function _collectText(el) {
    let s = el.textContent || '';
    for (const ch of el.children || []) s += ' ' + _collectText(ch);
    return s;
}

test('P2-4 / P2-B / P3-H: wait.js 重试按钮在运行中禁用，终态启用，并正确处理成功/错误/null 回调', async () => {
    const { TradeWait, host } = loadWaitEnv();
    const calls = [];
    let nextReply = { status: 'hit', overall_rating: 'low', ms: 420 };

    const w = TradeWait.mount(host, {
        mode: 'task',
        title: '背调测试',
        onRetrySource(src) {
            calls.push(src);
            return Promise.resolve(nextReply);
        },
    });
    w.push({ type: 'job_start', target: 'fictional.org', budget: 60 });
    w.push({ type: 'source_start', source: 'rdap', label: 'RDAP' });
    w.push({ type: 'source_done', source: 'rdap', status: 'error', error_code: 'network', retryable: true, ms: 300 });

    const btn = w.logEl.querySelector('.sw-retry-btn');
    assert.ok(btn, '可重试失败层应渲染 .sw-retry-btn');
    // 运行中必须禁用且点击不触发回调
    assert.equal(btn.disabled, true);
    assert.equal(btn.getAttribute('data-pending-retry'), '1');
    btn._click();
    assert.equal(calls.length, 0);

    // 进入终态后自动启用，且移除 data-pending-retry
    w.finish({ phase: 'acquired', verdict: 'incomplete' });
    assert.equal(btn.disabled, false);
    assert.equal(btn.getAttribute('data-pending-retry'), undefined);

    // 1) 终态点击成功回调：记录重试结果并刷新底栏结论
    btn._click();
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(calls, ['rdap']);
    assert.match(_collectText(w.logEl), /重试结果：命中/);
    assert.match(_collectText(w.verdictEl), /low/);
    assert.equal(btn.disabled, true);

    // 2) 错误回调（P3-H）：写失败日志并恢复按钮可点
    btn.disabled = false;
    nextReply = { error: '此任务没有可合并的报告，请重新发起背调' };
    btn._click();
    await new Promise((r) => setImmediate(r));
    assert.match(_collectText(w.logEl), /重试失败：此任务没有可合并的报告/);
    assert.equal(btn.disabled, false);

    // 3) null 回调：恢复按钮可点
    nextReply = null;
    btn._click();
    await new Promise((r) => setImmediate(r));
    assert.equal(btn.disabled, false);

    w.destroy();
});

test('P3-H: _retryOsintSource 收到 400 + detail 时返回 {error} 对象', async () => {
    const fakeFetch = async () => ({
        ok: false,
        status: 400,
        json: async () => ({ detail: '此任务没有可合并的报告，请重新发起背调' }),
    });
    const { _retryOsintSource } = loadRegion('osint_retry', '{ _retryOsintSource }', {
        fetch: fakeFetch,
        TOKEN: 'tok-test',
        currentCompanyId: 1,
    });
    const res = await _retryOsintSource(99, 'rdap');
    assert.deepEqual(res, { error: '此任务没有可合并的报告，请重新发起背调' });
});

function _extractSanitizeConfig(sourceText, anchor) {
    const idx = sourceText.indexOf(anchor);
    assert.ok(idx >= 0, `未找到定位锚点 ${anchor}`);
    const slice = sourceText.slice(idx);
    const m = slice.match(/DOMPurify\.sanitize\([^,]+,\s*(\{[\s\S]*?\})\s*\)/);
    assert.ok(m, '未找到 DOMPurify.sanitize 配置对象');
    return vm.runInNewContext('(' + m[1] + ')');
}

test('P2-3: chat.js 与 views.js 的 DOMPurify 配置解析结果一致，含 details/summary 且排除危险标签与属性', () => {
    const chatCfg = _extractSanitizeConfig(
        fs.readFileSync(path.join(ROOT, 'static/js/chat.js'), 'utf8'),
        'targetEl.innerHTML = DOMPurify.sanitize(raw,',
    );
    const viewsCfg = _extractSanitizeConfig(
        fs.readFileSync(path.join(ROOT, 'static/js/views.js'), 'utf8'),
        'respDiv.innerHTML = DOMPurify.sanitize(raw,',
    );

    assert.deepEqual([...chatCfg.ALLOWED_TAGS].sort(), [...viewsCfg.ALLOWED_TAGS].sort());
    assert.deepEqual([...chatCfg.ALLOWED_ATTR].sort(), [...viewsCfg.ALLOWED_ATTR].sort());
    assert.equal(chatCfg.ALLOW_DATA_ATTR, false);
    assert.equal(viewsCfg.ALLOW_DATA_ATTR, false);

    assert.ok(chatCfg.ALLOWED_TAGS.includes('details'));
    assert.ok(chatCfg.ALLOWED_TAGS.includes('summary'));
    for (const forbidden of ['script', 'style', 'iframe', 'form', 'input', 'object', 'embed']) {
        assert.ok(!chatCfg.ALLOWED_TAGS.includes(forbidden), `不应放行危险标签 ${forbidden}`);
    }
    for (const attr of chatCfg.ALLOWED_ATTR) {
        assert.ok(!/^on/i.test(attr) && attr !== 'style' && attr !== 'id', `不应放行危险属性 ${attr}`);
    }
});

test('P2-8 & P3-17: _spNextPollMiss 连续 3 次空响应才停止，中间成功清零，且不再写死 budget: 180', () => {
    const { _spNextPollMiss } = loadRegion('sp_poll_miss', '{ _spNextPollMiss }');
    assert.deepEqual(_spNextPollMiss(0, false), { count: 1, stop: false });
    assert.deepEqual(_spNextPollMiss(1, false), { count: 2, stop: false });
    assert.deepEqual(_spNextPollMiss(2, false), { count: 3, stop: true });
    assert.deepEqual(_spNextPollMiss(2, true), { count: 0, stop: false });

    const supJs = fs.readFileSync(path.join(ROOT, 'static/js/suppliers.js'), 'utf8');
    assert.doesNotMatch(supJs, /budget\s*:\s*180/);
});
