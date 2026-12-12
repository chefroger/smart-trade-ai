const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const custSrc = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'customers.js'), 'utf8');
const supSrc = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'suppliers.js'), 'utf8');

test('删除 P2-2: 侧滑详情面板与画像页均有删除客户按钮，且删除后关闭侧滑面板', () => {
    assert.ok(custSrc.includes('id="detail-delete-customer"'), '侧滑详情面板应含删除客户按钮');
    assert.ok(custSrc.includes('id="profile-delete-customer"'), '画像页顶栏应含删除客户按钮');
    const fnIdx = custSrc.indexOf('function openDeleteCustomerModal');
    const fnBody = custSrc.slice(fnIdx, fnIdx + 4000);
    assert.ok(fnBody.includes("if ($('customer-detail-panel')) closeCustomerDetail();"), '删除成功后应关闭侧滑面板');
});

test('删除 P2-3: 客户删除确认弹窗列出完整级联范围与订单数/联系人数', () => {
    const fnIdx = custSrc.indexOf('function openDeleteCustomerModal');
    const fnBody = custSrc.slice(fnIdx, fnIdx + 2400);
    for (const kw of ['订单', '联系人', '询盘', '画像事实', '文档库关联', 'total_order_count', 'contact_count']) {
        assert.ok(fnBody.includes(kw), '客户删除确认弹窗应包含：' + kw);
    }
});

test('删除 P2-4 & P2-5: 供应商删除弹窗列明采购单与询价回复，并兼容列表回退计数', () => {
    const fnIdx = supSrc.indexOf('function _spOpenDeleteSupplierModal');
    const fnBody = supSrc.slice(fnIdx, fnIdx + 1200);
    assert.ok(fnBody.includes('采购单') && fnBody.includes('采购询价回复行'), '应提示采购单与采购询价回复行');
    assert.ok(fnBody.includes('contacts_count') && fnBody.includes('products_count') && fnBody.includes('quotes_count'), '应兼容列表回退计数字段');
});
