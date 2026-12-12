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
