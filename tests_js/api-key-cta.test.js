const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const chatSrc = fs.readFileSync(
    path.join(__dirname, '..', 'static', 'js', 'chat.js'),
    'utf8'
);

test('P1-1: 报错气泡内「立即配置 API Key」按钮不走受 S1 拦截的 data-act，而是直接绑定 click', () => {
    const start = chatSrc.indexOf("case 'error':");
    assert.ok(start >= 0, 'chat.js 应包含 SSE error 分支');
    const block = chatSrc.slice(start, start + 1200);
    assert.ok(block.includes('api-key-cta-btn'), 'error 分支应渲染 .api-key-cta-btn 按钮');
    assert.ok(!block.includes('data-act="showApiKeysModal"'), '按钮在 .msg-body 内不得依赖 data-act（会被 init.js S1 丢弃）');
    assert.ok(block.includes("addEventListener('click'") && block.includes('showApiKeysModal'), '应直接绑定 click 调 showApiKeysModal');
});
