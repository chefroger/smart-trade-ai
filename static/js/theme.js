// #region theme
/* ═══════════════════════════════════════════════════════════════
   主题切换（LIGHT = Samaritan 白底红 / DARK = The Machine 黑底黄）
   - 在 <head> 里同步加载：尽早写 html[data-theme]，避免首屏先白后黑闪一下。
   - 只存浏览器 localStorage（键 trade_theme），默认 light；不碰后端。
   - 切换时派发 window 事件 'themechange'，canvas / three.js 动效据此实时换色。
   - 任何异常（localStorage 被禁等）一律降级为 light，绝不影响聊天。
   ═══════════════════════════════════════════════════════════════ */
(function (global) {
  'use strict';

  var KEY = 'trade_theme';
  var root = document.documentElement;

  // 画布用调色板：rgb 字符串给 Canvas2D 拼 rgba()，hex 数值给 three.js
  // ink=线条/文字，ink2=次级文字，acc=装饰强调（目标倒三角/强调线），bad=错误态，paper=面板底
  var PALETTES = {
    light: {
      ink: '12,13,14', ink2: '58,62,66', acc: '210,40,30', bad: '210,40,30',
      paper: '#FBFCFC', paperHex: 0xFBFCFC, inkHex: 0x0C0D0E, accHex: 0xD2281E, badHex: 0xD2281E,
      fxGridHex: 0x9a9a97, fxLineHex: 0xc8102e, fxDotHex: 0x55554f
    },
    dark: {
      ink: '226,230,233', ink2: '170,178,185', acc: '245,197,24', bad: '229,72,61',
      paper: '#111315', paperHex: 0x111315, inkHex: 0xE2E6E9, accHex: 0xF5C518, badHex: 0xE5483D,
      fxGridHex: 0x5d6670, fxLineHex: 0xF5C518, fxDotHex: 0xb8c0c7
    }
  };

  /** 读取已保存的主题；未保存或读取失败时返回默认 light。 */
  function readSaved() {
    try {
      var v = localStorage.getItem(KEY);
      // 只认两个合法值，其余（含 null）都按默认 light 处理
      if (v === 'dark' || v === 'light') return v;
    } catch (_) {}
    return 'light';
  }

  var current = readSaved();
  root.setAttribute('data-theme', current);

  /** 同步侧栏切换按钮的选中态（按钮可能还没渲染，找不到就跳过）。 */
  function syncButtons() {
    var btns = document.querySelectorAll('[data-theme-set]');
    for (var i = 0; i < btns.length; i++) {
      var on = btns[i].getAttribute('data-theme-set') === current;
      btns[i].setAttribute('aria-pressed', on ? 'true' : 'false');
      btns[i].classList.toggle('on', on);
    }
  }

  /** 应用主题：写属性、落盘、刷新按钮并通知动效换色。 */
  function setTheme(name) {
    // 非法值直接回退 light，避免写入脏数据
    var next = name === 'dark' ? 'dark' : 'light';
    if (next === current) { syncButtons(); return; }
    current = next;
    root.setAttribute('data-theme', current);
    try { localStorage.setItem(KEY, current); } catch (_) {}
    syncButtons();
    try {
      global.dispatchEvent(new CustomEvent('themechange', { detail: { theme: current } }));
    } catch (_) {}
  }

  global.TradeTheme = {
    /** 当前主题名：'light' | 'dark' */
    get: function () { return current; },
    set: setTheme,
    toggle: function () { setTheme(current === 'dark' ? 'light' : 'dark'); },
    /** 当前主题的画布调色板（动效每帧/换色时读取） */
    palette: function () { return PALETTES[current] || PALETTES.light; }
  };

  // 页面结构就绪后绑定切换按钮（脚本在 head 里执行，此时 body 还不存在）
  document.addEventListener('DOMContentLoaded', function () {
    document.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('[data-theme-set]') : null;
      // 点的不是主题按钮就不处理，交给页面其他逻辑
      if (!btn) return;
      setTheme(btn.getAttribute('data-theme-set'));
    });
    syncButtons();
  });
})(window);
// #endregion theme
