/* ============================================================================
   设计台 Design Studio —— 前端（原生 JS IIFE，零第三方依赖）
   ----------------------------------------------------------------------------
   · 入口：window.openDesignStudio() / window.closeDesignStudio()
   · 样式：design_studio.css（111 个 .ds-* 类名全部用上）
   · 后端：全部走 /api/design/ 前缀；后端不在线（file:// 或服务没起）时自动降级
          为 localStorage 本地暂存，绝不白屏、绝不抛未捕获异常。
   · 能力：缩放平移 / 多选拖拽 / 8 点缩放 / 吸附参考线 / 框选 / 图层显隐 /
          属性编辑 / 导出 SVG / 导出 HTML+CSS / AI 生成 / 模板库 / 一键配色 /
          自动布局 / 版本历史回滚 / 撤销重做 30 步 / 快捷键。
   ========================================================================== */
(function () {
  'use strict';
  if (window.__DS_STUDIO__) return;
  window.__DS_STUDIO__ = true;

  var API = '/api/design';
  var LS_KEY = 'design_studio_local_v1';
  var UNDO_MAX = 30;
  var MIN_ZOOM = 0.1;
  var MAX_ZOOM = 8;

  /* ------------------------------------------------------------------ 小工具 */
  function q(sel, root) { return (root || document).querySelector(sel); }
  function qa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function h(tag, cls, html) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }
  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function uid(p) { return (p || 'n') + Math.random().toString(36).slice(2, 9); }
  function num(v, d) { var n = parseFloat(v); return isFinite(n) ? n : (d || 0); }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function rnd(v) { return Math.round(v * 10) / 10; }
  function clone(o) { return JSON.parse(JSON.stringify(o)); }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function stamp() {
    var d = new Date();
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  /* -------------------------------------------------------------------- 状态 */
  var S = {
    doc: null,
    sel: [],              // 选中的节点 id
    tool: 'select',
    zoom: 1,
    panX: 40,
    panY: 40,
    undo: [],
    redo: [],
    clip: null,
    dirty: false,
    online: true,         // 后端是否可用
    docs: [],             // 文档库
    history: [],          // 版本历史
    tpls: null,           // 模板缓存
    snap: true,           // 吸附参考线开关
    drag: null,           // 拖拽/缩放上下文
    marquee: null,
    editing: null,        // 正在编辑文字的节点 id
    editSnap: null,       // 编辑前快照（用于撤销）
    space: false,
    inited: false
  };

  var D = {};             // DOM 引用

  /* ------------------------------------------------------------------ 默认稿 */
  function blankDoc(name) {
    return {
      id: '', name: name || '未命名设计', width: 800, height: 600, background: '#ffffff',
      nodes: [], created: stamp(), updated: stamp(), version: 1
    };
  }

  function demoDoc() {
    var d = blankDoc('示例 · 欢迎使用设计台');
    d.nodes = [
      { id: uid('n'), type: 'RECT', name: '底卡', x: 60, y: 70, w: 360, h: 200, fill: '#EAF3EE',
        stroke: '#2E7D5B', strokeWidth: 1.5, radius: 12, opacity: 1 },
      { id: uid('n'), type: 'TEXT', name: '主标题', x: 88, y: 104, w: 304, h: 44,
        text: '设计台 Design Studio', fontSize: 26, fontWeight: '700', color: '#1f2a24', align: 'left', opacity: 1 },
      { id: uid('n'), type: 'TEXT', name: '说明', x: 88, y: 158, w: 304, h: 64,
        text: '拖拽移动 · 八点缩放 · 自动吸附 · 双击改字', fontSize: 14, color: '#5d6f66', align: 'left', opacity: 1 },
      { id: uid('n'), type: 'ELLIPSE', name: '装饰圆', x: 470, y: 96, w: 120, h: 120, fill: '#2E7D5B', opacity: 0.9 },
      { id: uid('n'), type: 'LINE', name: '分隔线', x: 60, y: 300, w: 500, h: 0, stroke: '#2E7D5B',
        strokeWidth: 2, points: [[60, 300], [560, 300]], opacity: 1 },
      { id: uid('n'), type: 'RECT', name: '按钮', x: 60, y: 340, w: 150, h: 44, fill: '#2E7D5B', radius: 8, opacity: 1 },
      { id: uid('n'), type: 'TEXT', name: '按钮字', x: 60, y: 350, w: 150, h: 24, text: '开始创作 →',
        fontSize: 15, fontWeight: '600', color: '#ffffff', align: 'center', opacity: 1 }
    ];
    return d;
  }

  /* -------------------------------------------------------------- 轻量提示条 */
  function toast(msg, kind) {
    if (!D.toasts) return;
    var t = h('div', 'ds-toast' + (kind === 'warn' ? ' ds-toast-warn' : ' ds-toast-ok'), esc(msg));
    D.toasts.appendChild(t);
    setTimeout(function () {
      if (t.parentNode) t.parentNode.removeChild(t);
    }, 2600);
    while (D.toasts.children.length > 4) D.toasts.removeChild(D.toasts.firstChild);
  }

  /* --------------------------------------------------------------------- 弹窗 */
  var modalOnClose = null;
  function openModal(title, bodyHtml, footHtml, onClose) {
    D.modalTitle.textContent = title || '';
    D.modalBody.innerHTML = bodyHtml || '';
    D.modalFoot.innerHTML = footHtml || '';
    D.modalMask.style.display = 'flex';
    D.modalMask.hidden = false;
    modalOnClose = onClose || null;
    if (D.modal) D.modal.setAttribute('data-open', '1');
  }
  function closeModal() {
    D.modalMask.style.display = 'none';
    D.modalMask.hidden = true;
    D.modalBody.innerHTML = '';
    D.modalFoot.innerHTML = '';
    if (modalOnClose) { var f = modalOnClose; modalOnClose = null; f(); }
  }
  function modalOpen() { return D.modalMask && D.modalMask.style.display === 'flex'; }

  /* ================================================================ DOM 骨架 */
  function toolBtn(tool, ico, label, tip) {
    return '<button type="button" class="ds-tool" data-tool="' + tool + '" title="' + esc(tip) + '">' +
      '<span class="ds-tool-ico">' + ico + '</span><span>' + esc(label) + '</span></button>';
  }

  function buildUI() {
    var root = h('div', 'ds-root');
    root.id = 'ds-root';
    var tools = [
      toolBtn('select', '⬚', '选择', '选择 / 移动（V）'),
      toolBtn('rect', '▭', '矩形', '矩形（R）— 在画布上拖出'),
      toolBtn('text', 'T', '文本', '文本（T）— 在画布上点一下'),
      toolBtn('ellipse', '◯', '椭圆', '椭圆（E）— 拖出'),
      toolBtn('line', '／', '线条', '线条（L）— 拖出'),
      toolBtn('erase', '⌫', '橡皮', '橡皮擦（X）— 拖过要擦掉的笔触'),
      toolBtn('erasebox', '▢', '框擦', '框选擦除（B）— 拖一个框，框里的笔触全擦掉'),
    toolBtn('polygon', '⬠', '多边形', '多边形（P）— 拖出六边形'),
      toolBtn('frame', '▣', '画框', '画框（F）— 拖出')
    ].join('');

    root.innerHTML = [
      '<div class="ds-topbar">',
        '<div class="ds-brand"><span class="ds-brand-dot"></span>' +
          '<span class="ds-brand-name">设计台</span><span class="ds-brand-sub">Design Studio</span></div>',
        '<input class="ds-docname" data-act="docname" spellcheck="false" title="文档名（回车 / 失焦生效）">',
        '<div class="ds-tb-group">',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="new" title="新建文档（Ctrl+N）">新建</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="docs" title="文档库">文档</button>',
          '<button type="button" class="ds-btn ds-btn-primary" data-act="save" title="保存（Ctrl+S）">保存</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="undo" title="撤销（Ctrl+Z）">↶</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="redo" title="重做（Ctrl+Y）">↷</button>',
        '</div>',
        '<span class="ds-tb-sep"></span>',
        '<div class="ds-tb-group">',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="tpl" title="模板库">模板</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="hist" title="版本历史与回滚">历史</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="palette" title="一键套用配色（按 AI 输入框里的主题）">配色</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="autolayout" title="自动布局（按当前顺序竖排 / 网格）">布局</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="svg" title="导出 SVG 文件">SVG</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="replay" title="过程回放：把这张图一笔一笔画出来">▶ 回放</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="code" title="导出 HTML + CSS">代码</button>',
          '<button type="button" class="ds-btn ds-btn-ghost ds-snap-btn" data-act="snap" title="吸附参考线开关（默认开）">吸附</button>',
        '</div>',
        '<div class="ds-ai-box">',
          '<span class="ds-ai-tag">AI</span>',
          '<input class="ds-ai-input" spellcheck="false" placeholder="一句话生成版式，如：咖啡店开业海报">',
          '<button type="button" class="ds-ai-go" data-act="ai" title="按这句话生成版式">生成</button>',
        '</div>',
        '<div class="ds-topbar-spacer"></div>',
        '<div class="ds-zoom-box">',
          '<button type="button" class="ds-btn ds-btn-icon" data-act="zoom-out" title="缩小（Ctrl+-）">−</button>',
          '<span class="ds-zoom-val" title="当前缩放">100%</span>',
          '<button type="button" class="ds-btn ds-btn-icon" data-act="zoom-in" title="放大（Ctrl+=）">+</button>',
          '<button type="button" class="ds-btn ds-btn-ghost" data-act="zoom-fit" title="适应窗口（Ctrl+0）">适应</button>',
        '</div>',
        '<span class="ds-status" title="状态">—</span>',
        '<button type="button" class="ds-btn ds-btn-ghost" data-act="close" title="退出设计台（Esc）">退出</button>',
      '</div>',

      '<div class="ds-body">',
        '<aside class="ds-left">',
          '<div class="ds-sec-head">工具</div>',
          '<div class="ds-tools">' + tools + '</div>',
          '<div class="ds-sec-head">图层 <span class="ds-count">0</span></div>',
          '<div class="ds-layers"></div>',
          '<div class="ds-hint-foot">双击改字 · 方向键微调 · Ctrl+D 复制<br>Shift 多选 · 框选 · 空格平移</div>',
        '</aside>',
        '<div class="ds-stage">',
          '<div class="ds-world"><div class="ds-artboard"><div class="ds-nodes"></div>' +
            '<div class="ds-tex-overlay ds-tex-tone" aria-hidden="true"></div>' +
            '<div class="ds-tex-overlay ds-tex-grain" aria-hidden="true"></div>' +
            '<div class="ds-tex-overlay ds-tex-weave" aria-hidden="true"></div>' +
            '<div class="ds-tex-overlay ds-tex-shade" aria-hidden="true"></div>' +
          '</div></div>',
          '<div class="ds-artboard-label"></div>',
          '<div class="ds-selbox" style="display:none"></div>',
          '<div class="ds-multibox" style="display:none"></div>',
          '<div class="ds-marquee" style="display:none"></div>',
          '<div class="ds-draw-preview" style="display:none"></div>',
          '<div class="ds-stage-hint">滚轮缩放 · 空格 + 拖拽平移 · Shift 多选 · 空白处拖拽框选</div>',
          '<div class="ds-stage-foot"><span class="ds-foot-info">—</span></div>',
        '</div>',
        '<aside class="ds-right">',
          '<div class="ds-sec-head">属性 <span class="ds-count ds-prop-count"></span></div>',
          '<div class="ds-props"></div>',
        '</aside>',
      '</div>',

      '<div class="ds-toasts"></div>',
      '<div class="ds-modal-mask" style="display:none" hidden>',
        '<div class="ds-modal" role="dialog" aria-modal="true">',
          '<div class="ds-modal-head"><span class="ds-modal-title"></span>' +
            '<button type="button" class="ds-btn ds-btn-ghost" data-act="modal-close" title="关闭（Esc）">✕</button></div>',
          '<div class="ds-modal-body"></div>',
          '<div class="ds-modal-foot"></div>',
        '</div>',
      '</div>'
    ].join('');

    document.body.appendChild(root);

    D.root = root;
    D.docname = q('.ds-docname', root);
    D.stage = q('.ds-stage', root);
    D.world = q('.ds-world', root);
    D.artboard = q('.ds-artboard', root);
    D.nodesEl = q('.ds-nodes', root);
    D.artLabel = q('.ds-artboard-label', root);
    D.selbox = q('.ds-selbox', root);
    D.multibox = q('.ds-multibox', root);
    D.marquee = q('.ds-marquee', root);
    D.drawPrev = q('.ds-draw-preview', root);
    D.layers = q('.ds-layers', root);
    D.count = q('.ds-count', root);
    D.propCount = q('.ds-prop-count', root);
    D.props = q('.ds-props', root);
    D.toasts = q('.ds-toasts', root);
    D.zoomVal = q('.ds-zoom-val', root);
    D.status = q('.ds-status', root);
    D.footInfo = q('.ds-foot-info', root);
    D.aiInput = q('.ds-ai-input', root);
    D.aiGo = q('.ds-ai-go', root);
    D.modalMask = q('.ds-modal-mask', root);
    D.modal = q('.ds-modal', root);
    D.modalTitle = q('.ds-modal-title', root);
    D.modalBody = q('.ds-modal-body', root);
    D.modalFoot = q('.ds-modal-foot', root);
    D.tools = qa('.ds-tool', root);
    D.artLabel = D.artLabel || null;

    // 画风质感引擎：SVG 滤镜 defs 容器（id=ds-style-defs）+ 画布左上角「画风」浮条
    D.styleDefs = h('svg', 'ds-style-defs');
    D.styleDefs.id = 'ds-style-defs';
    D.styleDefs.setAttribute('aria-hidden', 'true');
    D.styleDefs.setAttribute('width', '0');
    D.styleDefs.setAttribute('height', '0');
    D.styleDefs.innerHTML = '<defs></defs>';
    root.appendChild(D.styleDefs);
    D.styleBar = h('div', 'ds-style-bar');
    D.styleBar.innerHTML = '<span class="ds-style-tag">画风</span>' +
      '<select class="ds-select ds-style-sel" title="整幅画的画风质感（即时生效，不动正在回放的笔）" aria-label="画风">' +
        STYLE_IDS.map(function (k) {
          return '<option value="' + k + '">' + esc(STYLE_META[k].label) + '</option>';
        }).join('') +
      '</select>' +
      '<span class="ds-style-sep"></span>' +
      '<span class="ds-style-tag">强度</span>' +
      '<input class="ds-style-range" type="range" min="0" max="100" step="1" value="60" title="质感强度（0~100%）" aria-label="强度">' +
      '<span class="ds-style-val">60%</span>';
    D.stage.appendChild(D.styleBar);
    D.styleSel = q('.ds-style-sel', D.styleBar);
    D.styleRange = q('.ds-style-range', D.styleBar);
    D.styleVal = q('.ds-style-val', D.styleBar);

    bindEvents();
  }

  /* ================================================================ 渲染层 */
  function cur() { return S.doc || blankDoc(); }
  function nodeById(id) {
    var ns = cur().nodes || [];
    for (var i = 0; i < ns.length; i++) if (ns[i].id === id) return ns[i];
    return null;
  }
  function selNodes() {
    var out = [];
    (cur().nodes || []).forEach(function (n) { if (S.sel.indexOf(n.id) >= 0) out.push(n); });
    return out;
  }

  function applyWorld() {
    if (!D.world) return;
    D.world.style.transform = 'translate(' + rnd(S.panX) + 'px,' + rnd(S.panY) + 'px) scale(' + S.zoom + ')';
    if (D.zoomVal) D.zoomVal.textContent = Math.round(S.zoom * 100) + '%';
    if (D.stage) {
      D.stage.classList.toggle('ds-stage-pan', !!S.space);
      D.stage.classList.toggle('ds-stage-panning', !!(S.drag && S.drag.kind === 'pan'));
    }
  }

  var NODE_CLS = {
    RECT: 'ds-node-vector', IMAGE: 'ds-node-vector', ELLIPSE: 'ds-node-vector', POLYGON: 'ds-node-vector',
    FRAME: 'ds-node-frame', TEXT: 'ds-node-text', LINE: 'ds-node-line', GROUP: 'ds-node-group'
  };
  function nodeClass(n) {
    var c = 'ds-node ' + (NODE_CLS[n.type] || 'ds-node-vector');
    if (n.hidden) c += ' ds-node-hidden';
    return c;
  }

  function nodeStyle(n) {
    var st = ['left:' + rnd(n.x) + 'px', 'top:' + rnd(n.y) + 'px',
              'width:' + Math.max(0, rnd(n.w)) + 'px', 'height:' + Math.max(0, rnd(n.h)) + 'px'];
    if (n.opacity != null && n.opacity < 1) st.push('opacity:' + n.opacity);
    if (n.type === 'TEXT') {
      st.push('color:' + (n.color || '#1f2a24'));
      st.push('font-size:' + (n.fontSize || 14) + 'px');
      st.push('font-weight:' + (n.fontWeight || 'normal'));
      st.push('justify-content:' + ({ center: 'center', right: 'flex-end' }[n.align] || 'flex-start'));
      st.push('text-align:' + (n.align || 'left'));
    } else if (n.type !== 'LINE' && n.type !== 'POLYGON') {
      st.push('background:' + (n.fill && n.fill !== 'transparent' ? n.fill : 'transparent'));
      if (n.type === 'ELLIPSE') st.push('border-radius:50%');
      else if (n.radius) st.push('border-radius:' + n.radius + 'px');
      if (n.stroke && n.strokeWidth) st.push('border:' + n.strokeWidth + 'px solid ' + n.stroke);
    }
    return st.join(';');
  }

  var LINE_PRESETS = {
    solid:   { label: '实线',   dash: '',         cap: 'round',  rough: 0,   alpha: 1,    wmul: 1 },
    pencil:  { label: '铅笔',   dash: '',         cap: 'round',  rough: 2.2, alpha: 0.8,  wmul: 0.9 },
    ink:     { label: '墨水',   dash: '',         cap: 'round',  rough: 0.7, alpha: 1,    wmul: 1 },
    brush:   { label: '毛笔',   dash: '',         cap: 'round',  rough: 1.6, alpha: 0.95, wmul: 1.7 },
    chalk:   { label: '粉笔',   dash: '7 3',      cap: 'round',  rough: 3,   alpha: 0.78, wmul: 1 },
    marker:  { label: '荧光笔', dash: '',         cap: 'square', rough: 0,   alpha: 0.45, wmul: 2.4 },
    dash:    { label: '虚线',   dash: '10 6',     cap: 'butt',   rough: 0,   alpha: 1,    wmul: 1 },
    dot:     { label: '点线',   dash: '1 7',      cap: 'round',  rough: 0,   alpha: 1,    wmul: 1 },
    dashdot: { label: '点划线', dash: '12 5 2 5', cap: 'butt',   rough: 0,   alpha: 1,    wmul: 1 }
  };
  function linePreset(n) { return LINE_PRESETS[n.lineStyle] || LINE_PRESETS.solid; }

  // 一条线的描边属性 + 需要的 defs（渐变 / 手绘抖动滤镜）——画布、导出 SVG、导出 HTML 三处共用
  function linePaint(n, uid, box) {
    var ps = linePreset(n);
    var sw = Math.max(0.5, num(n.strokeWidth, 2) * (ps.wmul || 1));
    var dash = (n.dash != null && n.dash !== '') ? String(n.dash) : (ps.dash || '');
    var cap = n.linecap || ps.cap || 'round';
    var join = n.linejoin || 'round';
    var alpha = (ps.alpha != null ? ps.alpha : 1) * (n.strokeOpacity != null ? num(n.strokeOpacity, 1) : 1);
    var rough = (n.rough != null && n.rough !== '') ? num(n.rough, 0) : (ps.rough || 0);
    var stroke = esc(n.stroke || '#2E7D5B');
    var defs = '';
    var bx = box || { x: 0, y: 0, w: Math.max(1, num(n.w, 1)), h: Math.max(1, num(n.h, 1)) };
    var g = String(n.grad || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    if (g.length >= 2) {
      defs += '<defs><linearGradient id="' + uid + 'g" gradientUnits="userSpaceOnUse" x1="' + rnd(bx.x) + '" y1="' + rnd(bx.y) +
        '" x2="' + rnd(bx.x + bx.w) + '" y2="' + rnd(bx.y + bx.h) + '">' +
        '<stop offset="0" stop-color="' + esc(g[0]) + '"/><stop offset="1" stop-color="' + esc(g[1]) + '"/></linearGradient></defs>';
      stroke = 'url(#' + uid + 'g)';
    }
    var flt = '';
    if (rough > 0) {
      defs += '<defs><filter id="' + uid + 'f" filterUnits="userSpaceOnUse" x="' + rnd(bx.x - 14) + '" y="' + rnd(bx.y - 14) +
        '" width="' + rnd(bx.w + 28) + '" height="' + rnd(bx.h + 28) + '">' +
        '<feTurbulence type="fractalNoise" baseFrequency="0.035" numOctaves="2" seed="' + (n.seed || 7) + '" result="t"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="t" scale="' + rough + '" xChannelSelector="R" yChannelSelector="G"/></filter></defs>';
      flt = ' filter="url(#' + uid + 'f)"';
    }
    var a = ' fill="none" stroke="' + stroke + '" stroke-width="' + rnd(sw) + '"' +
      ' stroke-linecap="' + cap + '" stroke-linejoin="' + join + '"' +
      (dash ? ' stroke-dasharray="' + esc(dash) + '"' : '') +
      (alpha < 0.999 ? ' stroke-opacity="' + rnd(alpha) + '"' : '') + flt;
    return { a: a, defs: defs };
  }

  /* ======================================================================
     画风质感引擎（style engine）—— 真实材质，而不是只换线型 / 描边
     ----------------------------------------------------------------------
     口径（前后端必须一致）：
       · doc.style ∈ STYLE_IDS（默认 'plain'）；doc.styleStrength 0~1（默认 0.6）
       · 节点可覆盖：n.style（空 = 跟随画布；'plain' = 该节点不要质感）、n.styleStrength
       · 滤镜 id：文档级 dsfx-<style>；节点覆盖 dsfx-<style>-<nodeid>
       · defs 容器：<svg id="ds-style-defs">；画布纹理叠加层：.ds-tex-overlay（4 层）
     · 滤镜一律 filterUnits="userSpaceOnUse" 大区域（细线 h=2 用 bbox 会被裁掉）
     · 切换画风只刷新 defs / 纹理层 / 节点 filter，不重建节点 DOM → 不打断回放的逐笔
     ====================================================================== */
  var STYLE_IDS = ['plain', 'sketch', 'charcoal', 'oil', 'ink', 'watercolor', 'pastel', 'woodcut'];
  var STYLE_META = {
    plain:      { label: '原图（无质感）' },
    sketch:     { label: '铅笔素描' },
    charcoal:   { label: '炭笔' },
    oil:        { label: '油画' },
    ink:        { label: '水墨' },
    watercolor: { label: '水彩' },
    pastel:     { label: '彩铅' },
    woodcut:    { label: '版画' }
  };
  function docStyle(d) {
    var v = d && d.style ? String(d.style) : '';
    return STYLE_IDS.indexOf(v) >= 0 ? v : 'plain';
  }
  function docStyleStrength(d) {
    if (!d || d.styleStrength == null || d.styleStrength === '') return 0.6;
    return clamp(num(d.styleStrength, 0.6), 0, 1);
  }
  function nodeStyleId(n, d) {
    var v = n && n.style ? String(n.style) : '';
    if (v && STYLE_IDS.indexOf(v) >= 0) return v;
    return docStyle(d || cur());
  }
  function nodeStyleStrength(n, d) {
    if (n && n.style && n.styleStrength != null && n.styleStrength !== '') return clamp(num(n.styleStrength, 0.6), 0, 1);
    return docStyleStrength(d || cur());
  }
  function nodeFxId(n) {
    var v = n && n.style ? String(n.style) : '';
    if (v && STYLE_IDS.indexOf(v) >= 0) return v === 'plain' ? '' : ('dsfx-' + v + '-' + n.id);
    var ds = docStyle(cur());
    return ds === 'plain' ? '' : ('dsfx-' + ds);
  }

  /* ---- 滤镜原语小工具（全部以 s=0~1 的强度线性驱动参数） ---- */
  function fx2(v) { return Math.round(v * 100) / 100; }
  function fxLevel(inName, outName, slope, inter) {
    return '<feComponentTransfer in="' + inName + '" result="' + outName + '">' +
      '<feFuncR type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/>' +
      '<feFuncG type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/>' +
      '<feFuncB type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/>' +
    '</feComponentTransfer>';
  }
  // 画风内部肌理：feTurbulence → 单通道灰度（alpha=1）→ 线性拉伸成 [inter .. inter+slope] 的乘性纹理
  function fxMottle(tag, bf, oct, seed, slope, inter) {
    return '<feTurbulence type="fractalNoise" baseFrequency="' + bf + '" numOctaves="' + oct + '" seed="' + seed + '" result="' + tag + 'z"/>' +
      '<feColorMatrix in="' + tag + 'z" type="matrix" values="1 0 0 0 0  1 0 0 0 0  1 0 0 0 0  0 0 0 0 1" result="' + tag + 'g"/>' +
      '<feComponentTransfer in="' + tag + 'g" result="' + tag + 'm">' +
        '<feFuncR type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/>' +
        '<feFuncG type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/>' +
        '<feFuncB type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/>' +
      '</feComponentTransfer>';
  }
  // 乘性叠加（k1=1 的 arithmetic 同时保住原 alpha，不会铺满整个 bbox）
  function fxMul(tag, inName, outName) {
    return '<feComposite in="' + inName + '" in2="' + tag + 'm" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="' + outName + '"/>';
  }
  // 纸齿 / 颗粒：湍流 alpha 当蒙版，打出“铅笔没着上的纸点 / 墨的飞白”
  function fxTooth(seed, bf, oct, slope, inter) {
    return '<feTurbulence type="fractalNoise" baseFrequency="' + bf + '" numOctaves="' + oct + '" seed="' + seed + '" result="tz"/>' +
      '<feComponentTransfer in="tz" result="tooth"><feFuncA type="linear" slope="' + fx2(slope) + '" intercept="' + fx2(inter) + '"/></feComponentTransfer>';
  }
  function fxGrainHoles(inName, outName, amount) {
    return '<feComposite in="' + inName + '" in2="tooth" operator="in" result="gh"/>' +
      '<feComposite in="' + inName + '" in2="gh" operator="arithmetic" k2="' + fx2(1 - amount) + '" k3="' + fx2(amount) + '" k4="0" result="' + outName + '"/>';
  }

  // 一张滤镜：id = dsfx-<style> 或 dsfx-<style>-<nodeid>；W = 画布长边（区域要盖住细线，不能用 bbox）
  function dsfxFilter(id, style, s, W) {
    s = clamp(num(s, 0.6), 0, 1);
    var R = Math.max(360, Math.round(num(W, 800)) + 240);
    var reg = 'filterUnits="userSpaceOnUse" x="-120" y="-120" width="' + R + '" height="' + R + '" color-interpolation-filters="sRGB"';
    var b = '';
    if (style === 'sketch') {
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.026 0.038" numOctaves="2" seed="11" result="wob"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="wob" scale="' + fx2(0.8 + 4.6 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feColorMatrix in="d" type="matrix" values="0.32 0.58 0.10 0 0  0.32 0.58 0.10 0 0  0.32 0.58 0.10 0 0  0 0 0 1 0" result="g"/>' +
        fxLevel('g', 'pale', 0.62 + 0.30 * s, 0.20 - 0.10 * s) +
        fxMottle('m1', '0.018 0.42', 2, 41, 0.30 + 0.25 * s, 0.80 - 0.12 * s) + fxMul('m1', 'pale', 'p1') +
        fxTooth(5, '0.82', 3, 0.7 + 1.5 * s, 0.55 - 0.45 * s) + fxGrainHoles('p1', 'out', 0.55 * s);
    } else if (style === 'charcoal') {
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.018 0.03" numOctaves="2" seed="17" result="wob"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="wob" scale="' + fx2(1.6 + 7.5 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feColorMatrix in="d" type="matrix" values="0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0 0 0 1 0" result="g"/>' +
        fxLevel('g', 'dk', 0.55 + 0.5 * s, 0) +
        fxMottle('m1', '0.012 0.3', 3, 43, 0.45 + 0.30 * s, 0.72 - 0.2 * s) + fxMul('m1', 'dk', 'd1') +
        fxLevel('d1', 'd2', 1.04, 0) +
        fxTooth(23, '0.55 0.6', 4, 1.6 + 2.2 * s, 0.35 - 0.42 * s) + fxGrainHoles('d2', 'g2', 0.62 * s) +
        '<feGaussianBlur in="g2" stdDeviation="' + fx2(0.2 + 0.5 * s) + '"/>';
    } else if (style === 'oil') {
      /* 油画（真实厚涂质感）：笔触位移 → 提饱和/对比 → 颜料斑驳乘性 → 厚涂漫反射浮雕
         → (a) 镜面油光 feSpecularLighting（高斯柔化）→ screen → (b) 刮刀脊 → screen → 遮回原 alpha
         口径（与后端 backend/design_studio.py 的 _dsfx_filter oil 分支逐项对齐）：
           paint: 双层笔触 paintA(0.004 0.026 粗横笔) + paintB(0.046 0.052 碎笔) 经 warp(0.005 0.007) 低频扭曲后 0.70/0.30 混合
           specular: surfaceScale = 12*(0.4+0.6s)，specularConstant=0.9，specularExponent=30，
                     lighting-color=#fffbe8，elevation=52；之后 feGaussianBlur stdDeviation=0.3+0.7s 柔化
           ridge: feMorphology erode radius = 1.5*s → |light − erode| → 灰度 → ×0.7*s → screen */
      var oSS = fx2(12 * (0.4 + 0.6 * s));
      var oEr = fx2(1.5 * s);
      var oRk = fx2(0.7 * s);
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.02 0.045" numOctaves="3" seed="21" result="brush"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="brush" scale="' + fx2(18 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feColorMatrix in="d" type="saturate" values="' + fx2(1.15 + 0.55 * s) + '" result="sat"/>' +
        fxLevel('sat', 'con', 1.03 + 0.16 * s, -0.02 * s) +
        '<feTurbulence type="fractalNoise" baseFrequency="0.012 0.04" numOctaves="3" seed="29" result="pig"/>' +
        '<feColorMatrix in="pig" type="matrix" values="0.34 0 0 0 0.83  0 0.34 0 0 0.83  0 0 0.34 0 0.83  0 0 0 0 1" result="pigC"/>' +
        '<feComposite in="con" in2="pigC" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="m1b"/>' +
        '<feTurbulence type="fractalNoise" baseFrequency="0.004 0.026" numOctaves="4" seed="37" result="paintA"/>' +
        '<feTurbulence type="fractalNoise" baseFrequency="0.046 0.052" numOctaves="3" seed="53" result="paintB"/>' +
        '<feTurbulence type="fractalNoise" baseFrequency="0.005 0.007" numOctaves="2" seed="71" result="warp"/>' +
        '<feDisplacementMap in="paintA" in2="warp" scale="70" xChannelSelector="R" yChannelSelector="G" result="paintA2"/>' +
        '<feDisplacementMap in="paintB" in2="warp" scale="40" xChannelSelector="R" yChannelSelector="G" result="paintB2"/>' +
        '<feComposite in="paintA2" in2="paintB2" operator="arithmetic" k1="0" k2="0.70" k3="0.30" k4="0" result="paint"/>' +
        '<feDiffuseLighting in="paint" surfaceScale="' + fx2(1.6 + 4.2 * s) + '" diffuseConstant="1" lighting-color="#ffffff" result="light"><feDistantLight azimuth="135" elevation="55"/></feDiffuseLighting>' +
        '<feComposite in="m1b" in2="light" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="lit0"/>' +
        fxLevel('lit0', 'lit1', 1.18, 0.01) +
        '<feSpecularLighting in="paint" surfaceScale="' + oSS + '" specularConstant="0.9" specularExponent="30" lighting-color="#fffbe8" result="spec0"><feDistantLight azimuth="135" elevation="52"/></feSpecularLighting>' +
        '<feGaussianBlur in="spec0" stdDeviation="' + fx2(0.3 + 0.7 * s) + '" result="spec1"/>' +
        '<feComponentTransfer in="spec1" result="specG"><feFuncA type="linear" slope="' + fx2(s) + '"/></feComponentTransfer>' +
        '<feComposite in="specG" in2="d" operator="in" result="specM"/>' +
        '<feBlend in="specM" in2="lit1" mode="screen" result="lit2"/>' +
        '<feMorphology in="light" operator="erode" radius="' + oEr + '" result="erR"/>' +
        '<feBlend in="light" in2="erR" mode="difference" result="ridge0"/>' +
        '<feColorMatrix in="ridge0" type="matrix" values="0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0.34 0.56 0.10 0 0  0 0 0 0 1" result="ridgeW"/>' +
        '<feComponentTransfer in="ridgeW" result="ridgeK"><feFuncR type="linear" slope="' + oRk + '"/><feFuncG type="linear" slope="' + oRk + '"/><feFuncB type="linear" slope="' + oRk + '"/></feComponentTransfer>' +
        '<feComposite in="ridgeK" in2="d" operator="in" result="ridgeM"/>' +
        '<feBlend in="ridgeM" in2="lit2" mode="screen" result="lit3"/>' +
        '<feComposite in="lit3" in2="d" operator="in" result="out"/>';
    } else if (style === 'ink') {
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.006 0.018" numOctaves="2" seed="7" result="wash"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="wash" scale="' + fx2(1.5 + 8 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feGaussianBlur in="d" stdDeviation="' + fx2(0.25 + 0.45 * s) + '" result="soft"/>' +
        '<feColorMatrix in="soft" type="saturate" values="' + fx2(1 - 0.7 * s) + '" result="tone0"/>' +
        fxLevel('tone0', 'tone1', 1.12 + 0.3 * s, -0.08 * s) +
        fxMottle('m1', '0.008 0.012', 3, 3, 0.5 + 0.28 * s, 0.7 - 0.2 * s) + fxMul('m1', 'tone1', 'tone2') + fxLevel('tone2', 'tone2b', 1.06, 0) +
        '<feMorphology in="tone2b" operator="erode" radius="' + fx2(0.4 + 0.8 * s) + '" result="er"/>' +
        '<feComposite in="tone2b" in2="er" operator="out" result="rim"/>' +
        '<feColorMatrix in="rim" type="matrix" values="0.35 0 0 0 0  0 0.35 0 0 0  0 0 0.36 0 0  0 0 0 1 0" result="rimD"/>' +
        '<feGaussianBlur in="tone2b" stdDeviation="' + fx2(2 + 5 * s) + '" result="b0"/>' +
        '<feComponentTransfer in="b0" result="bleed"><feFuncA type="linear" slope="' + fx2(0.35 + 0.35 * s) + '"/></feComponentTransfer>' +
        '<feMerge result="mg"><feMergeNode in="bleed"/><feMergeNode in="tone2b"/><feMergeNode in="rimD"/></feMerge>' +
        fxTooth(4, '0.05 0.9', 2, 0.5 + 1.6 * s, 0.55 - 0.45 * s) + fxGrainHoles('mg', 'out', 0.35 * s);
    } else if (style === 'watercolor') {
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.013 0.02" numOctaves="2" seed="9" result="wc"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="wc" scale="' + fx2(2 + 8 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feGaussianBlur in="d" stdDeviation="' + fx2(0.25 + 0.5 * s) + '" result="soft"/>' +
        '<feColorMatrix in="soft" type="saturate" values="' + fx2(1 + 0.3 * s) + '" result="sat"/>' +
        fxLevel('sat', 'wash', 0.92, 0.06) +
        fxMottle('m1', '0.01 0.016', 4, 14, 0.5 + 0.3 * s, 0.72 - 0.22 * s) + fxMul('m1', 'wash', 'w1') +
        fxLevel('w1', 'wc3', 1.08, 0) +
        '<feGaussianBlur in="wc3" stdDeviation="' + fx2(2 + 5 * s) + '" result="halo0"/>' +
        '<feComponentTransfer in="halo0" result="halo"><feFuncA type="linear" slope="' + fx2(0.18 + 0.22 * s) + '"/></feComponentTransfer>' +
        '<feMorphology in="wc3" operator="erode" radius="' + fx2(0.6 + 1.2 * s) + '" result="er"/>' +
        '<feComposite in="wc3" in2="er" operator="out" result="rim"/>' +
        '<feColorMatrix in="rim" type="matrix" values="0.40 0 0 0 0  0 0.40 0 0 0  0 0 0.45 0 0  0 0 0 1 0" result="rimD"/>' +
        '<feGaussianBlur in="rimD" stdDeviation="' + fx2(0.25 + 0.35 * s) + '" result="rimB"/>' +
        '<feMerge result="mg"><feMergeNode in="halo"/><feMergeNode in="wc3"/><feMergeNode in="rimB"/></feMerge>' +
        fxTooth(6, '0.75', 3, 0.5 + 1.2 * s, 0.6 - 0.42 * s) + fxGrainHoles('mg', 'out', 0.3 * s);
    } else if (style === 'pastel') {
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.05 0.07" numOctaves="2" seed="23" result="ch"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="ch" scale="' + fx2(1 + 5 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feGaussianBlur in="d" stdDeviation="' + fx2(0.25 + 0.5 * s) + '" result="soft"/>' +
        '<feColorMatrix in="soft" type="saturate" values="' + fx2(1.05 + 0.32 * s) + '" result="sat"/>' +
        fxLevel('sat', 'pale', 0.9, 0.09) +
        fxMottle('m1', '0.02 0.1', 3, 47, 0.32 + 0.25 * s, 0.78 - 0.14 * s) + fxMul('m1', 'pale', 'p1') + fxLevel('p1', 'p1b', 1.06, 0) +
        fxTooth(31, '0.55', 2, 0.5 + 1.0 * s, 0.7 - 0.45 * s) + fxGrainHoles('p1b', 'out', 0.3 * s);
    } else if (style === 'woodcut') {
      b = '<feTurbulence type="fractalNoise" baseFrequency="0.024 0.05" numOctaves="2" seed="13" result="carve"/>' +
        '<feDisplacementMap in="SourceGraphic" in2="carve" scale="' + fx2(2.2 + 7 * s) + '" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
        '<feColorMatrix in="d" type="saturate" values="' + fx2(1 - 0.22 * s) + '" result="g"/>' +
        fxLevel('g', 'con', 1 + 0.16 * s, -0.02 * s) +
        '<feMorphology in="con" operator="erode" radius="' + fx2(0.5 + 0.8 * s) + '" result="er"/>' +
        '<feComposite in="con" in2="er" operator="out" result="ring"/>' +
        '<feColorMatrix in="ring" type="matrix" values="0.2 0 0 0 0  0 0.2 0 0 0  0 0 0.22 0 0  0 0 0 1 0" result="ringD"/>' +
        '<feMerge result="inked"><feMergeNode in="con"/><feMergeNode in="ringD"/></feMerge>' +
        fxMottle('m1', '0.02 0.4', 3, 17, 0.42 + 0.25 * s, 0.76 - 0.18 * s) + fxMul('m1', 'inked', 'c2') +
        fxLevel('c2', 'c3', 1.05, 0) +
        fxTooth(19, '0.42 0.55', 3, 0.8 + 1.6 * s, 0.62 - 0.45 * s) + fxGrainHoles('c3', 'out', 0.25 * s);
    }
    if (!b) return '';
    return '<filter id="' + id + '" ' + reg + '>' + b + '</filter>';
  }

  // 要建哪些滤镜：文档级 dsfx-<style> + 每个节点覆盖 dsfx-<style>-<nodeid>
  function styleDefsHtml(d) {
    var out = [];
    var W = Math.max(320, num(d.width, 800), num(d.height, 600));
    var st = docStyle(d), s = docStyleStrength(d);
    if (st !== 'plain') out.push(dsfxFilter('dsfx-' + st, st, s, W));
    (d.nodes || []).forEach(function (n) {
      if (!n || !n.id) return;
      var ns = n.style ? String(n.style) : '';
      if (!ns || ns === 'plain' || STYLE_IDS.indexOf(ns) < 0) return;
      out.push(dsfxFilter('dsfx-' + ns + '-' + n.id, ns, nodeStyleStrength(n, d), W));
    });
    return out.join('');
  }
  function styleDefsKey(d) {
    var k = docStyle(d) + '|' + docStyleStrength(d) + '|' + Math.round(num(d.width, 800)) + 'x' + Math.round(num(d.height, 600));
    (d.nodes || []).forEach(function (n) {
      if (n && n.style) k += '|' + n.id + ':' + n.style + ':' + nodeStyleStrength(n, d);
    });
    return k;
  }
  var styleDefsKeyCache = '';
  function renderStyleDefs() {
    if (!D.styleDefs) return;
    var d = cur();
    var key = styleDefsKey(d);
    if (key === styleDefsKeyCache) return;
    styleDefsKeyCache = key;
    D.styleDefs.innerHTML = '<defs>' + styleDefsHtml(d) + '</defs>';
  }
  // 给 artboard 落 data-style（纹理层走 CSS）+ 强度变量 --ds-k（0.6 → 1）
  function applyStyleToArtboard() {
    var d = cur();
    var st = docStyle(d), s = docStyleStrength(d);
    if (D.artboard) {
      D.artboard.setAttribute('data-style', st);
      D.artboard.style.setProperty('--ds-k', (s / 0.6).toFixed(3));
    }
    if (D.root) D.root.setAttribute('data-style', st);
  }
  // 给每个节点 div 挂 CSS filter: url(#dsfx-xxx)（节点覆盖用 <style>-<nodeid>；'plain' 不挂）
  function applyNodeStyleFilters() {
    if (!D.nodesEl) return;
    var els = qa('.ds-node', D.nodesEl);
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      var n = nodeById(el.getAttribute('data-id'));
      var fid = n ? nodeFxId(n) : '';
      var want = fid ? ('url(#' + fid + ')') : '';
      if (el.style.filter !== want) el.style.filter = want;
    }
  }
  function syncStyleControls() {
    var d = cur();
    var st = docStyle(d), s = docStyleStrength(d);
    if (D.styleSel && D.styleSel.value !== st) D.styleSel.value = st;
    if (D.styleRange) D.styleRange.value = String(Math.round(s * 100));
    if (D.styleVal) D.styleVal.textContent = Math.round(s * 100) + '%';
    if (D.styleBar) D.styleBar.setAttribute('data-style', st);
  }
  function refreshStyleUI() {
    renderStyleDefs();
    applyStyleToArtboard();
    applyNodeStyleFilters();
    syncStyleControls();
  }
  // 换画风：只刷新 defs / 纹理 / filter，不重建节点 DOM（回放中的逐笔不受影响）
  function setDocStyle(style) {
    var d = cur();
    var st = STYLE_IDS.indexOf(String(style)) >= 0 ? String(style) : 'plain';
    if (st === docStyle(d) && d.style) return;
    pushUndo();
    S.styleSnap = null;
    d.style = st;
    if (d.styleStrength == null || d.styleStrength === '') d.styleStrength = 0.6;
    markDirty();
    refreshStyleUI();
  }
  function setDocStyleStrength(v, commit) {
    var d = cur();
    var s = clamp(num(v, 60) / 100, 0, 1);
    var curS = docStyleStrength(d);
    if (Math.abs(s - curS) < 0.0005 && d.styleStrength != null) { syncStyleControls(); if (commit) commitStyleStrength(); return; }
    if (!S.styleSnap) S.styleSnap = JSON.stringify(S.doc);
    d.style = docStyle(d);
    d.styleStrength = Math.round(s * 100) / 100;
    markDirty();
    refreshStyleUI();
    if (commit) commitStyleStrength();
  }
  function commitStyleStrength() {
    if (!S.styleSnap) return;
    var snap = S.styleSnap; S.styleSnap = null;
    if (snap === JSON.stringify(S.doc)) return;
    S.undo.push(snap);
    if (S.undo.length > UNDO_MAX) S.undo.shift();
    S.redo.length = 0;
  }

  function lineSvg(n) {
    var pts = (n.points && n.points.length >= 2) ? n.points : [[n.x, n.y], [n.x + n.w, n.y + n.h]];
    var pstr = pts.map(function (p) {
      return rnd(num(p[0]) - num(n.x)) + ',' + rnd(num(p[1]) - num(n.y));
    }).join(' ');
    var w = Math.max(1, n.w), hh = Math.max(1, n.h);
    var lp = linePaint(n, 'l' + String(n.id || '0').replace(/[^A-Za-z0-9]/g, ''), { x: 0, y: 0, w: w, h: hh });
    return '<svg width="' + w + '" height="' + hh + '" viewBox="0 0 ' + w + ' ' + hh + '" style="overflow:visible">' +
      lp.defs + '<polyline points="' + pstr + '"' + lp.a + '/></svg>';
  }

  function nodeInner(n) {
    if (n.type === 'POLYGON') return polySvg(n);
    if (n.type === 'TEXT') return '<div class="ds-text-inner">' + esc(n.text || '') + '</div>';
    if (n.type === 'LINE') return lineSvg(n);
    if (n.type === 'IMAGE') return '<img class="ds-img-inner" src="' + esc(n.src || '') + '" alt="" draggable="false">';
    if (n.type === 'FRAME') return '<div class="ds-frame-inner"></div>';
    if (n.type === 'GROUP') return '<div class="ds-group-inner"></div>';
    return '';
  }

  function polyPoints(n) {
    if (n.points && n.points.length >= 3) return n.points;
    var cx = n.x + n.w / 2, cy = n.y + n.h / 2, rx = n.w / 2, ry = n.h / 2, out = [];
    for (var i = 0; i < 6; i++) {
      var a = -Math.PI / 2 + i * Math.PI / 3;
      out.push([cx + rx * Math.cos(a), cy + ry * Math.sin(a)]);
    }
    return out;
  }
  function polySvg(n) {
    var pts = polyPoints(n), w = Math.max(1, n.w), hh = Math.max(1, n.h);
    var pstr = pts.map(function (q) { return rnd(num(q[0]) - num(n.x)) + ',' + rnd(num(q[1]) - num(n.y)); }).join(' ');
    return '<svg width="' + w + '" height="' + hh + '" style="overflow:visible">' +
      '<polygon points="' + pstr + '" fill="' + (n.fill && n.fill !== 'transparent' ? n.fill : 'none') +
      '" stroke="' + (n.stroke || 'none') + '" stroke-width="' + num(n.strokeWidth, 1.5) + '" stroke-linejoin="round"/></svg>';
  }

  function nodeHtml(n) {
    return '<div class="' + nodeClass(n) + '" data-id="' + esc(n.id) + '" style="' + nodeStyle(n) + '">' +
      nodeInner(n) + '</div>';
  }

  function renderArtboard() {
    var d = cur();
    if (D.artboard) {
      D.artboard.style.width = rnd(d.width) + 'px';
      D.artboard.style.height = rnd(d.height) + 'px';
      D.artboard.style.background = d.background || '#ffffff';
    }
    if (D.artLabel) {
      D.artLabel.textContent = (d.name || '未命名设计') + ' · ' + Math.round(d.width) + '×' + Math.round(d.height);
      D.artLabel.style.left = rnd(S.panX) + 'px';
      D.artLabel.style.top = rnd(S.panY - 22) + 'px';
    }
    if (D.docname && document.activeElement !== D.docname) D.docname.value = d.name || '';
  }

  // 大文档快渲染：单条 LINE 画到 canvas（回放也走这里 → 一笔一笔画）
  function bulkOne(ctx, n) {
    var pts = (n.points && n.points.length >= 2) ? n.points : [[n.x, n.y], [n.x + n.w, n.y + n.h]];
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (var j = 1; j < pts.length; j++) ctx.lineTo(pts[j][0], pts[j][1]);
    ctx.strokeStyle = n.stroke || '#33302B';
    ctx.globalAlpha = (n.strokeOpacity != null ? +n.strokeOpacity : 1) * (n.opacity != null ? +n.opacity : 1);
    ctx.lineWidth = Math.max(0.4, +(n.strokeWidth || 1));
    ctx.setLineDash(n.dash ? String(n.dash).split(/[ ,]+/).map(Number) : []);
    ctx.stroke();
  }

  function bulkDrawRange(ctx, lines, from, to) {
    for (var i = from; i < to; i++) bulkOne(ctx, lines[i]);
    ctx.globalAlpha = 1; ctx.setLineDash([]);
  }

  function renderNodes() {
    if (!D.nodesEl) return;
    if (typeof RP !== 'undefined' && RP.on) rpStop();
    var d = cur();
    var all = d.nodes || [];
    // 大文档（笔触很多）快速渲染：LINE 节点画到一张 canvas 上，其余节点照常走 DOM
    if (all.length > 4000) {
      var rest = all.filter(function (n) { return n.type !== 'LINE'; });
      var lines = all.filter(function (n) { return n.type === 'LINE' && !n.hidden; });
      D.nodesEl.innerHTML = rest.map(nodeHtml).join('') +
        '<canvas id="dsBulkCanvas" style="position:absolute;left:0;top:0;pointer-events:none"></canvas>';
      var cv = document.getElementById('dsBulkCanvas');
      if (cv) {
        var bw = Math.max(1, Math.round(d.width)), bh = Math.max(1, Math.round(d.height));
        cv.width = bw; cv.height = bh; cv.style.width = bw + 'px'; cv.style.height = bh + 'px';
        var ctx = cv.getContext('2d');
        ctx.lineCap = 'round'; ctx.lineJoin = 'round';
        D.bulk = { ctx: ctx, cv: cv, lines: lines };
        bulkDrawRange(ctx, lines, 0, lines.length);
      }
      applyWorld();
      applyNodeStyleFilters();
      return;
    }
    D.bulk = null;   // 小文档走 DOM，清掉上一张大文档留下的 canvas 引用
    var html = all.map(nodeHtml).join('');
    D.nodesEl.innerHTML = html;
    applyWorld();
    applyNodeStyleFilters();
  }

  function selBoxRect(nodes) {
    var x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    nodes.forEach(function (n) {
      var nx0 = Math.min(n.x, n.x + n.w), ny0 = Math.min(n.y, n.y + n.h);
      var nx1 = Math.max(n.x, n.x + n.w), ny1 = Math.max(n.y, n.y + n.h);
      x0 = Math.min(x0, nx0); y0 = Math.min(y0, ny0);
      x1 = Math.max(x1, nx1); y1 = Math.max(y1, ny1);
    });
    return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
  }

  function renderSelBoxes() {
    var nodes = selNodes().filter(function (n) { return !n.hidden; });
    if (!nodes.length) {
      D.selbox.style.display = 'none';
      D.multibox.style.display = 'none';
      return;
    }
    if (nodes.length === 1) {
      var n = nodes[0];
      var r = selBoxRect([n]);
      var dirs = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
      D.selbox.innerHTML = dirs.map(function (d) {
        return '<span class="ds-handle" data-dir="' + d + '"></span>';
      }).join('');
      D.selbox.style.display = 'block';
      D.selbox.style.left = rnd(S.panX + r.x * S.zoom) + 'px';
      D.selbox.style.top = rnd(S.panY + r.y * S.zoom) + 'px';
      D.selbox.style.width = Math.max(1, rnd(r.w * S.zoom)) + 'px';
      D.selbox.style.height = Math.max(1, rnd(r.h * S.zoom)) + 'px';
      D.multibox.style.display = 'none';
    } else {
      var rr = selBoxRect(nodes);
      D.selbox.style.display = 'none';
      D.multibox.style.display = 'block';
      D.multibox.style.left = rnd(S.panX + rr.x * S.zoom) + 'px';
      D.multibox.style.top = rnd(S.panY + rr.y * S.zoom) + 'px';
      D.multibox.style.width = Math.max(1, rnd(rr.w * S.zoom)) + 'px';
      D.multibox.style.height = Math.max(1, rnd(rr.h * S.zoom)) + 'px';
    }
  }

  var ICO_BY_TYPE = { RECT: '▭', TEXT: 'T', ELLIPSE: '◯', LINE: '／', POLYGON: '⬠', FRAME: '▣', GROUP: '▤', IMAGE: '🖼' };

  function renderLayers() {
    var d = cur();
    var ns = d.nodes || [];
    D.count.textContent = String(ns.length);
    if (!ns.length) {
      D.layers.innerHTML = '<div class="ds-layer-empty">还没有图层<br>用左侧工具在画布上画一个吧</div>';
      return;
    }
    var rows = [];
    var cap = 200;
    var stop = Math.max(0, ns.length - cap);
    if (ns.length > cap) {
      rows.push('<div class="ds-layer-empty">共 ' + ns.length + ' 个节点，只列出最后 ' + cap + ' 个</div>');
    }
    for (var i = ns.length - 1; i >= stop; i--) {
      var n = ns[i];
      var sel = S.sel.indexOf(n.id) >= 0;
      var cls = 'ds-layer' + (sel ? ' ds-layer-sel' : '') + (n.hidden ? ' ds-layer-hidden' : '');
      rows.push('<div class="' + cls + '" data-layer="' + esc(n.id) + '" title="' + esc(n.name || n.type) + '">' +
        '<span class="ds-layer-ico">' + (ICO_BY_TYPE[n.type] || '▫') + '</span>' +
        '<span class="ds-layer-name">' + esc(n.name || n.type) + '</span>' +
        '<button type="button" class="ds-layer-eye" data-eye="' + esc(n.id) + '" title="显示 / 隐藏">' +
        (n.hidden ? '🚫' : '👁') + '</button></div>');
    }
    D.layers.innerHTML = rows.join('');
  }

  function fieldNum(label, prop, val, step) {
    return '<label class="ds-field"><span>' + label + '</span>' +
      '<input class="ds-input" type="number" step="' + (step || 1) + '" data-prop="' + prop + '" value="' + rnd(num(val)) + '"></label>';
  }

  function fieldSelect(label, prop, val, presets) {
    var opts = '';
    Object.keys(presets).forEach(function (k) {
      opts += '<option value="' + k + '"' + (k === val ? ' selected' : '') + '>' + presets[k].label + '</option>';
    });
    return '<label class="ds-field"><span>' + label + '</span><select class="ds-select" data-prop="' + prop + '">' + opts + '</select></label>';
  }

  function colorRow(label, prop, val) {
    var v = /^#[0-9a-fA-F]{6}$/.test(String(val || '')) ? val : '#ffffff';
    return '<div class="ds-field ds-field-wide"><span>' + label + '</span>' +
      '<div class="ds-color-row"><input class="ds-color" type="color" data-prop="' + prop + '" value="' + v + '">' +
      '<span class="ds-color-hex">' + esc(val || '无') + '</span>' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-clear="' + prop + '" title="清空为透明">透明</button></div></div>';
  }

  function renderProps() {
    var nodes = selNodes();
    D.propCount.textContent = nodes.length ? ('已选 ' + nodes.length) : '';
    if (!nodes.length) {
      var d = cur();
      D.props.innerHTML = '<div class="ds-empty-props"><div class="ds-empty-ico">◫</div>' +
        '未选中对象<br><span style="font-size:11px">点画布上的元素，或从左侧图层里选</span>' +
        '<div class="ds-prop-title" style="margin-top:14px">画板</div>' +
        '<div class="ds-prop-grid">' +
        fieldNum('宽', 'docWidth', d.width) + fieldNum('高', 'docHeight', d.height) +
        '</div>' + colorRow('背景', 'docBackground', d.background) +
        '</div>';
      qa('[data-prop="docWidth"],[data-prop="docHeight"],[data-prop="docBackground"]', D.props).forEach(function (el) {
        el.addEventListener('change', function () {
          var p = el.getAttribute('data-prop');
          pushUndo();
          if (p === 'docWidth') cur().width = clamp(num(el.value, 800), 16, 20000);
          if (p === 'docHeight') cur().height = clamp(num(el.value, 600), 16, 20000);
          if (p === 'docBackground') cur().background = el.value;
          markDirty(); renderAll();
        });
      });
      return;
    }
    if (nodes.length > 1) {
      D.props.innerHTML = '<div class="ds-empty-props" style="padding:10px 2px">' +
        '<div class="ds-empty-ico">❐</div>已选中 ' + nodes.length + ' 个对象' +
        '<div class="ds-prop-title" style="margin-top:12px">对齐</div>' +
        '<div class="ds-prop-grid-3">' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-align="left" title="左对齐">左对齐</button>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-align="hcen" title="水平居中">水平居中</button>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-align="right" title="右对齐">右对齐</button>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-align="top" title="顶对齐">顶对齐</button>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-align="vcen" title="垂直居中">垂直居中</button>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-align="bottom" title="底对齐">底对齐</button>' +
        '</div>' +
        '<div class="ds-prop-title" style="margin-top:12px">批量</div>' +
        '<div class="ds-prop-grid">' + colorRow('填充', 'fill', nodes[0].fill) + '</div>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-act="dup" style="margin-top:8px">复制所选（Ctrl+D）</button>' +
        '<button type="button" class="ds-btn ds-btn-ghost" data-act="del" style="margin-top:6px">删除所选（Delete）</button>' +
        '</div>';
      qa('[data-align]', D.props).forEach(function (b) {
        b.addEventListener('click', function () { alignSel(b.getAttribute('data-align')); });
      });
      var f = q('[data-prop="fill"]', D.props);
      if (f) f.addEventListener('change', function () {
        pushUndo();
        nodes.forEach(function (n) { n.fill = f.value; });
        markDirty(); renderAll();
      });
      qa('[data-act="dup"]', D.props).forEach(function (b) { b.addEventListener('click', duplicateSel); });
      qa('[data-act="del"]', D.props).forEach(function (b) { b.addEventListener('click', deleteSel); });
      return;
    }

    var n = nodes[0];
    var html = [];
    html.push('<div class="ds-prop-title">对象</div>');
    html.push('<div class="ds-prop-grid">');
    html.push('<label class="ds-field ds-field-wide"><span>名称</span>' +
      '<input class="ds-input" type="text" data-prop="name" value="' + esc(n.name || '') + '"></label>');
    html.push('<div class="ds-field"><span>类型</span><input class="ds-input" type="text" value="' + esc(n.type) + '" disabled></div>');
    html.push('<div class="ds-field ds-field-wide"><span>不透明度</span>' +
      '<div class="ds-opacity-row"><input type="range" min="0" max="100" step="1" data-prop="opacityPct" value="' +
      Math.round(num(n.opacity, 1) * 100) + '"><span class="ds-opacity-val">' +
      Math.round(num(n.opacity, 1) * 100) + '%</span></div></div>');
    html.push('</div>');

    html.push('<div class="ds-prop-title">位置与尺寸</div><div class="ds-prop-grid">');
    html.push(fieldNum('X', 'x', n.x) + fieldNum('Y', 'y', n.y) + fieldNum('宽', 'w', n.w) + fieldNum('高', 'h', n.h));
    html.push('</div>');

    html.push('<div class="ds-prop-title">外观</div><div class="ds-prop-grid">');
    html.push(colorRow('填充', 'fill', n.fill));
    html.push(colorRow('描边', 'stroke', n.stroke));
    html.push(fieldNum('描边宽', 'strokeWidth', n.strokeWidth, 0.5) + fieldNum('圆角', 'radius', n.radius));
    html.push('</div>');

    if (n.type === 'LINE') {
      var lps = LINE_PRESETS[n.lineStyle || 'solid'] || LINE_PRESETS.solid;
      html.push('<div class="ds-prop-title">线条</div><div class="ds-prop-grid">');
      html.push(fieldSelect('线型', 'lineStyle', n.lineStyle || 'solid', LINE_PRESETS));
      html.push(fieldNum('手绘抖动', 'rough', (n.rough != null && n.rough !== '') ? n.rough : (lps.rough || 0), 0.5));
      html.push('</div>');
    }

    if (n.type === 'TEXT') {
      html.push('<div class="ds-prop-title">文字</div><div class="ds-prop-grid">');
      html.push('<label class="ds-field ds-field-wide"><span>内容</span>' +
        '<textarea class="ds-textarea" data-prop="text" rows="3">' + esc(n.text || '') + '</textarea></label>');
      html.push(fieldNum('字号', 'fontSize', n.fontSize));
      html.push('<label class="ds-field"><span>字重</span><select class="ds-select" data-prop="fontWeight">' +
        ['normal', '500', '600', '700', '800'].map(function (w) {
          return '<option value="' + w + '"' + (String(n.fontWeight || 'normal') === w ? ' selected' : '') + '>' + w + '</option>';
        }).join('') + '</select></label>');
      html.push(colorRow('文字色', 'color', n.color));
      html.push('<div class="ds-field ds-field-wide"><span>对齐</span><div class="ds-seg">' +
        ['left', 'center', 'right'].map(function (a) {
          var lbl = { left: '左', center: '中', right: '右' }[a];
          return '<button type="button" class="ds-btn ds-btn-ghost' + (n.align === a ? ' ds-seg-on' : '') +
            '" data-align-text="' + a + '">' + lbl + '</button>';
        }).join('') + '</div></div>');
      html.push('</div>');
    }
    // 节点级画风覆盖：跟随画布 / 指定画风 / plain 豁免 + 节点强度
    var curStyleId = docStyle(cur());
    var ownStyle = (n.style && STYLE_IDS.indexOf(String(n.style)) >= 0) ? String(n.style) : '';
    var ownStrength = (ownStyle && n.styleStrength != null && n.styleStrength !== '') ? num(n.styleStrength, 0.6) : docStyleStrength(cur());
    html.push('<div class="ds-prop-title">质感（画风）</div><div class="ds-prop-grid">');
    html.push('<label class="ds-field ds-field-wide"><span>节点画风（留空 = 跟随画布）</span>' +
      '<select class="ds-select" data-prop="style">' +
      '<option value=""' + (ownStyle ? '' : ' selected') + '>跟随画布（' + esc(STYLE_META[curStyleId].label) + '）</option>' +
      STYLE_IDS.map(function (k) {
        return '<option value="' + k + '"' + (ownStyle === k ? ' selected' : '') + '>' + esc(STYLE_META[k].label) + '</option>';
      }).join('') +
      '</select></label>');
    html.push('<label class="ds-field ds-field-wide"><span>质感强度（选了节点画风后生效）</span>' +
      '<div class="ds-opacity-row"><input type="range" min="0" max="100" step="1" data-prop="styleStrengthPct" value="' +
      Math.round(ownStrength * 100) + '"><span class="ds-opacity-val ds-style-strength-val">' +
      Math.round(ownStrength * 100) + '%</span></div></label>');
    html.push('</div>');
    html.push('<div class="ds-prop-title">操作</div>');
    html.push('<div class="ds-prop-grid">' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-act="dup" title="Ctrl+D">复制</button>' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-act="del" title="Delete">删除</button>' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-act="front">置顶</button>' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-act="back">置底</button>' +
      '</div>');
    D.props.innerHTML = html.join('');

    qa('[data-prop]', D.props).forEach(function (el) {
      var prop = el.getAttribute('data-prop');
      if (el.tagName === 'INPUT' && el.type === 'number' || el.tagName === 'SELECT' || el.type === 'color' || el.type === 'text' || el.tagName === 'TEXTAREA') {
        el.addEventListener('focus', function () { S.editSnap = JSON.stringify(S.doc); });
      }
      var evName = (el.type === 'color' || el.tagName === 'SELECT') ? 'change' : 'input';
      el.addEventListener(evName, function () {
        applyProp(n, prop, el.value, el);
      });
      if (evName !== 'change') {
        el.addEventListener('change', function () {
          applyProp(n, prop, el.value, el, true);
        });
      }
    });
    qa('[data-clear]', D.props).forEach(function (b) {
      b.addEventListener('click', function () {
        pushUndo();
        n[b.getAttribute('data-clear')] = '';
        markDirty(); renderAll();
      });
    });
    qa('[data-align-text]', D.props).forEach(function (b) {
      b.addEventListener('click', function () {
        pushUndo();
        n.align = b.getAttribute('data-align-text');
        markDirty(); renderAll();
      });
    });
    qa('[data-act]', D.props).forEach(function (b) {
      b.addEventListener('click', function () {
        var a = b.getAttribute('data-act');
        if (a === 'dup') duplicateSel();
        else if (a === 'del') deleteSel();
        else if (a === 'front') reorderSel(1);
        else if (a === 'back') reorderSel(-1);
      });
    });
  }

  function applyProp(n, prop, val, el, isCommit) {
    var snapshot = S.editSnap;
    function begin() {
      if (isCommit && snapshot) {
        S.undo.push(snapshot);
        if (S.undo.length > UNDO_MAX) S.undo.shift();
        S.redo.length = 0;
        S.editSnap = JSON.stringify(S.doc);
      }
    }
    if (prop === 'name') { n.name = String(val || '').slice(0, 80); }
    else if (prop === 'x') n.x = num(val, n.x);
    else if (prop === 'y') n.y = num(val, n.y);
    else if (prop === 'w') n.w = Math.max(0, num(val, n.w));
    else if (prop === 'h') n.h = Math.max(0, num(val, n.h));
    else if (prop === 'opacityPct') {
      n.opacity = clamp(num(val, 100) / 100, 0, 1);
      var ov = q('.ds-opacity-val', D.props);
      if (ov) ov.textContent = Math.round(clamp(num(val, 100), 0, 100)) + '%';
    }
    else if (prop === 'strokeWidth') n.strokeWidth = Math.max(0, num(val, 0));
    else if (prop === 'lineStyle') { n.lineStyle = String(val || 'solid'); n.rough = null; }
    else if (prop === 'rough') n.rough = Math.max(0, num(val, 0));
    else if (prop === 'dash') n.dash = String(val || '');
    else if (prop === 'linecap') n.linecap = String(val || 'round');
    else if (prop === 'radius') n.radius = Math.max(0, num(val, 0));
    else if (prop === 'fontSize') n.fontSize = Math.max(1, num(val, 14));
    else if (prop === 'fill' || prop === 'stroke' || prop === 'color') n[prop] = String(val || '');
    else if (prop === 'text') n.text = String(val == null ? '' : val);
    else if (prop === 'fontWeight') n.fontWeight = String(val || 'normal');
    else if (prop === 'style') {
      // 节点画风覆盖：'' = 跟随画布；'plain' = 该节点不要质感；其余 = dsfx-<style>-<nodeid>
      n.style = STYLE_IDS.indexOf(String(val)) >= 0 ? String(val) : '';
      if (!n.style) n.styleStrength = '';
      else if (n.styleStrength == null || n.styleStrength === '') n.styleStrength = docStyleStrength(cur());
    }
    else if (prop === 'styleStrengthPct') {
      n.styleStrength = clamp(num(val, 60) / 100, 0, 1);
      var sv = q('.ds-style-strength-val', D.props);
      if (sv) sv.textContent = Math.round(clamp(num(val, 60), 0, 100)) + '%';
    }
    else return;
    begin();
    markDirty();
    renderNodes();
    renderSelBoxes();
    if (prop === 'name') renderLayers();
    if (prop === 'style' || prop === 'styleStrengthPct') refreshStyleUI();
  }

  function renderStatus() {
    var d = cur();
    var sb = q('.ds-snap-btn', D.root);
    if (sb) sb.classList.toggle('ds-btn-on', !!S.snap);
    var st = 'v' + (d.version || 1) + ' · ' + (d.nodes || []).length + ' 节点';
    if (S.dirty) st += ' · 未保存';
    if (!S.online) st += ' · 本地';
    if (D.status) {
      D.status.textContent = st;
      D.status.classList.toggle('ds-status-dirty', !!S.dirty);
    }
    if (D.footInfo) {
      D.footInfo.textContent = (S.sel.length ? ('已选 ' + S.sel.length + ' 个 · ') : '') +
        Math.round(S.zoom * 100) + '% · 画板 ' + Math.round(d.width) + '×' + Math.round(d.height);
    }
  }

  function renderTools() {
    D.tools.forEach(function (b) {
      b.classList.toggle('ds-tool-on', b.getAttribute('data-tool') === S.tool);
    });
  }

  function renderAll() {
    renderArtboard();
    renderNodes();
    renderSelBoxes();
    renderLayers();
    renderProps();
    renderStatus();
    renderTools();
    refreshStyleUI();
  }

  /* ========================================================== 撤销 / 重做 30 步 */
  function pushUndo(snapshot) {
    var snap = snapshot || JSON.stringify(S.doc);
    S.undo.push(snap);
    if (S.undo.length > UNDO_MAX) S.undo.shift();
    S.redo.length = 0;
  }
  function undo() {
    if (!S.undo.length) { toast('没有可撤销的操作了', 'warn'); return; }
    S.redo.push(JSON.stringify(S.doc));
    try { S.doc = JSON.parse(S.undo.pop()); } catch (e) { toast('撤销失败', 'warn'); return; }
    S.sel = S.sel.filter(function (id) { return !!nodeById(id); });
    markDirty();
    renderAll();
    toast('已撤销（可撤销 ' + S.undo.length + ' 步）');
  }
  function redo() {
    if (!S.redo.length) { toast('没有可重做的操作', 'warn'); return; }
    S.undo.push(JSON.stringify(S.doc));
    try { S.doc = JSON.parse(S.redo.pop()); } catch (e) { toast('重做失败', 'warn'); return; }
    S.sel = S.sel.filter(function (id) { return !!nodeById(id); });
    markDirty();
    renderAll();
    toast('已重做');
  }
  function markDirty() { S.dirty = true; renderStatus(); }

  /* ============================================================ 选择 / 编辑 */
  function setSel(ids) { S.sel = ids.slice(); renderSelBoxes(); renderLayers(); renderProps(); renderStatus(); }
  function toggleSel(id) {
    var i = S.sel.indexOf(id);
    if (i >= 0) S.sel.splice(i, 1); else S.sel.push(id);
    renderSelBoxes(); renderLayers(); renderProps(); renderStatus();
  }
  function clearSel() { setSel([]); }

  function deleteSel() {
    if (!S.sel.length) { toast('先选中要删除的对象', 'warn'); return; }
    pushUndo();
    var ids = S.sel.slice();
    S.doc.nodes = (S.doc.nodes || []).filter(function (n) { return S.sel.indexOf(n.id) < 0; });
    S.sel = [];
    patchSync([{ op: 'delete', ids: ids }], '已删除');
  }

  function duplicateSel() {
    if (!S.sel.length) { toast('先选中要复制的对象', 'warn'); return; }
    pushUndo();
    var copies = [];
    selNodes().forEach(function (n) {
      var c = clone(n);
      c.id = uid('n'); c.name = (n.name || n.type) + ' 副本';
      c.x = n.x + 12; c.y = n.y + 12;
      copies.push(c);
      S.doc.nodes.push(c);
    });
    S.sel = copies.map(function (c) { return c.id; });
    markDirty(); renderAll(); toast('已复制 ' + copies.length + ' 个对象');
  }

  function reorderSel(dir) {
    if (S.sel.length !== 1) return;
    var id = S.sel[0], ns = S.doc.nodes || [];
    var i = ns.findIndex(function (n) { return n.id === id; });
    if (i < 0) return;
    pushUndo();
    var n = ns.splice(i, 1)[0];
    if (dir > 0) ns.push(n); else ns.unshift(n);
    S.doc.nodes = ns;
    markDirty(); renderAll(); toast(dir > 0 ? '已置顶' : '已置底');
  }

  function alignSel(mode) {
    var nodes = selNodes();
    if (nodes.length < 2) { toast('至少选中 2 个对象才能对齐', 'warn'); return; }
    pushUndo();
    var b = selBoxRect(nodes);
    nodes.forEach(function (n) {
      if (mode === 'left') n.x = b.x;
      else if (mode === 'right') n.x = b.x + b.w - n.w;
      else if (mode === 'hcen') n.x = b.x + (b.w - n.w) / 2;
      else if (mode === 'top') n.y = b.y;
      else if (mode === 'bottom') n.y = b.y + b.h - n.h;
      else if (mode === 'vcen') n.y = b.y + (b.h - n.h) / 2;
    });
    markDirty(); renderAll(); toast('已对齐');
  }

  function nudge(dx, dy) {
    if (!S.sel.length) return;
    pushUndo();
    selNodes().forEach(function (n) { n.x += dx; n.y += dy; });
    markDirty(); renderNodes(); renderSelBoxes(); renderProps(); renderStatus();
  }

  function setTool(t) {
    S.tool = t;
    renderTools();
    if (D.stage) {
      D.stage.style.cursor = t === 'select' ? '' : 'crosshair';
      D.stage.classList.toggle('ds-stage-draw', t !== 'select');
    }
  }

  /* ================================================================ 坐标换算 */
  function docPt(e) {
    var r = D.stage.getBoundingClientRect();
    return { x: (e.clientX - r.left - S.panX) / S.zoom, y: (e.clientY - r.top - S.panY) / S.zoom };
  }
  function stagePt(x, y) {
    return { x: S.panX + x * S.zoom, y: S.panY + y * S.zoom };
  }

  /* ============================================================== 吸附参考线 */
  var guideEls = [];
  function clearGuides() {
    guideEls.forEach(function (g) { if (g.parentNode) g.parentNode.removeChild(g); });
    guideEls = [];
  }
  function drawGuide(axis, pos) {
    var g = h('div', 'ds-guide ' + (axis === 'x' ? 'ds-guide-v' : 'ds-guide-h'));
    if (axis === 'x') g.style.left = rnd(S.panX + pos * S.zoom) + 'px';
    else g.style.top = rnd(S.panY + pos * S.zoom) + 'px';
    var tag = h('span', 'ds-guide-tag', Math.round(pos) + '');
    if (axis === 'x') { tag.style.left = '4px'; tag.style.top = '2px'; }
    else { tag.style.left = '2px'; tag.style.top = '-16px'; }
    g.appendChild(tag);
    D.stage.appendChild(g);
    guideEls.push(g);
  }

  // 把 (x,y,w,h) 的包围盒吸附到画板与其他节点；返回吸附后的 x/y
  function snapBox(x, y, w, h, ignoreIds) {
    if (!S.snap) { clearGuides(); return { x: x, y: y }; }
    var d = cur();
    var T = 7 / S.zoom;
    var xs = [0, d.width / 2, d.width];
    var ys = [0, d.height / 2, d.height];
    (d.nodes || []).forEach(function (n) {
      if (ignoreIds.indexOf(n.id) >= 0 || n.hidden) return;
      xs.push(n.x, n.x + n.w / 2, n.x + n.w);
      ys.push(n.y, n.y + n.h / 2, n.y + n.h);
    });
    var bx = [x, x + w / 2, x + w];
    var by = [y, y + h / 2, y + h];
    var bestX = null, bestY = null;
    bx.forEach(function (v) {
      xs.forEach(function (t) {
        var diff = t - v;
        if (Math.abs(diff) <= T && (bestX === null || Math.abs(diff) < Math.abs(bestX.diff))) {
          bestX = { diff: diff, pos: t };
        }
      });
    });
    by.forEach(function (v) {
      ys.forEach(function (t) {
        var diff = t - v;
        if (Math.abs(diff) <= T && (bestY === null || Math.abs(diff) < Math.abs(bestY.diff))) {
          bestY = { diff: diff, pos: t };
        }
      });
    });
    clearGuides();
    var nx = x, ny = y;
    if (bestX) { nx = x + bestX.diff; drawGuide('x', bestX.pos); }
    if (bestY) { ny = y + bestY.diff; drawGuide('y', bestY.pos); }
    return { x: nx, y: ny };
  }

  /* ================================================================== 拖拽 */
  function onStageDown(e) {
    if (e.target.closest && e.target.closest('.ds-style-bar')) return;   // 画风浮条：别当画布按下去
    if (S.space || e.button === 1) {
      S.drag = { kind: 'pan', sx: e.clientX, sy: e.clientY, px: S.panX, py: S.panY };
      applyWorld();
      e.preventDefault();
      return;
    }
    if (e.button !== 0) return;
    if (e.target.closest && e.target.closest('.ds-modal-mask')) return;

    var handle = e.target.closest ? e.target.closest('.ds-handle') : null;
    if (handle) {
      startResize(e, handle.getAttribute('data-dir'));
      e.preventDefault();
      return;
    }
    var nodeEl = e.target.closest ? e.target.closest('.ds-node') : null;
    if (nodeEl && S.tool === 'select') {
      var id = nodeEl.getAttribute('data-id');
      if (e.shiftKey) toggleSel(id);
      else if (S.sel.indexOf(id) < 0) setSel([id]);
      startMove(e);
      e.preventDefault();
      return;
    }
    if (S.tool === 'erase') { startErase(e); e.preventDefault(); return; }
    if (S.tool === 'erasebox') { startEraseBox(e); e.preventDefault(); return; }
    if (S.tool !== 'select' && !nodeEl) {
      startDraw(e);
      e.preventDefault();
      return;
    }
    // 空白处：框选
    startMarquee(e);
    e.preventDefault();
  }

  function startMove(e) {
    var nodes = selNodes();
    if (!nodes.length) return;
    S.drag = {
      kind: 'move', sx: e.clientX, sy: e.clientY,
      orig: nodes.map(function (n) { return { id: n.id, x: n.x, y: n.y, w: n.w, h: n.h }; }),
      ids: nodes.map(function (n) { return n.id; }),
      snap: JSON.stringify(S.doc), moved: false
    };
  }

  function startResize(e, dir) {
    var nodes = selNodes();
    if (nodes.length !== 1) return;
    var n = nodes[0];
    S.drag = {
      kind: 'resize', dir: dir, sx: e.clientX, sy: e.clientY,
      id: n.id, x: n.x, y: n.y, w: n.w, h: n.h,
      snap: JSON.stringify(S.doc), moved: false
    };
  }

  function startMarquee(e) {
    var p = docPt(e);
    S.marquee = { x0: p.x, y0: p.y, x1: p.x, y1: p.y, add: e.shiftKey };
    D.marquee.style.display = 'block';
  }

  function startDraw(e) {
    var p = docPt(e);
    S.drag = {
      kind: 'draw', tool: S.tool, sx: p.x, sy: p.y,
      snap: JSON.stringify(S.doc), moved: false
    };
    D.drawPrev.style.display = 'block';
  }

  function startErase(e) {
    var p = docPt(e);
    S.drag = { kind: 'erase', trail: [[p.x, p.y]], snap: JSON.stringify(S.doc), moved: false };
    D.drawPrev.style.display = 'block';
  }

  function startEraseBox(e) {
    var p = docPt(e);
    S.drag = { kind: 'erasebox', sx: p.x, sy: p.y, snap: JSON.stringify(S.doc), moved: false };
    D.drawPrev.style.display = 'block';
  }

  function eraseBoxUp(g, p) {
    var x0 = Math.min(g.sx, p.x), x1 = Math.max(g.sx, p.x);
    var y0 = Math.min(g.sy, p.y), y1 = Math.max(g.sy, p.y);
    if (x1 - x0 < 3 && y1 - y0 < 3) { toast('框太小了 — 拖一个框圈住要擦的笔触', 'warn'); return; }
    var hit = [];
    (cur().nodes || []).forEach(function (n) {
      if (n.hidden || n.type !== 'LINE') return;   // 只擦笔触，不碰底纸/图片
      var nx0 = Math.min(n.x, n.x + n.w), nx1 = Math.max(n.x, n.x + n.w);
      var ny0 = Math.min(n.y, n.y + n.h), ny1 = Math.max(n.y, n.y + n.h);
      if (nx1 >= x0 && nx0 <= x1 && ny1 >= y0 && ny0 <= y1) hit.push(n.id);
    });
    if (!hit.length) { toast('框里没有笔触（框选要擦掉的笔触）', 'warn'); return; }
    pushUndo(g.snap);
    S.doc.nodes = (S.doc.nodes || []).filter(function (n) { return hit.indexOf(n.id) < 0; });
    S.sel = S.sel.filter(function (id) { return hit.indexOf(id) < 0; });
    patchSync([{ op: 'erase', box: [x0, y0, x1, y1], pad: 0, types: ['LINE'] }],
      '已框擦 ' + hit.length + ' 个笔触（Ctrl+Z 可撤销）');
  }

  function eraseUp(g) {
    var R = 9, trail = g.trail || [], hit = [];
    (cur().nodes || []).forEach(function (n) {
      if (n.hidden) return;
      var nx0 = Math.min(n.x, n.x + n.w), nx1 = Math.max(n.x, n.x + n.w);
      var ny0 = Math.min(n.y, n.y + n.h), ny1 = Math.max(n.y, n.y + n.h);
      for (var i = 0; i < trail.length; i++) {
        var tp = trail[i];
        if (tp[0] + R >= nx0 && tp[0] - R <= nx1 && tp[1] + R >= ny0 && tp[1] - R <= ny1) { hit.push(n.id); break; }
      }
    });
    if (!hit.length) { toast('橡皮没碰到东西（拖过要擦的笔触）', 'warn'); return; }
    pushUndo(g.snap);
    S.doc.nodes = (S.doc.nodes || []).filter(function (n) { return hit.indexOf(n.id) < 0; });
    S.sel = S.sel.filter(function (id) { return hit.indexOf(id) < 0; });
    patchSync([{ op: 'delete', ids: hit }], '已擦除 ' + hit.length + ' 个笔触（Ctrl+Z 可撤销）');
  }

  function onMove(e) {
    if (S.marquee) {
      var p = docPt(e);
      S.marquee.x1 = p.x; S.marquee.y1 = p.y;
      var x = Math.min(S.marquee.x0, p.x), y = Math.min(S.marquee.y0, p.y);
      var w = Math.abs(p.x - S.marquee.x0), h = Math.abs(p.y - S.marquee.y0);
      var sp = stagePt(x, y);
      D.marquee.style.left = rnd(sp.x) + 'px';
      D.marquee.style.top = rnd(sp.y) + 'px';
      D.marquee.style.width = rnd(w * S.zoom) + 'px';
      D.marquee.style.height = rnd(h * S.zoom) + 'px';
      return;
    }
    if (!S.drag) return;
    var g = S.drag;
    if (g.kind === 'pan') {
      S.panX = g.px + (e.clientX - g.sx);
      S.panY = g.py + (e.clientY - g.sy);
      applyWorld();
      renderArtboard();
      renderSelBoxes();
      return;
    }
    if (g.kind === 'erase') {
      var pe = docPt(e);
      g.trail.push([pe.x, pe.y]);
      var sp2 = stagePt(pe.x - 9, pe.y - 9);
      D.drawPrev.style.left = rnd(sp2.x) + 'px';
      D.drawPrev.style.top = rnd(sp2.y) + 'px';
      D.drawPrev.style.width = rnd(18 * S.zoom) + 'px';
      D.drawPrev.style.height = rnd(18 * S.zoom) + 'px';
      g.moved = true;
      return;
    }
    var dx = (e.clientX - g.sx) / S.zoom;
    var dy = (e.clientY - g.sy) / S.zoom;
    if (Math.abs(dx) + Math.abs(dy) > 0.5) g.moved = true;

    if (g.kind === 'move') {
      var box = null;
      g.orig.forEach(function (o) {
        var nx = o.x + dx, ny = o.y + dy;
        var b = { x: nx, y: ny, w: o.w, h: o.h };
        if (!box) box = b;
        else {
          var x0 = Math.min(box.x, b.x), y0 = Math.min(box.y, b.y);
          var x1 = Math.max(box.x + box.w, b.x + b.w), y1 = Math.max(box.y + box.h, b.y + b.h);
          box = { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
        }
      });
      var snapped = snapBox(box.x, box.y, box.w, box.h, g.ids);
      var ddx = snapped.x - box.x, ddy = snapped.y - box.y;
      g.orig.forEach(function (o) {
        var n = nodeById(o.id);
        if (!n) return;
        n.x = rnd(o.x + dx + ddx);
        n.y = rnd(o.y + dy + ddy);
      });
      renderNodes(); renderSelBoxes(); renderProps();
      return;
    }

    if (g.kind === 'resize') {
      var n2 = nodeById(g.id);
      if (!n2) return;
      var rx = g.x, ry = g.y, rw = g.w, rh = g.h;
      var dir = g.dir;
      if (dir.indexOf('e') >= 0) rw = Math.max(1, g.w + dx);
      if (dir.indexOf('s') >= 0) rh = Math.max(1, g.h + dy);
      if (dir.indexOf('w') >= 0) { rw = Math.max(1, g.w - dx); rx = g.x + g.w - rw; }
      if (dir.indexOf('n') >= 0) { rh = Math.max(1, g.h - dy); ry = g.y + g.h - rh; }
      var sp2 = snapBox(rx, ry, rw, rh, [g.id]);
      var sdx = sp2.x - rx, sdy = sp2.y - ry;
      if (dir.indexOf('w') >= 0) { rw -= sdx; } else { rw += sdx; }
      if (dir.indexOf('n') >= 0) { rh -= sdy; } else { rh += sdy; }
      n2.x = rnd(rx + (dir.indexOf('e') >= 0 ? 0 : sdx));
      n2.y = rnd(ry + (dir.indexOf('s') >= 0 ? 0 : sdy));
      n2.w = Math.max(1, rnd(rw));
      n2.h = Math.max(1, rnd(rh));
      if (n2.type === 'LINE') {
        n2.points = [[n2.x, n2.y], [n2.x + n2.w, n2.y + n2.h]];
      }
      renderNodes(); renderSelBoxes(); renderProps();
      return;
    }

    if (g.kind === 'erasebox') {
      var q3 = docPt(e);
      var sp4 = stagePt(Math.min(g.sx, q3.x), Math.min(g.sy, q3.y));
      D.drawPrev.style.left = rnd(sp4.x) + 'px';
      D.drawPrev.style.top = rnd(sp4.y) + 'px';
      D.drawPrev.style.width = rnd(Math.abs(q3.x - g.sx) * S.zoom) + 'px';
      D.drawPrev.style.height = rnd(Math.abs(q3.y - g.sy) * S.zoom) + 'px';
      return;
    }

    if (g.kind === 'draw') {
      var q2 = docPt(e);
      var x = Math.min(g.sx, q2.x), y = Math.min(g.sy, q2.y);
      var w2 = Math.abs(q2.x - g.sx), h2 = Math.abs(q2.y - g.sy);
      if (g.tool === 'line') { w2 = q2.x - g.sx; h2 = q2.y - g.sy; }
      var sp3 = stagePt(Math.min(x, x + w2), Math.min(y, y + h2));
      D.drawPrev.style.left = rnd(sp3.x) + 'px';
      D.drawPrev.style.top = rnd(sp3.y) + 'px';
      D.drawPrev.style.width = rnd(Math.abs(w2) * S.zoom) + 'px';
      D.drawPrev.style.height = rnd(Math.abs(h2) * S.zoom) + 'px';
      g.cx = x; g.cy = y; g.cw = w2; g.ch = h2;
      return;
    }
  }

  function onUp(e) {
    if (S.marquee) {
      var m = S.marquee;
      S.marquee = null;
      D.marquee.style.display = 'none';
      var x0 = Math.min(m.x0, m.x1), x1 = Math.max(m.x0, m.x1);
      var y0 = Math.min(m.y0, m.y1), y1 = Math.max(m.y0, m.y1);
      var hit = [];
      if (x1 - x0 > 2 || y1 - y0 > 2) {
        (cur().nodes || []).forEach(function (n) {
          if (n.hidden) return;
          var nx0 = Math.min(n.x, n.x + n.w), nx1 = Math.max(n.x, n.x + n.w);
          var ny0 = Math.min(n.y, n.y + n.h), ny1 = Math.max(n.y, n.y + n.h);
          if (nx1 >= x0 && nx0 <= x1 && ny1 >= y0 && ny0 <= y1) hit.push(n.id);
        });
      }
      if (m.add) hit = S.sel.concat(hit.filter(function (i) { return S.sel.indexOf(i) < 0; }));
      setSel(hit);
      return;
    }
    if (!S.drag) return;
    var g = S.drag;
    S.drag = null;
    g.cx = g.cy = g.cw = g.ch = null;   // 清掉拖动中间态，别留在 drag 对象里
    if (g.kind === 'pan') { applyWorld(); return; }
    if (g.kind === 'erase') { eraseUp(g); return; }
    if (g.kind === 'erasebox') { eraseBoxUp(g, docPt(e)); return; }
    clearGuides();
    D.drawPrev.style.display = 'none';
    if (g.kind === 'draw') {
      var p = docPt(e);
      var x = Math.min(g.sx, p.x), y = Math.min(g.sy, p.y);
      var w = Math.abs(p.x - g.sx), h = Math.abs(p.y - g.sy);
      if (g.tool === 'line') { x = Math.min(g.sx, p.x); y = Math.min(g.sy, p.y); w = Math.abs(p.x - g.sx); h = Math.abs(p.y - g.sy); }
      if (g.tool === 'text' || (w < 6 && h < 6)) { w = Math.max(w, 160); h = Math.max(h, 40); }
      var n = makeNode(g.tool, x, y, w, h);
      if (n) {
        pushUndo(g.snap);
        S.doc.nodes.push(n);
        S.sel = [n.id];
        setTool('select');
        markDirty(); renderAll();
        if (n.type === 'TEXT') beginTextEdit(n);
      }
      return;
    }
    if (g.moved) {
      pushUndo(g.snap);
      markDirty();
      renderAll();
    } else {
      renderSelBoxes();
    }
  }

  function makeNode(tool, x, y, w, h) {
    var base = {
      id: uid('n'), type: 'RECT', name: '矩形', x: rnd(x), y: rnd(y), w: Math.max(1, rnd(w)), h: Math.max(1, rnd(h)),
      fill: '#EAF3EE', stroke: '#2E7D5B', strokeWidth: 1.5, radius: 8, opacity: 1,
      text: '', fontSize: 16, fontWeight: 'normal', color: '#1f2a24', align: 'left', points: [], children: []
    };
    if (tool === 'rect') { base.type = 'RECT'; base.name = '矩形'; }
    else if (tool === 'ellipse') { base.type = 'ELLIPSE'; base.name = '椭圆'; base.fill = '#2E7D5B'; base.radius = 0; base.stroke = ''; base.strokeWidth = 0; }
    else if (tool === 'text') { base.type = 'TEXT'; base.name = '文本'; base.text = '双击编辑文字'; base.fill = 'transparent'; base.stroke = ''; base.strokeWidth = 0; base.radius = 0; base.fontSize = 18; }
    else if (tool === 'polygon') { base.type = 'POLYGON'; base.name = '多边形'; base.fill = '#EAF3EE'; base.stroke = '#2E7D5B'; base.strokeWidth = 1.5; base.radius = 0; base.points = polyPoints(base); }
    else if (tool === 'line') { base.type = 'LINE'; base.name = '线条'; base.fill = 'transparent'; base.stroke = '#2E7D5B'; base.strokeWidth = 2; base.radius = 0; base.points = [[base.x, base.y], [base.x + base.w, base.y + base.h]]; }
    else if (tool === 'frame') { base.type = 'FRAME'; base.name = '画框'; base.fill = '#ffffff'; base.stroke = '#2E7D5B'; base.strokeWidth = 1; base.radius = 10; }
    else return null;
    return base;
  }

  /* ============================================================ 双击改文字 */
  function beginTextEdit(n) {
    if (!n || n.type !== 'TEXT') return;
    S.editing = n.id;
    S.editSnap = JSON.stringify(S.doc);
    var ta = h('textarea', 'ds-textarea');
    ta.value = n.text || '';
    var sp = stagePt(n.x, n.y);
    ta.style.position = 'absolute';
    ta.style.left = rnd(sp.x) + 'px';
    ta.style.top = rnd(sp.y) + 'px';
    ta.style.width = Math.max(120, rnd(n.w * S.zoom)) + 'px';
    ta.style.height = Math.max(40, rnd(n.h * S.zoom)) + 'px';
    ta.style.zIndex = '130';
    ta.style.fontSize = Math.max(11, rnd((n.fontSize || 16) * S.zoom)) + 'px';
    D.stage.appendChild(ta);
    ta.focus();
    ta.select();
    ta.addEventListener('keydown', function (ev) {
      ev.stopPropagation();
      if (ev.key === 'Escape') { ev.preventDefault(); ta.blur(); }
      if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); ta.blur(); }
    });
    ta.addEventListener('blur', function () {
      var changed = (ta.value !== (n.text || ''));
      if (changed) { pushUndo(S.editSnap); n.text = ta.value; markDirty(); }
      if (ta.parentNode) ta.parentNode.removeChild(ta);
      S.editing = null;
      renderAll();
    });
  }

  function onDblClick(e) {
    var nodeEl = e.target.closest ? e.target.closest('.ds-node') : null;
    if (!nodeEl) return;
    var n = nodeById(nodeEl.getAttribute('data-id'));
    if (n && n.type === 'TEXT') { setSel([n.id]); beginTextEdit(n); }
  }

  /* ================================================================ 缩放平移 */
  function onWheel(e) {
    if (e.target.closest && e.target.closest('.ds-style-bar')) return;   // 画风浮条上滚轮不缩放画布
    e.preventDefault();
    var r = D.stage.getBoundingClientRect();
    var mx = e.clientX - r.left, my = e.clientY - r.top;
    var oldZoom = S.zoom;
    var factor = Math.pow(1.0015, -e.deltaY);
    var newZoom = clamp(oldZoom * factor, MIN_ZOOM, MAX_ZOOM);
    if (newZoom === oldZoom) return;
    // 以鼠标位置为锚点缩放
    S.panX = mx - (mx - S.panX) * (newZoom / oldZoom);
    S.panY = my - (my - S.panY) * (newZoom / oldZoom);
    S.zoom = newZoom;
    applyWorld(); renderArtboard(); renderSelBoxes(); renderStatus();
  }

  function zoomBy(f) {
    var r = D.stage.getBoundingClientRect();
    var mx = r.width / 2, my = r.height / 2;
    var oldZoom = S.zoom;
    var newZoom = clamp(oldZoom * f, MIN_ZOOM, MAX_ZOOM);
    S.panX = mx - (mx - S.panX) * (newZoom / oldZoom);
    S.panY = my - (my - S.panY) * (newZoom / oldZoom);
    S.zoom = newZoom;
    applyWorld(); renderArtboard(); renderSelBoxes(); renderStatus();
  }

  function zoomFit() {
    var d = cur();
    var w = D.stage.clientWidth, hh = D.stage.clientHeight;
    if (!w || !hh) return;
    var z = Math.min((w - 80) / d.width, (hh - 100) / d.height);
    S.zoom = clamp(z, MIN_ZOOM, MAX_ZOOM);
    S.panX = Math.max(20, (w - d.width * S.zoom) / 2);
    S.panY = Math.max(30, (hh - d.height * S.zoom) / 2);
    applyWorld(); renderArtboard(); renderSelBoxes(); renderStatus();
  }

  /* ================================================================ 接口层 */
  function jfetch(path, opt) {
    opt = opt || {};
    var cfg = { method: opt.method || 'GET', headers: { 'Content-Type': 'application/json' } };
    if (opt.body !== undefined) cfg.body = JSON.stringify(opt.body);
    return fetch(API + path, cfg).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (j) {
      S.online = true;
      if (j && j.ok === false) throw new Error(j.error || '接口返回失败');
      return j;
    });
  }

  /* ---------- 离线兜底（localStorage） ---------- */
  function lsRead() {
    try { return JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; }
    catch (e) { return {}; }
  }
  function lsWrite(obj) {
    try { localStorage.setItem(LS_KEY, JSON.stringify(obj)); return true; }
    catch (e) { return false; }
  }
  function lsDocs() {
    var o = lsRead(), out = [];
    Object.keys(o).forEach(function (k) {
      var d = o[k] || {};
      out.push({ id: d.id || k, name: d.name || '未命名设计', width: d.width, height: d.height,
        nodes: (d.nodes || []).length, version: d.version || 1, created: d.created || '', updated: d.updated || '' });
    });
    out.sort(function (a, b) { return String(b.updated).localeCompare(String(a.updated)); });
    return out;
  }
  function lsGet(id) { var o = lsRead(); return o[id] ? clone(o[id]) : null; }
  function lsPut(doc) {
    var o = lsRead();
    if (!doc.id) doc.id = uid('ds');
    doc.updated = stamp();
    o[doc.id] = clone(doc);
    lsWrite(o);
    return clone(doc);
  }
  function lsDel(id) { var o = lsRead(); delete o[id]; lsWrite(o); }
  function lsHist(id) { return lsGet(id) ? [{ version: 1, created: '', label: '本地暂存（离线无历史）' }] : []; }

  /* ---------- 文档接口 ---------- */
  function apiListDocs() {
    return jfetch('/docs').then(function (j) { return j.docs || []; })
      .catch(function () { S.online = false; return lsDocs(); });
  }
  function apiGetDoc(id) {
    return jfetch('/docs/' + encodeURIComponent(id)).then(function (j) { return j.doc || null; })
      .catch(function () { S.online = false; return lsGet(id); });
  }
  function apiCreateDoc(doc) {
    return jfetch('/docs', { method: 'POST', body: { name: doc.name, width: doc.width, height: doc.height,
      background: doc.background, nodes: doc.nodes } })
      .then(function (j) { return j.doc; })
      .catch(function () { S.online = false; return lsPut(doc); });
  }
  function apiSaveDoc(doc) {
    return jfetch('/docs/' + encodeURIComponent(doc.id), { method: 'PUT', body: doc })
      .then(function (j) { return j.doc || doc; })
      .catch(function () { S.online = false; return lsPut(doc); });
  }
  function apiPatch(id, ops) {
    return jfetch('/docs/' + encodeURIComponent(id) + '/patch', { method: 'POST', body: { ops: ops } });
  }
  // 局部修补统一出口：本地已改完 → 走 /patch 落服务端（记版本 + 广播），失败退回「本地已改，保存后生效」
  function patchSync(ops, msg) {
    var d = cur();
    if (!d || !d.id || !S.online) { markDirty(); renderAll(); toast(msg); return; }
    var pre = S.dirty ? apiSaveDoc(S.doc) : Promise.resolve();
    pre.then(function () { return apiPatch(d.id, ops); })
      .then(function (j) {
        if (j && j.doc) {
          var keep = S.sel.slice();
          S.doc = j.doc;
          S.sel = keep.filter(function (id) { return !!nodeById(id); });
        }
        S.dirty = false;
        renderAll();
        toast(msg + ' · v' + (S.doc.version || 1));
      })
      .catch(function () {
        markDirty(); renderAll();
        toast(msg + '（已改在本地，点保存后生效）', 'warn');
      });
  }
  function apiDeleteDoc(id) {
    return jfetch('/docs/' + encodeURIComponent(id), { method: 'DELETE' })
      .then(function () { return true; })
      .catch(function () { S.online = false; lsDel(id); return true; });
  }
  function apiHistory(id) {
    return jfetch('/docs/' + encodeURIComponent(id) + '/history').then(function (j) { return j.history || []; })
      .catch(function () { S.online = false; return lsHist(id); });
  }
  function apiRollback(id, ver) {
    return jfetch('/docs/' + encodeURIComponent(id) + '/rollback', { method: 'POST', body: { version: ver } })
      .then(function (j) { return j.doc || null; })
      .catch(function () { return null; });
  }
  function apiAiGenerate(prompt, w, h) {
    return jfetch('/ai/generate', { method: 'POST', body: { prompt: prompt, width: w, height: h } })
      .then(function (j) { return j; })
      .catch(function () { S.online = false; return localGenerate(prompt, w, h); });
  }
  function apiPalette(prompt) {
    return jfetch('/ai/palette', { method: 'POST', body: { prompt: prompt } })
      .then(function (j) { return j; })
      .catch(function () { S.online = false; return localPalette(prompt); });
  }
  function apiAutoLayout(nodes, mode) {
    return jfetch('/ai/auto-layout', { method: 'POST', body: { nodes: nodes, mode: mode || 'column' } })
      .then(function (j) { return j.nodes || nodes; })
      .catch(function () { S.online = false; return localAutoLayout(nodes, mode); });
  }
  function apiTemplates() {
    return jfetch('/templates').then(function (j) { return j.templates || []; })
      .catch(function () { S.online = false; return localTemplates(); });
  }
  function apiSvgText(doc) {
    if (!doc.id) return Promise.resolve(localSvg(doc));
    return fetch(API + '/docs/' + encodeURIComponent(doc.id) + '/export/svg').then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.text();
    }).catch(function () { return localSvg(doc); });
  }
  function apiCode(doc) {
    if (!doc.id) return Promise.resolve(localCode(doc));
    return jfetch('/docs/' + encodeURIComponent(doc.id) + '/export/code')
      .then(function (j) { return { html: j.html, css: j.css }; })
      .catch(function () { return localCode(doc); });
  }

  /* ======================================================= 离线兜底：工具函数 */
  var PALETTES = [
    { name: '翠竹晨雾', colors: ['#2E7D5B', '#EAF3EE', '#F7FAF8', '#1F2A24', '#8FBFA6'] },
    { name: '浅盐海岸', colors: ['#3C6E8F', '#EAF1F6', '#F8FBFC', '#1F2A2E', '#9BB8CC'] },
    { name: '暖沙米白', colors: ['#8C6A3F', '#F5EFE5', '#FBF8F2', '#2B2620', '#D5C3A5'] },
    { name: '灰紫薄暮', colors: ['#6B5B8E', '#EFECF6', '#FAF9FC', '#221F2B', '#B3A8CC'] },
    { name: '松烟墨绿', colors: ['#25443B', '#E6EFEA', '#F6FAF8', '#16211D', '#7FA695'] },
    { name: '雾石青灰', colors: ['#47606B', '#E9EFF1', '#F7FAFB', '#1B2429', '#9FB3BC'] }
  ];
  function seedOf(s) {
    var n = 0, str = String(s || '');
    for (var i = 0; i < str.length; i++) n = (n * 31 + str.charCodeAt(i)) % 2147483647;
    return Math.abs(n);
  }
  function localPalette(prompt) {
    var p = PALETTES[seedOf(prompt) % PALETTES.length];
    return { ok: true, name: p.name, colors: p.colors.slice(), palette: p.colors.slice() };
  }

  function normalizeNode(n, i) {
    n = n || {};
    return {
      id: n.id || uid('n'), type: String(n.type || 'RECT').toUpperCase(), name: n.name || ('节点 ' + (i + 1)),
      x: num(n.x), y: num(n.y), w: Math.max(0, num(n.w, 120)), h: Math.max(0, num(n.h, 48)),
      fill: n.fill || 'transparent', stroke: n.stroke || '', strokeWidth: num(n.strokeWidth, 0), radius: num(n.radius, 0),
      opacity: n.opacity == null ? 1 : num(n.opacity, 1), text: n.text || '', fontSize: num(n.fontSize, 14),
      fontWeight: n.fontWeight || 'normal', color: n.color || '#1f2a24', align: n.align || 'left',
      points: Array.isArray(n.points) ? n.points : [], children: Array.isArray(n.children) ? n.children : [],
      hidden: !!n.hidden
    };
  }

  function localGenerate(prompt, W, H) {
    var pal = localPalette(prompt).colors;
    var accent = pal[0], soft = pal[1], paper = pal[2], ink = pal[3], mid = pal[4];
    var m = Math.round(W * 0.08);
    var title = String(prompt || '设计稿').slice(0, 10);
    var nodes = [
      { type: 'RECT', name: '画布底', x: 0, y: 0, w: W, h: H, fill: paper, radius: 0 },
      { type: 'RECT', name: '色带', x: 0, y: 0, w: W, h: Math.round(H * 0.1), fill: accent, radius: 0 },
      { type: 'TEXT', name: '栏目名', x: m, y: Math.round(H * 0.028), w: W - 2 * m, h: Math.round(H * 0.055),
        text: 'DESIGN · ' + localPalette(prompt).name, fontSize: Math.max(12, Math.round(H * 0.026)), color: paper },
      { type: 'TEXT', name: '主标题', x: m, y: Math.round(H * 0.2), w: W - 2 * m, h: Math.round(H * 0.14),
        text: title, fontSize: Math.max(24, Math.round(H * 0.085)), fontWeight: '700', color: ink },
      { type: 'TEXT', name: '副标题', x: m, y: Math.round(H * 0.35), w: W - 2 * m, h: Math.round(H * 0.08),
        text: '以 ' + localPalette(prompt).name + ' 为主色的清爽版式', fontSize: Math.max(12, Math.round(H * 0.03)), color: mid },
      { type: 'RECT', name: '主卡片', x: m, y: Math.round(H * 0.47), w: Math.round(W * 0.56), h: Math.round(H * 0.32),
        fill: soft, stroke: accent, strokeWidth: 1.5, radius: 12 },
      { type: 'ELLIPSE', name: '装饰圆', x: Math.round(W * 0.7), y: Math.round(H * 0.49), w: Math.round(W * 0.2),
        h: Math.round(W * 0.2), fill: accent, opacity: 0.85 },
      { type: 'RECT', name: '按钮底', x: m, y: Math.round(H * 0.83), w: Math.round(W * 0.34), h: Math.round(H * 0.085),
        fill: accent, radius: 8 },
      { type: 'TEXT', name: '按钮字', x: m, y: Math.round(H * 0.845), w: Math.round(W * 0.34), h: Math.round(H * 0.05),
        text: '立即了解 →', fontSize: Math.max(13, Math.round(H * 0.032)), color: paper, align: 'center' }
    ];
    return { ok: true, nodes: nodes.map(normalizeNode), title: title, source: 'local-fallback' };
  }

  function localAutoLayout(nodes, mode) {
    var arr = (nodes || []).map(normalizeNode), gap = 16, pad = 24, y = pad;
    arr.forEach(function (n) {
      if (mode === 'grid') {
        var cols = 3, cw = 240, ch = 120, i = arr.indexOf(n);
        n.x = pad + (i % cols) * (cw + gap);
        n.y = pad + Math.floor(i / cols) * (ch + gap);
      } else {
        n.x = pad; n.y = y; y += n.h + gap;
      }
    });
    return arr;
  }

  var LOCAL_TPLS = [
    { id: 'tpl_poster_event', name: '活动海报', category: '海报', width: 600, height: 800, desc: '竖向海报：标题 + 时间地点 + 按钮', prompt: '咖啡店开业海报' },
    { id: 'tpl_cover_wechat', name: '公众号头图', category: '封面', width: 900, height: 383, desc: '横向封面：大标题 + 副标题', prompt: '公众号头图 清爽' },
    { id: 'tpl_card_pricing', name: '价格卡片', category: '卡片', width: 420, height: 560, desc: '单栏卡片：标题、三条卖点、底部按钮', prompt: '会员价格卡片' },
    { id: 'tpl_slide_title', name: '幻灯片封面', category: '演示', width: 960, height: 540, desc: '16:9 封面：主标题 + 副标题', prompt: '季度复盘 幻灯片封面' },
    { id: 'tpl_resume_head', name: '简历抬头', category: '文档', width: 800, height: 260, desc: '姓名 + 职位 + 联系方式', prompt: '产品经理 简历抬头' },
    { id: 'tpl_promo_banner', name: '促销 Banner', category: '横幅', width: 1000, height: 300, desc: '横幅：主标题 + 行动按钮', prompt: '限时促销 Banner' }
  ];
  function localTemplates() {
    return LOCAL_TPLS.map(function (t) {
      var g = localGenerate(t.prompt, t.width, t.height);
      t.nodes = g.nodes; t.palette = localPalette(t.prompt).colors;
      return t;
    });
  }

  function localSvg(doc) {
    var W = Math.round(num(doc.width, 800)), H = Math.round(num(doc.height, 600));
    var out = ['<svg xmlns="http://www.w3.org/2000/svg" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '">'];
    out.push('<rect x="0" y="0" width="' + W + '" height="' + H + '" fill="' + esc(doc.background || '#ffffff') + '"/>');
    (doc.nodes || []).forEach(function (n) {
      var op = (n.opacity != null && n.opacity < 1) ? (' opacity="' + n.opacity + '"') : '';
      if (n.type === 'RECT' || n.type === 'FRAME' || n.type === 'IMAGE') {
        out.push('<rect x="' + n.x + '" y="' + n.y + '" width="' + n.w + '" height="' + n.h + '" rx="' + (n.radius || 0) +
          '" fill="' + esc(n.fill && n.fill !== 'transparent' ? n.fill : 'none') + '" stroke="' + esc(n.stroke || 'none') +
          '" stroke-width="' + (n.strokeWidth || 0) + '"' + op + '/>');
      } else if (n.type === 'ELLIPSE') {
        out.push('<ellipse cx="' + (n.x + n.w / 2) + '" cy="' + (n.y + n.h / 2) + '" rx="' + (n.w / 2) + '" ry="' + (n.h / 2) +
          '" fill="' + esc(n.fill && n.fill !== 'transparent' ? n.fill : 'none') + '"' + op + '/>');
      } else if (n.type === 'TEXT') {
        out.push('<text x="' + n.x + '" y="' + (n.y + n.h / 2 + (n.fontSize || 14) * 0.35) + '" font-size="' + (n.fontSize || 14) +
          '" fill="' + esc(n.color || '#1f2a24') + '"' + op + '>' + esc(n.text || '') + '</text>');
      } else if (n.type === 'LINE') {
        var pts = (n.points && n.points.length >= 2) ? n.points : [[n.x, n.y], [n.x + n.w, n.y + n.h]];
        var lpxs = pts.map(function (q) { return num(q[0]); }), lpxy = pts.map(function (q) { return num(q[1]); });
        var lpxb = { x: Math.min.apply(null, lpxs), y: Math.min.apply(null, lpxy),
                     w: Math.max(1, Math.max.apply(null, lpxs) - Math.min.apply(null, lpxs)),
                     h: Math.max(1, Math.max.apply(null, lpxy) - Math.min.apply(null, lpxy)) };
        var lpx = linePaint(n, 'x' + String(n.id || Math.random().toString(36).slice(2)).replace(/[^A-Za-z0-9]/g, ''), lpxb);
        if (lpx.defs) out.push(lpx.defs);
        out.push('<polyline points="' + pts.map(function (p) { return p[0] + ',' + p[1]; }).join(' ') + '"' + lpx.a + op + '/>');
      } else if (n.type === 'POLYGON') {
        var ppts = polyPoints(n);
        out.push('<polygon points="' + ppts.map(function (q) { return q[0] + ',' + q[1]; }).join(' ') +
          '" fill="' + esc(n.fill && n.fill !== 'transparent' ? n.fill : 'none') + '" stroke="' + esc(n.stroke || 'none') +
          '" stroke-width="' + (n.strokeWidth || 1.5) + '" stroke-linejoin="round"' + op + '/>');
      }
    });
    out.push('</svg>');
    return out.join('\n');
  }

  function localCode(doc) {
    var W = Math.round(num(doc.width, 800)), H = Math.round(num(doc.height, 600));
    var css = ['*{box-sizing:border-box;margin:0;padding:0}',
      'body{background:#f3f6f4;padding:24px;font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif}',
      '.ds-page{position:relative;width:' + W + 'px;height:' + H + 'px;background:' + (doc.background || '#ffffff') + ';overflow:hidden;margin:0 auto}',
      '.ds-node{position:absolute}', '.ds-text{display:flex;align-items:center;white-space:pre-wrap}'].join('\n');
    var html = ['<!doctype html>', '<html lang="zh-CN">', '<head>', '<meta charset="utf-8">',
      '<title>' + esc(doc.name || '设计稿') + '</title>', '<style>', css, '</style>', '</head>', '<body>',
      '<div class="ds-page">'];
    (doc.nodes || []).forEach(function (n) {
      var pos = 'left:' + n.x + 'px;top:' + n.y + 'px;width:' + n.w + 'px;height:' + n.h + 'px;opacity:' + (n.opacity == null ? 1 : n.opacity);
      if (n.type === 'TEXT') {
        html.push('  <div class="ds-node ds-text" style="' + pos + ';color:' + (n.color || '#1f2a24') + ';font-size:' + (n.fontSize || 14) +
          'px;font-weight:' + (n.fontWeight || 'normal') + ';justify-content:' + ({ center: 'center', right: 'flex-end' }[n.align] || 'flex-start') +
          '">' + esc(n.text || '') + '</div>');
      } else if (n.type === 'LINE') {
        html.push('  <div class="ds-node" style="' + pos + '">' + lineSvg(n) + '</div>');
      } else if (n.type === 'ELLIPSE') {
        html.push('  <div class="ds-node" style="' + pos + ';background:' + (n.fill || 'transparent') + ';border-radius:50%"></div>');
      } else if (n.type === 'POLYGON') {
        var p3p = polyPoints(n).map(function (q) { return rnd(num(q[0]) - num(n.x)) + ',' + rnd(num(q[1]) - num(n.y)); }).join(' ');
        html.push('  <div class="ds-node" style="' + pos + '">' +
          '<svg width="100%" height="100%" viewBox="0 0 ' + n.w + ' ' + n.h + '" style="overflow:visible">' +
          '<polygon points="' + p3p + '" fill="' + (n.fill && n.fill !== 'transparent' ? n.fill : 'none') + '" stroke="' + (n.stroke || 'none') +
          '" stroke-width="' + (n.strokeWidth || 1.5) + '" stroke-linejoin="round"/></svg></div>');
      } else {
        html.push('  <div class="ds-node" style="' + pos + ';background:' + (n.fill && n.fill !== 'transparent' ? n.fill : 'transparent') +
          ';border-radius:' + (n.radius || 0) + 'px' + (n.stroke && n.strokeWidth ? (';border:' + n.strokeWidth + 'px solid ' + n.stroke) : '') + '"></div>');
      }
    });
    html.push('</div>', '</body>', '</html>');
    return { html: html.join('\n'), css: css };
  }

  function downloadText(name, text, mime) {
    try {
      var blob = new Blob([text], { type: mime || 'text/plain;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url; a.download = name;
      document.body.appendChild(a); a.click();
      setTimeout(function () { URL.revokeObjectURL(url); if (a.parentNode) a.parentNode.removeChild(a); }, 300);
      return true;
    } catch (e) { return false; }
  }

  function copyText(text) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text);
        toast('已复制到剪贴板');
        return;
      }
    } catch (e) { /* 走下面的兜底 */ }
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed'; ta.style.left = '-9999px';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('已复制到剪贴板'); }
    catch (e2) { toast('复制失败，请手动选择', 'warn'); }
    document.body.removeChild(ta);
  }

  /* ================================================================ 文档操作 */
  function setDoc(doc, opts) {
    S.doc = doc || blankDoc();
    S.sel = [];
    S.undo = [];
    S.redo = [];
    S.dirty = false;
    S.clip = S.clip || null;
    renderAll();
    zoomFit();
    // 打开文档后：① 订阅实时落笔（别人/AI 正在画就能直播看到）② 自动一笔一笔勾勒，不直接甩成品
    if (S.doc && S.doc.id) liveWatch(S.doc.id);
    // 2026-12-27 用户要求：打开文档默认直接显示成品（一口气画完），不再自动慢速回放；
    // 想看重播就点工具条的「▶ 回放」按钮（opts.replay === true 才自动回放）
    if (opts && opts.replay === true && (S.doc.nodes || []).length) {
      setTimeout(function () { startReplay(); }, 120);
    }
  }

  function doNewDoc() {
    setDoc(blankDoc('未命名设计'));
    S.dirty = true;
    renderStatus();
    toast('已新建空白文档（记得点「保存」）');
  }

  function syncHash(id) {   // 地址栏跟着当前文档走（刷新/收藏还在这份文档上），用 replaceState 不触发 hashchange
    try { window.history.replaceState(null, '', '#design?doc=' + encodeURIComponent(id)); } catch (e) { /* 忽略：老浏览器没有 replaceState */ }
  }

  function openDocById(id) {
    apiGetDoc(id).then(function (d) {
      if (!d) { toast('没找到这份文档', 'warn'); return; }
      setDoc(d);
      syncHash(d.id);
      toast('已打开：' + (d.name || d.id));
    }).catch(function (e) { toast('打开失败：' + e.message, 'warn'); });
  }

  function saveDoc() {
    if (!S.doc) return;
    var nm = (D.docname.value || '').trim();
    if (nm) S.doc.name = nm;
    S.doc.nodes = S.doc.nodes || [];
    var p = S.doc.id ? apiSaveDoc(S.doc) : apiCreateDoc(S.doc);
    p.then(function (d) {
      if (d) {
        var keepSel = S.sel.slice();
        S.doc = d;
        S.sel = keepSel;
      }
      S.dirty = false;
      renderAll();
      toast(S.online ? ('已保存 · v' + (S.doc.version || 1)) : '已保存到本地（后端不在线，存在浏览器里）');
    }).catch(function (e) { toast('保存失败：' + e.message, 'warn'); });
  }

  function showDocsModal() {
    apiListDocs().then(function (docs) {
      S.docs = docs || [];
      if (!S.docs.length) {
        openModal('文档库', '<div class="ds-empty-props"><div class="ds-empty-ico">📁</div>还没有保存过文档<br>画完点「保存」就会出现在这里</div>',
          '<button type="button" class="ds-btn ds-btn-primary" data-mact="new">新建空白文档</button>');
      } else {
        var html = '<div class="ds-doclist">' + S.docs.map(function (d) {
          var curMark = (S.doc && S.doc.id === d.id) ? ' · <b>当前</b>' : '';
          return '<div class="ds-doc-card" data-open="' + esc(d.id) + '" title="点击打开">' +
            '<div class="ds-doc-card-name">' + esc(d.name || '未命名设计') + '</div>' +
            '<div class="ds-doc-card-meta">v' + (d.version || 1) + ' · ' + (d.nodes || 0) + ' 节点 · ' + esc(d.updated || '') + curMark + '</div>' +
            '<div class="ds-doc-card-actions">' +
            '<button type="button" class="ds-btn ds-btn-primary" data-open="' + esc(d.id) + '">打开</button>' +
            '<button type="button" class="ds-btn ds-btn-ghost" data-docdel="' + esc(d.id) + '">删除</button>' +
            '</div></div>';
        }).join('') + '</div>';
        openModal('文档库（' + S.docs.length + '）', html,
          '<button type="button" class="ds-btn ds-btn-primary" data-mact="new">新建空白文档</button>');
      }
      bindModalActions();
    });
  }

  function showHistoryModal() {
    if (!S.doc || !S.doc.id) { toast('先保存一次，才有版本历史', 'warn'); return; }
    apiHistory(S.doc.id).then(function (items) {
      S.history = items || [];
      if (!S.history.length) {
        openModal('版本历史', '<div class="ds-empty-props"><div class="ds-empty-ico">🕘</div>还没有历史版本</div>', '');
        return;
      }
      var curV = S.doc.version || 0;
      var html = '<div>' + S.history.map(function (h) {
        var v = h.version != null ? h.version : h.v;
        return '<div class="ds-hist-row">' +
          '<span class="ds-hist-ver">v' + esc(v) + '</span>' +
          '<span class="ds-hist-meta">' + esc(h.created || '') + ' · ' + esc(h.name || '') +
          ' · ' + esc(h.nodes != null ? h.nodes : '') + ' 个节点' + (v === curV ? ' · 当前' : '') + '</span>' +
          '<button type="button" class="ds-btn ds-btn-ghost" data-rb="' + esc(v) + '"' + (v === curV ? ' disabled' : '') + '>回滚到此版</button>' +
          '</div>';
      }).join('') + '</div>';
      openModal('版本历史（最多保留 20 版）', html, '<span style="font-size:11px;color:#5d6f66">回滚会生成一个新版本，旧版本不丢；回滚后可 Ctrl+Z 撤销</span>');
      bindModalActions();
    });
  }

  function doRollback(ver) {
    if (!S.doc || !S.doc.id) return;
    pushUndo();
    apiRollback(S.doc.id, ver).then(function (d) {
      closeModal();
      if (!d) { toast('回滚失败：后端未返回文档', 'warn'); return; }
      var keep = S.sel.slice();
      S.doc = d;
      S.sel = keep.filter(function (id) { return !!nodeById(id); });
      S.dirty = false;
      renderAll();
      toast('已回滚到 v' + ver + '（现在是 v' + (d.version || '?') + '）');
    });
  }

  function showTemplatesModal() {
    apiTemplates().then(function (ts) {
      S.tpls = ts || [];
      var html = '<div class="ds-tpl-grid">' + S.tpls.map(function (t) {
        var pal = t.palette || ['#2E7D5B', '#EAF3EE', '#F7FAF8'];
        return '<div class="ds-tpl-card" data-tpl="' + esc(t.id) + '" title="点击套用这个模板">' +
          '<div class="ds-tpl-thumb" style="background:linear-gradient(135deg,' + esc(pal[0] || '#2E7D5B') + ' 0%,' +
          esc(pal[1] || '#EAF3EE') + ' 55%,' + esc(pal[2] || '#F7FAF8') + ' 100%)"></div>' +
          '<div class="ds-tpl-name">' + esc(t.name) + '</div>' +
          '<div class="ds-tpl-desc">' + esc(t.desc || '') + '</div>' +
          '</div>';
      }).join('') + '</div>';
      openModal('模板库（点一个套用）', html, '<span style="font-size:11px;color:#5d6f66">套用模板会新建一份文档，不会覆盖当前的</span>');
      bindModalActions();
    });
  }

  function useTemplate(tpl) {
    closeModal();
    var d = blankDoc(tpl.name + ' · 模板');
    d.width = num(tpl.width, 800);
    d.height = num(tpl.height, 600);
    d.nodes = (tpl.nodes || []).map(normalizeNode);
    setDoc(d);
    S.dirty = true;
    renderStatus();
    toast('已用模板「' + tpl.name + '」新建文档（记得保存）');
  }

  function bindModalActions() {
    qa('[data-mact="new"]', D.modalFoot).concat(qa('[data-mact="new"]', D.modalBody)).forEach(function (b) {
      b.addEventListener('click', function () { closeModal(); doNewDoc(); });
    });
    qa('[data-open]', D.modalBody).forEach(function (b) {
      b.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var id = b.getAttribute('data-open');
        closeModal();
        openDocById(id);
      });
    });
    qa('[data-docdel]', D.modalBody).forEach(function (b) {
      b.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var id = b.getAttribute('data-docdel');
        apiDeleteDoc(id).then(function () { toast('已删除文档'); showDocsModal(); });
      });
    });
    qa('[data-rb]', D.modalBody).forEach(function (b) {
      b.addEventListener('click', function () { doRollback(num(b.getAttribute('data-rb'))); });
    });
    qa('[data-tpl]', D.modalBody).forEach(function (b) {
      b.addEventListener('click', function () {
        var id = b.getAttribute('data-tpl');
        var t = (S.tpls || []).filter(function (x) { return x.id === id; })[0];
        if (t) useTemplate(t);
      });
    });
  }

  /* ============================================================ AI / 配色 / 布局 */
  /* ===== 直播式生成（2026-12-26 用户要求）：边生成边画 ===== */
  var LV = { on: false, got: 0, bar: null };

  function lvBar(show) {
    if (show) {
      if (!LV.bar) {
        var b = document.createElement('div');
        b.className = 'ds-rp-bar ds-live-bar';
        b.innerHTML = '<span class="ds-live-dot"></span><span class="ds-live-txt">直播生成中…</span>' +
                      '<span class="ds-rp-count">第 0 笔</span>';
        D.stage.appendChild(b);
        LV.bar = b;
      }
      LV.bar.style.display = '';
      var c = q('.ds-rp-count', LV.bar); if (c) c.textContent = '第 ' + LV.got + ' 笔';
    } else if (LV.bar) {
      if (LV.bar.parentNode) LV.bar.parentNode.removeChild(LV.bar);
      LV.bar = null;
    }
  }

  /* 旧版单节点 liveAppend(n) 已删除：同作用域下方还有同名 liveAppend(nodes) 吃数组（后声明覆盖前者），
     留着只会让 aiGenerate 里的 liveAppend(nd) 调到数组版报 nodes.filter is not a function（被流式 try 吞掉 → 逐笔动画不出来）。
     统一走 liveAppend([node]) 的数组版：去重 + 写回 S.doc.nodes + 逐笔动画。 */

  function aiStreamGenerate(prompt, w, h, onEv) {
    return fetch(API + '/ai/generate/stream', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: prompt, width: w, height: h })
    }).then(function (r) {
      if (!r.ok || !r.body || !r.body.getReader) throw new Error('HTTP ' + r.status);
      var rd = r.body.getReader(), dec = new TextDecoder(), buf = '';
      function pump() {
        return rd.read().then(function (res) {
          if (res.done) return;
          buf += dec.decode(res.value, { stream: true });
          var parts = buf.split('\n\n');
          buf = parts.pop();
          for (var i = 0; i < parts.length; i++) {
            var ls = parts[i].split('\n').filter(function (x) { return x.indexOf('data:') === 0; });
            if (!ls.length) continue;
            try { onEv(JSON.parse(ls[ls.length - 1].slice(5).trim())); } catch (e) { /* 坏块忽略 */ }
          }
          return pump();
        });
      }
      return pump();
    });
  }

  function aiGenerate() {
    var prompt = (D.aiInput && D.aiInput.value || '').trim();
    if (!prompt) { toast('先在 AI 输入框里写一句想做什么，比如「咖啡店开业海报」', 'warn'); if (D.aiInput) D.aiInput.focus(); return; }
    D.aiGo.disabled = true;
    D.aiGo.textContent = '直播生成中…';
    var W = cur().width, H = cur().height;
    var done = false, got = 0;
    pushUndo();
    S.doc.nodes = [];
    S.sel = [];
    renderAll();
    LV.got = 0; LV.on = true; lvBar(true);
    aiStreamGenerate(prompt, W, H, function (ev) {
      if (!ev || !ev.type) return;
      if (ev.type === 'node' && ev.node) {
        var nd = normalizeNode(ev.node);
        got++; LV.got = got;
        liveAppend([nd]);   // 数组版 liveAppend 自己 push 进 S.doc.nodes + 逐笔动画（别再手动 push，会重复）
        if (LV.bar) { var c = q('.ds-rp-count', LV.bar); if (c) c.textContent = '第 ' + got + ' 笔'; }
      } else if (ev.type === 'done') {
        done = true;
        if (Array.isArray(ev.nodes) && ev.nodes.length) S.doc.nodes = ev.nodes.map(normalizeNode);
        if (!S.doc.name || S.doc.name.indexOf('未命名') === 0) S.doc.name = prompt.slice(0, 16);
        S.dirty = true;
        LV.on = false; lvBar(false);
        renderAll();
        zoomFit();
        toast('已直播画出 ' + S.doc.nodes.length + ' 个元素（可 Ctrl+Z 撤销）');
      }
    }).catch(function () { /* 流式不可用 → 走下面回退 */ }).then(function () {
      if (done) return;
      LV.on = false; lvBar(false);
      return apiAiGenerate(prompt, W, H).then(function (res) {
        var ns = (res && (res.nodes || (res.doc && res.doc.nodes) || (res.data && res.data.nodes))) || [];
        if (!ns.length) { toast('没生成出节点，换个说法再试', 'warn'); return; }
        S.doc.nodes = ns.map(normalizeNode);
        S.sel = [];
        if (!S.doc.name || S.doc.name.indexOf('未命名') === 0) S.doc.name = res.title || prompt.slice(0, 16);
        S.dirty = true;
        renderAll();
        zoomFit();
        toast('已生成 ' + ns.length + ' 个元素（可 Ctrl+Z 撤销）');
        // 2026-12-27 用户要求「一口气画完」：生成完直接显示成品，不再自动慢速回放（想重播点「▶ 回放」）
      }).catch(function (e) {
        toast('生成失败：' + e.message, 'warn');
      });
    }).then(function () {
      D.aiGo.disabled = false;
      D.aiGo.textContent = '生成';
    });
  }

  function doPalette() {
    var prompt = (D.aiInput && D.aiInput.value || '').trim() || (cur().name || '设计台');
    apiPalette(prompt).then(function (res) {
      var c = (res && (res.colors || res.palette)) || [];
      if (c.length < 5) { toast('配色接口没返回 5 个颜色', 'warn'); return; }
      pushUndo();
      S.doc.background = c[2];
      (S.doc.nodes || []).forEach(function (n) {
        if (n.type === 'TEXT') n.color = c[3];
        else if (n.type === 'ELLIPSE') n.fill = c[0];
        else if (n.type === 'LINE') n.stroke = c[0];
        else if (n.type === 'FRAME') { n.fill = c[2]; n.stroke = c[0]; }
        else { n.fill = c[1]; n.stroke = c[0]; }
      });
      S.dirty = true;
      renderAll();
      toast('已套用配色：' + (res.name || '自定义') + '（可 Ctrl+Z 撤销）');
    }).catch(function (e) { toast('配色失败：' + e.message, 'warn'); });
  }

  function doAutoLayout() {
    var ns = cur().nodes || [];
    if (!ns.length) { toast('画布上还没有对象，先画几个', 'warn'); return; }
    var mode = ns.length > 6 ? 'grid' : 'column';
    apiAutoLayout(clone(ns), mode).then(function (out) {
      if (!out || out.length !== ns.length) { toast('自动布局返回数量不对，已取消', 'warn'); return; }
      pushUndo();
      out.forEach(function (o, i) {
        ns[i].x = num(o.x, ns[i].x);
        ns[i].y = num(o.y, ns[i].y);
      });
      S.dirty = true;
      renderAll();
      toast('已自动布局（' + (mode === 'grid' ? '网格' : '竖排') + '，可 Ctrl+Z 撤销）');
    }).catch(function (e) { toast('自动布局失败：' + e.message, 'warn'); });
  }

  /* ================================================================== 导出 */
  function exportSvg() {
    var doc = cur();
    apiSvgText(doc).then(function (svg) {
      var nm = (doc.name || 'design').replace(/[\\/:*?"<>|]/g, '_') + '.svg';
      if (downloadText(nm, svg, 'image/svg+xml;charset=utf-8')) toast('已导出 ' + nm);
      else showCodeModal('导出 SVG', svg, '');
    });
  }

  function exportCode() {
    apiCode(cur()).then(function (r) {
      showCodeModal('导出 HTML + CSS', r.html || '', r.css || '');
    }).catch(function (e) { toast('导出失败：' + e.message, 'warn'); });
  }

  function showCodeModal(title, html, css) {
    var body = '<div style="font-size:11px;color:#5d6f66;margin-bottom:6px">HTML</div>' +
      '<pre class="ds-code">' + esc(html) + '</pre>' +
      (css ? ('<div style="font-size:11px;color:#5d6f66;margin:10px 0 6px">CSS</div><pre class="ds-code">' + esc(css) + '</pre>') : '');
    openModal(title, body,
      '<button type="button" class="ds-btn ds-btn-ghost" data-copy="html">复制 HTML</button>' +
      (css ? '<button type="button" class="ds-btn ds-btn-ghost" data-copy="css">复制 CSS</button>' : '') +
      '<button type="button" class="ds-btn ds-btn-primary" data-copy="all">全部复制</button>');
    qa('[data-copy]', D.modalFoot).forEach(function (b) {
      b.addEventListener('click', function () {
        var w = b.getAttribute('data-copy');
        if (w === 'html') copyText(html);
        else if (w === 'css') copyText(css);
        else copyText((css ? ('<style>\n' + css + '\n</style>\n') : '') + html);
      });
    });
  }

  /* ============================================================ 图层显隐/选择 */
  function toggleHidden(id) {
    var n = nodeById(id);
    if (!n) return;
    pushUndo();
    n.hidden = !n.hidden;
    if (n.hidden) S.sel = S.sel.filter(function (x) { return x !== id; });
    markDirty();
    renderAll();
  }

  function pasteClip() {
    if (!S.clip || !S.clip.length) { toast('剪贴板是空的（先 Ctrl+C）', 'warn'); return; }
    pushUndo();
    var copies = S.clip.map(function (n) {
      var c = clone(n); c.id = uid('n'); c.x += 16; c.y += 16; return c;
    });
    S.doc.nodes = (S.doc.nodes || []).concat(copies);
    S.sel = copies.map(function (c) { return c.id; });
    markDirty(); renderAll(); toast('已粘贴 ' + copies.length + ' 个对象');
  }

  /* ================================================================== 事件 */
  function studioOpen() { return !!(D.root && D.root.style.display !== 'none'); }

  function onRootClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('.ds-props')) return;        // 属性面板里的控件各自绑了监听
    if (t.closest('[data-act="modal-close"]')) { closeModal(); return; }  // 弹窗右上角 ✕
    if (t.closest('.ds-modal-mask')) return;   // 弹窗内容由 bindModalActions 管

    var el = t.closest('[data-tool],[data-eye],[data-layer],[data-act]');
    if (!el) return;
    if (el.hasAttribute('data-eye')) { toggleHidden(el.getAttribute('data-eye')); return; }
    if (el.hasAttribute('data-tool') && el.getAttribute('data-tool')) { setTool(el.getAttribute('data-tool')); return; }
    if (el.hasAttribute('data-layer')) {
      var lid = el.getAttribute('data-layer');
      if (e.shiftKey) toggleSel(lid); else setSel([lid]);
      return;
    }
    var act = el.getAttribute('data-act');
    if (!act) return;
    if (act === 'new') doNewDoc();
    else if (act === 'docs') showDocsModal();
    else if (act === 'save') saveDoc();
    else if (act === 'undo') undo();
    else if (act === 'redo') redo();
    else if (act === 'tpl') showTemplatesModal();
    else if (act === 'hist') showHistoryModal();
    else if (act === 'palette') doPalette();
    else if (act === 'autolayout') doAutoLayout();
    else if (act === 'svg') exportSvg();
    else if (act === 'replay') startReplay();
    else if (act === 'code') exportCode();
    else if (act === 'snap') { S.snap = !S.snap; renderStatus(); toast(S.snap ? '吸附已开启' : '吸附已关闭'); }
    else if (act === 'ai') aiGenerate();
    else if (act === 'zoom-in') zoomBy(1.2);
    else if (act === 'zoom-out') zoomBy(1 / 1.2);
    else if (act === 'zoom-fit') zoomFit();
    else if (act === 'close') window.closeDesignStudio();
    else if (act === 'modal-close') closeModal();
  }

  function onKeyDown(e) {
    if (!studioOpen()) return;
    var t = e.target || {};
    var tag = String(t.tagName || '').toLowerCase();
    var typing = tag === 'input' || tag === 'textarea' || tag === 'select' || t.isContentEditable === true;

    if (e.key === 'Escape') {
      if (modalOpen()) { closeModal(); e.preventDefault(); return; }
      if (S.sel.length) { clearSel(); e.preventDefault(); }
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey) {
      var k = String(e.key || '').toLowerCase();
      if (k === 's') { e.preventDefault(); saveDoc(); return; }
      if (k === 'z') { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return; }
      if (k === 'y') { e.preventDefault(); redo(); return; }
      if (typing) return;
      if (k === 'd') { e.preventDefault(); duplicateSel(); return; }
      if (k === 'a') { e.preventDefault(); setSel((cur().nodes || []).map(function (n) { return n.id; })); return; }
      if (k === 'c') { S.clip = selNodes().map(clone); if (S.clip.length) toast('已复制 ' + S.clip.length + ' 个对象'); return; }
      if (k === 'v') { e.preventDefault(); pasteClip(); return; }
      if (k === 'n') { e.preventDefault(); doNewDoc(); return; }
      if (k === '0') { e.preventDefault(); zoomFit(); return; }
      if (k === '=' || k === '+') { e.preventDefault(); zoomBy(1.1); return; }
      if (k === '-') { e.preventDefault(); zoomBy(1 / 1.1); return; }
      return;
    }
    if (typing || modalOpen()) return;

    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); deleteSel(); return; }
    if (e.key === ' ') { S.space = true; applyWorld(); e.preventDefault(); return; }
    if (String(e.key || '').indexOf('Arrow') === 0) {
      var step = e.shiftKey ? 10 : 1;
      if (e.key === 'ArrowLeft') { e.preventDefault(); nudge(-step, 0); }
      else if (e.key === 'ArrowRight') { e.preventDefault(); nudge(step, 0); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); nudge(0, -step); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); nudge(0, step); }
      return;
    }
    var map = { v: 'select', r: 'rect', t: 'text', e: 'ellipse', l: 'line', p: 'polygon', f: 'frame', x: 'erase', b: 'erasebox' };
    var kk = String(e.key || '').toLowerCase();
    if (map[kk] && !e.shiftKey) setTool(map[kk]);
  }

  function onKeyUp(e) {
    if (e.key === ' ') { S.space = false; applyWorld(); }
  }

  function bindEvents() {
    D.root.addEventListener('click', onRootClick);
    D.stage.addEventListener('mousedown', onStageDown);
    D.stage.addEventListener('wheel', onWheel, { passive: false });
    D.stage.addEventListener('dblclick', onDblClick);
    D.stage.addEventListener('contextmenu', function (e) { e.preventDefault(); });
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('keyup', onKeyUp);
    D.docname.addEventListener('change', function () {
      if (!S.doc) return;
      var v = (D.docname.value || '').trim() || '未命名设计';
      if (v !== S.doc.name) {
        pushUndo();
        S.doc.name = v;
        markDirty();
        renderArtboard();
        renderStatus();
        toast('已改名为「' + v + '」');
      }
    });
    // 画风质感：下拉即时生效；强度滑杆 input 实时、change 落一步撤销
    if (D.styleSel) D.styleSel.addEventListener('change', function () {
      setDocStyle(D.styleSel.value);
      var m = STYLE_META[docStyle(cur())];
      if (m) toast('画风：' + m.label);
    });
    if (D.styleRange) {
      D.styleRange.addEventListener('input', function () { setDocStyleStrength(D.styleRange.value, false); });
      D.styleRange.addEventListener('change', function () { setDocStyleStrength(D.styleRange.value, true); });
    }
    D.aiInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); aiGenerate(); }
      e.stopPropagation();
    });
    D.modalMask.addEventListener('mousedown', function (e) { if (e.target === D.modalMask) closeModal(); });
  }

  /* ============================================================ 启动 / 对外接口 */
  function loadInitialDoc() {
    apiListDocs().then(function (docs) {
      S.docs = docs || [];
      // 2026-12-27 修竞态：深链已打开某份文档时，列表第一份别再抢着 setDoc ——
      // 之前它晚 4 秒回来，把画布重建了一遍，renderNodes 里的 rpStop() 直接把正在跑的回放掐断（显示 1/1 笔就没了）
      if (S.doc) return;
      if (S.docs.length) {
        return apiGetDoc(S.docs[0].id).then(function (d) {
          if (S.doc) return;   // 请求期间可能已被深链打开
          if (d) setDoc(d);
          else if (!S.doc) setDoc(demoDoc());
        });
      }
      if (!S.doc) setDoc(demoDoc());
    }).catch(function () { if (!S.doc) setDoc(demoDoc()); });
  }

  var globalKeyBound = false;
  function bindGlobalKey() {
    if (globalKeyBound) return;
    globalKeyBound = true;
    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && String(e.key || '').toLowerCase() === 'd') {
        e.preventDefault();
        if (!studioOpen()) window.openDesignStudio();
      }
    });
  }

  function boot() {
    if (S.inited) return;
    S.inited = true;
    buildUI();
    D.root.style.display = 'none';
    renderAll();
    bindGlobalKey();
    liveAllWatch();   // 全站直播：AI 新建文档/落笔时自动跳转并逐笔显示
  }

  window.openDesignStudio = function () {
    try {
      boot();
      D.root.style.display = 'flex';
      document.documentElement.classList.add('ds-open');
      requestAnimationFrame(function () { zoomFit(); });
      if (!S.doc) loadInitialDoc();
      return true;
    } catch (err) {
      if (window.console && console.error) console.error('[design_studio] 打开失败', err);
      toast('设计台打开失败：' + (err && err.message ? err.message : err), 'warn');
      return false;
    }
  };

  // ===== 过程回放：按节点顺序一笔一笔画出来 =====
  var RP = { on: false, timer: 0, idx: 0, total: 0, speed: 1, paused: false, els: [], bar: null };

  function rpClearEls() {
    if (!D.nodesEl) return;
    D.nodesEl.classList.remove('ds-rp-on');
    qa('.ds-node', D.nodesEl).forEach(function (el) {
      el.classList.remove('ds-rp-hide', 'ds-rp-show');
      var pl = q('polyline', el);
      if (pl) { pl.style.strokeDasharray = ''; pl.style.strokeDashoffset = ''; pl.style.transition = ''; }
    });
  }

  function rpStop() {
    if (RP.timer) { clearTimeout(RP.timer); RP.timer = 0; }
    RP.on = false; RP.paused = false;
    if (RP.canvas) { RP.canvas = false; if (D.bulk) bulkDrawRange(D.bulk.ctx, D.bulk.lines, 0, D.bulk.lines.length); }
    if (RP.bar && RP.bar.parentNode) RP.bar.parentNode.removeChild(RP.bar);
    RP.bar = null;
    rpClearEls();
    renderStatus();
  }

  function rpSyncBar() {
    if (!RP.bar) return;
    var c = q('.ds-rp-count', RP.bar);
    if (c) c.textContent = '第 ' + RP.idx + ' / ' + RP.total + ' 笔';
    var t = q('[data-rp="toggle"]', RP.bar);
    if (t) t.textContent = (RP.idx >= RP.total) ? '↻ 重播' : (RP.paused ? '▶ 继续' : '⏸ 暂停');
    var s = q('[data-rp="speed"]', RP.bar);
    if (s) s.textContent = RP.speed + '×';
  }

  function rpShow(el) {
    el.classList.remove('ds-rp-hide');
    el.classList.add('ds-rp-show');
    var pl = q('polyline', el);
    if (pl && pl.getTotalLength) {
      try {
        var len = pl.getTotalLength();
        if (len > 0) {
          pl.style.strokeDasharray = len + ' ' + len;
          pl.style.strokeDashoffset = len;
          void pl.getBoundingClientRect();
          var ms = Math.max(110, Math.min(900, Math.round(len * 1.5 / RP.speed)));
          pl.style.transition = 'stroke-dashoffset ' + ms + 'ms linear';
          pl.style.strokeDashoffset = '0';
        }
      } catch (err) { /* 算不出长度就直接显示，不影响回放 */ }
    }
  }

  function rpStep() {
    if (!RP.on || RP.paused) return;
    if (RP.idx >= RP.total) {
      RP.paused = true; RP.on = false;
      if (RP.canvas) RP.canvas = false;
      rpClearEls();          // 回放完毕：清掉描边动画的内联 dasharray，恢复原本线型（虚线/点线等）
      rpSyncBar();
      return;
    }
    if (RP.canvas && D.bulk) {
      // canvas 模式：每帧画一批（1× 约 12 秒画完整张 5.6 万笔）
      var step = Math.max(1, Math.ceil(RP.total / 1440 * RP.speed));
      var to = Math.min(RP.total, RP.idx + step);
      bulkDrawRange(D.bulk.ctx, D.bulk.lines, RP.idx, to);
      RP.idx = to;
      rpSyncBar();
      RP.timer = setTimeout(rpStep, 16);
      return;
    }
    rpShow(RP.els[RP.idx]);
    RP.idx++;
    rpSyncBar();
    RP.timer = setTimeout(rpStep, Math.max(16, Math.round(64 / RP.speed)));
  }

  function rpBuildBar() {
    var bar = h('div', 'ds-rp-bar');
    bar.innerHTML = '<button type="button" class="ds-btn ds-btn-ghost" data-rp="toggle">⏸ 暂停</button>' +
      '<span class="ds-rp-count">第 0 / 0 笔</span>' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-rp="speed" title="回放速度（1× / 2× / 4×）">1×</button>' +
      '<button type="button" class="ds-btn ds-btn-ghost" data-rp="stop" title="退出回放">✕ 退出</button>';
    bar.addEventListener('click', function (e) {
      var b = (e.target && e.target.closest) ? e.target.closest('[data-rp]') : null;
      if (!b) return;
      var k = b.getAttribute('data-rp');
      if (k === 'toggle') {
        if (RP.idx >= RP.total) { startReplay(); return; }
        RP.paused = !RP.paused;
        rpSyncBar();
        if (!RP.paused) rpStep();
      } else if (k === 'speed') {
        RP.speed = RP.speed === 1 ? 2 : (RP.speed === 2 ? 4 : 1);
        rpSyncBar();
      } else if (k === 'stop') {
        rpStop();
      }
    });
    D.stage.appendChild(bar);
    RP.bar = bar;
  }

  /* ---------- 直播：订阅文档的实时落笔（SSE），收到一笔就画一笔 ---------- */
  var LIVE = { es: null, doc: '' };

  function liveStop() {
    if (LIVE.es) { try { LIVE.es.close(); } catch (e) { /* 已关闭 */ } }
    LIVE.es = null; LIVE.doc = '';
  }

  function liveWatch(id) {
    if (/[?&]nosse=1/.test(location.hash)) return;   // 调试/截图：URL 带 nosse=1 时不建 SSE 长连接
    if (!id || typeof EventSource === 'undefined') return;
    if (LIVE.es && LIVE.doc === id && LIVE.es.readyState !== 2) return;   // 连接已关（readyState=2）就重建
    liveStop();
    LIVE.doc = id;
    try {
      LIVE.es = new EventSource(API + '/docs/' + encodeURIComponent(id) + '/live');
    } catch (e) { LIVE.es = null; return; }
    var es1 = LIVE.es;
    es1.onerror = function () {
      if (es1.readyState === 2) {            // 彻底断开 → 3 秒后按当前文档重建
        if (LIVE.es === es1) LIVE.es = null;
        setTimeout(function () { if (LIVE.doc === id) liveWatch(id); }, 3000);
      }
    };
    LIVE.es.onmessage = function (m) {
      var ev = null;
      try { ev = JSON.parse(m.data); } catch (e2) { return; }
      if (!ev || !ev.type) return;
      if (ev.type === 'nodes' && ev.nodes && ev.nodes.length) liveAppend(ev.nodes);
      else if (ev.type === 'patch') livePatch(ev);
      else if (ev.type === 'doc_saved' && S.doc && ev.version && ev.version !== S.doc.version && !S.dirty) liveAllReload(S.doc.id);
    };
  }

  /* ---------- 全站直播：AI 新建文档 → 画布自动跳过去（空白），然后逐笔长出来 ---------- */
  var LIVE_ALL = { es: null, jumping: '', created: {}, pending: {}, notified: {} };

  function liveAllWatch() {
    if (/[?&]nosse=1/.test(location.hash)) return;   // 调试/截图：URL 带 nosse=1 时不建 SSE 长连接
    if (typeof EventSource === 'undefined') return;
    if (LIVE_ALL.es && LIVE_ALL.es.readyState !== 2) return;   // 连接活着（0 连接中 / 1 已连）就复用；已关（2）就重建
    if (LIVE_ALL.es) { try { LIVE_ALL.es.close(); } catch (e0) { /* 已关闭 */ } LIVE_ALL.es = null; }
    try { LIVE_ALL.es = new EventSource(API + '/live'); }
    catch (e) { LIVE_ALL.es = null; return; }
    var es0 = LIVE_ALL.es;
    es0.onerror = function () {
      // EventSource 自己会在 0/1 之间重连；只有彻底 CLOSED（2）才需要我们 3 秒后重建
      if (es0.readyState === 2) {
        if (LIVE_ALL.es === es0) LIVE_ALL.es = null;   // 先置空：定时器触发时不再拿着旧对象重复 close/新建
        setTimeout(liveAllWatch, 3000);
      }
    };
    LIVE_ALL.es.onmessage = function (m) {
      var ev = null;
      try { ev = JSON.parse(m.data); } catch (e2) { return; }
      if (!ev || !ev.type) return;
      if (ev.type === 'doc_created' && ev.doc_id) {
        LIVE_ALL.created[ev.doc_id] = 1;
        liveAllJump(ev.doc_id, ev.name);
      } else if (ev.type === 'nodes' && ev.doc_id) {
        if (S.doc && S.doc.id === ev.doc_id) liveAppend(ev.nodes || []);
        else if (LIVE_ALL.created[ev.doc_id]) {
          // 跳转在途（apiGetDoc 还没回来）时先把这几笔攒着，setDoc 完再补 —— 不攒就永久漏笔
          if (LIVE_ALL.jumping === ev.doc_id && ev.nodes && ev.nodes.length) {
            var _buf = (LIVE_ALL.pending[ev.doc_id] || []).concat(ev.nodes);
            LIVE_ALL.pending[ev.doc_id] = _buf.length > 500 ? _buf.slice(-500) : _buf;   // 上限 500 笔，防跳转卡死时无限堆积
          }
          liveAllJump(ev.doc_id, '');
        }
      } else if (ev.type === 'patch' && ev.doc_id) {
        // 有人（AI / 另一个窗口）在改这份文档：正在看就就地打补丁，没在看就跳过去
        if (S.doc && S.doc.id === ev.doc_id) livePatch(ev);
        else liveAllJump(ev.doc_id, '');
      } else if (ev.type === 'doc_saved' && ev.doc_id) {
        // 自己刚保存的那一版（version 一致）不用再拉一遍，免得把选中状态冲掉
        if (S.doc && S.doc.id === ev.doc_id) {
          if (!S.dirty && ev.version !== S.doc.version) liveAllReload(ev.doc_id);
        } else if (ev.src === 'disk') {
          liveAllJump(ev.doc_id, '');   // 外部直接写盘（脚本改 JSON）也在改这份文档 → 直接跳过去
        }
      } else if (ev.type === 'doc_deleted' && ev.doc_id) {
        delete LIVE_ALL.pending[ev.doc_id]; delete LIVE_ALL.created[ev.doc_id]; delete LIVE_ALL.notified[ev.doc_id];
        if (S.doc && S.doc.id === ev.doc_id) toast('当前文档已被删除', 'warn');
      }
    };
  }

  function liveAllJump(id, name) {
    if (!id) return;
    if (S.doc && S.doc.id === id) return;
    if (LIVE_ALL.jumping === id) return;
    if (S.dirty) {
      // 同一份新文档只提醒一次：不然 AI 每落一笔都会再弹一条（67 笔 = 67 条刷屏）
      if (!LIVE_ALL.notified[id]) { LIVE_ALL.notified[id] = 1; toast('AI 新建了「' + (name || id) + '」，你有未保存的改动，保存后再打开', 'warn'); }
      return;
    }
    LIVE_ALL.jumping = id;
    // 兜底：15 秒还没跳成（接口卡死/挂了）就清掉缓冲、解除占用 —— 下一个 nodes 事件还能再试一次，也不会无限堆积
    setTimeout(function () {
      if (LIVE_ALL.jumping === id) { LIVE_ALL.jumping = ''; delete LIVE_ALL.pending[id]; }
    }, 15000);
    apiGetDoc(id).then(function (d) {
      LIVE_ALL.jumping = '';
      if (!d) { delete LIVE_ALL.pending[id]; return; }
      if (S.doc && S.doc.id === d.id) { liveAllFlush(id); return; }
      setDoc(d, { replay: false });   // 空白画布：不回放，等直播一笔一笔来
      syncHash(d.id);                 // 地址栏也切过去，刷新后还停在这份正在画的文档上
      liveAllFlush(id);                // 补上跳转在途时攒下的那几笔（liveAppend 按 id 去重，不会重复）
      toast('已自动切到：' + (d.name || d.id));
    }).catch(function () { LIVE_ALL.jumping = ''; delete LIVE_ALL.pending[id]; });
  }

  function liveAllFlush(id) {
    var pnd = LIVE_ALL.pending[id];
    if (!pnd || !pnd.length) return;
    delete LIVE_ALL.pending[id];
    liveAppend(pnd);
  }

  function liveAllReload(id) {
    apiGetDoc(id).then(function (d) {
      if (!d || !S.doc || S.doc.id !== id || S.dirty) return;
      setDoc(d, { replay: false });
    }).catch(function () { /* 拉不到就下次再说 */ });
  }

  function drawIn(el) {
    var pl = q('polyline', el) || q('line', el);
    if (pl && pl.getTotalLength) {
      try {
        var len = pl.getTotalLength();
        if (len > 0) {
          pl.style.strokeDasharray = len + ' ' + len;
          pl.style.strokeDashoffset = len;
          void pl.getBoundingClientRect();
          pl.style.transition = 'stroke-dashoffset 320ms linear';
          pl.style.strokeDashoffset = '0';
          return;
        }
      } catch (err) { /* 算不出长度就直接显示 */ }
    }
    el.style.opacity = '0';
    void el.getBoundingClientRect();
    el.style.transition = 'opacity 240ms ease';
    el.style.opacity = '1';
  }

  var _liveToastAt = 0;

  /* 收到 patch 增量：删 / 改 / 加就地打到画布上，不重载整份文档 */
  function livePatch(ev) {
    if (!S.doc || !D.nodesEl) return;
    if (ev.version && S.doc.version === ev.version) return;   // 同一版会从「全站 + 本档」两条 SSE 各来一次，只应用一次
    if (ev.big) { liveAllReload(S.doc.id); return; }        // 一次改太多就整份拉一遍
    var added = ev.added || [], updated = ev.updated || [], deleted = ev.deleted || [];
    if (!added.length && !updated.length && !deleted.length) return;
    var _have = {};
    (S.doc.nodes || []).forEach(function (n) { _have[n.id] = 1; });
    added = added.filter(function (n) { return n && n.id && !_have[n.id]; });
    if (RP.on) rpStop();
    var ds = {}, us = {};
    deleted.forEach(function (id) { ds[id] = 1; });
    updated.forEach(function (n) { if (n && n.id) us[n.id] = n; });
    var out = [];
    (S.doc.nodes || []).forEach(function (n) {
      if (ds[n.id]) return;
      out.push(us[n.id] || n);
    });
    added.forEach(function (n) { if (n && n.id) out.push(n); });
    S.doc.nodes = out;
    if (ev.version) S.doc.version = ev.version;
    if (typeof renderNodes === 'function') renderNodes();
  }

  function liveAppend(nodes) {
    if (!S.doc || !D.nodesEl) return;
    var have = {};
    (S.doc.nodes || []).forEach(function (n) { have[n.id] = 1; });
    var fresh = (nodes || []).filter(function (n) { return n && n.id && !have[n.id]; });
    if (!fresh.length) return;
    if (RP.on) rpStop();
    if (D.bulk && typeof renderNodes === 'function') {   // 大文档走 canvas 快渲染：加进节点表后整幅重画（比 DOM 追加快得多）
      S.doc.nodes = (S.doc.nodes || []).concat(fresh);
      renderNodes();
      return;
    }
    S.doc.nodes = (S.doc.nodes || []).concat(fresh);
    D.nodesEl.insertAdjacentHTML('beforeend', fresh.map(nodeHtml).join(''));
    var els = qa('.ds-node', D.nodesEl).slice(-fresh.length);
    els.forEach(function (el) { el.classList.add('ds-live-in'); drawIn(el); });
    renderStatus();
    // toast 节流：逐笔 0.09s 一笔时不能每笔都弹（67 笔会刷屏 7 秒），最多 1.2 秒一条
    var _now = Date.now();
    if (_now - _liveToastAt > 1200) {
      _liveToastAt = _now;
      toast('直播落笔 +' + fresh.length + ' 笔（共 ' + S.doc.nodes.length + '）');
    }
  }

  function startReplay() {
    rpStop();
    // 大文档（LINE 走 canvas 快渲染，DOM 里没有 .ds-node）→ 回放直接在 canvas 上一笔一笔画
    if (D.bulk && D.bulk.lines && D.bulk.lines.length) {
      RP.canvas = true;
      RP.els = [];
      RP.total = D.bulk.lines.length; RP.idx = 0;
      RP.on = true; RP.paused = false; RP.speed = 1;
      D.bulk.ctx.clearRect(0, 0, D.bulk.cv.width, D.bulk.cv.height);
      rpBuildBar();
      rpSyncBar();
      rpStep();
      return;
    }
    RP.canvas = false;
    var els = qa('.ds-node', D.nodesEl);
    if (!els.length) { toast('这张稿还没有可回放的节点'); return; }
    RP.els = els; RP.total = els.length; RP.idx = 0;
    RP.on = true; RP.paused = false; RP.speed = 1;
    D.nodesEl.classList.add('ds-rp-on');
    els.forEach(function (el) { el.classList.add('ds-rp-hide'); });
    rpBuildBar();
    rpSyncBar();
    rpStep();
  }

  window.closeDesignStudio = function () {
    try {
      if (D.root) D.root.style.display = 'none';
      document.documentElement.classList.remove('ds-open');
      return true;
    } catch (err) {
      if (window.console && console.error) console.error('[design_studio] 关闭失败', err);
      return false;
    }
  };

  window.designStudio = window.designStudio || {
    open: function () { return window.openDesignStudio(); },
    close: function () { return window.closeDesignStudio(); },
    version: '1.0.0',
    state: function () { return S; }
  };

  // 如果页面里自带 #ds-root（或调用方已经打开了设计台），自动初始化
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      if (document.getElementById('ds-root')) boot();
    });
  } else if (document.getElementById('ds-root')) {
    boot();
  }

  // 深链：地址带 #design 时自动打开设计台（方便直接分享/收藏入口）
  function openFromHash() {
    var h = window.location.hash || '';
    if (h.toLowerCase().indexOf('#design') === 0) {
      window.openDesignStudio();
      var m = /[?&]doc=([^&]+)/.exec(h);
      if (m) openDocById(decodeURIComponent(m[1]));
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', openFromHash);
  } else {
    openFromHash();
  }
  window.addEventListener('hashchange', openFromHash);
})();
