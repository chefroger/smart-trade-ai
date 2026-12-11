const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const css = fs.readFileSync(
    path.join(__dirname, '..', 'static', 'trade_chat.css'),
    'utf8'
);

test('主题 P1-1: 深色模式下 .sp-draft .ex q 必须覆盖白底为深色面板底', () => {
    assert.match(
        css,
        /html\[data-theme="dark"\]\s+\.sp-draft\s+\.ex\s+q/,
        '深色覆盖清单应包含 .sp-draft .ex q'
    );
});

test('主题 P2-1: 深色模式下画像页人物卡头像 #customer-profile .pf-card .avatar 已覆盖', () => {
    assert.match(css, /html\[data-theme="dark"\]\s+#customer-profile\s+\.pf-card\s+\.avatar/);
});

test('主题 P2-2: 深色模式下 .btn-primary:hover 已覆写，不再回落蓝色渐变', () => {
    assert.match(css, /html\[data-theme="dark"\]\s+\.btn-primary:hover/);
});

test('主题 P2-3: 深色扫描线层 z-index 降至浮层之下，且打印时隐藏', () => {
    assert.ok(!css.includes('2147483000'), '不应再使用 int32 上限级 z-index');
    assert.match(css, /@media print\s*\{\s*html\[data-theme="dark"\]\s+body::after\s*\{\s*display:\s*none;\s*\}\s*\}/);
});

test('主题 P2-4: 深色模式下 .sp-lnk.danger 保持危险红而非强调黄', () => {
    assert.match(css, /html\[data-theme="dark"\]\s+\.sp-lnk\.danger\s*\{\s*color:\s*var\(--danger\);/);
});

test('主题深色: 左下角许可证状态条 #license-bar 覆盖内联浅底为深色细实线直角块', () => {
    assert.match(css, /html\[data-theme="dark"\]\s+#license-bar\s*\{[^}]*background:\s*var\(--paper\)\s*!important;/);
});
