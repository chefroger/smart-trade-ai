// ═════════════════════ S-01 three.js 背景（本地 three.min.js）═════════════════════
// 撒玛利亚人风：细线网格 + 微光粒子。加载失败 / 低端 / reduced-motion → 自动关。

let _fxOn = true;
let _fxRenderer = null;
let _fxScene = null;
let _fxCamera = null;
let _fxGrid = null;
let _fxRaf = null;
let _fxLast = 0;

/** 把 data-icon 占位换成 mask 图标（currentColor）。 */
function hydrateIcons(root) {
    const scope = root || document;
    scope.querySelectorAll('[data-icon]').forEach(function (el) {
        const name = el.getAttribute('data-icon');
        if (!name) return;
        el.innerHTML = iconHtml(name, 20);
        el.removeAttribute('data-icon');
    });
}

/** 生成单色 Lucide 图标 HTML（mask，跟文字同色）。 */
function iconHtml(name, size) {
    const px = size || 20;
    const cls = px === 16 ? 'i i-16' : (px === 24 ? 'i i-24' : 'i i-20');
    return '<span class="' + cls + '" style="--i:url(\'/static/icons/lucide-' + name + '.svg\')" aria-hidden="true"></span>';
}

function _fxResize() {
    if (!_fxRenderer || !_fxCamera) return;
    _fxRenderer.setSize(window.innerWidth, window.innerHeight);
    _fxCamera.aspect = window.innerWidth / window.innerHeight;
    _fxCamera.updateProjectionMatrix();
}

/** 当前主题的画布调色板；theme.js 未加载时回退到原 Samaritan 配色。 */
function _fxPal() {
    if (window.TradeTheme && TradeTheme.palette) return TradeTheme.palette();
    // 主题脚本缺失：保持原样（与改动前完全一致）
    return {
        ink: '12,13,14', acc: '210,40,30',
        fxGridHex: 0x9a9a97, fxLineHex: 0xc8102e, fxDotHex: 0x55554f,
    };
}

// three.js 背景的三种材质，换主题时直接改颜色，不重建场景
let _fxMats = null;

/** 按当前主题给 three.js 背景材质换色。 */
function _fxRecolor() {
    // 背景还没建（无 three.js / 初始化失败）就不用换
    if (!_fxMats) return;
    const p = _fxPal();
    _fxMats.grid.color.setHex(p.fxGridHex);
    _fxMats.line.color.setHex(p.fxLineHex);
    _fxMats.dot.color.setHex(p.fxDotHex);
}

function _fxBuildGrid() {
    if (!window.THREE) return null;
    const pal = _fxPal();
    const group = new THREE.Group();
    const mat = new THREE.LineBasicMaterial({ color: pal.fxGridHex, transparent: true, opacity: 0.16 });
    const pts = [];
    for (let x = -16; x <= 16; x += 2) { pts.push(x, -9, 0, x, 9, 0); }
    for (let y = -9; y <= 9; y += 2) { pts.push(-16, y, 0, 16, y, 0); }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pts), 3));
    group.add(new THREE.LineSegments(g, mat));
    const redMat = new THREE.LineBasicMaterial({ color: pal.fxLineHex, transparent: true, opacity: 0.35 });
    const rg = new THREE.BufferGeometry();
    rg.setAttribute('position', new THREE.BufferAttribute(new Float32Array([-16, 3.2, 0, 16, 3.2, 0]), 3));
    group.add(new THREE.LineSegments(rg, redMat));
    const N = 36;
    const pos = new Float32Array(N * 3);
    for (let i = 0; i < N; i++) {
        pos[i * 3] = (Math.random() - 0.5) * 30;
        pos[i * 3 + 1] = (Math.random() - 0.5) * 16;
        pos[i * 3 + 2] = 0;
    }
    const pg = new THREE.BufferGeometry();
    pg.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    const dotMat = new THREE.PointsMaterial({
        color: pal.fxDotHex, size: 0.05, transparent: true, opacity: 0.4,
    });
    group.add(new THREE.Points(pg, dotMat));
    _fxMats = { grid: mat, line: redMat, dot: dotMat };
    return group;
}

// [提案] 供等待界面注册渲染 pass；返回注销函数。fx 关闭或无 renderer 时返回 null。
const _fxPasses = [];
function fxRegisterPass(fn) {
    if (!_fxOn || !_fxRenderer) return null;
    _fxPasses.push(fn);
    if (!_fxRaf) _fxRaf = requestAnimationFrame(_fxLoop);
    return function () { const i = _fxPasses.indexOf(fn); if (i >= 0) _fxPasses.splice(i, 1); };
}
function fxRendererReady() { return !!(_fxOn && _fxRenderer); }

function _fxLoop(ts) {
    if (!_fxOn || !_fxRenderer) { _fxRaf = null; return; }
    _fxRaf = requestAnimationFrame(_fxLoop);
    if (ts - _fxLast < 33) return;
    _fxLast = ts;
    if (_fxGrid) _fxGrid.position.y = Math.sin(ts * 0.0001) * 0.15;
    // [提案] 等待界面 3D 推镜：同一 renderer / 同一 WebGL 上下文，先画各 pass 再画背景
    for (let i = 0; i < _fxPasses.length; i++) {
        try { _fxPasses[i](ts, _fxRenderer); } catch (e) { console.warn('fx pass 出错，已移除', e); _fxPasses.splice(i--, 1); }
    }
    _fxRenderer.render(_fxScene, _fxCamera);
}

function _fxApplyUi() {
    const canvas = document.getElementById('bg3d');
    const dust = document.getElementById('dust');
    const btn = document.getElementById('fx-toggle');
    if (btn) btn.setAttribute('aria-checked', _fxOn ? 'true' : 'false');
    if (canvas) canvas.style.display = _fxOn ? 'block' : 'none';
    // 粒子层跟随总开关：关闭后整层隐藏，不只是停止移动
    if (dust) dust.style.display = _fxOn ? 'block' : 'none';
    // 不在这里写 localStorage：reduced-motion 只是当次降级，不该把用户偏好永久关掉
    // （2026-11-22 工单 §6：只有用户手动拨开关才落盘）。
    if (_fxOn && _dustStart) _dustStart();
    if (_fxOn && _fxRenderer && !_fxRaf) _fxRaf = requestAnimationFrame(_fxLoop);
}

function setFxEnabled(on) {
    _fxOn = !!on;
    try { localStorage.setItem('trade_fx', _fxOn ? '1' : '0'); } catch (_) {}
    _fxApplyUi();
    // 等待界面的 3D 推镜跟着总开关走：关闭时立即退回 Canvas2D，打开时恢复 2D 动画
    if (typeof TradeWait !== 'undefined' && TradeWait.refreshMotion) TradeWait.refreshMotion();
}

function toggleFx() {
    setFxEnabled(!_fxOn);
}

let _dustStart = null;

function _initDust() {
    /** zip 微光粒子：固定种子、缓慢漂移；reduced-motion / 关闭特效时整层隐藏并停止重绘。 */
    const cv = document.getElementById('dust');
    if (!cv || !cv.getContext) return;
    const ctx = cv.getContext('2d');
    if (!ctx) return;
    let w = 0, h = 0, ps = [];

    function rng(seed) {
        return function () {
            seed = (seed * 16807) % 2147483647;
            return (seed - 1) / 2147483646;
        };
    }

    function resize() {
        const host = cv.parentElement || document.body;
        w = Math.max(1, host.clientWidth);
        h = Math.max(1, host.clientHeight);
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        cv.width = Math.round(w * dpr);
        cv.height = Math.round(h * dpr);
        cv.style.width = w + 'px';
        cv.style.height = h + 'px';
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        const r = rng(97);
        ps = [];
        for (let i = 0; i < 90; i++) {
            ps.push({
                x: r() * w, y: r() * h, s: r() * 1.4 + .4, a: r() * .28 + .06,
                // 外观保持原样，速度加快约 2.5 倍（±.30 ≈ 原 ±.12）
                vx: (r() - .5) * .30, vy: (r() - .5) * .30, red: i % 37 === 0,
            });
        }
    }

    function draw() {
        ctx.clearRect(0, 0, w, h);
        // 每帧读一次调色板：切换主题后下一帧即换色
        const pal = _fxPal();
        ps.forEach(function (p) {
            ctx.beginPath();
            ctx.arc(p.x, p.y, p.s, 0, 6.283);
            ctx.fillStyle = p.red
                ? 'rgba(' + pal.acc + ',' + (p.a + .15) + ')'
                : 'rgba(' + pal.ink + ',' + p.a + ')';
            ctx.fill();
            if (p.s > 1.5) {
                ctx.beginPath();
                ctx.arc(p.x, p.y, p.s * 3.2, 0, 6.283);
                ctx.fillStyle = 'rgba(' + pal.ink + ',' + (p.a * .12) + ')';
                ctx.fill();
            }
        });
    }

    resize();
    draw();
    window.addEventListener('resize', resize);
    // 切主题时立即重画一帧（特效关闭、循环停止时也能换色）
    window.addEventListener('themechange', draw);
    let running = false;
    function loop() {
        // 关闭总开关后停止重绘；重新打开由 _fxApplyUi 调 _dustStart 续跑
        if (!_fxOn) { running = false; return; }
        ps.forEach(function (p) {
            p.x = (p.x + p.vx + w) % w;
            p.y = (p.y + p.vy + h) % h;
        });
        draw();
        requestAnimationFrame(loop);
    }
    _dustStart = function () {
        if (running) return;
        running = true;
        requestAnimationFrame(loop);
    };
    if (_fxOn) _dustStart();
}

function initFxBackground() {
    hydrateIcons(document);
    const btn = document.getElementById('fx-toggle');
    if (btn) btn.addEventListener('click', toggleFx);

    // 时钟走秒 + 状态文案轮播（P7：走 i18n 随语言切换，不写死中文）
    const STATUS_KEYS = ['top.status.0', 'top.status.1', 'top.status.2', 'top.status.3'];
    let statusIdx = 0;
    function getStatusText(idx) {
        const key = STATUS_KEYS[idx % STATUS_KEYS.length];
        if (typeof t === 'function') return t(key);
        return key;
    }
    function renderTopStatus() {
        // [提案] 有任务在等待时，顶栏显示真实任务状态，轮播让路
        if (typeof TradeWaitStatus !== 'undefined' && TradeWaitStatus.active()) return;
        const text = getStatusText(statusIdx);
        const el = document.getElementById('sys-status');
        if (el) el.textContent = text;
        const topEl = document.getElementById('app-top-status');
        // 画像页的统计状态由 customers.js 接管，轮播不得覆盖
        if (topEl && !document.body.classList.contains('profile-open')) topEl.textContent = text;
    }
    window.refreshTopStatusText = renderTopStatus;
    function pad2(n) { return (n < 10 ? '0' : '') + n; }
    function tickClock() {
        const now = new Date();
        const days = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
        const time = pad2(now.getHours()) + ':' + pad2(now.getMinutes()) + ':' +
            pad2(now.getSeconds());
        const el = document.getElementById('sys-clock');
        if (el) el.textContent = days[now.getDay()] + ' ' + time;
        // 统一外壳顶栏（zip s1–s4）
        const dateEl = document.getElementById('app-top-date');
        if (dateEl) {
            dateEl.textContent = now.getFullYear() + '.' +
                pad2(now.getMonth() + 1) + '.' + pad2(now.getDate()) + ' ' + days[now.getDay()];
        }
        const timeEl = document.getElementById('app-top-time');
        if (timeEl) timeEl.textContent = time;
    }
    tickClock();
    renderTopStatus();
    setInterval(tickClock, 1000);
    setInterval(function () {
        statusIdx = (statusIdx + 1) % STATUS_KEYS.length;
        renderTopStatus();
    }, 8000); // 纯装饰轮播，放慢节奏减少跳动（审计 P2-1）

    // reduced-motion / 用户偏好 / THREE 缺失 → 关
    try {
        const saved = localStorage.getItem('trade_fx');
        if (saved === '0') _fxOn = false;
        if (saved === '1') _fxOn = true;
    } catch (_) {}
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        _fxOn = false;
    }
    // 粒子层不依赖 THREE：无 three.js 也保留 zip 的微光粒子
    _initDust();
    if (!window.THREE) {
        // 没有 three.js 也保留 dust 粒子；开关只影响动效，不强制关掉粒子层
        _fxApplyUi();
        return;
    }
    try {
        const canvas = document.getElementById('bg3d');
        if (!canvas) { _fxOn = false; return; }
        _fxRenderer = new THREE.WebGLRenderer({ canvas: canvas, alpha: true, antialias: true });
        _fxRenderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        _fxScene = new THREE.Scene();
        _fxCamera = new THREE.PerspectiveCamera(55, 1, 0.1, 100);
        _fxCamera.position.set(0, 0, 14);
        _fxGrid = _fxBuildGrid();
        if (_fxGrid) _fxScene.add(_fxGrid);
        _fxResize();
        window.addEventListener('resize', _fxResize);
        window.addEventListener('themechange', _fxRecolor);
    } catch (e) {
        console.warn('three.js 背景初始化失败，已关闭 3D 特效', e);
        _fxRenderer = null;
    }
    _fxApplyUi();
}
