/**
 * P2-5 / P3 升级失败提示文本测试：优先保留全部 ❌/⚠ 行并附带 log_path。
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

const { _updateErrorText } = loadRegion('update-error-text', '{ _updateErrorText }');

describe('_updateErrorText 升级失败信息提取', () => {
    it('60 行日志中第 10 行的 ❌ 错误行不会被刷屏挤掉，且附带 log_path', () => {
        const msgs = [];
        for (let i = 1; i <= 60; i++) {
            if (i === 10) {
                msgs.push('❌ pip install -r requirements.txt 超时（600 秒）');
            } else {
                msgs.push('普通进度日志第 ' + i + ' 行');
            }
        }
        const text = _updateErrorText({
            error: '依赖安装超时',
            errors: ['pip timeout'],
            messages: msgs,
            log_path: '/tmp/fake-trade/logs/update.log',
        });
        assert.ok(text.includes('❌ pip install -r requirements.txt 超时（600 秒）'), text);
        assert.ok(text.includes('/tmp/fake-trade/logs/update.log'), text);
        assert.ok(text.includes('普通进度日志第 60 行'), text);
    });
});
