/**
 * 问题 2-B 前端 tool_progress 事件处理测试：更新等待面板并调用 armSilence()。
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

const { applyToolProgressEvent } = loadRegion(
    'tool-progress',
    '{ applyToolProgressEvent }',
    { currentLang: 'zh', fmtTool: (n) => n },
);

describe('问题 2-B tool_progress 前端处理', () => {
    it('收到 tool_progress 时更新等待面板为「<工具名> 已运行 N 秒」并调用 armSilence()', () => {
        const phases = [];
        let armed = 0;
        const fakeWait = {
            final: false,
            phase: (st, label) => phases.push({ st, label }),
        };
        const txt = applyToolProgressEvent(
            { tool_call_id: 'tc-1', name: 'web_fetch', elapsed_s: 30 },
            fakeWait,
            () => { armed += 1; },
        );
        assert.equal(txt, 'web_fetch 已运行 30 秒');
        assert.equal(armed, 1);
        assert.deepEqual(phases, [{ st: 'working', label: 'web_fetch 已运行 30 秒' }]);
    });
});
