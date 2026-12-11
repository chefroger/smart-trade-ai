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
