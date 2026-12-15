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

    it('started_at 不变时提示「与本机 Trade 服务的连接被中断」及确认任务结果', async () => {
        const msg = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => ({ started_at: '2026-11-29T10:00:00' }),
        );
        assert.ok(msg.includes('与本机 Trade 服务的连接被中断'), msg);
        assert.ok(msg.includes('确认任务结果'), msg);
        assert.ok(!msg.includes('检查网络'), msg);
    });

    it('status 请求失败时提示「本机 Trade 服务目前没有响应」并自动探测', async () => {
        const msgMac = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => { throw new Error('ECONNREFUSED'); },
            { platform: 'MacIntel' },
        );
        assert.ok(msgMac.includes('本机 Trade 服务目前没有响应'), msgMac);
        assert.ok(msgMac.includes('正在自动检查'), msgMac);
        assert.ok(!msgMac.includes('检查网络'), msgMac);

        const msgWin = await describeStreamFailure(
            new TypeError('network error'),
            '2026-11-29T10:00:00',
            async () => null,
            { platform: 'Win32' },
        );
        assert.ok(msgWin.includes('本机 Trade 服务目前没有响应'), msgWin);
        assert.ok(!msgWin.includes('日志') && msgWin.includes('不会自动重发'), msgWin);
        assert.ok(!msgWin.includes('检查网络'), msgWin);
    });
});

describe('聊天中断后的安全恢复', () => {
    it('断开后只探活、更新令牌和记录耗时，不重放请求', async () => {
        const calls = [];
        const { watchTradeRecovery } = loadRegion('chat-net-error', '{ watchTradeRecovery }', {
            currentLang:'zh', TOKEN:'local', refreshTradeToken:async () => calls.push('refresh'),
            setTimeout:fn => { fn(); return 1; }, clearTimeout:() => {},
            fetch:async (url, opts) => {
                calls.push(url.split('?')[0]);
                assert.equal(opts.body, undefined);
                return {ok:true, json:async () => ({app:'Trade', status:'ok', started_at:2})};
            },
        });
        await watchTradeRecovery(null, 1, Date.now(), () => true, msg => calls.push(msg));
        assert.deepEqual(calls, ['/healthz', 'refresh', 'Trade 已恢复响应。消息没有自动重发，请先确认任务结果。', '/api/trade/system/connection']);
    });

    it('切换会话后终止轮询，其他服务的 200 不算恢复', async () => {
        const { watchTradeRecovery, _probeLocalStatus } = loadRegion('chat-net-error', '{ watchTradeRecovery, _probeLocalStatus }');
        await watchTradeRecovery(null, 1, Date.now(), () => false, assert.fail);
        assert.equal(await _probeLocalStatus(async () => ({ok:true, json:async () => ({status:'ok'})}), 1), null);
    });
});

it('服务重启后更新页面会话和启动时间，不发起任何业务请求', async () => {
    const { refreshTradeToken, read } = loadRegion('trade-token-refresh',
        '{ refreshTradeToken, read: () => [TOKEN, TRADE_STARTED_AT] }', {
            TOKEN:'old', TRADE_STARTED_AT:10,
            fetch:async url => {
                assert.match(url, /^\/trade\?/);
                return {ok:true, text:async () => 'let TOKEN = "new"; let TRADE_STARTED_AT = Number("123.4");'};
            },
        });
    assert.equal(await refreshTradeToken(), true);
    assert.deepEqual(read(), ['new', 123.4]);
});
