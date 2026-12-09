'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

const ZH_DICT = {
    'usage.today': '今日 {used} / {limit} tokens',
    'usage.unlimited': '今日 {used} tokens',
    'usage.cost': ' · 约 ¥{cny}',
    'usage.read_failed': '今日用量读取失败',
};
const tr = (k) => ZH_DICT[k] || k;

const { formatUsageLine } = loadRegion('usage_line', '{ formatUsageLine }');

test('formatUsageLine: 有上限 + 有人民币金额时格式化千分位与约 ¥ 金额', () => {
    const out = formatUsageLine({ used: 12345, limit: 20000000, exceeded: false, cost_cny: 0.82 }, tr);
    assert.equal(out, '今日 12,345 / 20,000,000 tokens · 约 ¥0.82');
});

test('formatUsageLine: 无上限（limit=0）时省略上限部分', () => {
    const out = formatUsageLine({ used: 54321, limit: 0, exceeded: false, cost_cny: 1.5 }, tr);
    assert.equal(out, '今日 54,321 tokens · 约 ¥1.50');
});

test('formatUsageLine: 已超上限时文案不含任何警告/拦截字样', () => {
    const out = formatUsageLine({ used: 25000000, limit: 20000000, exceeded: true, cost_cny: 2.95 }, tr);
    assert.equal(out, '今日 25,000,000 / 20,000,000 tokens · 约 ¥2.95');
    assert.doesNotMatch(out, /超额|警告|拦截|限制|warn|over/i);
});

test('formatUsageLine: cost_cny 为 null 时不显示 ¥ 金额', () => {
    const out = formatUsageLine({ used: 9999, limit: 0, exceeded: false, cost_cny: null }, tr);
    assert.equal(out, '今日 9,999 tokens');
    assert.doesNotMatch(out, /¥/);
});

test('formatUsageLine: 含搜索费用合并后的合计金额正确且无 warn 样式', () => {
    const out = formatUsageLine(
        { used: 5000, limit: 0, cost_cny: 1.25, search_calls: 3, search_cost_cny: 0.05 },
        tr,
    );
    assert.equal(out, '今日 5,000 tokens · 约 ¥1.25');
    assert.doesNotMatch(out, /warn|over|警告|拦截/i);
});


test('formatUsageLine: read_failed=true 时显示读取失败提示，不显示假 0', () => {
    const out = formatUsageLine({ used: 0, limit: 20000000, read_failed: true, cost_cny: null }, tr);
    assert.equal(out, '今日用量读取失败');
    assert.doesNotMatch(out, /0\s*tokens/);
});

test('loadUsageToday: 收到 read_failed=true 时展示失败文案并标记 warn', async () => {
    const cls = new Set(['over']);
    const el = {
        hidden: true,
        textContent: '',
        dataset: {},
        addEventListener: () => {},
        classList: {
            add: (c) => cls.add(c),
            remove: (c) => cls.delete(c),
            toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)),
        },
    };
    const { loadUsageToday } = loadRegion('usage_today_poll', '{ loadUsageToday }', {
        $: (id) => (id === 'usage-today' ? el : null),
        currentCompanyId: 1,
        TOKEN: 'tok',
        _buildApiOpts: () => ({}),
        openUsagePanel: () => {},
        t: tr,
        formatUsageLine,
        fetch: async () => ({
            ok: true,
            json: async () => ({ used: 0, limit: 1000, exceeded: false, read_failed: true }),
        }),
    });
    await loadUsageToday();
    assert.equal(el.hidden, false);
    assert.equal(el.textContent, '今日用量读取失败');
    assert.equal(cls.has('warn'), true);
    assert.equal(cls.has('over'), false);
});
