/**
 * 问题 2-A 对话流失败诊断文案测试（检测 started_at 变化，禁止出现「检查网络」）。
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

const { describeStreamFailure } = loadRegion(
    'chat-net-error',
    '{ describeStreamFailure }',
    { currentLang: 'zh', navigator: { platform: 'MacIntel' } },
);

describe('问题 2-A describeStreamFailure', () => {
    it('started_at 变化时提示「本机 Trade 服务在任务进行中重启过」', async () => {
        const msg = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => ({ started_at: '2026-11-29T10:05:00' }),
        );
        assert.ok(msg.includes('本机 Trade 服务在任务进行中重启过'), msg);
        assert.ok(!msg.includes('检查网络'), msg);
    });

    it('started_at 不变时提示「与本机 Trade 服务的连接被中断」及保留已完成部分结果', async () => {
        const msg = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => ({ started_at: '2026-11-29T10:00:00' }),
        );
        assert.ok(msg.includes('与本机 Trade 服务的连接被中断'), msg);
        assert.ok(msg.includes('对话历史里会保留已完成的部分结果'), msg);
        assert.ok(!msg.includes('检查网络'), msg);
    });

    it('status 请求失败时提示「本机 Trade 服务目前没有响应」并给出平台日志目录', async () => {
        const msgMac = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => { throw new Error('ECONNREFUSED'); },
            { platform: 'MacIntel' },
        );
        assert.ok(msgMac.includes('本机 Trade 服务目前没有响应'), msgMac);
        assert.ok(msgMac.includes('~/.trade/logs'), msgMac);
        assert.ok(!msgMac.includes('检查网络'), msgMac);

        const msgWin = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => null,
            { platform: 'Win32' },
        );
        assert.ok(msgWin.includes('本机 Trade 服务目前没有响应'), msgWin);
        assert.ok(msgWin.includes('%LOCALAPPDATA%\\trade\\logs'), msgWin);
        assert.ok(!msgWin.includes('检查网络'), msgWin);
    });
});
