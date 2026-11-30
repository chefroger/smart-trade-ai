/**
 * P1-1 前端升级任务轮询与状态驱动重启按钮行为测试（虚构夹具）。
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const { loadRegion } = require('./_extract');

function makeEnv(apiImpl, fetchSequence) {
    const toasts = [];
    const restartBtn = { id: 'system-restart-btn', hidden: true, disabled: false };
    const updateBtn = {
        id: 'system-update-btn',
        title: '',
        dataset: {},
        querySelector: () => ({ textContent: '更新系统' }),
    };
    const doc = {
        getElementById: (id) => (id === 'system-restart-btn' ? restartBtn : null),
        querySelector: (sel) => (sel === '#system-update-btn' ? updateBtn : null),
    };
    let fetchIdx = 0;
    const fetchMock = async () => {
        const next = fetchSequence[Math.min(fetchIdx, fetchSequence.length - 1)];
        fetchIdx += 1;
        return { ok: true, json: async () => next };
    };
    let inFlight = false;
    const mod = loadRegion(
        'update-job',
        '{ doTradeUpdate, resumeUpdateStatusIfNeeded, _applyUpdateStatusUI }',
        {
            document: doc,
            fetch: fetchMock,
            TOKEN: 'fake-token',
            _pendingUpdateTarget: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
            _confirmTradeUpdate: async () => true,
            _setBtnWait: () => () => {},
            _setUpdateInFlight: (v) => { inFlight = v; },
            _updateErrorText: (r) => 'ERR:' + (r.error || 'unknown'),
            t: (k) => k,
            toast: (msg, opts) => toasts.push({ msg, opts: opts || {} }),
            api: apiImpl,
        },
    );
    return {
        mod,
        toasts,
        restartBtn,
        updateBtn,
        getInFlight: () => inFlight,
        getFetchCount: () => fetchIdx,
    };
}

describe('update-job 前端后台轮询与状态驱动', () => {
    it('POST 返回 job_id 后轮询：running 保持隐藏，succeeded+restart_ready 露出重启按钮', async () => {
        const env = makeEnv(
            async () => ({ ok: true, job_id: 'job-1', state: 'running', already_running: false }),
            [
                { job_id: 'job-1', state: 'running', step: 'Step 2/7', messages: ['→ Step 2/7: fake'], restart_ready: false },
                { job_id: 'job-1', state: 'succeeded', step: 'Step 7/7', messages: ['done'], warnings: [], restart_ready: true, target_sha: 'aaaa1111bbbb' },
            ],
        );
        await env.mod.doTradeUpdate({ currentTarget: env.updateBtn }, { skipConfirm: true, intervalMs: 5 });
        // 首次 tick 是 running，重启按钮必须仍隐藏
        assert.equal(env.restartBtn.hidden, true);
        // 等第二次轮询到达 succeeded
        await new Promise((r) => setTimeout(r, 40));
        assert.equal(env.restartBtn.hidden, false);
        assert.equal(env.restartBtn.disabled, false);
        assert.ok(env.toasts.some((x) => x.msg.includes('sys.update_done')));
    });

    it('state=failed 时弹出常驻提示且不露出重启按钮', async () => {
        const env = makeEnv(
            async () => ({ ok: true, job_id: 'job-2', state: 'running' }),
            [
                { job_id: 'job-2', state: 'failed', error: 'pip 超时', messages: ['❌ pip 超时'], restart_ready: false },
            ],
        );
        await env.mod.doTradeUpdate({ currentTarget: env.updateBtn }, { skipConfirm: true, intervalMs: 5 });
        assert.equal(env.restartBtn.hidden, true);
        assert.ok(env.toasts.some((x) => x.msg.includes('ERR:pip 超时') && x.opts.sticky === true));
    });

    it('页面刷新重进时若后端仍为 running，自动接着轮询直到完成', async () => {
        const env = makeEnv(
            async () => null,
            [
                { job_id: 'job-3', state: 'running', step: 'Step 4/7', messages: ['→ Step 4/7: pip'], restart_ready: false },
                { job_id: 'job-3', state: 'running', step: 'Step 5/7', messages: ['→ Step 5/7: tpl'], restart_ready: false },
                { job_id: 'job-3', state: 'succeeded', step: 'Step 7/7', messages: ['done'], warnings: [], restart_ready: true },
            ],
        );
        await env.mod.resumeUpdateStatusIfNeeded({ intervalMs: 5 });
        assert.equal(env.restartBtn.hidden, true);
        await new Promise((r) => setTimeout(r, 60));
        assert.equal(env.restartBtn.hidden, false);
        assert.ok(env.getFetchCount() >= 3);
    });

    it('P2-1: update-status 返回 idle 且带 last_job 时，重启按钮保持隐藏', async () => {
        const env = makeEnv(
            async () => null,
            [
                {
                    job_id: '',
                    state: 'idle',
                    restart_ready: false,
                    last_job: { job_id: 'fake-job-ok', version: '0.9.66', restarted_at: '2026-11-30T10:01:00' },
                },
            ],
        );
        await env.mod.resumeUpdateStatusIfNeeded({ intervalMs: 5 });
        assert.equal(env.restartBtn.hidden, true);
    });
});
