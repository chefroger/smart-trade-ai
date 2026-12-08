/**
 * 提示词泄漏改进第 4 步：图纸分析防误发（每会话首次弹窗确认 + 按钮旁常驻灰字说明）。
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { SRC, extractRegion } = require('./_extract');

function buildSandbox() {
    let appended = [];
    const doc = {
        getElementById(id) {
            return appended.find(el => el.id === id) || null;
        },
        createElement(tag) {
            const handlers = {};
            const el = {
                tag,
                id: '',
                className: '',
                innerHTML: '',
                onclick: null,
                remove() {
                    appended = appended.filter(x => x !== el);
                },
                querySelector(sel) {
                    if (!handlers[sel]) handlers[sel] = { onclick: null };
                    return handlers[sel];
                },
                _handlers: handlers,
            };
            return el;
        },
        body: {
            appendChild(el) {
                appended.push(el);
            },
        },
    };
    const code = extractRegion('drawing-vision-confirm');
    const ctx = vm.createContext({
        currentLang: 'zh',
        document: doc,
        Promise,
    });
    vm.runInContext(code, ctx);
    return { ctx, getModals: () => appended };
}

test('聊天输入栏与导入弹窗都包含常驻静态灰字说明（DeepSeek 视觉模型 + 遮盖抬头）', () => {
    assert.ok(SRC.includes('id="chat-vision-notice"'));
    assert.ok(SRC.includes('id="drop-vision-notice"'));
    assert.ok(SRC.includes('DeepSeek 视觉模型'));
    assert.ok(SRC.includes('建议先遮盖敏感抬头'));
});

test('非图纸/图片文件不触发弹窗确认', async () => {
    const { ctx, getModals } = buildSandbox();
    const ok = await ctx._confirmDrawingVisionOnce([{ name: 'quote-A.xlsx' }]);
    assert.equal(ok, true);
    assert.equal(getModals().length, 0);
});

test('图纸 PDF 每会话仅首次弹窗确认，确认后第二次不弹，重置会话后重新弹', async () => {
    const { ctx, getModals } = buildSandbox();

    // 1. 首次传 PDF 图纸 → 弹出确认窗
    const p1 = ctx._confirmDrawingVisionOnce([{ name: 'housing-blueprint.pdf' }]);
    assert.equal(getModals().length, 1);
    const modal1 = getModals()[0];
    assert.equal(modal1.id, 'drawing-vision-confirm-modal');
    assert.ok(modal1.innerHTML.includes('不自动裁剪标题栏'));

    // 点击取消 → 返回 false，且未标记已确认
    modal1._handlers['#drawing-vision-cancel-btn'].onclick();
    assert.equal(await p1, false);
    assert.equal(getModals().length, 0);

    // 2. 再次传图 → 仍会弹窗；这次点确认
    const p2 = ctx._confirmDrawingVisionOnce([{ name: 'housing-blueprint.pdf' }]);
    assert.equal(getModals().length, 1);
    getModals()[0]._handlers['#drawing-vision-ok-btn'].onclick();
    assert.equal(await p2, true);
    assert.equal(getModals().length, 0);

    // 3. 同一会话第三次传图 → 不再弹窗，直接放行
    const ok3 = await ctx._confirmDrawingVisionOnce([{ name: 'part-2.png' }]);
    assert.equal(ok3, true);
    assert.equal(getModals().length, 0);

    // 4. 开启新会话重置后 → 重新弹窗一次
    ctx._resetDrawingVisionConfirm();
    const p4 = ctx._confirmDrawingVisionOnce([{ name: 'part-3.pdf' }]);
    assert.equal(getModals().length, 1);
    getModals()[0]._handlers['#drawing-vision-ok-btn'].onclick();
    assert.equal(await p4, true);
});
