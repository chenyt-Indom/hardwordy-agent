/* 沙箱画布（Sandbox Canvas）—— 实时看 AI 做事的一笔一画
 * ---------------------------------------------------------------------------
 * 2026-12-19 用户要求：
 *   「沙箱画布，能够在预览里实时看一笔一画的全过程，可以选择进入与退出看」
 *   补充：所有任务都要（写文档 / 画图 / 查资料…）；聊天区里嵌一块小画布，
 *         点一下放大（卡片 / 全屏可自选）；「进入沙箱」进去，点「退出」或 Esc 回来；
 *         实时看 + 事后重播都要；过程可导出录像，带开关。
 * 2026-12-19 追加（用户要求）：
 *   · 浮层只有两种形态：全屏 / 卡片（不再有半屏）；
 *   · 实时显示「成品预览」（工具产出的文档 / 图片 / 代码，浮层里实时刷新）；
 *   · 模型犯错的步骤画布上标红（红圈 + 红色标题 + 原因）；
 *   · 一轮结束把全过程（含标红步骤及原因）POST /api/sandbox/record → RSI 账本 + 教训库。
 * 2026-12-21 追加（用户要求）：
 *   · 时间线上的圆点可以点：从图标处展开这一步的详细过程（正文逐字流式写出），再点一次收回；
 *     展开高度计入布局（后面的步骤整体下移，不重叠），有子智能体分支时卡片不压分支泳道。
 *
 * 做法：
 *   · 一轮对话开始时在聊天区挂一块小画布（canvas），每来一个过程事件就落一笔：
 *       思考 💭 / 调工具 🔧 / 拿到结果 📦 / 写文件 📝 / 作答 💬 / 状态 ⏳ / 出错 ⚠️
 *   · 每一笔有落笔动画（线从上一个节点描过来 + 笔尖光点 + 节点弹出）
 *   · 「进入沙箱 ⤢」→ 浮层（半屏 / 全屏可切换），Esc 或「✕ 退出」回来
 *   · 结束后可「⏮ 重播」（0.5×~4×、暂停/继续）；实时进行时也能进去看
 *   · 「⏺ 自动录像」开关：开着就边跑边录（MediaRecorder + canvas.captureStream），
 *     「⬇ 导出录像」下载 webm；关着也能导出（按回放重新渲染一遍再录）
 *
 * 对外（app.js 里调）：
 *   window.Sandbox.begin(promptText)            一轮开始
 *   window.Sandbox.event({kind,label,text})     过程事件
 *   window.Sandbox.ui(uiObj)                    后端 ui 事件 → 过程事件
 *   window.Sandbox.cards(cardsArr)              工具结果卡片
 *   window.Sandbox.end()                        一轮结束
 *   window.Sandbox.open(timeline?)              打开浮层（看当前或上一次）
 */
(function () {
  "use strict";

  var LS_REC = "sbx_auto_rec";     // 自动录像开关（"1" / "0"）
  var LS_LAST = "sbx_last_tl";     // 最近一次时间线（刷新后还能重播）
  var STEP_MS = 520;               // 回放时每一步的间隔
  var DUR_LIVE = 560;              // 实时落笔动画时长
  var DUR_MINI = 420;

  var KINDS = {
    think:  { ico: "💭", name: "思考",     color: "#6366f1" },
    tool:   { ico: "🔧", name: "调用工具", color: "#059669" },
    result: { ico: "📦", name: "拿到结果", color: "#d97706" },
    write:  { ico: "📝", name: "写入",     color: "#9333ea" },
    answer: { ico: "💬", name: "作答",     color: "#2563eb" },
    status: { ico: "⏳", name: "状态",     color: "#64748b" },
    error:  { ico: "⚠️", name: "出错",     color: "#dc2626" }
  };

  var S = {
    tl: null,            // 当前这一轮的时间线
    mini: null,          // 聊天区小画布 {el, cv, ctx, st, cap}
    ov: null,            // 浮层 {mask, panel, cv, ctx, ...}
    ovTl: null,
    selSub: null,        // 列表里展开的那个子智能体 id（画布上高亮它的分支）
    pickKey: "",         // 用户在「横向切换条」里手动选中的那件成品（空 = 自动跟最新）
    subsOpen: true,      // ★ 2026-12-21：子智能体协同区是否展开（点标题可折叠）
    // ★ 2026-12-26（用户要求）：画布上的「分工表（分支树）」可折叠 / 可拖动（不挤压变形）
    branchFold: false,   // true = 收起成一个小条（点它展开）
    branchOff: { x: 0, y: 0 },   // 拖动偏移（只平移，卡片尺寸不变）
    // ★ 2026-12-21（用户要求）：右侧「半屏」—— 像终端一样随时可折叠 / 展开；
    //   两个页签共用这块地方：🧩 产物（成品实时预览）｜👥 智能体（每一步 + 思考过程）
    dock: { open: true, tab: "art", sel: null },
    ovState: null,       // {replay, clock, playing, speed, scroll}
    raf: 0, lastFrame: 0,
    rec: null, recChunks: [], recCtx: null, recTl: null, recSt: null,
    lastBlob: null, lastBlobTl: null
  };

  function toast(msg) {
    try { if (window.__toast) window.__toast(msg); else console.log("[sbx]", msg); } catch (e) {}
  }
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  function ease(p) { return 1 - Math.pow(1 - p, 3); }
  function fmtTime(ms) {
    var s = Math.max(0, Math.round((ms || 0) / 1000));
    return s < 60 ? (s + "s") : (Math.floor(s / 60) + "m" + (s % 60) + "s");
  }
  function hexA(hex, a) {
    var h = String(hex || "#64748b").replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    if (isNaN(n)) return "rgba(100,116,139," + a + ")";
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  }

  // ---------------------------------------------------------------- 样式（一次性注入）
  (function injectStyle() {
    if (document.getElementById("sbxStyle")) return;
    var st = document.createElement("style");
    st.id = "sbxStyle";
    st.textContent = [
      /* 聊天区小画布 */
      ".sbx-mini{flex:0 0 auto;margin:10px 0 4px;border:1px solid #e2e8f0;border-radius:12px;background:#fbf9f3;overflow:hidden;box-shadow:0 1px 3px rgba(15,23,42,.05)}",
      ".sbx-mhd{display:flex;align-items:center;gap:6px;padding:5px 10px;font-size:12.5px;color:#334155;background:#f1f5f9;border-bottom:1px solid #e2e8f0}",
      ".sbx-mhd b{font-weight:700}",
      ".sbx-grow{flex:1 1 auto}",
      ".sbx-dot{width:8px;height:8px;border-radius:50%;background:#22c55e;display:inline-block;flex:none;box-shadow:0 0 0 3px rgba(34,197,94,.18);animation:sbxPulse 1.2s infinite}",
      ".sbx-dot.off{background:#94a3b8;box-shadow:none;animation:none}",
      "@keyframes sbxPulse{0%,100%{opacity:1}50%{opacity:.45}}",
      ".sbx-mst{font-size:11.5px;color:#64748b}",
      ".sbx-enter{margin-left:auto;border:1px solid #a5b4fc;color:#4338ca;background:#eef2ff;border-radius:8px;padding:2px 10px;font-size:12px;cursor:pointer;flex:none}",
      ".sbx-enter:hover{background:#e0e7ff}",
      ".sbx-mcv{display:block;width:100%;height:96px;cursor:pointer}",
      ".sbx-mcap{padding:4px 10px 6px;font-size:12px;color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-top:1px dashed #e2e8f0}",
      /* 浮层（全屏 / 半屏） */
      ".sbx-ov{position:fixed;inset:0;z-index:9999;background:rgba(15,23,42,.45);display:flex;align-items:center;justify-content:center}",
      ".sbx-ov[hidden]{display:none}",
      ".sbx-ov.card{align-items:flex-end;justify-content:flex-end;padding:16px}",
      ".sbx-panel{width:min(1180px,94vw);height:min(780px,90vh);background:#fbf9f3;border-radius:16px;box-shadow:0 24px 70px rgba(0,0,0,.38);display:flex;flex-direction:column;overflow:hidden}",
        ".sbx-ov.card .sbx-panel{width:min(720px,92vw);height:min(540px,82vh);border-radius:16px}",
        /* ★ 2026-12-20：卡片模式里成品预览不再把画布顶没 —— 预览最多 40%，画布保底 170px */
        ".sbx-ov.card .sbx-prev{max-height:40%;display:flex;flex-direction:column;overflow:hidden}",
        ".sbx-ov.card .sbx-word{height:auto;flex:1 1 auto;min-height:120px}",
        ".sbx-ov.card .sbx-prev-x{flex:1 1 auto;overflow:auto;max-height:none}",
        ".sbx-ov.card .sbx-body{min-height:170px}",
        ".sbx-prev-err{padding:8px 10px;color:#b91c1c;background:#fef2f2;border:1px solid #fecaca;border-radius:8px;font-size:12px;line-height:1.6;word-break:break-all}",
       /* ★ 2026-12-20：全屏改成「左画布 / 右成品预览」两栏，不再上下堆着挤 */
       ".sbx-ov.full .sbx-panel{width:100vw;height:100vh;border-radius:0;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,42%);grid-template-rows:auto auto minmax(0,1fr) auto;grid-template-areas:'hd hd' 'subs prev' 'body prev' 'foot foot'}",
       ".sbx-ov.full .sbx-panel:not(.has-prev){grid-template-columns:minmax(0,1fr);grid-template-areas:'hd hd' 'subs subs' 'body body' 'foot foot'}",
       ".sbx-ov.full .sbx-hd{grid-area:hd}",
       ".sbx-ov.full .sbx-subs{grid-area:subs}",
       ".sbx-ov.full .sbx-body{grid-area:body}",
       ".sbx-ov.full .sbx-prev{grid-area:prev;max-height:none;border-top:0;border-left:1px solid #e2e8f0;display:flex;flex-direction:column;overflow:hidden}",
       ".sbx-ov.full .sbx-prev[hidden]{display:none}",
       ".sbx-ov.full .sbx-foot{grid-area:foot}",
       ".sbx-ov.full .sbx-word{flex:1 1 auto;height:auto;min-height:0}",
       ".sbx-ov.full .sbx-prev-x{max-height:none;flex:1 1 auto;overflow:auto}",
       ".sbx-ov.full .sbx-prev img{max-height:100%;object-fit:contain}",
        ".sbx-prev{flex:none;max-height:52%;border-top:1px solid #e2e8f0;background:#fff;padding:0;font-size:12.5px;color:#334155;display:flex;flex-direction:column;overflow:hidden}",
       ".sbx-prev[hidden]{display:none}",
        /* ★ 2026-12-21：WorkBuddy 式产物栏 —— 标题「产物 (N)」+ 上方一行横向可滚动切换条 */
        ".sbx-prev-hd{display:flex;align-items:center;gap:6px;margin-bottom:5px;flex:none}",
        ".sbx-prev-t{font-weight:700;color:#0f172a;font-size:13px;white-space:nowrap}",
        ".sbx-prev-cur{flex:1 1 auto;min-width:0;font-size:11.5px;color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
        ".sbx-artstrip{display:flex;gap:6px;overflow-x:auto;overflow-y:hidden;white-space:nowrap;padding:1px 0 6px;margin-bottom:4px;flex:none;scrollbar-width:thin}",
        ".sbx-achip{flex:none;display:inline-flex;align-items:center;gap:4px;max-width:200px;padding:3px 9px;border:1px solid #e2e8f0;border-radius:8px;background:#fff;color:#334155;font-size:12px;line-height:1.5;cursor:pointer}",
        ".sbx-achip:hover{border-color:#a5b4fc;background:#f5f7ff}",
        ".sbx-achip.on{border-color:#6366f1;background:#eef2ff;color:#3730a3;font-weight:700}",
        ".sbx-achip i{font-style:normal;flex:none}",
        ".sbx-achip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
       /* ★ 2026-12-20：成品「撤回上一版 / 改一改」—— 不满意能退回上一版再让 AI 改 */
       ".sbx-prev-bar{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:0 0 6px}",
       ".sbx-prev-tip{font-size:11px;color:#94a3b8}",
       ".sbx-prev img{max-width:100%;max-height:180px;border-radius:8px;display:block}",
       ".sbx-prev-x{white-space:pre-wrap;font-family:Consolas,monospace;font-size:11.5px;color:#475569;max-height:110px;overflow:auto}",
       /* ★ 2026-12-20：成品真实排版预览（iframe：Word / PPT / Excel） */
       ".sbx-word{display:block;width:100%;height:300px;border:0;border-radius:6px;background:#e6e9ee}",
      ".sbx-pbar{height:4px;border-radius:2px;background:#e2e8f0;margin:3px 0;overflow:hidden}",
      ".sbx-pbar i{display:block;height:100%;border-radius:2px;background:#6366f1;transition:width .3s}",
      ".sbx-pbar i.ok{background:#22c55e}",
      ".sbx-pbar i.err{background:#dc2626}",
      ".sbx-steps{max-height:78px;overflow:auto;font-size:11px;line-height:1.5;color:#475569;border-top:1px dashed #e2e8f0;padding-top:3px;margin-top:2px}",
      ".sbx-step{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
      ".sbx-step.cur{color:#4338ca;font-weight:700}",
      ".sbx-step.err{color:#dc2626}",
      ".sbx-step.ok{color:#64748b}",
      ".sbx-hd{display:flex;align-items:center;gap:7px;padding:8px 14px;background:#fff;border-bottom:1px solid #e2e8f0;font-size:13px;flex-wrap:wrap;flex:none}",
      ".sbx-ttl{font-size:14px;white-space:nowrap}",
       ".sbx-sub{color:#64748b;font-size:12px;max-width:18vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
      ".sbx-btn{border:1px solid #cbd5e1;background:#fff;color:#334155;border-radius:8px;padding:3px 9px;font-size:12px;cursor:pointer;line-height:1.5;white-space:nowrap;flex:none}",
      ".sbx-btn:hover{background:#f1f5f9}",
      ".sbx-btn:disabled{opacity:.42;cursor:default}",
      /* ⚠️ style.css 里有全局 select{width:100%} —— 不压掉的话这个下拉会独占一整行 */
      ".sbx-sel{padding:2px 4px;width:auto;flex:none}",
      ".sbx-chk{display:inline-flex;align-items:center;gap:3px;cursor:pointer}",
      ".sbx-chk input{margin:0}",
      ".sbx-x{color:#b91c1c;border-color:#fecaca;background:#fef2f2}",
      ".sbx-x:hover{background:#fee2e2}",
      ".sbx-body{flex:1 1 auto;position:relative;min-height:0}",
      ".sbx-cv{display:block;width:100%;height:100%}",
      ".sbx-foot{padding:4px 14px;font-size:11.5px;color:#94a3b8;background:#fff;border-top:1px solid #e2e8f0;flex:none}",
       /* ★ 2026-12-20：子智能体「列表」+ 点击展开详情（原来是横排卡片） */
        /* ★ 2026-12-21：协同区改成可折叠 —— 整块用 grid 0fr/1fr 过渡，行内详情同样做高度动画 */
        ".sbx-subs{flex:none;display:block;padding:2px 12px 4px;background:#f8fafc;border-bottom:1px solid #e2e8f0}",
        ".sbx-subs[hidden]{display:none}",
        ".sbx-slhd{display:flex;align-items:center;gap:6px;padding:3px 4px;font-size:11.5px;font-weight:700;color:#334155;cursor:pointer;user-select:none;border-radius:6px}",
        ".sbx-slhd:hover{background:#eef2ff}",
        ".sbx-scaret{flex:none;display:inline-block;width:10px;font-size:10px;color:#64748b;transition:transform .28s cubic-bezier(.4,0,.2,1)}",
        ".sbx-subs.fold .sbx-scaret{transform:rotate(-90deg)}",
        ".sbx-slbody{display:grid;grid-template-rows:1fr;opacity:1;overflow:hidden;transition:grid-template-rows .3s cubic-bezier(.4,0,.2,1),opacity .24s ease}",
        ".sbx-subs.fold .sbx-slbody{grid-template-rows:0fr;opacity:0}",
         /* ★ 2026-12-21：改成 flex 换行（原来 grid 在展开一张卡时行高不跟着长 → 下面两张卡会压住详情） */
         ".sbx-slinner{min-height:0;max-height:200px;overflow:auto;padding:3px 2px 4px;display:flex;flex-wrap:wrap;gap:6px;align-items:flex-start}",
         ".sbx-sitem{flex:1 1 210px;overflow:hidden;min-width:0;border-radius:10px}",
        ".sbx-sdet{display:grid;grid-template-rows:0fr;overflow:hidden;transition:grid-template-rows .28s cubic-bezier(.4,0,.2,1)}",
        ".sbx-sitem.open .sbx-sdet{grid-template-rows:1fr}",
        ".sbx-sdetin{min-height:0;overflow:hidden}",
        ".sbx-siss{flex:none;padding:0 5px;border-radius:6px;background:#fee2e2;color:#b91c1c;font-size:10px;font-weight:700;white-space:nowrap}",
       ".sbx-slst{font-weight:400;color:#64748b}",
       ".sbx-sltip{margin-left:auto;font-weight:400;font-size:11px;color:#94a3b8}",
       ".sbx-srow{display:grid;grid-template-columns:auto minmax(0,1fr) auto;grid-template-areas:'ava info car' 'bar bar bar' 'meta meta meta';align-items:center;gap:5px 8px;padding:7px 9px;border:1px solid #e2e8f0;border-radius:10px;background:#fff;cursor:pointer;font-size:12px;line-height:1.4;box-shadow:0 1px 2px rgba(15,23,42,.04);transition:border-color .18s,background .18s,box-shadow .18s}",
       ".sbx-srow:hover{border-color:#a5b4fc;background:#f8f9ff;box-shadow:0 3px 10px rgba(99,102,241,.14)}",
        ".sbx-sava{grid-area:ava;width:30px;height:30px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:700;color:#fff;background:linear-gradient(135deg,#94a3b8,#cbd5e1);flex:none}",
        ".sbx-srow.run .sbx-sava{background:linear-gradient(135deg,#6366f1,#818cf8)}",
        ".sbx-srow.ok .sbx-sava{background:linear-gradient(135deg,#16a34a,#4ade80)}",
        ".sbx-srow.err .sbx-sava{background:linear-gradient(135deg,#dc2626,#f87171)}",
        ".sbx-sinfo{grid-area:info;min-width:0;display:flex;flex-direction:column;gap:2px}",
        ".sbx-snmline{display:flex;align-items:center;gap:4px;min-width:0}",
        ".sbx-sroles{display:flex;align-items:center;gap:5px;flex-wrap:wrap;min-width:0}",
".sbx-srow.ok{border-color:#bbf7d0;background:#fbfffc}",
        ".sbx-srow.err{border-color:#fecaca;background:#fff8f8}",
        ".sbx-srow.open{border-color:#818cf8;background:#f3f5ff;box-shadow:0 3px 12px rgba(99,102,241,.2)}",
        ".sbx-sic{flex:none;width:12px;font-size:10px;text-align:center}",
        ".sbx-sname{flex:0 1 auto;min-width:0;font-weight:700;color:#1e293b;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
        ".sbx-seid{flex:none;padding:0 4px;border-radius:5px;background:#e0f2fe;color:#0369a1;font-size:9.5px;font-weight:700;letter-spacing:.2px;white-space:nowrap}",
        ".sbx-srole{flex:none;padding:0 5px;border-radius:6px;background:#eef2ff;color:#4f46e5;font-size:10px;font-weight:600;white-space:nowrap}",
       ".sbx-spbar{grid-area:bar;height:4px;border-radius:2px;background:#e2e8f0;overflow:hidden}",
       ".sbx-spbar i{display:block;height:100%;border-radius:2px;background:#6366f1;transition:width .3s}",
       ".sbx-spbar i.ok{background:#22c55e}",
       ".sbx-spbar i.err{background:#dc2626}",
       ".sbx-smeta{grid-area:meta;font-size:10.5px;color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
       ".sbx-scar{grid-area:car;align-self:start;font-size:11px;color:#64748b}",
         ".sbx-sitem.open{flex-basis:100%}",
        ".sbx-sitem.open .sbx-srow{border-bottom-left-radius:0;border-bottom-right-radius:0}",
        ".sbx-sdetin{margin:0;padding:6px 10px 8px;border:1px solid #c7d2fe;border-top:0;border-radius:0 0 10px 10px;background:#fff;font-size:11.5px;color:#334155;max-height:190px;overflow:auto}",
        ".sbx-sdmeta{margin-bottom:4px;color:#64748b}",
        /* ★ 2026-12-21：质检未通过时逐条列出「谁 / 问题 / 建议」 */
        ".sbx-sdrev{margin:5px 0;padding:5px 7px;border-radius:8px;background:#fef2f2;border:1px solid #fecaca}",
        ".sbx-sdrev.ok{background:#f0fdf4;border-color:#bbf7d0}",
        ".sbx-sdrvh{font-weight:700;color:#b91c1c;margin-bottom:3px}",
        ".sbx-sdrev.ok .sbx-sdrvh{color:#15803d}",
        ".sbx-sdri{padding:3px 0;border-top:1px dashed #fecaca;word-break:break-word}",
        ".sbx-sdri:first-of-type{border-top:0}",
        ".sbx-sdrwho{display:inline-block;margin-right:4px;padding:0 5px;border-radius:5px;background:#fee2e2;color:#991b1b;font-size:10.5px;font-weight:700}",
        ".sbx-sdrp{color:#7f1d1d}",
        ".sbx-sdrf{display:block;margin-top:1px;color:#475569}",
       ".sbx-sdstep{padding:1px 0;white-space:normal;word-break:break-word}",
       ".sbx-sdstep b{margin-right:4px;font-weight:400;color:#94a3b8}",
       ".sbx-sdstep.err{color:#dc2626}",
       ".sbx-sdans,.sbx-sderr{margin-top:5px;padding-top:4px;border-top:1px dashed #e2e8f0;white-space:pre-wrap;word-break:break-word}",
       ".sbx-sderr{color:#b91c1c}",
       ".sbx-sdans b,.sbx-sderr b{display:block;margin-bottom:2px;font-size:11px;color:#64748b}",
       /* 卡片模式地方小：列表 / 详情再压矮一点，别把画布和预览挤没了 */
         ".sbx-ov.card .sbx-slinner{max-height:118px}",
         ".sbx-ov.card .sbx-sitem{flex-basis:168px}",
        ".sbx-ov.card .sbx-sdetin{max-height:120px}",
        /* ★ 2026-12-21：右侧半屏（产物 / 智能体共用）—— 页签 + 可滚主体 + 空态 */
        ".sbx-docktabs{display:flex;align-items:flex-end;gap:4px;padding:6px 10px 0;background:#fff;border-bottom:1px solid #e2e8f0;flex:none}",
        ".sbx-dtab{border:1px solid transparent;border-bottom:0;background:transparent;color:#64748b;font-size:12px;font-weight:700;padding:4px 10px;border-radius:8px 8px 0 0;cursor:pointer;line-height:1.5;white-space:nowrap}",
        ".sbx-dtab:hover{background:#f1f5f9;color:#334155}",
        ".sbx-dtab.on{background:#eef2ff;color:#3730a3;border-color:#c7d2fe}",
        ".sbx-dtab-close{margin-left:auto;border:1px solid #cbd5e1;background:#fff;color:#334155;border-radius:8px;padding:2px 8px;font-size:11.5px;cursor:pointer;margin-bottom:4px;flex:none}",
        ".sbx-dtab-close:hover{background:#f1f5f9}",
         ".sbx-dockbody{flex:1 1 auto;min-height:0;overflow:auto;padding:8px 12px}",
         /* ★ 2026-12-27（用户反馈：渲染窗口只占一半）—— 文档预览时 dockbody 改成竖向 flex，
            让 iframe 撑满剩下全部高度（之前 .sbx-word 固定 height:300px，下面空一大片） */
         ".sbx-dockbody.artdoc{display:flex;flex-direction:column;overflow:hidden}",
         ".sbx-dockbody.artdoc>*{flex:none}",
         ".sbx-dockbody.artdoc>.sbx-word{flex:1 1 auto;height:auto;min-height:0}",
        ".sbx-empty{padding:18px 10px;color:#94a3b8;font-size:12.5px;line-height:1.8;text-align:center}",
        /* 智能体名单（侧栏里）：一行一张卡 */
        ".sbx-dsub{display:flex;gap:8px;align-items:center;padding:8px 10px;border:1px solid #e2e8f0;border-radius:10px;background:#fff;margin-bottom:6px;cursor:pointer;transition:border-color .18s,background .18s,box-shadow .18s}",
        ".sbx-dsub:hover{border-color:#a5b4fc;background:#f8f9ff;box-shadow:0 3px 10px rgba(99,102,241,.14)}",
        ".sbx-dsub.run{border-left:4px solid #6366f1}",
        ".sbx-dsub.ok{border-left:4px solid #16a34a}",
        ".sbx-dsub.err{border-left:4px solid #dc2626}",
        ".sbx-dsub .sbx-sava{width:34px;height:34px;font-size:14px;flex:none}",
        ".sbx-dsub-info{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;gap:2px}",
        ".sbx-dsub-nm{display:flex;align-items:center;gap:5px;font-weight:700;color:#1e293b;font-size:13px;min-width:0}",
        ".sbx-dsub-last{display:block;font-size:11.5px;color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
        ".sbx-dsub-meta{display:block;font-size:11px;color:#94a3b8;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
        ".sbx-dsub .sbx-spbar{display:block;height:4px;border-radius:2px;background:#e2e8f0;overflow:hidden}",
        ".sbx-dsub .sbx-scar{flex:none;color:#94a3b8;font-size:13px}",
        /* 智能体详情：头部 + 任务 + 每一步（可折叠，带高度过渡动画） */
        ".sbx-dhd{display:flex;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap}",
        ".sbx-dback{border:1px solid #cbd5e1;background:#fff;color:#334155;border-radius:8px;padding:2px 8px;font-size:11.5px;cursor:pointer;flex:none}",
        ".sbx-dback:hover{background:#f1f5f9}",
        ".sbx-dtask{font-size:11.5px;color:#475569;background:#f8fafc;border:1px dashed #cbd5e1;border-radius:8px;padding:5px 8px;margin-bottom:6px;white-space:pre-wrap;word-break:break-word;max-height:90px;overflow:auto}",
        ".sbx-dstep{border:1px solid #e2e8f0;border-radius:8px;background:#fff;margin-bottom:5px;overflow:hidden}",
        ".sbx-dstep-hd{display:flex;align-items:center;gap:5px;padding:5px 8px;cursor:pointer;font-size:12px;color:#334155;user-select:none}",
        ".sbx-dstep-hd:hover{background:#f8f9ff}",
        ".sbx-dstep-n{color:#94a3b8;font-size:11px;flex:none}",
        ".sbx-dstep-tx{flex:1 1 auto;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
        ".sbx-dstep-tm{flex:none;color:#94a3b8;font-size:10.5px}",
        ".sbx-dstep-car{flex:none;color:#94a3b8;font-size:10px;transition:transform .26s cubic-bezier(.4,0,.2,1)}",
        ".sbx-dstep.open .sbx-dstep-car{transform:rotate(90deg)}",
        ".sbx-dstep-bd{display:grid;grid-template-rows:0fr;transition:grid-template-rows .26s cubic-bezier(.4,0,.2,1)}",
        ".sbx-dstep.open .sbx-dstep-bd{grid-template-rows:1fr}",
        ".sbx-dstep-in{min-height:0;overflow:hidden}",
        ".sbx-dstep-txt{padding:6px 8px 8px;font-size:11.5px;color:#334155;white-space:pre-wrap;word-break:break-word;border-top:1px dashed #e2e8f0;max-height:240px;overflow:auto}",
        ".sbx-dstep-thk{margin:6px 8px 8px;padding:6px 8px;border-radius:8px;background:#f5f3ff;border:1px solid #ddd6fe;color:#4c1d95;font-size:11.5px;line-height:1.7;white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto}",
        ".sbx-dstep.think{border-color:#ddd6fe;background:#faf9ff}",
        ".sbx-dstep.err{border-color:#fecaca;background:#fff8f8}",
         ".sbx-dstep.tool{border-color:#c7d2fe}",
         ".sbx-dstep.done{border-color:#86efac;background:#f6fef9}",
         ".sbx-sdstep.done{color:#15803d}",
         ".sbx-ov.card .sbx-dockbody{padding:6px 8px}",
         /* ★ 2026-12-21：协作室（群聊）—— 成员条 + 气泡消息 + 底部输入 */
          ".sbx-room{display:flex;flex-direction:column;height:100%;min-height:0;box-sizing:border-box}",
          /* ★ 2026-12-23（分组调度）：协作室 = 分组列表 → 组详情 */
          ".sbx-rg-bar{display:flex;align-items:center;gap:8px;padding:2px 0 6px;flex:none}",
          ".sbx-rg-all{border:1px solid #cbd5e1;background:#fff;color:#334155;border-radius:8px;padding:2px 9px;font-size:11.5px;cursor:pointer;flex:none}",
          ".sbx-rg-all.on{background:#eef2ff;border-color:#a5b4fc;color:#4338ca;font-weight:700}",
          ".sbx-rg-cur{font-size:11px;color:#64748b;flex:1 1 auto;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
          ".sbx-rg-list{flex:1 1 auto;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:8px;padding:2px 0 8px}",
          ".sbx-rg-list[hidden]{display:none}",
           ".sbx-rg-card{display:block;width:100%;text-align:left;border:1px solid #e2e8f0;border-radius:10px;background:#fff;padding:8px 10px;font-family:inherit;box-sizing:border-box}",
           ".sbx-rg-card:hover{border-color:#a5b4fc;background:#f8f9ff}",
           /* ★ 2026-12-23：卡片可折叠（▾ 组员 展开每人实时状态 + doing） */
           ".sbx-rg-top{display:flex;align-items:flex-start;gap:6px}",
           ".sbx-rg-open{flex:1 1 auto;min-width:0;border:0;background:transparent;padding:0;text-align:left;cursor:pointer;font-family:inherit}",
           ".sbx-rg-fold{flex:none;border:1px solid #cbd5e1;background:#f8fafc;color:#475569;border-radius:6px;padding:1px 7px;font-size:10.5px;cursor:pointer;font-family:inherit;white-space:nowrap}",
           ".sbx-rg-fold:hover{border-color:#a5b4fc;color:#4338ca;background:#eef2ff}",
           ".sbx-rg-mems{margin-top:6px;padding-top:5px;border-top:1px dashed #e2e8f0;display:flex;flex-direction:column;gap:3px}",
           ".sbx-rg-mems[hidden]{display:none}",
           ".sbx-rg-mrow{display:flex;align-items:center;gap:5px;font-size:11px;color:#334155;min-width:0}",
           ".sbx-rg-mn{font-weight:700;white-space:nowrap;flex:none}",
           ".sbx-rg-card.folded .sbx-rg-avs{display:none}",
          ".sbx-rg-hd{display:flex;align-items:center;gap:6px;font-size:12.5px;color:#1e293b}",
          ".sbx-rg-lead{font-size:11px;color:#6366f1;background:#eef2ff;border-radius:5px;padding:0 5px}",
          ".sbx-rg-n{margin-left:auto;font-size:10.5px;color:#94a3b8}",
          ".sbx-rg-sum{margin-top:3px;font-size:11.5px;color:#475569}",
          ".sbx-rg-avs{display:flex;gap:3px;margin-top:5px}",
          ".sbx-rg-av{display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:50%;background:#6366f1;color:#fff;font-size:10px;font-weight:700}",
          ".sbx-rg-detail{flex:1 1 auto;min-height:0;display:flex;flex-direction:column}",
          ".sbx-rg-detail[hidden]{display:none}",
          ".sbx-rm-stt{font-size:9.5px;border-radius:999px;padding:0 5px;white-space:nowrap}",
          ".sbx-rm-stt.st-run{color:#166534;background:#dcfce7}",
          ".sbx-rm-stt.st-wait{color:#92400e;background:#fef3c7}",
          ".sbx-rm-stt.st-standby{color:#64748b;background:#f1f5f9}",
          ".sbx-rm-doing{font-size:10px;color:#475569;max-width:180px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
          ".sbx-rm-atall{border:1px dashed #a5b4fc;background:#eef2ff;color:#4338ca;cursor:pointer;font-family:inherit}",
          ".sbx-room-mem{display:flex;gap:6px;flex-wrap:wrap;padding:2px 0 8px;border-bottom:1px dashed #e2e8f0;flex:none}",
          ".sbx-rm-m{display:inline-flex;align-items:center;gap:4px;font-size:11px;color:#334155;background:#f1f5f9;border-radius:999px;padding:2px 8px 2px 2px}",
          ".sbx-rm-stby{font-size:9px;color:#94a3b8;margin-left:2px;white-space:nowrap}",
         ".sbx-rm-eid{color:#0369a1;font-weight:700}",
         ".sbx-rm-ava{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;background:#6366f1;color:#fff;font-size:11px;font-weight:700;flex:none}",
           ".sbx-room-meets{flex:none;max-height:34%;overflow:auto;padding:2px 0 6px}",
           ".sbx-room-msgs{flex:1 1 auto;min-height:80px;overflow:auto;padding:8px 2px}",
          ".sbx-rm-more{text-align:center;padding:2px 0 8px}",
         ".sbx-rm-msg{display:flex;gap:6px;margin-bottom:8px;align-items:flex-start}",
         ".sbx-rm-msg.me{flex-direction:row-reverse}",
         ".sbx-rm-msg.me .sbx-rm-hd{flex-direction:row-reverse}",
         ".sbx-rm-body{max-width:84%;min-width:0}",
         ".sbx-rm-hd{display:flex;align-items:center;gap:5px;font-size:11px;color:#64748b;margin-bottom:2px}",
         ".sbx-rm-hd b{color:#1e293b;font-size:11.5px}",
         ".sbx-rm-role{font-size:10px;color:#6366f1;background:#eef2ff;border-radius:5px;padding:0 5px}",
         ".sbx-rm-ts{color:#94a3b8;font-size:10px}",
         ".sbx-rm-bub{background:#f1f5f9;border-radius:4px 12px 12px 12px;padding:6px 9px;font-size:12px;line-height:1.65;color:#1e293b;white-space:pre-wrap;word-break:break-word}",
         ".sbx-rm-msg.me .sbx-rm-bub{background:#d9fdd3;border-radius:12px 4px 12px 12px}",
         ".sbx-rm-msg.k-plan .sbx-rm-bub{background:#eef2ff}",
          ".sbx-rm-msg.k-done .sbx-rm-bub{background:#f0fdf4}",
          /* ★ 2026-12-24（用户要求）：重要产出不折叠 —— 直接汇报完成结果 + 详细内容 */
          ".sbx-rm-msg.k-done .sbx-rm-bub,.sbx-rm-msg.k-summary .sbx-rm-bub{background:#ecfdf5;border-left:3px solid #16a34a}",
          ".sbx-rm-imp{display:inline-block;margin-left:6px;padding:0 6px;border-radius:6px;background:#fef3c7;color:#92400e;font-size:10.5px;font-weight:700}",
         ".sbx-rm-msg.k-error .sbx-rm-bub{background:#fef2f2;color:#991b1b}",
          ".sbx-rm-msg.k-review .sbx-rm-bub{background:#fffbeb}",
          ".sbx-rm-msg.k-think .sbx-rm-bub{background:#f5f3ff;color:#4c1d95;font-style:italic}",
           ".sbx-rm-msg.k-session .sbx-rm-bub{background:#f8fafc;color:#475569;font-size:11px}",
           /* ★ 2026-12-22：用户中途指令（在岗员工已偷听） */
           ".sbx-rm-msg.k-whisper .sbx-rm-bub{background:#ecfeff;color:#0e7490;font-weight:600}",
           /* ★ 2026-12-22：协作室实时流式 —— 完整指令 / 实时工作 / 实时监控 + 流式光标 */
           ".sbx-rm-msg.k-order .sbx-rm-bub{background:#eef2ff;border-left:3px solid #6366f1}",
           ".sbx-rm-msg.k-work .sbx-rm-bub{background:#f8fafc;color:#334155;font-family:'Consolas','Courier New',monospace;font-size:11.5px}",
           ".sbx-rm-msg.k-monitor .sbx-rm-bub{background:#f0f9ff;color:#075985;border:1px dashed #7dd3fc}",
           ".sbx-rm-msg.stream .sbx-rm-bub::after{content:'▍';margin-left:2px;color:#7c3aed;animation:sbxBlink 1s steps(2,start) infinite}",
           "@keyframes sbxBlink{to{visibility:hidden}}",
          /* ★ 2026-12-22：开会卡片 —— 可折叠，点开看详细发言（流式追加） */
          ".sbx-meet{margin:6px 0 10px;border:1px solid #c7d2fe;border-radius:10px;background:#f5f7ff;overflow:hidden}",
          ".sbx-meet-sum{cursor:pointer;list-style:none;padding:7px 10px;font-size:12px;font-weight:700;color:#3730a3;display:flex;flex-wrap:wrap;gap:6px;align-items:center}",
          ".sbx-meet-sum::-webkit-details-marker{display:none}",
          ".sbx-meet-sum:before{content:'▸';font-size:11px;color:#6366f1;transition:transform .15s}",
          ".sbx-meet[open] .sbx-meet-sum:before{transform:rotate(90deg)}",
          ".sbx-meet-n{font-weight:400;font-size:10.5px;color:#818cf8}",
          ".sbx-meet-body{padding:4px 10px 8px;border-top:1px dashed #c7d2fe;max-height:260px;overflow:auto}",
          ".sbx-meet-say{display:flex;gap:6px;margin:6px 0;align-items:flex-start;font-size:12px}",
          ".sbx-meet-say b{color:#1e293b;font-size:11.5px}",
          ".sbx-meet-tx{color:#334155;line-height:1.6;white-space:pre-wrap;word-break:break-word}",
          ".sbx-meet-say.end{background:#eef2ff;border-radius:6px;padding:4px 6px}",
         /* ★ 2026-12-21：点成员头像 @ 员工（可多选）+ @高亮 + 质检严谨度（多字体/多颜色） */
         ".sbx-rm-atbtn{border:1px solid #e2e8f0;cursor:pointer;font-family:inherit}",
         ".sbx-rm-atbtn:hover{background:#e0e7ff;border-color:#a5b4fc}",
          ".sbx-rm-at{color:#4338ca;font-weight:700;background:#eef2ff;border-radius:4px;padding:0 3px}",
          /* ★ 2026-12-23（用户要求）：每个智能体的「思考 / 动作」折叠成一块，点头像展开、再点收起 */
          ".sbx-proc{margin:0 0 8px;display:flex;flex-direction:column}",
          ".sbx-proc-hd{display:flex;align-items:center;gap:5px;font-size:11px;color:#64748b;min-height:24px}",
          ".sbx-proc-hd b{color:#1e293b;font-size:11.5px}",
          ".sbx-proc-ava{border:0;padding:0;cursor:pointer;font-family:inherit;transition:transform .15s,box-shadow .15s}",
          ".sbx-proc-ava:hover{transform:scale(1.12);box-shadow:0 0 0 3px rgba(99,102,241,.22)}",
          ".sbx-proc-sum{cursor:pointer;font-size:10.5px;color:#4f46e5;background:#eef2ff;border-radius:999px;padding:1px 8px}",
          ".sbx-proc-sum:hover{background:#e0e7ff}",
          ".sbx-proc-hint{font-size:10px;color:#94a3b8}",
          ".sbx-proc-body{display:grid;grid-template-rows:0fr;opacity:0;transition:grid-template-rows .22s ease,opacity .18s ease}",
          ".sbx-proc.open .sbx-proc-body{grid-template-rows:1fr;opacity:1}",
          ".sbx-proc-in{overflow:hidden;min-height:0}",
          ".sbx-proc-inner{padding:5px 0 2px 28px;border-left:2px solid #e0e7ff;margin-left:11px}",
          ".sbx-proc-inner .sbx-rm-msg{margin-bottom:5px}",
          ".sbx-proc-inner .sbx-rm-body{max-width:100%}",
          /* ★ 2026-12-23：老板消息上的 ✎ 改指令（卡片发出去就删，改已发指令走这里） */
          ".sbx-rm-ed{border:0;background:transparent;cursor:pointer;font-size:11px;color:#64748b;padding:0 3px;border-radius:4px}",
          ".sbx-rm-ed:hover{background:#e0e7ff;color:#4338ca}",
          ".sbx-rm-edtag{font-size:9.5px;color:#94a3b8;border:1px solid #e2e8f0;border-radius:4px;padding:0 4px}",
          ".sbx-rm-eta{width:100%;min-width:220px;box-sizing:border-box;border:1px solid #a5b4fc;border-radius:6px;padding:5px 7px;font:inherit;font-size:12px;min-height:54px;resize:vertical}",
          ".sbx-rm-edbar{display:flex;gap:6px;justify-content:flex-end;margin-top:4px}",
          ".sbx-rm-ok,.sbx-rm-cancel{border:1px solid #cbd5e1;background:#fff;border-radius:6px;padding:1px 8px;font-size:11px;cursor:pointer}",
          ".sbx-rm-ok{background:#4f46e5;color:#fff;border-color:#4f46e5}",
         ".sbx-rg-c{display:inline-block;margin-top:5px;font-size:11px;font-weight:700;border-radius:5px;padding:1px 6px;font-family:'Consolas','Courier New',monospace}",
         ".sbx-rg-c.hi{color:#166534;background:#dcfce7}",
         ".sbx-rg-c.mid{color:#92400e;background:#fef3c7}",
         ".sbx-rg-c.lo{color:#991b1b;background:#fee2e2}",
         ".sbx-rg-t{margin-top:3px;font-size:11px;color:#475569;font-style:italic;font-family:Georgia,'KaiTi',serif}",
         ".sbx-rg-nv{margin-top:4px;padding:4px 6px;border-left:3px solid #94a3b8;background:#f8fafc;font-size:11px;color:#64748b;font-style:italic;line-height:1.6}",
          ".sbx-room-in{display:flex;gap:6px;padding-top:6px;border-top:1px solid #e2e8f0;flex:none;align-items:center}",
          /* ★ 2026-12-25（用户要求）：协作室输入框的上传按钮 + 附件条（和主输入框一样） */
          ".sbx-room-ico{border:1px solid #e2e8f0;background:#f8fafc;border-radius:8px;padding:0 6px;font-size:13px;line-height:1;height:28px;cursor:pointer;flex:none}",
          ".sbx-room-ico:hover{background:#e0e7ff;border-color:#a5b4fc}",
          ".sbx-room-atts{max-height:78px;overflow:auto;padding:4px 0 2px;flex:none}",
          ".sbx-room-atts[hidden]{display:none}",
          ".sbx-room-atts .attachment{width:42px;height:42px}",
          ".sbx-room-atts .attachment.doc{width:auto;height:auto;min-height:30px}",
         ".sbx-room-inp{flex:1 1 auto;min-width:0;border:1px solid #cbd5e1;border-radius:8px;padding:6px 9px;font-size:12.5px;outline:none}",
         ".sbx-room-inp:focus{border-color:#818cf8;box-shadow:0 0 0 2px rgba(99,102,241,.15)}",
          ".sbx-room-send{border:0;background:#4f46e5;color:#fff;border-radius:8px;padding:6px 12px;font-size:12px;cursor:pointer;flex:none}",
          ".sbx-room-send:hover{background:#4338ca}",
          /* ★ 2026-12-24（用户要求）：有任务在跑时和主输入框一样变成红色「■ 终止」 */
          ".sbx-room-send.running{background:#dc2626}",
          ".sbx-room-send.running:hover{background:#b91c1c}",
         /* ★ 2026-12-21：协作室独立窗口（不用打开沙箱也能用） */
         ".sbx-roommodal{position:fixed;inset:0;z-index:9999;background:rgba(15,23,42,.45);display:flex;align-items:center;justify-content:center}",
         ".sbx-roommodal[hidden]{display:none}",
         ".sbx-roomwin{width:min(720px,94vw);height:min(680px,88vh);background:#fff;border-radius:14px;display:flex;flex-direction:column;padding:10px 12px;box-shadow:0 18px 60px rgba(0,0,0,.3)}",
         ".sbx-roomhd{display:flex;align-items:center;gap:8px;padding-bottom:8px;border-bottom:1px solid #e2e8f0;flex:none}",
         ".sbx-roomtip{font-size:11px;color:#64748b;flex:1 1 auto;min-width:0}",
         ".sbx-roomhost{flex:1 1 auto;min-height:0;display:flex;flex-direction:column}",
         ".sbx-roomhost>.sbx-room{flex:1 1 auto;min-height:0}",
       "@media (max-width:640px){.sbx-sub{display:none}.sbx-hd{padding:6px 8px;gap:4px}.sbx-btn{padding:2px 6px;font-size:11px}}"
    ].join("\n");
    (document.head || document.documentElement).appendChild(st);
  })();

  // ---------------------------------------------------------------- 画布基础
  function sizeCanvas(cv, ctx) {
    var d = Math.min(2, window.devicePixelRatio || 1);
    var w = Math.max(1, Math.round(cv.clientWidth || 600));
    var h = Math.max(1, Math.round(cv.clientHeight || 96));
    if (cv.width !== Math.round(w * d) || cv.height !== Math.round(h * d)) {
      cv.width = Math.round(w * d);
      cv.height = Math.round(h * d);
    }
    ctx.setTransform(d, 0, 0, d, 0, 0);
    return { w: w, h: h };
  }

  function bez(a, b, c, d, t) {
    var u = 1 - t, u2 = u * u, t2 = t * t;
    return {
      x: u2 * u * a.x + 3 * u2 * t * b.x + 3 * u * t2 * c.x + t2 * t * d.x,
      y: u2 * u * a.y + 3 * u2 * t * b.y + 3 * u * t2 * c.y + t2 * t * d.y
    };
  }

  function fitText(ctx, text, maxW) {
    text = String(text == null ? "" : text).replace(/\s+/g, " ").trim();
    if (!text) return "";
    if (ctx.measureText(text).width <= maxW) return text;
    var lo = 0, hi = text.length;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (ctx.measureText(text.slice(0, mid) + "…").width <= maxW) lo = mid; else hi = mid - 1;
    }
    return text.slice(0, lo) + "…";
  }

  // 分支里的文字来自子智能体（常带 markdown 记号），画布上要清掉 ** / ` / # 之类
  function cleanSubText(t) {
    return String(t == null ? "" : t)
      .replace(/\*\*|__|`{1,3}/g, "")
      .replace(/^\s*#{1,6}\s*/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  // 第 i 步的几何位置（mini：横向珠链；full：纵向蜿蜒）
  function geo(mode, W, H, i, yBase, gap, xf, ys) {
    if (mode === "mini") {
      var gp = gap || 58;
      return { x: 44 + i * gp, y: H * 0.5 - 6 + Math.sin(i * 0.85) * 8, r: 12, gap: gp };
    }
    var k = xf || 0.30;
    return {
      x: Math.round(W * k + Math.sin(i * 1.02) * Math.min(k < 0.2 ? 40 : 110, W * 0.08)),
      // ★ 2026-12-21：ys 是「计入展开高度后的每一步 y」（有步骤展开时后面的步骤整体下移）
      y: (ys && ys[i] != null) ? ys[i] : (yBase || 84) + i * 96,
      r: 22
    };
  }

  // ★ 2026-12-21（用户要求）：点时间线上的圆点 → 从图标处展开这一步的详细过程（流式逐字写出），
  //   再点一次收回；展开的高度计入布局（stepEx），上下步骤整体让位，绝不叠字。
  var P_PADX = 10, P_PADY = 8, P_META = 16, P_LH = 19, P_MAXL = 12;
  function panelH(nl) { return P_PADY * 2 + P_META + nl * P_LH; }
  function stepMaxW(W, i, xf, hasSubs) {
    var k = xf || 0.30;
    var x = Math.round(W * k + Math.sin(i * 1.02) * Math.min(k < 0.2 ? 40 : 110, W * 0.08));
    var tx = x + 42;
    // 有子智能体分支时，右边是「子智能体卡片区」（左缘 _sbBranchLeft(W)）—— 详情卡右缘要留出 10px，不压卡片
    return hasSubs ? Math.max(70, _sbBranchLeft(W) - tx - 10) : Math.max(140, W - tx - 40);
  }
  function stepDetailText(step) {
    var t = String(step.text || "").replace(/\s+/g, " ").trim();
    if (step.red) t = "原因：" + String(step.reason || t || "模型报错");
    if (!t) t = step.kind === "tool" ? ("调用工具 " + (step.label || "") + "（这一步没有更多文字）") : "（这一步没有更多文字）";
    return t;
  }
  function stepLines(ctx, step, maxW, maxLines) {
    var text = stepDetailText(step);
    // 换行结果按「文字 + 宽度」缓存（画布 725 宽和录像画布 960 宽各存一份，不互相顶掉）
    if (step._wt !== text || !step._wmap) { step._wt = text; step._wmap = {}; }
    if (step._wmap[maxW]) return step._wmap[maxW];
    ctx.font = "13px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
    var lines = [], line = "", i2;
    for (i2 = 0; i2 < text.length; i2++) {
      var ch = text.charAt(i2);
      if (line && ctx.measureText(line + ch).width > maxW) { lines.push(line); line = ch; }
      else line += ch;
    }
    if (line) lines.push(line);
    if (maxLines && lines.length > maxLines) {
      lines = lines.slice(0, maxLines);
      lines[maxLines - 1] = lines[maxLines - 1].slice(0, Math.max(1, lines[maxLines - 1].length - 1)) + "…";
    }
    step._wmap[maxW] = lines;
    return lines;
  }
  function drawStepPanel(ctx, W, H, g, step, idx, maxW, st) {
    var K = KINDS[step.kind] || KINDS.status;
    var an = step._anim || 0;
    if (an <= 0.004) return;
    var FONT = "'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
    var lines = stepLines(ctx, step, maxW, P_MAXL);
    var full = panelH(lines.length);
    var hCur = Math.max(2, full * ease(an));
    var w = maxW + P_PADX * 2;
    var x = g.x + 42 - P_PADX;
    var y = g.y + 32;

    ctx.save();
    ctx.globalAlpha = clamp(an * 1.4, 0, 1);
    // 从图标引出来的一条小连线（「从图标处展开」）
    ctx.strokeStyle = hexA(step.red ? "#dc2626" : K.color, 0.55);
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(g.x + g.r * 0.55, g.y + g.r * 0.75);
    ctx.lineTo(x + 16, y + 4);
    ctx.stroke();

    // 卡片
    rrect(ctx, x, y, w, hCur, 10);
    ctx.fillStyle = step.red ? "rgba(254,242,242,.97)" : "rgba(255,255,255,.97)";
    ctx.fill();
    ctx.strokeStyle = hexA(step.red ? "#dc2626" : K.color, 0.45);
    ctx.lineWidth = 1.2;
    ctx.stroke();

    // 内容（裁在卡片里，随高度平滑长出来）
    ctx.save();
    rrect(ctx, x, y, w, hCur, 10);
    ctx.clip();
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.font = "11px " + FONT;
    ctx.fillStyle = "#94a3b8";
    var meta = "第 " + (idx + 1) + " 步 · " + K.name
      + (step.label && step.label !== K.name ? " · " + step.label : "")
      + (step.t != null ? " · " + (step.t / 1000).toFixed(1) + "s" : "");
    ctx.fillText(fitText(ctx, meta, w - P_PADX * 2), x + P_PADX, y + P_PADY + 11);

    // 正文：流式逐字（展开时从 0 写到满，写的过程中有光标）
    var total = 0, q;
    for (q = 0; q < lines.length; q++) total += lines[q].length;
    var dur = clamp(total * 9, 320, 1600);
    var rv = step._rev0 ? clamp((Date.now() - step._rev0) / dur, 0, 1) : 1;
    if (rv < 1) st.animating = true;
    var left = Math.ceil(total * rv);
    var by = y + P_PADY + P_META + 13;
    ctx.font = "13px " + FONT;
    ctx.fillStyle = step.red ? "#b91c1c" : "#334155";
    var curX = x + P_PADX, curY = by;
    for (q = 0; q < lines.length && left > 0; q++) {
      var ln = lines[q];
      var part = left >= ln.length ? ln : ln.slice(0, left);
      left -= ln.length;
      ctx.fillText(part, x + P_PADX, by + q * P_LH);
      curX = x + P_PADX + ctx.measureText(part).width;
      curY = by + q * P_LH;
    }
    if (rv < 1) {
      ctx.fillStyle = hexA(K.color, 0.8);
      ctx.fillRect(curX + 2, curY - 12, 7, 15);
    }
    ctx.restore();
    ctx.restore();
  }

  function drawPen(ctx, x, y, color, scale) {
    var r = 5 * scale;
    var g = ctx.createRadialGradient(x, y, 0, x, y, r * 4);
    g.addColorStop(0, hexA(color, 0.55));
    g.addColorStop(1, hexA(color, 0));
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(x, y, r * 4, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = "#fff";
    ctx.beginPath(); ctx.arc(x, y, r * 0.9, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = color; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(x, y, r * 0.9, 0, Math.PI * 2); ctx.stroke();
  }

  function drawNode(ctx, W, mode, g, step, k, maxW) {
    var K = KINDS[step.kind] || KINDS.status;
    var r = g.r * (0.55 + 0.45 * k);
    // 光晕
    ctx.beginPath();
    ctx.arc(g.x, g.y, r + (mode === "mini" ? 4 : 8), 0, Math.PI * 2);
    ctx.fillStyle = hexA(K.color, 0.14 * k);
    ctx.fill();
    // 圆
    ctx.beginPath();
    ctx.arc(g.x, g.y, r, 0, Math.PI * 2);
    ctx.fillStyle = K.color;
    ctx.fill();
    ctx.lineWidth = mode === "mini" ? 2 : 3;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();
    // 标红步骤：外面套一圈红色虚线圈（mini / full 都看得见）
    if (step.red) {
      ctx.strokeStyle = "#dc2626";
      ctx.lineWidth = mode === "mini" ? 2 : 3;
      ctx.setLineDash(mode === "mini" ? [3, 3] : [6, 4]);
      ctx.beginPath();
      ctx.arc(g.x, g.y, r + (mode === "mini" ? 5 : 8), 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    // 图标
    ctx.font = (mode === "mini" ? 12 : 19) + "px 'Segoe UI Emoji','Apple Color Emoji','Noto Color Emoji',sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = "#ffffff";
    ctx.fillText(K.ico, g.x, g.y + 1);

    // ★ 2026-12-27（用户改）：不再给每一步盖小勾 —— 完成标记只在「本轮结束」时画在时间线末尾（见 paint）
    if (mode === "mini") {
      // 间距够宽时，在节点下方写上步骤名（思考 / 调用工具 / 作答…）
      if (g.gap && g.gap >= 74) {
        ctx.font = "11px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
        ctx.textBaseline = "alphabetic";
        ctx.fillStyle = "rgba(71,85,105,.85)";
        var lb = fitText(ctx, step.label && step.label !== K.name ? (K.name + "·" + step.label) : K.name, g.gap - 6);
        var lw = ctx.measureText(lb).width;
        // 居中在节点下方，但别越出画布左右边界（第一个/最后一个节点容易贴边）
        var lx = clamp(g.x - lw / 2, 6, Math.max(6, W - lw - 6));
        ctx.textAlign = "left";
        ctx.fillText(lb, lx, g.y + g.r + 15);
      }
    }

    if (mode === "full") {
      var tx = g.x + 42;
      if (!maxW) maxW = Math.max(140, W - tx - 40);
      ctx.textAlign = "left";
      ctx.textBaseline = "alphabetic";
      ctx.globalAlpha = k;
      ctx.font = "700 16px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
      ctx.fillStyle = step.red ? "#dc2626" : "#1f2937";
      var head = (step.red ? "🔴 标红 · " : "") + K.name + (step.label && step.label !== K.name ? " · " + step.label : "");
      ctx.fillText(fitText(ctx, head, maxW), tx, g.y - 2);
      var body = String(step.text || "").replace(/\s+/g, " ").trim();
      if (step.red) body = "原因：" + (step.reason || body || "模型报错");
      if (body) {
        if (step.kind === "think" || step.kind === "answer") {
          body = body.length > 90 ? "…" + body.slice(-90) : body;
        }
        ctx.font = "14px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
        ctx.fillStyle = step.red ? "#dc2626" : "#6b7280";
        ctx.fillText(fitText(ctx, body, maxW), tx, g.y + 21);
      }
      ctx.globalAlpha = 1;
    }
  }

  // ★ 2026-12-27（用户要求）：本轮结束的「已完成」小圆球 —— 接在时间线最后一个节点之后
  //   靛蓝渐变球 + 细白勾（手绘路径，不用 emoji）+ 右侧「已完成 · 用时 xx」；mini 只画小球
  function drawEndBall(ctx, W, mode, g, tl) {
    var mini = mode === "mini";
    var r = g.r * 0.9;
    // 外圈柔光
    ctx.beginPath();
    ctx.arc(g.x, g.y, r + (mini ? 5 : 9), 0, Math.PI * 2);
    ctx.fillStyle = "rgba(99,102,241,.13)";
    ctx.fill();
    // 球体
    var grd = ctx.createLinearGradient(g.x, g.y - r, g.x, g.y + r);
    grd.addColorStop(0, "#8b93fb");
    grd.addColorStop(1, "#4f46e5");
    ctx.beginPath();
    ctx.arc(g.x, g.y, r, 0, Math.PI * 2);
    ctx.fillStyle = grd;
    ctx.fill();
    ctx.lineWidth = mini ? 2 : 3;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();
    // 细白勾（手绘路径）
    var cw = r * 0.46;
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = Math.max(2, r * 0.15);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.moveTo(g.x - cw, g.y + r * 0.04);
    ctx.lineTo(g.x - cw * 0.22, g.y + cw * 0.66);
    ctx.lineTo(g.x + cw, g.y - cw * 0.62);
    ctx.stroke();

    if (mini) {
      if (g.gap && g.gap >= 74) {
        ctx.font = "600 11px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
        ctx.fillStyle = "#4338ca";
        var lw2 = ctx.measureText("已完成").width;
        ctx.fillText("已完成", clamp(g.x - lw2 / 2, 6, Math.max(6, W - lw2 - 6)), g.y + g.r + 15);
      }
      return;
    }

    var tx = g.x + 42;
    var maxW = Math.max(140, W - tx - 40);
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.font = "700 16px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
    ctx.fillStyle = "#4338ca";
    ctx.fillText("已完成", tx, g.y - 2);
    var use = (tl && tl.t0) ? fmtTime((tl.endedAt || Date.now()) - tl.t0) : "";
    ctx.font = "14px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
    ctx.fillStyle = "#6b7280";
    ctx.fillText(fitText(ctx, "本轮任务已结束" + (use ? " · 用时 " + use : ""), maxW), tx, g.y + 21);
  }

  function rrect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + w - r, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + r);
    ctx.lineTo(x + w, y + h - r);
    ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
    ctx.lineTo(x + r, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
  }

  // ★ 2026-12-25（用户要求）：子智能体分支重排 —— 原来「一行一行往下堆」又挤又不好看：
  //   改成「卡片网格」：宽度够就排 2 列（4 个 = 2×2，不再叠成一条长龙），每张卡有圆角 / 底色 /
  //   描边 / 左侧状态色条；名字 / 耗时步数 / 进度条 / 分步圆点 / 当前步骤 / 依赖·传话 各就各位，
  //   文字按卡片宽度截断，绝不压到隔壁卡片、也不会裁出画布；点序号圆 = 展开 / 收起详情。
  function _sbBranchLeft(W) { return Math.round(W * 0.40) - 34; }

  function drawBranches(ctx, W, H, tl, clock, st, xf, yBase) {
    var subs = tl.subs || [];
    // ★ 2026-12-21（用户报：画布「并行调度 · 24 个子智能体」和名单 5 人对不上）：
    //   分支面板也按 team 对齐 —— 跟左侧「智能体名单」/ 右侧「智能体」同一份名单，数目一致。
    _teamPull();
    if (_teamCache) subs = _teamAlign(subs, _teamCache);
    st.bhits = [];
    st.branchToggle = null;
    st.branchHead = null;
    st.branchFoldHit = null;
    if (!subs.length) return;
    var FONT = "'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
    var i, j;
    var tiny = H < 260;
    // ★ 2026-12-26（用户要求）：分工表（分支树）可折叠 / 可拖动 / 不压住背景文字 ——
    //   · 点右上角「▾ 收起」→ 只剩一个「▸ 展开」小条（点它回来）
    //   · 按住标题条可拖动整块面板（只平移，卡片尺寸不变 → 不挤压变形）
    //   · 面板底是不透明的，把背后的时间线文字盖住 → 不再重叠
    var _pX = Math.max(6, Math.round(_sbBranchLeft(W)) - 46);
    var _pW = Math.max(180, W - _pX - 6);
    if (S.branchFold) {
      var _cw = Math.min(270, W - 16), _ch = 26;
      var _cx = W - _cw - 10, _cy = tiny ? 6 : 80;
      ctx.save();
      ctx.shadowColor = "rgba(15,23,42,.12)"; ctx.shadowBlur = 8; ctx.shadowOffsetY = 2;
      ctx.fillStyle = "#ffffff"; rrect(ctx, _cx, _cy, _cw, _ch, 13); ctx.fill();
      ctx.restore();
      ctx.lineWidth = 1.2; ctx.strokeStyle = "#c7d2fe"; rrect(ctx, _cx, _cy, _cw, _ch, 13); ctx.stroke();
      ctx.textAlign = "left"; ctx.textBaseline = "middle";
      ctx.font = "600 12px " + FONT; ctx.fillStyle = "#4f46e5";
      ctx.fillText(fitText(ctx, "⑂ 并行调度 · " + subs.length + " 位智能体", _cw - 72),
                   _cx + 12, _cy + _ch / 2 + 1);
      ctx.textAlign = "right"; ctx.fillStyle = "#6366f1";
      ctx.fillText("▸ 展开", _cx + _cw - 10, _cy + _ch / 2 + 1);
      ctx.textBaseline = "alphabetic";
      st.branchToggle = { x: _cx, y: _cy, w: _cw, h: _ch };
      return;
    }
    var _off = S.branchOff || { x: 0, y: 0 };
    var _hdH = tiny ? 18 : 26;
    var _py0 = tiny ? 4 : 78;
    var top = _py0 + _hdH + (tiny ? 2 : 6);
    var leftX = _sbBranchLeft(W);
    var rightX = W - 18;
    var areaW = Math.max(160, rightX - leftX);
    var cols = (subs.length >= 2 && areaW >= 460) ? 2 : 1;
    var GAPX = 14, GAPY = 12;
    var cardW = Math.max(150, Math.floor((areaW - GAPX * (cols - 1)) / cols));
    var spineX = leftX - 16;

    // 展开 / 收起的过渡动画
    var i0;
    for (i0 = 0; i0 < subs.length; i0++) {
      var tg = subs[i0]._open ? 1 : 0;
      var an = subs[i0]._anim;
      if (an == null) an = tg;
      an += (tg - an) * 0.22;
      if (Math.abs(tg - an) < 0.012) an = tg;
      subs[i0]._anim = an;
      if (an !== tg) st.animating = true;
    }
    function _dlines(s) { return Math.min(4, Math.max(1, (s.steps || []).length)); }
    function _hasLink(s) { return !!((s.deps && s.deps.length) || (s.send_to && s.send_to.length)); }
    function _cardH(s) {
      var h = 86 + (_hasLink(s) ? 17 : 0);
      if (s._anim > 0.01) h += (_dlines(s) * 15 + 6) * s._anim;
      return Math.round(h);
    }

    // 每张卡的高度 → 逐行排（一行高度 = 该行最高那张卡）
    var arr = [];
    for (i0 = 0; i0 < subs.length; i0++) arr.push({ s: subs[i0], h: _cardH(subs[i0]) });
    var rows = Math.ceil(arr.length / cols);
    var availH = Math.max(70, H - top - (tiny ? 6 : 12));
    function _rowH(r2) {
      var h2 = 0;
      for (var c2 = 0; c2 < cols; c2++) {
        var it2 = arr[r2 * cols + c2];
        if (it2) h2 = Math.max(h2, it2.h);
      }
      return h2;
    }
    function _fitRows(avail) {
      var n2 = 0, u2 = 0;
      for (var r2 = 0; r2 < rows; r2++) {
        var h2 = _rowH(r2);
        var add = h2 + (n2 ? GAPY : 0);
        if (u2 + add > avail) break;
        u2 += add; n2++;
      }
      return n2;
    }
    var visRows = _fitRows(availH);
    if (visRows < rows) visRows = _fitRows(Math.max(40, availH - 18));   // 给「还有 N 个」留一行
    if (visRows < 1) visRows = 1;
    var visN = Math.min(arr.length, visRows * cols);
    var hasMore = visN < arr.length;

    // 每张卡的位置
    var pos = new Array(visN);
    var yy = top, r, c;
    for (r = 0; r < visRows; r++) {
      var rh = _rowH(r);
      for (c = 0; c < cols; c++) {
        var idx = r * cols + c;
        if (idx >= visN) break;
        pos[idx] = { x: leftX + c * (cardW + GAPX), y: yy, w: cardW, h: arr[idx].h };
      }
      yy += rh + GAPY;
    }
    // ★ 2026-12-26（用户要求）：不透明面板底 + 标题条（可拖动 / 可收起）——
    //   面板把背后的时间线文字盖住（不再重叠）；之后所有绘制都 translate(_off) → 拖动只平移不变形
    var _py1 = Math.min(H - 4, yy - GAPY + (hasMore ? 18 : 8));
    ctx.save();
    ctx.translate(_off.x, _off.y);
    ctx.shadowColor = "rgba(15,23,42,.10)"; ctx.shadowBlur = 14; ctx.shadowOffsetY = 3;
    ctx.fillStyle = "#fdfdff";
    rrect(ctx, _pX, _py0, _pW, _py1 - _py0, 16); ctx.fill();
    ctx.shadowColor = "transparent"; ctx.shadowBlur = 0; ctx.shadowOffsetY = 0;
    ctx.lineWidth = 1.2; ctx.strokeStyle = "#dbe3f4";
    rrect(ctx, _pX, _py0, _pW, _py1 - _py0, 16); ctx.stroke();
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    ctx.font = "600 12px " + FONT;
    ctx.fillStyle = "#4f46e5";
    var _ht = "⑂ 并行调度 · " + subs.length + " 位智能体";
    ctx.fillText(fitText(ctx, _ht, _pW - 132), _pX + 14, _py0 + _hdH / 2 + 1);
    ctx.textAlign = "right";
    if (!tiny) {
      ctx.font = "10.5px " + FONT;
      ctx.fillStyle = "#94a3b8";
      ctx.fillText("⤴交 = 结论交给谁　⤵等 = 等谁　·　点序号圆展开 · 按住标题可拖动",
                   _pX + _pW - 76, _py0 + _hdH / 2 + 1);
    }
    ctx.font = "600 11.5px " + FONT;
    ctx.fillStyle = "#6366f1";
    ctx.fillText("▾ 收起", _pX + _pW - 12, _py0 + _hdH / 2 + 1);
    ctx.textBaseline = "alphabetic";
    st.branchHead = { x: _pX + _off.x, y: _py0 + _off.y, w: _pW, h: _hdH };
    st.branchFoldHit = { x: _pX + _pW - 66 + _off.x, y: _py0 + _off.y, w: 60, h: _hdH };
    st.branchBox = { minX: 6 - _pX, maxX: Math.max(0, W - 6 - (_pX + _pW)),
                     minY: 0, maxY: Math.max(0, (H - 4) - _py1) };
    st.bhits = [];                        // 序号圆的可点区域（点圆 = 展开 / 收起这条分支）

    // 分叉点 = spawn_subagents 那一步
    var si = -1;
    for (i = 0; i < (tl.steps || []).length; i++) {
      var lb = String(tl.steps[i].label || "") + " " + String(tl.steps[i].text || "");
      if (lb.indexOf("spawn_subagents") >= 0 || lb.indexOf("并行") >= 0 || lb.indexOf("子智能体") >= 0) si = i;
    }
    var sx = -1, sy = -1;
    if (si >= 0) {
      var g = geo("full", W, H, si, yBase, 58, xf, st.ys);
      sx = g.x + 26;
      sy = g.y - st.scroll;
    }

    // 树干 + 每行的「总线」横线（画在卡片下面，只在缝隙里露出来 → 像一棵真正的树）
    var y0 = pos[0].y + 22, y1 = pos[visN - 1].y + 22;
    ctx.lineCap = "round";
    ctx.strokeStyle = "#c7d2fe";
    ctx.lineWidth = 2.5;
    if (sx >= 0 && sy > -40 && sy < H + 40) {
      ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(spineX, sy); ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(spineX, Math.min(sy, y0)); ctx.lineTo(spineX, Math.max(sy, y1));
      ctx.stroke();
    } else {
      ctx.beginPath(); ctx.moveTo(spineX, y0); ctx.lineTo(spineX, y1); ctx.stroke();
    }
    for (r = 0; r < visRows; r++) {
      var lastIdx = Math.min(visN - 1, r * cols + cols - 1);
      var pF = pos[r * cols], pL = pos[lastIdx];
      if (!pF || !pL) continue;
      ctx.beginPath();
      ctx.moveTo(spineX, pF.y + 22);
      ctx.lineTo(pL.x + pL.w, pF.y + 22);
      ctx.stroke();
    }
    if (sx >= 0 && sy > -40 && sy < H + 40) {
      ctx.fillStyle = "#6366f1";
      ctx.beginPath(); ctx.arc(spineX, sy, 3.5, 0, Math.PI * 2); ctx.fill();
    }

    for (i = 0; i < visN; i++) {
      var s = subs[i], P = pos[i];
      var x = P.x, y = P.y, w = P.w, h = P.h;
      var cy = y + 22;
      var col = s.state === "error" ? "#dc2626" : (s.state === "done" ? "#16a34a" : (s.state === "idle" ? "#94a3b8" : "#6366f1"));
      var sel = S.selSub === s.id;
      var bx = x + 24;                    // 序号圆中心
      var x0 = x + 46;                    // 文字左缘
      var xEnd = x + w - 12;

      // 卡片底 + 轻投影
      ctx.save();
      ctx.shadowColor = "rgba(15,23,42,.10)";
      ctx.shadowBlur = 8;
      ctx.shadowOffsetY = 2;
      ctx.fillStyle = sel ? "#eef2ff" : "#ffffff";
      rrect(ctx, x, y, w, h, 12);
      ctx.fill();
      ctx.restore();
      // 描边
      ctx.lineWidth = sel ? 2 : 1.2;
      ctx.strokeStyle = sel ? "#6366f1" : "rgba(148,163,184,.45)";
      rrect(ctx, x, y, w, h, 12);
      ctx.stroke();
      // 左侧状态色条
      ctx.save();
      rrect(ctx, x, y, w, h, 12);
      ctx.clip();
      ctx.fillStyle = col;
      ctx.fillRect(x, y, 4, h);
      ctx.restore();

      // 序号圆（点它展开 / 收起）
      st.bhits.push({ id: s.id, x: bx + _off.x, y: cy + _off.y, r: 15 });
      ctx.beginPath();
      ctx.arc(bx, cy, 11, 0, Math.PI * 2);
      ctx.fillStyle = s.state === "error" ? "#fee2e2" : (s.state === "done" ? "#dcfce7" : (s.state === "idle" ? "#f1f5f9" : "#eef2ff"));
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = col;
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.font = "700 11px " + FONT;
      ctx.fillStyle = col;
      ctx.fillText(s.state === "error" ? "!" : (s.state === "done" ? "✓" : (s.state === "idle" ? "·" : String(i + 1))), bx, cy + 1);
      ctx.textBaseline = "alphabetic";

      // 名字（左）+ 耗时 / 步数（右）
      var stps = s.steps || [];
      var meta = (s.ms ? (s.ms / 1000).toFixed(1) + "s · " : "") + stps.length + " 步";
      ctx.font = "11px " + FONT;
      var metaW = ctx.measureText(meta).width;
      ctx.textAlign = "left";
      ctx.font = "700 13px " + FONT;
      ctx.fillStyle = "#1e293b";
      ctx.fillText(fitText(ctx, cleanSubText(s.name || "子智能体"), Math.max(24, xEnd - x0 - metaW - 8)), x0, cy + 5);
      ctx.textAlign = "right";
      ctx.font = "11px " + FONT;
      ctx.fillStyle = "#64748b";
      ctx.fillText(meta, xEnd, cy + 5);

      // 进度条
      var pct = (s.state === "done" || s.state === "error") ? 1 : Math.min(0.92, 0.06 + stps.length * 0.14);
      ctx.fillStyle = "#e2e8f0";
      ctx.fillRect(x0, y + 36, xEnd - x0, 3);
      ctx.fillStyle = col;
      ctx.fillRect(x0, y + 36, (xEnd - x0) * pct, 3);

      // 分步链：每个步骤一个圆点（超出的用 +N 收在卡片里，不再裁出画布）
      var chainY = y + 54;
      ctx.strokeStyle = "#e2e8f0";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(x0, chainY);
      ctx.lineTo(xEnd, chainY);
      ctx.stroke();
      var stepW = 13;
      var maxDots = Math.max(1, Math.floor((xEnd - x0 - 30) / stepW));
      var nd = Math.min(stps.length, maxDots);
      for (j = 0; j < nd; j++) {
        var q = stps[j];
        var dx = x0 + 6 + j * stepW;
        var isCur = (j === stps.length - 1 && s.state === "run");
        if (q.state === "error") ctx.fillStyle = "#dc2626";
        else if (isCur) ctx.fillStyle = "#6366f1";
        else if (s.state === "done") ctx.fillStyle = "#16a34a";
        else ctx.fillStyle = "#94a3b8";
        ctx.beginPath();
        ctx.arc(dx, chainY, isCur ? 4.5 : 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
      if (stps.length > nd) {
        ctx.textAlign = "right";
        ctx.font = "10.5px " + FONT;
        ctx.fillStyle = "#64748b";
        ctx.fillText("+" + (stps.length - nd), xEnd, chainY + 3);
      }

      // 当前步骤文字（按卡片宽度截断，绝不压到隔壁卡片）
      var cur = stps.length ? String(stps[stps.length - 1].text || "") : "等待开始…";
      if (s.state === "idle") cur = s.text || "在岗待机";
      if (s.state === "done" && s.answer) cur = String(s.answer).replace(/\s+/g, " ");
      if (s.state === "error") cur = s.error || cur;
      ctx.textAlign = "left";
      ctx.font = "11.5px " + FONT;
      ctx.fillStyle = s.state === "error" ? "#dc2626" : "#475569";
      ctx.fillText(fitText(ctx, cleanSubText(cur), xEnd - x0), x0, y + 72);

      // 依赖 / 传话（用卡片里的小字标出，不再画跨卡片的乱线）
      if (_hasLink(s)) {
        var lx = x0, ly = y + 88;
        ctx.font = "10.5px " + FONT;
        if (s.deps && s.deps.length) {
          var dt = "⤵ 等：" + s.deps.join("、");
          ctx.fillStyle = "#4f46e5";
          ctx.fillText(fitText(ctx, dt, xEnd - lx), lx, ly);
          lx += Math.min(ctx.measureText(dt).width, xEnd - lx) + 10;
        }
        if (s.send_to && s.send_to.length && lx < xEnd - 24) {
          ctx.fillStyle = "#16a34a";
          ctx.fillText(fitText(ctx, "⤴ 交：" + s.send_to.join("、"), xEnd - lx), lx, ly);
        }
      }

      // 点圆展开后的详情（最近几步），按 _anim 淡入、卡片跟着长高
      if (s._anim > 0.01) {
        var dn = _dlines(s);
        var all = stps;
        var dstart = Math.max(0, all.length - dn);
        var dy0 = y + 86 + (_hasLink(s) ? 17 : 0) + 12;
        ctx.save();
        ctx.globalAlpha = Math.min(1, s._anim);
        ctx.textAlign = "left";
        ctx.font = "11px " + FONT;
        for (j = 0; j < dn; j++) {
          var qd = all[dstart + j];
          if (!qd) continue;
          var qt = ((qd.t && s.t0) ? (((qd.t - s.t0) / 1000).toFixed(1) + "s · ") : "") +
                   (qd.state === "think" ? "💭 " : (qd.state === "tool" ? "🔧 " : "")) +
                   String(qd.text || "");
          ctx.fillStyle = qd.state === "error" ? "#dc2626" : (qd.state === "think" ? "#6d28d9" : "#64748b");
          ctx.fillText(fitText(ctx, cleanSubText(qt), xEnd - x0), x0, dy0 + j * 15);
        }
        ctx.restore();
      }
    }

    if (hasMore) {
      ctx.textAlign = "left";
      ctx.font = "11px " + FONT;
      ctx.fillStyle = "#64748b";
      ctx.fillText("+" + (subs.length - visN) + " 个子智能体（在「智能体」列表里查看全部）",
        leftX, Math.min(H - 5, yy - GAPY + 14));
    }
    ctx.restore();            // ★ 2026-12-26：还原面板的 translate（拖动偏移）
  }

  // ★ 2026-12-20：小画布（mini）里子智能体的状态条：⑂ N 个子智能体 + 每个一个状态点
  function drawMiniSubs(ctx, tl) {
    var subs = tl.subs || [];
    // ★ 2026-12-21（补漏）：mini 模式不画 drawBranches → 原来从没拉过 team，小画布人数会一直是旧的
    _teamPull();
    // ★ 2026-12-21：mini 画布的子智能体数也跟着名单走（与画布 / 右侧「智能体」一致）
    if (_teamCache) subs = _teamAlign(subs, _teamCache);
    var FONT = "'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
    var i;
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.font = "600 11px " + FONT;
    ctx.fillStyle = "#64748b";
    ctx.fillText("⑂ " + subs.length + " 位智能体", 8, 14);
    var x = 8 + ctx.measureText("⑂ " + subs.length + " 位智能体").width + 8;
    for (i = 0; i < subs.length && i < 10; i++) {
      var s = subs[i];
      ctx.beginPath();
      ctx.arc(x, 10, 4, 0, Math.PI * 2);
      ctx.fillStyle = s.state === "error" ? "#dc2626" : (s.state === "done" ? "#16a34a" : "#6366f1");
      ctx.fill();
      x += 12;
    }
  }

  // 画一帧。st = {scroll, replay}
  // ★ 2026-12-30（用户要求）：还有子智能体在跑（state=run）→ 这一轮**不算完成**：
  //   不画「已完成」收尾球（老板 @ 了员工、员工还在干活时不该显示已完成）。
  function hasRunSub(tl) {
    var ss = (tl && tl.subs) || [], i;
    for (i = 0; i < ss.length; i++) {
      // ★ 2026-12-30：_carried（上一轮带过来、本轮还没发过事件的）不算「还在跑」——
      //   不然线程已死时会一直卡在「进行中」，把「已完成」收尾球挡住
      if (ss[i] && ss[i]._carried) continue;
      if (ss[i] && ss[i].state !== "done" && ss[i].state !== "error") return true;
    }
    return false;
  }

  function paint(ctx, W, H, tl, clock, mode, st) {
    var steps = (tl && tl.steps) || [];
    var n = steps.length;
    // ★ 2026-12-20：有并行子智能体时，主线左移，右边留给「子智能体分支泳道」
    var hasSubs = !!(mode === "full" && tl && tl.subs && tl.subs.length);
    var xf = hasSubs ? 0.13 : 0.30;
    var DUR = mode === "mini" ? DUR_MINI : DUR_LIVE;
    var prog = new Array(n);
    var lastVis = -1;
    var i;
    for (i = 0; i < n; i++) {
      var a = st.replay ? i * STEP_MS : (steps[i].t || 0);
      var p = clamp((clock - a) / DUR, 0, 1);
      prog[i] = p;
      if (p > 0) lastVis = i;
    }

    // 内容少时整体垂直居中（full 模式）；mini 模式按画布宽度把节点铺开
    var yBase = 84;
    if (mode === "full") yBase = Math.max(104, Math.round((H - n * 96) / 2) - 24);
    var gap = 58;
    if (mode === "mini") gap = clamp(Math.round((W - 88) / Math.max(n - 1, 1)), 58, 210);

    // ★ 2026-12-21（用户要求）：步骤圆点可点开 —— 从图标处展开这一步的详细过程；
    //   展开的高度（stepEx）计入布局：后面的步骤整体下移，不会和详情卡重叠。
    var stepEx = null, ys = null;
    st.shits = null;
    if (mode === "full") {
      stepEx = new Array(n); ys = new Array(n);
      var sy = yBase, i3;
      for (i3 = 0; i3 < n; i3++) {
        var sp3 = steps[i3];
        var tgA = sp3._open ? 1 : 0;
        var anA = sp3._anim;
        if (anA == null) anA = tgA;
        if (!st.noAnim) {   // 录像画布只是照着重画一遍，不能把动画再推进一步（否则动画会快一倍）
          anA += (tgA - anA) * 0.22;
          if (Math.abs(tgA - anA) < 0.012) anA = tgA;
          sp3._anim = anA;
          if (anA !== tgA) st.animating = true;
        }
        var exH = 0;
        if (anA > 0.004) {
          var mw3 = stepMaxW(W, i3, xf, hasSubs);
          var lns3 = stepLines(ctx, sp3, mw3, P_MAXL);
          exH = (panelH(lns3.length) + 14) * ease(anA);
        }
        stepEx[i3] = exH;
        ys[i3] = sy;
        sy += 96 + exH;
      }
      st.ys = ys;
      st.shits = [];
    }

    // 跟随最新一笔滚动（平滑）
    // ★ 2026-12-20：全屏模式改成「可手动滚动」—— follow=true 跟着最新一笔；
    //   用户滚轮 / 拖滑块往上翻 → follow=false，停在原处看历史步骤；
    //   滚回底部或双击画布 → 恢复跟随。
    var target = 0;
    if (lastVis >= 0) {
      // ★ 2026-12-27：本轮结束后末尾多一个「已完成」收尾球，mini 也要滚到能看见它
      var _lv = lastVis;
      if (mode === "mini" && tl && tl.live === false && !hasRunSub(tl)
          && lastVis === n - 1) _lv = n;
      if (mode === "mini") target = Math.max(0, 44 + _lv * gap + 44 - W);
      else target = Math.max(0, (ys ? ys[lastVis] + 96 + stepEx[lastVis] : yBase + lastVis * 96 + 96) - H + 70);
    }
    var maxSc = 0;
    if (mode === "full") {
      maxSc = Math.max(0, (ys && n ? ys[n - 1] + 96 + stepEx[n - 1] : yBase + n * 96) + 70 - H);
      st.maxScroll = maxSc;
      if (maxSc > 0) {
        if (st.follow !== false) {
          st.scroll += (target - st.scroll) * 0.18;
          if (Math.abs(target - st.scroll) < 0.6) st.scroll = target;
        }
        st.scroll = clamp(st.scroll, 0, maxSc);
      } else {
        st.scroll = 0;
      }
    } else {
      st.scroll += (target - st.scroll) * 0.18;
      if (Math.abs(target - st.scroll) < 0.6) st.scroll = target;
    }

    // 纸面
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#fbf9f3";
    ctx.fillRect(0, 0, W, H);
    if (mode === "full") {
      ctx.fillStyle = "rgba(120,110,90,.11)";
      for (var gx = 24; gx < W; gx += 28) {
        for (var gy = 24; gy < H; gy += 28) {
          ctx.beginPath(); ctx.arc(gx, gy, 1, 0, Math.PI * 2); ctx.fill();
        }
      }
    }

    if (!n) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = (mode === "mini" ? 13 : 18) + "px 'Microsoft YaHei',system-ui,sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("等待第一笔…", W / 2, H / 2);
      return;
    }

    ctx.save();
    if (mode === "mini") ctx.translate(-st.scroll, 0);
    else ctx.translate(0, -st.scroll);

    var pen = null;
    for (i = 0; i < n; i++) {
      var pr = prog[i];
      if (pr <= 0) break;
      var g = geo(mode, W, H, i, yBase, gap, xf, ys);
      var K = KINDS[steps[i].kind] || KINDS.status;
      if (i > 0) {
        var g0 = geo(mode, W, H, i - 1, yBase, gap, xf, ys);
        var p0 = { x: g0.x, y: g0.y }, p3 = { x: g.x, y: g.y };
        var c1, c2;
        if (mode === "mini") {
          c1 = { x: p0.x + (p3.x - p0.x) * 0.5, y: p0.y };
          c2 = { x: p0.x + (p3.x - p0.x) * 0.5, y: p3.y };
        } else {
          c1 = { x: p0.x, y: p0.y + (p3.y - p0.y) * 0.55 };
          c2 = { x: p3.x, y: p3.y - (p3.y - p0.y) * 0.55 };
        }
        ctx.strokeStyle = K.color;
        ctx.globalAlpha = 0.5;
        ctx.lineWidth = mode === "mini" ? 3 : 4.5;
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        ctx.beginPath();
        ctx.moveTo(p0.x, p0.y);
        var ep = ease(pr), N = 28;
        for (var kk = 1; kk <= N; kk++) {
          var pt = bez(p0, c1, c2, p3, ep * kk / N);
          ctx.lineTo(pt.x, pt.y);
        }
        ctx.stroke();
        ctx.globalAlpha = 1;
        if (pr < 1) {
          var tip = bez(p0, c1, c2, p3, ep);
          pen = { x: tip.x, y: tip.y, c: K.color };
        }
      }
      drawNode(ctx, W, mode, g, steps[i], ease(pr),
               (hasSubs && !S.branchFold) ? Math.max(110, _sbBranchLeft(W) - g.x - 42) : 0);
      if (mode === "full") st.shits.push({ i: i, x: g.x, y: g.y, r: g.r + 6 });
    }
    // ★ 2026-12-27（用户要求）：整轮结束 → 在时间线末尾接一个「已完成」小圆球（收尾节点）
    //   （上一版那个绿色大圆勾用户嫌难看已删；这版换成和步骤节点同一套视觉的靛蓝收尾球）
    if (tl && tl.live === false && !hasRunSub(tl) && n > 0 && prog[n - 1] >= 1) {
      var gLast = geo(mode, W, H, n - 1, yBase, gap, xf, ys);
      var gEnd;
      if (mode === "mini") {
        gEnd = geo("mini", W, H, n, yBase, gap, xf, null);
      } else {
        gEnd = {
          x: geo("full", W, H, n, yBase, gap, xf, null).x,
          y: (ys && ys[n - 1] != null) ? ys[n - 1] + 96 + stepEx[n - 1] : yBase + n * 96,
          r: 22
        };
      }
      // 连线（和步骤之间的连线同一套画法）
      var e1, e2;
      if (mode === "mini") {
        e1 = { x: gLast.x + (gEnd.x - gLast.x) * 0.5, y: gLast.y };
        e2 = { x: gLast.x + (gEnd.x - gLast.x) * 0.5, y: gEnd.y };
      } else {
        e1 = { x: gLast.x, y: gLast.y + (gEnd.y - gLast.y) * 0.55 };
        e2 = { x: gEnd.x, y: gEnd.y - (gEnd.y - gLast.y) * 0.55 };
      }
      ctx.strokeStyle = "#6366f1";
      ctx.globalAlpha = 0.45;
      ctx.lineWidth = mode === "mini" ? 3 : 4.5;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.beginPath();
      ctx.moveTo(gLast.x, gLast.y);
      var eN = 24, eK;
      for (eK = 1; eK <= eN; eK++) {
        var eP = bez({ x: gLast.x, y: gLast.y }, e1, e2, { x: gEnd.x, y: gEnd.y }, eK / eN);
        ctx.lineTo(eP.x, eP.y);
      }
      ctx.stroke();
      ctx.globalAlpha = 1;
      drawEndBall(ctx, W, mode, gEnd, tl);
    }
    if (pen) drawPen(ctx, pen.x, pen.y, pen.c, mode === "mini" ? 1 : 1.5);
    ctx.restore();

    if (mode === "full" && H >= 260) {
      // ★ 2026-12-20：顶部固定信息条 —— 先把滚动上来的内容盖住再写标题，
      //   （画布很矮时不画：74px 的条会把画布吃掉一半，和分支叠成一团）
      //   否则「标红 N 步」会和滚到上面的步骤文字叠在一起（看着很乱）。
      ctx.fillStyle = "#fbf9f3";
      ctx.fillRect(0, 0, W, 74);
      ctx.fillStyle = "rgba(15,23,42,.08)";
      ctx.fillRect(0, 73, W, 1);
      ctx.textAlign = "left";
      ctx.textBaseline = "alphabetic";
      ctx.font = "600 15px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
      ctx.fillStyle = "#94a3b8";
      var ttl = "🎬 沙箱画布" + (tl && tl.prompt ? " · " + String(tl.prompt).replace(/\s+/g, " ").slice(0, 36) : "");
      ctx.fillText(fitText(ctx, ttl, W - 260), 26, 32);
      var redN = 0;
      for (i = 0; i < n; i++) if (steps[i].red && prog[i] > 0) redN++;
      if (redN) {
        ctx.font = "700 15px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
        ctx.fillStyle = "#dc2626";
        ctx.fillText("⚠ 标红 " + redN + " 步（模型在这一步犯了错）", 26, 56);
      }
      if (!hasSubs) {
        ctx.textAlign = "right";
        ctx.textBaseline = "alphabetic";
        ctx.font = "11.5px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
        ctx.fillStyle = "#94a3b8";
        ctx.fillText("💡 点步骤圆点展开 / 收起详细过程", W - 26, 32);
        ctx.textAlign = "left";
      }
    }
    if (hasSubs) drawBranches(ctx, W, H, tl, clock, st, xf, yBase);
    if (mode === "mini" && tl && tl.subs && tl.subs.length) drawMiniSubs(ctx, tl);

    // ★ 2026-12-21（用户要求）：点圆展开的步骤详情卡 —— 画在分支泳道之上（卡片盖住从背后穿过的连线），
    //   顶部裁掉信息条那 74px，免得滚上去的卡片压住标题栏。
    if (mode === "full" && ys) {
      ctx.save();
      ctx.beginPath();
      // ★ 2026-12-26：分工表展开时，步骤详情卡只画在左侧（不压到分工表面板上）
      var _bOpen = hasSubs && !S.branchFold;
      ctx.rect(0, H >= 260 ? 74 : 0, _bOpen ? Math.max(120, _sbBranchLeft(W) - 46) : W, H);
      ctx.clip();
      ctx.translate(0, -st.scroll);
      for (i = 0; i < n; i++) {
        if (prog[i] <= 0) break;
        if ((steps[i]._anim || 0) > 0.004) {
          var gp3 = geo("full", W, H, i, yBase, gap, xf, ys);
          drawStepPanel(ctx, W, H, gp3, steps[i], i, stepMaxW(W, i, xf, _bOpen), st);
        }
      }
      ctx.restore();
    }

    var anyOpen = false;
    if (mode === "full") for (i = 0; i < n; i++) if ((steps[i]._anim || 0) > 0.004) { anyOpen = true; break; }
    if (mode === "full" && !hasSubs && !anyOpen) {
      // 右下角：步数（淡淡的，压住留白）—— 有子智能体分支时让位，免得和分支文字叠
      ctx.textAlign = "right";
      ctx.textBaseline = "alphabetic";
      ctx.font = "700 46px 'Microsoft YaHei','PingFang SC',system-ui,sans-serif";
      ctx.fillStyle = "rgba(100,116,139,.16)";
      ctx.fillText((lastVis + 1) + " / " + n, W - 26, H - 22);
    }

    // ★ 2026-12-20：右侧滑块（内容超出画布时才画）—— 拖它 / 滚轮可以回看以前的步骤
    if (mode === "full" && maxSc > 0) {
      var tkX = W - 12, tkY = 86, tkH = Math.max(60, H - 86 - 66);
      var thumbH = Math.max(30, Math.round(tkH * (H / (H + maxSc))));
      var ratio = clamp(st.scroll / maxSc, 0, 1);
      var thumbY = tkY + Math.round((tkH - thumbH) * ratio);
      ctx.fillStyle = "rgba(100,116,139,.16)";
      ctx.fillRect(tkX, tkY, 6, tkH);
      ctx.fillStyle = (st.follow === false) ? "rgba(79,70,229,.80)" : "rgba(100,116,139,.55)";
      ctx.fillRect(tkX, thumbY, 6, thumbH);
      st.sbTrack = { x: tkX, y: tkY, w: 6, h: tkH, thumbY: thumbY, thumbH: thumbH };
    } else {
      st.sbTrack = null;
    }
  }

  // ---------------------------------------------------------------- 数据
  function recOn() {
    try { return localStorage.getItem(LS_REC) !== "0"; } catch (e) { return true; }
  }

  function saveLast(tl) {
    try {
      var slim = {
        id: tl.id, t0: tl.t0, endedAt: tl.endedAt, prompt: tl.prompt, live: false,
        steps: (tl.steps || []).slice(-90).map(function (s) {
          return { kind: s.kind, label: s.label, text: String(s.text || "").slice(0, 220), t: s.t,
                   red: !!s.red, reason: s.reason || "" };
        }),
        artifacts: (tl.artifacts || []).slice(-12).map(function (a) {
          return { type: a.type, title: a.title, path: a.path || "", thumb: a.thumb ? String(a.thumb).slice(0, 2000) : "" };
        }),
        subs: (tl.subs || []).slice(-16)
      };
      localStorage.setItem(LS_LAST, JSON.stringify(slim));
    } catch (e) { /* 存不下就算了，不影响画布 */ }
  }
  function loadLast() {
    try {
      var tl = JSON.parse(localStorage.getItem(LS_LAST) || "null");
      // ★ 2026-12-30：刷新页面后定时器没了 —— 旧存档里还挂着「进行中」的员工
      //   会把「已完成」收尾球永远卡住。超过 3 分钟的旧存档按已完成收尾。
      if (tl && tl.live === false && (Date.now() - (tl.endedAt || 0)) > 180000) {
        var ss = tl.subs || [], i;
        for (i = 0; i < ss.length; i++) {
          if (ss[i] && ss[i].state !== "done" && ss[i].state !== "error") ss[i].state = "done";
        }
      }
      return tl;
    } catch (e) { return null; }
  }

  // ---------------------------------------------------------------- 聊天区小画布
  function mountMini(tl) {
    var box = document.getElementById("messages");
    if (!box) return;
    var el = document.createElement("div");
    el.className = "sbx-mini";
    el.innerHTML =
      '<div class="sbx-mhd">' +
        '<span class="sbx-dot"></span>' +
        '<b>🎬 沙箱画布</b>' +
        '<span class="sbx-mst">进行中…</span>' +
        '<span class="sbx-grow"></span>' +
        '<button class="sbx-enter" type="button">进入沙箱 ⤢</button>' +
      '</div>' +
      '<canvas class="sbx-mcv"></canvas>' +
      '<div class="sbx-mcap">等待第一笔…</div>';
    box.appendChild(el);
    var cv = el.querySelector(".sbx-mcv");
    var ctx = cv.getContext("2d");
    S.mini = {
      el: el, cv: cv, ctx: ctx, cap: el.querySelector(".sbx-mcap"),
      st: { scroll: 0, replay: false }
    };
    var enter = el.querySelector(".sbx-enter");
    enter.addEventListener("click", function () { openOverlay(tl); });
    cv.addEventListener("click", function () { openOverlay(tl); });
    try { box.scrollTop = box.scrollHeight; } catch (e) {}
  }

  function updateMiniState(tl) {
    if (!S.mini) return;
    var el = S.mini.el;
    if (!el || !el.isConnected) return;
    var mst = el.querySelector(".sbx-mst");
    // ★ 2026-12-30：还有员工在跑 → 不算完成（不显示「已完成」）
    var _live2 = !!tl.live || hasRunSub(tl);
    if (mst) mst.textContent = _live2 ? "进行中…" : "已完成 · 可重播";
    var d = el.querySelector(".sbx-dot");
    if (d) d.classList.toggle("off", !_live2);
    var b = el.querySelector(".sbx-enter");
    if (b) b.textContent = _live2 ? "进入沙箱 ⤢" : "进入 / 重播 ⤢";
  }

  function updateMiniCaption(tl) {
    if (!S.mini || !S.mini.cap) return;
    var steps = tl.steps || [];
    var last = steps[steps.length - 1];
    if (!last) { S.mini.cap.textContent = "等待第一笔…"; return; }
    var K = KINDS[last.kind] || KINDS.status;
    var t = String(last.text || "").replace(/\s+/g, " ").slice(-64);
    S.mini.cap.textContent = K.ico + " " + K.name
      + (last.label && last.label !== K.name ? " · " + last.label : "")
      + (t ? "：" + t : "");
  }

  // ---------------------------------------------------------------- 浮层（全屏 / 半屏）
  function ensureOverlay() {
    if (S.ov) return S.ov;
    var mask = document.createElement("div");
    mask.className = "sbx-ov card";
    mask.hidden = true;
    mask.innerHTML =
      '<div class="sbx-panel">' +
        '<div class="sbx-hd">' +
          '<span class="sbx-dot"></span>' +
          '<b class="sbx-ttl">🎬 沙箱画布</b>' +
          '<span class="sbx-sub"></span>' +
          '<span class="sbx-grow"></span>' +
          '<button class="sbx-btn" data-a="replay" type="button" title="从头重播">⏮ 重播</button>' +
          '<button class="sbx-btn" data-a="play" type="button" title="播放 / 暂停（空格）">⏸ 暂停</button>' +
          '<select class="sbx-btn sbx-sel" data-a="speed" title="回放速度">' +
            '<option value="0.5">0.5×</option>' +
            '<option value="1" selected>1×</option>' +
            '<option value="2">2×</option>' +
            '<option value="4">4×</option>' +
          '</select>' +
          '<button class="sbx-btn" data-a="size" type="button" title="卡片 / 全屏">▭ 卡片</button>' +
           '<label class="sbx-btn sbx-chk" title="自动录像：任务进行时边跑边录，结束后可直接导出"><input type="checkbox" data-a="rec"> ⏺ 录像</label>' +
            '<button class="sbx-btn" data-a="export" type="button" title="导出过程录像（webm）">⬇ 导出</button>' +
            '<button class="sbx-btn" data-a="prev" type="button" title="展开 / 收起右侧半屏（成品 + 子智能体实时工作）—— 随时可用">◧ 侧栏</button>' +
           '<button class="sbx-btn sbx-x" data-a="close" type="button">✕ 退出</button>' +
        '</div>' +
        '<div class="sbx-subs" hidden></div>' +
        '<div class="sbx-body"><canvas class="sbx-cv"></canvas></div>' +
        '<div class="sbx-prev" hidden></div>' +
        '<div class="sbx-foot">Esc 退出 · 空格 播放/暂停 · 滚轮 / 拖右侧滑块 回看以前的步骤（双击画布回到最新） · 点分支的圆 展开/收起该智能体详情 · 「◧ 侧栏」随时折叠/展开右侧半屏</div>' +
      '</div>';
    document.body.appendChild(mask);

    var cv = mask.querySelector(".sbx-cv");
    S.ov = {
      mask: mask,
      panel: mask.querySelector(".sbx-panel"),
      cv: cv,
      ctx: cv.getContext("2d"),
      sub: mask.querySelector(".sbx-sub"),
      subs: mask.querySelector(".sbx-subs"),
      prev: mask.querySelector(".sbx-prev"),
      btnPlay: mask.querySelector('[data-a="play"]'),
      btnSize: mask.querySelector('[data-a="size"]'),
      btnReplay: mask.querySelector('[data-a="replay"]'),
      btnPrev: mask.querySelector('[data-a="prev"]'),
      selSpeed: mask.querySelector('[data-a="speed"]'),
      chkRec: mask.querySelector('[data-a="rec"]'),
      dot: mask.querySelector(".sbx-dot")
    };

    mask.addEventListener("click", function (e) {
      var t = e.target;
      var b = (t && t.closest) ? t.closest("[data-a]") : null;
      if (!b) {
        // 点卡片浮层外面的灰底 = 退出
        if (t === mask && mask.classList.contains("card")) closeOverlay();
        return;
      }
      var a = b.getAttribute("data-a");
      var st = S.ovState;
      if (a === "close") { closeOverlay(); }
      else if (a === "replay") {
        if (!S.ovTl) return;
        st.replay = true; st.clock = 0; st.playing = true; st.scroll = 0; st.follow = true;
        kick(); syncOv();
      } else if (a === "play") {
        if (!S.ovTl) return;
        if (!st.replay) { st.replay = true; st.clock = 0; st.playing = true; }
        else st.playing = !st.playing;
        kick(); syncOv();
      } else if (a === "size") {
        mask.classList.toggle("card");
        mask.classList.toggle("full");
        syncOv(); kick();
      } else if (a === "export") {
        exportVideo();
      } else if (a === "prev") {
        // ★ 2026-12-21：右侧半屏 —— 不管有没有内容，随时可折叠 / 展开（像终端）
        S.dock.open = !S.dock.open;
        _prevKey = "";
        renderDock(S.ovTl || S.tl);
        syncOv();
        kick();
      }
    });
    // ★ 2026-12-21（用户要求）：右侧半屏里的交互 —— 点子智能体卡看它实时工作 / 点步骤展开收起
    S.ov.prev.addEventListener("click", function (e) {
      var t = e.target;
      if (!t || !t.closest) return;
      var tl = S.ovTl || S.tl;
      if (!tl) return;
      if (t.closest("[data-dback]")) {
        S.dock.sel = null; S.selSub = null;
        renderDock(tl); renderSubs(tl); kick();
        return;
      }
      if (t.closest("[data-dexp]")) { _dockAllSteps(tl, true); return; }
      if (t.closest("[data-dcol]")) { _dockAllSteps(tl, false); return; }
      var card = t.closest("[data-dsid]");
      if (card) {
        var sid = card.getAttribute("data-dsid");
        S.dock.sel = sid; S.dock.tab = "subs"; S.dock.open = true; S.selSub = sid;
        renderDock(tl); renderSubs(tl); syncOv(); kick();
        return;
      }
      var sh = t.closest(".sbx-dstep-hd");
      if (sh && sh.parentNode) {
        var box = sh.parentNode;
        var j = parseInt(box.getAttribute("data-si"), 10);
        var sub = _dockSub(tl, S.dock.sel);
        if (sub && sub.steps && sub.steps[j]) {
          var cur = sub.steps[j]._open != null ? sub.steps[j]._open : (j >= sub.steps.length - 1);
          sub.steps[j]._open = !cur;
          box.classList.toggle("open", !!sub.steps[j]._open);
        }
      }
    });
    // ★ 2026-12-21：点协同区标题 → 整块折叠 / 展开（高度过渡动画）
    // ★ 2026-12-20：点子智能体列表里的一行 → 展开/收起详情 + 画布上高亮那条分支
    S.ov.subs.addEventListener("click", function (e) {
      var hd = (e.target && e.target.closest) ? e.target.closest('[data-a="subsfold"]') : null;
      if (hd) {
        S.subsOpen = !S.subsOpen;
        if (S.ovTl) renderSubs(S.ovTl);
        return;
      }
      var row = (e.target && e.target.closest) ? e.target.closest(".sbx-srow") : null;
      if (!row) return;
      var id = row.getAttribute("data-sid");
      var tl = S.ovTl;
      if (!tl || !tl.subs) return;
      var found = null, i;
      for (i = 0; i < tl.subs.length; i++) if (tl.subs[i].id === id) { found = tl.subs[i]; break; }
      if (!found) return;
      found._open = !found._open;
      S.selSub = found._open ? id : null;
      // ★ 2026-12-21：点开某个人 → 右侧半屏同步切到「它的实时工作」
      if (found._open) { S.dock.sel = id; S.dock.tab = "subs"; S.dock.open = true; renderDock(tl); syncOv(); }
      else if (S.dock.sel === id) { S.dock.sel = null; renderDock(tl); }
      renderSubs(tl);
      kick();
    });
    S.ov.selSpeed.addEventListener("change", function () {
      if (S.ovState) S.ovState.speed = parseFloat(this.value) || 1;
    });
    S.ov.chkRec.addEventListener("change", function () {
      try { localStorage.setItem(LS_REC, this.checked ? "1" : "0"); } catch (e) {}
      if (this.checked && S.tl && S.tl.live && !S.rec) startRecorder(S.tl);
      toast(this.checked ? "自动录像已开：任务进行时边跑边录" : "自动录像已关：仍可点「⬇ 导出录像」按回放录制");
    });

    // ★ 2026-12-20：画布支持手动滚动（滚轮 / 拖右侧滑块 / 点轨道），回看以前的步骤；
    //   往上滚 = 脱离自动跟随，滚回底部（或双击画布）= 恢复跟随最新一笔。
    cv.addEventListener("wheel", function (e) {
      var st = S.ovState;
      if (!st || !st.maxScroll) return;
      e.preventDefault();
      st.scroll = clamp(st.scroll + (e.deltaY || 0), 0, st.maxScroll);
      st.follow = st.scroll >= st.maxScroll - 4;
      kick();
    }, { passive: false });
    var _sbDrag = null;
    cv.addEventListener("mousedown", function (e) {
      var st = S.ovState;
      if (!st || !st.maxScroll || !st.sbTrack) return;
      var rc = cv.getBoundingClientRect();
      var x = e.clientX - rc.left, y = e.clientY - rc.top;
      var tk = st.sbTrack;
      if (x < tk.x - 10 || x > tk.x + tk.w + 10) return;
      e.preventDefault();
      if (y < tk.thumbY || y > tk.thumbY + tk.thumbH) {
        var rr = clamp((y - tk.y - tk.thumbH / 2) / Math.max(1, tk.h - tk.thumbH), 0, 1);
        st.scroll = rr * st.maxScroll;
        st.follow = st.scroll >= st.maxScroll - 4;
        kick();
      }
      _sbDrag = { y: y, s0: st.scroll, trackH: Math.max(1, tk.h - tk.thumbH) };
    });
    window.addEventListener("mousemove", function (e) {
      if (!_sbDrag || !S.ovState || !S.ovState.maxScroll) return;
      var st = S.ovState;
      var rc = cv.getBoundingClientRect();
      var dy = (e.clientY - rc.top) - _sbDrag.y;
      st.scroll = clamp(_sbDrag.s0 + dy / _sbDrag.trackH * st.maxScroll, 0, st.maxScroll);
      st.follow = st.scroll >= st.maxScroll - 4;
      kick();
    });
    window.addEventListener("mouseup", function () { _sbDrag = null; });
    // ★ 2026-12-26（用户要求）：按住分工表标题条 → 拖动整块面板（只平移，卡片不变形；
    //   拖不出画布，面板不透明所以不会和背景文字叠在一起）
    var _brDrag = null;
    cv.addEventListener("mousedown", function (e) {
      var st = S.ovState;
      if (!st || !st.branchHead) return;
      var rc = cv.getBoundingClientRect();
      var x = e.clientX - rc.left, y = e.clientY - rc.top;
      var hd = st.branchHead;
      if (x < hd.x || x > hd.x + hd.w || y < hd.y || y > hd.y + hd.h) return;
      var fh = st.branchFoldHit;
      if (fh && x >= fh.x && x <= fh.x + fh.w) return;   // 点在「收起」上 → 交给 click
      e.preventDefault();
      var o = S.branchOff || { x: 0, y: 0 };
      _brDrag = { x: x, y: y, ox: o.x, oy: o.y, box: st.branchBox };
    });
    window.addEventListener("mousemove", function (e) {
      if (!_brDrag) return;
      var rc = cv.getBoundingClientRect();
      var b = _brDrag.box || { minX: -400, maxX: 0, minY: 0, maxY: 400 };
      S.branchOff = {
        x: clamp(_brDrag.ox + (e.clientX - rc.left) - _brDrag.x, b.minX, b.maxX),
        y: clamp(_brDrag.oy + (e.clientY - rc.top) - _brDrag.y, b.minY, b.maxY)
      };
      kick();
    });
    window.addEventListener("mouseup", function () { _brDrag = null; });
    cv.addEventListener("dblclick", function () {
      var st = S.ovState;
      if (!st) return;
      st.follow = true;
      kick();
    });
    // ★ 2026-12-21（用户要求）：点分支上的「圆」= 展开 / 收起这个子智能体的分支详情（带过渡动画），
    //   同时右侧半屏切到它的实时工作详情。
    function _hitBranch(e) {
      var st = S.ovState;
      if (!st || !st.bhits || !st.bhits.length) return null;
      var rc = cv.getBoundingClientRect();
      var x = e.clientX - rc.left, y = e.clientY - rc.top, i2;
      for (i2 = 0; i2 < st.bhits.length; i2++) {
        var b = st.bhits[i2];
        if ((x - b.x) * (x - b.x) + (y - b.y) * (y - b.y) <= b.r * b.r) return b;
      }
      return null;
    }
    // ★ 2026-12-21（用户要求）：点时间线上的「圆」= 展开 / 收起这一步的详细过程（再点一次收回）
    function _hitStep(e) {
      var st = S.ovState;
      if (!st || !st.shits || !st.shits.length) return null;
      var rc = cv.getBoundingClientRect();
      var x = e.clientX - rc.left, y = e.clientY - rc.top, i3;
      var H = cv.clientHeight, topBar = H >= 260 ? 74 : 0;   // 顶部信息条盖住的那一段点不到
      for (i3 = st.shits.length - 1; i3 >= 0; i3--) {
        var b = st.shits[i3];
        var sy = b.y - (st.scroll || 0);   // 命中区是内容坐标，要减掉滚动量换成屏幕坐标
        if (sy < topBar - 4 || sy > H) continue;
        if ((x - b.x) * (x - b.x) + (y - sy) * (y - sy) <= b.r * b.r) return b;
      }
      return null;
    }
    cv.addEventListener("mousemove", function (e) {
      if (_hitStep(e) || _hitBranch(e)) { cv.style.cursor = "pointer"; return; }
      var stc = S.ovState;
      if (stc && (stc.branchToggle || stc.branchFoldHit)) {
        var rc = cv.getBoundingClientRect();
        var mx = e.clientX - rc.left, my = e.clientY - rc.top;
        var bt2 = stc.branchToggle || stc.branchFoldHit;
        if (mx >= bt2.x && mx <= bt2.x + bt2.w && my >= bt2.y && my <= bt2.y + bt2.h) {
          cv.style.cursor = "pointer"; return;
        }
        var hd2 = stc.branchHead;
        if (hd2 && mx >= hd2.x && mx <= hd2.x + hd2.w && my >= hd2.y && my <= hd2.y + hd2.h) {
          cv.style.cursor = "move"; return;
        }
      }
      cv.style.cursor = "";
    });
    cv.addEventListener("click", function (e) {
      // ★ 2026-12-26（用户要求）：点「▾ 收起」/「▸ 展开」= 折叠 / 展开整张分工表
      var st0 = S.ovState;
      if (st0) {
        var rc0 = cv.getBoundingClientRect();
        var cx0 = e.clientX - rc0.left, cy0 = e.clientY - rc0.top;
        var bt = st0.branchToggle || st0.branchFoldHit;
        if (bt && cx0 >= bt.x && cx0 <= bt.x + bt.w && cy0 >= bt.y && cy0 <= bt.y + bt.h) {
          S.branchFold = !S.branchFold;
          kick();
          return;
        }
      }
      var hs = _hitStep(e);
      if (hs) {
        var tlS = S.ovTl;
        var stepS = tlS && tlS.steps && tlS.steps[hs.i];
        if (stepS) {
          stepS._open = !stepS._open;
          stepS._rev0 = stepS._open ? Date.now() : 0;   // 展开时正文从头流式写出
          kick();
          return;
        }
      }
      var h = _hitBranch(e);
      if (!h) return;
      var tl = S.ovTl;
      if (!tl || !tl.subs) return;
      var s = null, i2;
      for (i2 = 0; i2 < tl.subs.length; i2++) if (tl.subs[i2].id === h.id) { s = tl.subs[i2]; break; }
      if (!s) return;
      s._open = !s._open;
      S.selSub = s.id;
      if (S.dock) { S.dock.sel = s.id; S.dock.tab = "subs"; S.dock.open = true; }
      renderSubs(tl);
      renderDock(tl);
      syncOv();
      kick();
    });

    document.addEventListener("keydown", function (e) {
      if (!S.ov || S.ov.mask.hidden) return;
      if (e.key === "Escape") { e.preventDefault(); closeOverlay(); }
      else if (e.key === " " || e.code === "Space") {
        var tag = (e.target && e.target.tagName) || "";
        if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
        e.preventDefault();
        if (S.ovState && S.ovTl) {
          if (!S.ovState.replay) { S.ovState.replay = true; S.ovState.clock = 0; S.ovState.playing = true; }
          else S.ovState.playing = !S.ovState.playing;
          kick(); syncOv();
        }
      }
    });
    return S.ov;
  }

  function syncOv() {
    var ov = S.ov;
    if (!ov) return;
    var tl = S.ovTl, st = S.ovState;
    if (!tl || !st) return;
    var live = !!tl.live;
    ov.dot.classList.toggle("off", !live);
    ov.btnPlay.disabled = live;
    ov.btnPlay.textContent = (st.replay && st.playing) ? "⏸ 暂停" : "▶ 播放";
    ov.selSpeed.disabled = live;
    ov.btnSize.textContent = ov.mask.classList.contains("card") ? "⛶ 全屏" : "▭ 卡片";
    if (ov.btnPrev) {
      ov.btnPrev.textContent = S.dock.open ? "◧ 侧栏·开" : "◧ 侧栏";
      ov.btnPrev.title = S.dock.open ? "点一下收起右侧半屏（随时可再展开）"
        : "点一下展开右侧半屏（成品预览 + 子智能体实时工作）";
    }
    ov.chkRec.checked = recOn();
    var head = tl.prompt ? ("「" + String(tl.prompt).replace(/\s+/g, " ").slice(0, 30) + "」 · ") : "";
    ov.sub.textContent = head + (tl.steps ? tl.steps.length : 0) + " 步"
      + (live ? " · 进行中" : " · 用时 " + fmtTime((tl.endedAt || Date.now()) - tl.t0));
  }

  function openOverlay(tl) {
    ensureOverlay();
    var t = tl || S.tl || loadLast();
    if (!t) { toast("还没有沙箱过程 —— 先让 AI 干点活吧"); return; }
    S.ovTl = t;
    S.selSub = null;
    S.pickKey = "";
    // 每次打开浮层，子智能体列表都从「收起」开始（整块默认展开，行详情收起）
    S.subsOpen = true;
    if (t.subs) for (var si2 = 0; si2 < t.subs.length; si2++) t.subs[si2]._open = false;
    // 每次打开浮层，时间线上的步骤详情都从「收起」开始
    if (t.steps) for (var si3 = 0; si3 < t.steps.length; si3++) { t.steps[si3]._open = false; t.steps[si3]._anim = 0; t.steps[si3]._rev0 = 0; }
    S.ovState = { replay: !t.live, clock: 0, playing: true, speed: 1, scroll: 0, follow: true };
    // ★ 2026-12-21：右侧半屏默认展开（有成品看成品，没有就看智能体实时工作）
    S.dock = { open: true, tab: ((t.artifacts && t.artifacts.length) ? "art" : "subs"), sel: null };
    if (S.ov._dockBody) S.ov._dockBody.removeAttribute("data-k");
    S.ov.mask.hidden = false;
    _prevKey = "";
    renderDock(t);
    renderSubs(t);
    syncOv();
    kick();
  }

  function closeOverlay() {
    if (!S.ov) return;
    stopDocTimer();
    S.ov.mask.hidden = true;
    S.ovTl = null;
    S.ovState = null;
  }

  // ---------------------------------------------------------------- 录像
  function pickMime() {
    var list = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"];
    for (var i = 0; i < list.length; i++) {
      try { if (window.MediaRecorder && MediaRecorder.isTypeSupported(list[i])) return list[i]; } catch (e) {}
    }
    return "";
  }

  function startRecorder(tl) {
    if (!window.MediaRecorder || !tl) return;
    try {
      var c = document.createElement("canvas");
      c.width = 960; c.height = 540;
      var ctx = c.getContext("2d");
      var stream = c.captureStream(15);
      var mime = pickMime();
      var rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      S.recChunks = [];
      rec.ondataavailable = function (e) { if (e.data && e.data.size) S.recChunks.push(e.data); };
      rec.onstop = function () {
        try {
          var b = new Blob(S.recChunks, { type: mime || "video/webm" });
          // 空录像（刚开始就结束）不要当成品，导出时会回退到「按回放重新录」
          if (b.size > 1000) { S.lastBlob = b; S.lastBlobTl = tl; }
        } catch (e) {}
        S.rec = null; S.recCtx = null; S.recTl = null; S.recSt = null;
      };
      rec.start(1000);
      S.rec = rec; S.recCtx = ctx; S.recTl = tl; S.recSt = { scroll: 0, replay: false, noAnim: true };
      kick();
    } catch (e) { S.rec = null; }
  }

  function downloadBlob(blob, name) {
    try {
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      setTimeout(function () {
        try { a.remove(); URL.revokeObjectURL(url); } catch (e) {}
      }, 4000);
    } catch (e) { toast("下载失败：" + (e && e.message || e)); }
  }

  function stamp() {
    var d = new Date();
    var p = function (x) { return (x < 10 ? "0" : "") + x; };
    return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + "-" + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
  }

  // 没有现成录像（自动录像关着 / 中途才开）→ 按回放重新渲染一遍再录
  function recordReplay(tl) {
    return new Promise(function (resolve) {
      try {
        if (!window.MediaRecorder) { resolve(null); return; }
        var c = document.createElement("canvas");
        c.width = 960; c.height = 540;
        var ctx = c.getContext("2d");
        var stream = c.captureStream(30);
        var mime = pickMime();
        var rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
        var chunks = [];
        rec.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
        rec.onstop = function () {
          try { resolve(new Blob(chunks, { type: mime || "video/webm" })); }
          catch (e) { resolve(null); }
        };
        rec.start();
        var st = { scroll: 0, replay: true };
        var t0 = (window.performance || Date).now();
        var total = tl.steps.length * STEP_MS + 800;
        var loop = function () {
          var clk = (window.performance || Date).now() - t0;
          paint(ctx, 960, 540, tl, Math.min(clk, total), "full", st);
          if (clk < total) requestAnimationFrame(loop);
          else { try { rec.stop(); } catch (e) { resolve(null); } }
        };
        requestAnimationFrame(loop);
      } catch (e) { resolve(null); }
    });
  }

  function exportVideo() {
    var tl = S.ovTl || S.tl;
    if (!tl || !tl.steps || !tl.steps.length) { toast("还没有内容可以导出"); return; }
    if (S.lastBlob && S.lastBlob.size > 1000 && S.lastBlobTl === tl) {
      downloadBlob(S.lastBlob, "沙箱过程_" + stamp() + ".webm");
      toast("已导出过程录像");
      return;
    }
    toast("正在按回放生成录像…（约 " + Math.max(2, Math.round(tl.steps.length * STEP_MS / 1000)) + " 秒）");
    recordReplay(tl).then(function (blob) {
      if (!blob) { toast("这台环境不支持录像导出"); return; }
      S.lastBlob = blob; S.lastBlobTl = tl;
      downloadBlob(blob, "沙箱过程_" + stamp() + ".webm");
      toast("已导出过程录像");
    });
  }

  // ---------------------------------------------------------------- 主循环
  function kick() {
    if (S.raf) return;
    S.lastFrame = 0;
    S.raf = requestAnimationFrame(tick);
  }

  // 时间线的「当前时钟」。
  // ⚠️ 结束后要多给一个落笔时长：最后一步的 t 常常等于 endedAt，
  //    不补这一下它的进度是 0 —— 画布上就少最后一笔（实测：出错那一步直接看不见）。
  function clockOf(tl) {
    if (!tl) return 0;
    if (tl.live) return Date.now() - tl.t0;
    return ((tl.endedAt || Date.now()) - tl.t0) + DUR_LIVE + 200;
  }

  function tick(ts) {
    S.raf = 0;
    var dt = S.lastFrame ? Math.min(120, ts - S.lastFrame) : 16;
    S.lastFrame = ts;
    var need = false;

    // ① 聊天区小画布（实时）
    if (S.tl && S.mini && S.mini.cv && S.mini.cv.isConnected) {
      var m = sizeCanvas(S.mini.cv, S.mini.ctx);
      var mclk = clockOf(S.tl);
      paint(S.mini.ctx, m.w, m.h, S.tl, mclk, "mini", S.mini.st);
      if (S.tl.live) need = true;
    }

    // ② 浮层（全屏 / 半屏）
    if (S.ov && !S.ov.mask.hidden && S.ovTl && S.ovState) {
      var st = S.ovState;
      if (st.replay) {
        if (st.playing) {
          st.clock += dt * st.speed;
          var total = S.ovTl.steps.length * STEP_MS + 700;
          if (st.clock >= total) { st.clock = total; st.playing = false; syncOv(); }
          need = true;
        }
      } else {
        st.clock = clockOf(S.ovTl);
        if (S.ovTl.live) need = true;
      }
      var o = sizeCanvas(S.ov.cv, S.ov.ctx);
      paint(S.ov.ctx, o.w, o.h, S.ovTl, st.clock, "full", st);
      // ★ 2026-12-21：分支展开 / 收起的过渡动画还没走完 → 下一帧继续画
      if (st.animating) { st.animating = false; need = true; }
    }

    // ③ 录像画布（自动录像开着的时候）
    if (S.rec && S.recCtx && S.recTl) {
      var rclk = clockOf(S.recTl);
      paint(S.recCtx, 960, 540, S.recTl, rclk, "full", S.recSt);
      need = true;
    }

    if (need) S.raf = requestAnimationFrame(tick);
    else S.lastFrame = 0;
  }

  // ---------------------------------------------------------------- 对外接口
  function begin(prompt, opts) {
    S.pickKey = "";   // 新一轮开始：成品选择回到「自动跟最新」
    // ★ 2026-12-30：上一轮留下的「等子智能体收尾」定时器作废（别把新一轮画布改成已完成）
    if (S._subWait) { clearTimeout(S._subWait); S._subWait = 0; }
    // ★ 2026-12-30 修（用户报：@ 员工发送后「智能体」列表整个变空，可员工还在跑）：
    //   中途调整（老板 @ 了员工 / 打断当前轮补一句要求）时，上一轮还在跑的员工必须带进新一轮，
    //   否则新 tl 的 subs 是空的 → 列表显示「还没有子智能体」，后台员工明明还在干活。
    var _prevSubs = (S.tl && S.tl.subs) ? S.tl.subs : [];
    // 上一轮还挂着 live 的，先收尾
    if (S.tl && S.tl.live) {
      S.tl.live = false;
      S.tl.endedAt = S.tl.endedAt || Date.now();
    }
    var tl = {
      id: "s" + Date.now().toString(36) + Math.floor(Math.random() * 1e4).toString(36),
      t0: Date.now(),
      prompt: String(prompt == null ? "" : prompt).replace(/\s+/g, " ").slice(0, 100),
      steps: [],
      live: true,
      endedAt: 0
    };
    if (opts && opts.keepSubs && _prevSubs.length) {
      var _ks = [], _ki;
      for (_ki = 0; _ki < _prevSubs.length; _ki++) {
        var _ps = _prevSubs[_ki];
        if (_ps && _ps.state !== "done" && _ps.state !== "error") {
          // ★ 2026-12-30：标 _carried —— 带过来的旧员工在**收到新事件之前**不算「还在跑」，
          //   否则线程已死时会一直卡在「进行中」、把「已完成」收尾球挡住。
          _ps._carried = 1;
          _ks.push(_ps);
        }
      }
      if (_ks.length) tl.subs = _ks;
    }
    S.tl = tl;
    mountMini(tl);
    updateMiniState(tl);
    updateMiniCaption(tl);
    // ★ 2026-12-31 修（用户报：中断之后重新发送，沙箱画布还停在「中断之后」的旧画面、一直不刷新）：
    //   浮层（半屏 / 全屏）之前一直盯着 S.ovTl —— 那是上一轮（已中断）的时间线；
    //   begin() 换了新的 S.tl，S.ovTl 却没跟着换 → 画布永远在画旧的那一轮。
    //   只要浮层开着，新一轮开始就必须把它切到新的 tl，从头实时画。
    if (S.ov && !S.ov.mask.hidden) {
      S.ovTl = tl;
      S.selSub = null;
      S.pickKey = "";
      S.ovState = { replay: false, clock: 0, playing: true, speed: 1, scroll: 0, follow: true };
      if (!S.dock) S.dock = { open: true, tab: "subs", sel: null };
      S.dock.sel = null;
      S.dock.tab = "subs";
      if (S.ov._dockBody) S.ov._dockBody.removeAttribute("data-k");
      _prevKey = "";
      renderDock(tl);
      renderSubs(tl);
      syncOv();
    }
    if (recOn()) startRecorder(tl);
    kick();
    return tl.id;
  }

  // ---- 模型自我纠错：它自己说「刚才那步弄错了」→ 回溯把对应步骤（或连续几步）标红 + 写错因 ----
  var _SC_RE = /(?:我|刚才|刚刚|上一步|前面|之前)[^。！？\n]{0,12}(?:弄错|搞错|做错|写错|用错|算错|错了|不对|有误|有问题)|(?:刚才|刚刚|上一步|前面|之前)[^。！？\n]{0,10}(?:那一步|那步|这几步|几步|的步骤)[^。！？\n]{0,8}(?:错|不对|有误)|说错了|写错了|搞错了|弄错了|我的错|纠正一下|更正一下|I was wrong|my mistake|I made a mistake/i;
  var _SC_NEG = /(?:没错|没有错|不会错|并无错|不是错)/;
  var _SC_MULTI = /(?:这几步|那几步|前面几步|刚才那几步|连续|都错|全都错)/;

  function selfCorrect(tl, txt) {
    txt = String(txt || "");
    if (!txt || tl._scTxt === txt) return;
    tl._scTxt = txt;
    if (_SC_NEG.test(txt)) return;
    var m = _SC_RE.exec(txt);
    if (!m) return;
    var sent = txt.slice(Math.max(0, m.index - 24), m.index + m[0].length + 72).replace(/\s+/g, " ").trim();
    if (tl._scSent === sent) return;
    tl._scSent = sent;
    var reason = ("模型自我纠错：" + sent).slice(0, 240);
    var want = _SC_MULTI.test(txt) ? 3 : 1;
    var steps = tl.steps || [];
    // 按「组」回溯：tool + 它配对的 result 算同一组（同 label），连着几组就是连续几步
    var groups = [], i, j, s;
    for (i = steps.length - 1; i >= 0; i--) {
      s = steps[i];
      if (!s || s.kind === "think" || s.kind === "answer" || s.kind === "status") continue;
      if (s.kind === "result") {
        j = i - 1;
        while (j >= 0 && steps[j] && (steps[j].kind === "think" || steps[j].kind === "answer" || steps[j].kind === "status")) j--;
        if (j >= 0 && steps[j] && steps[j].kind === "tool" && steps[j].label === s.label) {
          groups.push([steps[j], s]);
          i = j;
          continue;
        }
      }
      groups.push([s]);
    }
    var marked = 0, g, k, st;
    for (g = 0; g < groups.length && marked < want; g++) {
      for (k = 0; k < groups[g].length; k++) {
        st = groups[g][k];
        if (!st.red) { st.red = true; st.reason = reason; st.selfCorrect = true; }
      }
      marked++;
    }
    if (!marked) {
      for (i = steps.length - 2; i >= 0; i--) {
        s = steps[i];
        if (!s || s.red) continue;
        s.red = true; s.reason = reason; s.selfCorrect = true;
        break;
      }
    }
  }

  function event(ev) {
    var tl = S.tl;
    if (!tl || !tl.live || !ev) return;
    var kind = KINDS[ev.kind] ? ev.kind : "status";
    var text = String(ev.text == null ? "" : ev.text);
    var label = String(ev.label || "");
    var now = Date.now() - tl.t0;
    var steps = tl.steps;
    var last = steps[steps.length - 1];

    // 思考 / 作答 是连续流：接到同一步里（间隔 < 9 秒），不刷屏
    if ((kind === "think" || kind === "answer") && last && last.kind === kind && (now - last.t) < 9000) {
      last.text = (String(last.text || "") + text).slice(-600);
      selfCorrect(tl, last.text);
      updateMiniCaption(tl);
      kick();
      return;
    }
    // 完全一样的事件 400ms 内不重复记
    if (last && last.kind === kind && last.label === label && last.text === text && (now - last.t) < 400) return;

    var stp = { kind: kind, label: label, text: text.slice(0, 500), t: now };
    // 模型犯错那一步 → 标红 + 记原因（画布上会特意标出来，也会写进 RSI 账本）
    if (kind === "error") {
      stp.red = true;
      stp.reason = String(ev.reason || text || "模型报错").slice(0, 240);
    }
    steps.push(stp);
    if (kind === "think" || kind === "answer") selfCorrect(tl, stp.text);
    if (steps.length > 220) steps.splice(0, steps.length - 220);
    updateMiniCaption(tl);
    kick();
  }

  // 子智能体内部工具产出的 ui 事件（带 subagent_id）→ 记到那条分支的步骤里
  function subToolUi(u) {
    var tl = S.tl;
    if (!tl) return;
    var s = null, i;
    for (i = 0; i < (tl.subs || []).length; i++) if (tl.subs[i].id === u.subagent_id) { s = tl.subs[i]; break; }
    if (!s) return;
    if (!s.steps) s.steps = [];
    var nm = u.type === "map" ? "地图" : (u.type === "library" ? "文库" : (u.type === "code" ? "代码" : (u.type === "workspace" ? "工作区" : String(u.type))));
    var detail = u.title || u.rel || u.name || u.path || "";
    s.steps.push({ state: "ui", text: "📎 " + nm + (detail ? "：" + String(detail).slice(0, 60) : ""), t: Date.now() });
    if (s.steps.length > 40) s.steps.shift();
    if (u.type === "library") addArt({ type: "doc", title: u.rel || u.name || "文档", path: u.rel || u.name || "" });
    else if (u.type === "map") addArt({ type: "map", title: u.title || "地图卡片", text: "（地图卡片已生成）" });
    renderSubs(tl);
    kick();
  }

  function ui(u) {
    if (!u || !u.type) return;
    if (u.subagent_id) { subToolUi(u); return; }
    if (u.type === "code") {
      event({ kind: "write", label: "写出代码", text: u.title || u.lang || u.name || "" });
      addArt({ type: "code", title: u.title || u.lang || u.name || "代码", text: String(u.code || u.text || "").slice(0, 600) });
    }
    else if (u.type === "typing") event({ kind: "write", label: "逐字写代码", text: u.rel || u.name || "" });
    else if (u.type === "workspace") event({ kind: "write", label: (u.act === "write" ? "写文件" : "改文件"), text: u.rel || u.name || "" });
    else if (u.type === "selfdev") event({ kind: "write", label: "改应用源码", text: u.rel || u.file || u.path || "" });
    else if (u.type === "library") {
      event({ kind: "result", label: "生成文库", text: u.rel || u.name || "" });
      addArt({ type: "doc", title: u.rel || u.name || "文档", path: u.rel || u.name || "" });
    }
    else if (u.type === "map") {
      event({ kind: "result", label: "地图", text: u.title || u.name || "地图卡片" });
      addArt({ type: "map", title: u.title || "地图卡片", text: "（地图卡片已生成，可回到对话查看）" });
    }
    else if (u.type === "sources") event({ kind: "result", label: "检索来源", text: (u.items && u.items.length) ? (u.items.length + " 条") : "" });
    // ★ 2026-12-25（用户要求）：询问卡片在沙箱里也留一步 —— 沙箱画布上看得到「在问老板什么」
    else if (u.type === "ask") {
      var _qs = u.questions || [];
      var _q0 = (_qs[0] || {}).question || "";
      event({ kind: "result", label: "询问老板（" + _qs.length + " 个问题）",
              text: _q0 + (_qs.length > 1 ? " …" : "") });
    }
    else if (u.type === "subagent") subEvent(u);
    else if (u.b64) {
      addArt({ type: "image", title: u.prompt ? String(u.prompt).slice(0, 40) : "图片", thumb: "data:" + (u.mime || "image/png") + ";base64," + u.b64 });
    }
  }

  // ---- 并行子智能体：每个子智能体一张小卡片（状态 / 耗时 / 结论摘要）----
  function sbxEsc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;" }[c];
    });
  }

  function subEvent(u) {
    var tl = S.tl;
    if (!tl || !u) return;
    if (!tl.subs) tl.subs = [];
    var s = null, i;
    for (i = 0; i < tl.subs.length; i++) if (tl.subs[i].id === u.id) { s = tl.subs[i]; break; }
    if (!s) {
      s = { id: u.id || ("sub" + tl.subs.length), name: u.name || "子智能体", state: "run",
            text: "", answer: "", error: "", ms: 0, steps: [], t0: Date.now() };
      tl.subs.push(s);
      // ★ 2026-12-30：带进新一轮的旧员工收到了新事件 → 它确实还在跑，取消 _carried 标记
      if (s._carried) delete s._carried;
    }
    if (u.name) s.name = String(u.name);
    if (u.role) s.role = String(u.role);
    if (u.deps && u.deps.length) s.deps = u.deps;
    if (u.send_to && u.send_to.length) s.send_to = u.send_to;
    if (u.state) s.state = u.state;
    if (u.text) s.text = String(u.text).slice(0, 300);
    if (u.answer) s.answer = String(u.answer).slice(0, 600);
    if (u.error) s.error = String(u.error).slice(0, 300);
    if (u.ms) s.ms = u.ms;
    if (u.task) s.task = String(u.task).slice(0, 400);
    if (u.model) s.model = String(u.model).slice(0, 40);
    if (u.plan) s.plan = String(u.plan).slice(0, 1200);
    if (u.color) s.color = String(u.color).slice(0, 16);
    if (u.deliverable) s.deliverable = String(u.deliverable).slice(0, 200);
    // ★ 2026-12-31（用户报：中层领导卡在「spawn_subagents · 进行中」看不出在等谁）：
    //   等待态只更新卡片上的「状态 / 在等什么」，不往步骤里塞（否则每 15 秒多出一步）
    if (u.state === "wait") {
      // ★ 2026-12-23（用户要求）：上级已做决策（resolved）→ 之前标红的失败/被中止卡片
      //   也要翻成正常色，并把「决策是什么」写在卡片上（不许标红完就没人管）。
      if (u.resolved) {
        s.state = "wait"; s.error = ""; s._resolved = 1;
        s._wait = String(u.wait_for || u.text || "").slice(0, 80);
        s._doing = String(u.text || "").slice(0, 120);
        renderSubs(tl); renderDock(tl); updateMiniState(tl); kick();
        return;
      }
      // 已经完成 / 失败的卡片不许被迟到的 wait 事件翻回「等待中」
      if (s.state === "done" || s.state === "error") return;
      s.state = "wait";
      s._wait = String(u.wait_for || u.text || "").slice(0, 80);
      s._doing = String(u.text || "").slice(0, 120);
      renderSubs(tl); renderDock(tl); updateMiniState(tl); kick();
      return;
    }
    // ★ 2026-12-21：质检监督员的审核明细（谁 / 问题 / 建议）→ 列表里逐条列给用户看；
    //   不通过时自动展开这条，用户不用再去点
    if (u.review && typeof u.review === "object") {
      s.review = u.review;
      s.issues = (u.review.issues && u.review.issues.length) ? u.review.issues : [];
      if (!u.review.pass && s.issues.length && !s._auto) { s._auto = 1; s._open = true; }
    }
    // ★ 2026-12-20：子智能体的每一步记进它自己的分支（不再混进主线），
    //   画布分支 / 浮层卡片都按这个列表实时显示「分步效果」。
    if (!s.steps) s.steps = [];
    var line = String(u.text || u.error || "").slice(0, 120);
    var now = Date.now();
    var last = s.steps[s.steps.length - 1];
    // ★ 2026-12-21（用户要求）：子智能体的**思考过程**逐段记下来（同一段思考接着写，不刷屏）
    if (u.state === "think") {
      var tt = String(u.text || "");
      if (tt) {
        if (last && last.state === "think" && (now - last.t) < 6000) {
          last.text = (String(last.text || "") + tt).slice(-900);
          last.t = now;
        } else {
          s.steps.push({ state: "think", text: tt.slice(0, 900), t: now, _k: "think" });
          if (s.steps.length > 120) s.steps.shift();
        }
      }
      renderSubs(tl); renderDock(tl); kick();
      return;
    }
    var tag = (u.state || "") + "|" + line;
    if (!last || last._k !== tag) {
      var pre = u.state === "tool" ? "🔧 " : (u.state === "done" ? "✓ " : (u.state === "error" ? "⚠ " : ""));
      s.steps.push({ state: u.state || "", text: pre + line, _k: tag, t: now });
      if (s.steps.length > 120) s.steps.shift();
    }
    renderSubs(tl);
    renderDock(tl);
    // ★ 2026-12-30：子智能体状态变了 → mini 的「进行中 / 已完成」也跟着更新
    //   （否则某个员工在 end() 之后才报 done，画布出球了、mini 文案还停在「进行中」）
    updateMiniState(tl);
    kick();
  }

  // ★ 2026-12-21：子智能体「协同区」—— 整块可折叠（grid 0fr/1fr 高度过渡），每行可展开详情（同样带高度动画）；
  //   质检监督员不通过时，把每条问题（谁 / 问题 / 建议）逐条列出来。
  //   增量更新 DOM（不再每次整块 innerHTML 重写），否则动画会被打断、滚动位置也会丢。
  // ★ 2026-12-21（用户要求）：质检结果的**严谨程度** —— 把握多少、哪些没法核实，
  //   用不同字号 / 字体 / 颜色区分（把握高=绿、中=橙、低=红；无法核实=灰斜体）。
  function sbxRigorHtml(rv) {
    if (!rv) return "";
    var g = "";
    if (rv.confidence != null && rv.confidence !== "") {
      var c = Math.round(Number(rv.confidence) * 100);
      if (!isNaN(c)) {
        var cc = c >= 80 ? "hi" : (c >= 55 ? "mid" : "lo");
        g += '<span class="sbx-rg-c ' + cc + '">把握 ' + c + '%</span>';
      }
    }
    if (rv.rigor) g += '<div class="sbx-rg-t">严谨度说明：' + sbxEsc(rv.rigor) + '</div>';
    if (rv.cannot_verify && rv.cannot_verify.length) {
      g += '<div class="sbx-rg-nv"><b>⚠ 质检员没把握 / 无法核实（已明说）：</b>';
      for (var k = 0; k < rv.cannot_verify.length; k++) {
        g += '<div>· ' + sbxEsc(rv.cannot_verify[k]) + '</div>';
      }
      g += '</div>';
    }
    return g;
  }

  function subDetailHtml(s, cls) {
    var j, stps = s.steps || [], iss = s.issues || [];
    var isRv = (s.role === "监督员");
    var stt = cls === "err" ? (isRv ? "质检未通过" : "失败") : (cls === "ok" ? "已完成" : "进行中");
    var h = '<div class="sbx-sdmeta">状态：' + stt + ' · 步骤 ' + stps.length +
            (s.ms ? ' · 耗时 ' + (s.ms / 1000).toFixed(1) + 's' : '') + '</div>';
    if (s._eid) h += '<div class="sbx-sdmeta">工号：' + sbxEsc(s._eid) + '</div>';
    if (s.role) h += '<div class="sbx-sdmeta">角色：' + sbxEsc(s.role) + '</div>';
    // ★ 2026-12-21（用户要求）：点员工能看到他的详细分工（任务 / 交付物要求）
    if (s.task) h += '<div class="sbx-sdmeta sbx-sdjob"><b>分工：</b>' + sbxEsc(s.task) + '</div>';
    if (s.deliverable) h += '<div class="sbx-sdmeta"><b>交付物要求：</b>' + sbxEsc(s.deliverable) + '</div>';
    if (s.deps && s.deps.length) h += '<div class="sbx-sdmeta">依赖：' + sbxEsc(s.deps.join("、")) + '</div>';
    if (s.send_to && s.send_to.length) h += '<div class="sbx-sdmeta">结论交给：' + sbxEsc(s.send_to.join("、")) + '</div>';
    if (stps.length) {
      for (j = 0; j < stps.length; j++) {
        var q = stps[j];
        // ★ 2026-12-27（用户改）：不再给每一步盖小勾；做完的步骤只保留浅绿底，完成图标统一放列表末尾
        var _sdDone = q.state !== "error" && (q.state === "done" || q.state === "ui" ||
                       s.state === "done" || j < stps.length - 1);
        h += '<div class="sbx-sdstep' + (q.state === "error" ? " err" : (_sdDone ? " done" : "")) + '">' +
             '<b>' + (j + 1) + '.</b>' + sbxEsc(q.text) + '</div>';
      }
    } else {
      h += '<div class="sbx-sdstep">还没有步骤…</div>';
    }
    if (iss.length) {
      h += '<div class="sbx-sdrev"><div class="sbx-sdrvh">⚠ 质检未通过 · ' + iss.length + ' 处问题</div>';
      for (j = 0; j < iss.length; j++) {
        var x = iss[j] || {};
        h += '<div class="sbx-sdri"><span class="sbx-sdrwho">' + sbxEsc(x.who || "整体") + '</span>' +
             '<span class="sbx-sdrp">' + sbxEsc(x.problem || "（未写明问题）") + '</span>' +
             (x.fix ? '<span class="sbx-sdrf">→ 建议：' + sbxEsc(x.fix) + '</span>' : '') + '</div>';
      }
      h += sbxRigorHtml(s.review) + '</div>';
    } else if (s.review && s.review.pass) {
      h += '<div class="sbx-sdrev ok"><div class="sbx-sdrvh">✓ 质检通过' +
           (s.review.score != null ? ' · ' + sbxEsc(s.review.score) + ' 分' : '') + '</div>' +
           sbxRigorHtml(s.review) + '</div>';
    }
    if (s.answer) h += '<div class="sbx-sdans"><b>结论</b>' + sbxEsc(s.answer) + '</div>';
    if (s.error) h += '<div class="sbx-sderr"><b>错误</b>' + sbxEsc(s.error) + '</div>';
    return h;
  }

  function renderSubs(tl) {
    var ov = S.ov;
    if (!ov || !ov.subs) return;
    var subs = (tl && tl.subs) || [];
    // ★ 2026-12-21（用户要求）：三套名单（这里 / 右侧「智能体」tab / 协作室成员条）
    //   共用同一份 team（唯一数据源）—— 这里原来直接读 tl.subs，上一轮的旧卡片也在，
    //   跟另外两处对不上（用户报：左边 7 个、右边 4 个，名字也对不上）。
    if (_teamCache) subs = _teamAlign(subs, _teamCache);
    _teamPull();   // ★ 2026-12-21：每次都拉（内部 1500ms 节流）—— 原来只在没缓存时拉一次，名单永不刷新
    if (!subs.length) { ov.subs.hidden = true; ov.subs.innerHTML = ""; ov._subBox = null; return; }
    ov.subs.hidden = false;
    var B = ov._subBox;
    if (!B || ov.subs.getAttribute("data-tl") !== String(tl.t0 || 0)) {
      ov.subs.setAttribute("data-tl", String(tl.t0 || 0));
      ov.subs.innerHTML =
        '<div class="sbx-slhd" data-a="subsfold">' +
          '<span class="sbx-scaret">▾</span>' +
          '<span>👥 智能体名单 <b class="sbx-slcnt"></b> 人（与右侧「智能体」/ 协作室同一份）</span>' +
          '<span class="sbx-slst"></span>' +
          '<span class="sbx-sltip">点标题折叠 / 展开 · 点员工卡看详情</span>' +
        '</div>' +
        '<div class="sbx-slbody"><div class="sbx-slinner"></div></div>';
      B = ov._subBox = {
        cnt: ov.subs.querySelector(".sbx-slcnt"),
        st: ov.subs.querySelector(".sbx-slst"),
        caret: ov.subs.querySelector(".sbx-scaret"),
        inner: ov.subs.querySelector(".sbx-slinner"),
        items: {}
      };
    }
    var run = 0, ok = 0, err = 0, wait = 0, i, alive = {};
    for (i = 0; i < subs.length; i++) {
      if (subs[i].state === "error") err++;
      else if (subs[i].state === "done") ok++;
      else if (subs[i].state === "wait") wait++;
      else run++;
    }
    var sum = [];
    if (run) sum.push("进行中 " + run);
    if (wait) sum.push("等待 " + wait);
    if (ok) sum.push("完成 " + ok);
    if (err) sum.push("失败 " + err);
    B.cnt.textContent = subs.length;
    B.st.textContent = sum.join(" · ");
    ov.subs.classList.toggle("fold", !S.subsOpen);
    B.caret.textContent = S.subsOpen ? "▾" : "▸";
    for (i = 0; i < subs.length; i++) {
      var s = subs[i];
      alive[s.id] = 1;
      var it = B.items[s.id];
      if (!it) {
        var el = document.createElement("div");
        el.className = "sbx-sitem";
        el.innerHTML =
          '<div class="sbx-srow">' +
            '<span class="sbx-sava"></span>' +
            '<span class="sbx-sinfo">' +
              '<span class="sbx-snmline"><span class="sbx-seid" hidden></span><span class="sbx-sname"></span><span class="sbx-sic"></span></span>' +
              '<span class="sbx-sroles"><span class="sbx-srole" hidden></span><span class="sbx-siss" hidden></span></span>' +
            '</span>' +
            '<span class="sbx-scar">▸</span>' +
            '<span class="sbx-spbar"><i></i></span>' +
            '<span class="sbx-smeta"></span>' +
          '</div>' +
          '<div class="sbx-sdet"><div class="sbx-sdetin"></div></div>';
        el.firstChild.setAttribute("data-sid", s.id);
        B.inner.appendChild(el);
        it = B.items[s.id] = {
          el: el, row: el.firstChild,
          ic: el.querySelector(".sbx-sic"), nm: el.querySelector(".sbx-sname"),
          eid: el.querySelector(".sbx-seid"),
          ava: el.querySelector(".sbx-sava"),
          role: el.querySelector(".sbx-srole"), iss: el.querySelector(".sbx-siss"),
          bar: el.querySelector(".sbx-spbar i"), meta: el.querySelector(".sbx-smeta"),
          car: el.querySelector(".sbx-scar"), det: el.querySelector(".sbx-sdetin"),
          sig: ""
        };
      }
      var cls = s.state === "error" ? "err" : (s.state === "done" ? "ok" : "run");
      var stps = s.steps || [];
      var pct = (cls === "ok" || cls === "err") ? 100 : Math.min(92, 8 + stps.length * 14);
      var open = !!s._open;
      var nIss = (s.issues && s.issues.length) || 0;
      it.el.className = "sbx-sitem " + cls + (open ? " open" : "");
      it.row.className = "sbx-srow " + cls + (open ? " open" : "");
      it.ic.textContent = cls === "err" ? "⚠" : (cls === "ok" ? "✓" : "⏳");
      it.nm.textContent = s.name || "子智能体";
      it.eid.textContent = s._eid || "";
      it.eid.hidden = !s._eid;
      it.ava.textContent = String(s.name || "员").replace(/\s+/g, "").slice(0, 1) || "员";
      it.ava.title = (s.name || "子智能体") + (s.role ? " · " + s.role : "");
      // ★ 2026-12-21（用户要求）：同首字的不同员工用不同颜色（后端按名册分配）
      it.ava.style.background = s.color || "";
      it.role.textContent = s.role || "";
      it.role.hidden = !s.role;
      it.iss.hidden = !nIss;
      if (nIss) it.iss.textContent = "⚠ " + nIss + " 处问题";
      it.bar.style.width = pct + "%";
      it.bar.className = cls;
      // ★ 2026-12-31：等待中不再显示「进行中」—— 写清在等什么（等组员交差 1/3…）
      it.meta.textContent = (cls === "err" ? "失败" : (cls === "ok" ? "已完成"
        : (s.state === "wait" ? "等待：" + String(s._wait || s._doing || "等上级决策").slice(0, 26)
                              : "进行中"))) +
        " · " + stps.length + " 步" + (s.ms ? " · " + (s.ms / 1000).toFixed(1) + "s" : "");
      it.car.textContent = open ? "▾" : "▸";
      // 详情：内容没变就不动它（免得把正在跑的展开动画打断 / 把滚动条弹回顶部）
      var sig = open ? [s.state, stps.length, s.ms || 0, s.answer || "", s.error || "",
                        (s.deps || []).join(","), (s.send_to || []).join(","), nIss,
                        s.review ? String(s.review.pass) : "",
                        s._wait || "", s._doing || "",
                        stps.length ? String(stps[stps.length - 1].text || "") : ""].join("|") : "";
      if (it.sig !== sig) { it.sig = sig; it.det.innerHTML = open ? subDetailHtml(s, cls) : ""; }
    }
    for (var k in B.items) {
      if (alive[k]) continue;
      var o = B.items[k];
      if (o.el.parentNode) o.el.parentNode.removeChild(o.el);
      delete B.items[k];
    }
  }

  // ---- 成品预览：把工具产出的东西攒起来，浮层里实时显示最新一件 ----
  function addArt(a) {
    var tl = S.tl;
    if (!tl || !a) return;
    if (!tl.artifacts) tl.artifacts = [];
    var key = (a.type || "") + "|" + (a.title || "") + "|" + (a.path || "") + "|" + (a.thumb || "");
    for (var i = 0; i < tl.artifacts.length; i++) {
      var b = tl.artifacts[i];
      if (((b.type || "") + "|" + (b.title || "") + "|" + (b.path || "") + "|" + (b.thumb || "")) === key) return;
    }
    tl.artifacts.push(a);
    if (tl.artifacts.length > 30) tl.artifacts.shift();
    renderPrev(tl);
  }

  var _prevKey = "";
  var _docTimer = 0, _docLastHtml = "";
  function stopDocTimer() { if (_docTimer) { clearInterval(_docTimer); _docTimer = 0; } }

  // ★ 2026-12-20：成品真实界面预览 —— docx / pptx / xlsx → 后端渲染成 HTML → iframe。
  //   任务进行中每 1.2 秒重拉一次：文件一改，预览跟着变（实时）。
  function showDocPrev(ov, a, tl, host) {
    var hEl = host || ov.prev;
    stopDocTimer();
    var fr = document.createElement("iframe");
    fr.className = "sbx-word";
    fr.setAttribute("title", a.title || "成品预览");
    hEl.appendChild(fr);
    _docLastHtml = "";
    var rel = a.path;
    var errEl = null;
    function fail(msg) {
      fr.style.display = "none";
      if (!errEl) {
        errEl = document.createElement("div");
        errEl.className = "sbx-prev-err";
        hEl.appendChild(errEl);
      }
      errEl.textContent = msg;
    }
    function load() {
      if (!tl || !tl.live) stopDocTimer();
      fetch("/api/doclib/html?rel=" + encodeURIComponent(rel))
        .then(function (r) {
          return r.json().catch(function () { return { ok: false, error: "HTTP " + r.status }; });
        })
        .then(function (d) {
          if (!d || !d.ok) {
            // ★ 2026-12-20：原来是「静默 return」→ 预览区永远一块灰底，用户看不出怎么回事
            fail("⚠ 这个成品暂时渲染不出来：" + ((d && (d.error || d.detail)) || "文件不存在") + "（" + rel + "）");
            return;
          }
          if (errEl) { if (errEl.parentNode) errEl.parentNode.removeChild(errEl); errEl = null; }
          fr.style.display = "";
          if (d.html && d.html !== _docLastHtml) { _docLastHtml = d.html; fr.srcdoc = d.html; }
        })
        .catch(function (e) { fail("⚠ 预览加载失败：" + ((e && e.message) || e)); });
    }
    load();
    if (tl && tl.live) _docTimer = setInterval(load, 1200);
  }

  // ★ 2026-12-20：成品优先 —— Word / PPT / Excel / 图片 才算「成品」；
  //   代码只是过程产物，只有没有别的成品时才显示它。
  function pickArt(arts) {
    for (var i = arts.length - 1; i >= 0; i--) {
      var x = arts[i];
      if (x && x.type !== "code" && x.type !== "map") return x;
    }
    return arts.length ? arts[arts.length - 1] : null;
  }

  function docKind(path) {
    var s = String(path || "").replace(/[》」』\s]+$/, "");
    if (/\.docx$/i.test(s)) return "Word";
    if (/\.pptx$/i.test(s)) return "PPT";
    if (/\.xlsx$/i.test(s)) return "Excel";
    return "";
  }

  // ★ 2026-12-20：成品不满意 → 「↩ 撤回上一版」（把文件退回上一个备份）+「✏ 改一改」（写一句发给 AI 重做）
  function undoArtifact(a) {
    var rel = a && a.path;
    if (!rel) { toast("这份成品没有文件路径，撤不回来"); return; }
    fetch("/api/doclib/history?rel=" + encodeURIComponent(rel))
      .then(function (r) { return r.json().catch(function () { return { ok: false, error: "HTTP " + r.status }; }); })
      .then(function (d) {
        if (!d || !d.ok) throw new Error((d && (d.detail || d.error)) || "查历史版本失败");
        var items = d.items || [];
        if (!items.length) { toast("「" + (a.title || rel) + "」还没有上一版可以撤回（它是第一次生成）"); return null; }
        return fetch("/api/doclib/restore", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rel: d.rel || rel, backup: items[0].backup })
        })
          .then(function (r) { return r.json().catch(function () { return { ok: false, error: "HTTP " + r.status }; }); })
          .then(function (rr) {
            if (!rr || !rr.ok) throw new Error((rr && (rr.detail || rr.error)) || "撤回失败");
            var tl = S.tl;
            if (tl && tl.live) event({ kind: "status", label: "撤回上一版", text: (a.title || rel) + " → 撤回到 " + items[0].stamp });
            _prevKey = "";
            renderPrev(S.ovTl || tl);
            toast("↩ 已撤回到上一版（" + items[0].stamp + "），预览已刷新；不满意可以点「✏ 改一改」");
          });
      })
      .catch(function (e) { toast("撤回失败：" + ((e && e.message) || e)); });
  }

  function editArtifact(a) {
    var name = (a && (a.title || a.path)) || "成品";
    var dft = "把《" + String(name).replace(/^.*[\\/]/, "") + "》改一下：";
    var msg = window.prompt("对这份成品哪里不满意？写一句修改要求，会直接发给 AI 按这个重做：", dft);
    if (!msg || !msg.trim() || msg.trim() === dft) return;
    var inp = document.getElementById("input");
    var btn = document.getElementById("sendBtn");
    if (!inp || !btn) { toast("找不到聊天输入框，请手动把要求发给我"); return; }
    inp.value = msg.trim();
    try { inp.dispatchEvent(new Event("input", { bubbles: true })); } catch (e) {}
    closeOverlay();
    btn.click();
    toast("✏ 已把你的修改要求发给 AI，正在重做…");
  }

  function prevBar(ov, a, tl, host) {
    var hEl = host || ov.prev;
    var bar = document.createElement("div");
    bar.className = "sbx-prev-bar";
    bar.innerHTML =
      '<button class="sbx-btn" data-pv="undo" type="button" title="把这份成品撤回到上一版（当前版会先备份，不会丢）">↩ 撤回上一版</button>' +
      '<button class="sbx-btn" data-pv="edit" type="button" title="告诉 AI 哪里不好，让它按你的要求重做">✏ 改一改</button>' +
      '<span class="sbx-prev-tip">不满意就撤回上一版，再写一句让它改</span>';
    hEl.appendChild(bar);
    var bu = bar.querySelector('[data-pv="undo"]');
    var be = bar.querySelector('[data-pv="edit"]');
    if (bu) bu.addEventListener("click", function () { undoArtifact(a); });
    if (be) be.addEventListener("click", function () { editArtifact(a); });
    return bar;
  }

  // ★ 2026-12-21：多成品切换 —— 成品上方一行「横向可滚动」的文件条，点谁看谁（WorkBuddy 式产物栏）
  function artKey(a) {
    return (a.type || "") + "|" + (a.title || "") + "|" + (a.path || "") + "|" + String(a.thumb || "").slice(0, 80);
  }
  function artIco(a) {
    var p = String((a && a.path) || "");
    if (/\.docx$/i.test(p)) return "📄";
    if (/\.pptx$/i.test(p)) return "📊";
    if (/\.xlsx$/i.test(p)) return "📈";
    if (a && a.type === "image") return "🖼";
    if (a && a.type === "code") return "💻";
    if (a && a.type === "map") return "🗺";
    return "📎";
  }
  function artName(a) {
    return String((a && (a.title || a.path)) || "成品").replace(/^.*[\\/]/, "");
  }
  function selectedArt(arts) {
    if (S.pickKey) {
      for (var i = 0; i < arts.length; i++) if (artKey(arts[i]) === S.pickKey) return arts[i];
    }
    return pickArt(arts);
  }
  function artStrip(ov, arts, cur, host) {
    var hEl = host || ov.prev;
    var strip = document.createElement("div");
    strip.className = "sbx-artstrip";
    strip.title = "成品有 " + arts.length + " 个：左右滑动，点一个就切换查看";
    for (var i = 0; i < arts.length; i++) {
      var x = arts[i];
      var b = document.createElement("button");
      b.type = "button";
      b.className = "sbx-achip" + (x === cur ? " on" : "");
      b.setAttribute("data-ak", artKey(x));
      b.title = artName(x) + "（第 " + (i + 1) + " / " + arts.length + " 件）";
      b.innerHTML = "<i>" + artIco(x) + "</i><span>" + sbxEsc(artName(x)) + "</span>";
      strip.appendChild(b);
    }
    strip.addEventListener("click", function (e) {
      var b = e.target && e.target.closest ? e.target.closest(".sbx-achip") : null;
      if (!b) return;
      S.pickKey = b.getAttribute("data-ak") || "";
      _prevKey = "";
      renderPrev(S.ovTl || S.tl);
    });
    hEl.appendChild(strip);
    // 选中的那一件滚进可见范围（只滚这条横条，不动整页）
    var on = strip.querySelector(".sbx-achip.on");
    if (on) {
      var left = on.offsetLeft - strip.offsetLeft;
      if (left < strip.scrollLeft) strip.scrollLeft = left;
      else if (left + on.offsetWidth > strip.scrollLeft + strip.clientWidth) strip.scrollLeft = left + on.offsetWidth - strip.clientWidth;
    }
    return strip;
  }

  // ★ 2026-12-21（用户要求）：右侧「半屏」总入口 —— 两个页签共用这一块：
  //   🧩 产物（成品实时预览）｜👥 智能体（每个子智能体的每一步 + 思考过程，点开看）
  //   像终端一样：不管有没有内容，随时可以折叠 / 展开（顶栏「◧ 侧栏」或页签上的「› 收起」）。
  function dockTabs(ov) {
    if (ov._dockTabs) return ov._dockTabs;
    var bar = document.createElement("div");
    bar.className = "sbx-docktabs";
    bar.innerHTML =
      '<button class="sbx-dtab" data-dt="art" type="button">🧩 产物</button>' +
      '<button class="sbx-dtab" data-dt="subs" type="button">👥 智能体</button>' +
      '<button class="sbx-dtab" data-dt="room" type="button">💬 协作室</button>' +
      '<button class="sbx-dtab-close" data-dt="close" type="button" title="收起右侧半屏（随时可以再点顶栏「◧ 侧栏」展开）">› 收起</button>';
    bar.addEventListener("click", function (e) {
      var b = e.target && e.target.closest ? e.target.closest("[data-dt]") : null;
      if (!b) return;
      var a = b.getAttribute("data-dt");
      if (a === "close") S.dock.open = false;
      else { S.dock.tab = a; S.dock.open = true; }
      renderDock(S.ovTl || S.tl);
      syncOv();
      kick();
    });
    ov.prev.appendChild(bar);
    ov._dockTabs = bar;
    return bar;
  }
  function ensureDockBody(ov) {
    if (ov._dockBody) return ov._dockBody;
    var b = document.createElement("div");
    b.className = "sbx-dockbody";
    ov.prev.appendChild(b);
    ov._dockBody = b;
    return b;
  }
  function renderDock(tl) {
    var ov = S.ov;
    if (!ov || !ov.prev || ov.mask.hidden) return;
    var arts = (tl && tl.artifacts) || [];
    var subs = (tl && tl.subs) || [];
    // ★ 2026-12-20：智能体清单 = 与协作室同一份名单（team）；没拿到 team 时先按原样显示
    if (_teamCache) subs = _teamAlign(subs, _teamCache);
    if (!S.dock.open) {
      ov.prev.hidden = true; _prevKey = ""; stopDocTimer(); stopRoomTimer();
      if (ov.panel) ov.panel.classList.remove("has-prev");
      return;
    }
    ov.prev.hidden = false;
    if (ov.panel) ov.panel.classList.add("has-prev");
    var tabs = dockTabs(ov);
    var body = ensureDockBody(ov);
    var ta = tabs.querySelector('[data-dt="art"]');
    var ts = tabs.querySelector('[data-dt="subs"]');
    var tr = tabs.querySelector('[data-dt="room"]');
    if (ta) { ta.textContent = "🧩 产物" + (arts.length ? " (" + arts.length + ")" : ""); ta.classList.toggle("on", S.dock.tab === "art"); }
    if (ts) { ts.textContent = "👥 智能体" + (subs.length ? " (" + subs.length + ")" : ""); ts.classList.toggle("on", S.dock.tab === "subs"); }
    if (tr) { tr.classList.toggle("on", S.dock.tab === "room"); }
    if (S.dock.tab === "room") { stopDocTimer(); body.style.overflow = "hidden"; body.classList.remove("artdoc"); renderRoomDock(tl, body); }
    else if (S.dock.tab === "subs") { stopDocTimer(); body.style.overflow = ""; body.classList.remove("artdoc"); renderSubsDock(tl, body, subs); }
    else { body.style.overflow = ""; renderArtDock(tl, body); }
  }

  // ★ 2026-12-21（用户要求）：半屏「协作室」页 —— 类似微信群：主智能体 / 子智能体 /
  //   监督员 / 老板（用户）都在同一个群里各司其职；底部输入框可直接在群里安排任务。
  var _roomTimer = 0, _roomPullAt = 0;
  function stopRoomTimer() { if (_roomTimer) { clearInterval(_roomTimer); _roomTimer = 0; } }
  // ★ 2026-12-24（用户要求）：协作室的发送按钮 = 主输入框的同一个状态
  //   空闲 → 蓝色「发送」；有任务在跑 → 红色「■ 终止」，点了和主输入框的终止按钮同一件事。
  function _applyRoomRunning(on) {
    var run = !!on;
    var bs = document.querySelectorAll(".sbx-room-send");
    for (var i = 0; i < bs.length; i++) {
      var b = bs[i];
      b.classList.toggle("running", run);
      b.textContent = run ? "■ 终止" : "发送";
      b.title = run ? "终止当前任务（和主输入框的「■ 终止」是同一个）" : "";
      b.setAttribute("data-running", run ? "1" : "0");
    }
  }
  if (!window.__roomRunningBound) {
    window.__roomRunningBound = true;
    window.addEventListener("task-running", function (ev) {
      try { _applyRoomRunning(ev && ev.detail); } catch (e) { /* 忽略 */ }
    });
  }

  // ★ 2026-12-25（用户要求）：协作室输入框也要有上传（图片 / 文档 / 视频）—— 和主输入框共用同一份附件
  var _roomHosts = [];
  if (!window.__roomAttsBound) {
    window.__roomAttsBound = true;
    window.addEventListener("attachments-changed", function () {
      for (var i = _roomHosts.length - 1; i >= 0; i--) {
        var h = _roomHosts[i];
        if (!h || !h.isConnected) { _roomHosts.splice(i, 1); continue; }
        try { if (h._roomAttsSync) h._roomAttsSync(); } catch (e) { /* 忽略 */ }
      }
    });
  }
  function _roomRenderAtts(host) {
    var e = host && host._roomEls;
    if (!e || !e.atts) return;
    var st = (typeof window.__attachState === "function") ? window.__attachState() : null;
    if (!st) { e.atts.hidden = true; e.atts.innerHTML = ""; return; }
    var h = "", i;
    for (i = 0; i < (st.images || []).length; i++) {
      h += '<div class="attachment" title="图片"><img src="' + st.images[i] + '">' +
           '<span class="x" data-attdel="img:' + i + '">✕</span></div>';
    }
    for (i = 0; i < (st.docs || []).length; i++) {
      var d = st.docs[i];
      h += '<div class="attachment doc' + (d.loading ? " loading" : "") + '" title="文档">' +
           '<span class="doc-ico">📄</span>' +
           '<span class="doc-meta"><b>' + sbxEsc(d.name || "") + '</b><em>' +
           (d.loading ? "解析中…" : ((d.chars || 0) + " 字")) + '</em></span>' +
           '<span class="x" data-attdel="doc:' + i + '">✕</span></div>';
    }
    if (st.video) {
      h += '<div class="attachment vid" title="视频"><span style="font-size:22px">🎬</span>' +
           '<span class="x" data-attdel="vid:0">✕</span></div>';
    }
    e.atts.innerHTML = h;
    e.atts.hidden = !h;
  }

  function _roomEls(host) {
    if (host._roomEls) return host._roomEls;
    host.innerHTML =
      '<div class="sbx-room">' +
        // ★ 2026-12-23（分组调度）：协作室 = 分组列表 → 组详情（可 @ 对话）
        '<div class="sbx-rg-bar">' +
          '<button type="button" class="sbx-rg-all on" data-rgall="1">📋 全部</button>' +
          '<span class="sbx-rg-cur"></span>' +
        '</div>' +
        '<div class="sbx-rg-list"></div>' +
        '<div class="sbx-rg-detail" hidden>' +
          '<div class="sbx-room-mem"></div>' +
          // ★ 2026-12-23（用户要求：跨群看不到跨组开会）：组详情里的会议记录（含跨组会议）
          '<div class="sbx-room-meets"></div>' +
          '<div class="sbx-room-msgs"></div>' +
        '</div>' +
        // ★ 2026-12-23：待发送卡片（和主输入框共用同一份队列：可堆叠 / 折叠 / 拖动 / 改了立刻转达）
        '<div class="pendq pendq-room" data-pendq></div>' +
        // ★ 2026-12-25（用户要求）：协作室输入框和主输入框功能一致 —— 也能上传图片 / 文档 / 视频
        '<div class="attachments sbx-room-atts" data-atts hidden></div>' +
        '<div class="sbx-room-in">' +
          '<button type="button" class="sbx-room-ico" data-att="img" title="上传图片（也可以直接把图拖进来）">🖼</button>' +
          '<button type="button" class="sbx-room-ico" data-att="doc" title="上传文档（PDF / Word / Excel / PPT / txt 等）">📎</button>' +
          '<button type="button" class="sbx-room-ico" data-att="vid" title="上传视频">🎬</button>' +
          '<input class="sbx-room-inp" type="text" placeholder="在群里说句话 / 安排任务（回车发送）">' +
          '<button class="sbx-room-send" type="button">发送</button>' +
        '</div>' +
      '</div>';
    var e = {
      bar: host.querySelector(".sbx-rg-bar"),
      cur: host.querySelector(".sbx-rg-cur"),
      list: host.querySelector(".sbx-rg-list"),
      detail: host.querySelector(".sbx-rg-detail"),
      mem: host.querySelector(".sbx-room-mem"),
      meets: host.querySelector(".sbx-room-meets"),
      msgs: host.querySelector(".sbx-room-msgs"),
      atts: host.querySelector(".sbx-room-atts"),
      inRow: host.querySelector(".sbx-room-in"),
      inp: host.querySelector(".sbx-room-inp"),
      btn: host.querySelector(".sbx-room-send")
    };
    // ★ 2026-12-23（分组调度）：点分组卡片 → 进组详情；点「📋 全部」→ 回分组列表
    e.list.addEventListener("click", function (ev) {
      // ★ 2026-12-23（分组调度）：点「▾ 组员」= 折叠/展开该组卡片（不进组详情）
      var fb = ev.target && ev.target.closest ? ev.target.closest("[data-gfold]") : null;
      if (fb) {
        var fg = fb.getAttribute("data-gfold") || "";
        host._rgFold = host._rgFold || {};
        host._rgFold[fg] = !host._rgFold[fg];
        host._rgSig = "";
        _roomRenderGroups(host);
        return;
      }
      var c = ev.target && ev.target.closest ? ev.target.closest("[data-gid]") : null;
      if (!c) return;
      host._roomGid = c.getAttribute("data-gid") || "";
      host._roomSig = "";
      _roomRender(host, host._roomItems || []);
    });
    e.bar.addEventListener("click", function (ev) {
      var b = ev.target && ev.target.closest ? ev.target.closest("[data-rgall]") : null;
      if (!b) return;
      host._roomGid = "";
      host._roomSig = "";
      _roomRender(host, host._roomItems || []);
    });
    // ★ 2026-12-22：记住每场会「是展开还是收起」—— 轮询刷新时不会把用户点开的会议又合上
    e.msgs.addEventListener("toggle", function (ev) {
      var d = ev.target;
      if (!d || !d.classList || !d.classList.contains("sbx-meet")) return;
      var mid = d.getAttribute("data-mid") || "";
      if (!mid) return;
      host._meetOpen = host._meetOpen || {};
      host._meetOpen[mid] = !!d.open;
    }, true);
    // ★ 2026-12-23（用户要求）：点智能体头像 = 展开它的思考/动作过程；再点一次 = 收起
    // ★ 2026-12-23（用户要求）：卡片发出去就自动消失 → 「改已发指令」挪到协作室老板那条消息上（✎）
    e.msgs.addEventListener("click", function (ev) {
      // ★ 2026-12-31：载入更早消息（往前翻页，老消息不再「消失」）
      var _ob = ev.target && ev.target.closest ? ev.target.closest("[data-older]") : null;
      if (_ob) {
        var _cur = host._roomItems || [];
        var _first = _cur.length ? _cur[0].id : 0;
        if (!_first) { toast("没有更早的消息了"); return; }
        fetch("/api/sandbox/room?limit=500&before=" + encodeURIComponent(_first), { cache: "no-store" })
          .then(function (r) { return r.json(); }).then(function (d) {
            var _it = (d && d.ok && d.items) || [];
            if (!_it.length) { toast("没有更早的消息了"); return; }
            host._roomOlder = _it.concat(host._roomOlder || []);
            host._roomSig = ""; _roomRender(host, host._roomItems || []);
          }).catch(function () { toast("载入更早消息失败"); });
        return;
      }
      var _e0 = ev.target && ev.target.closest ? ev.target.closest("[data-editmsg],[data-editok],[data-editcancel]") : null;
      if (_e0) {
        if (_e0.hasAttribute("data-editmsg")) { _roomEditStart(host, _e0.getAttribute("data-editmsg")); return; }
        if (_e0.hasAttribute("data-editcancel")) { host._roomSig = ""; _roomRender(host, host._roomItems || []); return; }
        var _box = _e0.closest ? _e0.closest(".sbx-rm-bub") : null;
        var _ta = _box ? _box.querySelector(".sbx-rm-eta") : null;
        var _v = _ta ? String(_ta.value || "").trim() : "";
        if (!_v) return;
        fetch("/api/sandbox/room/update", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: _e0.getAttribute("data-editok"), text: _v })
        }).then(function () { host._roomSig = ""; _roomPull(host, true); toast("已改，并转达给正在干的智能体"); })
          .catch(function () { toast("修改失败"); });
        return;
      }
      var t = ev.target && ev.target.closest ? ev.target.closest("[data-proc]") : null;
      if (!t) return;
      var pk = t.getAttribute("data-proc") || "";
      var box = t.closest ? t.closest(".sbx-proc") : null;
      if (!pk || !box) return;
      host._procOpen = host._procOpen || {};
      var open = !box.classList.contains("open");
      host._procOpen[pk] = open;
      box.classList.toggle("open", open);
      var hint = box.querySelector(".sbx-proc-hint");
      if (hint) hint.textContent = open ? "点头像收起" : "点头像展开";
    });
    var send = function () {
      // ★ 2026-12-24（用户要求）：有任务在跑时这个按钮就是「■ 终止」——
      //   点了和主输入框的终止按钮走同一条路（统一终止），不发新指令。
      if (e.btn.getAttribute("data-running") === "1") {
        if (typeof window.__stopTask === "function") window.__stopTask();
        else toast("终止失败：主输入框还没准备好");
        return;
      }
      var t = String(e.inp.value || "").trim();
      if (!t) return;
      // ★ 2026-12-23（分组调度）：在组详情里发话，没 @ 人 → 自动 @ 组长（没有组长就 @全员）
      if (host._roomGid) {
        var _g = _roomGroupOf(host, host._roomGid);
        if (_g && t.indexOf("@") < 0) {
          var _lead = _g.lead || "全员";
          t = "@" + _lead + " " + t;
        }
      }
      e.inp.value = "";
      if (window.SharedInput) window.SharedInput.set("", e.inp);
      // ★ 2026-12-25（用户要求）：协作室按回车 = 和主输入框完全一致 ——
      //   正在跑任务时先进「待发送」卡片堆叠等待（不打断当前轮）；
      //   想立刻打断就点卡片上的 ✈（立即发送，保留记忆接着做）。
      if (window.PendingQ) {
        // ★ 2026-12-31（用户要求）：协作室 @ 了人 → 立刻送达、不排队（和 @子智能体 一样马上动）
        //   @主智能体：后端记成「老板中途指令」，主智能体下一轮工具轮开头就注入 → 马上重新思考动手；
        //   @子智能体：后端立刻 add_work 激活。没 @ 人 → 照旧排队等这一轮跑完（不打断当前轮）。
        window.PendingQ.submit(t, /@\s*[^\s@]/.test(t) ? { immediate: true } : undefined);
        return;
      }
      fetch("/api/sandbox/room/send", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: t })
      }).then(function (r) { return r.json(); }).then(function () {
        _roomPull(host, true);
        if (typeof window.__sendChatText === "function") window.__sendChatText(t);
        else toast("已发到协作室；请回到对话输入框发出这条任务");
      }).catch(function () { toast("协作室发送失败"); });
    };
    e.btn.addEventListener("click", send);
    e.inp.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" || ev.shiftKey) return;
      ev.preventDefault();
      // ★ 2026-12-25（用户要求）：协作室按回车 = 主输入框一模一样 ——
      //   任务在跑 → 变成「待发送」卡片堆叠等待（不打断当前轮）；空闲 → 正常发出去。
      //   ⚠️ 不能直接调 send()：它在这个按钮变成「■ 终止」时走的是终止任务那条路，
      //      一按回车就把正在跑的活掐了（用户实测踩到）。
      var t = String(e.inp.value || "").trim();
      if (!t) return;
      // ★ 2026-12-23（分组调度）：组详情里回车发送，没 @ 人 → 自动 @ 组长
      if (host._roomGid && t.indexOf("@") < 0) {
        var _g2 = _roomGroupOf(host, host._roomGid);
        if (_g2) t = "@" + (_g2.lead || "全员") + " " + t;
      }
      var running = e.btn.getAttribute("data-running") === "1" ||
                    !!(window.PendingQ && window.PendingQ.busy && window.PendingQ.busy());
      if (running) {
        if (!window.PendingQ) { toast("正在执行中，等这一轮结束再发"); return; }
        e.inp.value = "";
        if (window.SharedInput) window.SharedInput.set("", e.inp);
        // ★ 2026-12-31（用户要求）：回车时 @ 了人（主智能体 / 员工）→ 立刻送达、不排队；
        //   没 @ 人 → 照旧进「待发送」卡片等这一轮跑完（不打断当前轮）。
        window.PendingQ.submit(t, /@\s*[^\s@]/.test(t) ? { immediate: true } : { hold: true });
        return;
      }
      send();
    });
    // ★ 2026-12-21（用户要求）：点成员头像 = @ 他；可以连点多个（同时 @ 多个员工）
    e.mem.addEventListener("click", function (ev) {
      var _ba = ev.target && ev.target.closest ? ev.target.closest("[data-atall]") : null;
      if (_ba) {
        var _cur0 = String(e.inp.value || "");
        if (_cur0.indexOf("@全员") < 0) _cur0 = (_cur0 && !/\s$/.test(_cur0) ? _cur0 + " " : _cur0) + "@全员 ";
        e.inp.value = _cur0;
        e.inp.focus();
        return;
      }
      var b = ev.target && ev.target.closest ? ev.target.closest("[data-at]") : null;
      if (!b) return;
      var nm = b.getAttribute("data-at") || "";
      if (!nm) return;
      var cur = String(e.inp.value || "");
      var tag = "@" + nm + " ";
      if (cur.indexOf(tag) < 0) cur = (cur && !/\s$/.test(cur) ? cur + " " : cur) + tag;
      e.inp.value = cur;
      e.inp.focus();
    });
    // ★ 2026-12-25（用户要求）：协作室输入框的上传按钮 —— 和主输入框走同一套附件（images / docs / videoB64）
    e.inRow.addEventListener("click", function (ev) {
      var b = ev.target && ev.target.closest ? ev.target.closest("[data-att]") : null;
      if (!b) return;
      if (typeof window.__attachPick === "function") window.__attachPick(b.getAttribute("data-att"));
      else toast("附件功能还没准备好");
    });
    e.atts.addEventListener("click", function (ev) {
      var x = ev.target && ev.target.closest ? ev.target.closest("[data-attdel]") : null;
      if (!x) return;
      var p = String(x.getAttribute("data-attdel") || "").split(":");
      if (typeof window.__attachRemove === "function") window.__attachRemove(p[0], Number(p[1]) || 0);
    });
    host._roomAttsSync = function () { _roomRenderAtts(host); };
    if (_roomHosts.indexOf(host) < 0) _roomHosts.push(host);
    host._roomEls = e;
    try { _roomRenderAtts(host); } catch (e1) { /* 忽略 */ }
    // ★ 2026-12-24：按钮一建出来就按当前任务状态摆好（在跑 = 红色「■ 终止」）
    try { _applyRoomRunning(window.__taskRunning); } catch (e0) {}
    try { if (window.PendingQ) window.PendingQ.render(); } catch (e0) {}
    try { if (window.SharedInput) window.SharedInput.set(window.SharedInput.get(), null); } catch (e0) {}
    return e;
  }
  function _roomPull(host, force) {
    var now = Date.now();
    if (!force && (now - _roomPullAt) < 800) return;
    if (!force && document.hidden) return;      // ★ 2026-12-23：页面在后台就不拉（省无效请求）
    _roomPullAt = now;
    // ★ 2026-12-31（用户报：协作室消息随推移消失）：一次取 1000 条（原来 200 条 → 老消息很快被挤出窗口）；
    //   更早的用「⏬ 载入更早消息」按钮往前翻页（/api/sandbox/room?before=）
    fetch("/api/sandbox/room?limit=1000", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || !d.ok) return;
      host._roomRoster = d.roster || [];
      // ★ 2026-12-23（分组调度）：分组列表（后端 groups()）—— 没有就按 team 的 group 字段兜底
      host._roomGroups = (d.groups && d.groups.length) ? d.groups : _roomGroupsFromTeam(d.team || []);
      // ★ 2026-12-20（用户要求）：协作室成员条 / 智能体清单**共用同一套名单** ——
      //   唯一数据源 = 后端 /api/sandbox/room 的 team（本轮在岗名单）。
      host._roomActive = d.team ? d.team.map(function (x) { return x.name; })
                                : (d.active || ["主智能体"]);
      // ★ 2026-12-23（用户要求）：会议记录 + 正在进行的会议场数（前端「会议记录」面板读这一份）
      host._roomMeetings = d.meetings || [];
      host._meetingsOpen = (typeof d.meetings_open === "number") ? d.meetings_open : 0;
      var tsg = "";
      if (d.team) {
        _teamCache = d.team; _teamAt = Date.now();
        tsg = _teamSigOf(d.team);
      }
      _roomRender(host, d.items || []);
      // ★ 2026-12-21（用户报「名单又不一样」）：这里原来只更新 _teamCache 不重画左侧/右侧 →
      //   协作室新、智能体清单还是旧的。team 真变了就三处一起重画（先比较再写 _teamSig）
      if (tsg && tsg !== _teamSig) {
        _teamSig = tsg;
        for (var hj = 0; hj < _roomHosts.length; hj++) {
          if (_roomHosts[hj]) _roomHosts[hj]._roomActive = host._roomActive.slice();
        }
        if (S.dock.open && S.dock.tab === "subs" && S.ov && !S.ov.mask.hidden) {
          try { renderDock(S.ovTl || S.tl); } catch (e2) {}
        }
        try { if (S.ov && !S.ov.mask.hidden) renderSubs(S.ovTl || S.tl); } catch (e3) {}
      }
    }).catch(function () {});
  }
  // ★ 2026-12-20（用户报：协作室 4 位、智能体清单 8 位，两处对不上）：
  //   智能体清单原来只读前端事件流 tl.subs（会留着上一轮的旧卡片）→ 现在一律按 team 对齐。
  var _teamCache = null, _teamAt = 0, _teamBusy = 0, _teamSig = "";
  function _teamOf(name) {
    var t = _teamCache || [];
    for (var i = 0; i < t.length; i++) if (t[i] && t[i].name === name) return t[i];
    return null;
  }
  function _teamSigOf(team) {
    var s = "", i;
    for (i = 0; i < (team || []).length; i++) {
      var t = team[i] || {};
      s += (t.name || "") + (t.eid || "") + (t.standby ? "待" : "") + (t.role || "") +
           String(t.task || "").slice(0, 20) + (t.state || "") + String(t.doing || "").slice(0, 30) +
           String(t.wait_for || "").slice(0, 30) + ",";
    }
    return s;
  }
  function _teamAlign(subs, team) {
    var byName = {}, i, nm;
    for (i = 0; i < (subs || []).length; i++) {
      var s = subs[i] || {};
      nm = String(s.name || "");
      if (s.id === "main-coord" || nm.indexOf("主智能体") === 0) { byName["主智能体"] = s; continue; }
      if (nm) byName[nm] = s;
    }
    var out = [];
    for (i = 0; i < (team || []).length; i++) {
      var t = team[i] || {};
      nm = String(t.name || "");
      if (!nm) continue;
      var hit = byName[nm];
      if (hit) {
        // ★ 2026-12-21（用户要求）：工号 / 分工 / 交付物 从 team（唯一数据源）补齐 —— 员工卡上要看得见
        hit._standby = !!t.standby;
        hit._eid = t.eid || hit._eid || "";
        hit._wait = String(t.wait_for || hit._wait || "");
        hit._doing = String(t.doing || hit._doing || "");
        // ★ 2026-12-31：team 里的状态（run/wait）同步到卡片 —— 后端把「等组员交差」写成 wait
        if (hit.state !== "done" && hit.state !== "error" && hit.state !== "idle") {
          if (t.state === "wait") hit.state = "wait";
          else if (hit.state === "wait" && t.state === "run") hit.state = "run";
        }
        if (!hit.role && t.role) hit.role = t.role;
        if (!hit.task && t.task) hit.task = t.task;
        if (!hit.deliverable && t.deliverable) hit.deliverable = t.deliverable;
        if (!hit.color && t.color) hit.color = t.color;
        out.push(hit);
      } else {
        // ★ 2026-12-23（用户要求）：不许只写「等待开始… / 在岗待机」—— 必须写清
        //   它现在是什么状态、在等什么（state / doing / wait_for 都来自 team）
        var _tst = (t.state === "run") ? "run" : (t.state === "wait" ? "wait" : "idle");
        out.push({ id: "team-" + nm, name: nm, _eid: t.eid || "", role: t.role || "",
                   task: t.task || "", deliverable: t.deliverable || "", color: t.color || "",
                   state: _tst, text: String(t.doing || ""), _wait: String(t.wait_for || ""),
                   steps: [], _standby: (!!t.standby || t.state === "standby"), _stub: 1 });
      }
    }
    return out;
  }
  function _teamPull() {
    var now = Date.now();
    if (_teamCache && (now - _teamAt) < 1500) return;
    if (_teamBusy) return;
    _teamBusy = 1;
    fetch("/api/sandbox/room?limit=1", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) {
      _teamBusy = 0;
      if (!d || !d.ok) return;
      _teamCache = d.team || []; _teamAt = Date.now();
      var sg = _teamSigOf(_teamCache);
      var changed = (sg !== _teamSig);
      _teamSig = sg;
      // ★ 2026-12-21（用户报「名单又不一样」）：team 一变，**三处一起刷新** ——
      //   协作室成员条（host._roomActive）原来只在 _roomPull 里更新，这里不更新 → 协作室条会落后
      var tnames = [];
      for (var ti = 0; ti < _teamCache.length; ti++) tnames.push(_teamCache[ti] && _teamCache[ti].name);
      for (var hi = 0; hi < _roomHosts.length; hi++) {
        var hh = _roomHosts[hi];
        if (!hh) continue;
        hh._roomActive = tnames.slice();
        try { _roomRender(hh, hh._roomItems || []); } catch (e4) {}
      }
      if (!changed) return;
      if (S.dock.open && S.dock.tab === "subs" && S.ov && !S.ov.mask.hidden) {
        try { renderDock(S.ovTl || S.tl); } catch (e2) {}
      }
      // ★ 2026-12-21：team 变了，左侧「智能体名单」也跟着重画（三处同步）
      try { if (S.ov && !S.ov.mask.hidden) renderSubs(S.ovTl || S.tl); } catch (e3) {}
    }).catch(function () { _teamBusy = 0; });
  }
  // ★ 2026-12-21：把消息里的 @名字 高亮（先转义再替换，防 XSS）
  function _roomAt(text) {
    var s = sbxEsc(String(text || ""));
    return s.replace(/@([^\s@，,。.！!？?：:；;]+)/g, '<span class="sbx-rm-at">@$1</span>');
  }
  // ★ 2026-12-23（用户要求）：老板那条消息就地变输入框 → 改完立刻转达给智能体
  function _roomEditStart(host, id) {
    var e = _roomEls(host);
    var list = host._roomItems || [], m = null, i;
    for (i = 0; i < list.length; i++) if (String(list[i].id) === String(id)) { m = list[i]; break; }
    var node = e.msgs.querySelector('[data-rmid="' + String(id).replace(/"/g, "") + '"]');
    var bub = node ? node.querySelector(".sbx-rm-bub") : null;
    if (!m || !bub) return;
    bub.innerHTML = '<textarea class="sbx-rm-eta">' + sbxEsc(m.text || "") + '</textarea>' +
      '<div class="sbx-rm-edbar">' +
        '<button type="button" class="sbx-rm-ok" data-editok="' + sbxEsc(m.id) + '">保存并转达</button>' +
        '<button type="button" class="sbx-rm-cancel" data-editcancel="1">取消</button>' +
      '</div>';
    var ta = bub.querySelector(".sbx-rm-eta");
    if (ta) { ta.focus(); try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (e2) {} }
  }
  // ★ 2026-12-23（分组调度）：分组工具 —— 状态徽标 / 分组兜底 / 取组 / 分组列表渲染
  function _roomStateIco(st) {
    if (st === "run") return "🟢";
    if (st === "wait") return "🟡";
    return "⚪";
  }
  function _roomStateTxt(t) {
    var st = (t && t.state) || "standby";
    if (st === "run") return "运行中";
    if (st === "wait") return "等待：" + String((t && t.wait_for) || "…").slice(0, 24);
    return "待机";
  }
  function _roomGroupsFromTeam(team) {
    var out = [], by = {}, i;
    for (i = 0; i < (team || []).length; i++) {
      var t = team[i] || {};
      var gid = String(t.group || (t.tier === "main" ? "指挥" : "未分组"));
      if (!by[gid]) { by[gid] = { gid: gid, name: gid, lead: "", members: [] }; out.push(by[gid]); }
      by[gid].members.push(t);
      if (t.tier === "lead" || t.tier === "main") by[gid].lead = t.name || "";
    }
    return out;
  }
  function _roomGroupOf(host, gid) {
    var gs = host._roomGroups || [];
    for (var i = 0; i < gs.length; i++) if (gs[i] && String(gs[i].gid) === String(gid)) return gs[i];
    return null;
  }
  function _roomGroupCard(g, folded) {
    var ms = g.members || [], run = 0, wait = 0, stby = 0, i;
    for (i = 0; i < ms.length; i++) {
      var st = (ms[i] && ms[i].state) || "standby";
      if (st === "run") run++; else if (st === "wait") wait++; else stby++;
    }
    var sum = (run ? run + " 人在跑" : "") + (wait ? (run ? " · " : "") + wait + " 人在等" : "") +
              (!run && !wait ? stby + " 人待机" : "");
    var av = "", ml = "";
    for (i = 0; i < ms.length && i < 6; i++) {
      var m = ms[i] || {};
      av += '<span class="sbx-rg-av" title="' + sbxEsc((m.name || "") + " · " + _roomStateTxt(m)) + '">' +
              sbxEsc(String(m.name || "员").slice(0, 1)) + '</span>';
    }
    // ★ 2026-12-23（分组调度）：卡片可折叠 —— 展开显示每位组员的名字 + 实时状态 + doing
    for (i = 0; i < ms.length; i++) {
      var mm = ms[i] || {};
      ml += '<div class="sbx-rg-mrow">' +
              '<span class="sbx-rg-mn">' + sbxEsc(mm.name || "") + '</span>' +
              '<span class="sbx-rm-stt st-' + sbxEsc(mm.state || "standby") + '">' +
                _roomStateIco(mm.state) + ' ' + sbxEsc(_roomStateTxt(mm)) + '</span>' +
              (mm.doing ? '<span class="sbx-rm-doing">' + sbxEsc(String(mm.doing).slice(0, 40)) + '</span>' : '') +
            '</div>';
    }
    var gid = sbxEsc(g.gid || "");
    return '<div class="sbx-rg-card' + (folded ? ' folded' : '') + '">' +
             '<div class="sbx-rg-top">' +
               '<button type="button" class="sbx-rg-open" data-gid="' + gid + '">' +
                 '<div class="sbx-rg-hd"><b>' + sbxEsc(g.name || g.gid || "组") + '</b>' +
                   '<span class="sbx-rg-lead">组长：' + sbxEsc(g.lead || "—") + '</span>' +
                   '<span class="sbx-rg-n">' + ms.length + ' 人</span></div>' +
                 '<div class="sbx-rg-sum">' + sbxEsc(sum) + '</div>' +
               '</button>' +
               '<button type="button" class="sbx-rg-fold" data-gfold="' + gid + '" title="展开 / 收起组员">' +
                 (folded ? "▸ 组员" : "▾ 组员") + '</button>' +
             '</div>' +
             '<div class="sbx-rg-avs">' + av + '</div>' +
             '<div class="sbx-rg-mems"' + (folded ? ' hidden' : '') + '>' + ml + '</div>' +
           '</div>';
  }
  // ★ 2026-12-23（用户要求）：会议记录面板 —— 从任务开始到现在的大小会议都留记录，
  //   点开能看详情（目标 / 参会 / 轮次 / 是否达成一致 / 会议是否成功 / 结论）
  // ★ 2026-12-23（用户要求：跨群看不到跨组开会）—— 支持传入「筛过的会议列表」，
  //   组详情里也渲染与本组相关的会议（含跨组会议，带 🔀 跨组 标记）。
  function _roomMeetRecHtml(host, msIn, openN) {
    var ms = msIn || host._roomMeetings || [];
    var _open = (typeof openN === "number") ? openN : (host._meetingsOpen || 0);
    if (!ms.length) return "";
    var h = '<details class="sbx-meet sbx-mrec"><summary class="sbx-meet-sum">🗒 会议记录 ' +
            ms.length + ' 场 · 进行中 ' + _open + ' 场' +
            '<span class="sbx-meet-n">点开看详情</span></summary><div class="sbx-meet-body">';
    for (var i = 0; i < ms.length && i < 30; i++) {
      var m = ms[i] || {};
      var ag = m.agreed === true ? "✅ 已达成一致" : (m.agreed === false ? "⚠️ 未达成一致" : "⏳ 未收尾");
      var su = m.success === true ? "✅ 会议成功" : (m.success === false ? "⚠️ 会议未成功" : "⏳ 进行中");
      h += '<details class="sbx-mrec-one"><summary>' +
           (m.state === "open" ? "🟢 进行中" : "⚪ 已散会") + '「' + sbxEsc(m.topic || "") + '」' +
           (m.cross_group ? ' <span class="sbx-rm-imp">🔀 跨组</span>' : '') +
           ' · ' + sbxEsc(ag) + ' · ' + sbxEsc(su) + '</summary>' +
           '<div class="sbx-meet-tx">主持人：' + sbxEsc(m.host || "") +
           '｜参会：' + sbxEsc((m.participants || []).join("、") || "—") +
           '｜轮次：' + sbxEsc(String(m.round || 1)) + '/' + sbxEsc(String(m.max_rounds || 1)) +
           '｜发言 ' + sbxEsc(String(m.says || 0)) + ' 条' +
           (m.conclusion ? '<br>结论：' + sbxEsc(m.conclusion) : '') +
           (function () {
             var sl = m.says_list || [], t = "";
             for (var k = 0; k < sl.length && k < 12; k++) {
               var x = sl[k] || {};
               t += '<br>· 第' + sbxEsc(String(x.round || 1)) + '轮 <b>' + sbxEsc(x.speaker || "") +
                    '</b>：' + sbxEsc(String(x.text || "").slice(0, 160));
             }
             return t || '<br><span class="sbx-rm-m">暂无发言</span>';
           })() +
           '</div></details>';
    }
    h += '</div></details>';
    return h;
  }
  function _roomRenderGroups(host) {
    var e = _roomEls(host);
    var gs = host._roomGroups || [];
    var gid = host._roomGid || "";
    var inDetail = !!gid;
    e.list.hidden = inDetail;
    e.detail.hidden = !inDetail;
    var allBtn = e.bar.querySelector("[data-rgall]");
    if (allBtn) allBtn.classList.toggle("on", !inDetail);
    if (inDetail) {
      var g = _roomGroupOf(host, gid);
      e.cur.textContent = g ? ("📂 " + (g.name || gid) + " · 组长 " + (g.lead || "—")) : ("📂 " + gid);
      return;
    }
    e.cur.textContent = "共 " + gs.length + " 组 · 进行中会议 " + (host._meetingsOpen || 0) +
                        " 场 · 点卡片进组详情";
    // ★ 2026-12-23（分组调度）：分组卡片也用签名比较 —— 成员 doing / state 没变就不重绘（防轮询抖动）
    var fold = host._rgFold || {}, sg = "", i;
    sg += "M" + (host._meetingsOpen || 0) + "/" + (host._roomMeetings || []).length + "/";
    for (i = 0; i < (host._roomMeetings || []).length; i++) {
      sg += ((host._roomMeetings[i] || {}).says || 0) + ",";
    }
    for (i = 0; i < gs.length; i++) {
      var gg0 = gs[i] || {}, mm0 = gg0.members || [], j;
      sg += (gg0.gid || "") + "|" + (gg0.lead || "") + "|" + (fold[gg0.gid] ? "F" : "E") + "|";
      for (j = 0; j < mm0.length; j++) {
        var x0 = mm0[j] || {};
        sg += (x0.name || "") + (x0.state || "") + (x0.doing || "") + (x0.wait_for || "") + ",";
      }
      sg += "##";
    }
    if (host._rgSig === sg && e.list.childNodes.length) return;
    host._rgSig = sg;
    var h = _roomMeetRecHtml(host);
    for (i = 0; i < gs.length; i++) h += _roomGroupCard(gs[i], !!fold[gs[i].gid]);
    e.list.innerHTML = h || '<div class="sbx-empty">还没有分组<br>主智能体派活后，这里会按组显示。</div>';
  }
  function _roomRender(host, items) {
    var e = _roomEls(host);
    _roomRenderGroups(host);
    var _meetRel = null;      // ★ 2026-12-23（用户要求：跨群看不到跨组开会）：组详情相关会议 id 表
    if (host._roomGid) {
      // 组详情：只显示本组成员的消息（老板消息都显示）
      var _g = _roomGroupOf(host, host._roomGid);
      var _names = {};
      if (_g) for (var _gi = 0; _gi < (_g.members || []).length; _gi++) _names[(_g.members[_gi] || {}).name] = 1;
      // 本组参与的会议 + 全部跨组会议 → 组详情顶部也显示「会议记录」
      var _relMs = [], _relIds = {};
      var _allM = host._roomMeetings || [];
      for (var _mi2 = 0; _mi2 < _allM.length; _mi2++) {
        var _mm2 = _allM[_mi2] || {};
        var _pl2 = [_mm2.host || ""].concat(_mm2.participants || []);
        var _hit2 = !!_mm2.cross_group;
        for (var _pi2 = 0; _pi2 < _pl2.length; _pi2++) {
          if (_names[_pl2[_pi2]]) { _hit2 = true; break; }
        }
        if (_hit2) { _relMs.push(_mm2); _relIds[_mm2.id] = 1; }
      }
      _meetRel = _relIds;
      if (e.meets) {
        var _openRel = 0;
        for (var _oi2 = 0; _oi2 < _relMs.length; _oi2++) {
          if (_relMs[_oi2].state === "open") _openRel++;
        }
        // ★ 2026-12-23（复核员指出）：内容没变就别重写 innerHTML —— 否则 1.5 秒轮询会把
        //   用户点开的 <details> 会议记录每轮都折叠回去。
        var _mh = _roomMeetRecHtml(host, _relMs, _openRel);
        if (e.meets._html !== _mh) {
          e.meets._html = _mh;
          e.meets.innerHTML = _mh;
        }
      }
      items = (items || []).filter(function (m) {
        // ★ 2026-12-23（用户要求）：组详情里也要能看到**跨组交流**的消息（带 🔀 跨组）
        // 本组参与的会议 / 跨组会议的发言（meeting_id 命中）也要显示
        var _mid2 = m && m.meta && m.meta.meeting_id;
        return m && (m.sender === "老板" || _names[m.sender] || (m.meta && m.meta.cross_group)
                     || (_mid2 && _meetRel && _meetRel[_mid2]));
      });
    } else if (e.meets) {
      e.meets._html = "";
      e.meets.innerHTML = "";
    }
    // ★ 2026-12-31（用户报：消息随推移消失）：往前翻页载入的更早消息（host._roomOlder）拼在最前面，
    //   按 id 去重（质检指出：原写法点「载入更早消息」后要等下一轮 1.5s 轮询才显示 → 现在点了立刻显示）
    var _older = host._roomOlder || [];
    var _src = _older.concat(items || []);
    var _seen0 = {}, _all = [], _i0;
    for (_i0 = 0; _i0 < _src.length; _i0++) {
      var _k0 = String(_src[_i0] && _src[_i0].id);
      if (_seen0[_k0]) continue;
      _seen0[_k0] = 1;
      _all.push(_src[_i0]);
    }
    items = _all;
    host._roomItems = items;          // ★ 2026-12-23：编辑已发指令时要从这里取原文
    var sig = "", i;
    // ★ 2026-12-23（分组调度）：组详情只显示本组成员的消息（老板消息都显示）
    if (host._roomGid) {
      var _gx = _roomGroupOf(host, host._roomGid);
      var _nx = {};
      if (_gx) for (var _gxi = 0; _gxi < (_gx.members || []).length; _gxi++) _nx[(_gx.members[_gxi] || {}).name] = 1;
      items = items.filter(function (m) {
        // ★ 2026-12-23：本组参与的会议 / 跨组会议的发言（meeting_id 命中）也放行
        var _mid3 = m && m.meta && m.meta.meeting_id;
        return m && (m.sender === "老板" || _nx[m.sender] || (m.meta && m.meta.cross_group)
                     || (_mid3 && _meetRel && _meetRel[_mid3]));
      });
    }
    // ★ 2026-12-22：签名里带上正文长度 —— 流式消息 id 不变、内容在变长，必须据此重绘
    for (i = 0; i < items.length; i++) sig += items[i].id + "." + String(items[i].text || "").length + ",";
    var roster = host._roomRoster || [];
    for (i = 0; i < roster.length; i++) sig += "|" + (roster[i].name || "") + (roster[i].eid || "") + (roster[i].color || "") + (roster[i].standby ? "待" : "");
    // ★ 2026-12-22：在岗名单也要算进签名 —— 新任务清零后成员条要立刻只剩主智能体
    var actSig = host._roomActive || ["主智能体"];
    for (i = 0; i < actSig.length; i++) sig += "~" + (actSig[i] || "");
    // ★ 2026-12-23（分组调度）：分组 / 当前组 / 每人 doing·state 也算进签名（变化即重绘）
    sig += "#" + (host._roomGid || "");
    // ★ 2026-12-23：会议进展（says / state）也计入签名 → 跨组会议有新发言时组详情会重绘
    //   （组详情只看相关会议 _relMs；字段之间加分隔符，避免拼接撞车）
    var _sigMs = (host._roomGid && _relMs) ? _relMs : (host._roomMeetings || []);
    for (i = 0; i < _sigMs.length; i++) {
      var _ms0 = _sigMs[i] || {};
      sig += "&" + (_ms0.id || "") + "|" + (_ms0.says || 0) + "|" + (_ms0.state || "") + ";";
    }
    var _gs = host._roomGroups || [];
    for (i = 0; i < _gs.length; i++) {
      var _g0 = _gs[i] || {};
      sig += "|" + (_g0.gid || "") + (_g0.lead || "") + (_g0.members || []).length;
      for (var _j0 = 0; _j0 < (_g0.members || []).length; _j0++) {
        var _m0 = _g0.members[_j0] || {};
        sig += ":" + (_m0.name || "") + (_m0.state || "") + (_m0.doing || "") + (_m0.wait_for || "");
      }
    }
    if (host._roomSig === sig) return;
    host._roomSig = sig;
    var atBottom = (e.msgs.scrollHeight - e.msgs.scrollTop - e.msgs.clientHeight) < 40;
    var seen = {}, colors = {}, mh = "";
    // 名册里的颜色（跨轮保留）
    for (i = 0; i < roster.length; i++) {
      var rm0 = roster[i] || {};
      if (rm0.name && rm0.color) colors[rm0.name] = rm0.color;
    }
    // ★ 2026-12-22（用户要求）：成员条只显示「本轮在岗」—— 一开始只有主智能体，
    //   主智能体按需招人后才慢慢多起来（名册/记忆仍保留，不丢人）。
    var stby = {};
    for (i = 0; i < roster.length; i++) if (roster[i] && roster[i].name) stby[roster[i].name] = !!roster[i].standby;
    var act = host._roomActive || ["主智能体"];
    if (host._roomGid) {
      // ★ 2026-12-23（分组调度）：组详情成员条只列本组成员
      var _gg = _roomGroupOf(host, host._roomGid);
      if (_gg) act = (_gg.members || []).map(function (x) { return x && x.name; });
    }
    for (i = 0; i < act.length; i++) {
      var an = act[i] || "";
      if (!an || seen[an] || an === "老板") continue;
      seen[an] = 1;
      var ac = colors[an] || (an === "主智能体" ? "#7c3aed" : "#6366f1");
      var _tm = _teamOf(an) || {};
      // ★ 2026-12-21（用户要求）：成员条带工号，悬停能看「工号 · 角色 · 分工」—— 一眼认准是谁
      var _tip = "点一下 @" + an + (_tm.eid ? "（" + _tm.eid + "）" : "") +
                 (_tm.role ? " · " + _tm.role : "") +
                 (_tm.task ? " · 分工：" + String(_tm.task).slice(0, 60) : "") +
                 (_tm.doing ? " · 正在干：" + String(_tm.doing).slice(0, 60) : "") + "（可连点多个同时 @）";
      var _stt = _roomStateTxt(_tm);
      mh += '<button type="button" class="sbx-rm-m sbx-rm-atbtn" data-at="' + sbxEsc(an) + '" title="' + sbxEsc(_tip) + '">' +
              '<span class="sbx-rm-ava" style="background:' + sbxEsc(ac) + '">' + sbxEsc(String(an).slice(0, 1)) + '</span>' + sbxEsc(an) +
              (_tm.eid ? '<span class="sbx-rm-stby sbx-rm-eid">' + sbxEsc(_tm.eid) + '</span>' : '') +
              '<span class="sbx-rm-stt st-' + sbxEsc(_tm.state || "standby") + '">' + _roomStateIco(_tm.state) + ' ' + sbxEsc(_stt) + '</span>' +
              (_tm.doing ? '<span class="sbx-rm-doing">' + sbxEsc(String(_tm.doing).slice(0, 60)) + '</span>' : '') +
              (stby[an] ? '<span class="sbx-rm-stby">待机</span>' : '') +
            '</button>';
    }
    // ★ 2026-12-23（分组调度）：组详情里加「@全组」按钮（插入「@全员」）
    if (host._roomGid) {
      mh = '<button type="button" class="sbx-rm-m sbx-rm-atbtn sbx-rm-atall" data-atall="1" title="插入 @全员（全组都能看到）">@全组</button>' + mh;
    }
    e.mem.innerHTML = mh || '<span class="sbx-rm-m">还没有成员</span>';
    var h = "";
    var kico = { plan: "📋 ", task: "📌 ", done: "✅ ", step: "📤 ", ack: "👍 ", error: "⚠️ ", review: "🔍 ", dm: "✉️ ", summary: "🏁 ", triage: "🧭 ", think: "💭 ", session: "🔄 ", meeting: "🗣 ", meeting_say: "💬 ", meeting_end: "📌 ", whisper: "👂 ", order: "📨 ", work: "🔧 ", monitor: "🛡 ", ask: "❓ ", ask_ok: "✅ ", reply: "💡 ", patrol: "🛡 ", alert: "⚠️ " };
    // ★ 2026-12-22（用户要求）：开会 —— 同一场会（meta.meeting_id）折叠成一张卡片，
    //   点开就能看详细发言；会议发言是流式追加的（轮询 1.5s 会刷进来）。
    var groups = {}, seq = [];
    for (i = 0; i < items.length; i++) {
      var mi = items[i];
      var gid = (mi.meta && mi.meta.meeting_id) || "";
      if (gid && (mi.kind === "meeting" || mi.kind === "meeting_say" || mi.kind === "meeting_end")) {
        if (!groups[gid]) { groups[gid] = { head: null, items: [] }; seq.push({ gid: gid }); }
        if (mi.kind === "meeting") groups[gid].head = mi;
        groups[gid].items.push(mi);
      } else {
        seq.push({ msg: mi });
      }
    }
    var mopen = host._meetOpen || (host._meetOpen = {});
    // ★ 2026-12-22：每个成员最后一条消息（流式思考还在变长时给它加闪烁光标）
    var lastByS = {};
    for (i = 0; i < items.length; i++) lastByS[items[i].sender || ""] = items[i].id;
    // ★ 2026-12-23（用户要求）：这些「过程类」消息（思考 / 动作 / 监控 / 指令…）不再一条条堆着，
    //   同一智能体连续的过程消息折叠成一块；点它的头像展开、再点收起（内容一条不少）。
    var PROC_KINDS = { think: 1, work: 1, step: 1, monitor: 1, whisper: 1, triage: 1, ack: 1, order: 1, session: 1 };
    var procOpen = host._procOpen || (host._procOpen = {});
    for (i = 0; i < seq.length; i++) {
      if (seq[i].gid) {
        var g = groups[seq[i].gid], gs = (g.head && g.head.sender) || "主智能体";
        var gm = (g.head && g.head.meta) || {};
        var gps = (gm.participants || []).slice(0, 6);
        var gtitle = "🗣 " + (gm.cross_group ? "【跨组】" : "") + "开会：" + sbxEsc(gm.topic || "（议题）") + " —— " + sbxEsc(gs) +
          (gps.length ? " × " + sbxEsc(gps.join(" × ")) : "");
        var gbody = "";
        for (var gi = 0; gi < g.items.length; gi++) {
          var it2 = g.items[gi];
          if (it2.kind === "meeting") continue;
          var ic2 = it2.color || colors[it2.sender] || "";
          gbody += '<div class="sbx-meet-say' + (it2.kind === "meeting_end" ? ' end' : '') + '">' +
                     '<span class="sbx-rm-ava"' + (ic2 ? ' style="background:' + sbxEsc(ic2) + '"' : '') + '>' + sbxEsc(String(it2.sender || "员").slice(0, 1)) + '</span>' +
                     '<div><b>' + sbxEsc(it2.sender || "") + '</b>' +
                       (it2.role ? ' <span class="sbx-rm-role">' + sbxEsc(it2.role) + '</span>' : '') +
                       ((it2.meta && it2.meta.round) ? ' <span class="sbx-rm-role">第' + sbxEsc(it2.meta.round) + '轮</span>' : '') +
                       '<span class="sbx-rm-ts"> ' + sbxEsc(it2.ts || "") + '</span>' +
                       '<div class="sbx-meet-tx">' + (it2.kind === "meeting_end" ? "📌 " : "") + _roomAt(it2.text || "") + '</div></div>' +
                   '</div>';
        }
        h += '<details class="sbx-meet" data-mid="' + sbxEsc(seq[i].gid) + '"' + (mopen[seq[i].gid] !== false ? ' open' : '') + '>' +
               '<summary class="sbx-meet-sum">' + gtitle +
                 '<span class="sbx-meet-n">' + g.items.length + ' 条发言 · 点开看详情</span></summary>' +
               '<div class="sbx-meet-body">' + (gbody || '<span class="sbx-rm-m">会议刚开始…</span>') + '</div>' +
             '</details>';
        continue;
      }
      // ★ 2026-12-23（用户要求）：同一智能体连续的过程消息 → 折叠成一块，默认收起
      var mi0 = seq[i].msg;
      if (mi0 && PROC_KINDS[mi0.kind]) {
        var pList = [mi0], pS = mi0.sender || "";
        while (i + 1 < seq.length && seq[i + 1].msg && PROC_KINDS[seq[i + 1].msg.kind] &&
               (seq[i + 1].msg.sender || "") === pS) { i++; pList.push(seq[i].msg); }
        var pc0 = colors[pS] || (pS === "主智能体" ? "#7c3aed" : "#6366f1");
        var pKey = pS + "#" + pList[0].id;
        var pOpen = !!procOpen[pKey];
        var pCnt = {}, pSum = [], pBody = "", pj;
        for (pj = 0; pj < pList.length; pj++) pCnt[pList[pj].kind] = (pCnt[pList[pj].kind] || 0) + 1;
        if (pCnt.think) pSum.push("💭 思考 " + pCnt.think + " 段");
        if (pCnt.work || pCnt.step) pSum.push("🔧 动作 " + ((pCnt.work || 0) + (pCnt.step || 0)) + " 步");
        if (pCnt.order) pSum.push("📨 指令 " + pCnt.order);
        if (pCnt.monitor) pSum.push("🛡 监控 " + pCnt.monitor);
        if (pCnt.whisper) pSum.push("👂 偷听 " + pCnt.whisper);
        if (pCnt.triage) pSum.push("🧭 分诊 " + pCnt.triage);
        if (pCnt.ack) pSum.push("👍 收到 " + pCnt.ack);
        if (pCnt.session) pSum.push("🔄 会话 " + pCnt.session);
        for (pj = 0; pj < pList.length; pj++) {
          var pm = pList[pj];
          var pst = !!(pm.meta && pm.meta.stream) && lastByS[pm.sender || ""] === pm.id;
          pBody += '<div class="sbx-rm-msg' + (pst ? ' stream' : '') + ' k-' + sbxEsc(pm.kind || 'msg') + '">' +
                     '<div class="sbx-rm-body">' +
                       '<div class="sbx-rm-hd"><b>' + sbxEsc(pm.sender || "") + '</b>' +
                         '<span class="sbx-rm-ts">' + sbxEsc(pm.ts || "") + '</span></div>' +
                       '<div class="sbx-rm-bub">' + (kico[pm.kind] || "") + _roomAt(pm.text || "") + '</div>' +
                     '</div>' +
                   '</div>';
        }
        h += '<div class="sbx-proc' + (pOpen ? ' open' : '') + '" data-pk="' + sbxEsc(pKey) + '">' +
               '<div class="sbx-proc-hd">' +
                 '<button type="button" class="sbx-rm-ava sbx-proc-ava" data-proc="' + sbxEsc(pKey) + '" style="background:' + sbxEsc(pc0) + '" title="点一下展开 / 收起 ' + sbxEsc(pS) + ' 的过程">' +
                   sbxEsc(String(pS || "员").slice(0, 1)) + '</button>' +
                 '<b>' + sbxEsc(pS) + '</b>' +
                 '<span class="sbx-proc-sum" data-proc="' + sbxEsc(pKey) + '">' + sbxEsc(pSum.join(" · ") || "过程") + '</span>' +
                 '<span class="sbx-proc-hint">' + (pOpen ? "点头像收起" : "点头像展开") + '</span>' +
               '</div>' +
               '<div class="sbx-proc-body"><div class="sbx-proc-in"><div class="sbx-proc-inner">' + pBody + '</div></div></div>' +
             '</div>';
        continue;
      }
      var m = seq[i].msg, mine = (m.sender === "老板");
      var mc = m.color || colors[m.sender] || "";
      var mstream = !!(m.meta && m.meta.stream) && lastByS[m.sender || ""] === m.id;
      // ★ 2026-12-24（用户要求）：重要产出（done / summary）不折叠 —— 直接汇报完成结果 + 详细内容
      var mimp = (m.kind === "done" || m.kind === "summary") || !!(m.meta && m.meta.important);
      h += '<div class="sbx-rm-msg' + (mine ? ' me' : '') + (mstream ? ' stream' : '') + ' k-' + sbxEsc(m.kind || 'msg') + '" data-rmid="' + sbxEsc(m.id) + '">' +
             '<span class="sbx-rm-ava"' + (mc ? ' style="background:' + sbxEsc(mc) + '"' : '') + '>' + sbxEsc(String(m.sender || "员").slice(0, 1)) + '</span>' +
             '<div class="sbx-rm-body">' +
               '<div class="sbx-rm-hd"><b>' + sbxEsc(m.sender || "") + '</b>' +
                  (m.role && m.role !== "老板" ? '<span class="sbx-rm-role">' + sbxEsc(m.role) + '</span>' : '') +
                   (mimp ? '<span class="sbx-rm-imp">🏆 重要产出</span>' : '') +
                   (m.meta && m.meta.cross_group ? '<span class="sbx-rm-imp">🔀 跨组</span>' : '') +
                   '<span class="sbx-rm-ts">' + sbxEsc(m.ts || "") + '</span>' +
                 (mine ? '<button type="button" class="sbx-rm-ed" data-editmsg="' + sbxEsc(m.id) + '" title="改一下这条指令（改完立刻转达给智能体）">✎</button>' : '') +
                 (mine && m.meta && m.meta.edited ? '<span class="sbx-rm-edtag">已修改</span>' : '') + '</div>' +
               '<div class="sbx-rm-bub">' + (kico[m.kind] || "") + _roomAt(m.text || "") + '</div>' +
             '</div>' +
           '</div>';
    }
    // ★ 2026-12-31（用户报：消息随推移消失）：顶部加「载入更早消息」按钮，往前翻页
    if (h) h = '<div class="sbx-rm-more"><button type="button" class="sbx-rm-ok" data-older="1">⏬ 载入更早消息</button></div>' + h;
    e.msgs.innerHTML = h || '<div class="sbx-empty">💬 协作室还没消息<br>在下面说句话，或让主智能体派个活试试。</div>';
    if (atBottom) e.msgs.scrollTop = e.msgs.scrollHeight;
  }
  function renderRoomDock(tl, host) {
    if (host.getAttribute("data-k") !== "room") {
      host.setAttribute("data-k", "room");
      host._roomEls = null;
      host._roomSig = "";
    }
    _roomEls(host);
    _roomPull(host);
    if (!_roomTimer) {
      _roomTimer = setInterval(function () {
        var ov = S.ov;
        if (!ov || !S.dock.open || S.dock.tab !== "room" || ov.mask.hidden) { stopRoomTimer(); return; }
        _roomPull(host);
      }, 1500);
    }
  }
  function renderPrev(tl) { renderDock(tl); }

  // 半屏「产物」页：成品实时预览（原来的 renderPrev 逻辑）
  function renderArtDock(tl, host) {
    var ov = S.ov;
    if (!ov || !ov.prev || ov.mask.hidden || !host) return;
    var arts = (tl && tl.artifacts) || [];
    var a = arts.length ? selectedArt(arts) : null;
    if (!a) {
      stopDocTimer();
      host.classList.remove("artdoc");
      host.setAttribute("data-k", "empty");
      host.innerHTML = '<div class="sbx-empty">🧩 还没有产物<br>生成 Word / PPT / 表格 / 图片后，这里会实时显示成品。</div>';
      return;
    }
    var sig = "";
    for (var si = 0; si < arts.length; si++) sig += artKey(arts[si]) + "~";
    var key = sig + "#" + artKey(a);
    var kind0 = docKind(a.path);
    // ★ 2026-12-27：文档预览 → dockbody 走 flex 列，iframe 撑满整块（只占一半的 bug）
    if (kind0) host.classList.add("artdoc"); else host.classList.remove("artdoc");
    if (host.getAttribute("data-k") === key) return;
    host.setAttribute("data-k", key);
    _prevKey = key;
    stopDocTimer();
    host.innerHTML = "";
    var kind = kind0;
    // 顶部：WorkBuddy 式「产物 (N)」标题 + 当前件名 + 打开文件夹
    var hd = document.createElement("div");
    hd.className = "sbx-prev-hd";
    var ht = document.createElement("span");
    ht.className = "sbx-prev-t";
    ht.textContent = "🧩 产物 (" + arts.length + ")";
    hd.appendChild(ht);
    var hc = document.createElement("span");
    hc.className = "sbx-prev-cur";
    hc.textContent = (kind ? kind + " · " : (a.type === "code" ? "代码 · " : "")) + artName(a);
    hd.appendChild(hc);
    var hb = document.createElement("button");
    hb.type = "button";
    hb.className = "sbx-btn";
    hb.textContent = "📂 打开文件夹";
    hb.title = "在资源管理器里打开成品所在的文件夹";
    hb.addEventListener("click", function () {
      fetch("/api/doclib/open_folder", { method: "POST" }).catch(function () {});
    });
    hd.appendChild(hb);
    host.appendChild(hd);
    // 成品多于 1 件 → 上方一行横向可滚动切换条
    if (arts.length > 1) artStrip(ov, arts, a, host);
    if (kind) {
      prevBar(ov, a, tl, host);
      showDocPrev(ov, a, tl, host);
      return;
    }
    if (a.thumb) {
      var img = document.createElement("img");
      img.src = a.thumb;
      img.alt = a.title || "成品";
      host.appendChild(img);
      return;
    }
    var body = document.createElement("div");
    body.className = "sbx-prev-x";
    if (a.text) { body.textContent = String(a.text).slice(0, 600); host.appendChild(body); return; }
    if (a.path) {
      body.textContent = "加载中…";
      host.appendChild(body);
      fetch("/api/doclib/file?rel=" + encodeURIComponent(a.path))
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && d.ok) body.textContent = String(d.text || "").slice(0, 600) || "（空文件）";
          else body.textContent = "（这个文件读不出正文预览）";
        })
        .catch(function () { body.textContent = "（预览加载失败）"; });
      return;
    }
    body.textContent = "（暂无预览）";
    host.appendChild(body);
  }

  // ★ 2026-12-21：半屏「智能体」页 —— 名单 / 单个智能体的每一步 + 思考过程（可折叠）
  function _dockSub(tl, id) {
    var subs = (tl && tl.subs) || [], i;
    for (i = 0; i < subs.length; i++) if (subs[i].id === id) return subs[i];
    return null;
  }
  function _dockAllSteps(tl, v) {
    var subs = (tl && tl.subs) || [], i, j;
    for (i = 0; i < subs.length; i++) {
      if (S.dock.sel && subs[i].id !== S.dock.sel) continue;
      var stps = subs[i].steps || [];
      for (j = 0; j < stps.length; j++) stps[j]._open = !!v;
    }
    var host = S.ov && S.ov._dockBody;
    if (host) host.removeAttribute("data-k");
    renderDock(tl);
  }
  function _subCls(s) { return s.state === "error" ? "err" : (s.state === "done" ? "ok" : "run"); }
  function _subIco(s) {
    var st = s.state;
    if (st === "idle") return "·";
    if (st === "error") return "⚠";
    if (st === "done") return "✓";
    return "⏳";
  }
  function _subStt(s) {
    // ★ 2026-12-23（用户要求）：等待 / 待机都必须写清「在等什么」
    if (s.state === "wait") return "等待：" + String(s._wait || "等上级决策").slice(0, 28);
    if (s.state === "idle") return "待机：" + String(s._wait || "上级判定暂无任务，随时可派活").slice(0, 28);
    var cls = _subCls(s);
    if (cls === "err") return (s.role === "监督员") ? "质检未通过" : "失败";
    return cls === "ok" ? "已完成" : "进行中";
  }

  function renderSubsDock(tl, host, list) {
    // ★ 2026-12-20（用户要求）：清单 = 协作室同一份名单（team）—— 不在名单里的旧卡片不显示，
    //   名单里还没卡的（质检员 / 监督员）补一张「在岗待机」卡。
    var subs = list || (_teamCache ? _teamAlign((tl && tl.subs) || [], _teamCache) : ((tl && tl.subs) || []));
    _teamPull();
    if (!subs.length) {
      host.setAttribute("data-k", "subs-empty");
      host.innerHTML = '<div class="sbx-empty">👥 还没有子智能体<br>主智能体派活后，这里会实时显示每个子智能体的每一步和思考过程。</div>';
      return;
    }
    var sel = null, i0;
    if (S.dock.sel) for (i0 = 0; i0 < subs.length; i0++) if (subs[i0].id === S.dock.sel) { sel = subs[i0]; break; }
    if (!sel) { S.dock.sel = null; renderSubListDock(tl, host, subs); }
    else renderSubDetailDock(tl, host, sel);
  }

  function renderSubListDock(tl, host, subs) {
    var sig = "list|" + (tl.t0 || 0), i;
    for (i = 0; i < subs.length; i++) {
      var s = subs[i];
      sig += "|" + s.id + ":" + s.state + ":" + (s.steps ? s.steps.length : 0) + ":" + (s.ms || 0) + ":" + (s.issues ? s.issues.length : 0) + ":" + (s._eid || "") + ":" + (s.task || "").length + ":" + (s._wait || "") + ":" + (s._doing || "");
    }
    if (host.getAttribute("data-k") === sig) return;
    host.setAttribute("data-k", sig);
    var st = host.scrollTop;
    var h = "";
    for (i = 0; i < subs.length; i++) {
      var s2 = subs[i], cls = _subCls(s2), stps = s2.steps || [];
      var last = stps.length ? String(stps[stps.length - 1].text || "")
        : (s2.state === "wait" ? ("在等：" + String(s2._wait || "等上级决策"))
          : (s2.state === "idle" ? ("待机：" + String(s2._wait || "上级判定暂无任务"))
            : (s2._doing || s2.text || "已派活，尚未开始")));
      if (s2.state === "done" && s2.answer) last = s2.answer;
      if (s2.state === "error" && s2.error) last = s2.error;
      // ★ 2026-12-31：等待中 → 卡片正文直接显示「在等什么」（别再显示上一句 spawn_subagents）
      if (s2.state === "wait") last = "⏳ " + (s2._doing || s2._wait || "等待中");
      var pct = (cls === "ok" || cls === "err") ? 100 : Math.min(92, 8 + stps.length * 14);
      h += '<div class="sbx-dsub ' + cls + '" data-dsid="' + sbxEsc(s2.id) + '">' +
             '<span class="sbx-sava" style="background:' + sbxEsc(s2.color || "#6366f1") + '">' + sbxEsc(String(s2.name || "员").replace(/\s+/g, "").slice(0, 1) || "员") + '</span>' +
             '<span class="sbx-dsub-info">' +
                '<span class="sbx-dsub-nm">' +
                  (s2._eid ? '<span class="sbx-seid">' + sbxEsc(s2._eid) + '</span>' : '') +
                  sbxEsc(s2.name || "子智能体") +
                 (s2.role ? '<span class="sbx-srole">' + sbxEsc(s2.role) + '</span>' : '') +
                 '<span class="sbx-sic">' + _subIco(s2) + '</span>' +
               '</span>' +
               '<span class="sbx-dsub-last">' + sbxEsc(cleanSubText(last).slice(0, 120)) + '</span>' +
               '<span class="sbx-spbar"><i class="' + cls + '" style="width:' + pct + '%"></i></span>' +
               '<span class="sbx-dsub-meta">' + _subStt(s2) + " · " + stps.length + " 步" +
                 (s2.ms ? " · " + (s2.ms / 1000).toFixed(1) + "s" : "") +
                 (s2.issues && s2.issues.length ? " · ⚠ " + s2.issues.length + " 处问题" : "") +
               '</span>' +
             '</span>' +
             '<span class="sbx-scar">›</span>' +
           '</div>';
    }
    host.innerHTML = h;
    host.scrollTop = st;
  }

  function renderSubDetailDock(tl, host, s) {
    var cls = _subCls(s), stps = s.steps || [];
    var lastQ = stps.length ? stps[stps.length - 1] : null;
    var sig = "det|" + (tl.t0 || 0) + "|" + s.id + "|" + s.state + "|" + stps.length + "|" + (s.ms || 0) + "|" +
      (lastQ ? String(lastQ.text || "").length : 0) + "|" + (s.answer || "").length + "|" +
      (s.issues ? s.issues.length : 0) + "|" + (s.error || "").length + "|" +
      (s._wait || "") + "|" + (s._doing || "");
    if (host.getAttribute("data-k") === sig) return;
    host.setAttribute("data-k", sig);
    var wasBottom = (host.scrollHeight - host.scrollTop - host.clientHeight) < 40;
    var st = host.scrollTop;
    var h = '<div class="sbx-dhd">' +
      '<button class="sbx-dback" data-dback="1" type="button">← 返回名单</button>' +
      '<span class="sbx-sava" style="background:' + sbxEsc(s.color || "#6366f1") + '">' + sbxEsc(String(s.name || "员").replace(/\s+/g, "").slice(0, 1) || "员") + '</span>' +
      (s._eid ? '<span class="sbx-seid">' + sbxEsc(s._eid) + '</span>' : '') +
      '<b>' + sbxEsc(s.name || "子智能体") + '</b>' +
      (s.role ? '<span class="sbx-srole">' + sbxEsc(s.role) + '</span>' : '') +
      '<span class="sbx-sic">' + _subIco(s) + '</span>' +
      '<span class="sbx-dsub-meta">' + _subStt(s) + " · " + stps.length + " 步" +
        (s.ms ? " · " + (s.ms / 1000).toFixed(1) + "s" : "") + '</span>' +
      '<span style="flex:1 1 auto"></span>' +
      '<button class="sbx-dback" data-dexp="1" type="button" title="把这个智能体的每一步都展开">全部展开</button>' +
      '<button class="sbx-dback" data-dcol="1" type="button" title="只留标题，全部收起">全部收起</button>' +
      '</div>';
    if (s.task) h += '<div class="sbx-dtask"><b>派给他的任务</b>　' + sbxEsc(s.task) + '</div>';
    if (s.deliverable) h += '<div class="sbx-dtask"><b>交付物要求</b>　' + sbxEsc(s.deliverable) + '</div>';
    if (s.plan) h += '<div class="sbx-dtask"><b>主智能体方案</b><br>' + sbxEsc(s.plan) + '</div>';
    if (s.model) h += '<div class="sbx-sdmeta">模型：' + sbxEsc(s.model) + '</div>';
    if (s.deps && s.deps.length) h += '<div class="sbx-sdmeta">依赖：' + sbxEsc(s.deps.join("、")) + '</div>';
    if (s.send_to && s.send_to.length) h += '<div class="sbx-sdmeta">结论交给：' + sbxEsc(s.send_to.join("、")) + '</div>';
    if (!stps.length) h += '<div class="sbx-empty">还没有步骤…</div>';
    var j;
    for (j = 0; j < stps.length; j++) {
      var q = stps[j];
      var qc = q.state === "error" ? "err" : (q.state === "think" ? "think" : (q.state === "tool" ? "tool" : ""));
      var open = q._open != null ? q._open : (j >= stps.length - 1);   // 最新一步默认展开
      // ★ 2026-12-27（用户要求）：这一步算不算「已完成」—— 出错不算；员工已交差 / 后面已经有
      //   新步骤 / 附件步骤 / 这一步本身就是 done → 都算做完 → 盖醒目独特的绿色徽章
      var stepDone = q.state !== "error" && (q.state === "done" || q.state === "ui" ||
                     s.state === "done" || j < stps.length - 1);
      if (stepDone) qc += (qc ? " " : "") + "done";
      var ico = q.state === "think" ? "💭" : (q.state === "tool" ? "🔧" : (q.state === "error" ? "⚠" :
                (q.state === "ui" ? "📎" : "·")));
      var tm = (q.t && s.t0) ? (((q.t - s.t0) / 1000).toFixed(1) + "s") : "";
      var line = cleanSubText(String(q.text || "").replace(/\s+/g, " "));
      h += '<div class="sbx-dstep ' + qc + (open ? " open" : "") + '" data-si="' + j + '">' +
             '<div class="sbx-dstep-hd">' +
               '<span class="sbx-dstep-n">#' + (j + 1) + '</span>' +
               '<span class="sbx-sic">' + ico + '</span>' +
               '<span class="sbx-dstep-tx">' + sbxEsc(line.slice(0, 90) || "（空）") + '</span>' +
               '<span class="sbx-dstep-tm">' + tm + '</span>' +
               '<span class="sbx-dstep-car">▸</span>' +
             '</div>' +
             '<div class="sbx-dstep-bd"><div class="sbx-dstep-in">' +
               (q.state === "think"
                 ? '<div class="sbx-dstep-thk">💭 ' + sbxEsc(q.text || "（无内容）") + '</div>'
                 : '<div class="sbx-dstep-txt">' + sbxEsc(q.text || "（无内容）") + '</div>') +
              '</div></div>' +
            '</div>';
    }
    if (s.issues && s.issues.length) {
      h += '<div class="sbx-sdrev"><div class="sbx-sdrvh">⚠ 质检未通过 · ' + s.issues.length + ' 处问题</div>';
      for (j = 0; j < s.issues.length; j++) {
        var x = s.issues[j] || {};
        h += '<div class="sbx-sdri"><span class="sbx-sdrwho">' + sbxEsc(x.who || "整体") + '</span>' +
             '<span class="sbx-sdrp">' + sbxEsc(x.problem || "（未写明问题）") + '</span>' +
             (x.fix ? '<span class="sbx-sdrf">→ 建议：' + sbxEsc(x.fix) + '</span>' : '') + '</div>';
      }
      h += sbxRigorHtml(s.review) + '</div>';
    } else if (s.review && s.review.pass) {
      h += '<div class="sbx-sdrev ok"><div class="sbx-sdrvh">✓ 质检通过' +
           (s.review.score != null ? ' · ' + sbxEsc(s.review.score) + ' 分' : '') + '</div>' +
           sbxRigorHtml(s.review) + '</div>';
    }
    if (s.answer) h += '<div class="sbx-sdans"><b>结论</b>' + sbxEsc(s.answer) + '</div>';
    if (s.error) h += '<div class="sbx-sderr"><b>错误</b>' + sbxEsc(s.error) + '</div>';
    host.innerHTML = h;
    if (wasBottom) host.scrollTop = host.scrollHeight;
    else host.scrollTop = st;
  }

  function cards(list) {
    if (!list || !list.length) return;
    for (var i = 0; i < list.length; i++) {
      var c = list[i] || {};
      var t = c.title || c.name || c.text || c.type || "结果";
      event({ kind: "result", label: "产出", text: String(t).slice(0, 80) });
      addArt({
        type: c.type || "doc",
        title: String(t),
        thumb: c.thumb || "",
        path: (c.payload && (c.payload.path || c.payload.rel)) || ""
      });
    }
  }

  // 一轮结束 → 把全过程写进 RSI 账本（标红步骤及原因也在里面）
  function postLedger(tl) {
    try {
      var payload = {
        task_id: tl.id, prompt: tl.prompt, t0: tl.t0, endedAt: tl.endedAt,
        steps: (tl.steps || []).map(function (s) {
          return { kind: s.kind, label: s.label, text: s.text, t: s.t,
                   red: !!s.red, reason: s.reason || "" };
        }),
        artifacts: (tl.artifacts || []).map(function (a) {
          return { type: a.type, title: a.title, path: a.path || "" };
        })
      };
      fetch("/api/sandbox/record", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d && d.ok && d.red) toast("⚠ 有 " + d.red + " 步标红，已写入 RSI 账本与教训库");
      }).catch(function () {});
    } catch (e) {}
  }

  function end() {
    var tl = S.tl;
    if (!tl || !tl.live) return;
    tl.live = false;
    tl.endedAt = Date.now();
    saveLast(tl);
    postLedger(tl);
    if (S.rec && S.rec.state !== "inactive") { try { S.rec.stop(); } catch (e) {} }
    updateMiniState(tl);
    updateMiniCaption(tl);
    if (S.ov && !S.ov.mask.hidden) syncOv();
    kick();
    // ★ 2026-12-30：流结束了但还有子智能体停在「进行中」→ 先不画「已完成」收尾球；
    //   最多等 3 分钟，之后按已完成收尾（免得流被中断后画布永远停在「进行中」）。
    if (S._subWait) { clearTimeout(S._subWait); S._subWait = 0; }
    if (hasRunSub(tl)) {
      S._subWait = setTimeout(function () {
        S._subWait = 0;
        if (S.tl !== tl || tl.live) return;     // 已经开了新一轮 → 旧定时器作废
        var ss = tl.subs || [], i;
        for (i = 0; i < ss.length; i++) {
          if (ss[i] && ss[i].state !== "done" && ss[i].state !== "error") ss[i].state = "done";
        }
        updateMiniState(tl);
        kick();
      }, 180000);
    }
  }

  function open(tl) { openOverlay(tl); }

  // ★ 2026-12-21（用户要求）：协作室**独立功能** —— 不用打开沙箱，顶栏「💬 协作室」
  //   直接开一个独立窗口（同一份群聊数据 / 同一套 @ 与收到回复）。
  var _stRoomTimer = 0;
  function closeRoomStandalone() {
    var m = document.getElementById("sbxRoomModal");
    if (m) m.hidden = true;
    if (_stRoomTimer) { clearInterval(_stRoomTimer); _stRoomTimer = 0; }
  }
  function openRoomStandalone() {
    var m = document.getElementById("sbxRoomModal");
    if (!m) {
      m = document.createElement("div");
      m.id = "sbxRoomModal";
      m.className = "sbx-roommodal";
      m.innerHTML = '<div class="sbx-roomwin">' +
          '<div class="sbx-roomhd"><b>💬 协作室</b>' +
            '<span class="sbx-roomtip">点成员头像可 @ 他（可同时 @ 多个）；不 @ 时相关员工会自动回「收到！」</span>' +
            '<button type="button" class="sbx-btn" id="sbxRoomClose">✕ 关闭</button></div>' +
          '<div class="sbx-roomhost"></div>' +
        '</div>';
      document.body.appendChild(m);
      m.addEventListener("click", function (ev) { if (ev.target === m) closeRoomStandalone(); });
      m.querySelector("#sbxRoomClose").addEventListener("click", closeRoomStandalone);
    }
    m.hidden = false;
    var host = m.querySelector(".sbx-roomhost");
    host._roomEls = null; host._roomSig = ""; host._roomRoster = null;
    _roomEls(host);
    _roomPull(host, true);
    if (!_stRoomTimer) {
      _stRoomTimer = setInterval(function () {
        var mm = document.getElementById("sbxRoomModal");
        if (!mm || mm.hidden) { clearInterval(_stRoomTimer); _stRoomTimer = 0; return; }
        _roomPull(host);
      }, 1500);
    }
  }

  // ---------------------------------------------------------------- 入口绑定
  function bindEntry() {
    var b = document.getElementById("btnSandbox");
    if (b && !b._sbxBound) {
      b._sbxBound = true;
      b.addEventListener("click", function () { openOverlay(S.tl || loadLast()); });
    }
    var rb = document.getElementById("btnRoom");
    if (rb && !rb._sbxRoomBound) {
      rb._sbxRoomBound = true;
      rb.addEventListener("click", openRoomStandalone);
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindEntry);
  } else {
    bindEntry();
  }
  setTimeout(bindEntry, 800);
  setTimeout(bindEntry, 2500);

  window.Sandbox = {
    begin: begin,
    event: event,
    ui: ui,
    cards: cards,
    end: end,
    open: open,
    openRoom: openRoomStandalone,
    openOverlay: openOverlay,
    closeOverlay: closeOverlay,
    isOpen: function () { return !!(S.ov && !S.ov.mask.hidden); },
    _state: S
  };
})();
