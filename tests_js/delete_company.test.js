'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

test('deleteCompany: 删除非当前选中的公司时先 switch 到目标公司，带 X-Company-ID 与 X-Confirm-Delete 删除，结束后切回原公司', async () => {
    const calls = [];
    const toasts = [];
    let switchedTo = null;
    let reloaded = 0;

    const { deleteCompany } = loadRegion('delete_company', '{ deleteCompany }', {
        confirm: () => true,
        currentCompanyId: '1',
        api: async (method, path, body, extraHeaders) => {
            calls.push({ method, path, extraHeaders });
            if (method === 'DELETE') return { ok: true };
            return { active_company_id: 2 };
        },
        toast: (msg) => toasts.push(msg),
        onCompanyChange: async (cid) => { switchedTo = cid; },
        loadCompanies: async () => { reloaded += 1; },
        loadCompanyListUI: () => {},
    });

    await deleteCompany(2);

    assert.equal(calls.length, 3);
    assert.equal(calls[0].method, 'POST');
    assert.equal(calls[0].path, '/api/trade/companies/2/switch');
    assert.equal(calls[0].extraHeaders['X-Company-ID'], '2');

    assert.equal(calls[1].method, 'DELETE');
    assert.equal(calls[1].path, '/api/trade/companies/2');
    assert.equal(calls[1].extraHeaders['X-Company-ID'], '2');
    assert.equal(calls[1].extraHeaders['X-Confirm-Delete'], 'yes');

    assert.equal(calls[2].method, 'POST');
    assert.equal(calls[2].path, '/api/trade/companies/1/switch');
    assert.equal(calls[2].extraHeaders['X-Company-ID'], '1');

    assert.equal(switchedTo, null);
    assert.equal(reloaded, 1);
    assert.ok(toasts.includes('已停用'));
});

test('deleteCompany: 删除当前选中的公司（字符串 "1" vs 数字 1）直接删除并触发 onCompanyChange("")', async () => {
    const calls = [];
    let changedTo = 'UNCHANGED';

    const { deleteCompany } = loadRegion('delete_company', '{ deleteCompany }', {
        confirm: () => true,
        currentCompanyId: '1',
        api: async (method, path, body, extraHeaders) => {
            calls.push({ method, path, extraHeaders });
            return { ok: true };
        },
        toast: () => {},
        onCompanyChange: async (cid) => { changedTo = cid; },
        loadCompanies: async () => {},
        loadCompanyListUI: () => {},
    });

    await deleteCompany(1);

    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, 'DELETE');
    assert.equal(calls[0].path, '/api/trade/companies/1');
    assert.equal(calls[0].extraHeaders['X-Company-ID'], '1');
    assert.equal(calls[0].extraHeaders['X-Confirm-Delete'], 'yes');
    assert.equal(changedTo, '');
});
