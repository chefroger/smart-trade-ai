/**
 * P2-2 升级说明弹窗中英文文案测试：必须推荐 trade-update，不再让 Hermes 执行 git pull。
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const i18nSrc = fs.readFileSync(
    path.join(__dirname, '..', 'static', 'js', 'i18n.js'),
    'utf8',
);

// 抽出 I18N 字典对象（只执行声明，不依赖 DOM）
const I18N = new Function(i18nSrc + '\nreturn I18N;')();

describe('P2-2 升级说明弹窗文案', () => {
    for (const lang of ['zh', 'en']) {
        it(`${lang}: modal.upgrade.cmd 与 p1 推荐 trade-update 且不再引导 Hermes 代升级`, () => {
            const dict = I18N[lang];
            assert.ok(dict, `缺少语言包 ${lang}`);
            const p1 = dict['modal.upgrade.p1'] || '';
            const cmd = dict['modal.upgrade.cmd'] || '';
            assert.ok(p1.includes('trade-update'), `${lang} p1 应包含 trade-update`);
            assert.ok(cmd.includes('trade-update'), `${lang} cmd 应包含 trade-update`);
            assert.ok(!p1.includes('Hermes'), `${lang} p1 不应引导让 Hermes 代为升级`);
            assert.ok(!cmd.includes('git pull'), `${lang} cmd 不应包含 git pull`);
            assert.ok(!cmd.includes('帮我更新trade'), `${lang} cmd 不应包含旧话术`);
        });
    }
});
