const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const custSrc = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'customers.js'), 'utf8');
const start = custSrc.indexOf('// #region order-prefill');
const end = custSrc.indexOf('// #endregion order-prefill');
assert.ok(start > 0 && end > start, 'customers.js 应包含 order-prefill region');

const sandbox = {};
vm.runInNewContext(custSrc.slice(start, end), sandbox);
const { _applyOrderPrefillToFields } = sandbox;

test('M6: 自动预填仅填充空字段或先前预填字段，绝不覆盖用户手填内容', () => {
    const els = {
        payment_terms: { value: '', dataset: {} },
        incoterm: { value: 'EXW 手填值', dataset: { manual: '1' } },
        port_of_loading: { value: '已有未标值', dataset: {} },
        lead_time_text: { value: '', dataset: {} },
    };

    const filled1 = _applyOrderPrefillToFields(
        {
            payment_terms: '50% T/T',
            incoterm: 'CIF Hamburg',
            port_of_loading: 'Ningbo',
            lead_time_text: '25天',
        },
        els,
    );
    assert.equal(filled1, 2);
    assert.equal(els.payment_terms.value, '50% T/T');
    assert.equal(els.payment_terms.dataset.prefilled, '1');
    assert.equal(els.lead_time_text.value, '25天');
    // 手填字段与已有非预填字段均保持原样
    assert.equal(els.incoterm.value, 'EXW 手填值');
    assert.equal(els.port_of_loading.value, '已有未标值');

    // 切换客户：新客户无 lead_time_text 时清掉上一个客户的预填值，手填字段仍不动
    const filled2 = _applyOrderPrefillToFields(
        { payment_terms: '100% L/C' },
        els,
    );
    assert.equal(filled2, 1);
    assert.equal(els.payment_terms.value, '100% L/C');
    assert.equal(els.lead_time_text.value, '');
    assert.equal(els.lead_time_text.dataset.prefilled, undefined);
    assert.equal(els.incoterm.value, 'EXW 手填值');
});

test('M6: 编辑订单模式不触发自动预填，仅新建模式渲染 #order-prefill-bar', () => {
    const fnIdx = custSrc.indexOf('function showOrderEditModal');
    assert.ok(fnIdx > 0 && start > fnIdx, 'customers.js 应包含 showOrderEditModal');
    const fnBody = custSrc.slice(fnIdx, start);
    assert.ok(fnBody.includes("if (!isEdit)"), '应仅在 !isEdit 分支触发预填');
    assert.ok(fnBody.includes("_loadOrderPrefill(presetCid)"), '带 presetCid 时应自动预填');
    assert.ok(fnBody.includes("_loadOrderPrefill(sel.value)"), '切换客户下拉时应触发预填');
});

function _makePrefillHarness(apiImpl) {
    const dom = {
        'order-prefill-bar': { style: { display: 'none' }, innerHTML: '' },
        'order-cust-sel': { value: '1' },
        'order-payment': { value: '', dataset: {} },
        'order-incoterm': { value: '', dataset: {} },
        'order-port': { value: '', dataset: {} },
        'order-lead-time': { value: '', dataset: {} },
    };
    const ctx = {
        $: (id) => dom[id] || null,
        api: apiImpl,
        esc: (s) => String(s || '').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
        currentLang: 'zh',
    };
    vm.runInNewContext(custSrc.slice(start, end), ctx);
    return { dom, _loadOrderPrefill: ctx._loadOrderPrefill };
}

test('C1 M6-1: 切换客户竞态（A 响应晚到、B 响应先到）丢弃 A，表单只留 B 的条款', async () => {
    let resolveA;
    let resolveB;
    const h = _makePrefillHarness((_method, url) => {
        if (url.includes('/customers/1/')) {
            return new Promise((r) => { resolveA = r; });
        }
        if (url.includes('/customers/2/')) {
            return new Promise((r) => { resolveB = r; });
        }
        return Promise.resolve(null);
    });

    h.dom['order-cust-sel'].value = '1';
    const pA = h._loadOrderPrefill('1');
    h.dom['order-cust-sel'].value = '2';
    const pB = h._loadOrderPrefill('2');

    // B 先返回
    resolveB({ fields: { payment_terms: '100% L/C', incoterm: 'CIF Hamburg' }, extra_terms: [], latest_order_ref: 'B-001' });
    await pB;
    assert.equal(h.dom['order-payment'].value, '100% L/C');
    assert.equal(h.dom['order-incoterm'].value, 'CIF Hamburg');
    assert.ok(h.dom['order-prefill-bar'].innerHTML.includes('B-001'));

    // A 晚到返回：必须被丢弃，不能覆盖 B
    resolveA({ fields: { payment_terms: '30% T/T', incoterm: 'FOB Ningbo' }, extra_terms: [], latest_order_ref: 'A-999' });
    await pA;
    assert.equal(h.dom['order-payment'].value, '100% L/C');
    assert.equal(h.dom['order-incoterm'].value, 'CIF Hamburg');
    assert.ok(!h.dom['order-prefill-bar'].innerHTML.includes('A-999'));
});

test('C2 M6-2: A 预填成功后切 B 且 B 拉取失败，立即清空 A 的残留预填与参考条', async () => {
    const h = _makePrefillHarness((_method, url) => {
        if (url.includes('/customers/1/')) {
            return Promise.resolve({
                fields: { payment_terms: '30% T/T', incoterm: 'FOB Ningbo' },
                extra_terms: [],
                latest_order_ref: 'A-001',
            });
        }
        // B 拉取失败返回 null
        return Promise.resolve(null);
    });

    h.dom['order-cust-sel'].value = '1';
    await h._loadOrderPrefill('1');
    assert.equal(h.dom['order-payment'].value, '30% T/T');
    assert.equal(h.dom['order-prefill-bar'].style.display, 'block');

    h.dom['order-cust-sel'].value = '2';
    await h._loadOrderPrefill('2');
    assert.equal(h.dom['order-payment'].value, '');
    assert.equal(h.dom['order-incoterm'].value, '');
    assert.equal(h.dom['order-prefill-bar'].style.display, 'none');
    assert.equal(h.dom['order-prefill-bar'].innerHTML, '');
});

test('P2-1: presetCid 模式（order-cust-sel 隐藏且 value 为空）正常预填，且下拉值变更时丢弃过期响应', async () => {
    const h = _makePrefillHarness(() => Promise.resolve({
        fields: { payment_terms: '30% T/T', incoterm: 'FOB Ningbo' },
        extra_terms: [],
        latest_order_ref: 'P-001',
    }));

    // presetCid 模式：order-cust-sel 存在但 value 为空，不应被误拦截
    h.dom['order-cust-sel'].value = '';
    await h._loadOrderPrefill('7');
    assert.equal(h.dom['order-payment'].value, '30% T/T');
    assert.equal(h.dom['order-prefill-bar'].style.display, 'block');

    // 下拉框已切到别的客户（非空且不等于请求 cid），即使没有新请求也应丢弃不匹配响应
    h.dom['order-payment'].value = '';
    delete h.dom['order-payment'].dataset.prefilled;
    h.dom['order-cust-sel'].value = '9';
    await h._loadOrderPrefill('7');
    assert.equal(h.dom['order-payment'].value, '');
});
