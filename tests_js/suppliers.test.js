/**
 * 供应商管理一期 · 第一批 前端基础用例（A13）：
 * 覆盖名录列表渲染、比价按单位分组、自产三态、过期标灰、换算标记与 XSS 转义。
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

function loadSuppliersUi() {
    const escMap = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    const esc = (s) => String(s || '').replace(/[&<>"']/g, (ch) => escMap[ch]);
    return loadRegion(
        'suppliers-ui',
        '{ _spBuildDirectoryRowsHtml, _spBuildCompareGroupsHtml, _spBuildScreeningSectionHtml, _spFormatSelfProduced, _spFormatPriceCell, _spFormatQuotedAt, _spBuildRfqRowsHtml, _spBuildRfqResponsesHtml, _spFormatRfqStatus, _spBuildRfqSupplierOptionsHtml, _spRfqAddNeedsConfirm, _spBuildPoRowsHtml, _spFormatCutoffBadge, _spBuildConsolidationCardsHtml, _spBuildPoolRowsHtml, _spBuildDeliveryAlertsBriefHtml, _spBuildOrderLinkedPosHtml, _spFormatExtractError, _spBuildExtractResultHtml }',
        { esc },
    );
}

test('名录视图：空态与正常供应商行渲染 + XSS 转义', () => {
    const ui = loadSuppliersUi();
    const emptyHtml = ui._spBuildDirectoryRowsHtml([]);
    assert.match(emptyHtml, /暂无供应商/);

    const rowsHtml = ui._spBuildDirectoryRowsHtml([
        {
            id: 7,
            name: '顺达<script>alert(1)</script>陶瓷',
            short_name: '顺达',
            supplier_type: '工厂',
            main_products: '马克杯',
            province: '广东',
            city: '佛山',
            status: '合作中',
            can_issue_vat: 1,
            tax_point: 8,
            rating: 5,
            is_starred: 1,
        },
    ]);
    assert.doesNotMatch(rowsHtml, /<script>/);
    assert.match(rowsHtml, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
    assert.match(rowsHtml, /可开专票/);
    assert.match(rowsHtml, /\+8%/);
    assert.match(rowsHtml, /★/);
});

test('比价视图：按不同单位分组展示、自产三态、换算标记、过期标灰且原样显示后端价格', () => {
    const ui = loadSuppliersUi();
    const html = ui._spBuildCompareGroupsHtml({
        product_name: '铝型材接头',
        unit_groups: [
            {
                unit: '件',
                lowest_excl_tax: 90,
                lowest_incl_tax: null,
                suppliers: [
                    {
                        supplier_name: '甲供应商',
                        payment_terms: '30%定金',
                        product: { is_self_produced: 1, quality_note: '出口品质', lead_time_days: 15, moq: 500 },
                        latest_quote: {
                            currency: 'CNY',
                            price_excl_tax: 100,
                            price_incl_tax: 108,
                            price_excl_tax_converted: false,
                            price_incl_tax_converted: true,
                            quoted_at: '2026-11-20',
                            expired: false,
                        },
                        quote_count: 2,
                        price_excl_range: [98, 100],
                    },
                    {
                        supplier_name: '乙供应商',
                        product: { is_self_produced: 2, quality_note: '' },
                        latest_quote: {
                            currency: 'CNY',
                            price_excl_tax: 90,
                            price_incl_tax: null,
                            price_excl_tax_converted: false,
                            price_incl_tax_converted: false,
                            quoted_at: '2026-08-01',
                            expired: true,
                        },
                        quote_count: 1,
                        price_excl_range: [90, 90],
                    },
                ],
            },
            {
                unit: 'kg',
                lowest_excl_tax: 25,
                lowest_incl_tax: null,
                suppliers: [],
            },
        ],
        no_quote_suppliers: [],
    });

    assert.match(html, /单位 · 币种：件 · 未填币种/);
    assert.match(html, /单位 · 币种：kg · 未填币种/);
    assert.match(html, /自产/);
    assert.match(html, /待确认/);
    assert.match(html, /CNY 108<\/span><span class="sp-conv">换算<\/span>/);
    assert.match(html, /is-expired/);
    assert.match(html, /已过期/);
});

test('W1：比价视图按单位和币种分组、最低价带币种、展示状态列与黑名单标灰', () => {
    const ui = loadSuppliersUi();
    const html = ui._spBuildCompareGroupsHtml({
        product_name: '水杯',
        unit_groups: [
            {
                unit: '个',
                currency: 'CNY',
                lowest_excl_tax: null,
                lowest_incl_tax: 0.2,
                suppliers: [
                    {
                        supplier_name: '合作厂',
                        supplier_status: '合作中',
                        product: { is_self_produced: 1 },
                        latest_quote: { currency: 'CNY', price_incl_tax: 0.2, quoted_at: '2026-11-30', expired: false },
                        quote_count: 1,
                    },
                    {
                        supplier_name: '黑名单厂',
                        supplier_status: '黑名单',
                        product: { is_self_produced: 2 },
                        latest_quote: { currency: 'CNY', price_incl_tax: 0.1, quoted_at: '2026-11-30', expired: false },
                        quote_count: 1,
                    },
                ],
            },
            {
                unit: '个',
                currency: 'USD',
                lowest_excl_tax: null,
                lowest_incl_tax: 1.2,
                suppliers: [
                    {
                        supplier_name: '美元厂',
                        supplier_status: '合作中',
                        product: { is_self_produced: 1 },
                        latest_quote: { currency: 'USD', price_incl_tax: 1.2, quoted_at: '2026-11-30', expired: false },
                        quote_count: 1,
                    },
                ],
            },
        ],
        no_quote_suppliers: [],
    });

    assert.match(html, /单位 · 币种：个 · CNY/);
    assert.match(html, /单位 · 币种：个 · USD/);
    assert.match(html, /最低含税：0\.2 CNY/);
    assert.match(html, /最低含税：1\.2 USD/);
    assert.match(html, /<th>状态<\/th>/);
    assert.match(html, /黑名单/);
    assert.match(html, /is-excluded/);

    const noCurHtml = ui._spBuildCompareGroupsHtml({
        product_name: '螺丝',
        unit_groups: [
            { unit: 'kg', currency: '未填币种', lowest_excl_tax: 25, lowest_incl_tax: null, suppliers: [] },
        ],
        no_quote_suppliers: [],
    });
    assert.match(noCurHtml, /单位 · 币种：kg · 未填币种/);
    assert.match(noCurHtml, /最低不含税：25</);
    assert.doesNotMatch(noCurHtml, /25 未填币种/);
});

test('O-供3：空报价日期在前端显示「日期未注明」', () => {
    const ui = loadSuppliersUi();
    assert.match(ui._spFormatQuotedAt(''), /日期未注明/);
    assert.match(ui._spFormatQuotedAt(null), /日期未注明/);
    assert.equal(ui._spFormatQuotedAt('2026-11-20'), '2026-11-20');

    const html = ui._spBuildCompareGroupsHtml({
        product_name: '工业阀门',
        unit_groups: [
            {
                unit: '台',
                lowest_excl_tax: 88,
                lowest_incl_tax: null,
                suppliers: [
                    {
                        supplier_name: '空日期厂',
                        product: { is_self_produced: 2 },
                        latest_quote: {
                            currency: 'CNY',
                            price_excl_tax: 88,
                            price_incl_tax: null,
                            quoted_at: '',
                            expired: false,
                        },
                        quote_count: 1,
                        price_excl_range: [88, 88],
                    },
                ],
            },
        ],
        no_quote_suppliers: [],
    });
    assert.match(html, /日期未注明/);
});

test('采购询价页签：列表渲染（空态/进度/选中供应商/两态/XSS）与回复行渲染（未回/选定高亮/原样价格）', () => {
    const ui = loadSuppliersUi();
    assert.match(ui._spBuildRfqRowsHtml([]), /暂无采购询价单/);

    const listHtml = ui._spBuildRfqRowsHtml([
        {
            id: 11,
            product_name: '不锈钢阀门<script>x</script>',
            spec_model: 'DN50',
            title: '德客急单',
            quantity: 200,
            unit: '台',
            customer_name: 'Euro Buyer',
            responded_count: 2,
            total_responses: 3,
            selected_supplier_name: '顺达阀门厂',
            status: 'decided',
        },
        {
            id: 12,
            product_name: '法兰垫片',
            quantity: null,
            unit: '件',
            customer_name: null,
            responded_count: 0,
            total_responses: 1,
            selected_supplier_name: null,
            status: 'open',
        },
    ]);
    assert.doesNotMatch(listHtml, /<script>/);
    assert.match(listHtml, /已回 2 \/ 共 3/);
    assert.match(listHtml, /顺达阀门厂/);
    assert.match(listHtml, /已选厂/);
    assert.match(listHtml, /待回复/);

    assert.match(ui._spBuildRfqResponsesHtml([]), /暂未添加供应商/);
    const respHtml = ui._spBuildRfqResponsesHtml([
        {
            id: 101,
            supplier_name: '甲厂',
            responded: 1,
            responded_at: '2026-11-27',
            price_excl_tax: 88.5,
            price_incl_tax: null,
            currency: 'CNY',
            lead_time_days: 15,
            lead_time_text: '常规',
            moq: 100,
            notes: '含包装',
            quote_id: 501,
            selected: 1,
        },
        {
            id: 102,
            supplier_name: '乙厂',
            responded: 0,
            responded_at: '',
            price_excl_tax: null,
            price_incl_tax: null,
            currency: 'CNY',
            selected: 0,
        },
    ]);
    assert.match(respHtml, /sp-rfq-sel/);
    assert.match(respHtml, /已选定供应商/);
    assert.match(respHtml, /取消选定/);
    assert.match(respHtml, /value="88\.5"/);
    assert.match(respHtml, /未回/);
    assert.match(respHtml, /选定<\/button>/);
});

test('采购单与拼柜看板：列表/倒计时徽标/待拼池/今日简报交期提醒/订单关联采购单渲染与 XSS 转义', () => {
    const ui = loadSuppliersUi();
    assert.match(ui._spBuildPoRowsHtml([]), /暂无采购单/);
    const poHtml = ui._spBuildPoRowsHtml([
        {
            id: 5,
            po_no: 'PO5',
            supplier_name: '顺达<script>x</script>厂',
            product_name: '球阀',
            spec_model: 'DN50',
            quantity: 100,
            unit: '台',
            order_display_no: 'SO12',
            customer_name: 'Euro Buyer',
            amount: 12000,
            currency: 'CNY',
            promised_date: '2026-12-01',
            status: '生产中',
        },
    ]);
    assert.doesNotMatch(poHtml, /<script>/);
    assert.match(poHtml, /PO5/);
    assert.match(poHtml, /SO12/);
    assert.match(poHtml, /CNY 12000/);

    // 截关倒计时徽标：已过红、≤3天橙、>3天普通、无截关日
    assert.match(ui._spFormatCutoffBadge(-2, '2026-11-25'), /sp-cut over/);
    assert.match(ui._spFormatCutoffBadge(0, '2026-11-27'), /今日截关/);
    assert.match(ui._spFormatCutoffBadge(2, '2026-11-29'), /sp-cut warn/);
    assert.match(ui._spFormatCutoffBadge(7, '2026-12-04'), /sp-cut ok/);
    assert.match(ui._spFormatCutoffBadge(null, ''), /未设截关日/);

    const consHtml = ui._spBuildConsolidationCardsHtml(
        [
            {
                id: 3,
                code: 'CG3',
                status: '组货中',
                destination_port: '鹿特丹',
                cutoff_date: '2026-11-29',
                days_to_cutoff: 2,
                items: [
                    { item_id: 9, po_no: 'PO5', supplier_name: '顺达厂', product_name: '球阀', po_status: '生产中', promised_date: '2026-12-01' },
                ],
            },
        ],
        [{ id: 6, po_no: 'PO6', supplier_name: '乙厂', product_name: '垫片', status: '已下单', promised_date: '' }],
    );
    assert.match(consHtml, /CG3/);
    assert.match(consHtml, /鹿特丹/);
    assert.match(consHtml, /PO5/);
    assert.match(consHtml, /移出/);

    const poolHtml = ui._spBuildPoolRowsHtml(
        [{ id: 6, po_no: 'PO6', supplier_name: '乙厂', product_name: '垫片', status: '已下单', promised_date: '' }],
        [{ id: 3, code: 'CG3', destination_port: '鹿特丹' }],
    );
    assert.match(poolHtml, /PO6/);
    assert.match(poolHtml, /CG3/);

    assert.equal(ui._spBuildDeliveryAlertsBriefHtml([]), '');
    const briefHtml = ui._spBuildDeliveryAlertsBriefHtml([
        { id: 5, po_no: 'PO5', supplier_name: '顺达厂', product_name: '球阀', is_overdue: true, days_overdue: 3, days_left: 0 },
    ]);
    assert.match(briefHtml, /交期提醒/);
    assert.match(briefHtml, /逾期 3 天/);

    const linkedHtml = ui._spBuildOrderLinkedPosHtml([
        { id: 5, po_no: 'PO5', supplier_name: '顺达厂', product_name: '球阀', status: '生产中', promised_date: '2026-12-01' },
    ]);
    assert.match(linkedHtml, /PO5/);
    assert.match(linkedHtml, /顺达厂/);
});

test('工单 #2 & #4：AI 抽取结果框展示未处理扫描件原因，草稿编辑弹窗含 MOQ 输入框', () => {
    const ui = loadSuppliersUi();
    const { SRC } = require('./_extract');

    // #2：结果框展示失败/跳过文件名与中文原因
    const html = ui._spBuildExtractResultHtml({
        files_processed: 3,
        drafts_created: 6,
        failed: [{ file: '/tmp/quotes/scan_01.jpg', error: 'unsupported_type' }],
    });
    assert.match(html, /scan_01\.jpg/);
    assert.match(html, /OCR/);

    // #4：草稿卡片与编辑弹窗都包含 MOQ
    const modalIdx = SRC.indexOf('function _spOpenDraftEditModal');
    assert.ok(modalIdx !== -1, '找不到 _spOpenDraftEditModal');
    const modalBody = SRC.slice(modalIdx, modalIdx + 3000);
    assert.match(modalBody, /id="spd-moq"/, '编辑弹窗必须包含 MOQ 输入框');
    assert.match(modalBody, /moq:\s*document\.getElementById\('spd-moq'\)/, '保存草稿必须提交 moq 字段');
});

test('工单 #5：AI 抽取复用 TradeWait 长任务等待组件，结束后销毁并展示结果', () => {
    const { SRC } = require('./_extract');
    assert.match(SRC, /id="sp-extract-wait-host"/, '缺少 TradeWait 挂载容器');
    assert.match(SRC, /TradeWait\.mount\(host,\s*\{[\s\S]*?mode:\s*'task'/, '必须复用 TradeWait(mode=task)');
    assert.match(SRC, /\/api\/trade\/suppliers\/extract\/jobs/, '应通过后台抽取作业接口获取真实进度');
    assert.match(SRC, /_spState\.extractWait\.destroy\(\)/, '结束后必须销毁并移除等待组件');
});

test('W1：询价单下拉标出暂停和黑名单，只有暂停加入前需要确认', () => {
    const ui = loadSuppliersUi();
    const html = ui._spBuildRfqSupplierOptionsHtml([
        { id: 1, name: '合作厂', status: '合作中' },
        { id: 2, name: '暂停厂', status: '暂停' },
        { id: 3, name: '黑名单厂', status: '黑名单' },
        { id: 4, name: '候选厂', status: '候选' },
    ]);
    assert.match(html, /暂停厂（暂停）/);
    assert.match(html, /黑名单厂（黑名单，不能加入）/);
    assert.match(html, /<option value="3"[^>]*disabled/);
    assert.match(html, /<option value="1"[^>]*>合作厂<\/option>/);
    assert.match(html, /<option value="4"[^>]*>候选厂<\/option>/);
    assert.doesNotMatch(html, /合作厂（/);
    assert.doesNotMatch(html, /候选厂（/);
    assert.equal(ui._spRfqAddNeedsConfirm('暂停'), true);
    assert.equal(ui._spRfqAddNeedsConfirm('合作中'), false);
    assert.equal(ui._spRfqAddNeedsConfirm('候选'), false);

    const rows = ui._spBuildRfqResponsesHtml([
        { id: 9, supplier_name: '暂停厂', supplier_status: '暂停', responded: 0, selected: 0 },
    ]);
    assert.match(rows, /class="sp-st s-pause">暂停</);
});

test('W6：详情页合规筛查区块展示未发现命中文案（不含通过/安全）、命中与降级标红', () => {
    const ui = loadSuppliersUi();
    const cleanHtml = ui._spBuildScreeningSectionHtml({
        id: 1,
        extra2: JSON.stringify({
            screening: {
                checked_at: '2026-12-01 08:00:00',
                status: 'ok',
                hits: [],
                coverage: {
                    OFAC: { entries: 100, fetched_at: '2026-11-30', degraded: false },
                    UFLPA: { entries: 0, fetched_at: null, degraded: true },
                },
            },
        }),
    });
    assert.match(cleanHtml, /合规筛查/);
    // UFLPA 已降级：按覆盖取更差的 partial，不再写不带限定的「未发现命中（覆盖：…）」
    assert.match(cleanHtml, /已就绪的名单/);
    assert.match(cleanHtml, /OFAC/);
    assert.match(cleanHtml, /UFLPA/);
    assert.match(cleanHtml, /不构成结论/);
    assert.doesNotMatch(cleanHtml, /未发现命中（覆盖：/);
    assert.doesNotMatch(cleanHtml, /通过/);
    assert.doesNotMatch(cleanHtml, /安全/);
    assert.match(cleanHtml, /已降级/);
    assert.match(cleanHtml, /sp-rescreen-btn/);

    const hitHtml = ui._spBuildScreeningSectionHtml({
        id: 2,
        extra2: {
            screening: {
                checked_at: '2026-12-01 08:00:00',
                status: 'ok',
                hits: [{ list: 'UFLPA', matched_value: 'Example Co.', confirmation: 'confirmed', score: 1.0 }],
                coverage: { UFLPA: { entries: 50, fetched_at: '2026-11-30', degraded: false } },
            },
        },
    });
    assert.match(hitHtml, /\[UFLPA\]/);
    assert.match(hitHtml, /Example Co\./);
    assert.match(hitHtml, /精确命中/);
    assert.doesNotMatch(hitHtml, /未就绪名单/);

    const { SRC } = require('./_extract');
    const rescreenIdx = SRC.indexOf("body.querySelector('#sp-rescreen-btn')");
    assert.ok(rescreenIdx !== -1);
    const rescreenBlock = SRC.slice(rescreenIdx, rescreenIdx + 500);
    assert.match(rescreenBlock, /try\s*\{[\s\S]*finally\s*\{[\s\S]*rescreenBtn\.disabled\s*=\s*false/);
});

test('F1：筛查区块按 unavailable / partial / ok / 旧数据四档渲染', () => {
    const ui = loadSuppliersUi();
    const lists = ['OFAC', 'OFAC_NS', 'CSL', 'UN', 'EU', 'UK', 'UFLPA'];
    const allDown = {};
    lists.forEach((name) => {
        allDown[name] = { entries: 0, fetched_at: null, degraded: true };
    });
    const unavailableHtml = ui._spBuildScreeningSectionHtml({
        extra2: {
            screening: {
                checked_at: '2026-12-01 08:00:00',
                status: 'unavailable',
                hits: [],
                unavailable_lists: lists,
                coverage: allDown,
            },
        },
    });
    assert.match(unavailableHtml, /未能完成筛查/);
    assert.match(unavailableHtml, /不构成/);
    assert.doesNotMatch(unavailableHtml, /未发现命中/);
    assert.doesNotMatch(unavailableHtml.replace(/或通过官方渠道/g, ''), /通过/);
    assert.doesNotMatch(unavailableHtml, /安全/);
    lists.forEach((name) => assert.match(unavailableHtml, new RegExp(name)));

    const partialCov = {};
    lists.forEach((name) => {
        partialCov[name] = name === 'UFLPA'
            ? { entries: 0, fetched_at: null, degraded: true }
            : { entries: 10, fetched_at: '2026-11-30', degraded: false };
    });
    const partialHtml = ui._spBuildScreeningSectionHtml({
        extra2: {
            screening: {
                status: 'partial',
                hits: [],
                coverage: partialCov,
            },
        },
    });
    assert.match(partialHtml, /已就绪的名单/);
    assert.match(partialHtml, /UFLPA/);
    assert.match(partialHtml, /不构成结论/);

    const okCov = {};
    lists.forEach((name) => {
        okCov[name] = { entries: 10, fetched_at: '2026-11-30', degraded: false };
    });
    const okHtml = ui._spBuildScreeningSectionHtml({
        extra2: { screening: { status: 'ok', hits: [], coverage: okCov } },
    });
    assert.match(okHtml, /未发现命中（覆盖：OFAC \/ OFAC_NS \/ CSL \/ UN \/ EU \/ UK \/ UFLPA）/);
    assert.doesNotMatch(okHtml, /未能完成筛查/);

    const legacyHtml = ui._spBuildScreeningSectionHtml({
        extra2: { screening: { status: 'ok', hits: [], coverage: allDown } },
    });
    assert.match(legacyHtml, /未能完成筛查/);
    assert.doesNotMatch(legacyHtml, /未发现命中/);
    assert.doesNotMatch(legacyHtml.replace(/或通过官方渠道/g, ''), /通过/);
    assert.doesNotMatch(legacyHtml, /安全/);

    const hitPartialHtml = ui._spBuildScreeningSectionHtml({
        extra2: {
            screening: {
                status: 'ok',
                hits: [{ list: 'OFAC', matched_value: 'Example Co.', confirmation: 'confirmed', score: 1 }],
                coverage: partialCov,
            },
        },
    });
    assert.match(hitPartialHtml, /\[OFAC\]/);
    assert.match(hitPartialHtml, /未就绪名单/);
    assert.match(hitPartialHtml, /UFLPA/);
});
