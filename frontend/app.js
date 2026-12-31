/* 本地多模态助手 —— 前端逻辑 */
(() => {
  const $ = (s) => document.querySelector(s);
  let images = [];          // 待发送附件 base64（含 data: 前缀）
  // ★ 涂抹选区（精确微改）：在这张图上涂过的地方才会被重画，别处一个像素不动。
  //   实测：整图微改（img2img）**改不准** ——「换衣服颜色」「加眼镜」在
  //   0.45/0.60/0.85 都没生效，0.85 换背景还会把脸重画；涂选区 + 局部重绘才行。
  let selMask = null;       // 选区蒙版（base64 PNG，无前缀；白=要改）
  let selMaskOn = null;     // 涂在哪张图上（data URL），用于「重涂」
  let docs = [];            // 待发送文档：[{name, text, chars}]（拖进来时抽取正文）
  let videoB64 = null;      // 待发送视频帧 base64 列表
  let streaming = false;
  // 每轮只提示一次「AI 正在写代码」，别刷屏
  let typingHintShown = false;
  let abortCtl = null;      // 用于「■ 终止」：中断当前的流式请求
  let aborted = false;      // 标记本轮是用户主动终止的（不是出错）
  // ★ 2026-11-23：「⏸ 暂停」用的两个状态。
  //   pausedNow —— 这一轮是"暂停"而不是"终止"：收尾时**不写〔已终止〕作废标记**，
  //                因为用户要的是"接着写"，写作业标记会让模型下次不敢续。
  //   pendingResume —— 暂停时的断点快照 {answer, prompt}，点「▶ 继续」时用。
  let pausedNow = false;
  let pendingResume = null;
  const history = [];       // 会话消息（用于多轮上下文）
  // 会话标识（后端据此把历史会话落盘，供记忆检索）
  let sessionId = localStorage.getItem("ai_session_id") || "";
  const setSessionId = (sid) => {
    sessionId = sid || "";
    if (sessionId) localStorage.setItem("ai_session_id", sessionId);
  };

  // 工具名 → 中文展示
  // ★ 2026-11-15：改成**从 LiveCard 取**（唯一一份实现）。
  //   原来这里是一份字面量、群聊又自己维护一份，两边迟早不一致
  //   （曾经出现「单聊显示中文、群聊显示 selfdev_grep」）。现在只有 livecard.js
  //   里那一份，单聊和群聊读的是同一个对象。
  const TOOL_LABELS = (window.LiveCard && window.LiveCard.LABELS) || {};

  const messagesEl = $("#messages");
  const inputEl = $("#input");
  const mainEl = $("#main");

  // ---------- 最近自动执行（actlog）----------
  // 后端 /api/actlog 早就有了，但前端一直没引用 —— 用户完全看不到「最近自动执行」。
  // 这里在抽屉里加一个折叠区块，拉最近 5 条（时间 + 结果）渲染出来。
  async function loadActLog() {
    const box = $("#actlogList");
    if (!box) return;
    box.textContent = "加载中…";
    try {
      // ⚠️ 2026-11-19 实测：原来打的是 /api/actlog —— 这个端点**根本不存在**（404），
      //    所以这块就算有 HTML 也永远是「读取失败」。后端只有 /api/timeline 和
      //    /api/selfiter/actlog，两者同一份数据；用 timeline（字段已修好、无需鉴权）。
      const r = await fetch("/api/timeline");
      const data = await r.json();
      const items = Array.isArray(data) ? data : (data.items || data.logs || []);
      const recent = items.slice(-5).reverse();
      if (!recent.length) { box.textContent = "暂无自动执行记录"; return; }
      box.innerHTML = recent.map((it) => {
        const t = it.time || it.ts || it.at || "";
        const ok = it.ok !== false && it.success !== false;
        // ⚠️ 不要用 it.result —— actlog 里 result 是 "ok"/"fail"，直接显示会变成
        //    一堆「ok / fail」而不是「改了什么」。标题在 title/summary 里。
        const res = it.title || it.summary || it.action || it.msg || it.message || "";
        return `<div class="actlog-item"><span class="actlog-time">${esc(String(t))}</span>` +
          `<span class="actlog-res ${ok ? "ok" : "fail"}">${esc(String(res))}</span></div>`;
      }).join("");
    } catch (e) {
      box.textContent = "读取失败：" + (e && e.message ? e.message : e);
    }
  }
  (function bindActLog() {
    const d = $("#actlogBox");
    if (!d) return;
    d.addEventListener("toggle", () => { if (d.open) loadActLog(); });
  })();

  // ---------- 本轮交付清单（/api/delivery/checklist）----------
  // 2026-11-23：回复末尾会自动追加「已交付 / 未交付 / 下一步」，但用户回头翻
  // 历史消息时找不到「上一轮到底交付了什么」。这里在侧栏给一个随时可查的入口，
  // 数据与回复里那份同源（后端只读本轮 actlog，没动过东西就返回空串）。
  async function loadDeliveryChecklist() {
    const box = $("#deliveryList");
    if (!box) return;
    box.textContent = "加载中…";
    try {
      const r = await fetch("/api/delivery/checklist");
      const data = await r.json();
      if (!data || data.ok === false) {
        box.textContent = "读取失败：" + ((data && data.error) || "接口没有返回数据");
        return;
      }
      const text = String(data.text || "").trim();
      // 空串 = 本轮没有改动（纯闲聊 / 纯查询）。如实给空态，别编内容。
      if (!text) {
        box.textContent = "本轮没有改动（纯对话 / 查询不需要交付清单）";
        return;
      }
      box.innerHTML = text.split("\n").map((line) => {
        // 去掉 markdown 的分隔线「---」和加粗「**」，这里只做纯文本展示
        const s = line.replace(/\*\*/g, "").replace(/^\s*-{3,}\s*$/, "").trim();
        if (!s) return "";
        const cls = /^-?\s*已交付/.test(s) ? "ok" : (/^-?\s*未交付/.test(s) ? "fail" : "");
        return '<div class="actlog-item"><span class="actlog-res ' + cls + '">' +
          esc(String(s)) + "</span></div>";
      }).join("");
    } catch (e) {
      box.textContent = "读取失败：" + (e && e.message ? e.message : e);
    }
  }
  (function bindDeliveryChecklist() {
    const d = $("#deliveryBox");
    if (!d) return;
    d.addEventListener("toggle", () => { if (d.open) loadDeliveryChecklist(); });
  })();

  // ---------- 会话时间轴（timeline）----------
  // 右侧可折叠面板：拉 /api/timeline，每条一个圆点 + 一行摘要，点击展开详情。
  // 成功绿 / 回滚红；无记录时显示「本会话暂无自动改动」。
  async function renderTimeline() {
    const box = $("#timelineList");
    if (!box) return;
    box.textContent = "加载中…";
    try {
      // ⚠️ 不要传 session_id：actlog.jsonl 是**全局**自动改动日志，里面没有
      //    会话字段。后端按 session_id 过滤时会把全部记录滤掉，结果永远显示
      //    「本会话暂无自动改动」—— 这个功能就等于没做。
      const r = await fetch("/api/timeline");
      const data = await r.json();
      const items = Array.isArray(data) ? data : (data.items || data.events || []);
      if (!items.length) { box.textContent = "本会话暂无自动改动"; return; }
      box.innerHTML = items.map((it) => {
        const t = it.time || it.ts || it.at || "";
        const ok = it.ok !== false && it.success !== false && it.rollback !== true;
        const sum = it.summary || it.title || it.action || it.msg || it.message || "";
        const detail = it.detail || it.desc || it.description || it.result || "";
        return `<div class="tl-item ${ok ? "ok" : "fail"}">` +
          `<div class="tl-dot"></div>` +
          `<div class="tl-body">` +
          `<div class="tl-sum"><span class="tl-time">${esc(String(t))}</span>${esc(String(sum))}</div>` +
          (detail ? `<div class="tl-detail" hidden>${esc(String(detail))}</div>` : "") +
          `</div></div>`;
      }).join("");
      box.querySelectorAll(".tl-item").forEach((el) => {
        el.addEventListener("click", () => {
          const d = el.querySelector(".tl-detail");
          if (d) d.hidden = !d.hidden;
        });
      });
    } catch (e) {
      box.textContent = "读取失败：" + (e && e.message ? e.message : e);
    }
  }
  (function bindTimeline() {
    const d = $("#timelineBox");
    if (!d) return;
    d.addEventListener("toggle", () => { if (d.open) renderTimeline(); });
  })();

  // ---------- 基础工具 ----------
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // ---------- 顶栏快捷入口：待批准 / 推荐新功能（2026-11-20）----------
  // 本轮只做「按钮 + 角标 + 点击打开对应抽屉」；抽屉内容下一轮单独做。
  // 设计要点：
  //   · 角标数字为 0 时自动隐藏（hidden），不占视觉噪音；
  //   · 抽屉用统一的 .tq-drawer 浮层，点遮罩 / 按 Esc / 再点按钮都能关；
  //   · 抽屉内容先给一句占位说明，下一轮再往里填真实列表 —— 这样按钮
  //     现在就是「活的」，不会点了没反应。
  function setBadge(id, n) {
    const el = document.getElementById(id);
    if (!el) return;
    const v = Number(n) || 0;
    el.textContent = v > 99 ? "99+" : String(v);
    el.hidden = v <= 0;
  }

  // 打开 / 关闭一个快捷抽屉。同一时间只留一个，避免叠在一起。
  let _tqOpen = null;
  function closeQuickDrawer() {
    if (!_tqOpen) return;
    _tqOpen.remove();
    _tqOpen = null;
    document.removeEventListener("keydown", _tqEsc);
  }
  function _tqEsc(e) { if (e.key === "Escape") closeQuickDrawer(); }
  function openQuickDrawer(key, title, bodyHtml) {
    // 再点同一个按钮 = 收起
    if (_tqOpen && _tqOpen.dataset.key === key) { closeQuickDrawer(); return; }
    closeQuickDrawer();
    const mask = document.createElement("div");
    mask.className = "tq-mask";
    mask.dataset.key = key;
    mask.innerHTML =
      '<div class="tq-drawer" role="dialog" aria-modal="true">' +
      '<div class="tq-drawer-head"><b>' + esc(title) + '</b>' +
      '<button type="button" class="tq-close" title="关闭">✕</button></div>' +
      '<div class="tq-drawer-body">' + bodyHtml + '</div>' +
      '</div>';
    mask.addEventListener("click", (e) => {
      // 点遮罩（不是抽屉本体）才关
      if (e.target === mask) closeQuickDrawer();
    });
    mask.querySelector(".tq-close").onclick = closeQuickDrawer;
    document.body.appendChild(mask);
    _tqOpen = mask;
    document.addEventListener("keydown", _tqEsc);
  }

  // 拉一次角标数字。后端接口还没做时静默失败，角标保持隐藏 ——
  // 不能因为一个可选接口 404 就在控制台刷红、更不能挡住页面。
  async function refreshTopBadges() {
    try {
      const r = await fetch("/api/pending/count");
      if (r.ok) {
        const d = await r.json();
        setBadge("pendingBadge", d.count || d.pending || 0);
      }
    } catch (e) { /* 接口未就绪：忽略 */ }
    // 推荐新功能的角标：优先用 featpanel.js 的 renderBadge()（它读的是
    // /api/featradar/recommend 的未读计数，和面板里看到的是同一份数据）；
    // 它没加载好时再退回旧的 /api/suggest/count。
    if (window.__refreshSuggestBadge) {
      try { await window.__refreshSuggestBadge(); } catch (e) { /* 忽略 */ }
    } else {
      try {
        const r = await fetch("/api/suggest/count");
        if (r.ok) {
          const d = await r.json();
          setBadge("suggestBadge", d.count || d.suggestions || 0);
        }
      } catch (e) { /* 接口未就绪：忽略 */ }
    }
  }

  // 顶栏两个按钮的点击处理（2026-11-20 接入 featpanel.js 的真实面板）
  //   · 【待批准】→ featpanel.renderPending()：展开「待批准」卡片列表；
  //   · 【推荐新功能】→ featpanel.renderRecommend()：触发生成并展开推荐卡片。
  //   两个函数都返回 Promise；面板没加载好时退回占位抽屉，保证按钮永远「有反应」。
  //   注意：featpanel.js 暴露的全局名可能是 FeatPanel / featpanel / __featpanel，
  //   这里统一用 _featPanel() 取，避免因为大小写/命名差异导致按钮点了没反应。
  function _featPanel() {
    return window.FeatPanel || window.featpanel || window.__featpanel || null;
  }
  // 调 featpanel 的某个方法；返回 true 表示已成功交给面板处理。
  // 面板方法可能同步抛错、也可能返回 rejected Promise —— 两种都兜住，
  // 失败时返回 false，让调用方退回占位抽屉（而不是静默失败）。
  function _callFeatPanel(method) {
    const fp = _featPanel();
    if (!fp || typeof fp[method] !== "function") return false;
    try {
      const ret = fp[method]();
      if (ret && typeof ret.then === "function") {
        ret.then(null, (e) => {
          console.warn("[featpanel] " + method + " 失败：", e);
          if (typeof showToast === "function") showToast("面板加载失败，请稍后再试", "warn");
        });
      }
      return true;
    } catch (e) {
      console.warn("[featpanel] " + method + " 抛错：", e);
      return false;
    }
  }

  (function bindTopQuick() {
    const bp = document.getElementById("btnPending");
    const bs = document.getElementById("btnSuggest");
    // 【待批准】：优先让 featpanel 展开「待批准」卡片；面板没就绪时退回占位抽屉。
    if (bp) bp.onclick = () => {
      if (_callFeatPanel("renderPending")) return;
      openQuickDrawer(
        "pending", "✅ 待批准",
        '<p class="tq-empty">这里会列出等待你批准的改动。' +
        '（推荐面板还没加载好，请稍后再点一次。）</p>'
      );
    };
    // 【推荐新功能】：优先让 featpanel 触发生成并展开推荐卡片；
    // 面板没就绪时退回占位抽屉（不再只调 open()，那样不会触发生成）。
    if (bs) bs.onclick = () => {
      if (_callFeatPanel("renderRecommend")) return;
      openQuickDrawer(
        "suggest", "💡 推荐新功能",
        '<p class="tq-empty">推荐面板还没加载好，请稍后再点一次。</p>'
      );
    };
    // 【🎨 画布】：把画布拎成浮层看，不用在聊天记录里往回翻
    const bc = document.getElementById("btnCanvas");
    if (bc) bc.onclick = () => { openCanvasPanel(); };
    refreshTopBadges();
    // 每 60 秒刷一次角标；页面隐藏时不刷，省电
    setInterval(() => {
      if (!document.hidden) refreshTopBadges();
    }, 60000);
  })();
  window.__refreshTopBadges = refreshTopBadges;

  // ---------- featradar 事件 → 刷新红点（2026-11-20）----------
  // 后端在「推荐雷达」有新结果时会推一个 featradar 事件（SSE / EventSource，
  // 或由 featpanel.js 用 CustomEvent 转发）。这里统一监听两种来源：
  //   · window 上的 CustomEvent("featradar")（featpanel.js 转发用）；
  //   · 若页面已有 EventSource 连到 /api/featradar/stream，也顺手接上。
  // 事件到达时调 refreshBadge 刷新红点 —— 这里 refreshBadge 就是 refreshTopBadges
  // （它内部会优先走 featpanel 的 __refreshSuggestBadge，读的是同一份未读计数）。
  (function bindFeatRadar() {
    const refreshBadge = () => {
      try { refreshTopBadges(); } catch (e) { /* 忽略 */ }
    };
    // 1) 自定义事件（页面内其它模块 dispatchEvent("featradar") 时刷新红点）
    window.addEventListener("featradar", refreshBadge);
    // 2) ★ 2026-11-24 删掉这条死连接（全面检验时实测）：
    //    原来这里 `new EventSource("/api/featradar/stream")`，但后端**从来没有**
    //    这个 SSE 路由 —— 实测 GET /api/featradar/stream 返回 405（被
    //    /api/featradar/{iid} 的动态路由吞掉），featpanel.js 里也没有任何
    //    dispatchEvent("featradar")。结果：每次打开页面白打一次 405、连上即 error
    //    关闭，属于纯死代码。红点本来就有 60 秒轮询兜底（见上面 setInterval）。
    //    将来真要实时推送：后端先加 SSE 路由，再回这里接，别先连。
  })();

  // ---------- 自由查看（2026-11-12 用户要求）----------
  // 问题：AI 每有一点动静就把滚动条拽到底，用户想停在中间看某一步根本做不到。
  // 做法：不逐个去改那十几处 `scrollTop = scrollHeight`（漏一处就又会被拉走），
  //      而是直接接管 messagesEl.scrollTop 的写入 —— freeView 开着时，
  //      凡是「想滚到底部」的写入一律忽略；用户自己滚动、点按钮恢复都不受影响。
  let freeView = false;
  let _keepTop = 0;       // 自由查看期间「用户想停留的位置」
  let _userActAt = 0;     // 用户最后一次主动滚动的时间戳
  const _userActing = () => Date.now() - _userActAt < 600;

  function syncFreeBtn() {
    const b = $("#freeViewBtn");
    if (!b) return;
    b.classList.toggle("fv-on", freeView);
    b.textContent = freeView ? "📌 自由查看中" : "⬇ 跟随最新";
    b.title = freeView
      ? "已暂停自动滚动 —— 可以停在任意位置慢慢看。点一下恢复跟随最新"
      : "AI 有新内容时自动滚到最新。点一下暂停，就能停在某一步慢慢看";
  }
  let _startHold = null;    // 由 bindFreeView 注入：进入自由查看时启动「逐帧守位」
  function setFreeView(v) {
    if (freeView === v) return;
    freeView = v;
    if (v) {
      _keepTop = messagesEl.scrollTop;   // 记住「就停在这儿」
      if (_startHold) _startHold();
    }
    syncFreeBtn();
  }
  function scrollBottom(force) {
    if (force) setFreeView(false);
    if (freeView) return;
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }
  const _nearBottom = () =>
    messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 60;
  (function bindFreeView() {
    const _d = Object.getOwnPropertyDescriptor(Element.prototype, "scrollTop");
    const _maxTop = () => Math.max(0, messagesEl.scrollHeight - messagesEl.clientHeight);
    let _lastScrollAt = 0;      // 上一次滚动事件时间（判断「正在连续滚动」，含触摸惯性）
    // 程序自己写位置时必须标记一下：否则这次写入触发的 scroll 事件会被当成
    // 「用户滚到这儿了」，反而把 _keepTop 改成底部 —— 那正是之前一直跳底的原因之一。
    let _reverting = false;
    const _setTop = (v) => {
      if (!_d || !_d.set) return;
      _reverting = true;
      try { _d.set.call(messagesEl, v); } finally { _reverting = false; }
    };
    if (_d && _d.set) {
      Object.defineProperty(messagesEl, "scrollTop", {
        configurable: true,
        get() { return _d.get.call(this); },
        set(v) {
          // ★ 2026-11-12 三次反馈「还是会被带下去」：
          //   原来只拦「写入值≈底部」这一种，只要有一条路径写的是「离底部差几像素」
          //   的值就漏过去了。现在自由查看期间干脆**不接受任何 JS 写入**，
          //   一律写回用户停留的位置 —— 视口只由用户的手势决定。
          if (freeView) { _setTop(Math.min(_keepTop, _maxTop())); return; }
          _d.set.call(this, v);
        },
      });
    }
    // scrollTo / scrollBy 是浏览器内部滚动，同样绕开上面的 setter —— 一并挡住
    const _sto = messagesEl.scrollTo, _sby = messagesEl.scrollBy;
    if (typeof _sto === "function") {
      messagesEl.scrollTo = function (a, b) { if (freeView) return; return _sto.call(this, a, b); };
    }
    if (typeof _sby === "function") {
      messagesEl.scrollBy = function (a, b) { if (freeView) return; return _sby.call(this, a, b); };
    }
    const b = $("#freeViewBtn");
    if (b) b.onclick = () => {
      setFreeView(!freeView);
      if (!freeView) scrollBottom();     // 恢复跟随时立刻跳到最新
    };
    // 用户自己往上滚 → 自动进入自由查看，否则刚滚上去就被拽回来
    const maybeFree = () => {
      if (freeView) return;
      if (!_nearBottom()) setFreeView(true);
    };
    // 任何「像用户在滚」的动作都记一笔，用于区分「用户自己滚」和「程序把他拽走」
    const markUser = () => { _userActAt = Date.now(); };
    ["wheel", "touchstart", "touchmove", "pointerdown", "mousedown", "keydown"].forEach((ev) =>
      messagesEl.addEventListener(ev, markUser, { passive: true })
    );
    messagesEl.addEventListener("wheel", () => requestAnimationFrame(maybeFree), { passive: true });
    messagesEl.addEventListener("touchmove", maybeFree, { passive: true });
    // ★ 2026-11-12 用户报「拖滚动条上去看，模型一有动作还是被拽到底部」：
    //   拖滚动条 / 按 PageUp / 点滚动槽**都不会触发 wheel**，上面那条检测就漏了。
    //   补一条 scroll 监听：只要不是「贴着底部」，就自动进入自由查看。
    //   （程序化滚到底时 _nearBottom() 为真，不会误判。）
    messagesEl.addEventListener("scroll", () => {
      const _now = Date.now();
      const _continuous = _now - _lastScrollAt < 140;   // 连续滚动中（含惯性）
      if (_reverting) return;          // 程序自己写的，不算用户意图
      _lastScrollAt = _now;
      if (!freeView) { requestAnimationFrame(maybeFree); return; }
      // 自由查看期间「位置归谁」统一交给 holdLoop 判断（见下），
      // 这里只做一件事：用户手势刚过 / 正在连续滚动，就把他停的位置记下来。
      if (_userActing() || _continuous) _keepTop = messagesEl.scrollTop;
    }, { passive: true });
    // ★ 2026-11-12 修「模型一有动作就跳到底部」的真正元凶：
    //   每来一个工具调用，addToolChip 会调 chip.scrollIntoView({block:"nearest"})，
    //   而 scrollIntoView 是**浏览器内部滚动**，根本不经过上面那个 scrollTop setter，
    //   所以 freeView 挡不住它 —— 实测每调一次工具就跳一次底。
    //   这里在自由查看期间把「消息区内部元素」的 scrollIntoView 直接跳过；
    //   其余元素（侧栏、面板等）照常。
    const _siiv = Element.prototype.scrollIntoView;
    if (typeof _siiv === "function") {
      Element.prototype.scrollIntoView = function (opt) {
        if (freeView && messagesEl.contains(this)) return;
        return _siiv.call(this, opt);
      };
    }
    // ★ 最终方案（2026-11-12 三次反馈「自由查看要完全由用户决定」）：
    //   前面几版都在「猜哪条路径会把视口拽走」（scrollTop 写入 / scrollIntoView /
    //   scrollTo / DOM 变化），总有漏的：图片加载完、布局变化、浏览器滚动锚定、
    //   focus()、拖滚动条…… 用户实测还是会被带下去。
    //   改成不猜：自由查看期间开一个逐帧看门狗，只要发现视口「一下跳到底部」、
    //   而用户并没有在做手势，就立刻写回用户停留的位置。
    //   判据：程序滚动几乎总是一帧内直接跳到 scrollHeight；人滚轮/拖动是渐进的。
    let _holdRAF = 0;
    let _lastSeen = messagesEl.scrollTop;
    function holdLoop() {
      if (!freeView) { _holdRAF = 0; return; }
      const cur = messagesEl.scrollTop;
      const maxTop = _maxTop();
      const now = Date.now();
      // 用户自己滚（有手势 / 正在连续滚动，含触摸惯性）→ 以他为准；
      // 否则只要位置被挪动就拉回 —— 不再要求「一帧跳到底」，
      // 渐进式滚动（动画、图片加载、布局重排）同样拦得住。
      const userDriving = _userActing() || (now - _lastScrollAt < 140);
      if (Math.abs(cur - _keepTop) >= 1) {
        if (userDriving) _keepTop = Math.min(cur, maxTop);
        else _setTop(Math.min(_keepTop, maxTop));
      }
      _lastSeen = messagesEl.scrollTop;
      _holdRAF = requestAnimationFrame(holdLoop);
    }
    _startHold = function () {
      if (_holdRAF) return;
      _lastSeen = messagesEl.scrollTop;
      _holdRAF = requestAnimationFrame(holdLoop);
    };
    syncFreeBtn();
  })();

  // ---------- 思考框：跟随视口 / 固定原位（2026-11-12 用户要求）----------
  // 「跟随」= 思考时固定悬浮在左下角（.think-dock, position:fixed），滚到哪都能看到它在想什么；
  // 「固定」= 老老实实待在消息流里（工具条之前），不跟着滚。
  // 状态记在 localStorage.think_follow，刷新后保持。
  // ★ 2026-11-12 用户反馈「点了跟随，有时能跟有时又回原位」：
  //   原来只认 `_thinkLive` 一个框，且正文一开始输出就无条件收回原位 —— 把用户
  //   选的「跟随」也一起盖掉了；思考结束后 _thinkLive 置空，再点按钮就完全没反应。
  //   现在用 _thinkBoxes 登记**所有**思考框，按 thinkFollow 统一定位，
  //   正文输出也不再强行收回（只有用户选「固定」才收）。
  let thinkFollow = localStorage.getItem("think_follow") !== "0";
  let _thinkLive = null;              // 当前这轮还在思考的 thinkWrap
  const _thinkBoxes = new Set();      // 还活在页面上的所有思考框

  function syncThinkBtn() {
    const b = $("#thinkFollowBtn");
    if (!b) return;
    b.classList.toggle("tf-on", thinkFollow);
    // 文案按用户原话写清楚：跟随 = 相对视口固定；固定 = 回消息流原位
    b.textContent = thinkFollow ? "🧠 跟随视角" : "📍 回到原位";
    b.setAttribute("aria-pressed", thinkFollow ? "true" : "false");
    b.title = thinkFollow
      ? "当前：跟随视角 —— 思考框固定在视口左下角，滚到哪都看得到。点一下改为「回到原位」"
      : "当前：回到原位 —— 思考框待在消息流原来的位置（工具条之前），不浮动。点一下改为「跟随视角」";
  }
  // 计算悬浮位置：钉在「视口左上角、顶栏下方」，左边对齐主区域
  // ★ 2026-11-12 用户反馈「左下角会挡到回答内容」→ 从输入区上方改到左上方。
  // 顶栏会收起/展开（max-height 过渡）、窗口会缩放，所以不能硬编码，每次 dock / resize 都重算
  function placeThinkDock(w) {
    if (!w || !w.classList.contains("think-dock")) return;
    const mRect = mainEl ? mainEl.getBoundingClientRect() : null;
    const topBar = document.querySelector("#topBar");
    const tRect = topBar ? topBar.getBoundingClientRect() : null;
    const vw = window.innerWidth, vh = window.innerHeight;
    const left = Math.max(8, (mRect ? mRect.left : 0) + 16);
    // 顶栏展开时贴在它下沿再往下 12px；收起后（max-height:0）用 12px 兜底
    let top = tRect && tRect.height > 4 ? Math.max(12, tRect.bottom + 12) : 12;
    // 窗口很矮时别把框顶出视口下沿
    const cap = Math.max(12, vh - 140);
    if (top > cap) top = cap;
    const avail = (mRect ? mRect.width : vw) - 32;
    w.style.left = Math.round(left) + "px";
    w.style.top = Math.round(top) + "px";
    // ⚠️ 必须清掉旧的 bottom：top 和 bottom 同时有值时框会被拉成整屏高
    w.style.bottom = "";
    w.style.width = Math.max(220, Math.min(430, Math.round(avail))) + "px";
  }
  // 所有浮动中的思考框都要跟着重排（窗口缩放、输入框变高、切按钮）
  function placeAllThinkDocks() {
    document.querySelectorAll("body > .think-dock").forEach((n) => placeThinkDock(n));
  }
  window.addEventListener("resize", placeAllThinkDocks);
  // 输入框高度会变（多行输入、附件条出现）→ 用 ResizeObserver 实时跟随，别等 resize
  (function watchComposer() {
    const comp = document.querySelector(".composer");
    if (!comp || typeof ResizeObserver !== "function") return;
    try {
      new ResizeObserver(() => placeAllThinkDocks()).observe(comp);
    } catch (e) { /* 老浏览器忽略 */ }
  })();
  // 把当前这轮的思考框按当前偏好摆好（思考途中切按钮也能立刻生效）
  // 切换/新建/清空对话时：悬浮的思考框挂在 body 上，不会随 messagesEl.innerHTML 一起消失，
  // 必须手动摘掉，否则会一直浮在左下角。
  function dockOne(w) {
    // ★ 2026-11-12 修：原来这里要求 `w._home` 必须存在，否则直接 return ——
    //   没有锚点的思考框点「跟随」就完全没反应（用户反馈「有时候点了不跟」就是这个）。
    //   现在不再依赖 _home：进消息流时就地插一个注释占位当锚点，绝对回得去。
    if (!w) return;
    if (!w.classList.contains("think-dock")) {
      if (!w._ph || !w._ph.parentNode) {
        w._ph = document.createComment("think-anchor");
        if (w.parentNode) w.parentNode.insertBefore(w._ph, w);
      }
      w.classList.add("think-dock");
      // 挂到 body 上：.messages 是 overflow:auto 的滚动容器，
      // 留在里面虽然 fixed 也能浮起来，但一旦以后给祖先加 transform/contain 就会失效。
      // 直接挂 body 最稳，也彻底不占消息流高度（不会把内容挤动）。
      document.body.appendChild(w);
    }
    placeThinkDock(w);
    ensureThinkHome(w, sendThinkHome);
    ensureThinkScrollBtn(w);
  }
  // ★ 2026-11-12 用户三次反馈「点了跟随，过一会儿又自己回原位」：
  //   根因是**好几处**都会调 undockOne（正文开始输出、思考结束、新一轮开始…），
  //   只要有一处没判断 thinkFollow，用户选的「跟随」就被悄悄盖掉。
  //   现在把判断收进函数本身：跟随模式下**一律拒绝**收回，只有 force=true 才允许
  //   （新一轮清理上一轮框时用 force）。这样以后再加调用点也不会再破坏跟随。
  function undockOne(w, force) {
    if (!w || !w.classList.contains("think-dock")) return;
    if (thinkFollow && !force) return;
    w.classList.remove("think-dock");
    w.style.left = w.style.bottom = w.style.width = w.style.top = "";
    // ★ 优先按占位节点回原位（精确到「工具条之前」）。
    //   以前只认 _home，那一轮的容器被清掉时会 appendChild 到消息区末尾 ——
    //   用户看到的就是「点了固定，它跑到最下面去了，不是原位」。
    const ph = w._ph;
    if (ph && ph.parentNode) ph.parentNode.insertBefore(w, ph);
    else if (w._home && w._home.parentNode === messagesEl) messagesEl.insertBefore(w, w._home);
    else messagesEl.appendChild(w);
  }
  // ---------- 思考卡片右上角「归位」（2026-11-13 用户要求）----------
  // 跟随视角下卡片浮在视口里；用户想让它回原位时，不必跑去工具条切全局开关 ——
  // 卡片右上角直接给一颗【归位】，只让**这一张**回原位，其它卡片和全局偏好都不动。
  // ⚠️ 为什么要 _noFollow 标记：下面的 watchThinkEscape 会盯着「跟随模式下被挪回消息流」
  //    的框并立刻重新浮起；不打标记的话点完归位会马上又被弹回浮动状态（按钮等于没反应）。
  function ensureThinkHome(w, onHome) {
    if (!w) return null;
    let b = w._homeBtn;
    if (!b) {
      b = document.createElement("button");
      b.type = "button";
      b.className = "think-home";
      b.textContent = "归位";
      b.title = "让这张思考卡片回到消息流里的原位置（其它卡片和「跟随视角」设置不受影响）";
      b.setAttribute("aria-label", "思考卡片归位");
      b.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (typeof b._onHome === "function") b._onHome(w);
      });
      w._homeBtn = b;
    }
    b._onHome = onHome;
    if (b.parentNode !== w) w.appendChild(b);
    return b;
  }
  // ---------- 思考卡片「跟随思考」开关（2026-11-19 用户要求）----------
  // 用户原话：「在【归位】按钮的正下方增加一个【跟随思考】的按钮，当模型不断流式输出
  //   思考过程时能够自动下滑显示最新输出的思考内容，可以自由选择开与关」。
  // 分工：真正的滚动动作在 livecard.js 的 paintThink() 里（单聊/群聊共用那一份绘制），
  //   这里只管开关状态 + 按钮外观，通过 window.__thinkScrollFollow 传过去 ——
  //   不这么做的话单聊和群聊要各写一套滚动逻辑，迟早只修好一边。
  let thinkScrollFollow = localStorage.getItem("think_scroll_follow") !== "0";   // 默认开
  window.__thinkScrollFollow = thinkScrollFollow;

  function syncThinkScrollBtn(w) {
    const b = w && w._scrollBtn;
    if (!b) return;
    b.classList.toggle("is-on", thinkScrollFollow);
    b.setAttribute("aria-pressed", thinkScrollFollow ? "true" : "false");
    b.title = thinkScrollFollow
      ? "跟随思考：开 —— 思考正文会自动滚到最新一句。点一下关闭"
      : "跟随思考：关 —— 思考正文停在你当前位置不自动下滑。点一下开启";
  }
  function setThinkScrollFollow(v, silent) {
    thinkScrollFollow = !!v;
    window.__thinkScrollFollow = thinkScrollFollow;
    try { localStorage.setItem("think_scroll_follow", thinkScrollFollow ? "1" : "0"); } catch (e) { /* 隐私模式 */ }
    _thinkBoxes.forEach(syncThinkScrollBtn);
    // 打开的瞬间就把现有卡片滚到最新位置，不然要等下一帧才有反应，像"没生效"
    if (thinkScrollFollow) {
      _thinkBoxes.forEach((w) => {
        const body = w && w.querySelector && w.querySelector(".think-body");
        if (body && body.classList.contains("open")) body.scrollTop = body.scrollHeight;
      });
    }
    if (!silent && typeof showToast === "function") {
      showToast(thinkScrollFollow
        ? "跟随思考已开启：思考正文会自动滚到最新一句"
        : "跟随思考已关闭：思考正文不再自动下滑", "");
    }
  }
  function ensureThinkScrollBtn(w) {
    if (!w) return null;
    let b = w._scrollBtn;
    if (!b) {
      b = document.createElement("button");
      b.type = "button";
      b.className = "think-follow";
      b.textContent = "跟随";
      b.setAttribute("aria-label", "跟随（思考内容自动滚到最新）");
      b.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        setThinkScrollFollow(!thinkScrollFollow);
      });
      w._scrollBtn = b;
    }
    syncThinkScrollBtn(w);
    if (b.parentNode !== w) w.appendChild(b);
    return b;
  }
  // ★ 2026-11-13 用户报 bug：点【归位】后「跟随视角」开关看着没变化，要连点两次才恢复跟随。
  //   原因：归位只把这张卡挪回原位，全局 thinkFollow 仍是 true、按钮仍显示「🧠 跟随视角」；
  //   用户点一次其实是把它关掉（卡片本来就在原位，界面毫无变化），必须点第二次才真的恢复。
  //   修法：归位后如果已经没有任何卡片在浮动，就把全局开关同步关掉 ——
  //   让开关状态永远等于「实际有没有卡片在跟随」，用户点一次就能恢复。
  function syncFollowIdle() {
    if (!thinkFollow) return;
    const anyFloating = Array.from(_thinkBoxes).some(
      (n) => n.isConnected && n.classList.contains("think-dock") && !n._noFollow
    );
    if (anyFloating) return;   // 还有卡片跟着 → 跟随仍成立，开关保持不动
    thinkFollow = false;
    try { localStorage.setItem("think_follow", "0"); } catch (e) { /* 隐私模式 */ }
    syncThinkBtn();
  }
  // 单人模式的「归位」：只把这一张放回原位；没有别的卡在跟随时，全局开关一并关掉
  function sendThinkHome(w) {
    if (!w || !w.isConnected) return;
    w._noFollow = true;
    undockOne(w, true);
    syncFollowIdle();
    if (typeof showToast === "function") showToast("思考卡片已归位", "");
  }
  function clearThinkDock() {
    _thinkLive = null;
    _thinkBoxes.clear();
    document.querySelectorAll("body > .think-dock").forEach((n) => {
      if (n._ph && n._ph.parentNode) n._ph.parentNode.removeChild(n._ph);
      n._ph = null;
      n.remove();
    });
  }
  // 按当前偏好把**所有**思考框摆好（思考途中、思考结束后切按钮都立刻生效）
  function applyThinkDock() {
    _thinkBoxes.forEach((w) => {
      if (!w.isConnected) { _thinkBoxes.delete(w); return; }
      // 点过「归位」的卡片保持原位，不再被全局「跟随视角」拽起来
      if (w._noFollow) { undockOne(w, true); return; }
      if (thinkFollow) dockOne(w); else undockOne(w);
    });
    if (thinkFollow) placeAllThinkDocks();
  }
  function setThinkFollow(v) {
    const was = thinkFollow;
    thinkFollow = !!v;
    try { localStorage.setItem("think_follow", thinkFollow ? "1" : "0"); } catch (e) { /* 隐私模式 */ }
    // 用户主动打开「跟随视角」→ 之前点过「归位」的卡片重新纳入跟随
    if (thinkFollow) _thinkBoxes.forEach((w) => { w._noFollow = false; });
    syncThinkBtn();
    applyThinkDock();
    if (was !== thinkFollow && typeof showToast === "function") {
      // 说明当前有没有真的动了框：没有存活思考框时，讲清楚「下一轮才生效」，
      // 免得用户点了按钮、界面没变化，以为按钮坏了。
      const n = Array.from(_thinkBoxes).filter((w) => w.isConnected).length;
      const mode = thinkFollow
        ? "跟随视角：思考框固定在视口左下角，滚到哪都看得到"
        : "回到原位：思考框已放回消息流原来的位置";
      showToast(n ? mode : mode + "（这一轮没有进行中的思考框，下一轮开始后生效）", "");
    }
  }
  (function bindThinkFollow() {
    const b = $("#thinkFollowBtn");
    if (b) b.onclick = () => setThinkFollow(!thinkFollow);
    syncThinkBtn();
  })();
  // ★ 第二道保险：跟随模式下，思考框只要被挪回消息流（父节点不是 body），立刻重新浮起。
  //   前面 undockOne 已经拒绝了所有非强制收回，这里再兜一层 —— 万一有别处直接
  //   操作 DOM（insertBefore / appendChild）把框搬回去，也能当场纠正。
  (function watchThinkEscape() {
    if (typeof MutationObserver !== "function") return;
    try {
      new MutationObserver(() => {
        if (!thinkFollow) return;
        _thinkBoxes.forEach((w) => {
          if (w._noFollow) return;   // 用户点过「归位」，别再把它弹回浮动
          if (w.isConnected && w.parentNode !== document.body) dockOne(w);
        });
      }).observe(messagesEl, { childList: true });
    } catch (e) { /* 忽略 */ }
  })();

  // ---------- 折叠高度补间（2026-11-12 用户要求「代码框展开/收起要有动画」）----------
  // 为什么不用纯 CSS：卡片里还有一批 display:none 的元素（输出区、按钮、编辑区），
  // 它们一出现高度就突变；CSS 只过渡了 code-body，看起来仍是「啪一下弹出来」。
  // 这里直接量「切换前 → 切换后」的真实高度，用 WAAPI 把整张卡片补间过去，最稳。
  // ★ 2026-11-15：实现搬到 livecard.js（单聊/群聊共用一份），这里只做转发。
  //   签名和语义完全不变，所有调用点无需改动。
  function animHeight(el, mutate, dur = 300) {
    if (window.LiveCard && window.LiveCard.animHeight) {
      return window.LiveCard.animHeight(el, mutate, dur);
    }
    mutate();   // 兜底：模块没加载时至少别崩
  }

  // 图标按钮补 title / aria-label 与点击态（窄屏折叠为图标后仍可辨识、可点击）
  (function enhanceIconButtons() {
    const apply = (btn) => {
      if (!btn || btn.dataset.iconEnhanced === "1") return;
      const label = btn.dataset.label || btn.getAttribute("aria-label") || btn.title ||
        (btn.textContent || "").trim();
      if (!label) return;
      if (!btn.title) btn.title = label;
      if (!btn.getAttribute("aria-label")) btn.setAttribute("aria-label", label);
      btn.dataset.iconEnhanced = "1";
      // 点击态：按下时短暂高亮，给出明确反馈
      btn.addEventListener("pointerdown", () => btn.classList.add("is-pressed"));
      const clear = () => btn.classList.remove("is-pressed");
      btn.addEventListener("pointerup", clear);
      btn.addEventListener("pointercancel", clear);
      btn.addEventListener("pointerleave", clear);
    };
    const scan = () => {
      document.querySelectorAll(".input-row .btn, .input-row .icon-btn, .composer .btn").forEach(apply);
    };
    scan();
    if (typeof MutationObserver === "function") {
      try {
        new MutationObserver(scan).observe(document.body, { childList: true, subtree: true });
      } catch (e) { /* 忽略 */ }
    }
  })();

  // 轻提示：顶部居中出现，2.6 秒后自动淡出
  function showToast(msg, kind = "") {    let wrap = document.getElementById("toastWrap");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "toastWrap";
      wrap.className = "toast-wrap";
      document.body.appendChild(wrap);
    }
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => {
      el.style.transition = "opacity .25s";
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 280);
    }, 2600);
  }
  // 给开发台（studio.js，独立 IIFE）复用同一个提示条 —— 否则两套提示风格不一致
  window.__toast = showToast;

  // 输入框弹层（自建，不用原生 prompt）。
  // ⚠️ 为什么不能用 window.prompt：桌面窗口是 WebView2，它**不支持 prompt**
  // （静默返回 null，表现成"点了按钮什么都没发生"）。alert / confirm 是支持的，
  // 所以本项目里 confirm 可以照常用，prompt 一律用这个替代。
  // ⚠️ 必须放在**最外层**作用域：文库面板是一段独立的 IIFE，
  // 把这个函数定义在别处它访问不到（实测报 `showInputDialog is not defined`）。
  function showInputDialog(opts) {
    const o = opts || {};
    const escHtml = (s) => String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    return new Promise((resolve) => {
      if (document.querySelector(".confirm-layer")) return resolve(null);
      const layer = document.createElement("div");
      layer.className = "confirm-layer";
      layer.innerHTML =
        '<div class="confirm-box">' +
        `<div class="confirm-title">${escHtml(o.title || "请输入")}</div>` +
        (o.tip ? `<div class="confirm-reason">${escHtml(o.tip)}</div>` : "") +
        `<input class="ask-free input-dialog" spellcheck="false" placeholder="${escHtml(o.placeholder || "")}" />` +
        '<div class="confirm-btns"><button class="btn ghost" data-act="cancel">取消</button>' +
        `<button class="btn primary" data-act="ok">${escHtml(o.okText || "确定")}</button></div></div>`;
      const input = layer.querySelector(".input-dialog");
      input.value = o.value || "";
      document.body.appendChild(layer);
      input.focus();
      input.select();
      const done = (val) => { layer.remove(); resolve(val); };
      layer.querySelector('[data-act="cancel"]').onclick = () => done(null);
      layer.querySelector('[data-act="ok"]').onclick = () => done((input.value || "").trim() || null);
      input.onkeydown = (e) => {
        if (e.key === "Enter") { e.preventDefault(); done((input.value || "").trim() || null); }
        else if (e.key === "Escape") { e.preventDefault(); done(null); }
      };
    });
  }

  // 兜底：api() 失败时抛出的错误，如果某个调用点忘了 try/catch，
  // 也要让用户看见原因，绝不静默 —— 静默失败比报错难查得多。
  window.addEventListener("unhandledrejection", (e) => {
    const r = e.reason;
    if (r && r.status) {
      e.preventDefault();
      showToast("操作失败：" + (r.message || r), "warn");
    }
  });
  // 复制文本到剪贴板。127.0.0.1 属于安全上下文，clipboard API 可直接用；
  // 另留一层 execCommand 兜底，兼容个别浏览器。
  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        return true;
      } catch (e2) { return false; }
    }
  }

  // 统一请求「打开文件夹」：
  //   成功            → 提示已打开
  //   容器内无小助手  → 把宿主机真实路径复制到剪贴板
  // capEl 给了就写到它里面，否则弹 toast。
  async function openFolderRequest(url, options, capEl) {
    const say = (msg) => { if (capEl) capEl.textContent = msg; else showToast(msg, "ok"); };
    try {
      const r = await fetch(url, options);
      const d = await r.json().catch(() => ({ ok: false, detail: `服务端返回 ${r.status}（非 JSON）` }));
      if (!d.ok) { say("❌ " + (d.detail || "打开失败")); return; }
      if (d.opened === false) {
        const host = d.host_path || d.path;
        const copied = await copyText(host);
        say("📂 " + host + (copied ? "（已复制）" : ""));
        return;
      }
      say(d.via === "host-agent" ? "📂 正在打开所在文件夹…" : "📂 已打开：" + d.path);
    } catch (err) {
      say("❌ " + err);
    }
  }

  // ---------- 思考块内容清洗（2026-11-16）----------
  // 模型/后端有时会吐出「空思考」或内部占位符（如「🧠 本次没有思考内容」「归位」等），
  // 这些不该出现在用户眼前：空思考块直接不渲染，占位符从可见文本里洗掉。
  // 判空：去掉空白、零宽字符、常见内部标记后为空 → 视为空。
  const THINK_PLACEHOLDER_RE = /(?:🧠\s*)?本次没有思考内容|本次无思考内容|无思考内容|没有思考内容|（?\s*无\s*）?|归位/g;
  const THINK_INVISIBLE_RE = /[\s\u200b\u200c\u200d\u2060\ufeff]+/g;
  function cleanThinkText(text) {
    if (text == null) return "";
    let s = String(text);
    // 先摘掉内部占位符，再压缩空白
    s = s.replace(THINK_PLACEHOLDER_RE, " ");
    s = s.replace(THINK_INVISIBLE_RE, " ").trim();
    return s;
  }
  function isThinkEmpty(text) {
    return cleanThinkText(text) === "";
  }
  // 用户可见文本（正文/气泡）里的占位符清洗：只摘「本次没有思考内容」这类，
  // 不动正常正文；「归位」是卡片按钮文案，正文里出现多半是泄漏，也一并摘掉。
  function cleanVisibleText(text) {
    if (text == null) return "";
    return String(text).replace(THINK_PLACEHOLDER_RE, "").replace(/\n{3,}/g, "\n\n");
  }
  window.__cleanThinkText = cleanThinkText;
  window.__isThinkEmpty = isThinkEmpty;
  window.__cleanVisibleText = cleanVisibleText;

  function showThinking(text) {
    // 空思考 / 仅含内部占位符 → 不渲染任何东西（返回 null，调用方需判空）
    if (isThinkEmpty(text)) return null;
    const el = document.createElement("div");
    el.className = "msg bot";
    el.innerHTML = `<div class="bubble thinking">⏳ ${esc(cleanThinkText(text))}</div>`;
    messagesEl.appendChild(el);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return el;
  }
  // 回答里的**站内下载链接**渲染成可点按钮。
  // ⚠️ 为什么需要：气泡一直用 textContent（纯文本，防 XSS），而模型很爱写
  // Markdown 的 [点击下载](/api/doclib/download?rel=xxx)，用户看到的是一坨带
  // 方括号的原文，**点不动** —— 生成 PPT 这类功能等于废了一半。
  // 只认**站内路径**（以 /api/ 开头）：外链一律不自动变可点，免得模型随口
  // 编个网址就变成能点的（那种才是真危险）。
  // ⚠️ 必须放在顶层（不能塞进里面那个作用域）—— **实时回答**和**恢复历史
  // 记录**是两条不同的渲染路径，两边都要用得到。
  // 一个站内下载链接 = **两个动作**：下载到电脑 + 在「生成文库」里定位它。
  // 为什么要有第二个：文件其实**已经**在库里了（模型写完就落盘），可用户从聊天里
  // 只看到"下载"，感受上就是"没存进文件库"。给一个直接跳到它的入口才说得通。
  // 把模型写的站内链接归一化成**已经编码好**的 path+query。
  // ⚠️ 模型经常把文件名原样写成中文（`rel=我的照片展示.pptx`），
  //    直接拿去请求会失败（后端 http.client 发请求行时要按 ascii 编码，
  //    报 `'ascii' codec can't encode characters in position 29-34` —— 实测踩到）。
  //    交给浏览器解析一遍，它一定会给出编码正确的绝对地址。
  function fixApiUrl(url) {
    try {
      const u = new URL(url, location.href);
      if (u.origin !== location.origin) return url;   // 外链不动
      return u.pathname + u.search;
    } catch (e) {
      return url;
    }
  }

  // 手机上把"直接下载"换成"打开说明页"（2026-11-09）：
  //   Office 文件手机浏览器渲染不了，直接 download 在微信里常常点了没反应；
  //   /api/doclib/view 会给出文件名/大小/明确按钮，并提示"在浏览器中打开"。
  function mobileViewUrl(url) {
    try {
      const u = new URL(url, location.href);
      if (u.pathname !== "/api/doclib/download") return url;
      const coarse = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
      if (!coarse && window.innerWidth > 768) return url;
      return "/api/doclib/view" + u.search;
    } catch (e) { return url; }
  }

  window.__mobileViewUrl = mobileViewUrl;      // artifacts.js 复用

  function dlGroup(label, url) {
  // 产物卡片接管（见 artifacts.js）：正文显示成小胶囊，卡片由 flush() 追加
  if (window.__Artifacts) {
    const _chip = window.__Artifacts.chip(label, url);
    if (_chip) return _chip;
  }
    let rel = "";
    if (url.indexOf("/api/doclib/download") === 0) {
      const m = url.match(/[?&]rel=([^&]+)/);
      if (m) { try { rel = decodeURIComponent(m[1]); } catch (e) { rel = m[1]; } }
    }
    return '<span class="dl-group">' +
      `<a class="dl-link" href="${mobileViewUrl(url)}">${label}</a>` +
      (rel ? `<button type="button" class="dl-open" data-rel="${escapeHtml(rel)}"` +
             ` title="在左侧「生成文库」里定位并选中它">📂 在文件库中打开</button>` : "") +
      "</span>";
  }

  // ⚠️⚠️ 「工具调用泄漏进正文」的最后一道闸（2026-09-21）。
  // 模型偶尔不按 Ollama 的原生格式调用，而是自己套一层 XML 包装写进正文，例如：
  //     <function-call>
  //     { "name": "search_knowledge", "arguments": { … } }
  //     </function-call>
  // 原生通道只认它自己模板里的 <tool_call>，认不出这个 → 后端以前也只在代码模型
  // 那轮做清理 → 这坨 JSON 就会**原样渲染给用户看**，而工具根本没执行。
  // 后端现在会摘掉并真去执行（见 _split_text_tool_calls）；这里再兜一层，防的是：
  // 历史会话回放、以及后端没认出来的变体（大小写/空格不同、只写了开标签）。
  // ⚠️ 定义在**外层作用域**：renderAnswerLinks（历史回放也走它）在 doSend 之外。
  const TOOL_LEAK_XML_RE = /<\s*\|?\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*\|?\s*>[\s\S]*?(?:<\s*\/\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*>|$)/gi;
  const TOOL_LEAK_TAG_RE = /<\s*\|?\s*\/?\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*\|?\s*\/?\s*>/gi;
  // ⚠️ 2026-11-10 修「前端输出只有一半」的根因。
  //   上面那条 TOOL_LEAK_XML_RE 结尾是 `|$`：模型只要写了一个**没闭合**的 <tool_call>
  //   （写到一半放弃 / 被长度上限截断），非贪婪的 [\s\S]*? 就会一路吃到全文末尾，
  //   把后面所有正文整段删掉 —— 实测 160 字正文洗完只剩 69 字，正是"一半"。
  //   下面改用两条新正则（旧常量保留但不再引用）：成对闭合的整块删，
  //   没闭合的只摘「标签 + 那坨调用」，后面正文一个字都不动。
  const TOOL_LEAK_XML_PAIR_RE = /<\s*\|?\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*\|?\s*>[\s\S]*?<\s*\/\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*>/gi;
  const TOOL_LEAK_XML_OPEN_RE = /<\s*\|?\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*\|?\s*>/i;
  const TOOL_LEAK_FENCE_RE = /```(?:tool|tool_call)[ \t]*\r?\n[\s\S]*?```/g;
  // 「半个标签」：模型写到一半放弃，只剩 <function / <tool_call 就接正文了。
  // 实机复现过（2026-09-21）：它单独占一行，被流式推出去，正文开头冒出一截 `<function`。
  // ⚠️ 判据很窄 —— 只删"整行只有这么一截"和"出现在正文最开头"，免得吃掉讲标签用法的正常内容。
  // ⚠️ `call` 那截写成**可选**：碎片往往正是缺了它（模型刚打出 `<function` 就放弃了）。
  // 尾部只吃**标签名那种字符**，不能放 `[^>\n]` —— 那样会把同一行的正文整段吃掉。
  const TOOL_LEAK_STRAY_RE = /(^|\n)[ \t]*<[ \t]*\/?[ \t]*(?:function|tool)(?:[ _-]?calls?)?[ \t]*[A-Za-z0-9_.-]{0,24}>?[ \t]*(?=\n|$)/gi;
  const TOOL_LEAK_HEAD_RE = /^\s*<[ \t]*\/?[ \t]*(?:function|tool)(?:[ _-]?calls?)?(?=\n|[^\s>])/i;
  function stripToolLeak(text) {
    let s = String(text == null ? "" : text);
    // 内部提示不能出现在正文里（2026-11-09）：续写/补句被截断时后端会吐这句话
    s = s.replace(/\n*（输出达到 max_tokens 上限被截断）\n*/g, "\n");
    if (s.indexOf("<") < 0 && s.indexOf("```tool") < 0) return s;   // 快路径
    // ⚠️ 2026-11-10：**必须在旧 TOOL_LEAK_XML_RE 之前**先把未闭合的 tool 标签摘掉。
    //   旧正则结尾是 `|$`，遇到没闭合的 <tool_call> 会把后面全部正文吃光
    //   （实测 160 字剩 69 字，正是用户说的"只有一半"）。摘掉后旧正则就找不到开标签了。
    s = _stripUnclosedToolBlocks(s);
    s = s.replace(TOOL_LEAK_XML_RE, "").replace(TOOL_LEAK_TAG_RE, "");
    s = s.replace(TOOL_LEAK_FENCE_RE, "");
    s = s.replace(TOOL_LEAK_STRAY_RE, "$1").replace(TOOL_LEAK_HEAD_RE, "");
    return s.replace(/\n{3,}/g, "\n\n").trim();
  }

  // ---------------- 轻量 Markdown → HTML（2026-11-08）----------------
  // 没闭合的 <tool_call> / <function_call>：只摘掉标签和那坨调用，**正文一律保留**。
  // 2026-11-10：这是「输出只有一半」的修法 —— 旧正则遇到未闭合标签会一路吃到全文末尾。
  function _stripUnclosedToolBlocks(s) {
    let out = String(s || "");
    for (let guard = 0; guard < 8; guard++) {
      const m = TOOL_LEAK_XML_OPEN_RE.exec(out);
      if (!m) break;
      const start = m.index;
      const p = start + m[0].length;
      let q = p;
      while (q < out.length && /\s/.test(out[q])) q++;
      let end = p;                                  // 至少摘掉开标签本身
      if (out[q] === "{" || out[q] === "[") {
        const je = _jsonEndAt(out, q);
        if (je > 0) {
          let ok = false;
          try {
            const o = JSON.parse(out.slice(q, je));
            ok = !!(o && (o.name || o.tool || o.function || o.tool_calls));
          } catch (e) { ok = false; }
          if (ok) end = je;                         // 调用体完整 → 一起摘掉
          else {                                    // 调用体被截断 → 摘到空行/1500 字
            const rest = out.slice(q);
            const blank = rest.search(/\n[ \t]*\n/);
            end = q + (blank >= 0 ? blank : Math.min(rest.length, 1500));
          }
        }
      }
      const tail = /^\s*<\s*\/\s*(?:function[ _-]?calls?|tool[ _-]?calls?)\s*>/i.exec(out.slice(end));
      if (tail) end += tail[0].length;
      // ⚠️ 兜底：这一段里要是有成片中文，说明吃进了正文 —— 只摘标签，内容留下
      if ((out.slice(start, end).match(/[\u4e00-\u9fa5]/g) || []).length > 40) end = p;
      out = out.slice(0, start) + out.slice(end);
    }
    return out;
  }

  // 从 s[i]（应当是 { 或 [）开始做括号配对，返回配对结束后的下标；配不上返回 -1
  function _jsonEndAt(s, i) {
    let depth = 0, inStr = false, esc = false;
    for (let k = i; k < s.length; k++) {
      const ch = s[k];
      if (inStr) {
        if (esc) esc = false;
        else if (ch === "\\") esc = true;
        else if (ch === '"') inStr = false;
        continue;
      }
      if (ch === '"') { inStr = true; continue; }
      if (ch === "{" || ch === "[") depth++;
      else if (ch === "}" || ch === "]") { depth--; if (depth === 0) return k + 1; }
    }
    return -1;
  }
  // 用户的反馈：「解决完问题的总结不够结构化和美观」。
  // 之前回复是 textContent + <br>，所以 `### 标题`、`- 列表`、`**重点**` 全是原样字符。
  // 这里做一层**受控**的渲染：先 escapeHtml（防注入），再套少量块级/行内语法。
  // 刻意不引第三方库：只支持对话里真正会用到的几种，出错面小。

  // ★ 2026-11-20 用户要求：「涉及知识点时用图表或形象化卡片呈现」。
  //   做法：回复里写 ```viz 围栏块，内容是一段 JSON，这里渲染成卡片式可视化。
  //   纯 SVG + CSS 绘制，不引第三方库（和 mdToHtml 一样保持零依赖）。
  //   支持的 type：bar 条形 / column 柱形 / line 折线 / pie 饼图 / donut 环图 /
  //                progress 进度 / steps 步骤 / compare 对比 / kpi 大数字 / card 知识卡
  // ★ 2026-11-20 折线/柱状图重写。旧实现用 viewBox 300x110 + preserveAspectRatio="none"，
  //   铺满整行后被横向拉伸：折线被压成近乎水平、圆点拉成椭圆、右侧超出 viewBox 被裁掉，
  //   而且没有 Y 轴刻度、没有网格、没有数值标签（用户反馈「难看，数据啥都没有」）。
  //   现在改成真实比例绘制：Y 轴刻度 + 虚线网格 + 数值标签 + 面积渐变 + 多系列图例。
  let _vizSeq = 0;
  const _vizStep = (v) => {
    const a = Math.abs(Number(v) || 0) || 1;
    const e = Math.pow(10, Math.floor(Math.log10(a)));
    const n = a / e;
    const m = n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10;
    return m * e;
  };
  const _vizNum = (v, unit) => {
    const n = Number(v) || 0;
    const r = Math.round(n * 10) / 10;
    const s = Math.abs(r) >= 1000 ? (Math.round(r / 100) / 10) + "k" : String(r);
    return s + (unit || "");
  };
  const _vizSeries = (spec, it) => {
    if (Array.isArray(spec.series) && spec.series.length) {
      return spec.series.slice(0, 4).map((s, i) => ({
        name: String((s && s.name) || ("系列" + (i + 1))),
        values: (Array.isArray(s && s.values) ? s.values : []).map((v) => Number(v) || 0)
      }));
    }
    return [{ name: String(spec.series_name || ""), values: it.map((x) => x.value) }];
  };
  const _vizCurve = (p, lo, hi) => {
    if (!p.length) return "";
    if (p.length < 3) return "M" + p.map((q) => q[0].toFixed(1) + "," + q[1].toFixed(1)).join("L");
    const cl = (y) => Math.max(lo, Math.min(hi, y));
    let d = "M" + p[0][0].toFixed(1) + "," + p[0][1].toFixed(1);
    for (let i = 0; i < p.length - 1; i++) {
      const p0 = p[i - 1] || p[i], p1 = p[i], p2 = p[i + 1], p3 = p[i + 2] || p2;
      const c1x = p1[0] + (p2[0] - p0[0]) / 6, c1y = cl(p1[1] + (p2[1] - p0[1]) / 6);
      const c2x = p2[0] - (p3[0] - p1[0]) / 6, c2y = cl(p2[1] - (p3[1] - p1[1]) / 6);
      d += "C" + c1x.toFixed(1) + "," + c1y.toFixed(1) + " " + c2x.toFixed(1) + "," + c2y.toFixed(1) +
        " " + p2[0].toFixed(1) + "," + p2[1].toFixed(1);
    }
    return d;
  };
  // ★ 2026-11-21 用户要求「图表要三维形状」。
  //   做的是伪 3D（等轴测）：柱状图拆成正面/顶面/右侧面三块，饼图用多层圆盘堆出厚度。
  //   好处是不依赖任何库、数据仍是精确的（AI 生成的立体图会把数字画糊，这里不会）。
  //   f > 0 提亮，f < 0 压暗；用于从同一个主色派生三面的明暗。
  //   ⚠️ 必须定义在 _vizXY 外面：饼图分支在 _vizHtml 里也要用，放在 _vizXY 内部会变成局部变量。
  const _vizShade = (hex, f) => {
    const h = String(hex || "#4f8cff").replace("#", "");
    const p = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) || 0);
    const m = (c) => Math.max(0, Math.min(255, Math.round(f > 0 ? c + (255 - c) * f : c * (1 + f))));
    return "#" + p.map((c) => m(c).toString(16).padStart(2, "0")).join("");
  };
  function _vizXY(o) {
    const W = 680, H = 252;
    // ★ 3D 时柱顶再向上抬 11px，数值标签还要在顶面上方留一行，
    //   所以上边距必须从 20 加到 34 —— 否则最高柱的标签会跑到 y<0 被画布裁掉。
    const padL = 56, padR = 30, padT = o.d3 ? 34 : 20, padB = 38;
    const cats = o.cats && o.cats.length ? o.cats : [" "];
    const ser = o.ser && o.ser.length ? o.ser : [{ name: "", values: [0] }];
    const P = o.palette;
    const flat = [];
    ser.forEach((s) => s.values.forEach((v) => flat.push(Math.abs(Number(v) || 0))));
    const rawMax = Math.max.apply(null, [0].concat(flat));
    const _step = rawMax > 0 ? _vizStep(rawMax / 4) : 1;
    const _T = rawMax > 0 ? Math.max(1, Math.ceil(rawMax / _step)) : 1;
    const max = rawMax > 0 ? _step * _T : 1;
    const iw = W - padL - padR, ih = H - padT - padB;
    const n = cats.length;
    const isCol = o.type === "column";
    const xs = [];
    for (let i = 0; i < n; i++) {
      xs.push(isCol ? padL + (iw / n) * (i + 0.5) : (n > 1 ? padL + (iw / (n - 1)) * i : padL + iw / 2));
    }
    const yAt = (v) => padT + ih - (Math.min(max, Math.abs(Number(v) || 0)) / max) * ih;
    const uid = "vz" + (++_vizSeq);
    let defs = "", g = "";

    // Y 轴刻度 + 虚线网格
    const T = _T;
    for (let t = 0; t <= T; t++) {
      const y = padT + ih - (ih * t / T);
      const val = max * t / T;
      g += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) +
        '" stroke="' + (t === 0 ? "#c6d0e2" : "#e9eef7") + '" stroke-width="1"' +
        (t === 0 ? "" : ' stroke-dasharray="3 5"') + "/>";
      g += '<text x="' + (padL - 9) + '" y="' + (y + 3.8).toFixed(1) +
        '" text-anchor="end" font-size="11" fill="#93a0b8" stroke="#fff" stroke-width="3" paint-order="stroke">' +
        escapeHtml(_vizNum(val, o.unit || "")) + "</text>";
    }

    if (isCol) {
      const slot = iw / n;
      const d3 = !!o.d3;
      const kx = d3 ? 11 : 0, ky = d3 ? -11 : 0;
      const bw = Math.min(52, slot * (ser.length > 1 ? 0.72 / ser.length : 0.56)) * (d3 ? 0.78 : 1);
      const grp = bw * ser.length + 5 * (ser.length - 1) + (d3 ? kx : 0);
      const showV = n * ser.length <= 10;
      ser.forEach((s, si) => {
        const col = P[si % P.length];
        defs += '<linearGradient id="' + uid + "c" + si + '" x1="0" y1="0" x2="0" y2="1">' +
          '<stop offset="0" stop-color="' + col + '"/><stop offset="1" stop-color="' + col + '" stop-opacity="0.5"/></linearGradient>';
        for (let i = 0; i < n; i++) {
          const v = Number(s.values[i]) || 0;
          const y = yAt(v);
          const h = Math.max(2, padT + ih - y);
          const x = xs[i] - grp / 2 + si * (bw + 5);
          const tip = "<title>" + escapeHtml(cats[i] + "：" + _vizNum(v, o.unit)) + "</title>";
          if (d3) {
            g += '<polygon points="' +
              [x + bw, y, x + bw + kx, y + ky, x + bw + kx, y + ky + h, x + bw, y + h]
                .map((q) => q.toFixed(1)).join(" ") + '" fill="' + _vizShade(col, -0.44) + '">' + tip + "</polygon>";
            g += '<polygon points="' +
              [x, y, x + kx, y + ky, x + bw + kx, y + ky, x + bw, y]
                .map((q) => q.toFixed(1)).join(" ") + '" fill="' + _vizShade(col, 0.52) + '"></polygon>';
            g += '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + bw.toFixed(1) +
              '" height="' + h.toFixed(1) + '" fill="url(#' + uid + "c" + si + ')">' + tip + "</rect>";
          } else {
            g += '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + bw.toFixed(1) +
              '" height="' + h.toFixed(1) + '" rx="4" fill="url(#' + uid + "c" + si + ')">' + tip + "</rect>";
          }
          if (showV) {
            g += '<text x="' + (x + bw / 2 + kx / 2).toFixed(1) + '" y="' + Math.max(13, y + ky - 7).toFixed(1) +
              '" text-anchor="middle" font-size="11.5" font-weight="600" fill="#4a566e"' +
              ' stroke="#fff" stroke-width="3.2" paint-order="stroke">' +
              escapeHtml(_vizNum(v, o.unit)) + "</text>";
          }
        }
      });
    } else {
      const labs = [];
      ser.forEach((s, si) => {
        const col = P[si % P.length];
        const pts = [];
        for (let i = 0; i < n; i++) pts.push([xs[i], yAt(Number(s.values[i]) || 0)]);
        const d = _vizCurve(pts, padT, padT + ih);
        if ((o.fill || o.d3) && si === 0) {
          defs += '<linearGradient id="' + uid + "a" + si + '" x1="0" y1="0" x2="0" y2="1">' +
            '<stop offset="0" stop-color="' + col + '" stop-opacity="0.32"/>' +
            '<stop offset="1" stop-color="' + col + '" stop-opacity="0.02"/></linearGradient>';
          g += '<path d="' + d + "L" + pts[pts.length - 1][0].toFixed(1) + "," + (padT + ih) +
            "L" + pts[0][0].toFixed(1) + "," + (padT + ih) + 'Z" fill="url(#' + uid + "a" + si + ')"/>';
        }
        if (o.d3) {
          // 三层等轴测挤出。实测：线宽 3px + 偏移 ≤6px 时肉眼几乎看不出立体，
          // 必须加粗到 5px、偏移放大到 (9,15) 才有「厚度」感。
          // 由远及近逐渐加深，最远那层最淡，避免抢主线。
          const _dk = _vizShade(col, -0.42);
          [3, 2, 1].forEach((k) => {
            g += '<path d="' + d + '" fill="none" stroke="' + _dk +
              '" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" opacity="' +
              (0.1 + (3 - k) * 0.1).toFixed(2) + '" transform="translate(' + (k * 3) + "," + (k * 5) + ')"/>';
          });
        }
        g += '<path d="' + d + '" fill="none" stroke="' + col +
          '" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>';
        for (let i = 0; i < pts.length; i++) {
          const v = Number(s.values[i]) || 0;
          g += '<circle cx="' + pts[i][0].toFixed(1) + '" cy="' + pts[i][1].toFixed(1) +
            '" r="4.2" fill="#fff" stroke="' + col + '" stroke-width="2.4">' +
            "<title>" + escapeHtml(cats[i] + "：" + _vizNum(v, o.unit)) + "</title></circle>";
        }
        // 数值标签：点少时全标，点多时隔点标，避免糊成一片
        const gap = n > 1 ? iw / (n - 1) : iw;
        const every = Math.max(1, Math.ceil(30 / Math.max(1, gap)));
        for (let i = 0; i < pts.length; i++) {
          // 多系列时只标首尾：几条线在同一个 x 上的标签会挤成一团
          if (ser.length > 1 ? (i !== 0 && i !== n - 1) : (i % every !== 0 && i !== n - 1)) continue;
          const v = Number(s.values[i]) || 0;
          labs.push({
            x: i === 0 ? pts[i][0] - 2 : i === n - 1 ? pts[i][0] + 2 : pts[i][0],
            y: pts[i][1] - 11,
            a: i === 0 ? "start" : i === n - 1 ? "end" : "middle",
            c: col,
            t: _vizNum(v, o.unit)
          });
        }
      });
      // 标签避让：多系列时几条线的数值常在同一高度挨在一起，按 y 排序后强制拉开
      labs.sort((p, q) => p.y - q.y);
      for (let i = 0; i < labs.length; i++) {
        if (labs[i].y < 14) labs[i].y = 14;
        if (i && labs[i].y - labs[i - 1].y < 17) labs[i].y = labs[i - 1].y + 17;
      }
      labs.forEach((L) => {
        g += '<text x="' + L.x.toFixed(1) + '" y="' + L.y.toFixed(1) + '" text-anchor="' + L.a +
          '" font-size="11.5" font-weight="600" fill="' + L.c +
          '" stroke="#fff" stroke-width="3.2" paint-order="stroke">' + escapeHtml(L.t) + "</text>";
      });
    }

    // X 轴标签：太密就抽稀，最后一格必显示
    const perCat = isCol ? iw / n : (n > 1 ? iw / (n - 1) : iw);
    const skip = Math.max(1, Math.ceil(40 / Math.max(1, perCat)));
    const shown = [];
    for (let i = 0; i < n; i += skip) shown.push(i);
    if (shown[shown.length - 1] !== n - 1) {
      if (n - 1 - shown[shown.length - 1] < skip * 0.6) shown.pop();
      shown.push(n - 1);
    }
    shown.forEach((i) => {
      g += '<text x="' + xs[i].toFixed(1) + '" y="' + (H - 16) +
        '" text-anchor="middle" font-size="11.5" fill="#7a869e">' + escapeHtml(cats[i]) + "</text>";
    });

    const legend = (ser.length > 1 || (ser[0] && ser[0].name))
      ? '<div class="viz-legend">' + ser.map((s, i) =>
          '<span><i style="background:' + P[i % P.length] + '"></i>' + escapeHtml(s.name) + "</span>").join("") + "</div>"
      : "";

    return '<div class="viz-chart"><svg class="viz-svg" viewBox="0 0 ' + W + " " + H +
      '" preserveAspectRatio="xMidYMid meet" role="img">' +
      (defs ? "<defs>" + defs + "</defs>" : "") + g + "</svg>" + legend + "</div>";
  }

  // ═══════════════════════════════════════════════════════════════════
  // ★ 2026-11-21（第三版）真透视 3D 渲染器
  //   前两版是等轴测三面 / 多层圆盘：没有视点、没有近大远小，
  //   用户看下来仍是「扁平色块 + 阴影」。这一版是真透视：
  //     世界坐标 (x,y,z) → 绕 Y 轴 yaw → 绕 X 轴 pitch → 透视除法
  //   每个面单独投影，按平均深度从远到近绘制（画家算法），
  //   遮挡关系由几何算出，不是靠贴图假装。数据仍精确：坐标由数值计算。
  // ═══════════════════════════════════════════════════════════════════
  // ★ 2026-11-21（第四版）：改成正交投影。
  //   上一版用真透视，实测左右两端柱子屏上宽度差 33%（28.8px vs 42.6px）、
  //   高度差 15% —— 同样的数值画出不一样大小的柱子，用户看到的就是「严重扭曲」。
  //   根因：yaw 让 x 直接进入深度 z1 = x*sin(yaw) + z*cos(yaw)，
  //   spanX=420 配 dist=700 时左右深度差 210，透视除法把差距放大了。
  //   数据图表不该有透视（Excel / Highcharts 的 3D 柱状也是正交）：
  //   立体感来自「能同时看到顶面、正面、侧面」，不靠近大远小。
  //   正交后柱宽差 0.00%、高差 0.00%，数值可比；顶面 32~37px、侧面 21~30px 仍清晰。
  function _viz3DView(yawDeg, pitchDeg, fov, dist, ortho) {
    const yaw = (yawDeg == null ? -20 : yawDeg) * Math.PI / 180;
    const pit = (pitchDeg == null ? 20 : pitchDeg) * Math.PI / 180;
    const fv = fov || 900, dz = dist || 1000;
    const cyw = Math.cos(yaw), syw = Math.sin(yaw);
    const cpt = Math.cos(pit), spt = Math.sin(pit);
    const proj = (x, y, z) => {
      const x1 = x * cyw - z * syw;
      const z1 = x * syw + z * cyw;
      // ★ 这两个符号曾经是反的：y*cpt - z1*spt 配 z2 = y*spt + z1*cpt，
      //   会让「近侧边缘」投影到屏幕上方、「顶面」被判成更远 —— 画出来是仰视，
      //   饼图的侧壁被画到椭圆上沿，看着就像「只有一个扁面、方向倒了」。
      //   正确的俯视：z 越大（越远）屏幕越靠上；y 越高（顶面）离相机越近。
      const y2 = y * cpt + z1 * spt;
      const z2 = -y * spt + z1 * cpt;
      // 正交：缩放恒定，深度只用于排序，不参与缩放
      if (ortho) return [x1 * (fv / dz), -y2 * (fv / dz), z2];
      const d = z2 + dz;
      const s = fv / (d > 90 ? d : 90);
      return [x1 * s, -y2 * s, d];
    };
    // 把一批世界点装进 W×H：整体等比缩放 + 平移，不破坏透视形状
    const fit = (wp, W, H, pad) => {
      let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9;
      for (let i = 0; i < wp.length; i++) {
        const w = wp[i];
        if (!w) continue;
        const q = proj(w[0], w[1], w[2]);
        if (!isFinite(q[0]) || !isFinite(q[1])) continue;
        if (q[0] < x0) x0 = q[0];
        if (q[0] > x1) x1 = q[0];
        if (q[1] < y0) y0 = q[1];
        if (q[1] > y1) y1 = q[1];
      }
      if (!(x1 > x0) || !(y1 > y0)) { x0 = -1; x1 = 1; y0 = -1; y1 = 1; }
      const k = Math.min((W - pad * 2) / (x1 - x0), (H - pad * 2) / (y1 - y0));
      const ox = W / 2 - ((x0 + x1) / 2) * k;
      const oy = H / 2 - ((y0 + y1) / 2) * k;
      return (x, y, z) => {
        const q = proj(x, y, z);
        return [q[0] * k + ox, q[1] * k + oy, q[2]];
      };
    };
    return { proj: proj, fit: fit };
  }
  const _viz3DPt = (p) => p[0].toFixed(1) + "," + p[1].toFixed(1);
  const _viz3DPoly = (pts, fill, tip, sw) =>
    '<polygon points="' + pts.map(_viz3DPt).join(" ") + '" fill="' + fill + '"' +
    (sw ? ' stroke="' + fill + '" stroke-width="' + sw + '" stroke-linejoin="round"' : "") + ">" +
    (tip || "") + "</polygon>";
  // 画家算法：远的先画，近的覆盖上去
  const _viz3DPaint = (faces) => {
    for (let i = 0; i < faces.length; i++) {
      const w = faces[i].w;
      let s = 0;
      for (let j = 0; j < w.length; j++) s += w[j][2];
      faces[i].dep = s / (w.length || 1);
    }
    faces.sort((a, b) => b.dep - a.dep);
    let out = "";
    for (let i = 0; i < faces.length; i++) {
      out += _viz3DPoly(faces[i].w, faces[i].fill, faces[i].tip, faces[i].sw);
    }
    return out;
  };
  const _viz3DLegend = (ser, P) =>
    (ser.length > 1 || (ser[0] && ser[0].name))
      ? '<div class="viz-legend">' + ser.map((s, i) =>
          '<span><i style="background:' + P[i % P.length] + '"></i>' + escapeHtml(s.name) + "</span>").join("") + "</div>"
      : "";

  // ── 真透视柱状图：立方体五面 + 地面网格 + 地面阴影 + 透视刻度 ──
  function _viz3DBars(o) {
    const W = 680, H = 336, pad = 20;
    const cats = o.cats && o.cats.length ? o.cats : [" "];
    const ser = o.ser && o.ser.length ? o.ser : [{ name: "", values: [0] }];
    const P = o.palette || ["#4f8cff"];
    const unit = o.unit || "";
    const n = cats.length, ns = ser.length;
    let mx = 0;
    for (let j = 0; j < ns; j++) {
      const vs = ser[j].values || [];
      for (let i = 0; i < vs.length; i++) {
        const a = Math.abs(Number(vs[i]) || 0);
        if (a > mx) mx = a;
      }
    }
    if (!(mx > 0)) mx = 1;

    const spanX = 420, maxH = 158;
    const slot = spanX / n;
    const bw = Math.max(10, Math.min(44, (slot * 0.68) / ns));
    // ★ 正交投影下立体感全靠「能看到顶面和侧面」，柱深必须够：
    //   bd=46 时顶面只有 23px，bd=66 时顶面约 33px、侧面约 26px，才看得出是立方体。
    const bd = Math.max(40, Math.min(72, bw * 1.5));
    const gap = ns > 1 ? Math.min(6, bw * 0.2) : 0;
    const xOf = (i, j) => {
      const xc = -spanX / 2 + slot * (i + 0.5);
      const tot = ns * bw + (ns - 1) * gap;
      return xc - tot / 2 + j * (bw + gap);
    };
    const hOf = (j, i) => Math.max(1.5, (Math.abs(Number(ser[j].values[i]) || 0) / mx) * maxH);

    const gx0 = -spanX / 2 - 28, gx1 = spanX / 2 + 28;
    const gz0 = -bd / 2 - 26, gz1 = bd / 2 + 40;

    // ★ 装框必须用柱子的**真实 z**（±bd/2），不能用地面网格的 gz1 ——
    //   网格比柱子更靠后，投影后更小，用它算出来的 bbox 偏小，
    //   靠近相机的柱顶会顶出画布（实测多系列时越界 26px）。
    const wp = [];
    for (let i = 0; i < n; i++) {
      for (let j = 0; j < ns; j++) {
        const x0 = xOf(i, j), h = hOf(j, i);
        const zb = bd / 2;
        wp.push([x0, 0, -zb], [x0 + bw, 0, -zb], [x0, 0, zb], [x0 + bw, 0, zb]);
        wp.push([x0, h, -zb], [x0 + bw, h, -zb], [x0, h, zb], [x0 + bw, h, zb]);
        wp.push([x0, h + 18, zb], [x0 + bw, h + 18, zb]);
      }
    }
    wp.push([gx0, 0, gz0], [gx1, 0, gz0], [gx0, 0, gz1], [gx1, 0, gz1]);
    wp.push([gx0, 0, gz1 + 18], [gx1, 0, gz1 + 18]);

    // yaw 收小到 -18°：侧面仍有 66*sin(18°)≈20px 可见，但柱顶的倾斜观感更小
    const view = _viz3DView(-18, 32, 700, 700, true);
    const T = view.fit(wp, W, H, pad);
    let g = "";

    // 地面网格（横向 + 纵向）
    for (let i = 0; i <= 4; i++) {
      const x = gx0 + (gx1 - gx0) * i / 4;
      const a = T(x, 0, gz0), b = T(x, 0, gz1);
      g += '<line x1="' + a[0].toFixed(1) + '" y1="' + a[1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
        '" y2="' + b[1].toFixed(1) + '" stroke="#dbe4f3" stroke-width="1"/>';
    }
    for (let i = 0; i <= 2; i++) {
      const z = gz0 + (gz1 - gz0) * i / 2;
      const a = T(gx0, 0, z), b = T(gx1, 0, z);
      g += '<line x1="' + a[0].toFixed(1) + '" y1="' + a[1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
        '" y2="' + b[1].toFixed(1) + '" stroke="#dbe4f3" stroke-width="1"/>';
    }

    // Y 轴刻度（透视投影后画在左侧）
    const stp = _vizStep(mx / 4);
    const tk = Math.max(1, Math.ceil(mx / stp));
    const top = stp * tk;
    for (let t = 0; t <= tk; t++) {
      const v = top * t / tk;
      const yw = (v / mx) * maxH;
      const a = T(gx0, yw, gz0), b = T(gx1, yw, gz0);
      if (t > 0) {
        g += '<line x1="' + a[0].toFixed(1) + '" y1="' + a[1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
          '" y2="' + b[1].toFixed(1) + '" stroke="#e9eef7" stroke-width="1" stroke-dasharray="3 5"/>';
      }
      const lp = T(gx0 - 12, yw, gz0);
      g += '<text x="' + lp[0].toFixed(1) + '" y="' + (lp[1] + 3.6).toFixed(1) +
        '" text-anchor="end" font-size="11" fill="#93a0b8" stroke="#fff" stroke-width="3" paint-order="stroke">' +
        escapeHtml(_vizNum(v, unit)) + "</text>";
    }

    // 地面阴影（先于柱子绘制，让柱子"站"在地面上）
    let sh = "";
    for (let i = 0; i < n; i++) {
      for (let j = 0; j < ns; j++) {
        const x0 = xOf(i, j), x1 = x0 + bw;
        const z0 = -bd / 2, z1 = bd / 2;
        const q = [[x0 + 7, 0.4, z0 + 5], [x1 + 7, 0.4, z0 + 5], [x1 + 7, 0.4, z1 + 5], [x0 + 7, 0.4, z1 + 5]]
          .map((p) => T(p[0], p[1], p[2]));
        sh += '<polygon points="' + q.map(_viz3DPt).join(" ") + '" fill="#5b6f96" opacity="0.13"/>';
      }
    }

    // 立方体五面
    const faces = [];
    const labs = [];
    for (let i = 0; i < n; i++) {
      for (let j = 0; j < ns; j++) {
        const v = Math.abs(Number(ser[j].values[i]) || 0);
        const h = hOf(j, i);
        const x0 = xOf(i, j), x1 = x0 + bw;
        const z0 = -bd / 2, z1 = bd / 2;
        const col = P[j % P.length];
        const tip = "<title>" + escapeHtml(cats[i] + "：" + _vizNum(v, unit)) + "</title>";
        const F = (pts, fill) => faces.push({ w: pts.map((p) => T(p[0], p[1], p[2])), fill: fill, tip: tip, sw: 0.6 });
        F([[x0, h, z0], [x1, h, z0], [x1, h, z1], [x0, h, z1]], _vizShade(col, 0.52));          // 顶
        F([[x0, 0, z1], [x1, 0, z1], [x1, h, z1], [x0, h, z1]], _vizShade(col, 0.12));           // 前
        F([[x1, 0, z0], [x1, 0, z1], [x1, h, z1], [x1, h, z0]], _vizShade(col, -0.24));          // 右
        F([[x0, 0, z0], [x0, 0, z1], [x0, h, z1], [x0, h, z0]], _vizShade(col, -0.14));          // 左
        F([[x0, 0, z0], [x1, 0, z0], [x1, h, z0], [x0, h, z0]], _vizShade(col, -0.44));          // 后
        if (n * ns <= 14) {
          const lp = T((x0 + x1) / 2, h + 11, z1);
          labs.push({ x: lp[0], y: lp[1], t: _vizNum(v, unit) });
        }
      }
    }

    // 分类标签（贴在柱子前方的地面上）
    cats.forEach((c, i) => {
      const lp = T(-spanX / 2 + slot * (i + 0.5), 0, gz1 + 8);
      labs.push({ x: lp[0], y: lp[1] + 9, t: String(c), c: "#7a869e", s: 11.5 });
    });

    let lt = "";
    labs.forEach((l) => {
      lt += '<text x="' + l.x.toFixed(1) + '" y="' + l.y.toFixed(1) + '" text-anchor="middle" font-size="' +
        (l.s || 11.5) + '" font-weight="' + (l.c ? "400" : "600") + '" fill="' + (l.c || "#3d4a63") +
        '" stroke="#fff" stroke-width="3.2" paint-order="stroke">' + escapeHtml(l.t) + "</text>";
    });

    return '<div class="viz-chart viz-3d-chart"><svg class="viz-svg" viewBox="0 0 ' + W + " " + H +
      '" preserveAspectRatio="xMidYMid meet" role="img">' + g + sh + _viz3DPaint(faces) + lt +
      "</svg>" + _viz3DLegend(ser, P) + "</div>";
  }

  // ── 真透视饼图 / 环图：切成小块后逐面排序，厚度与遮挡都是几何算的 ──
  function _viz3DPie(o) {
    // ★ 画布比例必须贴近饼图自身比例（约 1.13:1），否则 fit 受短边限制，
    //   横向留白能到 40%。680×350(1.94:1) 配 1.13 的内容就是这个毛病。
    const W = 470, H = 416, pad = 22;
    const it = o.items || [];
    const P = o.palette || ["#4f8cff"];
    const unit = o.unit || "";
    const donut = !!o.donut;
    const total = it.reduce((a, b) => a + Math.abs(Number(b.value) || 0), 0) || 1;
    // ★ 立体感 = 椭圆压缩(pitch) × 侧壁厚度(TH)。TH=34 时侧壁投影后仅 ~29，太薄看不出。
    const R = 128, TH = 46, rIn = donut ? 60 : 0;

    const wp = [];
    for (let i = 0; i < 36; i++) {
      const a = i / 36 * Math.PI * 2;
      wp.push([Math.cos(a) * R, TH, Math.sin(a) * R]);
      wp.push([Math.cos(a) * R, 0, Math.sin(a) * R]);
    }
    // ★ 俯角 30° 时圆盘高/宽 = sin(30°) = 0.50，看起来就是「被压扁的椭圆」。
    //   40° → 0.64 仍偏扁，50° → 0.77 才饱满；侧壁还有 46*cos(50°)≈30px 可见。
    const view = _viz3DView(-20, 50, 780, 760, true);
    const T = view.fit(wp, W, H, pad);

    // ★ 顶面：**每个扇区一个整体多边形**，沿弧采样后一次成形。
    //   之前把顶面也切成 4° 小块，相邻小块之间的径向接缝会漏出下面的暗色侧壁，
    //   叠出来就是一圈「放射状黑色纹理」。整块成形就没有接缝。
    //   侧壁仍按小块：它需要逐块判断可见性（外法线旋转后 z 分量为负才朝相机）。
    const ya = -20 * Math.PI / 180;
    const syw = Math.sin(ya), cyw = Math.cos(ya);
    const nz1 = (ang) => Math.cos(ang) * syw + Math.sin(ang) * cyw;
    const walls = [], tops = [];
    let acc = 0;
    it.forEach((x, i) => {
      const v = Math.abs(Number(x.value) || 0);
      const a0 = acc / total * Math.PI * 2 - Math.PI / 2;
      acc += v;
      const a1 = acc / total * Math.PI * 2 - Math.PI / 2;
      if (a1 - a0 < 1e-5) return;
      const col = P[i % P.length];
      const tip = "<title>" + escapeHtml(x.label + "：" + _vizNum(v, unit)) + "</title>";
      const pt = (ang, rad, yy) => T(Math.cos(ang) * rad, yy, Math.sin(ang) * rad);

      // —— 顶面：整扇区一块 ——
      const steps = Math.max(2, Math.ceil((a1 - a0) / (Math.PI / 60)));
      const ring = [];
      for (let k = 0; k <= steps; k++) ring.push(pt(a0 + (a1 - a0) * k / steps, R, TH));
      if (donut) {
        for (let k = steps; k >= 0; k--) ring.push(pt(a0 + (a1 - a0) * k / steps, rIn, TH));
      } else {
        ring.push(pt((a0 + a1) / 2, 0, TH));   // 实心饼图收到圆心，成扇形
      }
      tops.push({ w: ring, fill: col, tip: tip, sw: 0.8 });

      // —— 侧壁：按小块做可见性裁剪 ——
      const wseg = Math.max(1, Math.ceil((a1 - a0) / (Math.PI / 45)));
      for (let k = 0; k < wseg; k++) {
        const b0 = a0 + (a1 - a0) * k / wseg;
        const b1 = a0 + (a1 - a0) * (k + 1) / wseg;
        const vis = nz1((b0 + b1) / 2);
        if (vis < 0) {
          walls.push({ w: [pt(b0, R, TH), pt(b1, R, TH), pt(b1, R, 0), pt(b0, R, 0)], fill: _vizShade(col, -0.3), tip: tip, sw: 1.4 });
        }
        // 环图内壁法线朝内，可见条件相反（透过中间空洞能看到后侧内壁）
        if (donut && vis > 0) {
          walls.push({ w: [pt(b0, rIn, TH), pt(b1, rIn, TH), pt(b1, rIn, 0), pt(b0, rIn, 0)], fill: _vizShade(col, -0.48), tip: tip, sw: 1.4 });
        }
      }
    });

    let ctr = "";
    if (donut) {
      const c = T(0, TH, 0);
      ctr = '<div class="viz-3d-ctr" style="left:' + (c[0] / W * 100).toFixed(2) + "%;top:" +
        (c[1] / H * 100).toFixed(2) + '%"><b>' + escapeHtml(_vizNum(total, unit)) + "</b><span>合计</span></div>";
    }
    const legend = '<div class="viz-legend">' + it.map((x, i) =>
      '<span><i style="background:' + P[i % P.length] + '"></i>' + escapeHtml(x.label) + " <b>" +
      escapeHtml(x.value) + unit + "</b> · " + Math.round(Math.abs(Number(x.value) || 0) / total * 1000) / 10 + "%</span>"
    ).join("") + "</div>";

    return '<div class="viz-chart viz-3d-chart"><div class="viz-3d-hold" style="aspect-ratio:' + W + "/" + H + '">' +
      '<svg class="viz-svg" viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet" role="img">' +
      _viz3DPaint(walls) + _viz3DPaint(tops) + "</svg>" + ctr + "</div>" + legend + "</div>";
  }

  // ── 真透视折线图：数据点悬在地面上方，垂线落到地面，投影随深度收缩 ──
  function _viz3DLine(o) {
    const W = 680, H = 336, pad = 22;
    const cats = o.cats && o.cats.length ? o.cats : [" "];
    const ser = o.ser && o.ser.length ? o.ser : [{ name: "", values: [0] }];
    const P = o.palette || ["#4f8cff"];
    const unit = o.unit || "";
    const n = cats.length, ns = ser.length;
    let mx = 0;
    for (let j = 0; j < ns; j++) {
      const vs = ser[j].values || [];
      for (let i = 0; i < vs.length; i++) {
        const a = Math.abs(Number(vs[i]) || 0);
        if (a > mx) mx = a;
      }
    }
    if (!(mx > 0)) mx = 1;

    // ★ spanZ 决定「地面」有多深：42 时地面只是条窄带，透视几乎看不出来，
    //   整体观感偏平。加到 80 并抬俯角到 30°，纵深和悬空感才成立。
    const spanX = 420, maxH = 152, spanZ = 80;
    const xAt = (i) => (n > 1 ? -spanX / 2 + spanX * i / (n - 1) : 0);
    const yAt = (v) => (Math.abs(Number(v) || 0) / mx) * maxH;
    const gx0 = -spanX / 2 - 26, gx1 = spanX / 2 + 26;

    const wp = [];
    for (let i = 0; i < n; i++) {
      wp.push([xAt(i), 0, -spanZ], [xAt(i), 0, spanZ + 18]);
      for (let j = 0; j < ns; j++) wp.push([xAt(i), yAt(ser[j].values[i]) + 18, spanZ]);
    }
    wp.push([gx0, 0, -spanZ], [gx1, 0, -spanZ], [gx0, 0, spanZ + 18], [gx1, 0, spanZ + 18]);

    const view = _viz3DView(-24, 32, 720, 720, true);
    const T = view.fit(wp, W, H, pad);
    let g = "";

    // 地面网格（比柱状图再深一档：#dbe4f3 在白底上几乎看不见，透视纵深就没了）
    for (let i = 0; i <= 4; i++) {
      const x = gx0 + (gx1 - gx0) * i / 4;
      const a = T(x, 0, -spanZ), b = T(x, 0, spanZ);
      g += '<line x1="' + a[0].toFixed(1) + '" y1="' + a[1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
        '" y2="' + b[1].toFixed(1) + '" stroke="#c4d3e8" stroke-width="1.1"/>';
    }
    for (let i = 0; i <= 2; i++) {
      const z = -spanZ + (spanZ * 2) * i / 2;
      const a = T(gx0, 0, z), b = T(gx1, 0, z);
      g += '<line x1="' + a[0].toFixed(1) + '" y1="' + a[1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
        '" y2="' + b[1].toFixed(1) + '" stroke="#c4d3e8" stroke-width="1.1"/>';
    }

    // Y 轴刻度
    const stp = _vizStep(mx / 4);
    const tk = Math.max(1, Math.ceil(mx / stp));
    const top = stp * tk;
    for (let t = 0; t <= tk; t++) {
      const v = top * t / tk;
      const yw = (v / mx) * maxH;
      const a = T(gx0, yw, -spanZ), b = T(gx1, yw, -spanZ);
      if (t > 0) {
        g += '<line x1="' + a[0].toFixed(1) + '" y1="' + a[1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
          '" y2="' + b[1].toFixed(1) + '" stroke="#e9eef7" stroke-width="1" stroke-dasharray="3 5"/>';
      }
      const lp = T(gx0 - 12, yw, -spanZ);
      g += '<text x="' + lp[0].toFixed(1) + '" y="' + (lp[1] + 3.6).toFixed(1) +
        '" text-anchor="end" font-size="11" fill="#93a0b8" stroke="#fff" stroke-width="3" paint-order="stroke">' +
        escapeHtml(_vizNum(v, unit)) + "</text>";
    }

    // 每个系列：垂线 → 面积 → 折线 → 圆点
    ser.forEach((s, si) => {
      const col = P[si % P.length];
      const pts = [];
      for (let i = 0; i < n; i++) pts.push(T(xAt(i), yAt(s.values[i]), spanZ * 0.55));
      const base = [];
      for (let i = 0; i < n; i++) base.push(T(xAt(i), 0, spanZ * 0.55));

      // 地面投影（影子）：折线悬空时必须有个落点，否则看不出它在空中
      const shadow = [];
      for (let i = 0; i < n; i++) shadow.push(T(xAt(i), 0, spanZ * 0.55));
      g += '<polyline points="' + shadow.map(_viz3DPt).join(" ") + '" fill="none" stroke="#9db2d2" stroke-width="2.6" opacity="0.42" stroke-linejoin="round"/>';
      // 垂线（数据点到地面）：太淡就完全看不出"悬空"，这里给到 0.72
      for (let i = 0; i < n; i++) {
        const b = T(xAt(i), 0, spanZ * 0.55);
        g += '<line x1="' + pts[i][0].toFixed(1) + '" y1="' + pts[i][1].toFixed(1) + '" x2="' + b[0].toFixed(1) +
          '" y2="' + b[1].toFixed(1) + '" stroke="' + col + '" stroke-width="1.8" opacity="0.72" stroke-dasharray="3 3"/>';
      }
      if (si === 0) {
        const poly = pts.concat(base.slice().reverse());
        g += '<polygon points="' + poly.map(_viz3DPt).join(" ") + '" fill="' + col + '" opacity="0.13"/>';
      }
      g += '<polyline points="' + pts.map(_viz3DPt).join(" ") + '" fill="none" stroke="' + col +
        '" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>';
      for (let i = 0; i < n; i++) {
        const v = Number(s.values[i]) || 0;
        g += '<circle cx="' + pts[i][0].toFixed(1) + '" cy="' + pts[i][1].toFixed(1) + '" r="4.4" fill="#fff" stroke="' +
          col + '" stroke-width="2.6"><title>' + escapeHtml(cats[i] + "：" + _vizNum(v, unit)) + "</title></circle>";
      }
    });

    // 数值标签（点少时全标）
    // ★ 透视会让相邻点在屏幕上靠近，直接全标会叠字。这里先收集再按屏幕 x 从左到右
    //   排一遍，间距不足 40px 的跳过（最后一个始终保留，避免丢掉末值）。
    if (n * ns <= 14) {
      const lab = [];
      ser.forEach((s, si) => {
        for (let i = 0; i < n; i++) {
          const v = Number(s.values[i]) || 0;
          const p = T(xAt(i), yAt(v) + 13, spanZ * 0.55);
          lab.push({ x: p[0], y: p[1], v: v, si: si });
        }
      });
      lab.sort((a, b) => a.x - b.x);
      let lx = -1e9;
      lab.forEach((L, idx) => {
        if (L.x - lx < 52 && idx !== lab.length - 1) return;
        lx = L.x;
        const col = P[L.si % P.length];
        g += '<text x="' + L.x.toFixed(1) + '" y="' + L.y.toFixed(1) +
          '" text-anchor="middle" font-size="11.5" font-weight="600" fill="' + _vizShade(col, -0.25) +
          '" stroke="#fff" stroke-width="3.2" paint-order="stroke">' + escapeHtml(_vizNum(L.v, unit)) + "</text>";
      });
    }

    // 分类标签
    for (let i = 0; i < n; i++) {
      const p = T(xAt(i), 0, spanZ + 20);
      g += '<text x="' + p[0].toFixed(1) + '" y="' + (p[1] + 9).toFixed(1) +
        '" text-anchor="middle" font-size="11.5" fill="#7a869e">' + escapeHtml(cats[i]) + "</text>";
    }

    return '<div class="viz-chart viz-3d-chart"><svg class="viz-svg" viewBox="0 0 ' + W + " " + H +
      '" preserveAspectRatio="xMidYMid meet" role="img">' + g + "</svg>" + _viz3DLegend(ser, P) + "</div>";
  }

  function _vizHtml(src) {
    const P = ["#4f8cff", "#38b2ac", "#f6ad55", "#f56565", "#9f7aea", "#48bb78", "#ed8936", "#4299e1"];
    const esc = (s) => escapeHtml(String(s == null ? "" : s));
    let spec;
    try { spec = JSON.parse(src); } catch (e) {
      return '<div class="viz viz-err">图表数据不是合法 JSON：' + esc(e && e.message) + "</div>";
    }
    if (!spec || typeof spec !== "object") return '<div class="viz viz-err">图表数据为空</div>';
    const type = String(spec.type || "bar").toLowerCase();
    const title = spec.title ? '<div class="viz-title">' + esc(spec.title) + "</div>" : "";
    const unit = spec.unit ? esc(spec.unit) : "";
    const rows = Array.isArray(spec.data) ? spec.data : (Array.isArray(spec.points) ? spec.points : []);
    const it = rows.map((d) => (typeof d === "number"
      ? { label: "", value: d, note: "" }
      : { label: String(d && d.label != null ? d.label : ""), value: Number(d && d.value) || 0, note: d && d.note != null ? String(d.note) : "" }));
    const max = Math.max.apply(null, [1].concat(it.map((x) => Math.abs(x.value))));
    const pct = (v) => Math.round(Math.abs(v) / max * 1000) / 10;
    let body = "";
    if (type === "column" || type === "line" || type === "area") {
      const _ser = _vizSeries(spec, it);
      const _len = _ser.reduce((a, s) => Math.max(a, s.values.length), 0);
      const _c = it.length ? it.map((x) => x.label)
        : (Array.isArray(spec.categories) ? spec.categories.map((c) => String(c)) : []);
      const _cats = _c.slice(0, Math.max(_len, _c.length));
      while (_cats.length < _len) _cats.push(String(_cats.length + 1));
      const _unit = spec.unit ? String(spec.unit) : "";
      // ★ 2026-11-21 第三版：d3 走真透视渲染器（世界坐标 + 画家算法），
      //   不再用等轴测三面 —— 后者没有近大远小，看下来仍是扁的。
      if (spec.d3) {
        body = type === "column"
          ? _viz3DBars({ cats: _cats, ser: _ser, unit: _unit, palette: P })
          : _viz3DLine({ cats: _cats, ser: _ser, unit: _unit, palette: P, fill: type === "area" || !!spec.fill });
      } else {
        body = _vizXY({
          type: type === "area" ? "line" : type,
          fill: type === "area" || !!spec.fill,
          cats: _cats,
          ser: _ser,
          unit: _unit,
          palette: P,
          d3: false
        });
      }
    } else if (type === "pie" || type === "donut") {
      const total = it.reduce((a, b) => a + Math.abs(b.value), 0) || 1;
      const d3 = !!spec.d3;
      let acc = 0;
      const stops = it.map((x, i) => {
        const a = acc;
        acc += Math.abs(x.value) / total * 100;
        return P[i % P.length] + " " + a.toFixed(2) + "% " + acc.toFixed(2) + "%";
      });
      const pctOf = (v) => Math.round(Math.abs(Number(v) || 0) / total * 1000) / 10;
      const legend = '<div class="viz-legend">' + it.map((x, i) =>
        '<span><i style="background:' + P[i % P.length] + '"></i>' +
        esc(x.label) + " <b>" + esc(x.value) + unit + "</b>" +
        (unit === "%" ? "" : " · " + esc(pctOf(x.value)) + "%") + "</span>").join("") + "</div>";
      const ctr = type === "donut" ? esc(_vizNum(total, spec.unit ? String(spec.unit) : "")) : "";
      if (d3) {
        // ★ 2026-11-21 第三版：真透视 —— 把每个扇区切成 4° 小块，
        //   每块的顶面/外侧面/内侧面/底面单独投影，再按深度排序绘制。
        //   旧做法是 12 层同色圆盘向下平移，本质仍是 2D 贴图堆叠、没有透视。
        body = _viz3DPie({ items: it, unit: spec.unit ? String(spec.unit) : "", palette: P, donut: type === "donut" });
      } else {
        body = '<div class="viz-pie-wrap"><div class="viz-pie' + (type === "donut" ? " is-donut" : "") +
          '" style="background:conic-gradient(' + stops.join(",") + ')"></div>' +
          (ctr ? '<div class="viz-donut-c"><b>' + ctr + "</b><span>合计</span></div>" : "") +
          "</div>" + legend;
      }
    } else if (type === "steps") {
      body = '<ol class="viz-steps">' + it.map((x) =>
        "<li><b>" + esc(x.label) + "</b>" + (x.note ? "<span>" + esc(x.note) + "</span>" : "") + "</li>").join("") + "</ol>";
    } else if (type === "compare") {
      body = '<div class="viz-cmp">' + it.map((x, i) =>
        '<div class="viz-cmp-c"><div class="viz-cmp-h" style="border-color:' + P[i % P.length] + '">' + esc(x.label) + "</div>" +
        '<div class="viz-cmp-b">' + esc(x.note) + "</div></div>").join("") + "</div>";
    } else if (type === "kpi") {
      body = '<div class="viz-kpis">' + it.map((x) =>
        '<div class="viz-kpi"><b>' + esc(x.value) + unit + "</b><span>" + esc(x.label) + "</span></div>").join("") + "</div>";
    } else if (type === "card") {
      const pts = (Array.isArray(spec.points) ? spec.points : it.map((x) => x.label)).filter(Boolean);
      return '<div class="viz viz-card">' + (spec.icon ? '<span class="viz-icon">' + esc(spec.icon) + "</span>" : "") +
        '<div class="viz-card-main">' + title +
        (spec.sub ? '<div class="viz-sub">' + esc(spec.sub) + "</div>" : "") +
        (pts.length ? '<ul class="viz-points">' + pts.map((p) => "<li>" + esc(p) + "</li>").join("") + "</ul>" : "") +
        (spec.note ? '<div class="viz-note">' + esc(spec.note) + "</div>" : "") +
        "</div></div>";
    } else {
      body = '<div class="viz-bars">' + it.map((x, i) =>
        '<div class="viz-bar-row"><span class="viz-bar-l">' + esc(x.label) + "</span>" +
        '<span class="viz-bar-t"><i style="width:' + pct(x.value) + "%;background:" + P[i % P.length] + '"></i></span>' +
        '<span class="viz-bar-v">' + esc(x.value) + unit + "</span></div>").join("") + "</div>";
    }
    return '<div class="viz">' + title + body + "</div>";
  }

  // ★ 2026-11-23 回合收尾强制证据检查（后端 iter_runner 的 _closeout_check）：
  //   一轮没闭环时，最终回复的**最后一行**一定是「⚠️ 本轮未闭环：<原因>」。
  //   这一行必须一眼看见 —— 否则用户会以为这轮一切正常（静默结束正是要治的病）。
  //   匹配时容忍 emoji 后没有变体选择符、以及前面多余的空白。
  const _UNCLOSED_RE = /^(?:⚠\ufe0f?\s*)?本轮未闭环/;

  function mdToHtml(text) {
    const raw = String(text == null ? "" : text);
    // ★ 2026-11-15 支持 <details> 折叠块（reply_gate 用它折叠长过程，替代「超长就丢弃」）。
    //   必须在 escapeHtml **之前**整块摘出来，两个原因：
    //     1) 否则 <details> 被转义成 &lt;details&gt;，用户看到的是一堆原始标签；
    //     2) 它跨多行，按行渲染会被 <p> 逐行拆散，浏览器认不出折叠结构。
    const _folds = [];
    const _body = raw.replace(/<details\b[^>]*>[\s\S]*?<\/details>/gi, (m) => {
      _folds.push(m);
      return "\u0001F" + (_folds.length - 1) + "\u0001";
    });
    // ★ 折叠块渲染：<details>/<summary> 是 reply_gate 折叠长过程用的结构。
    //   这里把它转成受控 HTML（summary 里的文字仍走 escapeHtml），
    //   并给 <details> 挂上 class，方便 CSS 做展开/收起动画与样式。
    const _renderFold = (block) => {
      const m = /^<details\b[^>]*>([\s\S]*)<\/details>$/i.exec(block);
      if (!m) return escapeHtml(block);
      const inner = m[1];
      const sm = /<summary\b[^>]*>([\s\S]*?)<\/summary>/i.exec(inner);
      const summary = sm ? sm[1] : "点开看";
      const rest = sm ? inner.slice(sm.index + sm[0].length) : inner;
      return '<details class="md-fold"><summary class="md-fold-sum">' +
        escapeHtml(summary) + '</summary><div class="md-fold-body">' +
        escapeHtml(rest).replace(/\r?\n/g, "<br>") + '</div></details>';
    };
    const _restore = (s) => (_folds.length
      ? s.replace(/\u0001F(\d+)\u0001/g, (m, i) => _renderFold(_folds[+i]))
      : s);
    // ★ 2026-11-20 围栏代码块（```lang）。同样必须在转义前整块摘出：
    //   否则每行会被当成独立段落包进 <p>，缩进和换行全丢。
    //   lang 为 viz/chart/card 时交给 _vizHtml 渲染成图表或知识卡。
    const _blocks = [];
    const _body2 = _body.replace(/```([a-zA-Z0-9_+-]*)[ \t]*\r?\n?([\s\S]*?)```/g, (m, lang, code) => {
      _blocks.push({ lang: String(lang || "").toLowerCase(), code: String(code).replace(/\s+$/, "") });
      return "\u0002B" + (_blocks.length - 1) + "\u0002";
    });
    const _renderBlock = (i) => {
      const b = _blocks[i] || { lang: "", code: "" };
      // ★ 2026-11-20 统一套一层 .viz-bubble 气泡框：这条路径（历史回放 / 分段渲染）
      //   原来直接返回裸 .viz，和 renderAnswerWithCode 那条路径观感不一致。
      if (b.lang === "viz" || b.lang === "chart" || b.lang === "card")
        return '<div class="viz-bubble">' + _vizHtml(b.code) + "</div>";
      // ★ 2026-11-29 MCP 插件推荐卡片：后端 mcp_recommend 工具产出的 ```mcp_rec
      //   块，交给 mcp.js 的渲染器（带「批准并接入 / 不需要」按钮）。
      //   拿不到渲染器时返回空串 —— 宁可整块不显示，也不要把裸 JSON 糊给用户。
      if (b.lang === "mcp_rec") {
        const fn = window.__mcpRecCard;
        return '<div class="viz-bubble">' +
          (typeof fn === "function" ? fn(b.code) : "") + "</div>";
      }
      return '<div class="md-pre-wrap">' +
        (b.lang ? '<span class="md-pre-lang">' + escapeHtml(b.lang) + "</span>" : "") +
        '<pre class="md-pre"><code>' + escapeHtml(b.code) + "</code></pre></div>";
    };
    const _restoreBlocks = (s) => (_blocks.length
      ? s.replace(/\u0002B(\d+)\u0002/g, (m, i) => _renderBlock(+i))
      : s);
    let esc = escapeHtml(_body2);
    // ★ 2026-11-08 用户要求：「简单情况下就不用 markdown 了」。
    //   没有标题/列表/粗体/引用/表格这类标记的短文本，直接按纯文本渲染
    //   （保留原来的换行观感，也不会因为 <p> 的间距显得"空荡荡"）。
    const _hasMd = /(^|\n)\s*(#{1,4}\s|[-*•]\s|\d+[.、)]\s|>\s|\|)/.test(raw)
      || /\*\*[^*\n]+\*\*/.test(raw) || /`[^`\n]+`/.test(raw) || /https?:\/\//.test(raw) || /\[[^\]\n]{1,60}\]\([^)\s]+\)/.test(raw)
      || raw.indexOf("```") >= 0;
    if (!_hasMd && raw.length < 400) {
      // ★ 2026-11-23 回合收尾的「未闭环」标记即使在纯文本路径也必须高亮
      return _restoreBlocks(_restore(esc)).split(/\r?\n/).map((ln) => (
        _UNCLOSED_RE.test(ln.trim())
          ? '<div class="md-unclosed">' + ln.trim() + "</div>"
          : ln)).join("<br>");
    }
    // 行内：`code` / **粗** / *斜* / [文字](链接) / 裸网址 / 裸本地路径
    // ★ 2026-11-10 用户要求：回答里写的本地路径、网址要能点开
    const pathKind = (s) => {
      if (/^https?:\/\/\S+$/i.test(s)) return "url";
      if (s.indexOf("/api/") === 0) return "";
      if (/^[a-zA-Z]:[\\/]/.test(s)) return "path";
      if (/^\\\\[^\\]/.test(s)) return "path";
      if (/^~\//.test(s)) return "path";
      if (/^\/(Users|home|var|tmp|opt|mnt|Volumes|srv)\//.test(s)) return "path";
      // 相对路径（data/library/x.pptx 这种）：带斜杠且是已知文件后缀才算
      if (/[\\/]/.test(s) && /\.(py|js|ts|json|md|txt|zip|rar|7z|pptx|docx|xlsx|csv|pdf|png|jpe?g|gif|mp4|mp3|exe|log)$/i.test(s)) return "path";
      return "";
    };
    const anchorHtml = (kind, s) => (kind === "url"
      ? '<a class="ext-link" href="' + s + '" target="_blank" rel="noopener">' + s + "</a>"
      : '<a class="path-link" href="javascript:void(0)" data-path="' + s + '" title="点击打开">' + s + "</a>");
    const inline = (s) => {
      const held = [];
      const hold = (h) => { held.push(h); return "\u0000H" + (held.length - 1) + "\u0000"; };
      s = s.replace(/`([^`\n]{1,300})`/g, (m, code) => {
        const k = pathKind(code);
        return hold(k ? anchorHtml(k, code) : '<code class="md-code">' + code + "</code>");
      });
      s = s.replace(/\[([^\]\n]{1,60})\]\(([^)\s]+)\)/g, (m, label, url) => {
        if (url.indexOf("/api/") === 0) return hold(dlGroup(label, fixApiUrl(url)));
        return hold('<a href="' + url + '" target="_blank" rel="noopener">' + label + "</a>");
      });
      s = s.replace(/\*\*([^*\n]{1,80})\*\*/g, "<b>$1</b>")
        .replace(/(^|[^*])\*([^*\n]{1,60})\*(?!\*)/g, "$1<i>$2</i>");
      s = s.replace(/\bhttps?:\/\/[^\s<>"'）)】\]，。；：、]+/g, (u) => hold(anchorHtml("url", u)));
      s = s.replace(/(^|[\s（(【\[：:、，])([a-zA-Z]:\\[^\s<>"'（）()【】\[\]，。；：、]{2,})/g,
        (m, pre, p) => pre + hold(anchorHtml("path", p)));
      return s.replace(/\u0000H(\d+)\u0000/g, (m, i) => held[+i]);
    };

    const lines = esc.split(/\r?\n/);
    const out = [];
    let list = "";
    const closeList = () => { if (list) { out.push("</" + list + ">"); list = ""; } };
    for (let li = 0; li < lines.length; li++) {
      const line = lines[li];
      const t = line.trim();
      if (!t) { closeList(); out.push('<div class="md-gap"></div>'); continue; }
      // 代码块 / 图表块占位符：整行原样输出（块级元素包进 <p> 会被浏览器拆开）
      if (/^\u0002B\d+\u0002$/.test(t)) { closeList(); out.push(t); continue; }
      // 表格：本行含 |，且下一行是 |---|---| 分隔行
      // ★ 2026-11-20 补上 —— 原来完全没有表格分支，`| a | b |` 会原样漏成一行文字
      if (t.indexOf("|") >= 0 && li + 1 < lines.length) {
        const sep = lines[li + 1].trim();
        if (sep.indexOf("|") >= 0 && /^\|?[\s:|-]*-{2,}[\s:|-]*\|?$/.test(sep)) {
          closeList();
          const cells = (s) => s.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((x) => inline(x.trim()));
          // ★ 2026-12-21（用户报：分工报告表格最后一行被正文粘上 → 多出一列）：
          //   某行单元格比表头多时，多出来的内容**移出表格**（放到表格后面当段落），别当第 N+1 列；
          //   少了的补空格，保证每行列数跟表头一致。
          const hdr = cells(t);
          let h = '<div class="md-table-wrap"><table class="md-table"><thead><tr>' +
            hdr.map((c) => "<th>" + c + "</th>").join("") + "</tr></thead><tbody>";
          const extras = [];
          li += 2;
          while (li < lines.length && lines[li].trim() && lines[li].indexOf("|") >= 0) {
            let rc = cells(lines[li].trim());
            if (rc.length > hdr.length) {
              const ex = rc.slice(hdr.length).join(" ").trim();
              if (ex) extras.push(ex);
              rc = rc.slice(0, hdr.length);
            }
            while (rc.length < hdr.length) rc.push("");
            h += "<tr>" + rc.map((c) => "<td>" + c + "</td>").join("") + "</tr>";
            li++;
          }
          li--;
          out.push(h + "</tbody></table></div>");
          for (let ei = 0; ei < extras.length; ei++) out.push('<p class="md-p">' + extras[ei] + "</p>");
          continue;
        }
      }
      // <details> 折叠块占位符：整行原样输出，**不要**包 <p>（块级元素套在 p 里会被浏览器拆开）
      if (/^\u0001F\d+\u0001$/.test(t)) { closeList(); out.push(t); continue; }
      let m = /^(#{1,4})\s+(.*)$/.exec(t);
      if (m) { closeList(); const lv = Math.min(5, m[1].length + 2); out.push('<h' + lv + ' class="md-h">' + inline(m[2]) + '</h' + lv + '>'); continue; }
      if (/^([-*_]{3,})$/.test(t)) { closeList(); out.push('<hr class="md-hr">'); continue; }
      m = /^[-*•]\s+(.*)$/.exec(t);
      if (m) {
        if (list !== "ul") { closeList(); out.push('<ul class="md-ul">'); list = "ul"; }
        // ★ 2026-11-20：缩进 ≥2 空格的列表项当二级要点（模型常这么写），
        //   原来 trim 之后全被拍平成一级，看着像没分层。
        const _ind = (line.match(/^\s*/) || [""])[0].length;
        out.push("<li" + (_ind >= 2 ? ' class="md-li2"' : "") + ">" + inline(m[1]) + "</li>");
        continue;
      }
      m = /^(\d+)[.、)]\s+(.*)$/.exec(t);
      if (m) { if (list !== "ol") { closeList(); out.push('<ol class="md-ol">'); list = "ol"; } out.push("<li>" + inline(m[2]) + "</li>"); continue; }
      // ★ 2026-11-23 回合收尾的「未闭环」标记：单独拎成一块高亮，别混在正文段落里。
      //   放在引用/列表之后、普通段落之前 —— 它自己就是一行，不该被 `<ul>` 吞进去
      //   （后端把它作为回复的最后一行独立发出，这里按整行元素渲染）。
      if (_UNCLOSED_RE.test(t)) {
        closeList();
        out.push('<div class="md-unclosed">' + inline(t) + "</div>");
        continue;
      }
      // ⚠️ 这里是**转义之后**的文本，行首的 > 已经变成 &gt;，要按转义后的形式匹配
      m = /^(?:>|&gt;)\s?(.*)$/.exec(t);
      if (m) { closeList(); out.push('<blockquote class="md-quote">' + inline(m[1]) + "</blockquote>"); continue; }
      closeList();
      out.push('<p class="md-p">' + inline(t) + "</p>");
    }
    closeList();
    return _restoreBlocks(_restore(out.join("")));
  }

  // ★ 2026-11-15 用户要求「流式正文也按 markdown 输出」。
  //   livecard.js 先于本文件加载（index.html 有注释说明），所以它只能在**运行时**
  //   通过 window 取到这里的 mdToHtml。这里只做只读暴露，不改变任何既有行为。
  window.__mdToHtml = mdToHtml;

  function renderAnswerLinks(bubble, text) {
  // 产物卡片：先开启收集，正文里的文件链接变成胶囊，最后 flush 出卡片
  if (window.__Artifacts) window.__Artifacts.begin();
    // 结构化渲染（标题/列表/粗体/行内代码/链接），下载链接仍然渲染成按钮
    let html = mdToHtml(stripToolLeak(text));
    // 裸路径也要变按钮（模型常写「下载链接：/api/...」，前面是全角冒号；
    // 尾部要挡住中文标点，否则会把句号逗号一起吞进 URL）
    html = html.replace(
      /(^|[\s（(【\[:：,，、>])(\/api\/(?:doclib\/download|ws\/zip)[^\s<)）】\]，。；：、"'']*)/g,
      (_, pre, url) => `${pre}${dlGroup("点击下载", fixApiUrl(url))}`);
    bubble.innerHTML = html;
    // 追加可折叠的产物卡片（默认收起）
    if (window.__Artifacts) window.__Artifacts.flush(bubble);
  }

  // 回复形态闸门（2026-11-18 接线 reply_gate.finalize）：后端超长回复会切成 parts，
  // 这里按段渲染 —— 每段之间一条「第 i / n 段」分隔线，而不是一整坨长文。
  // 背景：用户反复报「回复被截断 + 过程淹没结论」；首段永远是结论，后面是可展开的
  // 过程/详情。渲染失败就返回 false，调用方退回原来的整段渲染，绝不留白。
  function renderReplyParts(bubble, parts) {
    if (!bubble || !Array.isArray(parts) || parts.length < 2) return false;
    try {
      bubble.innerHTML = "";
      const frag = document.createDocumentFragment();
      parts.forEach((p, i) => {
        if (i) {
          const sep = document.createElement("div");
          sep.className = "reply-part-sep";
          sep.textContent = "—— 第 " + (i + 1) + " / " + parts.length + " 段 ——";
          frag.appendChild(sep);
        }
        const box = document.createElement("div");
        box.className = "reply-part";
        const s = String(p == null ? "" : p);
        try {
          box.innerHTML = (typeof mdToHtml === "function")
            ? mdToHtml(typeof stripToolLeak === "function" ? stripToolLeak(s) : s)
            : s;
        } catch (e) { box.textContent = s; }
        frag.appendChild(box);
      });
      bubble.appendChild(frag);
      return true;
    } catch (e) {
      return false;
    }
  }

  // ============================================================
  // 画布即对话：回复变成可圈选追问的卡片画布（2026-11-17）
  // ------------------------------------------------------------
  // 摩擦点：同一需求被重复发送 —— 用户重复描述，往往是因为指不到具体位置。
  // 做法：
  //   · 一轮回复里同时有「文字 + 图片 / 文件 / 表格 / 网页」时，除了原正文，
  //     再挂一块画布（livecard.renderCanvas）：卡片可拖，可在卡片上圈一块；
  //   · 圈完把 {cardId, rect} 记在 canvasPick 里，下一条用户消息由 send()
  //     拼进上下文（livecard.canvasContext）—— 圈哪问哪，少打一半字。
  // 没有多模态内容的纯文字回复**完全不走这里**，观感与原来一样。
  // ============================================================
  let canvasPick = null;            // 当前圈选：{ cardId, type, content, rect, how }
  window.__takeCanvasPick = function () {
    const p = canvasPick;
    canvasPick = null;
    return p;
  };
  window.__clearCanvasPick = function () { canvasPick = null; };

  const CV_IMG_RE = /^\s*!\[[^\]]*\]\(\s*([^)\s]+)/;
  // 整行**只**是一个文件路径才算文件卡（"运行 python main.py 就行"这种句子不算），
  // 但允许中文前缀，因为模型常写「下载：data/xx.pptx」。
  const CV_FILE_LINE = new RegExp(
    "^(?:[^\\s]{0,10}[：:]\\s*)?(?:\\[[^\\]]*\\]\\(\\s*)?(?:[^\\s\\\\/]+[\\\\/])*[^\\s\\\\/]+\\."
    + "(?:pptx?|docx?|xlsx?|pdf|csv|zip|rar|md|txt|py|json|js)\\s*\\)?$", "i");

  // 一行是不是 markdown 表格的分隔行（|---|:--:|）
  function isTableLine(line) {
    return /^\s*\|?[\s:-]*\|[\s:|-]*$/.test(String(line || "")) && String(line || "").indexOf("|") >= 0
      && String(line || "").indexOf("-") >= 0;
  }

  // 把一轮回复拆成画布卡片。优先用 artifacts.js 的 split_blocks（口径与块圈选一致），
  // 它还没加载时用这里的极简拆法（脚本顺序里 artifacts.js 在 app.js 之后）。
  function canvasCardsOf(raw) {
    const text = String(raw == null ? "" : raw);
    if (!text.trim()) return [];
    let blocks = null;
    try {
      if (window.__Artifacts && typeof window.__Artifacts.split_blocks === "function") {
        blocks = window.__Artifacts.split_blocks(text);
      }
    } catch (e) { blocks = null; }
    if (!blocks || !blocks.length) {
      blocks = [];
      let buf = [];
      const flushText = () => {
        const t = buf.join("\n").replace(/^\s*\n+|\n+\s*$/g, "");
        if (t.trim()) blocks.push({ type: "text", content: t });
        buf = [];
      };
      String(text).split(/\r?\n/).forEach((ln) => {
        if (CV_IMG_RE.test(ln)) { flushText(); blocks.push({ type: "image", content: ln.trim() }); }
        else if (CV_FILE_LINE.test(ln.trim())) {
          flushText(); blocks.push({ type: "file", content: ln.trim() });
        } else buf.push(ln);
      });
      flushText();
    }
    // 统一成 {id, type, content}；文字块里是 markdown 表格的话单独标成 table
    const cards = blocks.map((b, i) => {
      let type = String((b && b.type) || "text");
      if (type === "ppt") type = "file";
      const content = String((b && b.content) || "");
      if (type === "text") {
        const lines = content.split(/\r?\n/);
        const hit = lines.some((ln, k) => ln.indexOf("|") >= 0 && isTableLine(lines[k + 1] || ""));
        if (hit) type = "table";
      }
      return { id: "cv" + i, type: type, content: content };
    }).filter((c) => c.content.trim());
    // 只有「多模态」才画画布：至少两张卡，且至少一张不是纯文字
    if (cards.length < 2) return [];
    const hasMedia = cards.some((c) => c.type !== "text" && c.type !== "table");
    return hasMedia ? cards : [];
  }

  // 当前可见的那块画布（最近一次挂载的）。底部「就这块改」输入框要就地重画时用它：
  // { cards, remount(nextCards) } —— 语音画布快路，解析在 backend/canvas.py
  let canvasCtx = null;

  // 把画布挂到气泡末尾（正文照旧，画布是额外的一层可圈选视图）
  function mountCanvasFor(bubble, raw) {
    if (!bubble) return null;
    const cards = canvasCardsOf(raw);
    if (!cards.length) return null;
    const note = document.createElement("div");
    note.className = "lc-pick-note";
    note.hidden = true;
    // 点卡片 → 记下选中块 + 唤起底部「就这块改」输入框。
    // 再点一次同一张卡（pick 为 null）= 取消选中，输入框跟着收起。
    const onPick = (pick) => {
      if (!pick) {
        canvasPick = null;
        note.hidden = true;
        hideCanvasEditBar();
        return;
      }
      canvasPick = pick;                // send() 会取走并拼进下一条消息
      const r = pick.rect || {};
      note.hidden = false;
      note.textContent = "🎯 已选中卡片 " + pick.cardId + "（" + (pick.how || "点选")
        + (r.w || r.h ? " " + Math.round(r.w || 0) + "×" + Math.round(r.h || 0) : "")
        + "）—— 在底部输入「就这块改」，发送时会自动带上这块。";
      showCanvasEditBar(pick);
    };

    // 首选 artifacts.js 的卡片画布（renderCanvasCard / renderCanvas）：
    // 一张卡片一个可见物件，可拖、可点选。
    let grid = null;
    const A = window.__Artifacts;
    if (A && typeof A.renderCanvas === "function") {
      try {
        grid = A.renderCanvas(cards, {
          key: typeof A.canvasKeyFor === "function" ? A.canvasKeyFor(cards) : "",
          onPick: onPick,
        });
      } catch (e) { grid = null; }        // 画布出错就降级到老实现，正文不受影响
    }
    // 降级：artifacts.js 还没加载 / 渲染失败时，用 livecard 那套画布
    if (!grid && window.LiveCard && typeof window.LiveCard.renderCanvas === "function") {
      try { grid = window.LiveCard.renderCanvas(cards, { onPick: onPick }); } catch (e) { grid = null; }
    }
    if (!grid) return null;
    bubble.appendChild(grid);
    bubble.appendChild(note);

    // 记下这块画布：底部输入框说一句「改红色 / 删掉这张 / 合并前两张」时，
    // 拿后端返回的新卡片数组就地重画，不用再等一整轮对话。
    const remount = (nextCards) => {
      const A2 = window.__Artifacts;
      let g2 = null;
      try {
        if (A2 && typeof A2.renderCanvas === "function") {
          g2 = A2.renderCanvas(nextCards, {
            key: typeof A2.canvasKeyFor === "function" ? A2.canvasKeyFor(nextCards) : "",
            onPick: onPick,
          });
        }
      } catch (e) { g2 = null; }
      if (!g2) return false;                       // 重画失败就交回调用方走对话，不硬改
      if (grid && grid.parentNode) grid.parentNode.replaceChild(g2, grid);
      grid = g2;
      canvasCtx.cards = nextCards;
      return true;
    };
    canvasCtx = { cards: cards, remount: remount };
    return grid;
  }

  // ============================================================
  // 回复内嵌实时卡片（2026-11-21）——「边说边出画面」
  // ------------------------------------------------------------
  // 摩擦点：答案是一面文字墙，地图 / 天气 / 生成的图 / 文档缩略图都得去面板里翻。
  // 做法：后端把工具结果压成 {type,title,thumb,payload} 元数据随流下发
  //      （backend/livecard_meta.py），这里把它内嵌到回答气泡的**顶部**，
  //      点一张卡 → 跳到气泡里对应的产物，或就地展开坐标 / 文件名这些细节。
  // 纯文字回复没有 cards 字段 → 这里一次都不会调用，观感与原来完全一致。
  // ============================================================
  // 内容 → 卡片。持久化时用它把卡片一起存进会话（history 本身保持干净，
  // 否则多出来的字段会被当成上下文发给模型）。
  const liveCardsOf = {};

  function liveCardTarget(bubble, type) {
    if (!bubble) return null;
    const sel = {
      map: ".map-card, .cv-grid, .lc-canvas",
      image: ".media-card",
      weather: "",
      doc: ".artifacts, .dl-group, .media-card",
      ppt: ".artifacts, .dl-group",
      video: ".media-card, .artifacts",
    }[type] || "";
    if (!sel) return null;
    try { return bubble.querySelector(sel); } catch (e) { return null; }
  }

  function mountLiveCards(bubble, cards) {
    if (!bubble || !cards || !cards.length) return null;
    if (!window.LiveCard || typeof window.LiveCard.renderLiveCard !== "function") return null;
    try {
      const box = window.LiveCard.renderLiveCard(cards, {
        onOpen: (card, node) => {
          // ① 气泡里真有对应的产物 → 滚过去并闪一下（图片/地图本来就在下面）
          const target = liveCardTarget(bubble, card && card.type);
          let jumped = false;
          if (target) {
            try {
              if (typeof target.scrollIntoView === "function") {
                target.scrollIntoView({ block: "center", behavior: "smooth" });
              }
              target.classList.add("lc-flash");
              setTimeout(() => { try { target.classList.remove("lc-flash"); } catch (e) {} }, 1200);
              jumped = true;
            } catch (e) { jumped = false; }
          }
          // ② 找不到产物（天气 / 只是元数据）→ 就地展开细节。
          //    两种情况都给反馈：点了没反应是最容易让人以为"坏了"的。
          if (!jumped && node && node.classList) {
            if (typeof node.classList.toggle === "function") node.classList.toggle("open");
            else node.classList.add("open");
          }
        },
      });
      if (!box || !box.childNodes || !box.childNodes.length) return null;
      // 放在气泡最上面：先看到画面，再读解释（用户要的"刷信息流一样看结果"）
      bubble.insertBefore(box, bubble.firstChild || null);
      return box;
    } catch (e) {
      return null;        // 卡片出错绝不影响正文
    }
  }

  // ============================================================
  // 答完给张卡（结果卡片化，2026-11-24）
  // ------------------------------------------------------------
  // 用户偏好：「知识点用图表或知识卡呈现」。可答完之后结果还是一屏文字流：
  // 天气是一行字、路线是一段话、文档和图片要往下翻。
  // 做法：正文渲染完，在气泡**末尾**按结果类型（weather/map/doc/image）挂一张
  //      可交互小卡（livecard.js 的 renderCard 分发器）。
  // 与顶部那排的区别：顶部是「过程中」的进度小卡，这里是「答完」的成品卡。
  // 没有这四类产出 → 一次都不会调用，纯文字回复观感完全不变。
  // ============================================================
  const RESULT_CARD_KINDS = ["weather", "map", "doc", "image"];

  function resultKindOf(card) {
    const t = String((card && card.type) || "").toLowerCase();
    return RESULT_CARD_KINDS.indexOf(t) >= 0 ? t : "";
  }

  function mountResultCards(bubble, cards) {
    if (!bubble || !cards || !cards.length) return null;
    const LC = window.LiveCard;
    if (!LC || typeof LC.render !== "function") {
      // 老版本 livecard.js（只有 renderCard）也能用，别让卡片整个消失
      if (!LC || typeof LC.renderCard !== "function") return null;
    }
    // 后端 livecard_meta.build 出的 payload 直接喂 LC.render：
    // 它按 type 分派到 renderTempBar / renderRouteThumb / renderDocPreview /
    // renderImageCanvas（未知 type 走纯文本卡）。降级用 renderCard。
    const drawOne = (typeof LC.render === "function") ? LC.render : LC.renderCard;
    try {
      const host = document.createElement("div");
      host.className = "rescards";
      let n = 0;
      for (const c of cards) {
        if (!c || typeof c !== "object") continue;
        const kind = resultKindOf(c);
        if (!kind) continue;
        const node = drawOne(kind, c.payload || c);
        if (!node) continue;
        host.appendChild(node);
        n++;
      }
      if (!n) return null;
      bubble.appendChild(host);     // 挂在回复末尾：先读结论，再上手点卡
      return host;
    } catch (e) {
      return null;                  // 卡片出错绝不影响正文
    }
  }

  // ---------- 左侧「🎨 画布」按钮：把画布拎出来看（2026-11-18）----------
  // 画布原来只长在某条回复的气泡里，消息一多就得往回翻着找。
  // 这个浮层显示「最近一次画布」；一次都还没有时，退回显示图库最近 6 张图当卡片
  // （否则这个按钮点开是空的，等于没做）。
  let cvPanel = null;
  let cvPanelPrevCtx = null;

  function closeCanvasPanel() {
    if (!cvPanel) return;
    cvPanel.hidden = true;
    hideCanvasEditBar();
    canvasCtx = cvPanelPrevCtx;        // 关掉就把上下文还给聊天里那块画布
    cvPanelPrevCtx = null;
  }

  // 图库最近 6 张图 → 画布卡片（content 用 markdown 图片行，和正文里同一种写法）
  async function recentImageCards() {
    try {
      const r = await fetch("/api/library/images");
      const j = await r.json();
      const list = (j && Array.isArray(j.images)) ? j.images.slice(0, 6) : [];
      return list.map((m, i) => ({
        id: "cv" + i,
        type: "image",
        content: "![" + String(m.name || "图片") + "](/api/library/images/" + m.id + "/raw)",
      }));
    } catch (e) { return []; }
  }

  async function openCanvasPanel() {
    if (!cvPanel) {
      const wrap = document.createElement("div");
      wrap.className = "cv-panel";
      wrap.hidden = true;
      wrap.innerHTML = '<div class="cv-panel-box">'
        + '<div class="cv-panel-hd"><b>🎨 画布</b>'
        + '<span class="cv-panel-tip">点一张卡片，底部会出现「就这块改」</span>'
        + '<button type="button" class="cv-panel-x" title="关闭">✕</button></div>'
        + '<div class="cv-panel-body"></div></div>';
      wrap.addEventListener("click", (e) => { if (e.target === wrap) closeCanvasPanel(); });
      wrap.querySelector(".cv-panel-x").onclick = closeCanvasPanel;
      document.body.appendChild(wrap);
      cvPanel = wrap;
    }
    const body = cvPanel.querySelector(".cv-panel-body");
    body.innerHTML = "";
    cvPanel.hidden = false;

    // 优先用「最近一次画布」；没有就拿图库最近几张图当卡片
    let cards = (canvasCtx && canvasCtx.cards && canvasCtx.cards.length) ? canvasCtx.cards : null;
    if (!cards) cards = await recentImageCards();
    if (cvPanel.hidden) return;        // 等接口的这会儿用户已经关掉了
    if (!cards || !cards.length) {
      body.innerHTML = '<div class="cv-panel-empty">还没有画布。<br>'
        + '让我先回一条带图或带文件的回复，这里就有卡片可以点了。</div>';
      return;
    }

    let grid = null;
    const mount = (next) => {
      const A = window.__Artifacts;
      try {
        if (A && typeof A.renderCanvas === "function") {
          return A.renderCanvas(next, {
            key: typeof A.canvasKeyFor === "function" ? A.canvasKeyFor(next) : "panel",
            onPick: (pick) => {
              if (!pick) { canvasPick = null; hideCanvasEditBar(); return; }
              canvasPick = pick;       // send() 会取走并拼进下一条消息
              showCanvasEditBar(pick);
            },
          });
        }
      } catch (e) { return null; }     // 画布渲染失败就降级成提示，不影响别的功能
      return null;
    };
    grid = mount(cards);
    if (!grid) {
      body.innerHTML = '<div class="cv-panel-empty">画布组件没加载出来，'
        + '按 Ctrl+F5 刷新一下再试。</div>';
      return;
    }
    body.appendChild(grid);

    // 浮层里的画布成为「当前画布」：底部输入框改完就地重画这块，
    // 而不是去改聊天记录里那块（关掉浮层时会把上下文还回去）
    cvPanelPrevCtx = canvasCtx;
    canvasCtx = {
      cards: cards,
      remount: (next) => {
        const g2 = mount(next);
        if (!g2) return false;
        if (grid && grid.parentNode) grid.parentNode.replaceChild(g2, grid);
        grid = g2;
        canvasCtx.cards = next;
        return true;
      },
    };
  }

  // ---------- 底部「就这块改」输入框（2026-11-19）----------
  // 点画布上的卡片 → 底部滑出一条输入框，带着这张卡的 id。
  // 说一句「标题再短点」直接发出去，send() 会把这块的原文一起拼进消息，
  // 用户不用再把「我说的是哪一块」重述一遍。
  // 箭头连线合并多块留到下一轮，这里只做单卡点选。
  let canvasEditBar = null;
  function hideCanvasEditBar() {
    if (!canvasEditBar) return;
    canvasEditBar.hidden = true;
    canvasEditBar.__pick = null;
  }
  function showCanvasEditBar(pick) {
    if (!pick || !pick.cardId) { hideCanvasEditBar(); return null; }
    if (!canvasEditBar) {
      const bar = document.createElement("div");
      bar.className = "canvas-edit-bar";
      bar.hidden = true;
      const tag = document.createElement("span");
      tag.className = "canvas-edit-id";
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = "canvas-edit-input";
      inp.placeholder = "就这块改：说一句怎么改，直接发出去";
      const ok = document.createElement("button");
      ok.type = "button";
      ok.className = "canvas-edit-send";
      ok.textContent = "发送";
      const close = document.createElement("button");
      close.type = "button";
      close.className = "canvas-edit-close";
      close.title = "收起";
      close.textContent = "✕";
      bar.appendChild(tag);
      bar.appendChild(inp);
      bar.appendChild(ok);
      bar.appendChild(close);
      document.body.appendChild(bar);
      canvasEditBar = bar;

      const submit = async () => {
        const txt = String(inp.value || "").trim();
        if (!txt) { try { inp.focus(); } catch (e) {} return; }
        const cur = canvasEditBar.__pick;
        // 快路（语音画布）：改色 / 删除 / 合并这类「指着卡片说」的话，当场落到卡片上。
        // 后端 action 为空 = 认不出是画布指令（比如「标题再短点」），照旧走对话链路。
        if (cur && cur.cardId && canvasCtx && canvasCtx.cards && canvasCtx.cards.length) {
          let hit = null;
          try {
            const r = await fetch("/api/canvas/command", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ text: txt, cards: canvasCtx.cards, selected: cur.cardId }),
            });
            hit = await r.json();
          } catch (e) { hit = null; }
          if (hit && hit.ok && Array.isArray(hit.cards) && hit.cards.length) {
            if (canvasCtx.remount(hit.cards)) {
              hideCanvasEditBar();
              showToast(hit.note || "已改好", "ok");
              return;
            }
          }
          // 是画布指令、但指不到卡 / 没说颜色 → 原样提示，别把话再丢给模型白跑一轮
          if (hit && hit.ok === false && hit.action && hit.error) {
            showToast(hit.error, "warn");
            try { inp.focus(); } catch (e) {}
            return;
          }
        }
        if (cur) canvasPick = cur;       // send() 里 __takeCanvasPick 会取走
        hideCanvasEditBar();
        try {
          inputEl.value = txt;
          if (typeof autoGrow === "function") autoGrow();
          send();
        } catch (e) { showToast("没能发出去：" + (e && e.message ? e.message : e), "warn"); }
      };
      ok.onclick = submit;
      inp.onkeydown = (e) => {
        if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); submit(); }
        if (e.key === "Escape") { e.preventDefault(); hideCanvasEditBar(); }
      };
      close.onclick = hideCanvasEditBar;
    }
    canvasEditBar.__pick = pick;
    canvasEditBar.setAttribute("data-card-id", pick.cardId);
    const tag = canvasEditBar.querySelector(".canvas-edit-id");
    if (tag) tag.textContent = "🎯 " + pick.cardId;
    const inp = canvasEditBar.querySelector(".canvas-edit-input");
    if (inp) inp.value = "";
    canvasEditBar.hidden = false;
    try { if (inp && inp.focus) inp.focus(); } catch (e) { /* 忽略 */ }
    return canvasEditBar;
  }

  // 跳到「生成文库」并把这个文件选中、闪一下（列表长的时候也能一眼找到）
  async function openInLibrary(rel) {
    const panel = document.getElementById("doclibPanel");
    if (!panel) { showToast("界面上找不到「生成文库」面板", "warn"); return false; }
    if (window.__dlExpand) window.__dlExpand();
    if (window.innerWidth <= 768 && typeof window.__openSidebar === "function") {
      window.__openSidebar();                 // 手机：先拉开抽屉，否则在屏幕外看不见
    }
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
    await loadDoclib(rel || "");          // 刷新列表 + 选中（内部会打上 active）
    let hit = null;
    document.querySelectorAll(".dl-item").forEach((el) => {
      if (el.dataset.rel === rel) hit = el;
    });
    if (hit) {
      hit.classList.add("dl-flash");
      setTimeout(() => hit.classList.remove("dl-flash"), 2600);
      showToast("已在生成文库中定位：" + rel, "ok");
    } else {
      showToast("文件库里没找到「" + rel + "」（可能已被删除或改名）", "warn");
    }
    return true;
  }
  window.__openInLibrary = openInLibrary;

  // ---------- 地图卡片 ----------
  // 后端把地点 / 路线算好（真实坐标、真实距离用时），前端只负责画。
  // 瓦片走后端代理 `/api/map/tile/{z}/{x}/{y}.png`（后端换镜像，并统一转发）。
  // ⚠️ 地图**不缓存**：后端响应 no-store，离线时瓦片直接 404、卡片不显示底图。
  // Leaflet 本身放在本地 vendor 里，不依赖外网 CDN。
  let mapSeq = 0;
  function makeMapCard(ui) {
    const wrap = document.createElement("div");
    wrap.className = "msg bot";
    const box = document.createElement("div");
    box.className = "map-card";
    wrap.appendChild(box);

    const rt = ui.route || null;
    const online = ui.online !== false;      // 后端会把当前模式带下来
    const info = document.createElement("div");
    info.className = "map-info";
    let html = `<span class="map-badge ${online ? "on" : "off"}">` +
      (online ? "联网" : "离线") + `</span>` +
      // 底图是哪家，直接标出来 —— 不然用户看不出这张图是"换了个地图"
      // （高德底图是中文路网图，和 OSM 那种清淡的志愿者图一眼就能分辨）
      `<span class="map-basemap">${ui.tile_source === "amap" ? "高德底图" : "OSM 底图"}</span>`;
    if (rt && rt.straight) {
      // 离线兜底：没有路网数据，只能给直线距离 —— 必须说清楚，
      // 否则用户会把"直线 6 公里"当成"开车 6 公里"。
      html += ` <b>${escapeHtml(rt.from || "")} → ${escapeHtml(rt.to || "")}</b>` +
        `　直线 ${escapeHtml(rt.distance || "")}` +
        (rt.bearing ? `，在起点${escapeHtml(rt.bearing)}方向` : "") +
        `<span class="map-warn">非实际道路</span>`;
    } else if (rt) {
      html += ` <b>${escapeHtml(rt.from || "")} → ${escapeHtml(rt.to || "")}</b>` +
        `　${escapeHtml(rt.mode || "")} ${escapeHtml(rt.distance || "")}` +
        `，约 ${escapeHtml(rt.duration || "")}`;
      if ((rt.routes || []).length > 1) {
        html += `<span class="map-alt">共 ${rt.routes.length} 条可选</span>`;
      }
      // 步行/骑行的距离其实来自驾车路网、时间只是估算 —— 不能不说
      if (rt.estimated) {
        html += `<span class="map-warn">时间为估算</span>`;
      }
      // 合并后同一张卡上还可能有周边清单，信息栏得提一句，否则用户以为只有路线
      if (ui.nearby && (ui.nearby.items || []).length) {
        html += `<span class="map-alt">另有 ${ui.nearby.items.length} 处` +
          `${escapeHtml(ui.nearby.category || "地点")}</span>`;
      }
    } else if (ui.nearby && (ui.nearby.items || []).length) {
      // 周边搜索：信息栏要说清"找的是什么、几家"，别只说"N 个地点"
      html += ` <b>${escapeHtml(ui.nearby.center_name || "")}</b> 周边 ` +
        `${ui.nearby.radius} 米内的${escapeHtml(ui.nearby.category || "")}` +
        `（${ui.nearby.total} 家）`;
    } else if ((ui.markers || []).length) {
      html += ` <b>${escapeHtml(ui.markers[0].name || "")}</b>` +
        ((ui.markers || []).length > 1 ? ` 等 ${ui.markers.length} 个地点` : "");
    }
    // 天气（只有请求里带 weather:true 才有）
    const wt = (rt && rt.weather) || null;
    if (wt) {
      const fn = wt.from_now || {}, td = wt.to_day || {};
      const bits = [];
      if (fn.desc) {
        bits.push("出发地此刻 " + escapeHtml(fn.desc) +
          (fn.temp != null ? " " + Math.round(fn.temp) + "℃" : ""));
      }
      if (td.desc) {
        // ⚠️ 写「抵达那天」而不是「抵达时」：高德没有逐小时接口，
        //    给的是**当天的逐日预报**。写成"抵达时"就等于骗人。
        bits.push("抵达那天（" + escapeHtml(wt.to_day_label || "当天") + "）" +
          escapeHtml(td.desc) +
          (td.low != null && td.high != null
            ? " " + Math.round(td.low) + "~" + Math.round(td.high) + "℃" : ""));
      }
      if (bits.length) {
        const src = wt.src || "";
        html += `<div class="map-weather">${bits.join("　·　")}` +
          (src ? `<span class="map-src">（数据源 ${escapeHtml(src)}）</span>` : "") +
          `</div>`;
      }
    }
    if (rt && rt.note) {
      html += `<div class="map-note">${escapeHtml(rt.note)}</div>`;
    }
    // 出行方式对比（后端用同一套路网算出来的真实数据）
    if (rt && (rt.modes || []).length) {
      const chips = rt.modes.map(function (m) {
        return `<span class="mode-chip${m.suggest ? " on" : ""}">` +
          `${escapeHtml(m.mode)} ${escapeHtml(m.distance)} · ${escapeHtml(m.duration)}` +
          (m.estimated ? "（估算）" : "") + `</span>`;
      }).join("");
      html += `<div class="map-modes">${chips}` +
        (rt.suggest_reason
          ? `<div class="map-note">建议：${escapeHtml(rt.suggest_reason)}</div>` : "") +
        `</div>`;
    }
    // 周边场所清单
    const nb = ui.nearby || null;
    if (nb && (nb.items || []).length) {
      const rows = nb.items.map(function (it) {
        const extra = [];
        if (it.cost) extra.push("人均 " + escapeHtml(it.cost) + " 元");
        if (it.addr) extra.push(escapeHtml(it.addr));
        if (it.phone) extra.push("电话 " + escapeHtml(it.phone));
        if (it.hours) extra.push("营业 " + escapeHtml(it.hours));
        // 走高德时有**真实评分** —— 这是用户最想看的
        const rt = it.rating
          ? `<span class="nb-rating">★ ${escapeHtml(it.rating)}</span>` : "";
        return `<li><b>${escapeHtml(it.name)}</b>` +
          `<span class="nb-dist">${escapeHtml(it.dist)}</span>` + rt +
          (extra.length ? `<div class="nb-extra">${extra.join("　·　")}</div>` : "") +
          (it.note ? `<div class="nb-note">${escapeHtml(it.note)}</div>` : "") +
          `</li>`;
      }).join("");
      // 信息栏已经写了「汕头大学 周边 2000 米内的餐厅（3 家）」，
      // 这里别再放一遍标题（实测会连着出现两遍，很啰嗦）
      html += `<div class="map-nearby">` +
        (nb.source === "amap"
          ? `<div class="nb-src">数据来自高德地图</div>` : "") +
        `<ul>${rows}</ul></div>`;
    }
    info.innerHTML = html || "地图";

    const canvas = document.createElement("div");
    canvas.className = "map-canvas";
    canvas.id = "mmMap" + (++mapSeq);

    box.appendChild(info);
    box.appendChild(canvas);
    messagesEl.appendChild(wrap);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    const id = canvas.id;
    // 等这一帧排完再初始化，否则容器高度还是 0，地图画不出来
    requestAnimationFrame(() => initMapCard(id, ui));
    return wrap;
  }

  // ★ 2026-11-18：一轮里模型可能连续调十几次地图工具（景点按类别各查一次），
  //   原来是每调一次就多一张地图卡片 → 用户一次看到十几张图。
  //   现在同一轮内的地图事件**合并进第一张**：点位、周边清单去重累加，中心和缩放重算。
  //   新一轮（用户发消息）时 lastMap 置空，从新的一张开始。
  let lastMap = null;
  function mergeMapUI(a, b) {
    const out = JSON.parse(JSON.stringify(a));
    const mk = out.markers || (out.markers = []);
    (b.markers || []).forEach(function (m) {
      const dup = mk.some(function (x) {
        return x.name === m.name ||
          (Math.abs((x.lat || 0) - (m.lat || 0)) < 3e-4 &&
           Math.abs((x.lon || 0) - (m.lon || 0)) < 3e-4);
      });
      if (!dup) mk.push(m);
    });
    if (b.nearby) {
      const nb = out.nearby || (out.nearby = {
        category: b.nearby.category, center_name: b.nearby.center_name,
        radius: b.nearby.radius, source: b.nearby.source, items: [], total: 0,
      });
      const names = {};
      (nb.items || []).forEach(function (x) { names[x.name] = 1; });
      (b.nearby.items || []).forEach(function (x) {
        if (!names[x.name] && (nb.items || []).length < 8) {
          nb.items.push(x); names[x.name] = 1;
        }
      });
      nb.total = (nb.items || []).length;
    }
    if (b.route && !out.route) out.route = b.route;
    if (mk.length) {
      const lats = mk.map(function (m) { return m.lat; });
      const lons = mk.map(function (m) { return m.lon; });
      const mn = function (v) { return Math.min.apply(null, v); };
      const mx = function (v) { return Math.max.apply(null, v); };
      out.center = [(mn(lats) + mx(lats)) / 2, (mn(lons) + mx(lons)) / 2];
      const span = Math.max(mx(lats) - mn(lats), mx(lons) - mn(lons));
      out.zoom = span < 0.02 ? 14 : span < 0.06 ? 13 : span < 0.3 ? 11
        : span < 1.2 ? 9 : 7;
    }
    return out;
  }
  function pushMapCard(ui) {
    if (lastMap && lastMap.wrap && lastMap.wrap.parentNode) {
      const merged = mergeMapUI(lastMap.ui, ui);
      lastMap.wrap.remove();
      lastMap = { ui: merged, wrap: makeMapCard(merged) };
      return lastMap.wrap;
    }
    lastMap = { ui: ui, wrap: makeMapCard(ui) };
    return lastMap.wrap;
  }

  // 离线时地图上没有底图 → 给一句明白话，别让用户对着灰底猜"是不是坏了"
  function mapOfflineTip(el) {
    if (el.querySelector(".map-offline-tip")) return;
    const d = document.createElement("div");
    d.className = "map-offline-tip";
    d.innerHTML = "离线模式：不显示地图底图。" +
      "<br>地点、路线这些结论照样给；要看底图把顶栏的「联网」打开。";
    el.appendChild(d);
  }

  // ---------- 坐标系：WGS-84 → GCJ-02（火星坐标） ----------
  // 为什么必须有这个：高德底图是 **GCJ-02** 的，而我们的数据（GPS / OpenStreetMap）
  // 是 **WGS-84** 的，两者在国内差 **50~500 米**。直接把 WGS-84 的点画到高德底图上，
  // 视觉上就是"点和路整体错开一个街区" —— 看起来像数据查错了，其实只是没换算。
  // 这里跟后端 backend/amap.py 的算法保持一致（同一套公式，结果才是同一处）。
  const GCJ_A = 6378245.0;
  const GCJ_EE = 0.00669342162296594323;

  function gcjOutOfChina(lng, lat) {
    return !(lng > 73.66 && lng < 135.05 && lat > 3.86 && lat < 53.55);
  }
  function gcjTfLat(x, y) {
    let r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y +
      0.2 * Math.sqrt(Math.abs(x));
    r += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
    r += (20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin(y / 3.0 * Math.PI)) * 2.0 / 3.0;
    r += (160.0 * Math.sin(y / 12.0 * Math.PI) + 320 * Math.sin(y * Math.PI / 30.0)) * 2.0 / 3.0;
    return r;
  }
  function gcjTfLng(x, y) {
    let r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x));
    r += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
    r += (20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin(x / 3.0 * Math.PI)) * 2.0 / 3.0;
    r += (150.0 * Math.sin(x / 12.0 * Math.PI) + 300.0 * Math.sin(x / 30.0 * Math.PI)) * 2.0 / 3.0;
    return r;
  }
  // 入参/出参都是 [lat, lon]（跟着 Leaflet 的习惯走，免得来回调顺序出错）
  function wgs2gcj(lat, lon) {
    if (gcjOutOfChina(lon, lat)) return [lat, lon];
    let dLat = gcjTfLat(lon - 105.0, lat - 35.0);
    let dLon = gcjTfLng(lon - 105.0, lat - 35.0);
    const rad = lat / 180.0 * Math.PI;
    let magic = Math.sin(rad);
    magic = 1 - GCJ_EE * magic * magic;
    const sq = Math.sqrt(magic);
    dLat = (dLat * 180.0) / ((GCJ_A * (1 - GCJ_EE)) / (magic * sq) * Math.PI);
    dLon = (dLon * 180.0) / (GCJ_A / sq * Math.cos(rad) * Math.PI);
    return [lat + dLat, lon + dLon];
  }

  function initMapCard(elId, ui) {
    const el = document.getElementById(elId);
    if (!el) return;
    if (typeof L === "undefined") {
      el.innerHTML = '<div class="hint" style="padding:10px">地图组件没加载出来' +
        '（frontend/lib/leaflet 缺文件）</div>';
      return;
    }
    // ---- 底图：联网 + 配了高德 key → 高德；其余（离线 / 没配 key）→ OSM ----
    // 离线时其实两张底图都取不到（不缓存），但 tile_source 仍然要定下来 ——
    // 前端据此决定打点要不要做 WGS-84 → GCJ-02 换算，不能少。
    const useAmap = ui.tile_source === "amap";
    const toTile = useAmap
      ? function (la, lo) { return wgs2gcj(la, lo); }
      : function (la, lo) { return [la, lo]; };
    const ptsOf = function (arr) {
      return (arr || []).map(function (p) { return toTile(p[0], p[1]); });
    };
    const center = ui.center || [23.13, 113.26];
    const map = L.map(el, { zoomControl: true, attributionControl: true })
      .setView(toTile(center[0], center[1]), ui.zoom || 12);

    // 瓦片一律走后端代理（国内直连 OSM 官方瓦片经常超时，后端统一换了镜像）。
    // ⚠️ 后端**不做任何缓存**、响应带 no-store，所以离线时这里就是 404，
    //    要靠 tileerror 接住、给用户一句明白话。
    let tileErr = 0;
    const layer = L.tileLayer(
      useAmap ? "/api/map/amap/{z}/{x}/{y}.png" : "/api/map/tile/{z}/{x}/{y}.png", {
        minZoom: 3, maxZoom: 19,
        attribution: useAmap
          ? "地图数据 © 高德地图（GCJ-02）"
          : "地图数据 © OpenStreetMap 贡献者",
      });
    layer.on("tileerror", function () {
      tileErr++;
      if (ui.online === false && tileErr >= 5) mapOfflineTip(el);
    });
    layer.addTo(map);

    const span = [];
    (ui.markers || []).forEach(function (mk) {
      const p = toTile(mk.lat, mk.lon);
      const icon = L.divIcon({ className: "mm-pin", html: "<i></i>",
                               iconSize: [18, 18], iconAnchor: [9, 9] });
      const m1 = L.marker(p, { icon: icon, title: mk.name || "" }).addTo(map);
      const body = "<b>" + escapeHtml(mk.name || "") + "</b>" +
        (mk.addr ? "<br><span style='color:#666'>" + escapeHtml(mk.addr) + "</span>" : "");
      m1.bindPopup(body);
      span.push(p);
    });

    const rt = ui.route;
    if (rt && (rt.routes || []).length > 1) {
      // 多条候选：**推荐的那条蓝色加粗实线**，其余灰色虚线 —— 一眼看出主次。
      // 点线还能弹出各自的距离/时间/推荐理由。
      rt.routes.forEach(function (r) {
        if (!r.points || r.points.length < 2) return;
        const rec = !!r.recommended;
        const pts = ptsOf(r.points);       // 高德底图时这里会转成 GCJ-02
        const line = L.polyline(pts, {
          color: rec ? "#2e75b6" : "#9aa7b4",
          weight: rec ? 6 : 4,
          opacity: rec ? 0.9 : 0.65,
          dashArray: rec ? null : "7 7",
        }).addTo(map);
        line.bindPopup((rec ? "<b>推荐路线</b>" : "备选路线") + "<br>" +
          escapeHtml(r.distance || "") + "，约 " + escapeHtml(r.duration || "") +
          (r.reason ? "<br><span style='color:#666'>" + escapeHtml(r.reason) + "</span>" : ""));
        span.push.apply(span, pts);
      });
    } else if (rt && (rt.points || []).length > 1) {
      const pts = ptsOf(rt.points);
      L.polyline(pts, { color: "#2e75b6", weight: 5, opacity: 0.85 })
        .addTo(map);
      span.push.apply(span, pts);
    } else if (rt && rt.straight) {
      // 离线兜底：没有路网，用橙色虚线连两点，一眼就能和真路线区分开
      const ms = ui.markers || [];
      const pa = ms.filter(function (m) { return m.name === ui.route.from; })[0] || ms[0];
      const pb = ms.filter(function (m) { return m.name === ui.route.to; })[0] ||
                 ms[ms.length - 1];
      if (pa && pb) {
        L.polyline([toTile(pa.lat, pa.lon), toTile(pb.lat, pb.lon)],
                   { color: "#e08a2e", weight: 3, dashArray: "8 8", opacity: 0.9 })
          .addTo(map);
      }
    }
    try {
      if (span.length > 1) map.fitBounds(L.latLngBounds(span).pad(0.18));
      else if (span.length === 1) map.setView(span[0], ui.zoom || 14);
    } catch (e) { /* 只有一个点之类，保持默认视野即可 */ }
    // 卡片在聊天流里，容器尺寸可能要等一帧才稳定
    setTimeout(function () { try { map.invalidateSize(); } catch (e) {} }, 260);
    window.__mmMaps = (window.__mmMaps || []).concat([map]);
  }

  // 高德 key 面板：填了立刻生效，不用重启，也不用去改 config.json
  // ---------- 高德 key 的状态：按钮亮/暗 + 出问题主动提醒 ----------
  // 需求来自用户：配好了按钮要**亮起**，失效/被重置要**变暗**并催他重配，
  // 而且要**自动持续检测**、出异常就提醒。
  // ⚠️ 为什么要"持续检测"：key 会因为额度用满 / 控制台重置 / 服务端异常而
  //    不声不响地失效 —— 用户只会觉得"地图怎么突然变难用了"，根本不知道原因。
  let _amapState = null;          // 上一次的状态，用来判断"刚刚变坏了"
  let _amapSelfAction = false;    // 刚才是用户自己点的连接/断开 —— 那是主动行为，别报警
  let _amapSeq = 0;               // 请求序号：只认最后一次发出的那个请求的结果
  // force=true 时走 `?force=1`：**无视后端缓存、真调一次高德**。
  // 用在两个地方：① 用户刚把「联网」打开（那时必须重新确认 key 通不通）；
  //              ② 面板上的「重新验证」按钮。
  async function refreshAmapState(force) {
    const btn = document.getElementById("amapKeyBtn");
    if (!btn) return null;
    const seq = ++_amapSeq;
    let s = null;
    try {
      s = await api("/api/map/amap_status" + (force ? "?force=1" : ""));
    } catch (e) {
      return null;                // 读不到就别瞎标，保持现状
    }
    // ⚠️ 期间又发起了更新的请求（比如用户连着拨了两次「联网」开关）→
    //    这一份已经过期，丢掉。不加这个守卫的话，先发的慢请求**后到**，
    //    会把界面刷回旧状态，看着就是"按钮没跟上开关"。
    if (seq !== _amapSeq) return null;
    const prev = _amapState;
    _amapState = s;
    // ⚠️ 关掉「联网」开关时，高德**根本用不了**（一个请求都发不出去），
    //    所以按钮也要跟着变暗 —— 但**不能报红**：那不是 key 坏了，是用户自己关的。
    //    点它要给的是"先打开联网"的提示，不是"你的 key 有问题"。
    const online = s.online !== false;
    const armed = !!(s.configured && s.enabled) && online;   // 真正在用的状态
    // 五种样子：
    //   可用              → 亮起（绿 + ●）
    //   联网开着但不可用  → 变暗 + 红「!」
    //   用户主动断开      → 变暗（key 还留着，不报红）
    //   没配              → 变暗
    //   **联网关掉**      → 变暗（也不能报红）
    btn.classList.toggle("on", online && !!s.ok);
    btn.classList.toggle("bad", armed && !s.ok);
    // 文字保持固定，状态靠**颜色 + 右上角标记**表达（●=可用 / !=异常）——
    // 这样它和顶栏其它开关长得一样，不再是一个"跳出来"的按钮。
    btn.textContent = "高德 key";
    btn.title = !online
      ? "离线模式：高德用不了 —— 先打开顶栏的「联网」开关"
      : (s.ok
          ? ("已连接（" + (s.key_hint || "") + "）· 点一下查看、验证、断开或更换 key")
          : (armed
              ? ("⚠️ 当前不可用：" + (s.message || "原因未知") + " —— 点一下处理")
              : (s.configured
                  ? "已断开（key 还留着）· 点一下可以重新连接"
                  : "还没配高德 key。点一下配置：填了能搜到全国小店、有真实评分和实时路况")));

    // ⚠️ 只在"从可用变成不可用"的那一下提醒，不是每次都弹；
    //    而且**用户自己点断开 / 自己关联网时不要弹**（那是他要的，不是故障）。
    const self = _amapSelfAction;
    _amapSelfAction = false;
    if (!self && prev && prev.ok && !s.ok && s.enabled && online) {
      showToast("⚠️ 高德 key 现在用不了了：" + (s.message || "原因未知") +
                "　点顶栏「高德 key」处理一下", "warn");
    }
    return s;
  }
  window.__refreshAmapState = refreshAmapState;
  // 45 秒轮询一次（后端那边自己带节流：正常 15 分钟才真调一次高德）
  setInterval(refreshAmapState, 45000);
  setTimeout(refreshAmapState, 1200);

  // ⚠️ 地图**不做任何本地缓存**（2026-09-18 起），所以原来那个「地图缓存」按钮没了，
  //    换成这个 —— 它解决的才是真问题（新机器上没 key，地图只能退回 OpenStreetMap）。
  //
  // 面板的交互是按用户要求定的：
  //   · **连接 / 断开** 是个开关：断开**不删 key**（"重新输入太麻烦"），只是不用它；
  //   · 已经存下的 key **只读显示**，不能直接改；
  //   · 要换 key 得点「更改 API」：输入新的 → 验证成功才替换旧的 → 失败则原 key 一字不动；
  //   · 「重新验证」：无视缓存立刻真调一次高德，确认现在到底通不通。
  async function showAmapKey() {
    if (document.querySelector(".amap-layer")) return;
    await refreshAmapState();                 // 先刷新一下，弹出来的状态才是准的
    // 关着「联网」时点它：先把话说清楚，别让用户以为是 key 出问题了。
    // （面板照样打开 —— 状态、key、断开/更改 这些在离线时也要能看能管。）
    if (_amapState && _amapState.online === false) {
      showToast("现在是离线模式，高德用不了 —— 先打开顶栏的「联网」开关", "warn");
    }
    let full = "";
    try {
      const d = await api("/api/config");
      full = String(((d || {}).config || {}).amap_key || "");
    } catch (e) { /* 读不到就按没配处理，下面会说实话 */ }

    const layer = document.createElement("div");
    layer.className = "confirm-layer amap-layer";
    layer.innerHTML =
      '<div class="confirm-box">' +
      '<div class="confirm-title">🗺️ 高德地图</div>' +
      '<div class="amap-state"></div>' +
      '<div class="amap-keyrow">' +
      '<input class="amap-input" type="text" readonly />' +
      '<button class="btn ghost amap-change" type="button">更改 API</button>' +
      '</div>' +
      '<div class="amap-edit" style="display:none">' +
      '<div class="amap-edit-hint">粘贴**新的** key。验证通过才会替换掉现在这个；' +
      '验证不通过的话，原来的 key 不动。</div>' +
      '<input class="amap-newinput" type="text" placeholder="把新的 32 位 key 粘贴在这里" />' +
      '</div>' +
      '<div class="confirm-reason amap-tip">' +
      '配了 key 之后，地图能搜到全国的小店、有真实评分、有实时路况和公交换乘，' +
      '步行骑行也是真实路径。<br>断开或没配时退回 OpenStreetMap —— ' +
      '能查大城市/道路/机场车站，但小店、评分、路况、公交都没有。<br>' +
      '申请（1 分钟）：手机号注册 + 实名 → 建应用 → 加 Key → ' +
      '<b>服务平台必须选「Web 服务」</b>（选成「Web 端(JS API)」用不了）。' +
      '</div>' +
      // 申请入口：**始终显示**（切到"改 key"时上面的 tip 会隐藏，那时最需要这个链接）
      '<div class="amap-golink">👉 还没有 key？' +
      '<a href="https://console.amap.com/dev/key/app" target="_blank" rel="noopener">' +
      '去高德控制台申请 / 管理 Key</a></div>' +
      '<div class="amap-msg"></div>' +
      '<div class="confirm-btns amap-btns"></div>' +
      '</div>';
    document.body.appendChild(layer);

    const stateEl = layer.querySelector(".amap-state");
    const input = layer.querySelector(".amap-input");
    const newInput = layer.querySelector(".amap-newinput");
    const editBox = layer.querySelector(".amap-edit");
    const keyRow = layer.querySelector(".amap-keyrow");
    const changeBtn = layer.querySelector(".amap-change");
    const tipEl = layer.querySelector(".amap-tip");
    const msg = layer.querySelector(".amap-msg");
    const btnsEl = layer.querySelector(".amap-btns");
    const say = (t, kind) => { msg.textContent = t; msg.className = "amap-msg " + (kind || ""); };
    let editing = false;

    function render() {
      const s = _amapState || {};
      const online = s.online !== false;
      const armed = !!(s.configured && s.enabled) && online;
      let line, cls;
      if (!online) {
        // ⚠️ 离线时**先解释清楚这是什么原因** —— 不然用户会以为是 key 坏了
        line = "🌐 离线模式 —— 高德现在用不了（打开顶栏的「联网」开关就会自动恢复）。" +
               (s.configured ? "key 还在，不用重输。" : "");
        cls = "";
      } else if (s.ok) {
        line = "✅ 配置成功，正在使用（" + (s.key_hint || "") + "）"; cls = "ok";
      } else if (armed) {
        line = "⚠️ 已配置但**当前不可用**：" + (s.message || "原因未知"); cls = "bad";
      } else if (s.configured) {
        line = "⏸ 已断开 —— **key 还留着**，点「连接」就能恢复（不用重新输入）"; cls = "";
      } else if (s.configured === false) {
        line = "未配置 —— 地图在用 OpenStreetMap（数据弱一些）"; cls = "";
      } else {
        line = "状态读取失败（后端没响应？）—— 可以点「更改 API」或「自动验证」重试"; cls = "bad";
      }
      stateEl.textContent = line;
      stateEl.className = "amap-state " + cls;

      // key 只读展示：有就显示完整 key（本地应用，方便核对）
      input.value = s.configured ? full : "";
      input.placeholder = s.configured ? "" : "（还没有配 key）";
      changeBtn.style.display = editing ? "none" : "";
      keyRow.style.display = editing ? "none" : "";
      editBox.style.display = editing ? "" : "none";
      tipEl.style.display = editing ? "none" : "";

      let html = '<button class="btn ghost" data-act="close">关闭</button>';
      if (editing) {
        html += '<button class="btn ghost" data-act="cancel">取消</button>' +
                '<button class="btn primary" data-act="save">验证并保存</button>';
      } else {
        // 「自动验证」：无视缓存，立刻真调一次高德（离线时没有意义，不显示）
        if (online && s.configured) {
          html += '<button class="btn ghost" data-act="verify">自动验证</button>';
        }
        if (s.configured) {
          html += '<button class="btn ' + (s.enabled ? "ghost" : "primary") +
                  '" data-act="toggle">' + (s.enabled ? "断开" : "连接") + '</button>';
        } else {
          html += '<button class="btn primary" data-act="change">填一个 key</button>';
        }
      }
      btnsEl.innerHTML = html;

      btnsEl.querySelector('[data-act="close"]').onclick = () => layer.remove();
      const c = btnsEl.querySelector('[data-act="cancel"]');
      if (c) c.onclick = () => { editing = false; say(""); render(); };
      const vf = btnsEl.querySelector('[data-act="verify"]');
      if (vf) vf.onclick = () => doVerify(vf);
      const t = btnsEl.querySelector('[data-act="toggle"]');
      if (t) t.onclick = () => doToggle();
      const ch = btnsEl.querySelector('[data-act="change"]');
      if (ch) ch.onclick = () => { editing = true; say(""); render(); newInput.focus(); };
      const sv = btnsEl.querySelector('[data-act="save"]');
      if (sv) sv.onclick = () => doSave();
      changeBtn.onclick = () => { editing = true; say(""); render(); newInput.focus(); };
    }

    async function doToggle() {
      const s = _amapState || {};
      const turnOn = !s.enabled;
      btnsEl.querySelectorAll("button").forEach((b) => { b.disabled = true; });
      say(turnOn ? "正在连接…" : "正在断开…", "");
      try {
        const r = await api("/api/map/amap_toggle", {
          method: "POST", body: JSON.stringify({ enabled: turnOn }) });
        if (r && r.ok) {
          _amapSelfAction = true;          // 这是我点的，别弹"key 用不了了"
          await refreshAmapState();
          say(r.message || (turnOn ? "已连接" : "已断开"), turnOn ? "ok" : "");
          showToast(turnOn ? "高德已连接" : "已断开高德（key 还留着）",
                    turnOn ? "ok" : "warn");
        } else {
          say((r && r.message) || "操作失败", "bad");
        }
      } catch (e) {
        say("连不上后端：" + String(e.message || e), "bad");
      } finally {
        btnsEl.querySelectorAll("button").forEach((b) => { b.disabled = false; });
        render();
      }
    }

    // 「自动验证」：无视后端缓存，**立刻真调一次高德**，把结论直接摆在面板上。
    // 为什么要这个按钮：key 会因为额度、控制台重置等原因不声不响失效，
    // 用户想"我确认一下现在到底通不通"时，不该只能等 15 分钟一次的自动复查。
    async function doVerify(btnEl) {
      if (btnEl) btnEl.disabled = true;
      say("正在连高德验证…（这一步会真的调一次高德接口）", "");
      try {
        const r = await api("/api/map/amap_status?force=1");
        _amapState = r;
        if (r && r.online === false) {
          say("现在是离线模式，没法验证 —— 先打开顶栏的「联网」开关。", "bad");
        } else if (r && r.ok) {
          say("✅ 验证通过：" + (r.message || "高德可以正常使用") +
              "\n（刚才实时查到：" + (r.key_hint || "") + "）", "ok");
          showToast("高德验证通过，一切正常", "ok");
        } else if (r && r.configured === false) {
          say("还没配高德 key —— 点「填一个 key」配一下。", "bad");
        } else {
          say("❌ 验证没通过：" + ((r && r.message) || "原因未知") +
              "\n（可以点「更改 API」换一个 key，或者先「断开」用回 OpenStreetMap）", "bad");
          showToast("高德验证没通过，看面板里的原因", "warn");
        }
      } catch (e) {
        say("验证请求失败：" + String(e.message || e), "bad");
      } finally {
        render();
      }
    }

    async function doSave() {
      const v = (newInput.value || "").trim();
      if (!v) { say("还没有填新的 key 呢。", "bad"); newInput.focus(); return; }
      const old = input.value || "";
      btnsEl.querySelectorAll("button").forEach((b) => { b.disabled = true; });
      say("正在连高德验证…（验证通过才会替换）", "");
      try {
        const r = await api("/api/map/amap_key", {
          method: "POST", body: JSON.stringify({ key: v }) });
        if (r && r.ok) {
          _amapSelfAction = true;
          const d = await api("/api/config").catch(() => null);
          full = String((((d || {}).config || {}).amap_key) || v);
          editing = false;
          newInput.value = "";
          await refreshAmapState();
          say(r.message || "已改用新的 key", "ok");
          showToast("高德 key 已更新", "ok");
        } else {
          // ⚠️ 失败时旧 key 必须原样不动 —— 把这句话说出来，用户才敢放心重试
          say(((r && r.message) || "验证失败") +
              "\n（原来的 key 没有被改动，还是 " + (old ? old.slice(0, 6) + "…" : "原来那个") + "）",
              "bad");
        }
      } catch (e) {
        say("连不上后端：" + String(e.message || e), "bad");
      } finally {
        btnsEl.querySelectorAll("button").forEach((b) => { b.disabled = false; });
        render();
      }
    }

    newInput.onkeydown = (e) => {
      if (e.key === "Enter") { const b = btnsEl.querySelector('[data-act="save"]'); if (b) b.click(); }
    };
    render();
  }
  // ---------- 采样参数（温度 / top-p）：拖动即生效 ----------
  // 为什么做成"滑条 + 建议值"而不是输入框：
  //   这两个参数**没有唯一正确答案**，用户需要的是"手感"（拖一下马上看效果）
  //   和一个锚点（建议值）。所以每条滑条旁边都标着建议值，点一下就能跳回去。
  //
  // ⚠️ 生效时机：后端每次 /api/chat 都会重新读 config（`cfg = config.load_config()`），
  //    所以**拖完立刻生效、不用重启** —— 这句话必须在界面上说明白，
  //    否则用户会以为"改了没反应"（这类误会以前在 num_ctx 上踩过）。
  const SAMPLE_META = {
    temperature: {
      name: "温度 temperature", min: 0, max: 2, step: 0.05, best: 0.6,
      less: "更严谨", more: "更发散",
      hint: "越高越发散：话更活、也更容易跑偏和胡编；越低越稳、越可复现。" +
            "思考型模型（Qwen3 这类）官方推荐 0.6 —— 写代码、要结论稳定时用 0.2~0.4，" +
            "头脑风暴可以 1.0~1.3；超过 1.5 基本就开始胡说八道了。",
    },
    top_p: {
      name: "采样范围 top-p", min: 0.1, max: 1, step: 0.01, best: 0.95,
      less: "更死板", more: "更野",
      hint: "只在「概率加起来到 top-p 的那一批词」里挑下一个词。0.95 既排掉长尾的胡话、" +
            "又保留一点灵活度；调到 1.0 连很离谱的词也会被选上（更野）；" +
            "低于 0.5 会变得死板，而且容易开始重复（能挑的词太少，来回绕）。",
    },
  };

  async function showSampling() {
    if (document.querySelector(".sample-layer")) return;      // 防重复弹层
    let cfg = {};
    try { cfg = ((await api("/api/config")) || {}).config || {}; } catch (e) { /* 读不到就用默认 */ }
    const cur = {};
    Object.keys(SAMPLE_META).forEach((k) => {
      const t = SAMPLE_META[k];
      const v = Number(cfg[k]);
      cur[k] = Number.isFinite(v) ? Math.min(t.max, Math.max(t.min, v)) : t.best;
    });

    const rowHtml = Object.keys(SAMPLE_META).map((k) => {
      const t = SAMPLE_META[k];
      // 建议刻度**按真实比例定位**（不是简单居中）——
      // 温度建议 0.6 落在 30% 处、top-p 建议 0.95 落在 94% 处，
      // 摆到真实位置上，"我现在偏左还是偏右"才一眼可见。
      const pct = ((t.best - t.min) / (t.max - t.min) * 100).toFixed(1);
      return '<div class="sample-row" data-key="' + k + '">' +
        '<div class="sample-head">' +
        '<span class="sample-name">' + t.name + '</span>' +
        '<span class="sample-right">' +
        '<b class="sample-val" data-key="' + k + '">' + cur[k].toFixed(2) + '</b>' +
        '<button type="button" class="sample-best" data-key="' + k + '" ' +
        'title="点一下跳回建议值">建议 ' + t.best + '</button>' +
        '</span></div>' +
        '<input class="sample-range" type="range" data-key="' + k + '" ' +
        'min="' + t.min + '" max="' + t.max + '" step="' + t.step + '" value="' + cur[k] + '" />' +
        '<div class="sample-scale"><span>' + t.less + ' ' + t.min + '</span>' +
        '<span class="sample-tick" style="left:' + pct + '%">▲ 建议 ' + t.best + '</span>' +
        '<span>' + t.max + ' ' + t.more + '</span></div>' +
        '<div class="sample-hint">' + t.hint + '</div>' +
        '</div>';
    }).join("");

    const layer = document.createElement("div");
    layer.className = "confirm-layer sample-layer";
    layer.innerHTML =
      '<div class="confirm-box sample-box">' +
      '<div class="confirm-title">🎛 采样参数</div>' +
      '<div class="sample-sub">拖动滑条 → <b>立刻生效，不用重启</b>（下一次提问就用新值）。' +
      '旁边标着<b>建议值</b>，点它可以直接跳回去。</div>' +
      rowHtml +
      '<div class="sample-msg"></div>' +
      '<div class="confirm-btns">' +
      '<button class="btn ghost sample-reset" type="button">恢复建议值</button>' +
      '<button class="btn primary sample-close" type="button">完成</button>' +
      '</div></div>';
    document.body.appendChild(layer);

    const msgEl = layer.querySelector(".sample-msg");
    const valEl = (k) => layer.querySelector('.sample-val[data-key="' + k + '"]');
    const rangeEl = (k) => layer.querySelector('.sample-range[data-key="' + k + '"]');

    // 数值离建议值远的时候标黄 —— 让"我是不是调歪了"一眼可见
    function paint(k) {
      const t = SAMPLE_META[k];
      const v = Number(rangeEl(k).value);
      valEl(k).textContent = v.toFixed(2);
      const far = Math.abs(v - t.best) > (t.max - t.min) * 0.18;
      valEl(k).classList.toggle("off", far);
    }

    // 拖动期间不刷请求：等停手 350ms 再存一次（否则一拖就是几十个 POST）
    const pending = {};
    let timer = null;
    async function flush() {
      const body = {};
      Object.keys(pending).forEach((k) => { body[k] = pending[k]; delete pending[k]; });
      if (!Object.keys(body).length) return;
      try {
        await api("/api/config", { method: "POST", body: JSON.stringify(body) });
        msgEl.textContent = "✅ 已保存：" + Object.entries(body)
          .map(([k, v]) => (SAMPLE_META[k] ? SAMPLE_META[k].name.split(" ")[0] : k) +
               " " + Number(v).toFixed(2)).join(" · ") + " —— 立即生效";
        msgEl.className = "sample-msg ok";
      } catch (e) {
        msgEl.textContent = "⚠ 保存失败：" + String(e.message || e);
        msgEl.className = "sample-msg err";
      }
    }
    function queue(k, v) {
      pending[k] = v;
      if (timer) clearTimeout(timer);
      timer = setTimeout(flush, 350);
    }
    function setVal(k, v, save) {
      rangeEl(k).value = v;
      paint(k);
      if (save) queue(k, v);
    }

    Object.keys(SAMPLE_META).forEach((k) => {
      paint(k);
      rangeEl(k).addEventListener("input", () => {
        paint(k);
        queue(k, Number(rangeEl(k).value));
      });
      layer.querySelector('.sample-best[data-key="' + k + '"]')
        .addEventListener("click", () => setVal(k, SAMPLE_META[k].best, true));
    });
    layer.querySelector(".sample-reset").addEventListener("click", () => {
      Object.keys(SAMPLE_META).forEach((k) => setVal(k, SAMPLE_META[k].best, false));
      queue("temperature", SAMPLE_META.temperature.best);
      pending.top_p = SAMPLE_META.top_p.best;
      if (timer) clearTimeout(timer);
      flush();
    });

    function close() { layer.remove(); }
    layer.querySelector(".sample-close").addEventListener("click", async () => {
      if (timer) clearTimeout(timer);
      await flush();                     // 关之前把没存完的补上，别丢改动
      close();
    });
    layer.addEventListener("click", (e) => { if (e.target === layer) close(); });
  }
  window.__showSampling = showSampling;

  window.__showAmapKey = showAmapKey;
  window.__makeMapCard = makeMapCard;      // 导出一下，方便排查"地图没画出来"

  // ---------- 站内下载：桌面壳里改走原生「另存为」 ----------
  // ⚠️ 这是用户实际报过的坑：桌面窗口是 WebView2，而 pywebview 的
  //    settings['ALLOW_DOWNLOADS'] **默认是 False** —— 后端在 DownloadStarting
  //    里直接 `args.Cancel = True`，把页面发起的所有下载**静默取消**。
  //    表现就是：点「点击下载」毫无反应，不报错、不提示，用户完全不知道成没成。
  //    （和「WebView2 不支持 window.prompt、静默返回 null」是同一类坑。）
  // 现在的做法：有 pywebview 桥就用它 —— 弹系统「另存为」、存到用户选的位置、
  // 再把结果如实说出来。浏览器里没有这个桥，照旧走浏览器的下载。
  function bridgeApi() {
    return (window.pywebview && window.pywebview.api) || null;
  }
  let savingNow = false;
  async function saveViaDesktop(url) {
    const api = bridgeApi();
    if (!api || typeof api.save_file !== "function") return false;
    // ⚠️ 防重入：手快点两下会**并发**发出多个保存请求，第 2 个抢不到系统对话框
    // → 立刻返回空 → 界面连着弹「已取消保存」，看起来就像"点了没用"（实测踩到：
    // 日志里 1 秒内三条「另存为：用户取消了」）。
    if (savingNow) {
      showToast("上一次保存还没结束，稍等一下再点", "warn");
      return true;
    }
    savingNow = true;
    try {
      const r = await api.save_file(url, "");
      if (r && r.ok) showToast("已保存：" + r.path, "ok");
      else if (r && r.cancelled) showToast("已取消保存（在「另存为」里选了取消）", "warn");
      else showToast("保存失败：" + ((r && r.error) || "未知原因"), "warn");
    } catch (e) {
      showToast("保存失败：" + String(e.message || e), "warn");
    } finally {
      savingNow = false;
    }
    return true;                       // true = 已经接管，别再走默认行为
  }
  // 点开一个路径 / 网址：交给后端用系统程序打开（浏览器里也能用）
  async function openTarget(target) {
    const s = String(target || "").trim();
    if (!s) return;
    try {
      const r = await fetch(fixApiUrl("/api/open_path"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: s }),
      });
      const j = await r.json().catch(() => ({}));
      if (j && j.ok) {
        if (j.opened === false && j.detail) showToast(j.detail, "warn");
        return;
      }
      showToast((j && j.detail) || ("打不开：" + s), "warn");
    } catch (err) {
      if (/^https?:\/\//i.test(s)) window.open(s, "_blank");
      else showToast("打开失败：" + String(err.message || err), "warn");
    }
  }
  window.__openTarget = openTarget;


  // 事件委托：回答里的下载/定位按钮是 innerHTML 塞进去的，逐个绑定不现实
  document.addEventListener("click", (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    // ①「在文件库中打开」：跳到生成文库并选中该文件
    const op = t.closest(".dl-open");
    if (op) {
      e.preventDefault();
      openInLibrary(op.getAttribute("data-rel") || "");
      return;
    }
    // ③ 路径 / 网址：点一下真的打开（后端调系统文件管理器 / 默认浏览器）
    const pl = t.closest(".path-link, a.ext-link");
    if (pl) {
      e.preventDefault();
      openTarget(pl.getAttribute("data-path") || pl.getAttribute("href") || "");
      return;
    }

    // ② 下载按钮：桌面壳里走原生「另存为」（否则会被 WebView2 静默吞掉）
    const a = t.closest("a.dl-link");
    if (!a) return;
    const url = fixApiUrl(a.getAttribute("href") || a.href || "");
    if (url.indexOf("/api/") !== 0) return;
    // 2026-12-19 用户报「点这个按钮没法直接打开」：Office 文档点一下 = 用本机
    // 程序直接打开（后端 os.startfile），不再走「另存为」/浏览器下载。
    const _relM = /[?&]rel=([^&]+)/.exec(url);
    let _rel = "";
    if (_relM) { try { _rel = decodeURIComponent(_relM[1]); } catch (e) { _rel = _relM[1]; } }
    if (_rel && /\.(docx?|xlsx?|pptx?)$/i.test(_rel)
        && window.__Artifacts && typeof window.__Artifacts.openWithSystem === "function") {
      e.preventDefault();
      window.__Artifacts.openWithSystem(_rel);
      return;
    }
    const api = bridgeApi();
    if (!api || typeof api.save_file !== "function") return;   // 浏览器：默认下载
    e.preventDefault();
    saveViaDesktop(url);
  });
  window.__saveViaDesktop = saveViaDesktop;       // 文库面板等处复用

  // 统一渲染入口（2026-11-09）：实时回答与历史回放都走这里。
  // 纯文本模式下只用 textContent（不可能少字）；格式化模式下渲染完做尾部核对，
  // 屏幕上找不到原文结尾就退回纯文本。
  function isPlainMode() {
    // 默认开着 markdown（收尾渲染一次），?plain=1 可切纯文本。
    // 安全网：渲染后逐字核对结尾，屏幕上找不到原文结尾就自动退回纯文本。
    try {
      if (window.__PLAIN_FORCE) return true;
      // 换新键：旧的 plain_answer 曾被"默认纯文本"写成 1，会挡住 markdown 恢复
      const v = localStorage.getItem("render_style");
      if (v) return v === "plain";
      // 旧的 plain_answer 曾被"默认纯文本"写成 1，不能再用它判断 —— 直接清掉
      try { localStorage.removeItem("plain_answer"); } catch (e) {}
      return false;                       // 默认：markdown
    } catch (e) { return false; }
  }

  // ★ 2026-11-16 空输出兜底：模型偶尔会返回空正文（或只有空白），
  //   以前直接把空串塞进气泡，用户看到的就是一个空气泡 / 只剩思考框的「归位」按钮。
  //   这里统一兜底成「当前已知 / 下一步要查」两行，并把这次空输出记为硬失败写 actlog。
  const EMPTY_FALLBACK = "当前已知：这一轮模型没有返回任何正文内容。\n下一步要查：请重试一次；若反复出现，检查模型是否被截断或工具调用后未收尾。";
  function isEmptyAnswer(text) {
    const s = String(text == null ? "" : text);
    // 去掉 markdown 装饰、空白、零宽字符后判断是否真的没内容
    return s.replace(/[\s\u200b\u200c\u200d\ufeff]/g, "").replace(/[*_`#>\-]/g, "").length === 0;
  }
  // 把「空输出」记为硬失败写进 actlog（后端 /api/actlog 支持 POST 追加）
  function logEmptyAnswer(userText) {
    try {
      const body = JSON.stringify({
        session_id: sessionId || "",
        name: "empty_answer",
        ok: false,
        result: "模型返回空正文",
        note: "用户输入：" + String(userText || "").slice(0, 80),
      });
      fetch("/api/actlog", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
      }).catch(() => { /* 记账失败不影响对话 */ });
    } catch (e) { /* 忽略 */ }
  }

  function renderFinal(bubble, text, userText, silent) {
    let raw = String(text == null ? "" : text);
    // ★ 空输出兜底：正文为空 → 换成可读的兜底文案，并记一次硬失败
    if (isEmptyAnswer(raw)) {
      raw = EMPTY_FALLBACK;
      if (!silent) logEmptyAnswer(userText);
    }
    if (isPlainMode()) {
      bubble.textContent = raw;
      bubble.style.whiteSpace = "pre-wrap";
      attachSpeak(bubble, raw);
      return;
    }
    try {
      // ★★ 2026-11-20 真凶（已用括号配对实测确认，不是猜的）：
      //   renderAnswerWithCode 是 doSend() 内部（7098 行起的 async 函数）的局部 const，
      //   而 renderFinal 定义在 IIFE 顶层（块链 [2]）—— 它**根本看不见** doSend 里的局部函数。
      //   于是任何带 ``` 的回复都必然抛 ReferenceError → 被下面的 catch 兜成 textContent=raw：
      //   表格变一行竖线、viz 变一段 JSON、行内代码和 **加粗** 也全丢。
      //   这正是用户反复报的「markdown 没激活 / 卡片里没有图表」。
      //   修法：三级解析 —— 作用域内优先 → window 暴露（doSend 里赋值）→ mdToHtml 兜底。
      let _rac = null;
      try { if (typeof renderAnswerWithCode === "function") _rac = renderAnswerWithCode; } catch (e0) { _rac = null; }
      if (!_rac && typeof window.__renderAnswerWithCode === "function") _rac = window.__renderAnswerWithCode;
      if (raw.indexOf("```") >= 0) {
        if (_rac) _rac(bubble, raw, userText || "");
        else bubble.innerHTML = mdToHtml(raw);     // mdToHtml 自带围栏/表格/图表渲染
      } else {
        renderAnswerLinks(bubble, raw);
      }
    } catch (e) {
      // 兜底也换掉：原来直接 textContent=raw 等于放弃 markdown。现在先试 mdToHtml。
      try { bubble.innerHTML = mdToHtml(raw); }
      catch (e2) { bubble.textContent = raw; bubble.style.whiteSpace = "pre-wrap"; }
      attachSpeak(bubble, raw);
      return;
    }
    try {
      // ★ 2026-11-20 用户报「markdown 格式没有激活 / 卡片里没有图表」的**真凶**就在这：
      //   这项「结尾是否还在」的兜底是给纯文本流式用的。一旦回复里有 ``` 围栏，
      //   围栏内容（JSON / 代码）会被渲染成图表卡或代码卡，innerText 里根本不存在
      //   那段原文 → wantTail 永远匹配不上 → 整条回复被打回 textContent 纯文本，
      //   于是表格变成一行竖线、图表变成一段 JSON，看着就像「markdown 没生效」。
      //   所以：只要正文里有围栏，就跳过这项检查（渲染失败另有 try/catch 兜底）。
      if (raw.indexOf("```") < 0) {
        const wantTail = raw.replace(/\*\*|`|^\s*[-*]\s+/gm, "").trim().slice(-24)
                            .replace(/\s+/g, "");
        const shown = (bubble.innerText || "").replace(/\s+/g, "");
        if (wantTail && shown && !shown.includes(wantTail)) {
          console.warn("[stream] 渲染丢了结尾，退回纯文本：", JSON.stringify(wantTail));
          bubble.textContent = raw;
          bubble.style.whiteSpace = "pre-wrap";
        }
      }
    } catch (e) { /* 忽略 */ }
    // 画布即对话：多模态结果（文字 + 图片/文件/表格/网页）再挂一层可圈选卡片画布。
    // 纯文字回复不会进这里（canvasCardsOf 返回空），观感与原来完全一致。
    try { mountCanvasFor(bubble, raw); } catch (e) { /* 画布失败不影响正文 */ }
  }

  // ---------- 朗读（TTS）----------
  // 每条助手回答末尾一个 🔊：点了合成并播放。
  //   · 音色 / 语速存 localStorage；右键 🔊 弹小菜单换（含离线兜底那个）
  //   · 后端 /api/tts/synth 对长文要几十秒 → 按钮先 ⏳ 再 ⏹，有反馈不装死
  //   · 按钮必须挂在 bubble.innerHTML 渲染**之后**，否则会被冲掉（见 renderFinal）
  let _ttsAudio = null;
  const TTS_VOICES = [
    ["zh-CN-XiaoxiaoNeural", "晓晓 · 女 · 通用"],
    ["zh-CN-YunxiNeural", "云希 · 男 · 年轻"],
    ["zh-CN-YunjianNeural", "云健 · 男 · 解说"],
    ["zh-CN-YunyangNeural", "云扬 · 男 · 播音"],
    ["sapi:Microsoft Huihui Desktop", "慧慧 · 离线兜底"],
  ];
  function ttsVoice() {
    try { return localStorage.getItem("tts_voice") || TTS_VOICES[0][0]; }
    catch (e) { return TTS_VOICES[0][0]; }
  }
  function ttsRate() {
    try { return parseInt(localStorage.getItem("tts_rate") || "0", 10) || 0; }
    catch (e) { return 0; }
  }
  // 情感预设：后端用「语速+音高+音量」组合近似，不是真正的情感合成
  const TTS_STYLES = [
    ["neutral", "自然"], ["cheerful", "愉悦"], ["gentle", "温柔"],
    ["serious", "严肃"], ["sad", "低沉"], ["news", "播报"], ["excited", "激动"],
  ];
  function ttsStyle() {
    try { return localStorage.getItem("tts_style") || "neutral"; }
    catch (e) { return "neutral"; }
  }
  function ttsPitch() {
    try { return parseInt(localStorage.getItem("tts_pitch") || "0", 10) || 0; }
    catch (e) { return 0; }
  }
  function attachSpeak(bubble, text) {
    const raw = String(text == null ? "" : text).trim();
    if (!bubble || raw.length < 2) return;
    const old = bubble.querySelector(".tts-btn");
    if (old) old.remove();
    const b = document.createElement("button");
    b.type = "button";
    b.className = "tts-btn";
    b.textContent = "🔊";
    b.title = "朗读这段（右键换音色 / 语速）";
    b.onclick = (e) => { e.stopPropagation(); ttsPlay(raw, b); };
    b.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); pickVoice(b); };
    bubble.appendChild(b);
  }
  async function ttsPlay(text, btn) {
    if (_ttsAudio) { try { _ttsAudio.pause(); } catch (e) { /* ignore */ } _ttsAudio = null; }
    const orig = btn.onclick;
    btn.textContent = "⏳";
    btn.disabled = true;
    try {
      const r = await api("/api/tts/synth", {
        method: "POST",
        body: JSON.stringify({ text, voice: ttsVoice(), rate: ttsRate(),
                               pitch: ttsPitch(), style: ttsStyle() }),
      });
      if (!r || !r.ok) throw new Error((r && r.error) || "合成失败");
      const a = new Audio(r.url);
      _ttsAudio = a;
      btn.disabled = false;
      btn.textContent = "⏹";
      btn.onclick = (e) => {
        e.stopPropagation();
        try { a.pause(); } catch (err) { /* ignore */ }
        btn.textContent = "🔊";
        btn.onclick = orig;
      };
      a.onended = () => { btn.textContent = "🔊"; btn.onclick = orig; };
      a.onerror = () => {
        btn.textContent = "🔊"; btn.onclick = orig;
        showToast("播放失败", "warn");
      };
      await a.play();
      if (r.warnings && r.warnings.length) showToast(r.warnings.join("；"), "warn");
    } catch (e) {
      btn.textContent = "🔊";
      btn.disabled = false;
      showToast("朗读失败：" + String((e && e.message) || e), "warn");
    }
  }
  function pickVoice(anchor) {
    document.querySelectorAll(".tts-menu").forEach((n) => n.remove());
    const menu = document.createElement("div");
    menu.className = "tts-menu";
    const cur = ttsVoice();
    TTS_VOICES.forEach((pair) => {
      const id = pair[0], label = pair[1];
      const it = document.createElement("button");
      it.type = "button";
      it.className = "tts-menu-item" + (id === cur ? " on" : "");
      it.textContent = label;
      it.onclick = () => {
        try { localStorage.setItem("tts_voice", id); } catch (e) { /* ignore */ }
        menu.remove();
        showToast("朗读音色：" + label, "ok");
      };
      menu.appendChild(it);
    });
    const rateRow = document.createElement("div");
    rateRow.className = "tts-menu-rate";
    const tag = document.createElement("span");
    tag.textContent = "语速";
    rateRow.appendChild(tag);
    [-15, 0, 15].forEach((v) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "tts-menu-item" + (v === ttsRate() ? " on" : "");
      b.textContent = v > 0 ? "+" + v + "%" : (v === 0 ? "原速" : v + "%");
      b.onclick = () => {
        try { localStorage.setItem("tts_rate", String(v)); } catch (e) { /* ignore */ }
        rateRow.querySelectorAll(".tts-menu-item").forEach((n) => n.classList.remove("on"));
        b.classList.add("on");
      };
      rateRow.appendChild(b);
    });
    menu.appendChild(rateRow);

    // 情感（用 rate/pitch/volume 组合近似，不是真情感合成）
    const stRow = document.createElement("div");
    stRow.className = "tts-menu-rate";
    const stTag = document.createElement("span");
    stTag.textContent = "情感";
    stRow.appendChild(stTag);
    TTS_STYLES.forEach((pair) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "tts-menu-item" + (pair[0] === ttsStyle() ? " on" : "");
      b.textContent = pair[1];
      b.onclick = () => {
        try { localStorage.setItem("tts_style", pair[0]); } catch (e) { /* ignore */ }
        stRow.querySelectorAll(".tts-menu-item").forEach((n) => n.classList.remove("on"));
        b.classList.add("on");
      };
      stRow.appendChild(b);
    });
    menu.appendChild(stRow);

    // 音高
    const piRow = document.createElement("div");
    piRow.className = "tts-menu-rate";
    const piTag = document.createElement("span");
    piTag.textContent = "音高";
    piRow.appendChild(piTag);
    [-12, 0, 12].forEach((v) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "tts-menu-item" + (v === ttsPitch() ? " on" : "");
      b.textContent = v > 0 ? "+" + v + "Hz" : (v === 0 ? "原调" : v + "Hz");
      b.onclick = () => {
        try { localStorage.setItem("tts_pitch", String(v)); } catch (e) { /* ignore */ }
        piRow.querySelectorAll(".tts-menu-item").forEach((n) => n.classList.remove("on"));
        b.classList.add("on");
      };
      piRow.appendChild(b);
    });
    menu.appendChild(piRow);

    document.body.appendChild(menu);
    const r = anchor.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 220)) + "px";
    menu.style.top = Math.min(r.bottom + 6, window.innerHeight - 330) + "px";
    setTimeout(() => {
      const off = (ev) => {
        if (!menu.contains(ev.target)) {
          menu.remove();
          document.removeEventListener("mousedown", off);
        }
      };
      document.addEventListener("mousedown", off);
    }, 0);
  }

  function addMsg(role, text) {
    const el = document.createElement("div");
    el.className = "msg " + role;
    el.innerHTML = `<div class="bubble"></div>`;
    // 助手的历史回答也走一遍链接渲染 —— 否则程序重启后恢复出来的对话里，
    // 之前给过的下载链接又变回不能点的纯文本了（实测踩到）。
    if (role === "assistant") renderFinal(el.querySelector(".bubble"), text, "", true);
    else el.querySelector(".bubble").textContent = text;
    messagesEl.appendChild(el);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return el;
  }
  async function api(path, opts = {}) {
    const r = await fetch(path, Object.assign({
      headers: { "Content-Type": "application/json" }
    }, opts));
    const t = await r.text();
    let data;
    try { data = JSON.parse(t); } catch { data = { raw: t }; }
    // ⚠️ 必须检查状态码。不检查的话，后端返回 400 / 500 时会把
    // `{detail: "已存在同名文件：xxx"}` 当成正常结果交给调用方，
    // 界面就会出现「已复制为：undefined」这种**把失败当成功**的提示 ——
    // 用户以为成了，其实什么都没做（实测踩到，这是最坑的一类 bug）。
    if (!r.ok) {
      const m = (data && (data.detail || data.error || data.message)) || ("HTTP " + r.status);
      const err = new Error(typeof m === "string" ? m : JSON.stringify(m));
      err.status = r.status;
      throw err;
    }
    return data;
  }

  // ---------- 状态检测 ----------
  // 「模型版本 + 参数大小」**一律从后端现读**（后端再去问 Ollama 的 /api/tags），
  // 前端一个模型名都不写死 —— 用户 2026-09-26 明确要求：
  // 界面显示的模型版本与参数大小要跟着最新的走（换模型后自动变，不用改前端）。
  function fmtModel(info) {
    if (!info) return "";
    // 名 · 参数量 · 量化档 · 体积，缺哪个就跳哪个（别显示成 "· · ·"）
    return [info.name, info.parameter_size, info.quantization_level, info.size_text]
      .filter((x) => x && String(x).trim()).join(" · ");
  }
  // 家族名 → 好看的大写写法（deepseek → DeepSeek，而不是 Deepseek）
  const MODEL_BRANDS = {
    qwen: "Qwen", deepseek: "DeepSeek", llama: "Llama", gemma: "Gemma",
    glm: "GLM", mistral: "Mistral", phi: "Phi",
  };

  async function refreshHealth() {
    try {
      // ★ 2026-11-08：状态卡片**跟随前端当前选用的模型**，不再固定显示 config 的默认值。
      //   用户要求：「选用什么模型就显示什么模型的状态，检验也是一样」。
      const selEl = document.querySelector("#modelSelect");
      const prov = selEl ? selEl.value : "auto";
      const isDS = prov.indexOf("deepseek") === 0;
      const dot = $("#statusDot"), t = $("#statusTitle"), det = $("#statusDetail");
      const mi = $("#modelInfo");
      const bs = $("#brandSub");

      if (isDS) {
        // ===== DeepSeek 云端模式：不查本地 Ollama（没意义）=====
        const saved = localStorage.getItem("ds_api_key") || "";
        let label = "DeepSeek";
        try { label = selEl.options[selEl.selectedIndex].text.replace(/^\S+\s*/, ""); } catch {}
        dot.className = "dot" + (saved ? " on" : " off");
        t.textContent = saved ? "DeepSeek 云端模式" : "DeepSeek 未配置 Key";
        det.textContent = saved ? "不占显存 · 走云端 API" : "点右上角 🔑 填入 API Key";
        if (mi) {
          mi.textContent = "当前 " + label + (saved
            ? " · 工具调度：function calling（41 个工具）"
            : "（缺 Key，无法调用）");
          mi.title = mi.textContent;
        }
        if (bs) bs.textContent = "DeepSeek 智能体 · 云端推理";
        return;
      }

      // ===== 本地模式（原有逻辑）=====
      const d = await api("/api/health");

      // 本地模式可能指定了具体模型（modelSelect 的值就是模型名）
      const wantModel = prov === "auto" ? "" : prov;
      const inst = Array.isArray(d.installed) ? d.installed : [];
      const has = (n) => !!n && (inst.indexOf(n) >= 0 || inst.indexOf(n + ":latest") >= 0);
      // ⚠️ 不能用 d.model === wantModel 判断：d.model 是 config 的默认模型，
      //    下拉选了 8B 时两者不等，会被误判成"模型未下载"。要查**已安装清单**。
      const ready = wantModel ? (d.online && has(wantModel)) : !!d.model_ready;
      const shown = wantModel || d.model || "默认模型";

      if (d.model_channel === "cloud" && !wantModel) {
        // 默认模型被配成云端（走 API）：本地 Ollama 查不到它是正常的，别说"请下载"
        dot.className = "dot" + (d.model_ready ? " on" : " off");
        t.textContent = d.model_ready ? "默认模型走云端" : "云端 Key 未配置";
        det.textContent = d.model_ready ? shown + " · 不占本地显存" : "点右上角 🔑 填入 API Key";
      } else if (d.online) {
        dot.className = "dot" + (ready ? " on" : " off");
        t.textContent = ready ? "模型就绪（离线）" : "Ollama 在线，模型未下载";
        det.textContent = ready ? shown + " · 智能体已就绪" : "缺少 " + shown + "，请下载";
      } else {
        dot.className = "dot off";
        t.textContent = "Ollama 未运行";
        det.textContent = "请先启动 ollama serve";
      }

      if (mi) {
        // ⚠️ 区分两种"没有信息"：**连不上** vs **真的没下载**。
        const online = d.online !== false;
        const bits = [];
        if (wantModel) {
          // 用户在下拉里明确选了模型 —— 状态只讲这一个
          bits.push("已选 " + wantModel + (ready ? "" : (online ? "（未下载）" : "（Ollama 未运行）")));
        } else {
          const main = fmtModel(d.model_info);
          if (main) bits.push("对话 " + main);
          else if (d.model) {
            // 云端模型本来就不在本地清单里，不能说"未下载"
            const cloudMain = d.model_channel === "cloud";
            bits.push("对话 " + d.model
                      + (cloudMain ? (d.model_ready ? "（云端）" : "（云端·缺 Key）")
                                   : (online ? "（未下载）" : "")));
          }
        }
        if (d.code_model) {
          // 云端代码模型没有本地体积信息，fmtModel 会返回空串 —— 回落到模型名
          const codeCloud = d.code_model_channel === "cloud";
          if (d.code_model_ready) {
            bits.push("代码 " + (fmtModel(d.code_model_info) || d.code_model)
                      + (codeCloud ? "（云端）" : ""));
          } else {
            bits.push("代码 " + d.code_model + (online ? "（未下载，暂用默认模型）" : ""));
          }
        }
        mi.textContent = bits.join(" · ");
        mi.title = bits.join("\n");
      }

      if (bs) {
        const nm = String(wantModel || d.model || "").toLowerCase();
        const fam = String((wantModel ? "" : (d.model_info && d.model_info.family)) || "").toLowerCase();
        let brand = "";
        for (const k of Object.keys(MODEL_BRANDS)) {
          if (nm.includes(k) || fam.includes(k)) { brand = MODEL_BRANDS[k]; break; }
        }
        bs.textContent = (brand ? brand + " " : "本地") + "智能体 · 数据不出机";
      }
    } catch { /* 后端未就绪时忽略 */ }
  }

  // ---------- 顶部正上方的能力开关（极简，仅开关）----------
  async function loadToggles() {
    try {
      const d = await api("/api/config");
      const c = d.config;
      document.querySelectorAll(".pill[data-cfg]").forEach((p) => {
        const key = p.dataset.cfg;
        // 这两个开关默认开：配置里缺这个键时按「开」显示（不能显示成关）
        const on = (key === "memory_enabled" || key === "collab_enabled")
          ? c[key] !== false : !!c[key];
        p.classList.toggle("on", on);
      });
      // 协同三态（2026-12-24）：按 collab_enabled + collab_mode 还原初始态。
      //   collab_enabled=false → 关；collab_enabled=true + collab_mode="eco" → 省钱；其余（含缺键）→ 满血
      setCollabState(c.collab_enabled === false ? "off" : (c.collab_mode === "eco" ? "eco" : "full"));
      // 询问模式：二选一，不是开关（见 index.html 里为什么不加 data-cfg）
      setAskMode(c.ask_mode === "deep" ? "deep" : "quick");
      // 若联网模式已开启，顺带校验当前网络（断网时给出提示）
      if (c.web_enabled) {
        const net = await checkNetwork();
        if (!net.online) showToast("电脑未连接网络，联网搜索将不可用", "warn");
      }
    } catch {}
  }
  // ---------- 询问方式：快速了解 / 深度询问 ----------
  // 用户 2026-09-22：
  //   · 两种模式的区别只在"问到什么程度就动手"，**两种模式都不限制问题个数**
  //     （后端 ask_mode 注入系统提示，见 main.py 的 _ask_mode_line）；
  //   · 前端原来并排两个按钮，要求**合并成一个「询问方式」按钮**，
  //     并把当前选择直接显示在按钮上。
  const ASK_MODES = {
    quick: {
      name: "快速",
      full: "快速了解",
      desc: "只问最关键的 1~3 个问题，拿到基本信息就开工；"
          + "剩下的按最合理的默认做，并在结果里说明替你假设了什么。",
    },
    deep: {
      name: "深度",
      full: "深度询问",
      desc: "问题个数不限、可以分多轮，把关键信息问透再动手。"
          + "想做的东西越复杂，越建议用这个。",
    },
  };
  let askMode = "quick";                       // 当前选择（唯一事实来源）

  function askModeLabel() {
    return (askMode === "deep" ? "深度问" : "快速问");
  }
  function setAskMode(mode) {
    askMode = ASK_MODES[mode] ? mode : "quick";
    const b = document.getElementById("askModeBtn");
    if (b) {
      b.textContent = askModeLabel();
      // 紧凑标签（「快速问」）肉眼看够，但读屏软件需要完整说法；
      // 同时让「询问方式：快速 / 深度」这个全称在 DOM 里真实存在（前端断言查它）。
      b.setAttribute("aria-label", "询问方式：" + (askMode === "deep" ? "深度" : "快速"));
      // 深度模式给个视觉标记（开着 accent 色），一眼能看出不是默认档
      b.classList.toggle("on", askMode === "deep");
    }
  }
  async function saveAskMode(mode) {
    setAskMode(mode);
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ ask_mode: askMode }) });
      showToast(askMode === "deep"
        ? "已切到「深度询问」：模型会把关键信息问透再动手"
        : "已切到「快速了解」：模型只问最关键的几条", "ok");
    } catch (e) {
      showToast("切换失败：" + String(e.message || e), "warn");
    }
  }
  // 点按钮 → 弹一个小面板二选一（不新开页面、不占顶栏宽度）
  function showAskModePicker() {
    if (document.querySelector(".askmode-layer")) return;      // 防重复弹层
    const layer = document.createElement("div");
    layer.className = "confirm-layer askmode-layer";
    const opts = Object.keys(ASK_MODES).map((k) => {
      const m = ASK_MODES[k];
      const on = k === askMode;
      return '<button type="button" class="askmode-opt' + (on ? " on" : "") +
        '" data-mode="' + k + '">' +
        '<span class="askmode-mark">' + (on ? "●" : "○") + "</span>" +
        '<span class="askmode-text"><b>' + m.full + "</b><em>" + m.desc + "</em></span>" +
        "</button>";
    }).join("");
    layer.innerHTML =
      '<div class="confirm-box askmode-box">' +
      '<div class="confirm-title">💬 询问方式</div>' +
      '<div class="sample-sub">决定模型在<b>动手之前</b>会问你多少问题。' +
      '随时可以换，<b>下一次提问就生效</b>。</div>' +
      opts +
      '<div class="confirm-btns">' +
      '<button class="btn primary askmode-close" type="button">完成</button>' +
      "</div></div>";
    document.body.appendChild(layer);

    const close = () => layer.remove();
    layer.querySelector(".askmode-close").onclick = close;
    layer.addEventListener("click", (e) => {
      if (e.target === layer) close();          // 点遮罩关闭
    });
    layer.querySelectorAll(".askmode-opt").forEach((btn) => {
      btn.onclick = async () => {
        await saveAskMode(btn.dataset.mode);
        close();
      };
    });
  }
  document.getElementById("askModeBtn") &&
    (document.getElementById("askModeBtn").onclick = showAskModePicker);
  window.__showAskMode = showAskModePicker;
  async function saveToggles() {
    const body = {
      memory_enabled: $('.pill[data-cfg="memory_enabled"]').classList.contains("on"),
      // 2026-12-24：协同三态 —— 事实来源是 collabState（pill 已去掉 data-cfg，不能再从 DOM 反推）
      collab_enabled: collabState !== "off",
      collab_mode: collabState === "eco" ? "eco" : "full",
      rag_enabled: $('.pill[data-cfg="rag_enabled"]').classList.contains("on"),
      web_enabled: $('.pill[data-cfg="web_enabled"]').classList.contains("on"),
      // 2026-11-21：局域网访问（绑 0.0.0.0）。后端只认 DEFAULT_CONFIG 里的键，
      // 这个键已加进 config.DEFAULT_CONFIG，改完要重启程序才生效（见 run.py）。
      allow_lan: $('.pill[data-cfg="allow_lan"]').classList.contains("on"),
      auto_memorize: $('.pill[data-cfg="auto_memorize"]').classList.contains("on"),
      code_auto_route: $('.pill[data-cfg="code_auto_route"]').classList.contains("on"),
      code_exec_enabled: $('.pill[data-cfg="code_exec_enabled"]').classList.contains("on"),
      // 【脚本申请】2026-12-31：开着=跑脚本前弹窗问，关掉=不弹窗直接执行
      script_ask_enabled: $('.pill[data-cfg="script_ask_enabled"]').classList.contains("on"),
      // ⚠️ 带上询问方式：否则用户改完模式、再点任意开关时，
      //    保存的 body 里没有 ask_mode —— 后端只 merge 传了的键，本身不会丢，
      //    但两处状态容易不同步（这里显式带上，前端为准）。
      //    合并成一个按钮后，模式的唯一事实来源是 `askMode` 变量（不再从 DOM 反推）。
      ask_mode: askMode,
    };
    await api("/api/config", { method: "POST", body: JSON.stringify(body) });
  }
  // 检测本机是否已连接互联网（开启「联网」前的前置校验）
  async function checkNetwork() {
    try {
      const r = await fetch("/api/net/check");
      return await r.json();
    } catch (e) {
      return { online: false, error: String(e) };
    }
  }

  // ⚠️ 只给**真正的开关**（带 data-cfg 的）绑开关逻辑。
  // 顶栏的「高德 key」按钮借用了 .pill 的外观，如果这里选 ".pill" 会把它一起抓进来，
  // `p.onclick = ...` 会**覆盖掉它自己的点击处理**，表现就是"按钮点了完全没反应"。
  // 加 [data-cfg] 限定就好。顶栏以后再加按钮，记得同样别让它被这条规则吃掉。
  document.querySelectorAll(".pill[data-cfg]").forEach((p) => {
    p.onclick = async () => {
      const key = p.dataset.cfg;
      const turningOn = !p.classList.contains("on");

      // 开启「联网」前先校验电脑是否联网：未联网则提示，且开关保持原状不变亮
      if (key === "web_enabled" && turningOn) {
        p.classList.add("checking");
        const net = await checkNetwork();
        p.classList.remove("checking");
        if (!net.online) {
          showToast("电脑未连接网络", "warn");
          return;
        }
      }

      p.classList.toggle("on");
      await saveToggles();
      if (key === "web_enabled") {
        const on = p.classList.contains("on");
        showToast(on ? "已开启联网模式" : "已关闭联网模式", on ? "ok" : "");
        // ⚠️ 联网开关一变，高德**还能不能用**这件事就立刻变了 ——
        //    必须**马上**同步地图按钮，等 45 秒轮询是不行的：
        //    实测用户关了联网后按钮还亮着，非要点它一下才变暗，
        //    看着就像"这个按钮坏了"。
        //    关掉时不必重新验证（离线必然用不了）；打开时要 force 一次，
        //    真确认 key 还好使，没问题才重新亮起。
        //    （app.js 整个包在一个 IIFE 里，直接调即可。）
        await refreshAmapState(on);
      }
      // 开启"本地算代码"是**有风险的操作**，必须明确说清而不是默默打开
      if (key === "code_exec_enabled" && p.classList.contains("on")) {
        showToast("已开启：模型写的 Python 会在你电脑上真实执行（临时目录 + 时限，会拦截删除/联网类操作）", "warn");
      }
      // 【脚本申请】2026-12-31 用户要求：开着 = 跑脚本前先弹窗问；关掉 = 不弹窗直接执行
      if (key === "script_ask_enabled") {
        const _sa = p.classList.contains("on");
        showToast(_sa ? "已开启「脚本申请」：跑脚本前会先弹窗问你"
                      : "已关闭「脚本申请」：跑脚本不再弹窗，直接执行", _sa ? "ok" : "warn");
      }
      // 【协同】三态开关不在这里：pill 已去掉 data-cfg，改由 #collabPill 自己的 onclick
      //   （setCollabState 那一段）处理，避免和这套布尔逻辑重复触发。
      // 局域网访问：绑定只发生在启动那一刻，必须明确告诉用户「重启才生效」，
      //   否则他会以为点了没反应（这正是上一版被误判成"功能坏了"的那类体验）
      if (key === "allow_lan") {
        const on = p.classList.contains("on");
        showToast(on ? "已允许局域网访问 —— 重启程序后生效（同一 WiFi 的手机可打开）"
                     : "已关闭局域网访问 —— 重启程序后生效（只留本机）", on ? "warn" : "");
      }
      // 开了代码模型但本机没装时，别让用户以为坏了
      if (key === "code_auto_route" && p.classList.contains("on")) {
        try {
          const r = await fetch("/api/models");
          const d = await r.json();
          const names = (d.models || []).map((m) => m.name || "");
          const cfg = (await (await fetch("/api/config")).json()).config || {};
          const want = cfg.code_model || "";
          if (want && !names.some((n) => n === want || n.split(":")[0] === want.split(":")[0])) {
            showToast(`本机还没下载 ${want}，现在仍用默认模型；下载后会自动生效`, "warn");
          }
        } catch (e) {}
      }
    };
  });

  // ---------- 【协同】三态循环开关（2026-12-24 用户要求：两套机制前端随意切换） ----------
  // 点一下循环： 关 → 满血 → 省钱 → 关
  //   · 关   = collab_enabled:false（只能主智能体自己干）
  //   · 满血 = collab_enabled:true + collab_mode:"full"（监督员 / 质检员 / 中层领导全套照旧）
  //   · 省钱 = collab_enabled:true + collab_mode:"eco"（质检由主智能体自己审，不派监督员 / 质检员 / 中层领导）
  // ⚠️ 这个 pill 在 index.html 里**故意没加 data-cfg**，所以 .pill[data-cfg] 那套布尔逻辑碰不到它；
  //   点击只走这里一套（避免重复触发）。事实来源是下面的 collabState，不再从 DOM 反推。
  const COLLAB_STATES = {
    off:  { name: "关",   label: "协同·关",   cfg: { collab_enabled: false, collab_mode: "full" },
            toast: "已关闭协同：只能主智能体自己干，不再调用子智能体", tone: "" },
    full: { name: "满血", label: "协同·满血", cfg: { collab_enabled: true, collab_mode: "full" },
            toast: "已切到满血版协同：监督员 / 质检员 / 中层领导全套照旧", tone: "ok" },
    eco:  { name: "省钱", label: "协同·省钱", cfg: { collab_enabled: true, collab_mode: "eco" },
            toast: "已切到省钱版协同：质检由主智能体自己审，不派监督员 / 质检员", tone: "ok" },
  };
  const COLLAB_CYCLE = ["off", "full", "eco"];   // 点一下往前跳一格
  let collabState = "full";
  function setCollabState(s) {
    collabState = COLLAB_STATES[s] ? s : "full";
    const p = document.getElementById("collabPill");
    if (!p) return;
    const m = COLLAB_STATES[collabState];
    let t = p.querySelector(".collab-txt");     // 只改文字，别把 <i class="sw"> 小圆点覆盖掉
    if (!t) {
      t = document.createElement("span");
      t.className = "collab-txt";
      p.appendChild(t);
    }
    t.textContent = m.label;
    p.classList.toggle("on", collabState !== "off");
    p.title = "协同模式：" + m.name + "（点一下切换：关 → 满血 → 省钱 → 关）";
  }
  (function bindCollabPill() {
    const p = document.getElementById("collabPill");
    if (!p) return;
    p.onclick = async () => {
      const next = COLLAB_CYCLE[(COLLAB_CYCLE.indexOf(collabState) + 1) % COLLAB_CYCLE.length];
      setCollabState(next);                     // 先变样子，点下去立刻有反馈
      try {
        await api("/api/config", { method: "POST", body: JSON.stringify(COLLAB_STATES[next].cfg) });
        showToast(COLLAB_STATES[next].toast, COLLAB_STATES[next].tone);
      } catch (e) {
        showToast("协同切换失败：" + String((e && e.message) || e), "warn");
      }
    };
  })();
  setCollabState("full");

  // 模型**全自动选择** —— 一律走后端的按轮路由，前端不做手动指定。
  // （曾经加过手动下拉，用户反馈"手动太麻烦了"，已移除。
  //   后端的 ChatRequest.model 覆盖能力保留着，随时能再挂上来。）

  // ---------- 主题切换（2026-11-08） ----------
  // 用户要求：「深色太难看，改成深色 + 白色两种模式可以来回自主切换」。
  // 颜色全在 style.css 的 :root / html[data-theme="light"] 里，这里只负责切属性 + 记住选择。
  // 首屏那份内联脚本（index.html <head>）用的是同一个 key，所以刷新不会闪。
  const THEME_KEY = "ui_theme";
  function applyTheme(theme) {
    const t = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", t);
    const btn = $("#themeBtn");
    if (btn) {
      // 图标表示「点一下会变成什么」：深色时显示 ☀️，浅色时显示 🌙
      btn.textContent = t === "light" ? "🌙" : "☀️";
      btn.title = t === "light" ? "当前：浅色 —— 点击切到深色" : "当前：深色 —— 点击切到浅色";
    }
    try { localStorage.setItem(THEME_KEY, t); } catch (e) {}
  }
  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }
  // 初始化：沿用 <head> 里已经定好的值（它已经处理过 localStorage 与系统偏好）
  applyTheme(currentTheme());
  const themeBtnEl = $("#themeBtn");
  if (themeBtnEl) {
    themeBtnEl.onclick = () => {
      applyTheme(currentTheme() === "light" ? "dark" : "light");
    };
  }
  // 用户没手动选过时，跟随系统主题变化
  try {
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const onSysChange = (e) => {
      let saved = null;
      try { saved = localStorage.getItem(THEME_KEY); } catch (err) {}
      if (!saved) applyTheme(e.matches ? "light" : "dark");
    };
    if (mq.addEventListener) mq.addEventListener("change", onSysChange);
    else if (mq.addListener) mq.addListener(onSysChange);
  } catch (e) {}

  // ---------- 事件 ----------
  // 手机端侧栏（抽屉）开合：抽屉会盖住顶栏的 ☰，所以必须另有入口能关掉（2026-11-09）
  const _sbEl = () => document.querySelector("#sidebar");
  const _maskEl = () => document.querySelector("#sbMask");
  const openSidebar = () => {
    const el = _sbEl(); if (!el) return;
    el.classList.remove("hidden");
    const m = _maskEl(); if (m) m.hidden = false;
  };
  const closeSidebar = () => {
    const el = _sbEl(); if (!el) return;
    el.classList.add("hidden");
    const m = _maskEl(); if (m) m.hidden = true;
  };
  window.__openSidebar = openSidebar;
  window.__closeSidebar = closeSidebar;

  // 2026-11-13 用户要求：去掉「智能体对话」旁的 ☰ 单钮，改由侧栏 logo 本身
  // 折叠整条侧栏。桌面端收起是「78px 窄条」（logo 还在，随时点回来），
  // 手机端是「滑出屏幕」——两种行为都还是靠 .hidden 表示，差异全在 CSS 里。
  const SB_KEY = "sidebar_collapsed";
  // ⚠️ 桌面端收起时**直接写内联样式**，不完全依赖 style.css 的 .sidebar.hidden：
  //    实测某些内核对那条规则（连老的 width:0 也是）不应用，收起后宽度仍是 300px。
  //    内联样式优先级最高，且 .sidebar 本身有 transition，动画照常。
  const applySbStyle = (collapsed) => {
    const el = _sbEl(); if (!el) return;
    if (window.innerWidth <= 768) {
      // 手机端是抽屉（transform 控制），内联宽度会捣乱，全部清掉
      el.style.width = ""; el.style.minWidth = "";
      el.style.paddingLeft = ""; el.style.paddingRight = "";
      return;
    }
    el.style.width = collapsed ? "78px" : "";
    el.style.minWidth = collapsed ? "78px" : "";
    el.style.paddingLeft = collapsed ? "10px" : "";
    el.style.paddingRight = collapsed ? "10px" : "";
  };
  const setSbCollapsed = (collapsed, persist) => {
    const el = _sbEl(); if (!el) return;
    if (collapsed) closeSidebar(); else openSidebar();
    applySbStyle(collapsed);
    const b = document.querySelector("#logoBtn");
    if (b) b.setAttribute("aria-expanded", collapsed ? "false" : "true");
    if (persist) { try { localStorage.setItem(SB_KEY, collapsed ? "1" : "0"); } catch (e) {} }
  };
  // 窗口跨过 768px 时把内联宽度清掉，避免桌面收起态带到手机抽屉上
  let _sbRzT = null;
  window.addEventListener("resize", () => {
    clearTimeout(_sbRzT);
    _sbRzT = setTimeout(() => {
      const el = _sbEl(); if (!el) return;
      applySbStyle(el.classList.contains("hidden"));
    }, 150);
  });
  const _logoBtn = document.querySelector("#logoBtn");
  if (_logoBtn) {
    _logoBtn.onclick = () => {
      const el = _sbEl(); if (!el) return;
      setSbCollapsed(!el.classList.contains("hidden"), true);
    };
  }
  // 手机端侧栏滑走后 logo 也跟着走了，用主区那个同款 logo 小按钮叫回来
  const _sbFloat = document.querySelector("#sbFloat");
  if (_sbFloat) _sbFloat.onclick = () => setSbCollapsed(false, true);
  // 恢复上次的折叠状态（只在桌面端恢复：手机上默认就该是收起的）
  try {
    if (localStorage.getItem(SB_KEY) === "1" && window.innerWidth > 768) setSbCollapsed(true, false);
  } catch (e) {}

  // ---------- 侧栏面板折叠（2026-11-13）----------
  // 用户要求：知识库 / 音频 / 图片库 / 协作群 这些面板也要能各自收起展开、带动画。
  // 做法：把 .sec-head 之后的兄弟节点整体包进 .pnl-fold > .pnl-fold-in，
  // 高度动画交给 CSS 的 grid-template-rows 1fr ↔ 0fr（不用预先量高度）。
  // ⚠️ 生成文库 / 对话 / 记忆库本来就有自己的折叠逻辑，这里**跳过**，否则两套打架。
  // ---------- 🎭 数字人（2026-11-13） ----------
  // 一张图 + 一段话 → 会说话的视频。口型是**参数化**的（声学特征驱动），
  // 不是神经网络重绘，界面上必须如实写清这一点。
  (function initAvatar2() {
    const pnl = document.getElementById("av2Panel");
    if (!pnl) return;
    const $ = (s) => pnl.querySelector(s);
    const img = $("#av2Img"), empty = $("#av2Empty");
    const fileIn = $("#av2File"), textIn = $("#av2Text");
    const voiceSel = $("#av2Voice"), hint = $("#av2Hint");
    const video = $("#av2Video"), list = $("#av2List");
    // 本地渲染已删除，嘴位标定控件不存在了。用一个空壳对象兜住老代码里的
    // my.value / mw.value / cal.hidden 读写 —— 否则这里全是 null 异常。
    const cal = { hidden: true }, my = { value: 0 }, mw = { value: 0 };
    const pinBtn = $("#av2Pin");
    const PIN_KEY = "avatar2_pin";
    let busy = false, voicesLoaded = false;

    // 右下角常驻：动态建节点，不动已有布局骨架
    const pin = document.createElement("div");
    pin.className = "av2-pin";
    pin.innerHTML = '<div class="av2-pin-head"><span>🎭 数字人</span>' +
      '<button type="button" title="关闭常驻">✕</button></div>' +
      '<img alt="数字人形象" /><video playsinline></video>';
    document.body.appendChild(pin);
    const pinImg = pin.querySelector("img"), pinVid = pin.querySelector("video");

    function say(msg, kind) {
      hint.textContent = msg || "";
      hint.style.color = kind === "err" ? "#e06c75" : "";
    }

    function setPin(on) {
      // 没形象就别开常驻：右下角会挂一张破图
      if (on && img.hidden) {
        say("先上传一张形象图（或点「用最新生成图」），再常驻右下角", "err");
        return;
      }
      pin.classList.toggle("on", !!on);
      pinBtn.classList.toggle("active", !!on);
      pinBtn.title = on ? "取消常驻" : "常驻右下角";
      try { localStorage.setItem(PIN_KEY, on ? "1" : ""); } catch (e) {}
      if (!on) { pin.classList.remove("speaking"); }
    }
    pin.querySelector("button").onclick = () => setPin(false);
    pinBtn.onclick = () => setPin(!pin.classList.contains("on"));

    // —— 嘴部定位框 ——
    // 调节条改的是归一化坐标（x/y 是中心点，w/h 是宽高），这里换算成
    // 图片在预览区里的**实际显示矩形**再画框。形象图不是正方形时，
    // object-fit: contain 会留白，所以不能直接按容器百分比算。
    const mbox = $("#av2MouthBox");
    const mouthState = { x: 0.5, y: 0.5, w: 0.2, h: 0.05 };
    let dirPath = "";
    // Wav2Lip 现在**也会用** mouth.json：SCRFD 检测不到人脸（卡通 / 非人类
    // 形象）时，就是用这里标定的嘴部反推人脸裁剪框。所以任何模式都要显示
    // 这个框，用户才有地方框嘴 —— 原来 w2l 下隐藏，卡通形象根本没救。
    function mouthBoxApplies() {
      return true;
    }
    function paintMouthBox() {
      if (!mbox) return;
      const stage = $("#av2Stage");
      if (!mouthBoxApplies() || !stage || img.hidden ||
          !img.naturalWidth || !img.naturalHeight) {
        mbox.hidden = true;
        return;
      }
      const sw = stage.clientWidth, sh = stage.clientHeight;
      if (!sw || !sh) { mbox.hidden = true; return; }
      const k = Math.min(sw / img.naturalWidth, sh / img.naturalHeight);
      const dw = img.naturalWidth * k, dh = img.naturalHeight * k;
      const ox = (sw - dw) / 2, oy = (sh - dh) / 2;
      const m = mouthState;
      mbox.hidden = false;
      mbox.style.left = (ox + (m.x - m.w / 2) * dw) + "px";
      mbox.style.top = (oy + (m.y - m.h / 2) * dh) + "px";
      mbox.style.width = Math.max(6, m.w * dw) + "px";
      mbox.style.height = Math.max(4, m.h * dh) + "px";
    }
    img.addEventListener("load", paintMouthBox);
    window.addEventListener("resize", paintMouthBox);

    // —— 在预览图上直接拖框标嘴部 ——
    // 卡通 / 非人类形象 SCRFD 检测不到人脸，只能靠手动框；拖动比拖两个滑块直观。
    // 归一化坐标必须按「图片在预览区里的实际显示矩形」换算：object-fit: contain
    // 会留白，直接用容器百分比会整体偏移。
    function stageToNorm(ev) {
      const stage = $("#av2Stage");
      if (!stage || !img.naturalWidth) return { x: 0.5, y: 0.5 };
      const r = stage.getBoundingClientRect();
      const k = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);
      const dw = img.naturalWidth * k, dh = img.naturalHeight * k;
      const ox = (r.width - dw) / 2, oy = (r.height - dh) / 2;
      return {
        x: Math.min(1, Math.max(0, (ev.clientX - r.left - ox) / dw)),
        y: Math.min(1, Math.max(0, (ev.clientY - r.top - oy) / dh)),
      };
    }
    (function bindMouthDrag() {
      const stage = $("#av2Stage");
      if (!stage) return;
      let drag = null;
      stage.addEventListener("pointerdown", (ev) => {
        if (img.hidden || !img.naturalWidth) return;
        drag = stageToNorm(ev);
        try { stage.setPointerCapture(ev.pointerId); } catch (e) {}
        ev.preventDefault();
      });
      stage.addEventListener("pointermove", (ev) => {
        if (!drag) return;
        const p = stageToNorm(ev);
        const x = Math.min(drag.x, p.x), y = Math.min(drag.y, p.y);
        const w = Math.abs(p.x - drag.x), h = Math.abs(p.y - drag.y);
        mouthState.x = x + w / 2;
        mouthState.y = y + h / 2;
        mouthState.w = Math.max(0.02, w);
        mouthState.h = Math.max(0.012, h);
        paintMouthBox();
      });
      stage.addEventListener("pointerup", async () => {
        if (!drag) return;
        drag = null;
        // 只是点一下（没拖出面积）就当没发生，别把嘴位改成 0
        if (mouthState.w < 0.04 || mouthState.h < 0.02) { paintMouthBox(); return; }
        try {
          throw new Error("嘴部标定已下线（后端接口已移除）");
          if (my) my.value = mouthState.y;
          if (mw) mw.value = mouthState.w;
          say("嘴部已标定 —— 卡通形象现在也能生成了");
        } catch (e) { say("标定失败：" + e.message, "err"); }
      });
    })();

    // —— 打开文件夹 / 复制路径 / 闭嘴基准 ——
    (function bindDirAndClose() {
      const fbtn = $("#av2Folder"), cbtn = $("#av2CopyPath");
      const cpath = $("#av2Path"), clbtn = $("#av2Close");
      if (fbtn) fbtn.onclick = async () => {
        try {
          const d = await api("/api/avatar2/reveal", { method: "POST", body: "{}" });
          const p = d.path || d.dir || "";
          if (cpath && p) { cpath.hidden = false; cpath.textContent = p; }
          if (p) dirPath = d.dir || p;
          if (String(d.opened || "").indexOf("error") === 0) {
            say("打不开资源管理器，路径已显示，可以点「复制路径」");
          } else {
            say("已在资源管理器打开");
          }
        } catch (e) { say("打开失败：" + e.message, "err"); }
      };
      if (cbtn) cbtn.onclick = async () => {
        const p = (cpath && !cpath.hidden && cpath.textContent) || dirPath;
        if (!p) { say("还没拿到路径，先点一下「打开文件夹」", "err"); return; }
        try {
          await navigator.clipboard.writeText(p);
          say("路径已复制：" + p);
        } catch (e) {
          // 浏览器不给剪贴板权限：把文字露出来让用户自己 Ctrl+C
          if (cpath) { cpath.hidden = false; cpath.textContent = p; }
          say("浏览器拦了剪贴板，路径已显示，手动选中复制", "err");
        }
      };
      // —— AI 识别五官：识别后先给用户看，确认了才写入标定 ——
      const lbtn = $("#av2Locate"), lout = $("#av2LocateOut");
      function renderLocate(d) {
        if (!lout) return;
        const m = d.mouth || [];
        const pct = (v) => (Math.round(v * 1000) / 10) + "%";
        const src = d.source === "auto"
          ? '<span class="loc-ok">图像算法定位</span>'
          : (d.source === "llm"
            ? '<span class="loc-warn">模型给的位置（可能不准）</span>'
            : "未知来源");
        const warn = (d.warns || []).length
          ? '<div class="loc-warn">⚠ ' + (d.warns || []).map(esc).join("；") + "</div>" : "";
        lout.hidden = false;
        lout.innerHTML =
          '<div class="loc-row"><span class="loc-tag">' + esc(d.kind || "未判断类型") +
          '</span><span class="loc-tag">' + (d.mouth_open ? "嘴是张开的" : "嘴是闭着的") +
          '</span><span class="loc-tag">' + esc(src.replace(/<[^>]+>/g, "")) + "</span></div>" +
          '<div>嘴部位置：x ' + pct(m[0]) + " ~ " + pct(m[2]) + "，y " + pct(m[1]) + " ~ " + pct(m[3]) + "</div>" +
          (d.note ? '<div style="opacity:.75">' + esc(d.note) + "</div>" : "") +
          warn +
          '<div class="loc-row"><button class="btn sm primary" id="av2LocateApply">用这个位置</button>' +
          '<span style="opacity:.6">不满意就继续用下面的滑块微调</span></div>';
        const ap = $("#av2LocateApply");
        if (ap) ap.onclick = async () => {
          ap.disabled = true; ap.textContent = "写入中…";
          try {
            throw new Error("嘴部定位已下线（后端接口已移除）");
            if (r2.info) paintInfo(r2.info);
            say("嘴部位置已更新");
            lout.hidden = true;
          } catch (e) { say("写入失败：" + e.message, "err"); ap.disabled = false; ap.textContent = "用这个位置"; }
        };
      }
      if (lbtn) lbtn.onclick = async () => {
        lbtn.disabled = true;
        const old = lbtn.textContent;
        lbtn.textContent = "识别中…";
        if (lout) { lout.hidden = false; lout.textContent = "正在看图…（图像算法 + 多模态模型，约 3~10 秒）"; }
        try {
          throw new Error("嘴部定位已下线（后端接口已移除）");
          renderLocate(d);
        } catch (e) {
          if (lout) lout.innerHTML = '<span class="loc-warn">识别失败：' + esc(e.message) + "</span>";
        }
        lbtn.disabled = false;
        lbtn.textContent = old;
      };

      // —— 闭嘴：先出预览，满意再转正 ——
      // 直接写正式基准的话，用户只有「生成完才知道丑」这一条路。
      // 现在预览写独立文件，主形象和已生效基准全程不动。
      const cpBox = $("#av2ClosedPrev"), cpImg = $("#av2ClosedImg");
      const cpUse = $("#av2ClosedUse"), cpDrop = $("#av2ClosedDrop");
      if (clbtn) clbtn.onclick = async () => {
        clbtn.disabled = true;
        const old = clbtn.textContent;
        clbtn.textContent = "AI 重绘中…";
        try {
          // 图片 API Key 存在 localStorage（🎨 面板填的那个），
          // 后端不落盘，所以每次调用都从浏览器带过去。
          // ⚠️ api() 的 headers 是整体覆盖（Object.assign 浅合并），
          //    Content-Type 必须一起带上，否则后端解析不了 body。
          throw new Error("闭嘴合成已下线（后端接口已移除）");
          if (d.closed) {
            say("预览已生成，看看满意吗 —— 满意就点「用这个」");
            if (cpImg && d.url) cpImg.src = d.url;
            if (cpBox) cpBox.hidden = false;
            paintCloseAI(d);
          } else {
            say(d.reason || "看起来已经是闭嘴，不用处理");
            if (cpBox) cpBox.hidden = true;
          }
          if (d.info) paintInfo(d.info);
        } catch (e) {
          const m = String(e.message || e);
          say("闭嘴合成失败：" + m +
              (/Key/.test(m) ? "（先点右上角 🎨 填图片 API Key）" : ""), "err");
        }
        clbtn.disabled = false;
        clbtn.textContent = old;
      };
      if (cpUse) cpUse.onclick = async () => {
        cpUse.disabled = true;
        try {
          throw new Error("闭嘴基准已下线（后端接口已移除）");
          if (cpBox) cpBox.hidden = true;
          say("已设为闭嘴基准，之后生成就用它驱动（原图没动）");
          if (d.info) paintInfo(d.info);
        } catch (e) { say("转正失败：" + e.message, "err"); }
        cpUse.disabled = false;
      };
      if (cpDrop) cpDrop.onclick = async () => {
        try {
          throw new Error("闭嘴基准已下线（后端接口已移除）");
          if (cpBox) cpBox.hidden = true;
          say("已丢掉预览，什么都没改");
          if (d.info) paintInfo(d.info);
        } catch (e) { say("丢弃失败：" + e.message, "err"); }
      };
    })();

    // 把「LLM 怎么定的 / 打分多少」摊开给用户看（不藏参数）
    function paintCloseAI(d) {
      const box = $("#av2ClosedAI");
      if (!box) return;
      const dt = (d && d.detail) || {};
      const pl = dt.plan || {};
      const bits = [];
      if (d.method === "cloud_inpaint") bits.push("云端局部重绘");
      else if (d.method === "cloud_whole") bits.push("云端整图重绘");
      else if (d.method) bits.push(d.method);
      if (pl.style) bits.push("画风 " + pl.style);
      if (pl.cs) bits.push("裁剪 " + pl.cs + "px");
      if (dt.cost_s) bits.push(dt.cost_s + "s");
      const line1 = bits.join(" · ");
      let line2 = "";
      if (dt.rounds && dt.rounds.length) {
        // 有重试时把每轮分数都摊开，让用户看到 AI 试了几次、分数怎么变的
        line2 = "LLM 打分 " + dt.rounds.map(r => {
          const s = (r.scores || []).map(v => (v == null ? "?" : v)).join("/");
          return (dt.rounds.length > 1 ? ("第" + r.round + "轮 " + s) : s);
        }).join("　");
      } else if (dt.judge && dt.judge.length) {
        line2 = "LLM 打分 " + dt.judge.map(j => (j.score == null ? "?" : j.score)).join(" / ");
      }
      if (line2 && dt.best_score != null) {
        line2 += " → 取 " + dt.best_score + " 分" + (dt.pass ? "（达标）" : "（未达 7 分）");
      }
      if (dt.judge && dt.judge.length) {
        const bad = dt.judge.filter(j => j.score != null && j.score < 7);
        if (bad.length) {
          const iss = (bad[0].issues || []).slice(0, 2).join("；");
          if (iss) line2 += "｜仍存在：" + iss;
        }
      }
      const line3 = pl.reason ? "判断依据：" + pl.reason : "";
      // 这台机器是怎么生成出来的：本机显卡 / 云端 / 确定性。
      // 低配机据此就能判断「要不要去填图片 API Key」。
      let line4 = "";
      const dplan = (d && d.plan) || {};
      if (dplan.best) {
        const tierTxt = dplan.best === "local" ? "本机显卡生成"
          : dplan.best === "cloud" ? "云端生成"
          : "确定性合成（效果有限）";
        line4 = "本机方案：" + tierTxt + (dplan.eta ? "（" + dplan.eta + "）" : "");
      }
      // AI 生成几张、最后选了第几张（多张并排做相对比较，比单张打分稳）
      let line5 = "";
      const bo = dt.best_of || {};
      if (bo.n_ok && bo.n_ok > 1) {
        line5 = "生成 " + bo.n_ok + " 张，AI 选第 " + (bo.picked || 1) + " 张";
        const rr = (bo.llm || {}).reason;
        if (rr) line5 += "：" + rr;
      }
      const html = [line1, line2, line3, line4, line5].filter(Boolean)
        .map(s => "<div>" + esc(s) + "</div>").join("");
      box.innerHTML = html;
      box.hidden = !html;
    }

    function paintInfo(info) {
      const has = !!(info && info.has_image);
      img.hidden = !has;
      empty.hidden = has;
      if (has && info.url) {
        // 加时间戳：换了形象要立刻看到新的，别吃缓存
        const u = info.url + (info.url.indexOf("?") >= 0 ? "&" : "?") + "t=" + Date.now();
        img.src = u;
        pinImg.src = u;
      }
      cal.hidden = !has;
      if (info && info.mouth) {
        my.value = info.mouth.y;
        mw.value = info.mouth.w;
        mouthState.x = +info.mouth.x || 0.5;
        mouthState.y = +info.mouth.y || 0.5;
        mouthState.w = +info.mouth.w || 0.2;
        mouthState.h = +info.mouth.h || 0.05;
      }
      if (info && (info.videos_dir || info.dir)) {
        dirPath = info.videos_dir || info.dir;
        const pv = $("#av2Path");
        if (pv) { pv.hidden = false; pv.textContent = dirPath; }
      }
      // 刷新页面后预览块要能恢复：预览文件还在就把它显示出来
      const cpB = $("#av2ClosedPrev"), cpI = $("#av2ClosedImg");
      if (cpB) {
        if (info && info.closed_preview && info.closed_preview_url) {
          if (cpI) cpI.src = info.closed_preview_url;
          cpB.hidden = false;
        } else {
          cpB.hidden = true;
        }
      }
      paintMouthBox();
    }

    async function loadInfo() {
      try { paintInfo(await api("/api/avatar2/info")); }
      catch (e) { say("读取形象失败：" + e.message, "err"); }
    }

    async function loadStatus() {
      try {
        const st = await api("/api/avatar2/status");
        // 2026-11-15：本地形变已停用，这里要报云端配置状态。
        // 老字段 st.asr 已经不存在了，再按它拼文案就会显示「仅声学驱动」——
        // 和实际实现对不上，属于会骗人的提示。
        const bits = [st.ready ? "云端口型 ✓" : "云端未配置",
                      st.ffmpeg ? "ffmpeg ✓" : "ffmpeg ✗"];
        say(bits.join(" · ") + "。" + (st.note || ""));
      } catch (e) { /* 状态读不到不影响用 */ }
    }

    async function loadVoices() {
      if (voicesLoaded) return;
      try {
        const r = await api("/api/tts/voices");
        const vs = (r.voices || []).filter((v) => v.available !== false);
        voiceSel.innerHTML = vs.map((v) =>
          '<option value="' + v.id + '">' + (v.name || v.id) + "</option>").join("");
        if (r.default) voiceSel.value = r.default;
        voicesLoaded = true;
      } catch (e) {}
    }

    function esc(s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    // nameOrItem：字符串 = 数字人视频名；对象 = 列表项（带 url，文库视频走下载地址）
    function playVideo(nameOrItem) {
      const it = typeof nameOrItem === "string"
        ? { name: nameOrItem, url: "/api/avatar2/video/" + encodeURIComponent(nameOrItem) }
        : nameOrItem;
      const src = it.url;
      video.hidden = false;
      video.src = src;
      video.play().catch(() => {});
      // 常驻小窗同步播：说话时把小图换成视频
      pinVid.src = src;
      pin.classList.add("speaking");
      pinVid.onended = () => pin.classList.remove("speaking");
      pinVid.onerror = () => pin.classList.remove("speaking");
    }

    // 长文本按句子切段：每段 ≤ max 字。
    // 单次请求渲染越久越容易在前端超时，所以先切成小段分别生成，最后合并。
    // 优先在句号/问号/感叹号/分号/换行处断开，尽量不把一句话劈两半；
    // 单句本身就超长时才硬切。
    function splitSpeech(t, max) {
      const src = String(t || "");
      const sents = src.match(/[^。！？!?；;\n]+[。！？!?；;\n]*/g) || [src];
      const out = [];
      let cur = "";
      for (const s of sents) {
        if (s.length > max) {
          if (cur) { out.push(cur); cur = ""; }
          for (let i = 0; i < s.length; i += max) out.push(s.slice(i, i + max));
        } else if ((cur + s).length <= max) {
          cur += s;
        } else {
          if (cur) out.push(cur);
          cur = s;
        }
      }
      if (cur) out.push(cur);
      return out.filter((x) => String(x).trim());
    }

    const scopeSel = $("#av2Scope");
    const SCOPE_KEY = "avatar2_scope";
    if (scopeSel) {
      const saved = localStorage.getItem(SCOPE_KEY);
      if (saved) scopeSel.value = saved;
      scopeSel.onchange = () => {
        try { localStorage.setItem(SCOPE_KEY, scopeSel.value); } catch (e) {}
        loadVideos();
      };
    }

    async function loadVideos() {
      try {
        const sc = scopeSel ? scopeSel.value : "avatar";
        const r = await api("/api/avatar2/videos?scope=" + encodeURIComponent(sc));
        const items = r.items || [];
        if (!items.length) {
          list.innerHTML = '<div class="hint av2-empty-list">这个目录里还没有视频</div>';
          return;
        }
        list.innerHTML = items.map((it, i) =>
          '<div class="av2-item" data-i="' + i + '" title="' + esc(it.name) + '">' +
          '<span class="av2-name">' +
          esc(String(it.name).replace(/^avatar_\d{8}_\d{6}_/, "")) +
          (it.scope === "library" ? ' <i class="av2-tag">文库</i>' : "") + "</span>" +
          '<span class="av2-meta">' + esc(String(it.mtime).slice(5, 16)) + "</span>" +
          '<button type="button" class="av2-del" title="删除这个视频">✕</button>' +
          "</div>").join("");
        list.querySelectorAll(".av2-item").forEach((el) => {
          const it = items[parseInt(el.dataset.i, 10)];
          el.querySelector(".av2-name").onclick = () => playVideo(it);
          el.querySelector(".av2-meta").onclick = () => playVideo(it);
          const del = el.querySelector(".av2-del");
          del.onclick = async (ev) => {
            ev.stopPropagation();
            const where = it.scope === "library" ? "生成文库" : "数字人视频";
            if (!confirm("删除「" + it.name + "」？\n（在" + where + "里）")) return;
            try {
              const d = await api("/api/avatar2/video/delete", {
                method: "POST",
                body: JSON.stringify({ name: it.rel || it.name, scope: it.scope }),
              });
              if (!d.ok) throw new Error(d.error || "删除失败");
              if (video.getAttribute("src") &&
                  decodeURIComponent(video.getAttribute("src")).indexOf(it.name) >= 0) {
                video.pause(); video.hidden = true; video.removeAttribute("src");
              }
              say("已删除：" + it.name);
              loadVideos();
            } catch (e) { say("删除失败：" + e.message, "err"); }
          };
        });
      } catch (e) {}
    }

    // —— 上传 ——
    $("#av2UploadBtn").onclick = () => fileIn.click();
    fileIn.onchange = async () => {
      const f = fileIn.files && fileIn.files[0];
      if (!f) return;
      fileIn.value = "";
      const fd = new FormData();
      fd.append("file", f);
      say("上传中…");
      try {
        // 上传不能用 api()：它默认塞 application/json，multipart 的 boundary 会丢
        const r = await fetch("/api/avatar2/upload", { method: "POST", body: fd });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || "上传失败");
        paintInfo(d);
        const am = d.auto_mouth || {};
        say(am.ok
          ? "已上传 · 自动定位嘴部（置信度 " + am.score + "）"
          : "已上传，但没检测到人脸：" + (am.error || "未知") + "。请拖滑块校准嘴位。",
          am.ok ? "" : "err");
      } catch (e) { say("上传失败：" + e.message, "err"); }
    };

    // —— 用最近生成的那张图 ——
    $("#av2LatestBtn").onclick = async () => {
      say("正在取最近生成的图…");
      try {
        const r = await api("/api/library/images");
        const gen = (r.images || []).filter((x) => x.origin === "gen");
        gen.sort((a, b) => String(b.created).localeCompare(String(a.created)));
        if (!gen.length) { say("图库里还没有 AI 生成的图。先在对话里让我画一张。", "err"); return; }
        const d = await api("/api/avatar2/from_library", {
          method: "POST", body: JSON.stringify({ id: gen[0].id }) });
        paintInfo(d);
        const am = d.auto_mouth || {};
        say("已设为形象" + (am.ok ? " · 嘴部已自动定位" : " · 请手动校准嘴位"),
            am.ok ? "" : "err");
      } catch (e) { say("设置失败：" + e.message, "err"); }
    };

    // —— 自动定位嘴部已删除 ——
    // 云端 Wan2.2-S2V 自己处理整张图，不需要嘴位标定；
    // /api/avatar2/detect_mouth 接口也已随本地渲染一起删掉。

    // —— 手动校准（拖动时防抖，220ms 才落盘） ——
    let calTimer = null;
    function pushMouth() {
      clearTimeout(calTimer);
      calTimer = setTimeout(async () => {
        try {
          return;   // 嘴部标定接口已下线，不再发请求
        } catch (e) {}
      }, 220);
    }
    my.oninput = () => {
      mouthState.y = parseFloat(my.value) || 0.5;
      paintMouthBox();
      pushMouth();
    };
    mw.oninput = () => {
      mouthState.w = parseFloat(mw.value) || 0.2;
      paintMouthBox();
      pushMouth();
    };

    // —— 心情 & 语速 ——
    const moodSel = $("#av2Mood"), rateSel = $("#av2Rate");
    const MOOD_KEY = "avatar2_mood", RATE_KEY = "avatar2_rate";
    let moodsCache = [], moodsLoaded = false;
    async function loadMoods() {
      if (moodsLoaded || !moodSel) return;
      try {
        const r = await api("/api/avatar2/moods");
        moodsCache = r.items || [];
        const opts = ['<option value="auto">🤖 心情：自动判断</option>'];
        moodsCache.forEach((m) => {
          opts.push('<option value="' + esc(m.key) + '">' + esc(m.emoji + " " + m.label) + "</option>");
        });
        moodSel.innerHTML = opts.join("");
        moodsLoaded = true;
        const saved = localStorage.getItem(MOOD_KEY);
        if (saved && moodSel.querySelector('option[value="' + saved + '"]')) moodSel.value = saved;
        moodSel.onchange = () => {
          try { localStorage.setItem(MOOD_KEY, moodSel.value); } catch (e) {}
          const m = moodsCache.find((x) => x.key === moodSel.value);
          if (m) say("心情：" + m.emoji + " " + m.label + " · " + m.desc);
        };
      } catch (e) {}
    }
    if (rateSel) {
      const saved = localStorage.getItem(RATE_KEY);
      if (saved) rateSel.value = saved;
      rateSel.onchange = () => {
        try { localStorage.setItem(RATE_KEY, rateSel.value); } catch (e) {}
      };
    }

    // —— 输出分辨率（只影响 Wav2Lip 模式） ——
    const resSel0 = $("#av2Res");
    const RES_KEY = "avatar2_res";
    if (resSel0) {
      try {
        const saved = localStorage.getItem(RES_KEY);
        if (saved) resSel0.value = saved;
      } catch (e) {}
      resSel0.onchange = () => {
        try { localStorage.setItem(RES_KEY, resSel0.value); } catch (e) {}
        const v = resSel0.value;
        say(v === "1024" ? "分辨率：1024（原生最佳）"
          : v === "720" ? "分辨率：720p，出片最快，适合先看效果"
            : "分辨率：" + v + "，画面更大，但嘴部细节仍是 1024 的水平（插值放大）");
      };
    }

    // —— 人物动作强度（Wav2Lip / 伪3D 生效） ——
    const moSel0 = $("#av2Motion");
    const MOTION_KEY = "avatar2_motion";
    if (moSel0) {
      try {
        const saved = localStorage.getItem(MOTION_KEY);
        // ⚠️ 2026-11-15：默认动作改成「静止（只有嘴动）」——用户要求只动嘴部，
        //   而动作层会做整头旋转/点头/缩放（实测改动 9.43% 全图像素，
        //   是「整个脸都在变形」的直接原因）。
        //   浏览器里存着的老默认值 "1" 会把新默认盖掉，看起来像「改了没生效」，
        //   所以把历史默认值 "1" 当「未设置」处理；用户真选过 0.6 / 1.6 的保留。
        if (saved === "1") {
          try { localStorage.removeItem(MOTION_KEY); } catch (e2) {}
          moSel0.value = "0";
        } else if (saved !== null && saved !== "") {
          moSel0.value = saved;
        } else {
          moSel0.value = "0";
        }
      } catch (e) {}
      moSel0.onchange = () => {
        try { localStorage.setItem(MOTION_KEY, moSel0.value); } catch (e) {}
        const v = parseFloat(moSel0.value) || 0;
        say(v === 0 ? "动作：静止，只有嘴在动（适合固定机位播报）"
          : v < 0.9 ? "动作：轻微，头部小幅摆动"
            : v <= 1.1 ? "动作：自然，头部转动 + 点头跟着语气走"
              : "动作：活跃，幅度更大，像主持人在讲");
      };
    }

    // —— 眨眼开关（默认关：单图合成闭眼必然是一块糊的皮肤） ——
    (function initBlink() {
      const chk = $("#av2Blink");
      if (!chk) return;
      try {
        const saved = localStorage.getItem("avatar2_blink");
        chk.checked = saved === "1";          // 没存过 = 不勾
      } catch (e) { chk.checked = false; }
      chk.onchange = () => {
        try { localStorage.setItem("avatar2_blink", chk.checked ? "1" : "0"); } catch (e) {}
        say(chk.checked
          ? "眨眼已开：单图没有闭眼后的眼皮纹理，闭眼那一下会像一块模糊的皮肤，建议先看一眼再决定留不留"
          : "眨眼已关（推荐）：睁眼状态全程干净，不会有眼皮合成痕迹");
      };
    })();

    // —— 嘴部调节条的适用范围 ——
    // 说清楚它到底管不管用，比让人瞎拖强。
    (function initCalTip() {
      const ms = $("#av2Mode");
      const tip = $("#av2CalTip");
      if (!ms || !tip) return;
      const upd = () => {
        const w2l = ms.value === "w2l";
        tip.textContent = w2l
          ? "当前是 Wav2Lip：嘴位由人脸检测自动决定，这两个滑块不生效。切到「2D」或「伪 3D」才用得上。"
          : "拖动滑块可校准嘴部，预览里的红框就是实际作用范围。";
        paintMouthBox();
      };
      ms.addEventListener("change", upd);
      upd();
    })();

    // —— 口型幅度 ——
    // 增益作用在张口曲线上（不是硬拉伸）：同一段语音实测 1.0→1.6 时
    // 最大开口 31px→56px、明显张开的帧从 0% 升到 40%。
    // 默认 1.2：比原始观感明显一点，又不至于出嘴角张力。
    const ampIn = $("#av2Amp"), ampVal = $("#av2AmpVal");
    const AMP_KEY = "avatar2_amp";
    function ampText(v) { return (Math.round(v * 100) / 100).toFixed(2).replace(/0$/, "") + "×"; }
    function syncAmp() {
      if (!ampIn) return 1.2;
      let v = parseFloat(ampIn.value);
      if (!isFinite(v)) v = 1.2;
      v = Math.min(2, Math.max(0.6, v));
      if (ampVal) ampVal.textContent = ampText(v);
      return v;
    }
    if (ampIn) {
      try {
        const sv = parseFloat(localStorage.getItem(AMP_KEY));
        if (isFinite(sv) && sv >= 0.6 && sv <= 2) ampIn.value = String(sv);
      } catch (e) {}
      syncAmp();
      ampIn.oninput = () => {
        const v = syncAmp();
        try { localStorage.setItem(AMP_KEY, String(v)); } catch (e) {}
      };
      // 松手才提示，拖动时别刷屏
      ampIn.onchange = () => {
        const v = syncAmp();
        say("口型幅度 " + ampText(v) +
            (v <= 0.9 ? "（嘴会比较含蓄）" : v >= 1.6 ? "（更夸张，可能有嘴角张力）" : ""));
      };
    }

    // —— 导入文档朗读：先预览，用户自己删减后再填进朗读框 ——
    const docBtn = $("#av2DocBtn"), docIn = $("#av2Doc");
    const docBox = $("#av2DocBox"), docName = $("#av2DocName");
    const docMeta = $("#av2DocMeta"), docText = $("#av2DocText");
    if (docBtn && docIn) {
      docBtn.onclick = () => docIn.click();
      docIn.onchange = async () => {
        const f = docIn.files && docIn.files[0];
        if (!f) return;
        docIn.value = "";
        say("正在读取「" + f.name + "」…");
        const fd = new FormData();
        fd.append("file", f);
        try {
          // multipart 必须走原生 fetch，api() 会强制 JSON
          const r = await fetch("/api/avatar2/import_doc", { method: "POST", body: fd });
          const d = await r.json();
          if (!r.ok) throw new Error(d.detail || "导入失败");
          if (!d.ok) throw new Error(d.error || "读不出文字");
          docBox.hidden = false;
          docName.textContent = f.name;
          const bits = [d.chars + " 字", String(d.kind || "").toUpperCase()];
          if (d.encoding) bits.push(d.encoding);
          if (d.truncated) bits.push("已截断");
          docMeta.textContent = bits.filter(Boolean).join(" · ") +
            (d.warning ? " ⚠ " + d.warning : "");
          docText.value = d.text;
          say("已导入，可在下面预览、删减后再点「用这段」");
        } catch (e) { say("导入失败：" + e.message, "err"); }
      };
      const useBtn = $("#av2DocUse");
      if (useBtn) useBtn.onclick = () => {
        const t = (docText.value || "").trim();
        if (!t) { say("预览里没有文字", "err"); return; }
        // 不再截断：长文本由生成时自动分段处理（splitSpeech）
        textIn.value = t;
        const nSeg = splitSpeech(t, 120).length;
        say("已填入朗读框（" + t.length + " 字" +
            (nSeg > 1 ? "，将自动分 " + nSeg + " 段生成后合并" : "") + "）");
        docBox.hidden = true;
      };
      const closeBtn = $("#av2DocClose");
      if (closeBtn) closeBtn.onclick = () => { docBox.hidden = true; };
    }

    // —— 生成 ——
    // —— 进度条 ——
    // 后端每次轮询给出 pct / eta / elapsed（见 avatar_cloud._progress）。
    // ⚠ 云端本身**不返回百分比**：只有 PENDING / RUNNING / SUCCEEDED。
    //   所以「第几段/共几段」是真的，段内百分比是按已用时估的 ——
    //   文案里带「≈」，不假装是服务器给的真实进度。
    function fmtDur(s) {
      s = Math.max(0, Math.round(Number(s) || 0));
      if (s < 60) return s + " 秒";
      const m = Math.floor(s / 60), r = s % 60;
      return m + " 分" + (r ? " " + r + " 秒" : "");
    }

    let progHideTimer = 0;
    // 「停止生成」用的两个状态：
    //   curJobId —— 当前在跑的云端任务，停止时要靠它告诉后端停哪一个；
    //   stopReq  —— 已经点过停止，避免连点把请求发好几遍。
    let curJobId = null;
    let stopReq = false;

    function progShow(on) {
      const box = $("#av2Prog");
      if (!box) return;
      if (on) {
        clearTimeout(progHideTimer);
        box.classList.remove("done", "fail", "stop");
        box.hidden = false;
      } else {
        box.hidden = true;
      }
    }

    // 过一会儿自动收起来，免得跑完还挂个条占地方
    function progHideSoon(ms) {
      clearTimeout(progHideTimer);
      progHideTimer = setTimeout(() => {
        const box = $("#av2Prog");
        if (box) box.hidden = true;
      }, ms || 4000);
    }

    function progSet(j) {
      const box = $("#av2Prog"), fill = $("#av2ProgFill"),
            txt = $("#av2ProgTxt");
      if (!box || !fill || !txt || !j) return;
      const pct = Math.max(0, Math.min(100, Number(j.pct) || 0));
      fill.style.width = pct.toFixed(1) + "%";
      box.classList.toggle("done", j.status === "done");
      box.classList.toggle("fail", j.status === "failed");
      // 停止不是失败：用中性的 stop 样式（灰），不要标红吓人
      box.classList.toggle("stop", j.status === "cancelled");
      const bits = [];
      if (j.msg) bits.push(j.msg);
      bits.push((j.pct_estimated === false ? "" : "≈") + Math.round(pct) + "%");
      const hasEta = (j.eta !== null && j.eta !== undefined);
      if (j.elapsed) {
        // 「已用 / 还需」并成一段，比「已用 X · 预计还需 Y」短，
        // 侧栏只有 300 来像素宽，能少折一行
        let t = fmtDur(j.elapsed);
        if (j.status === "running" && hasEta && j.eta > 0) {
          t += " / 还需 " + fmtDur(j.eta);
        }
        bits.push(t);
      }
      if (j.status === "done") {
        bits.push("完成");
      } else if (j.status === "failed") {
        bits.push("失败");
      } else if (j.status === "cancelled") {
        bits.push("已停止");
      } else if (hasEta && j.eta === 0) {
        // 估的时间已经用完了还没结束：明确告诉用户「还在跑、只是比预计慢」，
        // 这正是「查看状态是否正常」要看的那个信号
        bits.push("比预计慢，仍在跑");
      }
      txt.textContent = bits.join(" · ");
    }

    // —— 分辨率切换 ——
    // 720P 的帧像素量是 480P 的 3.71 倍（720²@30fps vs 512²@16fps），
    // 画质好但慢约 45%。默认跟随后端配置，点一下就存回去。
    let curRes = "480P";
    // 档位：cheap = 基础视频 + VideoRetalk（0.08 元/秒，有 1800 秒免费额度）
    //       hd    = Wan2.2-S2V 单图直出（0.5~0.9 元/秒）
    // 官方计费页核对过，两档差 11 倍，所以默认省钱档。
    let curMode = "cheap";
    const resBox = $("#av2Res");
    const modeBox = $("#av2Mode");
    const estBox = $("#av2Est");
    let estTimer = null;

    function applyRes(res, save) {
      curRes = String(res || "480P").toUpperCase();
      if (resBox) {
        resBox.querySelectorAll("button").forEach((b) => {
          b.classList.toggle("on", (b.dataset.res || "") === curRes);
        });
      }
      if (save) {
        api("/api/avatar2/cloud/config", {
          method: "POST",
          body: JSON.stringify({ resolution: curRes }),
        }).catch(() => {});
      }
      updEst();
    }
    if (resBox) {
      resBox.querySelectorAll("button").forEach((b) => {
        b.onclick = () => applyRes(b.dataset.res, true);
      });
    }

    // —— 档位切换（省钱 / 高清）——
    // 省钱档的分辨率由「基础视频」决定，所以高清档才显示分辨率按钮。
    function applyMode(mode, save) {
      curMode = (String(mode || "cheap").toLowerCase() === "hd") ? "hd" : "cheap";
      if (modeBox) {
        modeBox.querySelectorAll("button").forEach((b) => {
          b.classList.toggle("on", (b.dataset.mode || "") === curMode);
        });
      }
      if (resBox) resBox.hidden = (curMode !== "hd");
      if (save) {
        api("/api/avatar2/cloud/config", {
          method: "POST",
          body: JSON.stringify({ mode: curMode }),
        }).catch(() => {});
      }
      updEst();
    }
    if (modeBox) {
      modeBox.querySelectorAll("button").forEach((b) => {
        b.onclick = () => applyMode(b.dataset.mode, true);
      });
    }

    // —— 生成前预告 ——
    // 纯本地按字数估（后端不调外部接口、不花钱），所以边输入边问也没事。
    // 防抖 600ms：否则每敲一个字都发一次请求。
    function updEst() {
      if (!estBox) return;
      const t = (textIn.value || "").trim();
      if (!t) { estBox.hidden = true; return; }
      clearTimeout(estTimer);
      estTimer = setTimeout(async () => {
        try {
          const rv = rateSel && rateSel.value !== "auto"
            ? parseInt(rateSel.value, 10) : null;
          const e = await api("/api/avatar2/cloud/estimate", {
            method: "POST",
            body: JSON.stringify({ text: t, resolution: curRes, rate: rv, mode: curMode }),
          });
          if (!e.ok) { estBox.hidden = true; return; }
          const w = Number(e.est_wait) || 0;
          const wtxt = w >= 60 ? (w / 60).toFixed(1) + " 分钟" : w + " 秒";
          let s = "预计 <b>" + e.est_sec + " 秒</b>音频 · <b>" +
                  e.segments + " 段</b> · 约等 <b>" + wtxt + "</b>";
          // 花费按官方单价算（后端 PRICE 表），不是拍脑袋估的。
          // 省钱档第一次还要多做一条基础视频，那个是一次性的，单独标出来。
          if (e.est_cost !== undefined && e.est_cost !== null) {
            s += " · 约 <b>" + Number(e.est_cost).toFixed(2) + " 元</b>";
            if (curMode === "cheap" && !e.base_cached && Number(e.base_cost) > 0) {
              s += ' <span class="warn">含首次 '
                 + Number(e.base_cost).toFixed(2) + " 元</span>";
            }
          }
          if (w >= 300) s += ' · <span class="warn">较久，可先试短句</span>';
          estBox.innerHTML = s;
          estBox.hidden = false;
        } catch (err) {
          estBox.hidden = true;      // 估不出来就不显示，不能挡着操作
        }
      }, 600);
    }
    textIn.addEventListener("input", updEst);
    if (rateSel) rateSel.addEventListener("change", updEst);

    // 云端口型配置块的显示/隐藏 + 读取保存
    function showCloudCfg(on) {
      const box = $("#av2Cloud");
      if (box) box.hidden = !on;
    }

    async function loadCloudCfg() {
      try {
        const c = await api("/api/avatar2/cloud");
        const st = $("#av2CloudState");
        if (st) {
          st.textContent = c.ready ? "已配置" : ("缺：" + (c.missing || []).join("、"));
          st.className = "av2-cloud-state " + (c.ready ? "on" : "off");
        }
        const cbox = $("#av2Cloud");
        if (cbox) cbox.classList.toggle("ok", !!c.ready);
        const k = $("#av2CloudKey");
        // 只回脱敏值：已有 Key 时显示掩码，不把明文塞回输入框
        if (k) k.value = c.has_key ? (c.api_key || "") : "";
        if (c.resolution) applyRes(c.resolution, false);
        applyMode(c.mode || "cheap", false);
        // 常驻链接：配置前后都保留，配好之后也不会消失
        const lk = $("#av2CloudLink");
        if (lk) {
          lk.href = c.key_url || "https://help.aliyun.com/zh/model-studio/get-api-key";
          lk.textContent = c.ready ? "🔑 Key 页面" : "🔑 获取 Key";
          lk.title = c.ready
            ? "在浏览器打开 API Key 页面，可以换一个 Key"
            : "在浏览器打开百炼控制台，复制 API Key";
        }
        const help = $("#av2CloudHelp");
        if (help && !c.ready) {
          help.innerHTML = '只要一个 API Key，不用业务空间 ID。' +
            '去 <a href="' + esc(c.signup_url || "") +
            '" target="_blank" rel="noopener">百炼控制台</a> 开通，' +
            '再到 <a href="' + esc(c.key_url || "") +
            '" target="_blank" rel="noopener">API Key 页面</a> 复制一个（建议用「华北2（北京）」地域）。';
        } else if (help) {
          // 把「单价 / 60 秒多少钱 / 还剩多少免费额度」直接写出来。
          // 用户原来的困惑就是「不知道贵不贵」，光写上限多少秒没用。
          const pps = Number(c.price_per_sec || 0);
          const free = Number(c.free_seconds || 0);
          // 已配置状态下也要能点到控制台（充值 / 看额度），
          // 所以这里用 innerHTML 拼链接，而不是纯 textContent。
          help.innerHTML = "单次音频上限 " + (c.max_audio_sec || 19) +
            " 秒，超长自动切段。" +
            (pps > 0 ? " 单价 " + pps + " 元/秒（60 秒约 " +
                       (pps * 60).toFixed(1) + " 元）" : "") +
            (free > 0 ? "，另有 " + Math.round(free / 60) + " 分钟免费额度" : "") +
            "。<a href=\"" + esc(c.signup_url || "") +
            "\" target=\"_blank\" rel=\"noopener\">余额与额度</a>";
        }
        return c;
      } catch (e) {
        return null;
      }
    }

    async function saveCloudCfg() {
      const k = ($("#av2CloudKey") && $("#av2CloudKey").value || "").trim();
      const body = { resolution: curRes };
      if (k) body.api_key = k;
      const r = await api("/api/avatar2/cloud/config", {
        method: "POST",
        body: JSON.stringify(body),
      });
      if (!r.ok) { say(r.error || "保存失败", "err"); return; }
      await loadCloudCfg();
      say(r.ready ? "☁️ 云端配置已保存，可以生成了"
        : "已保存，但还缺：" + (r.missing || []).join("、"),
        r.ready ? "" : "err");
    }

    $("#av2Go").onclick = async () => {
      const btn = $("#av2Go");
      // 生成中再点一下这个按钮 = 停止生成。
      // 为什么复用同一个按钮而不是加新控件：侧栏只有 300 来像素宽，
      // 再加一个按钮会把音色下拉框挤没（之前踩过这个坑）。
      if (busy) {
        if (!curJobId || stopReq) return;
        stopReq = true;
        const oldTxt = btn.textContent;
        btn.textContent = "停止中…";
        try {
          await api("/api/avatar2/cloud/cancel/" + encodeURIComponent(curJobId),
                    { method: "POST" });
          say("已发出停止请求，正在收尾…");
        } catch (e) {
          stopReq = false;
          btn.textContent = oldTxt;
          say("停止失败：" + (e.message || e), "err");
        }
        return;
      }
      const text = (textIn.value || "").trim();
      if (!text) { say("先写点要让数字人说的话", "err"); return; }
      const old = btn.textContent;
      busy = true;
      curJobId = null;
      stopReq = false;
      // ⚠ 生成中这个按钮**不能** disabled —— 它就是停止按钮
      btn.disabled = false;
      btn.classList.add("danger");
      btn.textContent = "⏹ 停止";
      // 配音（TTS）也要几秒，这一步就该出现进度条，别让用户干等
      progShow(true);
      progSet({ status: "running", msg: "正在配音（TTS）…", pct: 0, eta: null });
      // rate 传 null 表示「用心情的建议语速」，不能传 0（那会把语速钉死）
      const rateVal = rateSel && rateSel.value !== "auto"
        ? parseInt(rateSel.value, 10) : null;
      // 2026-11-15：只剩云端一条路（本地渲染整体删除）。
      // 走「提交 → 轮询」而不是一次长请求：一次生成 1~3 分钟，长连接会被
      // 中间层掐断，也拿不到「第几段」的进度。
      // 切段由后端做（单段音频必须 <20 秒），前端不用管。
      const body = {
        text: text,
        voice: voiceSel.value,
        mood: moodSel ? moodSel.value : "auto",
        rate: rateVal,
        resolution: curRes,
        mode: curMode,
      };
      try {
        say(curMode === "cheap"
          ? "正在配音 → 提交云端口型替换（VideoRetalk · 省钱档）…"
          : "正在配音 → 提交云端生成（Wan2.2-S2V · 高清档）…一次约 1~3 分钟");
        const r0 = await api("/api/avatar2/cloud/speak", {
          method: "POST",
          body: JSON.stringify(body),
        });
        if (!r0.ok) {
          const err = new Error(r0.error || "提交失败");
          err.needKey = !!r0.need_key;
          err.keyUrl = r0.key_url || "";
          throw err;
        }
        const jid = r0.job_id;
        curJobId = jid;                 // 停止按钮靠它知道停哪一个
        stopReq = false;
        let last = null;
        let lastMsg = "";
        progShow(true);
        progSet({ status: "running", msg: "已提交，等云端接单…", pct: 0, eta: null });
        for (let i = 0; i < 600; i++) {           // 最多等 20 分钟
          await new Promise((res) => setTimeout(res, 2000));
          let j;
          try {
            j = await api("/api/avatar2/cloud/job/" + encodeURIComponent(jid));
          } catch (e) {
            continue;          // 偶发网络抖动不该中断整轮生成
          }
          progSet(j);
          // 同一个提示只说一次，否则每 2 秒往提示区堆一行
          if (j.msg && j.msg !== lastMsg) { lastMsg = j.msg; say("☁️ " + j.msg); }
          if (j.status === "done") { last = j.result || j; break; }
          if (j.status === "cancelled") {
            // 停止不是失败，走单独的 cancelled 标记，提示区不标红
            throw Object.assign(new Error(j.error || "已停止生成"), { cancelled: true });
          }
          if (j.status === "failed") {
            throw new Error(j.error || j.msg || "生成失败");
          }
          btn.textContent = "⏹ 停止 " + Math.round(Number(j.pct) || 0) + "%";
        }
        if (!last || !last.ok) throw new Error((last && last.error) || "生成超时（20 分钟）");
        const r = last;
        let tail = "";
        if (r.mood_label) {
          tail += " · 心情" + r.mood_label + (r.mood_auto ? "(自动)" : "") +
                  " 语速" + (r.rate >= 0 ? "+" : "") + r.rate;
        }
        say("已生成 " + (r.duration || "?") + " 秒 · " +
            Math.round((r.bytes || 0) / 1024) + "KB · 云端 Wan2.2-S2V" + tail);
        // 自动判心情时把依据也说清楚，别让用户觉得是黑盒
        if (r.mood_auto && (r.mood_why || []).length) {
          say(hint.textContent + "\n判定依据：" + r.mood_why.slice(0, 3).join("；"));
        }
        playVideo(r.name);
        loadVideos();
        progHideSoon(4000);
      } catch (e) {
        let msg = e.message || String(e);
        // 欠费（Arrearage）最容易误判：用户会以为 Key 坏了，一直去重拿 Key。
        // 后端已把话翻成中文，这里只保证**别把链接截掉**。
        const arrears = /Arrearage|good standing|欠费|billing\.console/.test(msg);
        if (e.needKey) {
          msg += "　→ 去 " + (e.keyUrl ||
            "https://help.aliyun.com/zh/model-studio/get-api-key") +
            " 申请一个（只要 Key，不需要业务空间 ID），填进「☁️ 云端口型配置」再试。";
          showCloudCfg(true);
        }
        // 进度条留在原地、8 秒后收起。
        // 不能跳回 0 —— 那看着像根本没开始跑（后端 _progress 也是这个原则）。
        const pb = $("#av2Prog");
        if (pb && !pb.hidden) {
          const pt = $("#av2ProgTxt");
          if (e.cancelled) {
            pb.classList.remove("fail");
            pb.classList.add("stop");
            if (pt) pt.textContent = "已停止 · 临时文件已清理";
            progHideSoon(4000);
          } else {
            pb.classList.add("fail");
            // 原来固定截 60 字，正好把「欠费 + 充值链接」那段切掉，
            // 用户只看到半句英文 Access denied（实测踩到）。
            if (pt) {
              pt.textContent = "已中断 · " +
                (arrears ? "账号欠费，去控制台充值" : msg.slice(0, 60));
            }
            progHideSoon(8000);
          }
        }
        if (e.cancelled) {
          say("已停止生成（已提交的那一段云端仍会跑完，后面的段不会再提交）");
        } else {
          say("生成失败：" + msg, "err");
        }
      } finally {
        busy = false;
        curJobId = null;
        stopReq = false;
        btn.disabled = false;
        btn.classList.remove("danger");
        btn.textContent = old;
      }
    };

    // —— 启动 ——
    // —— 云端配置块 ——
    (function initCloudCfg() {
      const saveBtn = $("#av2CloudSave");
      if (saveBtn) saveBtn.onclick = () => { saveCloudCfg(); };
      // 本地引擎已全部删除，只剩云端一条路，所以配置块一进来就露出来 ——
      // 缺 Key 时用户要能直接填，不用先去找开关。
      showCloudCfg(true);
      loadCloudCfg();
    })();

    loadInfo().then(() => {
      loadStatus(); loadVoices(); loadMoods(); loadVideos();
    });
    setPin(localStorage.getItem(PIN_KEY) === "1");

  })();

  (function initFoldablePanels() {
    const FOLD_KEY = "folded_panels";
    let folded = {};
    try { folded = JSON.parse(localStorage.getItem(FOLD_KEY) || "{}") || {}; } catch (e) { folded = {}; }
    const saveFolded = () => { try { localStorage.setItem(FOLD_KEY, JSON.stringify(folded)); } catch (e) {} };

    // 2026-11-13：autoPanel（⏰ 自动化）加入这套折叠机制 ——
    // 它和其他面板共用同一套高度动画与 localStorage 记忆，观感一致。
    ["autoPanel", "av2Panel", "kbPanel", "audioPanel", "libraryPanel",
     "hivePanel"].forEach((id) => {
      const pnl = document.getElementById(id);
      if (!pnl) return;
      const head = pnl.querySelector(".sec-head");
      if (!head) return;
      // 已经包过就不再包（热重载 / 重复初始化时防重）
      if (pnl.querySelector(":scope > .pnl-fold")) return;

      const fold = document.createElement("div");
      fold.className = "pnl-fold";
      const inner = document.createElement("div");
      inner.className = "pnl-fold-in";
      fold.appendChild(inner);

      // 先把所有待移动的兄弟节点收集起来再移动 —— 边遍历边 append 会漏掉节点
      const moving = [];
      let n = head.nextSibling;
      while (n) { moving.push(n); n = n.nextSibling; }
      if (!moving.length) return;
      pnl.appendChild(fold);
      moving.forEach((node) => inner.appendChild(node));

      const chev = document.createElement("span");
      chev.className = "fold-chev";
      chev.textContent = "▾";
      chev.setAttribute("aria-hidden", "true");
      // 插在标题文字**后面**，而不是 head 末尾 —— head-acts 有 margin-left:auto，
      // 放在末尾会被推到面板最右边，紧贴边缘、几乎看不见（实测就是这个效果）。
      const h2 = head.querySelector("h2");
      if (h2 && h2.parentNode === head) h2.after(chev);
      else head.insertBefore(chev, head.firstChild);
      head.classList.add("fold-head");
      head.setAttribute("role", "button");
      head.setAttribute("tabindex", "0");

      // 高度动画由 JS 直接写 height：从当前高度 → 0，或从 0 → 内容高度。
      // 展开结束后把 height 设回 auto，内容变多（比如新传了文档）也不会被卡住。
      const foldIn = inner;
      // 同样兜底：overflow/transition 直接写内联，不指望 style.css 那条规则生效
      foldIn.style.overflow = "hidden";
      foldIn.style.transition = "height .3s cubic-bezier(.4, 0, .2, 1)";
      const setHeight = (collapsed, animate) => {
        if (!animate) {
          foldIn.style.transition = "none";
          foldIn.style.height = collapsed ? "0px" : "auto";
          void foldIn.offsetHeight; // 强制重排，让 transition 从新值开始
          // ⚠️ 不能清成 ""：那会回落到 style.css 的规则，而那条在这里不生效
          foldIn.style.transition = "height .3s cubic-bezier(.4, 0, .2, 1)";
          return;
        }
        // ⚠️ 这里不用 requestAnimationFrame：页面在后台标签页时 rAF 会被挂起，
        // 高度就永远停在起始值（实测折叠后仍是 55.5px）。改成「写起始值 →
        // 强制重排 → 写目标值」，transition 照样从起始值动到目标值。
        if (collapsed) {
          const cur = foldIn.getBoundingClientRect().height;
          foldIn.style.height = cur + "px";
          void foldIn.offsetHeight;
          foldIn.style.height = "0px";
        } else {
          const h = foldIn.scrollHeight;
          foldIn.style.height = "0px";
          void foldIn.offsetHeight;
          foldIn.style.height = h + "px";
          setTimeout(() => {
            if (!pnl.classList.contains("collapsed")) foldIn.style.height = "auto";
          }, 330);
        }
      };
      const apply = (collapsed, animate) => {
        pnl.classList.toggle("collapsed", collapsed);
        head.setAttribute("aria-expanded", collapsed ? "false" : "true");
        setHeight(collapsed, animate !== false);
      };
      // 2026-11-13 用户要求：「默认收起，和其他面板一致」——
      // 但其他面板历史上是"没记过就展开"。这里只给 autoPanel 定默认收起，
      // 用户手动展开过之后按记忆走（folded[id] 一旦有值就以它为准）。
      // 数字人面板同理：形象框 + 校准 + 文本框 + 按钮 + 历史，默认展开会把侧栏撑得很长
      const defCollapsed = (id === "autoPanel" || id === "av2Panel");
      apply(folded[id] === undefined ? defCollapsed : !!folded[id], false);

      const toggle = () => {
        const next = !pnl.classList.contains("collapsed");
        apply(next, true);
        folded[id] = next;
        saveFolded();
      };
      head.addEventListener("click", (ev) => {
        // 标题行里的按钮（📂 / ⋯ / ＋建群 / 🔑密码入群）是干活的，不算折叠
        if (ev.target.closest("button")) return;
        toggle();
      });
      head.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggle(); }
      });
    });
  })();

  // ---------- 模型状态卡折叠（2026-11-13）----------
  (function initStatusFold() {
    const card = document.getElementById("statusCard");
    const head = document.getElementById("scToggle");
    if (!card || !head) return;
    const KEY = "statuscard_collapsed";
    const foldIn = document.querySelector("#scFold > .sc-fold-in");
    if (foldIn) {
      foldIn.style.overflow = "hidden";
      foldIn.style.transition = "height .3s cubic-bezier(.4, 0, .2, 1)";
    }
    const setHeight = (collapsed, animate) => {
      if (!foldIn) return;
      if (!animate) {
        foldIn.style.transition = "none";
        foldIn.style.height = collapsed ? "0px" : "auto";
        void foldIn.offsetHeight;
        foldIn.style.transition = "height .3s cubic-bezier(.4, 0, .2, 1)";
        return;
      }
      if (collapsed) {
        const cur = foldIn.getBoundingClientRect().height;
        foldIn.style.height = cur + "px";
        void foldIn.offsetHeight;
        foldIn.style.height = "0px";
      } else {
        const h = foldIn.scrollHeight;
        foldIn.style.height = "0px";
        void foldIn.offsetHeight;
        foldIn.style.height = h + "px";
        setTimeout(() => {
          if (!card.classList.contains("collapsed")) foldIn.style.height = "auto";
        }, 330);
      }
    };
    const apply = (collapsed, animate) => {
      card.classList.toggle("collapsed", collapsed);
      head.setAttribute("aria-expanded", collapsed ? "false" : "true");
      setHeight(collapsed, animate !== false);
    };
    try { apply(localStorage.getItem(KEY) === "1", false); } catch (e) {}
    const toggle = () => {
      const next = !card.classList.contains("collapsed");
      apply(next, true);
      try { localStorage.setItem(KEY, next ? "1" : "0"); } catch (e) {}
    };
    head.addEventListener("click", (ev) => {
      if (ev.target.closest("button")) return;
      toggle();
    });
    head.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggle(); }
    });
  })();
  const _sbCloseBtn = document.querySelector("#sbClose");
  if (_sbCloseBtn) _sbCloseBtn.onclick = closeSidebar;
  const _sbMaskEl = _maskEl();
  if (_sbMaskEl) _sbMaskEl.onclick = closeSidebar;
  // 点侧栏里的菜单项后自动收起（手机上更顺手）
  _sbEl() && _sbEl().addEventListener("click", (ev) => {
    if (window.innerWidth > 768) return;
    if (ev.target.closest(".list-item") || ev.target.closest(".panel .btn")) {
      setTimeout(closeSidebar, 150);
    }
  });
  // 手机端（窄屏）默认把侧栏收起来，否则一打开就盖住半个屏幕（2026-11-09）
  if (window.innerWidth <= 768) {
    $("#sidebar").classList.add("hidden");
    // 手机屏：顶栏默认收起，别让三行控件吃掉半屏（点「▸ 展开」可拉开）
    const _tb = document.querySelector("#topbarToggle");
    if (_tb && !document.body.classList.contains("topbar-collapsed")) _tb.click();
  }

  // ---------- 拖拽文件到聊天框 ----------
  // 拖进来的**任何非图片/视频文件**都按"文档"处理：抽取正文当作本轮资料。
  // 这里刻意**不做扩展名白名单** —— 白名单会把没列到的类型静默丢掉，
  // 用户看到的就是"拖了完全没反应"。能不能读交给后端判断，读不出会明确说明原因。

  // 字数显示：不足 1000 就照实写，别四舍五入成"1k"（一份 50 字的文件显示"1k 字"很误导）
  function fmtChars(n) {
    n = Number(n || 0);
    return n >= 1000 ? (n / 1000).toFixed(1) + "k 字" : n + " 字";
  }

  async function addDocAttachment(f) {
    const chip = { name: f.name, text: "", chars: 0, loading: true };
    docs.push(chip);
    renderAttachments();
    try {
      const fd = new FormData();
      fd.append("file", f, f.name);
      const r = await fetch("/api/doc/extract", { method: "POST", body: fd });
      const d = await r.json();
      if (d.ok) {
        chip.text = d.text || "";
        chip.chars = d.chars || 0;
        chip.loading = false;
        chip.note = d.note || "";
      } else {
        // 抽不出文字（例如旧版 .doc/.wps）：如实告诉用户，别静默失败
        const i = docs.indexOf(chip);
        if (i >= 0) docs.splice(i, 1);
        showToast(`《${f.name}》读不出文字：${d.error || "格式不支持"}`, "warn");
      }
    } catch (e) {
      const i = docs.indexOf(chip);
      if (i >= 0) docs.splice(i, 1);
      showToast(`《${f.name}》上传失败：${e.message || e}`, "warn");
    }
    renderAttachments();
  }

  // 从剪贴板里找出"本机图片路径"（2026-11-09）
  // 不用正则：路径里反斜杠太多，跨层转义容易出错（已经被坑过一次）。
  const IMG_EXT = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"];
  function looksLikeImage(p) {
    const q = String(p || "").toLowerCase().replace(/\s+$/, "");
    return IMG_EXT.some((e) => q.endsWith(e));
  }
  function extractLocalPath(text, cb) {
    let t = String(text || "").trim().replace(/^"+|"+$/g, "");
    if (!t) {
      try {
        const html = (cb && cb.getData && cb.getData("text/html")) || "";
        const m = String(html).match(/src=["']([^"']+)["']/i);
        t = m ? m[1] : "";
      } catch (err) { t = ""; }
    }
    if (!t) return "";
    const low = t.toLowerCase();
    if (low.startsWith("file:///")) {
      let p = decodeURI(t.slice(8));
      if (looksLikeImage(p)) return p;
      return "";
    }
    if (/^[a-zA-Z]:/.test(t) && t.length > 3 && looksLikeImage(t)) return t;
    if (t.startsWith("\\\\") && looksLikeImage(t)) return t;
    return "";
  }

  // 把"本机路径"读成附件（后端 /api/local-file）
  async function addImageFromPath(path) {
    try {
      const rr = await fetch("/api/local-file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: path }),
      });
      const r = await rr.json();
      if (!r.ok) { showToast(r.error || "读取失败", "warn"); return; }
      if (images.indexOf(r.dataurl) >= 0) { showToast("这张图已经在附件里了", "warn"); return; }
      images.push(r.dataurl);
      renderAttachments();
      showToast("已添加：" + r.name, "ok");
    } catch (err) {
      showToast("读取失败：" + err.message, "err");
    }
  }

  function onDropFiles(files) {
    let list = files ? [...files] : [];
    if (!list.length) {
      // 别静默失败：拖进来却什么都没发生，用户只会以为功能坏了
      showToast("没有读到文件。请从资源管理器把文件直接拖到窗口里再松开。", "warn");
      return;
    }
    // ⚠️ **同一批里先去重**（2026-09-22 用户报"拖一张图结果贴上两张"）：
    //    剪贴板/拖拽源有时会同时给出同一个文件的多个表示（PNG + JPG、带/不带元数据），
    //    WebView2 下尤其常见 —— 按 名字+大小+修改时间 判重就够了。
    const seen = new Set();
    list = list.filter((f) => {
      if (!f) return false;
      const key = [f.name || "", f.size || 0, f.lastModified || 0].join("|");
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    list.forEach((f) => {
      if (!f) return;
      if (f.type && f.type.startsWith("image/")) {
        const reader = new FileReader();
        reader.onload = () => {
          const src = String(reader.result || "");
          // ⚠️ 再按**内容**兜一道：同一张图（字节完全相同）已经挂在那儿了就别重复挂。
          //    （跨批次也拦，因为"同一个图挂两遍"几乎总是误操作，用户不会这么干。）
          if (src && images.indexOf(src) >= 0) {
            showToast("这张图已经在附件里了，没有重复添加", "warn");
            return;
          }
          images.push(src);
          renderAttachments();
        };
        reader.readAsDataURL(f);
      } else if (/\.(mp4|avi|mkv|mov|webm|flv|wmv|m4v|ts)$/i.test(f.name || "")) {        // 视频：交给底部按钮处理逻辑保持一致（复用 videoInput）
        const dt = new DataTransfer(); dt.items.add(f);
        $("#videoInput").files = dt.files;
        $("#videoInput").dispatchEvent(new Event("change"));
      } else {
        // 其余一律当"文档"处理，**不再用扩展名白名单**
        // （以前白名单里没有的类型会被静默忽略，表现为"拖了没反应"）。
        // 能不能读由后端判定，读不出会明确告诉你原因。
        addDocAttachment(f);
      }
    });
  }
  // ---------- 拖拽导入：**整个窗口**都是拖放区 ----------
  // 为什么不绑在 #main 上（踩过）：只绑 #main 的话，拖到左侧边栏、顶部空白、
  // 底部提示这些**不在 #main 里的区域**就完全没人接事件，用户看到的
  // 就是"拖了半天一点反应都没有"。现在改成绑 document、并且用**捕获阶段** ——
  // 事件还没轮到别的元素处理就先被我们接住。
  const dropOverlay = $("#dropOverlay");
  let dragDepth = 0;            // dragenter/dragleave 会在子元素间反复触发，用计数收敛

  function dragHasFiles(e) {
    const dt = e.dataTransfer;
    if (!dt) return false;
    if (dt.types && [...dt.types].includes("Files")) return true;
    return !!(dt.items && [...dt.items].some((it) => it.kind === "file"));
  }
  function setDragging(on) {
    document.body.classList.toggle("dragging", !!on);
    if (dropOverlay) dropOverlay.classList.toggle("show", !!on);
  }
  document.addEventListener("dragenter", (e) => {
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    dragDepth++;
    setDragging(true);
  }, true);
  document.addEventListener("dragover", (e) => {
    if (!dragHasFiles(e)) return;
    e.preventDefault();                    // 不 preventDefault 就永远等不到 drop
    e.dataTransfer.dropEffect = "copy";
  }, true);
  document.addEventListener("dragleave", (e) => {
    if (!dragHasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) setDragging(false);
  }, true);
  document.addEventListener("drop", (e) => {
    dragDepth = 0;
    setDragging(false);
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    const dt = e.dataTransfer;
    let files = (dt && dt.files) ? [...dt.files] : [];
    if (!files.length && dt && dt.items) {
      // 少数环境下 files 是空的，得从 items 里捞（必须在任何 await 之前同步取）
      for (const it of dt.items) {
        if (it.kind === "file") { const f = it.getAsFile(); if (f) files.push(f); }
      }
    }
    // 拖到「开发台」里 → 当成"导入到项目"，不要塞进聊天附件
    // （在开发台里拖文件，用户的意图显然是"把这个文件加进项目"）
    const tgt = e.target;
    if (tgt && tgt.closest && tgt.closest(".studio") &&
        window.Studio && window.Studio.onDropFiles) {
      window.Studio.onDropFiles(files);
      return;
    }
    // 产物文件夹弹窗（2026-11-15）：拖进去 = 放进群文件夹并广播给全员。
    // 面板自己有 drop 监听（artUpload），这里直接放手 ——
    // 不 return 的话会**同时**当成聊天附件再传一遍（用户看到两份）。
    if (tgt && tgt.closest && tgt.closest("#hiveArt")) return;
    // 群聊模式：拖进来的文件属于这个群，别塞进单人模式的附件区
    if (window.__hiveMode && typeof window.__hiveOnDrop === "function") {
      window.__hiveOnDrop(files);
      return;
    }
    onDropFiles(files);
  }, true);

  // 再兜一层：拖到窗口任意位置都不要让浏览器"直接打开"这个文件 ——
  // 否则整个界面会被替换成文件内容，看起来像把应用弄坏了。
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  // ---------- 粘贴导入（万一拖放被宿主窗口吞掉，还有这条路）----------
  // 支持：复制文件后 Ctrl+V、截图后 Ctrl+V、复制图片后 Ctrl+V。
  document.addEventListener("paste", (e) => {
    const items = (e.clipboardData && e.clipboardData.items) || [];
    const files = [];
    for (const it of items) {
      if (it.kind === "file") { const f = it.getAsFile(); if (f) files.push(f); }
    }
    const text = (e.clipboardData && e.clipboardData.getData("text")) || "";
    if (files.length) {
      e.preventDefault();
      onDropFiles(files);
    } else {
      // 从资源管理器复制文件后粘贴，剪贴板里是**路径文本**，网页读不了。
      // 但本应用和文件在同一台机器上 —— 让后端按路径读（2026-11-09 用户报"无法传输文件"）。
      const lp = extractLocalPath(text, e.clipboardData);
      if (lp) {
        e.preventDefault();
        addImageFromPath(lp);
      } else if (text && text.length < 40 && /[\\/]/.test(text)) {
        // 像路径但读不了：说清楚怎么绕
        showToast("没认出这个路径的图片。可以用 📎 选文件，或把图片直接拖进来。", "warn");
      }
    }
  });

  // ---------- 图片库 ----------
  // 搜到的图 / 生成的图保存后集中在这里，可随时查看、放大、删除。
  const libGrid = $("#libGrid");
  const libHint = $("#libHint");

  async function loadLibrary() {
    if (!libGrid) return;
    let data;
    try {
      data = await api("/api/library/images");
    } catch (e) {
      return;
    }
    const items = (data && data.images) || [];
    if (libHint) {
      const st = (data && data.stats) || {};
      const mb = ((st.total_bytes || 0) / 1048576).toFixed(1);
      libHint.textContent = items.length
        ? `共 ${items.length} 张 · 占用 ${mb} MB · 点图可放大`
        : "还没有保存的图片。搜图或生成图片后，点「⭐ 保存到图库」即可留存。";
    }
    libGrid.innerHTML = "";
    items.forEach((m) => {
      const cell = document.createElement("div");
      cell.className = "lib-item";
      const tag = m.origin === "web" ? "🌐" : ((m.origin === "gen" || m.origin === "edit") ? "🎨" : "🖼️");
      cell.innerHTML = `
        <img src="/api/library/images/${m.id}/raw" alt="${m.name}" loading="lazy">
        <div class="lib-name" title="${m.name}">${tag} ${m.name}</div>
        <button class="lib-del" title="删除这张图">×</button>`;
      cell.querySelector("img").onclick = async () => {
        try {
          const d = await api("/api/library/images/" + m.id);
          if (d && d.b64) showLightbox("image/png", d.b64, tag + " " + m.name);
        } catch (e) { /* 忽略 */ }
      };
      cell.querySelector(".lib-del").onclick = async (e) => {
        e.stopPropagation();
        if (!confirm(`删除图片「${m.name}」？`)) return;
        await api("/api/library/images/" + m.id, { method: "DELETE" });
        loadLibrary();
        showToast("已删除", "ok");
      };
      libGrid.appendChild(cell);
    });
  }

  const libRefreshBtn = $("#libRefresh");
  if (libRefreshBtn) libRefreshBtn.onclick = loadLibrary;

  // 打开图片库所在的文件夹（就是图片实际保存的位置）
  const libOpenFolderBtn = $("#libOpenFolder");
  if (libOpenFolderBtn) {
    libOpenFolderBtn.onclick = () =>
      openFolderRequest("/api/library/open_folder", { method: "POST" });
  }

  // ---------- 知识库 ----------
  // 把 .txt/.md 丢进这个文件夹就会被检索到，**不需要导入操作** ——
  // 所以界面上最重要的一件事就是"让人知道该往哪放"，
  // 因此把目录路径直接显示出来，并提供一键打开。
  async function loadKb() {
    const list = $("#kbList"), pathEl = $("#kbPath"), hint = $("#kbHint");
    if (!list) return;
    try {
      const d = await api("/api/kb");
      if (pathEl) pathEl.textContent = d.dir || "";
      const docs = d.documents || [];
      if (hint) {
        hint.innerHTML = docs.length
          ? `已收录 <b>${docs.length}</b> 篇文档。把新的 .txt / .md 放进文件夹即自动生效。`
          : "还没有资料。把 .txt / .md 文件放进下面的文件夹即可，<b>不需要导入</b>。";
      }
      if (!docs.length) {
        list.innerHTML = '<p class="hint">（空）</p>';
        return;
      }
      list.innerHTML = "";
      // 知识库支持子文件夹（按课程 / 项目分类放）。
      // 有子文件夹就按文件夹分组，像资源管理器；只有根目录文件时照旧平铺 ——
      // 否则明明没分层却多出一行「📁 根目录」，反而更乱。
      const kbRow = (doc) => {
        const row = document.createElement("div");
        row.className = "kb-item" + (doc.indexed ? "" : " bad");
        const ext = (doc.ext || "").toLowerCase();
        const icon = ext === "pdf" ? "📕"
          : ["doc", "docx", "wps"].includes(ext) ? "📘"
          : ["xls", "xlsx", "et", "csv"].includes(ext) ? "📗"
          : ["ppt", "pptx", "dps"].includes(ext) ? "📙"
          : ["md", "markdown"].includes(ext) ? "📝" : "📄";
        row.innerHTML = `<span class="kb-ico">${icon}</span>
          <span class="kb-dot" aria-hidden="true"></span>
          <span class="kb-body">
            <span class="kb-name"></span>
            <span class="kb-sub"></span>
          </span>
          <span class="kb-size"></span>
          <button class="btn sm ghost danger kb-del" title="从知识库移除">×</button>`;
        const nameEl = row.querySelector(".kb-name");
        const subEl = row.querySelector(".kb-sub");
        nameEl.textContent = doc.filename || doc.id;
        // 卡片里文件名是省略号，悬停看完整相对路径（含子文件夹）+ 备注
        nameEl.title = (doc.rel || doc.filename || doc.id) +
          (doc.note ? "\n" + doc.note : "");
        // 副标题：字数 + 块数。块数 = 这篇在检索时有多少个独立可比对的位置，
        // 比字数更能说明检索粒度（1 篇切成 6 块，就能定位到具体段落）。
        if (doc.indexed) {
          subEl.textContent = fmtChars(doc.chars) + " 字 · " +
            (doc.chunks ? doc.chunks + " 块" : "未建索引");
        } else {
          subEl.textContent = doc.note || "读不出文字";  // 读不了要说清原因，不能让人以为没放进去
        }
        subEl.title = subEl.textContent;
        row.querySelector(".kb-size").textContent = fmtBytes(doc.size || 0);
        const rel = doc.rel || doc.filename || doc.id;
        row.querySelector(".kb-del").onclick = async () => {
          if (!confirm(`从知识库移除《${rel}》？\n（磁盘上的文件也会一起删掉）`)) return;
          // ⚠️ 用 rel（含文件夹）而不是 filename：子目录里可能有同名文件，
          // 只给文件名后端无法确定删哪一个（会拒绝执行）
          await api("/api/kb/" + encodeURIComponent(rel), { method: "DELETE" });
          loadKb();
        };
        return row;
      };
      if (!docs.some((d) => (d.folder || "").trim())) {
        docs.forEach((doc) => list.appendChild(kbRow(doc)));
      } else {
        // 分组顺序**照后端给的来**（后端会把「第一章」排在「第二章」前面）。
        // 前端自己 sort 的话，中文会按拼音排成 二、九、六、七、三… 看不懂。
        const groups = {};
        const order = [];
        docs.forEach((d) => {
          const k = d.folder || "";
          if (!groups[k]) { groups[k] = []; order.push(k); }
          groups[k].push(d);
        });
        order.forEach((folder) => {
          const head = document.createElement("div");
          head.className = "folder-head";
          head.textContent = "📁 " + (folder || "根目录");
          list.appendChild(head);
          groups[folder].forEach((doc) => list.appendChild(kbRow(doc)));
        });
      }
    } catch (e) { /* 静默 */ }
  }

  // 索引状态：后端 / 模型 / 维度 / 块数。放在知识库面板里，
  // 让用户一眼看出「向量检索到底有没有生效」，而不是猜。
  async function loadKbIndexStatus() {
    const el = $("#kbIndexStatus");
    if (!el) return;
    try {
      const d = await api("/api/kb/index_status");
      const s = (d && d.status) || {};
      if (!s.chunks) {
        // 用 textContent 而不是 innerHTML：s.error / s.model 是后端返回的字符串，
        // 拼进 HTML 有注入风险（哪怕来源可信，也没必要留这个口子）
        el.textContent = "索引未建立" +
          (s.error ? "：" + s.error : " —— 点上面「深度阅读（知识库）」");
        return;
      }
      el.textContent = s.chunks + " 块 / " + s.docs + " 篇 · " +
        ((!s.backend || s.embedded === false) ? "仅关键词"
          : (s.backend + " · " + s.model + " · " + s.dim + " 维"));
    } catch (e) {
      el.textContent = "";
    }
  }

  // 面板标题右侧的「⋯」菜单，知识库和生成文库共用。
  // 抽成一个函数是因为两边都要「点开 → 点外面或 Esc 收起」，
  // 各写一遍迟早行为不一致（一边能 Esc 一边不能）。
  function bindMoreMenu(btnId, menuId) {
    const btn = $("#" + btnId), menu = $("#" + menuId);
    if (!btn || !menu) return;
    const set = (show) => {
      menu.hidden = !show;
      btn.setAttribute("aria-expanded", show ? "true" : "false");
    };
    btn.onclick = (e) => { e.stopPropagation(); set(menu.hidden); };
    // 点菜单外面收起 —— 否则开着菜单去点别处，菜单一直挡着下面的列表
    document.addEventListener("click", (e) => {
      if (menu.hidden) return;
      if (menu.contains(e.target) || btn.contains(e.target)) return;
      set(false);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !menu.hidden) set(false);
    });
  }

  // ---------- 深度阅读（知识库 / 记忆库，2026-12-21）----------
  // 点一下 → 后端比对指纹、只重读有变化的 → 语义切块 → 向量化 → 核对 → 质检；
  // 前端轮询状态：正在更新… → 已更新完毕 + 结果 + 最后更新时间。
  function fmtDeepTime(ts) {
    if (!ts) return "";
    const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }
  function deepSummary(kind, r) {
    const v = r.verify || {}, q = r.qa || {};
    const okn = (v.checks || []).filter((c) => c.ok).length, tot = (v.checks || []).length;
    const rec = Math.round((q.recall || 0) * 100);
    if (kind === "kb") {
      return `重读 ${(r.processed || []).length} 篇（新增${r.added} 改动${r.changed} 改名${r.renamed} 删除${r.deleted}）` +
        ` · 核对 ${okn}/${tot} · 召回率 ${rec}%`;
    }
    return `条目 ${r.items} 条 · 核对 ${okn}/${tot} · 召回率 ${rec}%`;
  }
  function deepText(kind, s) {
    const label = kind === "kb" ? "知识库" : "记忆库";
    if (s.running) return `⏳ ${label}正在更新：${s.phase || "处理中"}…`;
    // ⚠️ 先判失败：last_ok=false 时 result 也可能有值（核对没过），
    // 原来先判 result 会把「核对未通过」显示成 ✅ 已更新完毕（复核 D5）
    if (s.last_ok === false || s.error) {
      const why = s.error || "核对/质检未通过";
      return `⚠️ ${label}更新未通过：${why}` +
        (s.result ? ` · ${deepSummary(kind, s.result)}` : "");
    }
    if (s.result) {
      const sug = s.result.suggest_subagent
        ? ` · 建议派子智能体：${s.result.subagent_reason || ""}` : "";
      return `✅ ${label}已更新完毕（${fmtDeepTime(s.finished_at)}）· ` +
        deepSummary(kind, s.result) + sug;
    }
    return "";
  }
  // 沙箱里能看到深度阅读（非主对话任务也要能点开看）—— 只在沙箱当前不是别的活时才占
  function sbxDeepOn() {
    try {
      const st = window.Sandbox && window.Sandbox._state;
      const tl = st && st.tl;
      return !!(tl && tl.live && String(tl.prompt || "").indexOf("深度阅读") === 0);
    } catch (e) { return false; }
  }
  async function pollDeep(kind, btn, stat, btnLabel) {
    const label = kind === "kb" ? "知识库" : "记忆库";
    let lastPhase = "";
    for (let i = 0; i < 300; i++) {
      let d = null;
      try { d = await api("/api/rag/deep_status?kind=" + kind); } catch (e) { /* 再等一轮 */ }
      const s = (d && d.status) || {};
      const t = deepText(kind, s);
      if (t) { stat.hidden = false; stat.textContent = t; }
      if (s.running && s.phase && s.phase !== lastPhase) {
        lastPhase = s.phase;
        if (sbxDeepOn()) window.Sandbox.event({ kind: "tool", label: "深度阅读·" + label, text: s.phase });
      }
      if (!s.running && (s.result || s.error)) {
        if (sbxDeepOn()) {
          window.Sandbox.event({ kind: "answer", text: t || ("深度阅读·" + label + " 结束") });
          window.Sandbox.end();
        }
        break;
      }
      await new Promise((r) => setTimeout(r, 1200));
    }
    if (btn) { btn.disabled = false; btn.textContent = btnLabel || "🔍 深度阅读"; }
  }
  // 两个入口（2026-12-22 拆开）：知识库 / 记忆库各管各的，各调各的接口
  async function startDeep(kind, btn, stat) {
    const label = kind === "kb" ? "知识库" : "记忆库";
    const btnLabel = "🔍 深度阅读（" + label + "）";
    const url = kind === "kb" ? "/api/kb/deep_read" : "/api/memory/deep_read";
    btn.disabled = true; btn.textContent = "⏳ 更新中…";
    if (stat) { stat.hidden = false; stat.textContent = "⏳ " + label + "正在更新…"; }
    // 在沙箱里开一条时间线（有别的活在跑就不抢）
    try {
      const sb = window.Sandbox, tl = sb && sb._state && sb._state.tl;
      if (sb && !(tl && tl.live)) {
        sb.begin("深度阅读 · " + label, {});
        sb.event({ kind: "tool", label: "深度阅读·" + label, text: "开始比对文件指纹…" });
      }
    } catch (e) { /* 沙箱画不出来不影响深度阅读 */ }
    try {
      const r = await api(url, { method: "POST", body: JSON.stringify({ trigger: "button" }) });
      const busy = r && r.busy === true;   // 只看 busy：启动成功时 status.running 也是 true，别把「启动成功」当「已在跑」
      if (busy) showToast(label + "正在更新中，请稍候", "warn");
    } catch (e) {
      showToast("启动深度阅读失败：" + (e.message || e), "warn");
      btn.disabled = false; btn.textContent = btnLabel;
      return;
    }
    await pollDeep(kind, null, stat, btnLabel);
    btn.disabled = false; btn.textContent = btnLabel;
    // 跑完刷新对应索引状态与列表（块数可能变了）—— 原来「重建索引」按钮的收尾工作
    try {
      if (kind === "kb") { loadKbIndexStatus(); loadKb(); }
      else { loadMemVecStat(); }
    } catch (e) { /* 刷新失败不影响结果 */ }
  }
  async function loadDeepLast(kind, stat) {
    if (!stat) return;
    try {
      const d = await api("/api/rag/deep_status?kind=" + kind);
      const s = (d && d.status) || {};
      const t = deepText(kind, s);
      if (t) { stat.hidden = false; stat.textContent = t; }
    } catch (e) { /* 静默 */ }
  }

  // 保存记忆后：后端返回 deepread 字段 → 立刻显示「正在更新」并开始轮询
  function showMemDeep(r) {
    const stat = $("#memDeepStat");
    if (!stat || !r || !r.deepread) return;
    if (r.deepread.error) {
      stat.hidden = false;
      stat.textContent = "⚠️ 记忆库更新启动失败：" + r.deepread.error;
      return;
    }
    stat.hidden = false;
    stat.textContent = r.deepread.started ? "⏳ 记忆库正在更新…"
      : "⏳ 记忆库更新中（本次写入已排队，更新完自动补上）…";
    pollDeep("mem", null, stat);
  }

  (function bindKbPanel() {
    const open = $("#kbOpenFolder");
    if (open) open.onclick = () =>
      openFolderRequest("/api/kb/open_folder", { method: "POST" });

    bindMoreMenu("kbMore", "kbMenu");
    // 点路径直接复制，省得手抄一长串 D:\...\data\kb
    const pathEl = $("#kbPath");
    if (pathEl) pathEl.onclick = async () => {
      const t = (pathEl.textContent || "").trim();
      if (!t) return;
      try {
        await navigator.clipboard.writeText(t);
        showToast("路径已复制", "ok");
      } catch (e) {
        showToast("复制失败，请手动选中路径", "warn");
      }
    };

    const rf = $("#kbRefresh");
    if (rf) rf.onclick = () => { loadKb(); loadKbIndexStatus(); };
    // 「重建索引」按钮已并入「深度阅读（知识库）」：它本身就是 比对指纹→切块→向量化→核对
    const kd = $("#kbDeepRead"), kds = $("#kbDeepStat");
    if (kd) kd.onclick = () => startDeep("kb", kd, kds);
    loadDeepLast("kb", kds);
    loadKbIndexStatus();
  })();


  // ---------- 音频库（TTS 产物）----------
  // 数据来自 /api/audio/list（data/tts 目录）；播放走 /api/tts/audio/{name}。
  let __auAudio = null;      // 当前正在播的 Audio 对象
  let __auPlaying = "";      // 正在播的文件名（用来切 ▶ / ⏸）
  let __auDir = "";          // data/tts 的绝对路径（后端 /api/audio/list 返回的 dir）

  async function loadAudioLib() {
    const box = $("#audioList");
    if (!box) return;
    let d;
    try {
      d = await api("/api/audio/list");
    } catch (e) {
      box.innerHTML = '<div class="hint">读取失败：' + escapeHtml(String(e.message || e)) + "</div>";
      return;
    }
    const files = (d && d.files) || [];
    __auDir = (d && d.dir) || __auDir;
    const hintEl = $("#audioHint");
    if (hintEl && __auDir) {
      hintEl.textContent = "语音合成和音乐生成的音频都放这里，点 ▶ 试听。保存位置：" + __auDir;
    }
    if (!files.length) {
      box.innerHTML = '<div class="hint">还没有音频。让我「读一下这段」就会生成到这里。</div>';
      return;
    }
    box.innerHTML = files.map((f) => {
      const kb = (f.bytes / 1024).toFixed(1);
      const playing = __auPlaying === f.name;
      return '<div class="list-item au-item" data-name="' + escapeHtml(f.name) + '">' +
        '<button type="button" class="au-play" title="试听">' + (playing ? "⏸" : "▶") + "</button>" +
        '<span class="au-name" title="' + escapeHtml(f.name) + '">' + escapeHtml(f.name) + "</span>" +
        '<span class="dl-meta">' + escapeHtml(f.modified) + " · " + kb + "KB</span>" +
        '<a class="au-dl" href="' + escapeHtml(f.url) + '" download title="下载">⬇</a>' +
        '<button type="button" class="au-loc" title="在文件夹中显示这个文件">📁</button>' +
        '<button type="button" class="au-ren" title="重命名">✏️</button>' +
        '<button type="button" class="dl-del" title="删除">🗑</button>' +
        "</div>";
    }).join("");
  }

  function auPlay(url, name) {
    if (__auAudio) { __auAudio.pause(); __auAudio = null; }
    if (__auPlaying === name) { __auPlaying = ""; loadAudioLib(); return; }   // 再点一次 = 停
    __auPlaying = name;
    __auAudio = new Audio(url);
    __auAudio.onended = () => { __auPlaying = ""; __auAudio = null; loadAudioLib(); };
    __auAudio.play().catch(() => {
      __auPlaying = ""; __auAudio = null; loadAudioLib(); showToast("播放失败", "warn");
    });
    loadAudioLib();
  }

  (() => {
    const box = $("#audioList"), rf = $("#audioRefresh");
    if (rf) rf.onclick = () => loadAudioLib();
    const ofb = $("#audioOpenFolder");
    if (ofb) ofb.onclick = () => openFolderRequest("/api/audio/open_folder", { method: "POST" });
    if (!box) return;
    box.addEventListener("click", async (ev) => {
      const item = ev.target.closest(".au-item");
      if (!item) return;
      const name = item.getAttribute("data-name") || "";
      if (ev.target.closest(".au-play")) {
        try {
          const d = await api("/api/audio/list");
          const hit = ((d && d.files) || []).find((x) => x.name === name);
          if (hit) auPlay(hit.url, name);
        } catch (e) { showToast("读取失败", "warn"); }
        return;
      }
      if (ev.target.closest(".au-loc")) {
        // 打开文件所在文件夹并**选中这个文件**（后端 /api/open_path 走 explorer /select）
        const sep = (__auDir || "").indexOf("\\") >= 0 ? "\\" : "/";
        const full = __auDir ? __auDir + sep + name : name;
        await openFolderRequest("/api/open_path",
          { method: "POST", body: JSON.stringify({ path: full }) });
        return;
      }
      if (ev.target.closest(".au-ren")) {
        const nn = prompt("新的文件名（扩展名会保留）", name.replace(/\.[^.]+$/, ""));
        if (!nn) return;
        try {
          const r = await api("/api/audio/rename",
            { method: "POST", body: JSON.stringify({ name: name, new_name: nn }) });
          showToast(r && r.ok ? "已重命名" : ((r && r.error) || "重命名失败"), r && r.ok ? "ok" : "warn");
          loadAudioLib();
        } catch (e) { showToast(String(e.message || e), "warn"); }
        return;
      }
      if (ev.target.closest(".dl-del")) {
        if (!confirm("删除这个音频？删掉找不回来。")) return;
        try {
          const r = await api("/api/audio/delete",
            { method: "POST", body: JSON.stringify({ name: name }) });
          if (r && r.ok) {
            if (__auPlaying === name) {
              if (__auAudio) __auAudio.pause();
              __auPlaying = ""; __auAudio = null;
            }
            showToast("已删除", "ok"); loadAudioLib();
          } else showToast((r && r.error) || "删除失败", "warn");
        } catch (e) { showToast(String(e.message || e), "warn"); }
        return;
      }
    });
  })();

  // ---------- 生成文库（模型产出的文件）----------
  // 刻意和知识库分开：知识库是用户的资料、只读；这里是模型的产出，可改可删可导出。
  let dlCurrent = "";

  // 生成文库整块可折叠：点标题收起 / 展开，动画由 CSS（grid-template-rows 0fr↔1fr）负责
  (() => {
    const panel = $("#doclibPanel"), btn = $("#dlToggle");
    if (!panel || !btn) return;
    // 把标题之后的内容整体包进 .dl-body > .dl-body-in —— 有这一层才能做连续的高度过渡
    const head = panel.querySelector(".sec-head");
    if (head && !panel.querySelector(".dl-body")) {
      const body = document.createElement("div");
      body.className = "dl-body"; body.id = "dlBody";
      const inner = document.createElement("div");
      inner.className = "dl-body-in";
      Array.prototype.slice.call(panel.children).forEach((n) => {
        if (n !== head) inner.appendChild(n);
      });
      body.appendChild(inner); panel.appendChild(body);
    }
    // 2026-11-12 用户报「前端没有音频栏」：生成文库默认展开时，7 个分类（40+ 文件）
    // 会把下面的「🎵 音频」挤出 900px 视口，滚到「软件/压缩包」看着就像到底了。
    // 改用 v2 这个 key + 默认收起，音频栏一进页面就在视野内；用户点标题展开后照旧记住。
    const KEY = "doclib.collapsed.v2";
    const apply = (closed, remember) => {
      panel.classList.toggle("collapsed", closed);
      btn.setAttribute("aria-expanded", closed ? "false" : "true");
      if (remember) { try { localStorage.setItem(KEY, closed ? "1" : "0"); } catch (e) {} }
    };
    let saved = "1";
    try { saved = localStorage.getItem(KEY) || "1"; } catch (e) {}
    if (saved === "1") apply(true, false);
    btn.onclick = () => apply(!panel.classList.contains("collapsed"), true);
    btn.onkeydown = (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); btn.onclick(); }
    };
    // 外部（如「在文件库中打开」）要定位文件时，先自动展开
    window.__dlExpand = () => { if (panel.classList.contains("collapsed")) apply(false, true); };
  })();

  async function loadDoclib(highlight) {
  // 2026-11-11 重构：改走「全量视图」—— 生成文库 + 工作区软件 + 生成图片，
  // 按类别分组、可展开收起、双击用本机程序打开。旧实现保留在 loadDoclibLegacy。
  return __dlLoadAll(highlight);
    const list = $("#dlList");
    if (!list) return;
    if (highlight) dlCurrent = highlight;
    let d;
    try {
      d = await api("/api/doclib/files");
    } catch (e) {
      list.innerHTML = '<div class="hint">读取失败：' + escapeHtml(String(e.message || e)) + "</div>";
      return;
    }
    const files = d.files || [];
    if (!files.length) {
      list.innerHTML = '<div class="hint">还没有文件。让模型「把这篇作文写成文档」' +
        '或者「给我一个 Python 模块」，它就会存到这里。</div>';
      return;
    }
    const dlRow = (f) => {
      // 注意反斜杠只有一个：`/\\.(docx)$/` 是"反斜杠+任意字符+docx"，
      // 永远匹配不上 .docx（早先过度转义留下的坑，这里修掉）
      const icon = /\.(docx)$/i.test(f.name) ? "📄"
        : /\.(md|markdown)$/i.test(f.name) ? "📝"
        : /\.(py|js|ts|java|c|cpp|go|rs|sh|bat|ps1)$/i.test(f.name) ? "💻"
        : /\.(json|csv|yml|yaml|ini)$/i.test(f.name) ? "🗂" : "📃";
      return `<div class="list-item dl-item${f.rel === dlCurrent ? " active" : ""}" data-rel="${escapeHtml(f.rel)}">` +
        `<span class="dl-icon">${icon}</span>` +
        `<span class="dl-name" title="${escapeHtml(f.rel)}">${escapeHtml(f.name)}</span>` +
        `<span class="dl-meta">${escapeHtml(f.modified)} · ${(f.size / 1024).toFixed(1)}KB</span>` +
        `<button type="button" class="dl-del" data-rel="${escapeHtml(f.rel)}" title="删除">🗑</button></div>`;
    };
    // 同知识库：有子文件夹才分组显示
    if (!files.some((f) => (f.folder || "").trim())) {
      list.innerHTML = files.map(dlRow).join("");
    } else {
      // 同知识库：顺序按后端给的来，别在前端重排
      const groups = {};
      const order = [];
      files.forEach((f) => {
        const k = f.folder || "";
        if (!groups[k]) { groups[k] = []; order.push(k); }
        groups[k].push(f);
      });
      // 文件夹可点开/收起（手机上没有资源管理器，"查看文件夹"就是展开这一组）2026-11-09
      list.innerHTML = order
        .map((folder) =>
          `<button type="button" class="folder-head" data-folder="${escapeHtml(folder)}">` +
          `<span class="fh-arrow">▾</span> 📁 ${escapeHtml(folder || "根目录")}` +
          `<span class="fh-count">${groups[folder].length}</span></button>` +
          `<div class="folder-body" data-folder="${escapeHtml(folder)}">` +
          groups[folder].map(dlRow).join("") + "</div>")
          // __probe__
        .join("");
    }
    // 文件夹展开/收起
    // 目录默认收起：列表里只看到目录名，点一下展开、再点收起 2026-11-09
    list.querySelectorAll(".folder-body").forEach((b) => b.classList.add("collapsed"));
    list.querySelectorAll(".folder-head .fh-arrow").forEach((a) => { a.textContent = "▸"; });
    // 要定位某个文件时，自动展开它所在的那一组（默认收起状态看不到高亮项）
    if (highlight) {
      const hit = list.querySelector('.folder-body .dl-item[data-rel="' + String(highlight).replace(/"/g, '\\"') + '"]');
      const box = hit && hit.closest(".folder-body");
      if (box) {
        box.classList.remove("collapsed");
        const head = box.previousElementSibling;
        if (head && head.classList.contains("folder-head")) {
          const ar = head.querySelector(".fh-arrow");
          if (ar) ar.textContent = "▾";
        }
      }
    }
    list.querySelectorAll(".folder-head").forEach((h) => {
      h.onclick = () => {
        const body = list.querySelector('.folder-body[data-folder="' +
          (h.dataset.folder || "").replace(/"/g, '\\"') + '"]');
        if (!body) return;
        body.style.maxHeight = body.scrollHeight + "px";
        void body.offsetHeight;
        const closed = body.classList.toggle("collapsed");
        h.querySelector(".fh-arrow").textContent = closed ? "▸" : "▾";
        // 高度过渡：收起时过渡到 0；展开时过渡到实测高度，动画结束后放开为 none（否则内容变多会被截断）
        if (closed) setTimeout(() => { body.style.maxHeight = "0px"; }, 0);
        else {
          body.style.maxHeight = body.scrollHeight + "px";
          setTimeout(() => {
            if (!body.classList.contains("collapsed")) body.style.maxHeight = "none";
          }, 340);
        }
      };
    });
    list.querySelectorAll(".dl-del").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.stopPropagation();
        const rel = btn.dataset.rel;
        if (!confirm("删除《" + rel + "》？\n（会移进回收站，需要时能捞回来）")) return;
        try {
          await api("/api/doclib/delete", { method: "POST",
            body: JSON.stringify({ rel: rel }) });
          showToast("已删除（在回收站里）", "ok");
          if (dlCurrent === rel) { const ed = $("#dlEditor"); if (ed) ed.hidden = true; dlCurrent = ""; }
          loadDoclib();
        } catch (e) {
          showToast("删除失败：" + (e.message || e), "err");
        }
      };
    });
    list.querySelectorAll(".dl-item").forEach((el) => {
      el.onclick = () => openDoclibFile(el.dataset.rel);
      // 双击：用本机默认程序直接打开（Word/PPT/Excel 双击即开，不用去文件夹里翻）
      el.ondblclick = () => {
        if (window.__Artifacts && window.__Artifacts.openWithSystem) {
          window.__Artifacts.openWithSystem(el.dataset.rel);
        }
      };
    });
  }

  // ---------- 生成文库 · 全量视图（2026-11-11 重构）----------
  // 用户要求：① 文库要有文本 / PPT / Excel / Word / 图片 / 软件等**所有**产出；
  //          ② 双击直接用本机程序打开；③ 按类别展开与收起（默认全部收起）。
  // 数据来自 /api/doclib/all（后端聚合 文库 + 工作区项目 + 生成图片，只读、不动磁盘）。
  const DL_CATS = [
    ["recent", "🕒 最近生成"],
    ["doc", "📄 文档"],
    ["ppt", "📊 演示文稿"],
    ["sheet", "📈 表格"],
    ["text", "📝 文本"],
    ["code", "💻 代码"],
    ["image", "🖼 图片 / 视频"],
    ["software", "📦 软件 / 压缩包"],
    ["other", "📎 其它"],
  ];
  const DL_OPEN_KEY = "doclib.openCats";
  let dlAll = [], dlById = {}, dlCurrentId = "";

  function dlOpenSet() {
    try {
      const raw = localStorage.getItem(DL_OPEN_KEY);
      if (raw) return new Set(JSON.parse(raw) || []);
    } catch (e) { /* 读不到就按默认：全部收起 */ }
    return new Set();
  }
  function dlSaveOpen(set) {
    try { localStorage.setItem(DL_OPEN_KEY, JSON.stringify(Array.from(set))); } catch (e) {}
  }
  function dlSizeText(b) {
    const n = Number(b) || 0;
    if (n >= 1048576) return (n / 1048576).toFixed(1) + "MB";
    if (n >= 1024) return (n / 1024).toFixed(0) + "KB";
    return n + "B";
  }
  function dlIconOf(f) {
    const m = { doc: "📄", ppt: "📊", sheet: "📈", text: "📝",
                code: "💻", image: "🖼", software: "📦", other: "📎" };
    return m[f.cat] || "📎";
  }
  function dlCatLabel(key) {
    for (let i = 0; i < DL_CATS.length; i++) if (DL_CATS[i][0] === key) return DL_CATS[i][1];
    return key;
  }
  function dlRowHtml(f) {
    const sub = f.src === "ws" ? (f.project || "") : (f.folder || "");
    const tag = (f.src === "ws" ? '<span class="dl-tag">软件</span>'
      : (f.src === "img" ? '<span class="dl-tag">生成图</span>' : "")) +
      (f.runnable ? '<span class="dl-run">▶ 双击运行</span>' : "");
    return '<div class="list-item dl-item' + (f.id === dlCurrentId ? " active" : "") +
      '" data-id="' + escapeHtml(f.id) + '" data-rel="' +
      escapeHtml(f.src === "lib" ? f.rel : "") +
      '" title="' + (f.runnable ? "双击直接运行：" : "双击用本机程序打开：") +
      escapeHtml(f.name) + '">' +
      '<span class="dl-icon">' + dlIconOf(f) + '</span>' +
      '<span class="dl-main"><span class="dl-name">' + escapeHtml(f.name) + '</span>' +
      '<span class="dl-sub">' + (sub ? escapeHtml(sub) + " · " : "") +
      escapeHtml(f.modified) + " · " + dlSizeText(f.size) +
      (tag ? " " + tag : "") + '</span></span>' +
      (f.editable ? '<button type="button" class="dl-del" data-rel="' +
        escapeHtml(f.rel) + '" title="删除">🗑</button>' : "") +
      '</div>';
  }
  function dlCatBlock(key, items, opened) {
    return '<div class="dl-cat' + (opened ? " open" : "") + '" data-cat="' + key + '">' +
      '<button type="button" class="dl-cat-head" data-cat="' + key + '" aria-expanded="' +
      (opened ? "true" : "false") + '">' +
      '<span class="dl-cat-arrow">' + (opened ? "▾" : "▸") + '</span>' +
      '<span class="dl-cat-name">' + dlCatLabel(key) + '</span>' +
      '<span class="dl-cat-count">' + items.length + '</span></button>' +
      '<div class="dl-cat-body">' + items.map(dlRowHtml).join("") + '</div></div>';
  }

  async function dlOpenWithSystem(id) {
    const f = dlById[id];
    if (!f) return;
    showToast((f.runnable ? "正在启动程序：" : "正在用本机程序打开：") + f.name, "");
    try {
      const r = await api("/api/doclib/open_any", { method: "POST",
        body: JSON.stringify({ id: id }) });
      if (r && r.opened) showToast("已打开：" + f.name, "ok");
      else showToast((r && r.detail) || "无法直接打开这个文件", "warn");
    } catch (e) {
      showToast("打开失败：" + (e.message || e), "warn");
    }
  }

  async function dlSelect(id) {
    const f = dlById[id];
    if (!f) return;
    dlCurrentId = id;
    document.querySelectorAll(".dl-item").forEach((el) =>
      el.classList.toggle("active", el.dataset.id === id));
    // 文本 / 代码：面板内打开可编辑；Office、软件、图片：提示双击用本机程序打开
    if (f.editable && (f.cat === "text" || f.cat === "code" || f.cat === "other")) {
      await openDoclibFile(f.rel);
    } else {
      showToast("双击「" + f.name + "」用本机程序打开", "");
    }
  }

  async function dlDelete(rel) {
    if (!rel) return;
    if (!confirm("删除《" + rel + "》？\n（会移进回收站，需要时能捞回来）")) return;
    try {
      await api("/api/doclib/delete", { method: "POST",
        body: JSON.stringify({ rel: rel }) });
      showToast("已删除（在回收站里）", "ok");
      if (dlCurrent === rel) {
        const ed = $("#dlEditor"); if (ed) ed.hidden = true; dlCurrent = "";
      }
      loadDoclib();
    } catch (e) {
      showToast("删除失败：" + (e.message || e), "err");
    }
  }

  async function __dlLoadAll(highlight) {
    const list = $("#dlList");
    if (!list) return;
    let d;
    try {
      d = await api("/api/doclib/all");
    } catch (e) {
      list.innerHTML = '<div class="hint">读取失败：' +
        escapeHtml(String(e.message || e)) + "</div>";
      return;
    }
    dlAll = d.files || [];
    dlById = {};
    dlAll.forEach((f) => { dlById[f.id] = f; });
    if (!dlAll.length) {
      list.innerHTML = '<div class="hint">还没有任何产出。让模型写文档、做 PPT / Excel、' +
        '写代码或做软件，产物都会出现在这里（工作区项目和生成的图片也算）。</div>';
      return;
    }
    // 旧调用传的是文库内 rel（「在文件库中定位」），换算成新 id
    if (highlight) {
      const hit = dlAll.find((f) => f.src === "lib" && f.rel === highlight);
      if (hit) dlCurrentId = hit.id;
    }
    const open = dlOpenSet();
    const byCat = {};
    dlAll.forEach((f) => { (byCat[f.cat] = byCat[f.cat] || []).push(f); });
    const recent = (d.recent || []).map((id) => dlById[id]).filter(Boolean);
    // 定位时自动展开它所在的类别，否则收起状态下看不见高亮项
    if (highlight && dlCurrentId) {
      const hit = dlById[dlCurrentId];
      if (hit) {
        open.add(hit.cat);
        if (recent.some((x) => x.id === hit.id)) open.add("recent");
        dlSaveOpen(open);
      }
    }
    let html = "";
    if (recent.length) html += dlCatBlock("recent", recent, open.has("recent"));
    DL_CATS.forEach((pair) => {
      const key = pair[0];
      if (key === "recent") return;
      const arr = byCat[key] || [];
      if (arr.length) html += dlCatBlock(key, arr, open.has(key));
    });
    list.innerHTML = html;

    list.querySelectorAll(".dl-cat-head").forEach((h) => {
      h.onclick = () => {
        const box = h.parentElement;
        const key = h.dataset.cat;
        const isOpen = box.classList.toggle("open");
        h.setAttribute("aria-expanded", isOpen ? "true" : "false");
        const ar = h.querySelector(".dl-cat-arrow");
        if (ar) ar.textContent = isOpen ? "▾" : "▸";
        const set = dlOpenSet();
        if (isOpen) set.add(key); else set.delete(key);
        dlSaveOpen(set);
      };
    });
    list.querySelectorAll(".dl-item").forEach((el) => {
      el.onclick = () => dlSelect(el.dataset.id);
      // 双击：一律用本机默认程序打开（Word/PPT/Excel/zip/exe 都是双击即开）
      el.ondblclick = () => dlOpenWithSystem(el.dataset.id);
    });
    list.querySelectorAll(".dl-del").forEach((btn) => {
      btn.onclick = (ev) => { ev.stopPropagation(); dlDelete(btn.dataset.rel); };
    });
    if (highlight) {
      const esc = String(highlight).replace(/"/g, '\\"');
      const hit = list.querySelector('.dl-item[data-rel="' + esc + '"]');
      if (hit) {
        hit.classList.add("dl-flash");
        setTimeout(() => hit.classList.remove("dl-flash"), 2600);
      }
    }
  }

  async function openDoclibFile(rel) {
    dlCurrent = rel;
    let d;
    try {
      d = await api("/api/doclib/file?rel=" + encodeURIComponent(rel));
    } catch (e) {
      // docx 这类二进制文件读不出文本是正常的，给一条能走的出路
      showToast("这个文件读不出正文（可能是 Word/表格这类）。可以直接下载或导出。", "warn");
      return;
    }
    $("#dlEditor").hidden = false;
    $("#dlEditorName").textContent = d.rel + "（" + (d.chars || 0) + " 字）";
    $("#dlText").value = d.text || "";
    document.querySelectorAll(".dl-item").forEach((el) =>
      el.classList.toggle("active", el.dataset.rel === rel));
  }

  // ================= 数字人解说员：文档 / PPT 一键「讲给我听」 =================
  // 用户痛点：文档 / PPT 生成完还得自己读，长文档很费时间；数字人只在独立入口用。
  // 这里把两者接起来：文档面板点「🎬 讲给我听」→ 后端分段合成 → 本面板里播。
  //
  // 进度为什么是「估」的：/api/avatar2/narrate 是一次同步请求（后端分段合成要十几秒），
  // 中途拿不到真实百分比。所以按已用时间往 90% 爬，剩下的 10% 留给最后拼接 ——
  // 宁可标成「≈」，也不要假装精确（假进度条比没有进度条更让人恼火）。
  let narrTimer = null;
  let narrT0 = 0;
  let narrBusy = false;

  function narrHint(msg) {
    const h = $("#narrHint");
    if (h) h.textContent = msg || "";
  }

  function narrProg(pct) {
    const f = $("#narrProgFill");
    if (f) f.style.width = Math.max(0, Math.min(100, pct)).toFixed(1) + "%";
  }

  function narrStopTick() {
    if (narrTimer) { clearInterval(narrTimer); narrTimer = null; }
  }

  // 估算成片时长：音频约 4.5 字/秒，每段多算 1.5 秒渲染开销（和后端口径一致）
  function narrEstSec(chars, segments) {
    return Math.max(6, Math.round(Number(chars || 0) / 4.5 + Number(segments || 1) * 1.5));
  }

  function narrShow(on) {
    const p = $("#narrPanel");
    if (!p) return;
    p.hidden = !on;
    if (on) loadNarrations();
  }

  // 讲解视频的播放地址：GET /api/avatar2/narration/{name}（FileResponse，支持 Range
  // 所以 <video> 能拖动进度条）。后端返回里也带 url，但这里统一自己拼一份 ——
  // 后端换了存放目录 / 前缀只要改这一处，播放列表和「刚讲完立刻播」走的是同一条路径。
  function narrUrl(name, fallback) {
    const n = String(name || "");
    if (!n) return String(fallback || "");
    return "/api/avatar2/narration/" + encodeURIComponent(n);
  }

  function narrPlayItem(it) {
    const v = $("#narrVideo");
    if (!v || !it || !(it.name || it.url)) return;
    narrShow(true);
    v.hidden = false;
    v.src = narrUrl(it.name, it.url);
    v.play().catch(() => {});
    narrHint("讲解视频：" + (it.doc_name || it.doc || it.name || ""));
    const d = $("#narrDownload");
    if (d) { d.href = narrUrl(it.name, it.url); d.hidden = false; }
    const meta = $("#narrMeta");
    if (meta) {
      const bits = [];
      if (it.duration) bits.push("时长 " + Math.round(it.duration) + " 秒");
      if (it.sentences) bits.push(it.sentences + " 句");
      if (it.chars) bits.push(it.chars + " 字");
      if (it.mtime) bits.push(it.mtime);
      meta.textContent = bits.join(" · ");
    }
    narrProg(100);
  }

  async function loadNarrations() {
    const box = $("#narrHist");
    if (!box) return;
    let items = [];
    try {
      const d = await api("/api/avatar2/narrations");
      items = d.items || [];
    } catch (e) { items = []; }
    box.textContent = "";
    if (!items.length) {
      const e = document.createElement("div");
      e.className = "hint";
      e.textContent = "还没讲过文档。打开文库里的一个文档 / PPT，点「🎬 讲给我听」。";
      box.appendChild(e);
      return;
    }
    items.forEach((it) => {
      const row = document.createElement("div");
      row.className = "narr-item";
      const b = document.createElement("button");
      b.type = "button";
      b.className = "narr-item-play";
      b.textContent = "▶ " + (it.doc_name || it.doc || it.name);
      b.title = "播放这条讲解";
      b.onclick = () => narrPlayItem(it);
      row.appendChild(b);
      const m = document.createElement("span");
      m.className = "narr-item-meta";
      m.textContent = (it.duration ? Math.round(it.duration) + " 秒" : "")
        + (it.mtime ? " · " + it.mtime : "");
      row.appendChild(m);
      const del = document.createElement("button");
      del.type = "button";
      del.className = "narr-item-del";
      del.textContent = "🗑";
      del.title = "删掉这条讲解视频";
      del.onclick = async (ev) => {
        ev.stopPropagation();
        del.disabled = true;
        try {
          await api("/api/avatar2/narration/delete", {
            method: "POST", body: JSON.stringify({ name: it.name }),
          });
          showToast("已删除：" + (it.doc_name || it.name), "ok");
          const v = $("#narrVideo");
          if (v && (v.src || "").indexOf(encodeURIComponent(it.name)) >= 0) {
            v.pause(); v.hidden = true; v.removeAttribute("src");
          }
          loadNarrations();
        } catch (e) {
          del.disabled = false;
          showToast("删除失败：" + String(e.message || e), "warn");
        }
      };
      row.appendChild(del);
      box.appendChild(row);
    });
  }

  // 给文档面板「🎬 讲给我听」用的主入口
  async function playNarration(docRel, style) {
    const rel = String(docRel || dlCurrent || "");
    if (!rel) { showToast("先打开一个文档，再点「讲给我听」", "warn"); return; }
    if (narrBusy) { showToast("上一份还在讲，等它讲完", "warn"); return; }
    narrBusy = true;
    const sel = $("#narrStyle");
    const sty = style !== undefined ? style : (sel ? sel.value : "");
    const v = $("#narrVideo");
    if (v) { v.pause(); v.hidden = true; v.removeAttribute("src"); }
    const d = $("#narrDownload");
    if (d) d.hidden = true;
    const meta = $("#narrMeta");
    if (meta) meta.textContent = "";
    narrShow(true);
    narrProg(0);
    narrHint("正在把《" + rel + "》讲成视频…（分段合成，通常十几秒）");
    narrT0 = Date.now();
    narrStopTick();
    narrTimer = setInterval(() => {
      const used = (Date.now() - narrT0) / 1000;
      // 渐近曲线：越接近 90% 爬得越慢，不会「卡在 99% 骗人」
      narrProg(90 * (1 - Math.exp(-used / 12)));
      narrHint("正在把《" + rel + "》讲成视频… 已用 " + Math.round(used) + " 秒");
    }, 400);
    try {
      const r = await api("/api/avatar2/narrate", {
        method: "POST",
        body: JSON.stringify({
          doc_id: rel,
          style: sty || "",
          max_chars: 900,
          max_segments: 5,
        }),
      });
      narrStopTick();
      if (!r.ok) throw new Error(r.error || "合成失败");
      narrProg(100);
      const bits = [];
      if (r.duration) bits.push("时长 " + Math.round(r.duration) + " 秒");
      if (r.sentences) bits.push(r.sentences + " 句");
      if (r.parts) bits.push(r.parts + " 段");
      if (r.truncated) {
        bits.push("长文档只讲了前 " + r.chars + " 字（共 " + r.total_chars + " 字）");
      }
      narrHint("讲完了：" + (r.doc_name || rel));
      if (meta) meta.textContent = bits.join(" · ");
      if (v) {
        v.hidden = false;
        v.src = r.url;
        v.play().catch(() => {});
      }
      if (d) { d.href = r.url; d.hidden = false; }
      showToast("讲解视频好了（" + Math.round(r.duration || 0) + " 秒）", "ok");
      loadNarrations();
      return r;
    } catch (e) {
      narrStopTick();
      narrProg(0);
      narrHint("讲解失败：" + String(e.message || e));
      showToast("讲解失败：" + String(e.message || e), "warn");
      return null;
    } finally {
      narrBusy = false;
    }
  }
  window.playNarration = playNarration;      // 别的面板（对话卡片等）也能调

  (function bindNarrationPanel() {
    const p = $("#narrPanel");
    if (!p) return;
    const c = $("#narrClose");
    if (c) c.onclick = () => {
      const v = $("#narrVideo");
      if (v) v.pause();
      narrShow(false);
    };
    const d = $("#narrDownload");
    if (d) d.onclick = async (ev) => {
      const url = d.getAttribute("href") || "";
      if (!url) return;
      ev.preventDefault();
      if (window.__saveViaDesktop && await window.__saveViaDesktop(url)) return;
      window.open(url, "_blank");
    };
  })();

  (function bindDoclibPanel() {
    const wrap = $("#doclibPanel");
    if (!wrap) return;
    bindMoreMenu("dlMore", "dlMenu");
    const open = $("#dlOpenFolder");
    if (open) open.onclick = () =>
      openFolderRequest("/api/doclib/open_folder", { method: "POST" });
    const rf = $("#dlRefresh");
    if (rf) rf.onclick = () => loadDoclib();
    const bk = $("#dlBackup");
    if (bk) bk.onclick = async () => {
      try {
        const r = await api("/api/doclib/backup", { method: "POST" });
        showToast(`已备份 ${r.count} 个文件到 ${r.path}`, "ok");
      } catch (e) { showToast("备份失败：" + String(e.message || e), "warn"); }
    };
    const close = $("#dlCloseBtn");
    if (close) close.onclick = () => { $("#dlEditor").hidden = true; dlCurrent = ""; };
    const save = $("#dlSaveBtn");
    if (save) save.onclick = async () => {
      if (!dlCurrent) return;
      try {
        await api("/api/doclib/file", { method: "POST",
          body: JSON.stringify({ rel: dlCurrent, text: $("#dlText").value }) });
        showToast("已保存（原内容自动备份）", "ok");
        loadDoclib();
      } catch (e) { showToast("保存失败：" + String(e.message || e), "warn"); }
    };
    // 「🎬 讲给我听」：把当前文档交给数字人讲（后端读的是磁盘上的文件，
    // 所以先把编辑框的内容存一下，否则讲的是上一版）
    const narrBtn = $("#dlNarrate");
    if (narrBtn) narrBtn.onclick = async () => {
      if (!dlCurrent) { showToast("先打开一个文档再点「讲给我听」", "warn"); return; }
      narrBtn.disabled = true;
      try {
        try {
          await api("/api/doclib/file", { method: "POST",
            body: JSON.stringify({ rel: dlCurrent, text: $("#dlText").value }) });
        } catch (e) { /* Word/PPT 这类写不进去很正常，直接按原文件讲 */ }
        await playNarration(dlCurrent);
      } finally { narrBtn.disabled = false; }
    };

    const docx = $("#dlDocxBtn");
    if (docx) docx.onclick = async () => {
      if (!dlCurrent) return;
      docx.disabled = true;
      try {
        // 先把当前编辑框的内容存下来，再导出 —— 否则导出的还是旧版本
        await api("/api/doclib/file", { method: "POST",
          body: JSON.stringify({ rel: dlCurrent, text: $("#dlText").value }) });
        const r = await api("/api/doclib/export_docx", { method: "POST",
          body: JSON.stringify({ rel: dlCurrent }) });
        showToast("已导出：" + r.rel + "（WPS / Word 都能打开）", "ok");
        // ⚠️ 这里**不能**传 r.rel：loadDoclib 会把 dlCurrent 指到那个新 .docx 上，
        // 下次点「保存」就会把文本正文写进 .docx 文件、把刚导出的 Word 冲掉。
        // 保持 dlCurrent 仍指向原文本文件，新文件靠列表按时间倒序自然置顶。
        loadDoclib();
      } catch (e) { showToast("导出失败：" + String(e.message || e), "warn"); }
      finally { docx.disabled = false; }
    };
    const dl = $("#dlDownload");
    if (dl) dl.onclick = async () => {
      if (!dlCurrent) return;
      const url = "/api/doclib/download?rel=" + encodeURIComponent(dlCurrent);
      // 桌面壳里 window.open 会被丢给外部浏览器（OpenExternalLinksInBrowser），
      // 先试原生另存为；没有桥再退回原来的行为。
      if (await window.__saveViaDesktop(url)) return;
      window.open(url, "_blank");
    };
    const cp = $("#dlCopyBtn");
    if (cp) cp.onclick = async () => {
      if (!dlCurrent) return;
      // 预填「原名-副本」：想改名就改，直接回车也能用
      const dot = dlCurrent.lastIndexOf(".");
      const guess = dot > 0
        ? dlCurrent.slice(0, dot) + "-副本" + dlCurrent.slice(dot)
        : dlCurrent + "-副本";
      const name = await showInputDialog({
        title: "复制为",
        tip: "会在原位置生成一份新文件，原文件不动。名字可以改，也可带子目录（如 草稿/第二版.md）。",
        value: guess,
        okText: "复制",
        placeholder: "新文件名",
      });
      if (!name || name === dlCurrent) return;
      cp.disabled = true;
      try {
        const r = await api("/api/doclib/copy", { method: "POST",
          body: JSON.stringify({ rel: dlCurrent, new_rel: name }) });
        showToast("已复制为：" + r.to, "ok");
        await loadDoclib();
        // 文本类直接打开新文件（复制完通常就是要接着改它）；
        // Word/表格这类读不出正文，只刷新列表，免得弹一句"读不出正文"扫兴。
        if (/\.(md|markdown|txt|json|csv|log|ini|cfg|ya?ml|py|js|ts|html?|css|sql|sh|bat)$/i.test(r.to)) {
          await openDoclibFile(r.to);
        }
      } catch (e) { showToast("复制失败：" + String(e.message || e), "warn"); }
      finally { cp.disabled = false; }
    };
    const del = $("#dlDelBtn");
    if (del) del.onclick = async () => {
      if (!dlCurrent) return;
      if (!confirm("删除《" + dlCurrent + "》？\n（会移进回收站，需要时能捞回来）")) return;
      try {
        await api("/api/doclib/delete", { method: "POST",
          body: JSON.stringify({ rel: dlCurrent }) });
        showToast("已删除（在回收站里）", "ok");
        $("#dlEditor").hidden = true;
        dlCurrent = "";
        loadDoclib();
      } catch (e) { showToast("删除失败：" + String(e.message || e), "warn"); }
    };
  })();


  // ---------- 多会话管理 ----------
  // 每个会话互相独立（各自的消息与上下文），全部持久化在后端，
  // 程序重启后自动恢复上次使用的会话。
  const sessionsListEl = $("#sessionsList");

  // 界面渲染 + 送给后端的上下文条数。
  // ⚠️ 原来是 20（=10 轮），实测太短：聊到十几轮以后模型就开始"忘了前面说的话"。
  // 真正兜底的是后端的 token 预算（_trim_history_to_budget），
  // 它装不下会自动裁并压成摘要 —— 所以这里可以放心放宽。
  const RECENT_SHOW = 40;

  /** 把历史消息渲染到界面，并同步为上下文。返回实际渲染条数。 */
  function renderHistory(msgs) {
    clearThinkDock();
    messagesEl.innerHTML = "";
    history.length = 0;
    const shown = (msgs || []).slice(-RECENT_SHOW);
    const hidden = (msgs || []).length - shown.length;
    if (hidden > 0) {
      const tip = document.createElement("div");
      tip.className = "msg bot";
      tip.innerHTML = `<div class="bubble fold-tip">📁 更早的 ${hidden} 条记录已折叠（要点已存入长期记忆）</div>`;
      messagesEl.appendChild(tip);
    }
    shown.forEach((m) => {
      if ((m.role === "user" || m.role === "assistant") && m.content) {
        addMsg(m.role, m.content);
        history.push({ role: m.role, content: m.content });
      }
    });
    scrollBottom(true);        // 切会话是主动行为 → 强制回到底部
    return shown.length;
  }

  async function loadSessions() {
    let data;
    try {
      data = await api("/api/sessions");
    } catch (e) {
      return [];
    }
    const list = (data && data.sessions) || [];
    // ⚠️⚠️ 这里会**悄悄换掉当前会话**：localStorage 里没有 id、或那个会话已经不在
    // 列表里时，自动切到最新的一条。它和文件末尾的 loadMemory() 是**并发**跑的：
    //   ① loadMemory 先用「旧的（可能是空）sessionId」把请求发了出去
    //   ② loadSessions 回来，把 sessionId 改成另一条
    //   ③ 那个响应回来时 `d.session_id !== sessionId` → 被判成"用户已切走"**整条丢弃**：
    //      不填任何字段、不报错、也不会重试
    // → 界面就**一直停在灰色占位符**上，看着像"记忆一个字都没记住"。
    // 实测复现过：DOM 里 #memLongMeta / #memShortMeta 全空、#memSessName 还是初始的「—」。
    // 所以：只要真的换了会话，这里必须**补刷一次 loadMemory()**。
    if (!sessionId || !list.some((s) => s.id === sessionId)) {
      const next = list.length ? list[0].id : "";
      const changed = next !== sessionId;
      setSessionId(next);
      if (changed) loadMemory();
    }
    renderSessions(list);
    return list;
  }

  // 批量选择状态（只在本次页面里，不落盘）
  let sessBatchMode = false;
  const sessSelected = new Set();
  let sessCache = [];        // 最近一次渲染的列表，切批量模式时直接重绘、不再请求

  function updateSessBatchBar() {
    const bar = $("#sessBatchBar"), info = $("#sessBatchInfo"), allBtn = $("#sessSelectAll");
    if (!bar) return;
    bar.hidden = !sessBatchMode;
    if (!sessBatchMode) return;
    const n = sessSelected.size;
    if (info) info.innerHTML = n ? `已选 <b>${n}</b> 个` : "已选 0 个";
    if (allBtn) allBtn.textContent = (n && n === sessCache.length) ? "全不选" : "全选";
  }

  function renderSessions(list) {
    if (!sessionsListEl) return;
    sessCache = list || [];
    // 列表刷新后，把已经不存在的选中项丢掉
    const ids = new Set(sessCache.map((s) => s.id));
    [...sessSelected].forEach((id) => { if (!ids.has(id)) sessSelected.delete(id); });
    sessionsListEl.innerHTML = "";
    if (!sessCache.length) {
      sessionsListEl.innerHTML = '<p class="hint">暂无对话，点「＋ 新建」开始。</p>';
      updateSessBatchBar();
      return;
    }
    sessCache.forEach((s) => {
      const row = document.createElement("div");
      row.className = "session-item" + (s.id === sessionId ? " active" : "");
      const title = document.createElement("span");
      title.className = "session-title";
      title.textContent = s.title || "新对话";
      title.title = `${s.title || "新对话"}（${s.count || 0} 条）`;
      if (sessBatchMode) {
        // 批量模式：行首勾选框，点整行＝勾选，不会切会话
        const box = document.createElement("input");
        box.type = "checkbox";
        box.className = "sess-check";
        box.checked = sessSelected.has(s.id);
        box.onclick = (ev) => ev.stopPropagation();
        box.onchange = () => {
          if (box.checked) sessSelected.add(s.id); else sessSelected.delete(s.id);
          row.classList.toggle("sel", box.checked);
          updateSessBatchBar();
        };
        row.classList.toggle("sel", box.checked);
        row.onclick = () => { box.checked = !box.checked; box.onchange(); };
        row.appendChild(box);
        row.appendChild(title);
      } else {
        const del = document.createElement("button");
        del.className = "session-del";
        del.textContent = "×";
        del.title = "删除这个对话";
        del.onclick = async (ev) => {
          ev.stopPropagation();
          if (!confirm(`删除对话「${s.title || "新对话"}」？`)) return;
          await api("/api/sessions/" + s.id, { method: "DELETE" });
          const rest = await loadSessions();
          if (s.id === sessionId && rest.length) await switchSession(rest[0].id);
        };
        row.appendChild(title);
        row.appendChild(del);
        row.onclick = () => switchSession(s.id);
      }
      sessionsListEl.appendChild(row);
    });
    updateSessBatchBar();
  }

  function setSessBatchMode(on) {
    sessBatchMode = !!on;
    if (!sessBatchMode) sessSelected.clear();
    const btn = $("#sessBatchBtn");
    if (btn) btn.textContent = sessBatchMode ? "完成" : "批量";
    renderSessions(sessCache);
  }

  async function deleteSelectedSessions() {
    const ids = [...sessSelected];
    if (!ids.length) { showToast("先勾选要删除的对话", "warn"); return; }
    if (streaming) { showToast("正在回答中，请稍候再删", "warn"); return; }
    if (!confirm(`删除选中的 ${ids.length} 个对话？删掉就找不回来了。`)) return;
    const cur = sessionId;
    let ok = 0;
    for (const id of ids) {
      try { await api("/api/sessions/" + id, { method: "DELETE" }); ok++; }
      catch (e) { /* 单条失败不影响其它 */ }
    }
    sessSelected.clear();
    const rest = await loadSessions();
    // 当前对话也被删掉 → 切到剩下最新的一条，否则界面会停在一个已不存在的会话上
    if (cur && !rest.some((s) => s.id === cur)) {
      if (rest.length) { setSessionId(""); await switchSession(rest[0].id); }
      else {
        history.length = 0;
        clearThinkDock();
        messagesEl.innerHTML = "";
        addMsg("bot", "对话都删掉了，点「＋ 新建」开一段新的。");
      }
    }
    setSessBatchMode(false);
    showToast(`已删除 ${ok} 个对话`, "ok");
  }

  // 对话列表：整块折叠（点标题行，状态记 localStorage）+ 批量按钮绑定
  (function bindSessFold() {
    const head = $("#sessToggle"), body = $("#sessFoldBody"), caret = $("#sessCaret");
    if (!head || !body) return;
    const KEY = "ui.sessFolded";
    const isFolded = () => head.classList.contains("folded");
    const apply = (folded, animate) => {
      head.classList.toggle("folded", folded);
      head.setAttribute("aria-expanded", folded ? "false" : "true");
      if (caret) caret.textContent = folded ? "▸" : "▾";
      if (!animate) {
        body.style.transition = "none";
        body.style.maxHeight = folded ? "0px" : "none";
        body.style.opacity = folded ? "0" : "1";
        void body.offsetHeight;
        body.style.transition = "";
        return;
      }
      if (folded) {
        body.style.maxHeight = body.scrollHeight + "px";
        requestAnimationFrame(() => {
          body.style.maxHeight = "0px";
          body.style.opacity = "0";
        });
      } else {
        body.style.maxHeight = body.scrollHeight + "px";
        body.style.opacity = "1";
        // 动画结束后放开高度限制，之后列表变长也不会被裁
        setTimeout(() => { if (!isFolded()) body.style.maxHeight = "none"; }, 360);
      }
    };
    let folded = false;
    try { folded = localStorage.getItem(KEY) === "1"; } catch (e) { /* 隐私模式忽略 */ }
    apply(folded, false);
    const toggle = () => {
      const next = !isFolded();
      if (next && sessBatchMode) setSessBatchMode(false);   // 收起时退出批量
      apply(next, true);
      try { localStorage.setItem(KEY, next ? "1" : "0"); } catch (e) { /* 忽略 */ }
    };
    head.onclick = (e) => {
      if (e.target.closest(".head-acts")) return;   // 点「批量 / 新建」不折叠
      toggle();
    };
    head.onkeydown = (e) => {
      if (e.target !== head) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    };
    const batchBtn = $("#sessBatchBtn");
    if (batchBtn) batchBtn.onclick = () => setSessBatchMode(!sessBatchMode);
    const allBtn = $("#sessSelectAll");
    if (allBtn) allBtn.onclick = () => {
      if (sessSelected.size && sessSelected.size === sessCache.length) sessSelected.clear();
      else sessCache.forEach((s) => sessSelected.add(s.id));
      renderSessions(sessCache);
    };
    const delBtn = $("#sessDelSel");
    if (delBtn) delBtn.onclick = deleteSelectedSessions;
    const cancelBtn = $("#sessCancel");
    if (cancelBtn) cancelBtn.onclick = () => setSessBatchMode(false);
  })();

  async function switchSession(sid) {
    if (!sid || sid === sessionId) return;
    if (streaming) { showToast("正在回答中，请稍候再切换", "warn"); return; }
    setSessionId(sid);
    let msgs = [];
    try {
      const d = await api("/api/sessions/" + sid);
      msgs = d.messages || [];
    } catch (e) { /* 读取失败则当作空会话 */ }
    if (renderHistory(msgs) === 0) {
      addMsg("bot", "这是一段新对话，直接说需求即可。");
    }
    await loadSessions();
    // 记忆按对话隔离：换了对话，记忆面板也必须跟着换
    await loadMemory();
    // 切走之后旧对话的「相似旧任务」提示条就不适用了（会指到别的任务上）
    hideTaskReuse();
    showToast(`已切换到「${await currentTitle(sid)}」`);
  }

  async function currentTitle(sid) {
    try {
      const d = await api("/api/sessions");
      const hit = (d.sessions || []).find((s) => s.id === sid);
      return (hit && hit.title) || "新对话";
    } catch (e) { return "新对话"; }
  }

  async function newSession() {
    if (streaming) { showToast("正在回答中，请稍候再新建", "warn"); return; }
    try {
      const d = await api("/api/sessions", { method: "POST", body: JSON.stringify({}) });
      const sid = d.session && d.session.id;
      if (!sid) return;
      setSessionId(sid);
      history.length = 0;
      clearThinkDock();
      messagesEl.innerHTML = "";
      addMsg("bot", "新对话已开始，这段对话与之前互不影响。");
      await loadSessions();
      // 新对话有自己独立的记忆（从空白开始），面板要跟着切
      await loadMemory();
      // 跨任务抄近道：新任务开张，先看看历史上有没有「最像的 2~3 次」可复用
      // （这里先按「最近做过的」弹一条；用户一开口打字就会换成真正最像的）
      trTouched = false;
      refreshTaskReuse("");
      showToast("已新建对话", "ok");
    } catch (e) {
      showToast("新建失败：" + e.message, "warn");
    }
  }

  async function persistSession() {
    if (!sessionId) return;
    try {
      const d = await api("/api/sessions/" + sessionId, {
        method: "PUT",
        body: JSON.stringify({ messages: history }),
      });
      if (d && d.session) renderSessions(await loadSessions_noSwitch());
    } catch (e) { /* 保存失败不打断对话 */ }
  }

  async function loadSessions_noSwitch() {
    try {
      const d = await api("/api/sessions");
      return (d && d.sessions) || [];
    } catch (e) { return []; }
  }

  const newSessionBtn = $("#newSessionBtn");
  if (newSessionBtn) newSessionBtn.onclick = newSession;

  // ---------- 记忆库 · 文段式 ----------
  // ---------- 记忆库：长期（跨对话共享）+ 短期（按对话独立）----------
  // 切对话时只有"短期记忆"跟着变；长期记忆是同一份，永远不变。
  // 长期记忆读取失败了几次（用于"自动重试 + 显示原因"）
  let _memLoadFails = 0;
  // 请求序号：防「先发的慢请求后回来」把新内容覆盖成旧的。
  // 场景：保存后连调 loadMemory() + scheduleMemoryRefresh 的定时器也调，
  // 两次并发时先发的若更慢，旧快照会盖掉刚保存的内容（用户看到"保存了但没变"）。
  let _memReqSeq = 0;

  async function loadMemory() {
    const lng = $("#memLongText"), sht = $("#memShortText");
    if (!lng || !sht) return;
    const _myReq = ++_memReqSeq;
    try {
      const d = await api("/api/memory?session_id=" + encodeURIComponent(sessionId || ""));
      if (_myReq !== _memReqSeq) return;   // 已有更新的请求发出，丢弃这次的旧响应
      // 后端会 strip(session_id)，这里两边都 trim 再比，否则带空格时会永远不相等
      // → 面板一直空白（且不报错，看起来像"记忆是空的"）。
      if ((d.session_id || "").trim() !== (sessionId || "").trim()) return;   // 用户已切走，别覆盖
      lng.value = d.long || "";
      sht.value = d.short || "";
      _memLoadFails = 0;
      loadMemItems();
      const lm = $("#memLongMeta");
      if (lm) lm.textContent = `${(d.long || "").length} / ${d.long_cap || 2000} 字`;
      const sm = $("#memShortMeta");
      if (sm) sm.textContent = (d.short || "").length
        ? `${(d.short || "").length} / ${d.short_cap || 1000} 字`
        : "这个对话还没有短期记忆";
      const nm = $("#memSessName");
      if (nm) nm.textContent = await currentTitle(sessionId);
    } catch (e) {
      // ⚠️ **这里绝不能静默**。原来是一句 `catch (e) { /* 静默 */ }`，后果很坑：
      // 后端还没起来 / 正在重启时加载失败，输入框就只剩**灰色占位符**，
      // 用户看到的是"记忆是空的、字体发暗"，以为模型压根没记住 ——
      // 实测被这么误判过（我重启动应用时抓到的，截图里那个就是）。
      // 现在：① 在字数行上写明失败原因；② 自动退避重试几次。
      _memLoadFails += 1;
      const lm = $("#memLongMeta");
      if (lm) lm.textContent = `⚠️ 记忆读取失败（第 ${_memLoadFails} 次）：${e.message || e}`;
      // 短期记忆那块原来不更新：读取失败时它还停在旧文案（或"这个对话还没有短期记忆"），
      // 用户看到"长期报错、短期空着"，会误判成"这个对话的记忆被清掉了"。
      const sm2 = $("#memShortMeta");
      if (sm2) sm2.textContent = "⚠️ 读取失败，不代表没有记忆";
      if (_memLoadFails <= 4) setTimeout(loadMemory, 1500 * _memLoadFails);
    }
  }

  // ---------- 记忆条目：分区 + 钉住 + 删除 ----------
  // 正文唯一真相仍是上面那两块（长期 / 短期记忆），这里只是**视图**：
  // 后端按「；」把正文拆成条目，再按关键词分到 4 个区。
  // 用户要的是「能看见到底记住了几条、哪条过期了」，而不是一个黑盒 textarea。
  async function loadMemItems() {
    const box = $("#miList");
    if (!box) return;
    try {
      const d = await api("/api/memory/items?session_id=" + encodeURIComponent(sessionId || ""));
      if (!d || !d.ok) throw new Error((d && d.error) || "读取失败");
      const st = d.stats || {};
      const tot = $("#miTotal");
      if (tot) tot.textContent = `${st.total || 0} 条${st.pinned ? ` · ${st.pinned} 钉住` : ""}`;
      const items = d.items || [];
      const secs = (st.sections || []).filter((s) => s.count > 0);
      if (!items.length) {
        box.innerHTML = '<div class="mem-vec-empty">还没有记忆条目</div>';
        return;
      }
      box.innerHTML = secs.map((s) => `
        <div class="mi-sec">${esc(s.name)}<em>${s.count}</em></div>
        ${items.filter((it) => it.section === s.key).map((it) => `
          <div class="mi-item${it.pin ? " pin" : ""}" data-id="${it.id}">
            <span class="mi-text">${esc(it.text)}</span>
            <button class="mi-btn" data-act="pin" title="${it.pin ? "取消钉住" : "钉住（注入时优先）"}">${it.pin ? "📌" : "📍"}</button>
            <button class="mi-btn danger" data-act="del" title="删除这一条">✕</button>
          </div>`).join("")}`).join("");
    } catch (e) {
      box.innerHTML = `<div class="mem-vec-empty">记忆条目读取失败：${esc(e.message || e)}</div>`;
    }
  }

  (function bindMemItems() {
    const head = $("#miToggle"), body = $("#miBody"), list = $("#miList");
    if (!head || !body || !list) return;
    head.onclick = () => {
      body.hidden = !body.hidden;
      const c = $("#miCaret");
      if (c) c.textContent = body.hidden ? "▸" : "▾";
      head.classList.toggle("open", !body.hidden);
      if (!body.hidden) loadMemItems();
    };
    list.onclick = async (e) => {
      const btn = e.target.closest("button[data-act]");
      if (!btn) return;
      const row = btn.closest(".mi-item");
      const id = row && row.dataset.id;
      if (!id) return;
      btn.disabled = true;
      try {
        if (btn.dataset.act === "pin") {
          await api("/api/memory/item/pin", { method: "POST", body: JSON.stringify({ id }) });
        } else {
          const txt = (row.querySelector(".mi-text") || {}).textContent || "";
          if (!confirm(`删除这条记忆？\n\n${txt}\n\n（删前会自动备份，可以恢复）`)) return;
          const r = await api("/api/memory/item/delete", {
            method: "POST", body: JSON.stringify({ id, session_id: sessionId || "" }),
          });
          if (!r.ok) { showToast(r.error || "删除失败", "warn"); return; }
          showToast("已删除这条记忆", "ok");
        }
        await loadMemory();
      } catch (err) {
        showToast("操作失败：" + (err.message || err), "warn");
      } finally {
        btn.disabled = false;
      }
    };
  })();

  // ⚠️ 别在对话一结束就立刻 loadMemory()。
  // 后端提炼记忆是**异步 + 防抖**的：停手 6 秒才启动，
  // 而提炼本身要跑一次完整推理（思考型模型很慢）——
  // **实测在 12GB 显卡上从"回答结束"到"记忆落盘"要 ~155 秒**（2026-09-15 实测）。
  // 答完马上刷新只会读到"还没提炼"的旧内容，用户看到面板没变，
  // 会误判成"模型没记住"（这正是用户反馈的问题）。
  // 所以按实测节奏补刷几次，一直覆盖到 3 分钟。
  let _memTimers = [];
  function scheduleMemoryRefresh() {
    _memTimers.forEach(clearTimeout);
    _memTimers = [10000, 30000, 60000, 120000, 180000].map((ms) => setTimeout(() => {
      loadMemory();
      loadMemoryUsage();
    }, ms));
  }

  function bindMemoryPanel() {
    const ls = $("#memLongSave");
    if (ls) ls.onclick = async () => {
      const r = await api("/api/memory", {
        method: "POST",
        body: JSON.stringify({ scope: "long", content: $("#memLongText").value }),
      });
      showToast(r.ok ? "已保存长期记忆（所有对话通用）" : "保存失败", r.ok ? "ok" : "warn");
      loadMemory();
      showMemDeep(r);
    };
    const ss = $("#memShortSave");
    if (ss) ss.onclick = async () => {
      if (!sessionId) { showToast("还没有对话", "warn"); return; }
      const r = await api("/api/memory", {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, content: $("#memShortText").value }),
      });
      showToast(r.ok ? "已保存本次对话的短期记忆" : "保存失败", r.ok ? "ok" : "warn");
      loadMemory();
      showMemDeep(r);
    };
    const sc = $("#memShortClear");
    if (sc) sc.onclick = async () => {
      if (!sessionId) return;
      if (!confirm("清空**这个对话**的短期记忆？\n\n其他对话的短期记忆、以及长期记忆都不受影响。")) return;
      await api("/api/memory?scope=session&session_id=" + encodeURIComponent(sessionId),
                { method: "DELETE" });
      showToast("已清空本对话短期记忆");
      loadMemory();
    };

    // ---- 向量检索：试一句看召回（深度阅读按钮就在上面，只跑记忆库） ----
    const vgo = $("#memVecGo");
    if (vgo) vgo.onclick = () => runMemVecSearch();
    const vq = $("#memVecQ");
    if (vq) vq.onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); runMemVecSearch(); }
    };
    // 记忆库自己的深度阅读（与知识库分开）：只跑记忆库
    const mds = $("#memDeepStat");
    const mdr = $("#memDeepRead");
    if (mdr) mdr.onclick = () => startDeep("mem", mdr, mds);
    loadDeepLast("mem", mds);
  }
  bindMemoryPanel();
  // ---------- 记忆库 · 向量检索（状态 + 检索测试）----------
  // 为什么要有这个测试框：召回率好不好，用户不该只能"感觉"——
  // 输入一句话就能看到召回了哪几条、各自语义分/字面分多少，
  // 阈值调得对不对、索引有没有生效，一眼可验。
  async function loadMemVecStat() {
    const el = $("#memVecStat");
    if (!el) return;
    try {
      const d = await api("/api/memory/index");
      if (!d.ok) { el.textContent = "向量索引：不可用"; return; }
      const lv = d.levels || {};
      const parts = Object.keys(lv).map((k) => `${k} ${lv[k]}`).join(" · ");
      const model = d.indexed
        ? `${d.model || "?"} · ${d.dim || 0}维`
        : "无向量模型（关键词兜底）";
      el.textContent = `🧠 ${d.items || 0} 条（${parts || "空"}）· ${model}`
        + (d.transcript_files ? ` · 历史会话 ${d.transcript_files} 个` : "");
      el.title = el.textContent;
    } catch (e) {
      el.textContent = "向量索引：读取失败";
    }
  }

  async function runMemVecSearch() {
    const box = $("#memVecHits");
    if (!box) return;
    const q = (($("#memVecQ") || {}).value || "").trim();
    if (!q) { box.hidden = true; return; }
    box.hidden = false;
    box.innerHTML = `<div class="mem-vec-empty">检索中…</div>`;
    try {
      const d = await api("/api/memory/search?q=" + encodeURIComponent(q)
        + "&session_id=" + encodeURIComponent(sessionId || "") + "&top_k=6");
      const hits = d.hits || [];
      if (!hits.length) {
        box.innerHTML = `<div class="mem-vec-empty">没有相关记忆（阈值生效：宁缺毋滥）</div>`;
        return;
      }
      box.innerHTML = hits.map((h) => {
        const sc = Number(h.score || 0).toFixed(3);
        const extra = (h.vec === undefined) ? ""
          : ` · 语义 ${Number(h.vec).toFixed(3)} · 字面 ${Number(h.cov || 0).toFixed(2)}`;
        return `<div class="mem-vec-hit">
          <div class="mem-vec-hit-h">${esc(h.level || "")} · 分 ${sc}${extra}</div>
          <div class="mem-vec-hit-b">${esc(h.content || "")}</div>
        </div>`;
      }).join("");
    } catch (e) {
      box.innerHTML = `<div class="mem-vec-empty">检索失败：${esc(e.message || String(e))}</div>`;
    }
  }

  loadMemVecStat();

  // ---------- 内存占用：看清占在哪 + 一键释放 ----------
  // 设计原则：**释放只动对话记录与归档，长期记忆一律保留**。
  // 用户最怕的是"清理的时候把有用的记忆也清了"，所以界面上要反复讲清楚这一点。
  function fmtBytes(n) {
    n = Number(n || 0);
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(2) + " GB";
  }
  function fmtTokens(n) {
    n = Number(n || 0);
    return n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n);
  }

  async function loadMemoryUsage() {
    const list = $("#muList"), totals = $("#muTotals"), total = $("#muTotal");
    if (!list) return;
    try {
      const d = await api("/api/memory/usage");
      if (!d.ok) return;
      const t = d.totals || {};
      total.textContent = fmtBytes(t.disk_bytes);
      totals.innerHTML =
        `<div class="mu-row"><span>对话记录</span><b>${fmtBytes(t.sessions_bytes)}</b>`
        + `<em>${t.session_count} 个对话 · ${t.message_count} 条消息</em></div>`
        + `<div class="mu-row"><span>归档底稿</span><b>${fmtBytes(t.transcript_bytes)}</b>`
        + `<em>${t.transcript_files} 个文件（释放前会先沉淀要点）</em></div>`
        + `<div class="mu-row keep"><span>🧩 长期记忆</span><b>${t.long_chars || 0} 字</b>`
        + `<em>所有对话共享 · 始终保留</em></div>`
        + `<div class="mu-row"><span>💬 短期记忆</span><b>${t.short_chars || 0} 字</b>`
        + `<em>${t.short_used || 0} 个对话有短期记忆 · 可释放</em></div>`
        + (t.rss_bytes
            ? `<div class="mu-row"><span>运行内存</span><b>${fmtBytes(t.rss_bytes)}</b><em>应用进程常驻内存</em></div>`
            : "");

      const items = d.sessions || [];
      if (!items.length) {
        list.innerHTML = '<p class="hint">暂无对话记录。</p>';
      } else {
        list.innerHTML = "";
        items.slice(0, 12).forEach((s) => {
          const row = document.createElement("div");
          row.className = "mu-sess";
          const full = s.messages >= (t.context_messages || 80);
          row.innerHTML = `<div class="mu-sess-head">
              <span class="mu-sess-title"></span>
              <span class="mu-sess-size">${fmtBytes(s.bytes)}</span>
            </div>
            <div class="mu-sess-meta">${s.messages} 条 · 约 ${fmtTokens(s.tokens)} token`
            + `${s.memory_chars ? ` · 记忆 ${s.memory_chars} 字` : ' · 无记忆'}`
            + `${full ? ' · <span class="mu-warn">已达上下文上限，早期内容靠摘要保留</span>' : ''}</div>
            <button class="btn sm ghost mu-free">释放此对话历史</button>`;
          row.querySelector(".mu-sess-title").textContent = s.title || s.id;
          row.querySelector(".mu-free").onclick = async (ev) => {
            ev.stopPropagation();
            if (!confirm(`释放「${s.title || s.id}」的对话记录？\n\n`
                       + "· 释放前会先把这段对话里值得记住的要点提炼进记忆\n"
                       + "· 记忆本身不受影响")) return;
            const r = await api("/api/memory/release", {
              method: "POST",
              body: JSON.stringify({ scope: "session", session_id: s.id, sweep: true }),
            });
            const extra = r.swept ? `，先沉淀了 ${r.swept} 条要点` : "";
            showToast(r.ok ? `已释放 ${fmtBytes(r.freed_bytes)}${extra}` : "释放失败",
                      r.ok ? "ok" : "warn");
            loadMemoryUsage();
            loadMemory();
          };
          list.appendChild(row);
        });
      }
    } catch (e) { /* 忽略：面板不可用不影响其它功能 */ }
  }

  // 记忆库：整块可折叠（点标题行收起 / 展开，状态记在 localStorage）
  (function bindMemFold() {
    const head = $("#memToggle"), body = $("#memFoldBody"), caret = $("#memCaret");
    if (!head || !body) return;
    const KEY = "ui.memFolded";
    const isFolded = () => head.classList.contains("folded");
    const apply = (folded, animate) => {
      head.classList.toggle("folded", folded);
      head.setAttribute("aria-expanded", folded ? "false" : "true");
      if (caret) caret.textContent = folded ? "▸" : "▾";
      if (!animate) {
        body.style.transition = "none";
        body.style.maxHeight = folded ? "0px" : "none";
        body.style.opacity = folded ? "0" : "1";
        void body.offsetHeight;
        body.style.transition = "";
        return;
      }
      if (folded) {
        body.style.maxHeight = body.scrollHeight + "px";
        requestAnimationFrame(() => {
          body.style.maxHeight = "0px";
          body.style.opacity = "0";
        });
      } else {
        body.style.maxHeight = body.scrollHeight + "px";
        body.style.opacity = "1";
        // 动画结束后放开高度限制，内容再变化也不会被裁
        setTimeout(() => { if (!isFolded()) body.style.maxHeight = "none"; }, 360);
      }
    };
    let folded = false;
    try { folded = localStorage.getItem(KEY) === "1"; } catch (e) { /* 隐私模式忽略 */ }
    apply(folded, false);
    const toggle = () => {
      const next = !isFolded();
      apply(next, true);
      try { localStorage.setItem(KEY, next ? "1" : "0"); } catch (e) { /* 忽略 */ }
    };
    head.onclick = toggle;
    head.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    };
  })();

  (function bindMemUsage() {
    const head = $("#muToggle"), body = $("#muBody");
    if (!head || !body) return;
    head.onclick = () => {
      body.hidden = !body.hidden;
      head.querySelector(".mu-caret").textContent = body.hidden ? "▸" : "▾";
      head.classList.toggle("open", !body.hidden);
      if (!body.hidden) loadMemoryUsage();
    };
    const rf = $("#muRefresh");
    if (rf) rf.onclick = (e) => { e.stopPropagation(); loadMemoryUsage(); };
    // 释放短期记忆：它是"缓存"性质的，可以先清；
    // 清之前后端会先把归档里的要点沉淀一遍，避免把结论一起清掉。
    const fs = $("#muFreeShort");
    if (fs) fs.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm("释放所有对话的**短期记忆**？\n\n"
                 + "· 会先做：把归档里还没记下的要点提炼进记忆\n"
                 + "· 会清掉：各对话的短期记忆（正在做的事、本次结论）\n"
                 + "· 不会动：长期记忆（身份/偏好/约定）")) return;
      fs.disabled = true;
      const old = fs.textContent;
      fs.textContent = "沉淀并释放中…";
      try {
        const r = await api("/api/memory/release",
                            { method: "POST",
                              body: JSON.stringify({ scope: "short", sweep: true }) });
        if (r.ok) {
          const extra = r.swept ? `，先沉淀了 ${r.swept} 条要点` : "";
          showToast(`已释放短期记忆 ${r.short_freed_chars || 0} 字${extra}；长期记忆已保留`, "ok");
        } else {
          showToast(r.reason || "释放失败", "warn");
        }
        loadMemoryUsage();
        loadMemory();
      } finally {
        fs.disabled = false;
        fs.textContent = old;
      }
    };
    const rl = $("#muRelease");
    if (rl) rl.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm("释放缓存占用？\n\n"
                 + "· 会先做：把归档里还没记下的重要要点提炼进记忆\n"
                 + "· 再清理：归档底稿、几乎没用过的空会话、过长对话的早期记录\n"
                 + "· 不会动：各对话的记忆、全局偏好")) return;
      rl.disabled = true;
      const old = rl.textContent;
      rl.textContent = "沉淀并释放中…";
      try {
        const r = await api("/api/memory/release",
                            { method: "POST",
                              body: JSON.stringify({ scope: "auto", sweep: true }) });
        if (r.ok) {
          const extra = r.swept ? `，先沉淀了 ${r.swept} 条要点` : "";
          showToast(`已释放 ${fmtBytes(r.freed_bytes)}${extra}；记忆已保留`, "ok");
        } else {
          showToast(r.reason || "释放失败", "warn");
        }
        loadMemoryUsage();
        loadMemory();
      } finally {
        rl.disabled = false;
        rl.textContent = old;
      }
    };
  })();

  // ---------- 附件：图片 / 文档 / 视频 ----------
  $("#attachBtn").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = (e) => {
    onDropFiles(e.target.files);
    e.target.value = "";
  };

  // 文档走独立入口：**不设 accept 白名单**（设了就只能在对话框里选到那几种）。
  // 这条路的必要性：拖放依赖宿主窗口把事件交给网页，万一被吞掉，
  // 用户就彻底没办法导入文档了 —— 有这个按钮至少永远有条走得通的路。
  $("#docBtn").onclick = () => $("#docInput").click();
  $("#docInput").onchange = (e) => {
    onDropFiles(e.target.files);
    e.target.value = "";
  };

  $("#videoBtn").onclick = () => $("#videoInput").click();
  $("#videoInput").onchange = (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const tip = showThinking("正在读取视频并抽取关键帧…");
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const videoEl = document.createElement("video");
        videoEl.src = URL.createObjectURL(f);
        videoEl.crossOrigin = "anonymous";
        videoEl.muted = true;
        await new Promise((res) => { videoEl.onloadeddata = res; videoEl.load(); });
        const frames = [];
        for (let i = 0; i < 6; i++) {
          await new Promise((r) => setTimeout(r, 150));
          videoEl.currentTime = (videoEl.duration * i) / 6;
          await new Promise((res) => { videoEl.onseeked = res; });
          const c = document.createElement("canvas");
          c.width = videoEl.videoWidth; c.height = videoEl.videoHeight;
          const scale = Math.min(768 / Math.max(c.width, c.height), 1);
          c.width = Math.round(c.width * scale); c.height = Math.round(c.height * scale);
          c.getContext("2d").drawImage(videoEl, 0, 0, c.width, c.height);
          frames.push(c.toDataURL("image/jpeg", 0.8));
        }
        videoB64 = frames.map((s) => s.split(",")[1]);
        tip.querySelector(".bubble").textContent = `✔ 已抽取 ${frames.length} 帧视频画面，可发送给 AI 分析。`;
      } catch (err) {
        tip.querySelector(".bubble").textContent = "❌ 视频抽帧失败: " + err.message;
      }
      e.target.value = "";
    };
    reader.readAsArrayBuffer(f);
  };

  function renderAttachments() {
    const box = $("#attachments");
    box.innerHTML = "";
    images.forEach((src, i) => {
      const d = document.createElement("div");
      d.className = "attachment";
      d.innerHTML = `<img src="${src}"><span class="x">✕</span>`;
      d.querySelector(".x").onclick = () => { images.splice(i, 1); renderAttachments(); };
      box.appendChild(d);
    });
    // 文档附件：显示成一张小卡片（文件名 + 字数）
    docs.forEach((doc, i) => {
      const d = document.createElement("div");
      d.className = "attachment doc" + (doc.loading ? " loading" : "");
      const icon = /\.pdf$/i.test(doc.name) ? "📕"
                 : /\.(docx?|wps)$/i.test(doc.name) ? "📘"
                 : /\.(xlsx?|et)$/i.test(doc.name) ? "📗"
                 : /\.(pptx?|dps)$/i.test(doc.name) ? "📙" : "📄";
      d.innerHTML = `<span class="doc-ico">${icon}</span>
        <span class="doc-meta"><b></b><em></em></span><span class="x">✕</span>`;
      d.querySelector("b").textContent = doc.name;
      d.querySelector("em").textContent = doc.loading
        ? "解析中…" : fmtChars(doc.chars);
      d.querySelector(".x").onclick = () => { docs.splice(i, 1); renderAttachments(); };
      box.appendChild(d);
    });
    if (videoB64) {
      const d = document.createElement("div"); d.className = "attachment vid";
      d.innerHTML = `<span style="font-size:22px">🎬</span><span class="x">✕</span>`;
      d.querySelector(".x").onclick = () => { videoB64 = null; renderAttachments(); };
      box.appendChild(d);
    }
    // ★ 2026-12-25（用户要求）：附件一变就广播 —— 协作室（沙箱里的输入框）显示的是同一份附件
    try { window.dispatchEvent(new CustomEvent("attachments-changed")); } catch (e) { /* 忽略 */ }
  }

  // ★ 2026-12-25（用户要求）：沙箱 / 协作室的输入框也要能上传附件（图片 / 文档 / 视频）——
  //   和主输入框共用同一份附件状态（images / docs / videoB64），这里只暴露三个动作。
  window.__attachPick = function (kind) {
    const el = kind === "doc" ? $("#docInput") : (kind === "vid" ? $("#videoInput") : $("#fileInput"));
    if (el) { el.click(); return true; }
    return false;
  };
  window.__attachState = function () {
    return {
      images: images.slice(),
      docs: docs.map(function (d) { return { name: d.name, chars: d.chars || 0, loading: !!d.loading }; }),
      video: !!videoB64
    };
  };
  window.__attachRemove = function (kind, idx) {
    if (kind === "img") images.splice(idx, 1);
    else if (kind === "doc") docs.splice(idx, 1);
    else videoB64 = null;
    renderAttachments();
  };

  // ---------- 发送 / 流式接收 ----------
  // 检索来源列表：回答下方的可伸缩面板（默认折叠）
  // 为什么放在正文之外：链接列表塞进回答气泡会把答案本身淹掉，
  // 而且模型每次重写都可能漏抄或改动链接；由后端直接给出真实来源更可靠。
  function renderSources(afterEl, data) {
    const items = data.items || [];
    const box = document.createElement("div");
    box.className = "src-box";

    const hdr = document.createElement("button");
    hdr.className = "src-hdr";
    hdr.innerHTML = `<span class="src-caret">▸</span>
      <span class="src-title">📚 检索来源（${items.length}）</span>
      <span class="src-hint">${data.query ? escapeHtml(data.query).slice(0, 40) : ""}</span>`;

    const list = document.createElement("div");
    list.className = "src-list";
    list.hidden = true;

    items.forEach((it) => {
      const row = document.createElement("div");
      row.className = "src-item";
      const site = it.site ? `<span class="src-site">${escapeHtml(it.site)}</span>` : "";
      const read = it.read ? `<span class="src-read" title="已抓取该页正文用于分析">已精读</span>` : "";
      row.innerHTML = `<span class="src-idx">[${it.i}]</span>
        <a class="src-link" href="${escapeHtml(it.url)}" target="_blank" rel="noopener"></a>
        ${site}${read}`;
      const a = row.querySelector(".src-link");
      a.textContent = it.title || it.url;
      a.title = it.url;
      list.appendChild(row);
    });

    const toggle = () => {
      list.hidden = !list.hidden;
      hdr.classList.toggle("open", !list.hidden);
      hdr.querySelector(".src-caret").textContent = list.hidden ? "▸" : "▾";
    };
    hdr.onclick = toggle;

    box.appendChild(hdr);
    box.appendChild(list);
    // 插到回答气泡之后
    if (afterEl && afterEl.parentNode) afterEl.parentNode.insertBefore(box, afterEl.nextSibling);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showLightbox(mime, b64, prompt) {
    const ov = document.createElement("div");
    ov.className = "lightbox";
    ov.innerHTML = `<div class="lb-box">
      <img src="data:${mime || "image/png"};base64,${b64}">
      <div class="lb-cap"></div>
      <div class="lb-tools">
        <button class="lb-save">💾 保存到本地</button>
        <button class="lb-open">📂 打开所在文件夹</button>
      </div>
      <button class="lb-close" title="关闭">✕</button>
    </div>`;
    ov.querySelector(".lb-cap").textContent = prompt || "";
    ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
    ov.querySelector(".lb-close").onclick = () => ov.remove();

    const cap = ov.querySelector(".lb-cap");
    let lastPath = null;
    ov.querySelector(".lb-save").onclick = async (e) => {
      e.stopPropagation();
      const fn = "generated_" + Date.now() + (mime === "image/jpeg" ? ".jpg" : ".png");
      const body = { b64: b64, filename: fn, mime: mime || "image/png" };
      try {
        const r = await fetch("/api/save_image", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const d = await r.json().catch(() => ({ ok: false, detail: `服务端返回 ${r.status}（非 JSON）` }));
        if (d.ok) { lastPath = d.path; cap.textContent = "✅ 已保存：" + d.path; }
        else cap.textContent = "❌ 保存失败：" + (d.detail || "");
      } catch (err) {
        cap.textContent = "❌ 保存失败：" + err;
      }
    };
    ov.querySelector(".lb-open").onclick = (e) => {
      e.stopPropagation();
      openFolderRequest("/api/open_folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: lastPath }),
      }, cap);
    };
    document.body.appendChild(ov);
  }

  // ---------- 跨任务抄近道：相似旧任务提示条 ----------
  // 【为什么】用户上周让 AI 做过一份带特定格式的 Word 报告，这周又要做类似的，
  //   却得把「章节结构 / 语气 / 格式要求」重新描述一遍 —— 上次那套完全能复用，
  //   但没人帮他自动找出来。
  // 【怎么做】开新对话（或刚开始描述新任务）时问后端
  //   `GET /api/task_similar`：它按历史会话切任务、向量化、算相似度，
  //   抽出「提示词 / 产出模板 / 脚本」。这里把结果渲染成顶部提示条，
  //   点一下就 POST /api/task_similar/reuse 把整套内容填进输入框
  //   （用户改两行再发 → 自然进入本轮上下文，聊天主链路一个字不用动）。
  let trBarEl = null;        // 提示条 DOM
  let trItems = [];          // 当前展示的候选
  let trQuery = "";          // 发起请求时的查询词（防乱序覆盖）
  let trTimer = null;        // 输入防抖
  let trTouched = false;     // 用户手动关掉过 → 这次对话不再烦他

  function ensureTaskReuseBar() {
    if (trBarEl && document.body.contains(trBarEl)) return trBarEl;
    const bar = document.createElement("div");
    bar.className = "task-reuse-bar";
    bar.id = "taskReuseBar";
    bar.hidden = true;
    if (messagesEl && messagesEl.parentNode) {
      messagesEl.parentNode.insertBefore(bar, messagesEl);
    } else {
      document.body.appendChild(bar);
    }
    trBarEl = bar;
    return bar;
  }

  function hideTaskReuse() {
    trItems = [];
    if (trBarEl) { trBarEl.hidden = true; trBarEl.innerHTML = ""; }
  }

  function renderTaskReuse(data) {
    const items = (data && data.items) || [];
    trItems = items;
    if (!items.length) { hideTaskReuse(); return; }
    const bar = ensureTaskReuseBar();
    const recent = ((data && data.mode) || "") === "recent";
    bar.innerHTML = "";

    const head = document.createElement("div");
    head.className = "tr-head";
    const ttl = document.createElement("span");
    ttl.className = "tr-title";
    ttl.textContent = recent
      ? "🧷 最近做过的任务 —— 格式 / 结构 / 脚本可以直接沿用？"
      : "🧷 找到 " + items.length + " 次相似的旧任务 —— 复用它的格式 / 结构 / 脚本？";
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "tr-close";
    closeBtn.title = "先不用（这次对话不再自动弹）";
    closeBtn.textContent = "✕";
    closeBtn.onclick = () => { trTouched = true; hideTaskReuse(); };
    head.appendChild(ttl);
    head.appendChild(closeBtn);
    bar.appendChild(head);

    const list = document.createElement("div");
    list.className = "tr-list";
    items.forEach((it) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "tr-card";
      card.title = "点一下：把它的提示词 / 产出模板 / 脚本载入输入框";
      const tags = [];
      if (it.has_template) tags.push("结构");
      if (it.scripts) tags.push(it.scripts + " 段脚本");
      const name = document.createElement("span");
      name.className = "tr-name";
      name.textContent = it.title || "未命名任务";
      const when = document.createElement("span");
      when.className = "tr-time";
      when.textContent = String(it.when || "").slice(5, 16);
      const prom = document.createElement("span");
      prom.className = "tr-prom";
      prom.textContent = it.prompt_preview || "";
      card.appendChild(name);
      card.appendChild(when);
      card.appendChild(prom);
      if (tags.length) {
        const tagEl = document.createElement("span");
        tagEl.className = "tr-tags";
        tags.forEach((x) => {
          const i = document.createElement("i");
          i.textContent = x;
          tagEl.appendChild(i);
        });
        card.appendChild(tagEl);
      }
      if (it.why) {
        const why = document.createElement("span");
        why.className = "tr-why";
        why.textContent = it.why;
        card.appendChild(why);
      }
      card.onclick = () => useTaskReuse(it.id);
      list.appendChild(card);
    });
    bar.appendChild(list);
    bar.hidden = false;
  }

  async function refreshTaskReuse(q, opts = {}) {
    if (trTouched && !opts.force) return;
    // 已经聊起来的任务不需要抄近道（只在「这段对话还没有内容」时推）
    if (!opts.force && history.length > 1) return;
    const query = String(q || "").trim();
    trQuery = query;
    try {
      const d = await api("/api/task_similar?q=" + encodeURIComponent(query) +
        "&session_id=" + encodeURIComponent(sessionId || "") + "&k=3");
      if (trQuery !== query) return;          // 用户又改了输入 → 等下一次结果
      if (!d || d.ok === false) { if (query) hideTaskReuse(); return; }
      renderTaskReuse(d);
    } catch (e) { /* 提示条失败不能影响聊天本身 */ }
  }

  async function useTaskReuse(id) {
    if (!id) return;
    try {
      const d = await api("/api/task_similar/reuse", {
        method: "POST",
        body: JSON.stringify({ id: id, session_id: sessionId || "" }),
      });
      if (!d || d.ok === false) {
        showToast("载入失败：" + ((d && d.error) || "未知原因"), "warn");
        return;
      }
      const typed = (inputEl.value || "").trim();
      const inject = String(d.inject || "").replace(/\s+$/, "");
      inputEl.value = typed ? (inject + "\n" + typed + "\n") : (inject + "\n");
      autoGrow();
      try { inputEl.focus(); } catch (e) { /* 忽略 */ }
      hideTaskReuse();
      trTouched = true;
      showToast("已载入「" + (d.title || "旧任务") + "」的提示词 / 模板 / 脚本，改完直接发送", "ok");
    } catch (e) {
      showToast("载入失败：" + (e && e.message ? e.message : e), "warn");
    }
  }

  // 他开始描述新任务（这段对话还什么都没聊）时，跟着输入实时换候选 ——
  // 「最像」必须基于他真正要做的这件事，而不是上一件事。
  if (inputEl) {
    inputEl.addEventListener("input", () => {
      if (history.length > 1) return;
      clearTimeout(trTimer);
      trTimer = setTimeout(() => {
        const t = (inputEl.value || "").trim();
        if (t.length < 4) return;
        trTouched = false;
        refreshTaskReuse(t);
      }, 700);
    });
  }

  // ---------- 账单速览卡 ----------
  // 用户 2026-11-17 连问两轮「能省多少」「查看账单」，我给的却是排查过程和
  // 被截断的思考链（低分轮次记的就是「答非所问」）。数字在后端账本里，
  // 这类短问句**不该花一次模型调用去转述** —— 直接出卡，结论置顶。
  function isBillAsk(t) {
    let s = String(t || "").trim();
    if (!s || s.length > 24) return false;        // 长问句多半是在问方案，别抢
    s = s.replace(/[?？。！!，,、~\s]+$/g, "");     // 去掉句尾语气/标点
    if (/^\/?(账单|bill|usage)$/i.test(s)) return true;
    // 只认「看账」这一类**整句**，别把「帮我做个账单系统」也抢走
    if (/^(查看|看看|看一下|打开|显示|查一下)?(我的)?(账单|用量|token用量)(看看|呢|吧)?$/i.test(s)) {
      return true;
    }
    return /能省多少|省了多少|花了多少|用了多少\s*(token|令牌)|token\s*用量|用量统计/.test(s);
  }

  async function showBillCard(days) {
    let data = null, err = "";
    // 先占位：账本再快也有一帧网络延迟，用户点了要有反应
    const el = document.createElement("div");
    el.className = "msg bot";
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.innerHTML = '<div class="bill-card"><div class="bill-head">'
      + "<b>正在汇总账本…</b></div></div>";
    el.appendChild(bubble);
    messagesEl.appendChild(el);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    try {
      data = await api("/api/usage/summary?days=" + (Number(days) || 7));
    } catch (e) {
      err = (e && e.message) || String(e);
    }
    if (!data || data.ok === false) {
      bubble.innerHTML = '<div class="bill-card"><div class="bill-head"><b>账单读取失败：'
        + esc(err || (data && data.error) || "后端没有返回数据") + "</b></div></div>";
      return null;
    }
    if (window.LiveCard && typeof window.LiveCard.mountBillCard === "function") {
      window.LiveCard.mountBillCard(bubble, data);
    } else {
      bubble.textContent = window.LiveCard
        ? window.LiveCard.billHeadline(data)
        : ("今日 " + data.total_calls + " 次调用 / " + data.total_tokens + " token");
    }
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return data;
  }

  // ★ 2026-12-21（用户要求）：协作室（沙箱半屏里的群聊）里「安排任务」→ 把这句话送进主对话
  window.__sendChatText = function (text) {
    try {
      inputEl.value = String(text || "");
      if (window.SharedInput) window.SharedInput.set(inputEl.value, inputEl);
      if (typeof autoGrow === "function") autoGrow();
      send();
      return true;
    } catch (e) { return false; }
  };
  // ★ 2026-12-23（用户要求）：正在跑的时候用户又发来新指令 → **立刻响应**：
  //   打断当前这一轮（保留上一轮的记忆 + 已完成的情况），把新要求当成下一轮接着发。
  //   和「■ 终止」的区别：终止 = 作废；这里 = 中途调整，历史里写的是「按新要求调整，别推翻重做」。
  let _interjectText = "";
  window.__chatBusy = function () { return !!streaming; };
  // ★ 2026-12-24（用户要求）：协作室的发送按钮要跟主输入框「同一个状态」——
  //   有任务在跑时它是红色「■ 终止」，点了走这里（和主输入框的终止按钮是同一件事）。
  window.__stopTask = function () {
    try { stopStreaming(); return true; } catch (e) { return false; }
  };
  window.__interjectText = function (text) {
    // ★ 2026-12-31（用户要求）：✈ 立即发送 = **立刻转达，不打断当前轮** ——
    //   真正的中断只有「■ 终止」按钮（__stopTask）才做，主对话 / 协作室统一这条规则。
    //   转达由 PendingQ.sendItem 发 /api/sandbox/room/send（mid=1）完成：
    //   后端 whisper 定向给在岗员工 + 主智能体下一轮工具轮开头注入「老板刚说的」。
    const t = String(text || "").trim();
    if (!t) return false;
    if (!streaming) return window.__sendChatText(t);
    return true;   // 正在跑：不 abort、不调 /api/chat/stop，本轮继续跑完
  };
  async function send() {
    // ★ 2026-11-23：用户直接发新消息 → 上一次的「暂停断点」就作废了（按钮一并收起）
    if (pendingResume) {
      pendingResume = null;
      try { setResumeVisible(false); } catch (e) { /* 忽略 */ }
    }
    setFreeView(false);        // 自己发消息 → 恢复跟随，别停在半路
    lastMap = null;            // 新一轮：地图卡片重新从一张开始（合并只在一轮内生效）
    const text = inputEl.value.trim();
    const imgB64 = images.map((s) => s.split(",")[1]);
    if (!text && imgB64.length === 0 && !videoB64) return;
    // 「查看账单 / 能省多少」：本地直出速览卡，不进模型（纯展示，不动 streaming 状态）
    if (text && isBillAsk(text) && !imgB64.length && !videoB64) {
      addMsg("user", text);
      inputEl.value = ""; autoGrow();
      if (window.SharedInput) window.SharedInput.set("", inputEl);
      await showBillCard(7);
      return;
    }
    if (streaming) {
      // 2026-11-10：桌面端"发不出去"最常见的原因是 streaming 卡在 true（上一轮异常没复位），
      //   老代码直接 return，用户点什么都没反应。这里先判断是否真的还在跑：
      const idle = Date.now() - (window.__lastStreamAt || 0);
      const stuck = !abortCtl || idle > 60000;
      if (stuck) {
        console.warn("[send] streaming 卡住了（闲置 " + Math.round(idle / 1000) + " 秒），自动复位");
        streaming = false;
        try { abortCtl && abortCtl.abort(); } catch (e) { /* 忽略 */ }
        abortCtl = null;
        try { setStopVisible(false); $("#sendBtn").disabled = false; } catch (e) {}
        showToast("上一轮似乎卡住了，已自动复位，正在重发", "warn");
      } else {
        showToast("上一条还在生成，等它结束或点「■ 终止」", "warn");
        return;
      }
    }
    window.__lastStreamAt = Date.now();
    // ★ 2026-11-12：用户主动发消息 → 自动退出自由查看。
    //   否则开着「自由查看」时发出去的消息会被留在屏幕外，用户以为没发出去。
    setFreeView(false);
    const basePrompt = text || (videoB64 ? "分析这段视频的内容" : "请详细描述这张图片的内容");
    // ★ 画布圈选（2026-11-17）：上一轮回复里圈了一块 → 把 {cardId, rect} 拼进这条消息，
    //   用户不用再打字描述「就是这块」。没圈选时 promptText 与原来一字不差。
    let promptText = basePrompt;
    try {
      const pick = window.__takeCanvasPick ? window.__takeCanvasPick() : null;
      // 卡片画布（artifacts.js）与老画布（livecard.js）共用同一个 pick 结构，
      // 谁的描述函数在就用谁的；两个都不在就当没选中，行为与以前一致。
      let ctx = "";
      if (pick) {
        const A = window.__Artifacts;
        if (A && typeof A.canvasPickContext === "function") {
          ctx = A.canvasPickContext(pick);
        } else if (window.LiveCard && typeof window.LiveCard.canvasContext === "function") {
          ctx = window.LiveCard.canvasContext(pick);
        }
      }
      if (ctx) {
        promptText = basePrompt + "\n\n" + ctx;
        // 选中提示 / 「就这块改」输入框用过就收起（卡片本身留着，用户还能再选一次）
        try {
          Array.prototype.forEach.call(document.querySelectorAll(".lc-pick-note"), (n) => { n.hidden = true; });
        } catch (e1) { /* 忽略 */ }
        try { hideCanvasEditBar(); } catch (e2) { /* 忽略 */ }
      }
    } catch (e) { /* 拼不上就按普通消息发，绝不能因此发不出去 */ }
    addMsg("user", promptText);
    if (videoB64) {
      const el = document.createElement("div"); el.className = "msg user";
      el.innerHTML = `<div class="bubble">🎬 已附加视频关键帧 (${videoB64.length} 帧)</div>`;
      messagesEl.appendChild(el);
    } else {
      images.forEach((src) => {
        const el = document.createElement("div"); el.className = "msg user";
        el.innerHTML = `<div class="bubble" style="padding:6px"><img src="${src}" style="max-width:220px;border-radius:8px"></div>`;
        messagesEl.appendChild(el);
      });
    }
    const media = videoB64 ? [...videoB64] : imgB64;
    // 文档附件：把抽取出的正文带上（解析中的/失败的不要发）
    const docPayload = docs.filter((d) => d.text && d.text.trim())
                           .map((d) => ({ name: d.name, text: d.text }));
    if (docPayload.length) {
      const el = document.createElement("div");
      el.className = "msg user";
      el.innerHTML = `<div class="bubble doc-sent"></div>`;
      el.querySelector(".doc-sent").textContent =
        "📎 " + docPayload.map((d) => d.name).join("、");
      messagesEl.appendChild(el);
    }
    images = []; videoB64 = null; docs = []; renderAttachments();
    inputEl.value = ""; autoGrow();
    if (window.SharedInput) window.SharedInput.set("", inputEl);
    // 任务已经开始做了，「抄近道」提示条就该收起来（它只在动手之前有用）
    hideTaskReuse();
    await doSend(promptText, media.length ? media : null, docPayload);
    scheduleMemoryRefresh();   // 记忆提炼是后端异步防抖的，延迟补刷面板
  }

  // ---------- 涂抹选区编辑器 ----------
  const maskChip = $("#maskChip");
  const refreshMaskChip = () => { if (maskChip) maskChip.hidden = !selMask; };
  const clearSelMask = () => { selMask = null; selMaskOn = null; refreshMaskChip(); };

  const openMaskEditor = (imgDataUrl) => {
    const layer = document.createElement("div");
    layer.className = "mask-editor";
    layer.innerHTML =
      '<div class="me-box">' +
        '<div class="me-head">✂️ 涂抹要改的地方' +
          '<span class="me-tip">被涂到的区域才会重画，其余部分原样保留</span></div>' +
        '<div class="me-stage"><div class="me-wrap">' +
          '<img src="' + imgDataUrl + '" alt="">' +
          '<canvas></canvas>' +
        '</div></div>' +
        '<div class="me-bar">' +
          '<div class="seg">' +
            '<button type="button" data-mode="brush" class="on">🖌 涂抹</button>' +
            '<button type="button" data-mode="rect">▭ 矩形</button>' +
            '<button type="button" data-mode="erase">🧽 擦除</button>' +
          '</div>' +
          '<label>粗细 <input type="range" min="8" max="140" value="40"></label>' +
          '<span class="me-count">已涂 0%</span>' +
          '<span class="sp"></span>' +
          '<button type="button" class="btn ghost" data-act="clear">清空</button>' +
          '<button type="button" class="btn ghost" data-act="cancel">取消</button>' +
          '<button type="button" class="btn primary" data-act="ok">就用这块区域</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(layer);

    const img = layer.querySelector("img");
    const cv = layer.querySelector("canvas");
    const ctx = cv.getContext("2d");
    const countEl = layer.querySelector(".me-count");
    let mode = "brush", size = 40, ops = [], drawing = false, cur = null;

    // 记录"画了哪些笔"（而不是只存像素）：这样擦除、清空、导出蒙版都好做
    const init = () => {
      const w = img.naturalWidth || 1024, h = img.naturalHeight || 1024;
      cv.width = w; cv.height = h;
      paint();
    };
    const toCv = (ev) => {
      const r = cv.getBoundingClientRect();
      return [ (ev.clientX - r.left) * (cv.width / (r.width || 1)),
               (ev.clientY - r.top) * (cv.height / (r.height || 1)) ];
    };
    const paint = () => {
      const w = cv.width, h = cv.height;
      ctx.clearRect(0, 0, w, h);
      const base = Math.max(2, size * (w / (cv.getBoundingClientRect().width || w)));
      for (const op of ops) {
        const isErase = op.kind === "erase";
        ctx.globalCompositeOperation = "source-over";
        ctx.strokeStyle = ctx.fillStyle = isErase ? "rgba(0,0,0,.75)" : "rgba(255,64,64,.55)";
        ctx.lineWidth = Math.max(2, op.size || base);
        ctx.lineCap = "round"; ctx.lineJoin = "round";
        if (op.kind === "rect") {
          ctx.beginPath();
          ctx.rect(Math.min(op.x0, op.x1), Math.min(op.y0, op.y1),
                   Math.abs(op.x1 - op.x0), Math.abs(op.y1 - op.y0));
          ctx.fill();
        } else {
          ctx.beginPath();
          op.pts.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
          if (op.pts.length === 1) ctx.lineTo(op.pts[0][0] + .1, op.pts[0][1] + .1);
          ctx.stroke();
        }
      }
    };
    // 导出真正的蒙版：黑底 + 白笔（擦除画黑）
    const buildMask = () => {
      const w = cv.width, h = cv.height;
      const out = document.createElement("canvas");
      out.width = w; out.height = h;
      const o = out.getContext("2d");
      o.fillStyle = "#000"; o.fillRect(0, 0, w, h);
      const base = Math.max(2, size * (w / (cv.getBoundingClientRect().width || w)));
      for (const op of ops) {
        o.strokeStyle = o.fillStyle = op.kind === "erase" ? "#000" : "#fff";
        o.lineWidth = Math.max(2, op.size || base);
        o.lineCap = "round"; o.lineJoin = "round";
        if (op.kind === "rect") {
          o.beginPath();
          o.rect(Math.min(op.x0, op.x1), Math.min(op.y0, op.y1),
                 Math.abs(op.x1 - op.x0), Math.abs(op.y1 - op.y0));
          o.fill();
        } else {
          o.beginPath();
          op.pts.forEach((p, i) => (i ? o.lineTo(p[0], p[1]) : o.moveTo(p[0], p[1])));
          if (op.pts.length === 1) o.lineTo(op.pts[0][0] + .1, op.pts[0][1] + .1);
          o.stroke();
        }
      }
      // 顺带算一下覆盖率，让用户知道"涂够没涂够"
      let on = 0;
      const px = o.getImageData(0, 0, w, h).data;
      for (let i = 0; i < px.length; i += 4 * 7) { if (px[i] > 127) on++; }
      return { url: out.toDataURL("image/png"),
               ratio: on / Math.max(1, (px.length / (4 * 7))) };
    };

    const updateCount = () => {
      const m = buildMask();
      countEl.textContent = "已涂 " + Math.round(m.ratio * 100) + "%";
      if (m.ratio < 0.002 && ops.length) countEl.textContent += "（太少了，再涂一点）";
    };
    const stopDrag = () => {
      if (!drawing) return;
      drawing = false;
      if (cur && cur.kind === "brush" && cur.pts.length === 1) { ops.push(cur); }
      cur = null; paint(); updateCount();
    };
    cv.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      cv.setPointerCapture && cv.setPointerCapture(ev.pointerId);
      const [x, y] = toCv(ev);
      drawing = true;
      if (mode === "rect") cur = { kind: ops.length && ev.shiftKey ? "erase" : "rect", x0: x, y0: y, x1: x, y1: y, size: 4 };
      else cur = { kind: mode === "erase" ? "erase" : "brush", size: size * (cv.width / (cv.getBoundingClientRect().width || cv.width)), pts: [[x, y]] };
      paint();
    });
    cv.addEventListener("pointermove", (ev) => {
      if (!drawing || !cur) return;
      const [x, y] = toCv(ev);
      if (cur.kind === "rect") { cur.x1 = x; cur.y1 = y; }
      else cur.pts.push([x, y]);
      paint();
    });
    cv.addEventListener("pointerup", (ev) => {
      if (cur && cur.kind === "brush") ops.push(cur);
      else if (cur && cur.kind === "erase" && cur.pts) ops.push(cur);
      if (cur && cur.kind === "rect") ops.push(cur);
      cur = null; drawing = false; paint(); updateCount();
    });
    cv.addEventListener("pointerleave", stopDrag);

    layer.querySelectorAll(".seg button").forEach((b) => {
      b.onclick = () => {
        mode = b.dataset.mode;
        layer.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b));
      };
    });
    layer.querySelector('input[type=range]').oninput = (e) => { size = +e.target.value; };
    const close = () => { layer.remove(); };
    layer.querySelector('[data-act="cancel"]').onclick = close;
    layer.querySelector('[data-act="clear"]').onclick = () => { ops = []; paint(); updateCount(); };
    layer.querySelector('[data-act="ok"]').onclick = () => {
      const m = buildMask();
      if (m.ratio < 0.002) { showToast("还没涂到东西 —— 在图上涂一块再确认", "warn"); return; }
      selMask = m.url.split(",")[1];
      selMaskOn = imgDataUrl;
      refreshMaskChip();
      close();
      showToast("已选好区域，接着说要改成什么（例如「换成深蓝色」）", "ok");
    };
    layer.onclick = (e) => { if (e.target === layer) close(); };
    if (img.complete) init(); else img.onload = init;
  };

  if (maskChip) {
    const editBtn = $("#maskEditBtn"), clearBtn = $("#maskClearBtn");
    if (editBtn) editBtn.onclick = () => {
      if (selMaskOn) openMaskEditor(selMaskOn);
      else showToast("先在图片上点「✂️ 涂抹选区」再来重涂", "warn");
    };
    if (clearBtn) clearBtn.onclick = () => { clearSelMask(); showToast("已清除选区", ""); };
  }
  refreshMaskChip();

  // 给"不支持 fetch 流"的浏览器用的 XHR 增量读取器（2026-11-09）
  // 微信内置浏览器（X5）会把 fetch 的 ReadableStream 整段缓冲，
  // 但 XHR 的 onprogress 是能拿到增量 responseText 的 —— 用它模拟 reader。
  function makeXhrReader(url, headers, bodyStr, onAbortReg) {
    const queue = [];
    let done = false, fail = null, waiter = null, seen = 0;
    const wake = () => { const w = waiter; waiter = null; if (w) w(); };
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    Object.keys(headers || {}).forEach((k) => {
      try { xhr.setRequestHeader(k, headers[k]); } catch (e) { /* 忽略 */ }
    });
    xhr.onprogress = () => {
      const all = xhr.responseText || "";
      const chunk = all.slice(seen);
      seen = all.length;
      if (chunk) { queue.push(new TextEncoder().encode(chunk)); wake(); }
    };
    xhr.onload = () => {
      // ⚠️ 2026-11-09：XHR 的 onprogress 不一定把最后一段吐出来（尤其是收尾那一两百字节），
      //   这里在 load 时把 responseText 剩下的部分补一次 —— 否则手机上"最后几个字"会被吞。
      const all = xhr.responseText || "";
      if (all.length > seen) {
        const chunk = all.slice(seen);
        seen = all.length;
        if (chunk) queue.push(new TextEncoder().encode(chunk));
      }
      done = true; wake();
    };
    xhr.onerror = () => { fail = new Error("网络中断"); done = true; wake(); };
    xhr.onabort = () => { done = true; wake(); };
    xhr.send(bodyStr);
    if (typeof onAbortReg === "function") onAbortReg(() => { try { xhr.abort(); } catch (e) {} });
    return {
      read: async () => {
        while (!queue.length && !done) {
          await new Promise((r) => { waiter = r; });
        }
        if (queue.length) return { done: false, value: queue.shift() };
        if (fail) throw fail;
        return { done: true, value: undefined };
      },
    };
  }

  async function doSend(promptText, mediaB64, docPayload) {
    // ★ 2026-11-23：每一轮开始都清掉「暂停」标记（暂停只属于它那一轮）
    pausedNow = false;
    // 用户自己发的（不是系统续写）→ 重置自动续写次数，避免"断两次以后再也不敢续"
    try {
      if (!/上一条回复被截断/.test(String(promptText || ""))) window.__autoCont = 0;
    } catch (e) { /* 忽略 */ }
    history.push({ role: "user", content: promptText });

    // ⚠️⚠️ 2026-11-11 修（致命 bug）：`_prov` 必须声明在 doSend 的**函数作用域**里。
    //
    //   原来的写法是在下面那个 try 块里 `let _prov = ...`（大约第 4344 行）。
    //   `let` 是**块级作用域**，而这个函数里有两处引用在 try 块**之外**：
    //     · finishThinking() 里的第 4281 / 4288 行
    //     · 下面 1.8 秒那个 setTimeout 的第 3363 行
    //   于是它们每次执行都抛 `ReferenceError: _prov is not defined`。
    //
    //   为什么这个错误特别致命（实测复现）：
    //     catch 分支的**第一句**就是 `finishThinking()` —— 一崩就把后面那句
    //     `answerBubble.textContent = "❌ " + err.message` 整个跳过。
    //     后端明明已经返回了清清楚楚的错误原因，界面上却只剩一个 "…"，
    //     用户看到的就是「发出去没有任何反应 / 什么都没输出」。
    //     实测：把 API Key 改成无效值 → 气泡文本恒为 "…"，一个字都不显示。
    //
    //   修法：在这里声明一次，try 里那行改成**只赋值**（那行在锁定区外面，
    //   不触碰任何 🔒 区块）。同时这也让 finishThinking 能显示真实的模型名。
    let _prov = "auto";

    // ---------- 思考过程 / 工具条 / 媒体 / 正文：和群聊**同一份**构建代码 ----------
    // ★★ 2026-11-15（用户要求）：「群功能彻底与单人模式统一，前端用完全一样的代码」。
    //   这一整张卡现在由 LiveCard.makeSession() 建（思考卡 → 工具条 → 媒体 → 正文），
    //   群聊的 hdEnsure 调的是**同一个函数** —— 两边的 DOM 结构、class、思考渲染、
    //   工具 chip、代码改动列表、标题文案全部同源，不可能再出现「一边对一边不对」。
    //   手机上屏幕窄、可点的地方少 —— 思考过程**默认展开**，让用户真能看到它在想什么。
    const _autoThink = window.innerWidth <= 768;
    const _sess = window.LiveCard.makeSession({
      autoOpen: _autoThink,
      // 点击展开时补上全文。延迟求值：此刻 thinking 还在 TDZ，等点击时已声明。
      getText: () => thinking,
      // 逐字播放每吐一次字：同步 thinking（唯一真实来源）+ 刷新标题字数。
      // 思考正文的绘制由 makeSession 内部做（增量追加，不再每帧整块重设）。
      onTick: (text) => {
        thinking = text;
        _sess.think.setThinkingLen(thinking.length);
      },
    });
    const _think = _sess.think;
    const thinkWrap = _sess.thinkWrap;
    const thinkHdr = _think.hdr;
    const thinkStatus = _think.status;
    const thinkArrow = _think.arrow;
    const thinkBody = _think.body;
    const _tools = _sess.tools;
    const toolWrap = _sess.toolWrap;
    const mediaWrap = _sess.mediaWrap;
    const answerWrap = _sess.answerWrap;
    const answerBubble = _sess.answerBubble;
    _sess.mount(messagesEl);
    // ★ 沙箱画布（2026-12-19）：这一轮从第一笔开始就在聊天区挂一块小画布，
    //   实时画「思考 / 调工具 / 写文件 / 作答」，点「进入沙箱」可放大（半屏/全屏）。
    try {
      if (window.Sandbox) window.Sandbox.begin(promptText, { keepSubs: !!window.__sbxKeepSubs });
    } catch (e) { /* 画布失败不影响对话 */ }
    window.__sbxKeepSubs = false;
    // 本地 qwen3-vl 不是推理模型，永远不会有思考 → 别让「思考中…」一直挂着误导人
    setTimeout(() => {
      if (thinking.length === 0 && String(_prov || "").indexOf("deepseek") !== 0) {
        thinkStatus.textContent = "🧠 本地模型不输出思考链";
      }
    }, 1800);
    const updateThinkStatus = () => _think.setThinkingLen(thinking.length);
    // ★ 2026-11-11 用户要求：「思考时，模型的思考框永远要居于最下方，以便我监控思考过程」。
    //   做法：思考期间把思考框挪到消息流末尾，并用 .think-dock 粘住视口底部；
    //   正文一开始输出就挪回原位（工具条之前），免得挡住答案。
    // 2026-11-12：贴不贴底由「🧠 思考框跟随 / 📍 思考框固定」按钮决定（thinkFollow）。
    thinkWrap._home = toolWrap;      // 取消跟随时回到这里（工具条之前）
    // 新一轮开始：上一轮还浮着的思考框一律收回原位，免得在左下角越堆越多
    Array.from(_thinkBoxes).forEach((w) => {
      if (w !== thinkWrap) { undockOne(w, true); _thinkBoxes.delete(w); }
    });
    _thinkBoxes.add(thinkWrap);
    _thinkLive = thinkWrap;          // 登记成「当前这轮的思考框」，按钮切换时能立刻生效
    if (thinkFollow) dockOne(thinkWrap);   // fixed 悬浮，不占消息流高度
    const undockThink = () => {
      if (_thinkLive === thinkWrap) _thinkLive = null;
      // ★ 2026-11-12 用户反馈「点了跟随，思考一会儿又回到原位」：
      //   原来是正文一输出就无条件收回原位 —— 把用户选的「跟随」也一起盖掉了。
      //   现在只有用户选「固定」时才收回；选「跟随」就让它一直浮着，直到下一轮开始。
      if (!thinkFollow) undockOne(thinkWrap);
    };
    scrollBottom();     // 走统一入口：自由查看期间不抢滚动位置
    // 后端可能发来 note（例如"输出被长度上限截断，正在重试"），
    // 收起来备用：万一最终没有正文，就把它显示出来，而不是留一个空气泡
    const notes = [];
    // 联网检索的来源清单：由后端在 ui 事件里单独发来，
    // 在回答下方渲染成可伸缩列表（不再让模型把链接写进正文）
    let sourcesData = null;

    let thinking = "", answer = "";
    // 回复形态闸门：后端把超长回复切成多段时，这里收下 parts，收尾按段渲染
    let answerParts = null;
    // 本轮工具产出的「实时卡片」元数据（后端随工具结果附上：地图坐标 / 图片 /
    // 文档名…）。收尾时内嵌进回答气泡顶部，用户不用去面板里翻产出。
    let liveCards = [];
    // ★ 2026-11-08：流式时也**边到边渲染 Markdown**（节流 ~120ms）。
    //   以前是 textContent 原样贴，用户看到的是「**PPT**」「### 」这种原始符号，
    //   观感像"没有格式化 / 不是流式"。现在每 120ms 重渲染一次，收尾再定稿。
    let _paintAt = 0, _paintTimer = null;
    // ⚠️ 2026-11-08：用户报「小蓝条一直一闪一闪的」= 流没结束但也没内容。
    //   后端可能卡在工具里（比如等一个没人回答的确认框，最长 15 分钟），
    //   这段时间界面看起来"活着"其实什么都没发生。这里加个看门狗：
    //   90 秒没有任何事件 → 移掉光标 + 明确告诉用户，别让人干等。
    // ★ 2026-11-15：看门狗实现搬到 livecard.js 的 makeWatchdog()，单聊和群聊共用。
    //   阈值沿用原来的实际值（硬上限 60 分钟、空闲 10 分钟才提示、每 5 秒检查一次），
    //   提示文案和光标清理动作也一字未改。
    let _lastEventAt = Date.now();      // 保留：6463 行仍在写它，语义不变
    const _watchdog = window.LiveCard.makeWatchdog({
      isActive: () => streaming,
      onHardAbort: () => {
        try { abortCtl.abort(); } catch (e) { /* ignore */ }
        answerBubble.querySelectorAll(".stream-cursor").forEach((n) => n.remove());
        showToast("这轮超过 20 分钟还没结束，已自动中断并保留已生成的部分", "warn");
      },
      onIdle: () => {
        answerBubble.querySelectorAll(".stream-cursor").forEach((n) => n.remove());
        showToast("已经 90 秒没有任何新内容 —— 模型可能卡在某个工具里了，"
                  + "可以点「■ 终止」重来", "warn");
        if (thinkStatus && thinkStatus.textContent.indexOf("思考中") === 0) {
          thinkStatus.textContent = "🧠 卡住了（90 秒无响应）";
        }
      },
    });
    _watchdog.start();
    const paintAnswer = (force) => {
      const now = Date.now();
      if (!force && now - _paintAt < 120) {
        if (!_paintTimer) {
          _paintTimer = setTimeout(() => {
            _paintTimer = null;
            if (!streaming) return;      // 已经收尾就别再动
            paintAnswer(true);
          }, 130);
        }
        return;
      }
      _paintAt = now;
      // 2026-11-10：流式阶段**不再做 markdown**。
      //   实测：收尾渲染那一步偶尔不执行（异常/分支没走到），屏幕就只剩流式的最后状态；
      //   而流式用的是 mdToHtml，尾部会被吃掉。这里直接 textContent，屏幕 === answer。
      if (answer) undockThink();   // 正文开始输出 → 思考框回归原位
      answerBubble.textContent = answer;
      answerBubble.style.whiteSpace = "pre-wrap";
      const _cur = document.createElement("span");
      _cur.className = "stream-cursor";
      answerBubble.appendChild(_cur);
    };
    // ---------- 思考过程平滑逐字播放 ----------
    // ★ 2026-11-15：实现搬到 livecard.js 的 makeThinkPlayer()，单聊和群聊共用。
    //   「每帧字数不能写死、要跟着积压量自适应」这条逻辑原样保留 ——
    //   写死 5 字/26ms 时，模型思考一旦更快，队列就越积越长，
    //   表现是「思考半天不动、结束前突然刷一大段」。
    //   thinking 仍是**唯一真实来源**（收尾、兜底、重试分支都直接读写它），
    //   player 每吐一次字就把它同步回来，所以那些读取点一行都不用改。
    // ★ 2026-11-15：播放器就是 makeSession 内部那一个（onTick 已在上面接好）。
    //   原来这里另建一个、并且用 `thinkBody.textContent = thinking + "▌"` 每帧
    //   整块重设 —— 思考到 5000 字时每秒重排 3 万字。现在两边的绘制逻辑同一份。
    const _thinkPlayer = _sess.player;
    const pushThinking = (delta) => _thinkPlayer.push(delta);
    const stopThinking = () => {
      _thinkPlayer.stop();
      thinking = _thinkPlayer.text();   // 待播的剩余一次性补齐（与旧行为一致）
    };
    // ★ 2026-11-15：文案映射（含「正在生成图片…」这些状态话术）搬进 livecard.js，
    //   单聊和群聊共用同一份 —— 原来群聊那套少了几个分支，工具状态就显示得不一样。
    // ★ 2026-12-26（用户要求）：调用 MCP（例如用 MCP 生成图片）时，前端要显示
    //   「生成过程的详情 + 动画」—— 脉冲小点 + 服务器›工具 + 参数摘要 + 已用时秒数。
    //   后端 tool_start 里带 mcp:{server,tool} 才走这里；非 MCP 工具照旧只显示小 chip。
    const _mcpLives = {};
    const _briefArgs = (a) => {
      try {
        if (!a || typeof a !== "object") return "";
        return Object.keys(a).slice(0, 2).map((k) => {
          let v = a[k];
          if (typeof v !== "string") v = JSON.stringify(v);
          v = String(v == null ? "" : v).replace(/\s+/g, " ").trim();
          return k + "=" + (v.length > 46 ? v.slice(0, 46) + "…" : v);
        }).join(" · ");
      } catch (e) { return ""; }
    };
    const addMcpLive = (st) => {
      try {
        const m = st.mcp || {};
        const row = document.createElement("span");
        row.className = "mcp-live";
        const dot = document.createElement("i");
        dot.className = "mcp-dot";
        const txt = document.createElement("span");
        const brief = _briefArgs(st.args);
        const label = "MCP · " + (m.server || "服务器") + " › " + (m.tool || st.name || "工具") +
                      (brief ? " · " + brief : "");
        const t0 = Date.now();
        const tick = () => {
          txt.textContent = label + " · 已用 " + Math.round((Date.now() - t0) / 1000) + "s";
        };
        tick();
        row.appendChild(dot); row.appendChild(txt);
        if (toolWrap) toolWrap.appendChild(row);
        const timer = setInterval(tick, 1000);
        _mcpLives[st.name || ""] = { row: row, timer: timer, txt: txt, label: label };
        thinkStatus.textContent = "🔌 正在调用 MCP · " + (m.server || "") + " › " + (m.tool || "");
      } catch (e) { /* 详情行坏了不影响主流程 */ }
    };
    const finishMcpLives = (names) => {
      Object.keys(_mcpLives).forEach((k) => {
        if (names && names.indexOf(k) < 0) return;
        const it = _mcpLives[k];
        clearInterval(it.timer);
        it.row.classList.add("done");
        it.txt.textContent = it.label + " · ✓ 完成";
        delete _mcpLives[k];
      });
    };
    const addToolChip = (name, st) => {
      _tools.add(name, (t) => { thinkStatus.textContent = t; });
      if (st && st.mcp) addMcpLive(st);
    };

    // ---------- 代码卡片：模型跑了什么代码、结果怎样，都能直接看、直接改、直接重跑 ----------
    // 模型在回答里贴的代码块也会用它渲染（见 renderAnswerWithCode）。
    // ---- 自开发改动卡片（2026-11-08）----
    // 用户要求：改了哪个文件、改了什么要能点开看详情，但**不许把页面撑变形**。
    // 做法：默认只显示一行摘要；展开后 diff 在 max-height 320px 的容器里滚动。
    // ---------- 代码改动汇总列表（2026-11-10）----------
    // ⚠️ 用户原话：「每次修改代码不要一份一份往下堆，这样我看不到你的思考过程，
    //    我想要你把更改的代码像列表一样收起与展开，就跟生成文库那样差不多」。
    // 以前：每改一个文件就往聊天里追加一张 sd-card，一轮改 6 个文件就是 6 张卡，
    //      把正文和思考都挤到屏幕外。现在：本轮所有改动收进**一个**折叠列表 ——
    //      列表头「🛠 本轮代码改动 · N 处 · +X −Y」可整体收起；
    //      列表里每个文件只占一行（类型 + 路径 + 增删数），点这一行才展开 diff。
    // ★ 2026-11-15：整个列表的构建搬到 livecard.js 的 makeCodeList()。
    //   原来群聊的 hdAddCode 里又抄了一份一模一样的 .sd-row 结构 ——
    //   两份实现改一处另一处就走样，这是「两边风格总有一边不对」的根源。
    //   现在只有 livecard.js 那一份，单聊和群聊调的是同一个函数。
    let selfdevList = null;       // 兼容保留：外部只关心「这张列表在不在」
    // ★ 2026-11-15：列表控制器来自 makeSession（和群聊同一份），不再单独建一个。
    //   原来的 refreshSelfdevSum 没有任何调用点（汇总由 makeCodeList.add 内部刷新），已删。
    const ensureSelfdevList = () => {
      selfdevList = _sess.ensureCodeList().box;
      return selfdevList;
    };

    // 单个文件一行：点这一行才展开它的 diff（原 sd-card 的详情逻辑原样保留）
    // 单个文件一行：结构、class、展开/收起交互全部由 livecard.js 提供，
    // 单聊和群聊产出的是**同一种** .sd-row（群聊原来那份 hdAddCode 已删掉）。
    // 回撤按钮的动作留在 app.js —— 模块不该知道 /api/selfdev/rollback 和 toast。
    const makeSelfdevCard = (ui) => {
      ensureSelfdevList();
      const hooks = {
        onRollback: async (rel, backup, btn) => {
          btn.disabled = true;
          try {
            const r = await (await fetch("/api/selfdev/rollback", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ rel: rel, backup: backup }) })).json();
            if (r.ok) {
              btn.textContent = "✅ 已回撤";
              showToast("已回撤 " + rel + "（刷新后生效）", "ok");
            } else {
              btn.textContent = "↩ 回撤这个文件";
              btn.disabled = false;
              showToast("回撤失败：" + (r.error || r.msg || ""), "err");
            }
          } catch (e) {
            btn.disabled = false;
            showToast("回撤失败：" + e.message, "err");
          }
        },
      };
      // add() 内部已包含：追加到列表、刷新汇总、整列被收起时自动展开
      return _sess.ensureCodeList().add(ui, hooks);
    };

    // ---- 代码卡片分组：一次跑很多段代码时，不让卡片一张张往下堆 ----
    // 2026-11-11 用户反馈：模型一轮里连着跑好几段代码，每段一张大卡片，
    // 聊天区被这些提示塞满、翻不到正文。现在**连续的**代码卡片自动收进同一个
    // 分组，分组头只占一行「🐍 本地执行的代码 · N 段」，点一下整组收起/展开。
    const codeGroupOf = (parent) => {
      const last = parent.lastElementChild;
      if (last && last.classList && last.classList.contains("code-group")) return last;
      const g = document.createElement("div");
      g.className = "code-group";
      const head = document.createElement("div");
      head.className = "code-group-head";
      // 用 createElement 逐个建，而不是 innerHTML 拼串：可读、可控、便于自测
      const ttl = document.createElement("span");
      ttl.className = "cg-title";
      ttl.textContent = "🐍 本地执行的代码";
      const cntEl = document.createElement("span");
      cntEl.className = "cg-count";
      const btn = document.createElement("button");
      btn.className = "btn sm ghost cg-toggle";
      btn.type = "button";
      btn.textContent = "▴ 全部收起";
      head.appendChild(ttl);
      head.appendChild(cntEl);
      head.appendChild(btn);
      const body = document.createElement("div");
      body.className = "code-group-body";
      g.appendChild(head);
      g.appendChild(body);
      g.__body = body;
      g.__cnt = cntEl;
      // ⚠️ 和 sd-card 一样：不要用 btn.click() —— 某些嵌入环境里元素没有 click()
      const sync = () => {
        const collapsed = g.classList.contains("collapsed");
        body.hidden = collapsed;
        btn.textContent = collapsed ? "▾ 展开全部" : "▴ 全部收起";
      };
      const toggle = () => { g.classList.toggle("collapsed"); sync(); };
      btn.onclick = (ev) => { ev.stopPropagation(); toggle(); };
      head.onclick = toggle;
      sync();
      parent.appendChild(g);
      return g;
    };
    const appendCodeCard = (parent, card) => {
      const g = codeGroupOf(parent);
      g.__body.appendChild(card);
      if (g.__cnt) g.__cnt.textContent = "· " + g.__body.querySelectorAll(".code-card").length + " 段";
      return card;
    };

    const makeCodeCard = (ui, title) => {
      const card = document.createElement("div");
      card.className = "code-card";
      const risk = (ui.risky || []).length
        ? `<span class="code-risk" title="这些操作已经过你批准">⚠ ${escapeHtml((ui.risky || []).join("、"))}</span>`
        : "";
      const meta = [];
      if (ui.seconds) meta.push("⏱ " + ui.seconds + "s");
      if (ui.rc === 0) meta.push("退出码 0");
      else if (ui.rc !== null && ui.rc !== undefined) meta.push("退出码 " + ui.rc);
      card.innerHTML =
        `<div class="code-head"><span class="code-title">${escapeHtml(title || "🐍 本地执行的代码")}</span>${risk}` +
        `<span class="code-meta">${escapeHtml(meta.join(" · "))}</span>` +
        `<span class="code-btns"><button class="btn sm ghost code-ws" title="直接写进开发台当前项目，并立刻在编辑器里打开 —— 不用手动复制粘贴">📝 写进开发台</button>` +
        `<button class="btn sm ghost code-edit">✏ 编辑</button>` +
        `<button class="btn sm ghost code-run">▶ 运行</button>` +
        `<button class="btn sm ghost code-save">💾 存到文库</button>` +
        `<button class="btn sm ghost code-copy">📋 复制</button></span>` +
        // ★ 2026-11-11 用户要求：卡片默认缩成「一条」，折叠时右侧只显示这个提示
        `<span class="code-open-hint">▸ 展开</span></div>` +
        `<pre class="code-body"><code></code></pre><div class="code-out"></div>` +
        // 运行中才显示：给程序喂标准输入（程序里有 input() 时全靠它）
        `<div class="code-stdin" hidden><input class="code-stdin-in" spellcheck="false" ` +
        `placeholder="程序在等输入的话，在这里打字后回车（一行一次）">` +
        `<button class="btn sm ghost code-stdin-send">发送</button></div>`;
      const codeEl = card.querySelector(".code-body code");
      const wsBtn = card.querySelector(".code-ws");
      const editBtn = card.querySelector(".code-edit");
      const runBtn = card.querySelector(".code-run");
      const saveBtn = card.querySelector(".code-save");
      const copyBtn = card.querySelector(".code-copy");
      const outEl = card.querySelector(".code-out");
      const stdinRow = card.querySelector(".code-stdin");
      const stdinIn = card.querySelector(".code-stdin-in");
      const stdinSend = card.querySelector(".code-stdin-send");
      let current = ui.code || "";
      codeEl.textContent = current;

      // ★ 长代码**默认折叠**（用户要求：不要把整段代码摊在聊天里）
      //   短代码（≤12 行且 ≤700 字）照旧直接显示，免得为三五行还要点一下。
      const _lines = current.split("\n").length;
      // ★ 2026-11-08 用户要求：「默认收起，我自己决定展开还是收缩」。
      //   原来是 >12 行才折，结果模型一次产出好几段短代码，每段都摊开，
      //   屏幕瞬间被占满。现在**一律默认收起**，点一下才展开。
      let _collapsed = true;
      const _tg = document.createElement("button");
      _tg.className = "btn sm ghost code-toggle";
      _tg.type = "button";
      // ★ 2026-11-11 用户要求：「代码折叠框除了上方有折叠按钮，下方也需要有」。
      //   原因：长代码展开后要滚回卡片顶部才够得着收起按钮，很麻烦。
      //   底部这个与顶部共用同一个切换函数，文案跟着状态同步。
      let _tg2 = null;
      const _syncTg = () => {
        card.classList.toggle("collapsed", _collapsed);
        _tg.textContent = _collapsed
          ? "▸ 展开代码（" + _lines + " 行 / " + current.length + " 字）"
          : "▾ 收起代码";
        if (_tg2) _tg2.textContent = _collapsed ? "▸ 展开代码" : "▾ 收起代码";
      };
      // ★ 2026-11-12：原来靠 CSS 的 max-height 0 ↔ 460px 过渡，短代码从 0 到实际
      //   高度只用了 460px 里的前一小段，视觉上就是「啪」一下弹开。改成量真实高度补间。
      const _toggle = () => animHeight(card, () => { _collapsed = !_collapsed; _syncTg(); });
      _tg.onclick = _toggle;
      const _btns = card.querySelector(".code-btns");
      if (_btns) _btns.prepend(_tg);
      // ★ 2026-11-11 简化：删掉底部重复的「展开/收起代码」按钮。
      //   原来一张卡最多挂 7 个按钮，很乱；现在底部只留一个「收起整张卡片」。

      // ★ 2026-11-11 用户要求：除了在下方折叠「代码」，还要能折叠「整张卡片」这个框。
      //   场景：长代码展开后卡片很高，想把它整个收成一行，聊天区立刻清爽。
      //   与上面的代码折叠是两套独立状态：整框收起时保留代码的折叠/展开记忆。
      // ★ 2026-11-11 用户要求：「收缩到只剩一条」—— 所以默认就是整框收起状态，
      //   聊天里每段代码只占一行，要看内容再点开。
      let _cardCollapsed = true;
      const _tg3 = document.createElement("button");
      _tg3.className = "btn sm ghost code-card-toggle code-card-toggle-b";
      _tg3.type = "button";
      _tg3.title = "收起 / 展开整张代码卡片（只保留标题行）";
      const _syncCard = () => {
        card.classList.toggle("card-collapsed", _cardCollapsed);
        _tg3.textContent = _cardCollapsed ? "▾ 展开整张卡片" : "▴ 收起整张卡片";
      };
      const _flipCard = () => animHeight(card, () => { _cardCollapsed = !_cardCollapsed; _syncCard(); });
      _tg3.onclick = _flipCard;
      card.appendChild(_tg3);
      // 收起状态下整张卡只剩标题行 —— 点这一行也能展开，不用去找按钮
      const _chead = card.querySelector(".code-head");
      if (_chead) {
        _chead.onclick = (ev) => {
          if (!_cardCollapsed) return;                    // 展开时标题行里的按钮照常可用
          if (ev.target && ev.target.closest && ev.target.closest(".code-btns")) return;
          _flipCard();
        };
      }
      _syncCard();
      _syncTg();

      const paintOut = (r) => {
        const bits = [];
        if (r.out) bits.push(`<div class="code-part"><b>输出</b><pre>${escapeHtml(r.out)}</pre></div>`);
        if (r.err) bits.push(`<div class="code-part err"><b>${r.rc ? "报错" : "提示"}</b><pre>${escapeHtml(r.err)}</pre></div>`);
        if (!r.out && !r.err) bits.push('<div class="code-part empty">（没有输出 —— 代码里要用 print() 打印结果）</div>');
        if (r.seconds !== undefined && r.seconds !== null) bits.push(`<div class="code-time">耗时 ${r.seconds}s</div>`);
        outEl.innerHTML = bits.join("");
      };
      if (ui.out || ui.err) paintOut(ui);

      // 编辑：把 <pre> 换成 textarea（所见即所得，改完直接跑）
      let editing = false;
      let area = null;
      editBtn.onclick = () => {
        // ⚠️ 替换的父节点要用 card，**不能用 pre 自己**：
        // `<pre>` 本身就是 .code-body，在它自己身上 querySelector(".code-body")
        // 只会搜子元素、返回 null，replaceChild(x, null) 会抛异常，
        // 结果就是"点了编辑按钮毫无反应"（踩过）。
        const pre = card.querySelector(".code-body");
        if (!editing) {
          area = document.createElement("textarea");
          area.className = "code-edit-area";
          area.spellcheck = false;
          area.value = current;
          card.replaceChild(area, pre);
          editing = true;
          editBtn.textContent = "✔ 完成";
          area.focus();
        } else {
          current = area.value;
          const np = document.createElement("pre");
          np.className = "code-body";
          const c = document.createElement("code");
          c.textContent = current;
          np.appendChild(c);
          card.replaceChild(np, area);
          editing = false;
          editBtn.textContent = "✏ 编辑";
        }
      };
      const grab = () => (editing && area ? area.value : current);

      // ---- ▶ 运行：**流式**跑，不设时限 ----
      // 为什么不用 /api/code/run：那个是同步的（跑完才出字）而且有硬性时限 ——
      // 计时器、服务器、番茄钟这类**本来就要一直跑**的程序，点运行只会等来
      // 一句"执行超过 25 秒，已被强制中止"，看起来像程序坏了（实测用户就是这么被卡住的）。
      // 现在：边跑边出字、不设时限、随时能停。
      //
      // 进度条/倒计时用的是 `print(x, end='\r')` —— 一个换行都没有。
      // 所以显示前要把同一行里的 \r 折叠掉，否则一屏都是 "25:00 24:59 24:58…"。
      const foldCR = (s) => s.split("\n").map((ln) => {
        if (ln.indexOf("\r") === -1) return ln;
        const parts = ln.split("\r").filter((x) => x !== "");
        return parts.length ? parts[parts.length - 1] : "";
      }).join("\n");
      let runningId = null;
      // 往正在跑的程序里送一行标准输入（程序里有 input() 时靠它）
      const sendStdin = async () => {
        if (!runningId) { showToast("现在没有正在跑的程序", "warn"); return; }
        const v = stdinIn.value;
        stdinIn.value = "";
        const rid = runningId;
        try {
          const r = await api("/api/ws/run_input",
            { method: "POST", body: JSON.stringify({ id: rid, data: v }) });
          if (r && r.ok === false) showToast(r.error || "输入送不进去", "warn");
        } catch (e) {
          showToast("输入送不进去：" + String(e.message || e), "warn");
        }
      };
      stdinSend.onclick = sendStdin;
      stdinIn.onkeydown = (e) => {
        // 回车就发；程序里一次 input() 读一行，所以这里不要自动补内容
        if (e.key === "Enter") { e.preventDefault(); sendStdin(); }
      };
      runBtn.onclick = async () => {
        if (runningId) {                 // 再点一次 = 停止
          const rid = runningId;
          runningId = null;
          runBtn.textContent = "停止中…";
          runBtn.disabled = true;
          try { await api("/api/ws/run_stop", { method: "POST", body: JSON.stringify({ id: rid }) }); }
          catch (e) {}
          runBtn.disabled = false;
          runBtn.textContent = "▶ 运行";
          runBtn.title = "";
          stdinRow.hidden = true;
          return;
        }
        const code = grab();
        if (!code.trim()) { showToast("代码是空的", "warn"); return; }
        // 兜底：万一漏进来的是「内部工具调用」那坨 JSON（不是代码），别拿去跑 ——
        // 那只会得到 `SyntaxError: '{' was never closed`，把人吓一跳。
        if (looksLikeToolCall(ui.lang || "", code)) {
          showToast("这段不是代码，是一次内部工具调用（已折叠），不用运行它", "warn");
          return;
        }
        current = code;
        const rid = "card-" + Date.now();
        runningId = rid;
        runBtn.textContent = "■ 停止";
        runBtn.title = "点它就能随时停掉正在跑的程序";
        stdinRow.hidden = false;         // 运行中显示输入框：带 input() 的程序靠它
        let raw = "";
        const paintLive = () => {
          outEl.innerHTML = `<div class="code-part"><b>运行中…</b><pre>${escapeHtml(foldCR(raw))}</pre></div>`;
          outEl.scrollTop = outEl.scrollHeight;
        };
        outEl.innerHTML = '<div class="code-part">正在启动…</div>';
        try {
          const resp = await fetch("/api/code/run_stream", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code, id: rid }) });
          if (!resp.ok) throw new Error(resp.statusText || ("HTTP " + resp.status));
          const reader = resp.body.getReader();
          const dec = new TextDecoder();
          let buf = "";
          while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            const lines = buf.split("\n"); buf = lines.pop();
            for (const line of lines) {
              if (!line.trim()) continue;
              let o; try { o = JSON.parse(line); } catch { continue; }
              if (o.t === "out") { raw += o.data; paintLive(); }
              else if (o.t === "end") {
                if (!o.ok) throw new Error(o.error || "启动失败");
                paintOut({ out: foldCR(raw), rc: o.rc, seconds: o.seconds });
              }
            }
          }
          if (!raw) outEl.innerHTML = '<div class="code-part empty">（没有输出 —— 代码里要用 print() 打印结果）</div>';
        } catch (e) {
          outEl.innerHTML =
            `<div class="code-part err">运行失败：${escapeHtml(String(e.message || e))}</div>`;
        } finally {
          if (runningId === rid) runningId = null;
          runBtn.textContent = "▶ 运行";
          runBtn.title = "";
          stdinRow.hidden = true;
        }
      };
      // 存到生成文库：代码模型那一轮没有工具，保存只能靠这个按钮。
      // 后端会按语言挑后缀、优先用用户点名的文件名（"就叫 stats.py"）。
      saveBtn.onclick = async () => {
        const code = grab();
        if (!code.trim()) { showToast("代码是空的", "warn"); return; }
        current = code;
        saveBtn.disabled = true;
        try {
          const r = await api("/api/code/save", {
            method: "POST",
            body: JSON.stringify({ code, language: ui.lang || "", user_text: ui.userText || "" }),
          });
          showToast("已存入生成文库：" + (r.rel || ""), "ok");
          // 面板可能正开着：刷新一下列表（不传参，别改当前选中项）
          try { if (typeof loadDoclib === "function") loadDoclib(); } catch (e) {}
        } catch (e) {
          showToast("保存失败：" + String(e.message || e), "warn");
        } finally {
          saveBtn.disabled = false;
        }
      };
      copyBtn.onclick = async () => {
        try {
          await navigator.clipboard.writeText(grab());
          showToast("代码已复制", "ok");
        } catch (e) {
          showToast("复制失败，请手动选中", "warn");
        }
      };
      // 写进开发台：一步落盘到**当前工作区项目**并立刻在编辑器里打开。
      // 为什么要有它：开发台的 workspace_write 只有模型自己能调，
      // 模型在聊天里贴的代码块是纯文本 —— 原来只能「📋 复制」再手动粘进编辑器，
      // 等于把 AI 的输出又搬一遍。文件名优先用用户点名的那个（"就叫 stats.py"）。
      wsBtn.onclick = async () => {
        const code = grab();
        if (!code.trim()) { showToast("代码是空的", "warn"); return; }
        current = code;
        if (!window.Studio || !window.Studio.reveal) {
          showToast("开发台还没就绪，稍后再试", "warn"); return;
        }
        wsBtn.disabled = true;
        const oldText = wsBtn.textContent;
        wsBtn.textContent = "写入中…";
        try {
          const r = await api("/api/ws/code", {
            method: "POST",
            body: JSON.stringify({ code, language: ui.lang || "",
                                   user_text: ui.userText || "" }),
          });
          showToast((r.overwrote ? "已覆盖并写进开发台：" : "已写进开发台：") + r.rel, "ok");
          await window.Studio.reveal(r.rel);
        } catch (e) {
          showToast("写入失败：" + String(e.message || e), "warn");
        } finally {
          wsBtn.disabled = false;
          wsBtn.textContent = oldText;
        }
      };
      return card;
    };

    /* AI 真的把文件写到磁盘上、而开发台没开着时给的提示卡片。
       为什么不直接弹开发台：用户可能只是在聊天里问问题，AI 顺手存了个文件，
       整页盖上去会很打扰。但也不能什么都不说 —— 那样用户根本不知道文件在哪，
       只能去聊天里复制粘贴。所以给一张卡片，点一下就到。 */
    const makeWsCard = (ui) => {
      const card = document.createElement("div");
      card.className = "ws-card";
      card.innerHTML =
        `<span class="ws-ico">📄</span>` +
        `<span class="ws-txt">AI 写入了 <b>${escapeHtml(ui.rel)}</b>` +
        (ui.chars ? `（${ui.chars} 字）` : "") + `</span>` +
        `<button class="btn sm ghost ws-open">在开发台打开</button>`;
      const go = async () => {
        if (window.Studio && window.Studio.reveal) {
          await window.Studio.reveal(ui.rel);
          card.classList.add("done");
        } else showToast("开发台还没就绪，稍后再试", "warn");
      };
      card.querySelector(".ws-open").onclick = (e) => { e.stopPropagation(); go(); };
      card.onclick = go;
      return card;
    };

    // 回答里的**站内下载链接**渲染成可点按钮（实现在文件上方 addMsg 附近，
    // 那里是顶层函数声明，历史恢复和实时回答两条路径都能用）。
    // ⚠️ 回答里的"代码块"未必都是代码。
    // 代码模型那一轮用的是**文本协议**：它会把工具调用写成一个 ```tool 块塞在正文里
    // （`{"name": "workspace_write", "arguments": {...}}`），后端会把它们摘掉；
    // 万一漏了一个（实测：模型把 JSON 的最后一个 `}` 漏了 → 后端解析失败 → 块留在正文里），
    // 这里就是最后一道闸 —— 否则那段 JSON 会变成一张"可编辑可运行"的代码卡片，
    // 用户点「▶ 运行」得到 `SyntaxError: '{' was never closed`，
    // 而且会看到好几张一模一样的卡片，完全不知道发生了什么。
    // ⚠️ 用**函数声明**而不是 const 箭头函数：后者在初始化之前被调用会抛
    // TDZ ReferenceError（而历史会话回放可能发生在初始化之前）。函数声明会提升。
    function looksLikeToolCall(lang, body) {
      if (/^(tool|tool_call|tool-call)$/i.test(String(lang || "").trim())) return true;
      const s = String(body || "").trim();
      return /^\{\s*"(name|tool|function)"\s*:/.test(s)
        && /"(arguments|parameters|args|input)"\s*:/.test(s);
    }

    const renderAnswerWithCode = (bubble, text, userText) => {
    // 这条路径也走 mdToHtml，产物链接同样收集起来
    if (window.__Artifacts) window.__Artifacts.begin();
      text = stripToolLeak(text);          // 先摘掉泄漏的工具调用（见 stripToolLeak）
      const parts = [];
      const re = /```([a-zA-Z0-9_+#.-]*)[ \t]*\n([\s\S]*?)```/g;
      let last = 0, m;
      while ((m = re.exec(text)) !== null) {
        if (m.index > last) parts.push({ t: "text", v: text.slice(last, m.index) });
        const _lg = String(m[1] || "").toLowerCase();
        if (looksLikeToolCall(m[1], m[2])) {
          parts.push({ t: "raw" });          // 内部工具调用：不渲染成代码卡片
        } else if (_lg === "viz" || _lg === "chart" || _lg === "card") {
          // ★ 2026-11-20 修（用户报「卡片里没有图表」）：
          //   以前所有围栏都走 makeCodeCard → ```viz 变成一张带「▶ 运行」的代码卡片，
          //   界面上只看到一段 JSON，看不到图。图表围栏必须单独成 viz 段。
          parts.push({ t: "viz", v: m[2].replace(/\s+$/, "") });
        } else {
          parts.push({ t: "code", lang: m[1] || "", v: m[2].replace(/\n$/, "") });
        }
        last = m.index + m[0].length;
      }
      if (last < text.length) parts.push({ t: "text", v: text.slice(last) });
      if (!parts.some((p) => p.t === "code" || p.t === "viz")) { bubble.textContent = text; return; }
      bubble.textContent = "";
      parts.forEach((p) => {
        if (p.t === "text") {
          if (!p.v.trim()) return;
          const d = document.createElement("div");
          d.className = "md-text";
          d.innerHTML = mdToHtml(p.v);      // ← 结构化，而不是原样贴
          bubble.appendChild(d);
        } else if (p.t === "raw") {
          const d = document.createElement("div");
          d.className = "md-text muted";
          d.textContent = "（这里原本是一次内部工具调用，已折叠）";
          bubble.appendChild(d);
        } else if (p.t === "viz") {
          // ★ 2026-11-20 用户要求：「卡片里能嵌套一个气泡框直接把图表展现出来」
          const d = document.createElement("div");
          d.className = "viz-bubble";
          try { d.innerHTML = _vizHtml(p.v); }
          catch (e) { d.textContent = "图表渲染失败：" + p.v.slice(0, 200); }
          bubble.appendChild(d);
        } else {
          appendCodeCard(bubble, makeCodeCard(
            { code: p.v, lang: p.lang, userText: userText || "" },
            "📄 代码（可编辑后直接运行）"));
        }
      });
    };
    // ★ 2026-11-20：上面这个 renderAnswerWithCode 是 doSend 的**局部**函数，而 renderFinal
    //   定义在 IIFE 顶层，作用域上根本看不见它（实测块链 [2] vs [2, 7098]）。
    //   以前带 ``` 的回复因此抛 ReferenceError 被打回纯文本。这里显式暴露给顶层用。
    //   历史回放发生在 doSend 之前，取不到就走 mdToHtml 兜底，同样能渲染表格/图表。
    try { window.__renderAnswerWithCode = renderAnswerWithCode; } catch (e) { /* 忽略 */ }

    // 危险操作确认：模型要删文件/起进程/联网时，**先问一句**而不是直接拒绝
    const showConfirm = (ui) => {
      if (document.querySelector(".confirm-layer")) return;   // 同一时刻只弹一个
      const layer = document.createElement("div");
      layer.className = "confirm-layer";
      layer.innerHTML =
        '<div class="confirm-box">' +
        '<div class="confirm-title">⚠️ 这次操作需要你确认</div>' +
        `<div class="confirm-reason">${escapeHtml(ui.reason || "模型请求执行一段有风险的代码")}</div>` +
        '<pre class="confirm-code"><code></code></pre>' +
        '<div class="confirm-tip">批准后会在本机真实执行（临时目录、有运行时限）。不确定就别点允许。</div>' +
        // 2026-12-31：总开关位置（弹窗里那个勾只对本轮有效）
        '<div class="confirm-tip">想以后都不弹：⚙ 设置 → 💬 对话能力 → 关掉「脚本申请」。</div>' +
        // 「本次任务不再询问」：只对这一轮对话生效（后端每轮清零），不是永久授权
        '<label class="confirm-remember"><input type="checkbox" id="cfRemember">' +
        '<span>本次任务不再询问（本轮剩余操作自动确认）</span></label>' +
        '<div class="confirm-btns"><button class="btn ghost" data-act="deny">拒绝</button>' +
        '<button class="btn primary" data-act="allow">允许执行</button></div></div>';
      layer.querySelector("code").textContent = ui.code || "";
      document.body.appendChild(layer);
      const answer = async (allow) => {
        const remember = !!(layer.querySelector("#cfRemember") || {}).checked;
        layer.querySelectorAll("button").forEach((b) => { b.disabled = true; });
        try {
          const r = await api("/api/tool/confirm", {
            method: "POST",
            body: JSON.stringify({ id: ui.id, allow, remember }) });
          showToast(
            allow
              ? (remember ? "已允许，本轮后续操作不再询问" : "已允许执行")
              : "已拒绝",
            allow ? "ok" : "");
        } catch (e) {
          showToast("回复失败：" + String(e.message || e), "warn");
        } finally {
          layer.remove();
        }
      };
      layer.querySelector('[data-act="deny"]').onclick = () => answer(false);
      layer.querySelector('[data-act="allow"]').onclick = () => answer(true);
    };

    // 输入框弹层在文件顶部（最外层作用域）—— 文库面板要用它，
    // 而那段代码在独立的 IIFE 里，放到这里它访问不到（踩过）。

    // 问答框：材料不足时模型可以在这里问细节。用户填完它接着做，
    // 不用把需求重新描述一遍 —— 这是"写得像你要的"和"瞎猜一篇"的区别。
    const showAskDialog = (ui) => {
      // ★ 2026-12-25（用户要求）：询问卡片主界面 / 沙箱都能看 —— 先在沙箱画布记一步
      try { if (window.Sandbox && window.Sandbox.ui) window.Sandbox.ui({ type: "ask", questions: ui.questions || [] }); } catch (e) { /* 忽略 */ }
      // 同一时刻只弹一张：后面的排队，前一张答完自动接着弹（否则并发提问会被直接丢掉）
      if (document.querySelector(".ask-layer")) {
        window.__askQueue = (window.__askQueue || []).concat([ui]);
        return;
      }
      const qs = ui.questions || [];
      if (!qs.length) return;
      // title / hint 可以由后端指定 —— 比如"请填高德 key"那种场景，
      // 用默认那句"想先跟你确认几个细节"就对不上了。
      const title = ui.title || "💬 想先跟你确认几个细节";
      const hint = ui.hint || "补充下面的信息，写出来才贴你的要求。不想答的直接留空跳过。";
      const layer = document.createElement("div");
      layer.className = "confirm-layer ask-layer" + (ui.freeInput ? " ask-free-mode" : "");
      layer.innerHTML =
        '<div class="confirm-box">' +
        `<div class="confirm-title">${escapeHtml(title)}</div>` +
        `<div class="confirm-reason">${escapeHtml(hint).replace(/\n/g, "<br>")}</div>` +
        '<div class="ask-list"></div>' +
        '<div class="confirm-btns">' +
        `<button class="btn ghost" data-act="skip">${ui.freeInput ? "不填，跳过" : "跳过，按你的理解写"}</button>` +
        `<button class="btn primary" data-act="send">${ui.freeInput ? "保存并连接" : "提交，继续"}</button></div></div>`;
      const list = layer.querySelector(".ask-list");
      const items = [];
      qs.forEach((q, i) => {
        const box = document.createElement("div");
        box.className = "ask-item";
        const type = q.multi ? "checkbox" : "radio";
        const opts = (q.options || []).map((o) =>
          `<label class="ask-opt"><input type="${type}" name="ask${i}" value="${escapeHtml(o)}">` +
          `<span>${escapeHtml(o)}</span></label>`).join("");
        box.innerHTML = `<div class="ask-q">${ui.freeInput ? "" : (i + 1) + ". "}${escapeHtml(q.question)}</div>` +
          (opts ? `<div class="ask-opts">${opts}</div>` : "") +
          `<input class="ask-free" type="text" placeholder="${opts ? "也可以自己写…" : "在这里回答"}" />`;
        list.appendChild(box);
        items.push(box);
      });
      document.body.appendChild(layer);

      const finish = async (skip) => {
        layer.querySelectorAll("button").forEach((b) => { b.disabled = true; });
        const answers = [];
        items.forEach((box, i) => {
          const checked = [...box.querySelectorAll("input[type=radio]:checked, input[type=checkbox]:checked")]
            .map((el) => el.value);
          const free = (box.querySelector(".ask-free").value || "").trim();
          const merged = [checked.join("、"), free].filter(Boolean).join("；");
          answers.push({ question: qs[i].question, answer: skip ? "" : merged });
        });
        try {
          await api("/api/tool/answer", {
            method: "POST", body: JSON.stringify({ id: ui.id, answers }) });
          showToast(skip ? "已跳过，让它自己决定" : "已提交，它继续写", skip ? "" : "ok");
        } catch (e) {
          showToast("提交失败：" + String(e.message || e), "warn");
        } finally {
          layer.remove();
          // 排队的下一张询问卡片接着弹
          try {
            const nx = (window.__askQueue || []).shift();
            if (nx) showAskDialog(nx);
          } catch (e) { /* 忽略 */ }
        }
      };
      layer.querySelector('[data-act="skip"]').onclick = () => finish(true);
      layer.querySelector('[data-act="send"]').onclick = () => finish(false);
      layer.querySelector(".ask-free") && layer.querySelector(".ask-free").focus();
    };
    const addMedia = (ui) => {
      const isWeb = ui.origin === "web";
      const card = document.createElement("div");
      card.className = "media-card";
      const mime = ui.mime || "image/png";
      const b64 = ui.b64 || "";
      // 明确区分「网上搜到的」「AI 生成的」「AI 微改的」，避免混淆
      const badge = isWeb ? "🌐 网上搜到的"
        : (ui.origin === "gen" ? "🎨 AI 生成"
        : (ui.origin === "edit" ? "🎨 AI 微改" : "🖼️ 图片"));
      const caption = (ui.prompt || "").slice(0, 60);
      card.innerHTML = `
        <div class="media-cap"><span class="badge ${isWeb ? "web" : "gen"}">${badge}</span>${
          caption ? " " + caption : ""}</div>
        <img src="data:${mime};base64,${b64}">
        <div class="media-meta">${
          ui.source ? `<a href="${ui.source}" target="_blank" rel="noopener">来源页</a> · ` : ""}${
          ui.device ? "🖥 " + ui.device + " " : ""}${ui.cost_s ? "⏱ " + ui.cost_s + "s" : ""}${
          ui.size ? " · " + ui.size : ""}</div>
        <div class="media-actions">${
          (ui.saved && ui.saved.id)
            ? `<span class="badge gen" title="${(ui.saved.path || "").replace(/"/g, "&quot;")}">✅ 已存图库</span>`
            : `<button class="btn sm ghost lib-save">⭐ 保存到图库</button>`}
          <button class="btn sm ghost mask-pick" title="在这张图上涂一下，之后只改涂过的地方（比整图微改准得多）">✂️ 涂抹选区</button></div>`;
      card.querySelector("img").onclick = (e) => {
        e.stopPropagation();
        showLightbox(mime, b64, badge + (caption ? "：" + caption : ""));
      };
      if (ui.saved && ui.saved.id && typeof loadLibrary === "function") {
        setTimeout(loadLibrary, 30);
      }
      const pick = card.querySelector(".mask-pick");
      if (pick) pick.onclick = (e) => {
        e.stopPropagation();
        openMaskEditor("data:" + mime + ";base64," + b64);
      };
      const btn = card.querySelector(".lib-save");
      if (btn) btn.onclick = async (e) => {
        e.stopPropagation();
        btn.disabled = true;
        btn.textContent = "保存中…";
        try {
          const r = await api("/api/library/images", {
            method: "POST",
            body: JSON.stringify({
              b64, name: caption.slice(0, 30),
              source: ui.source || ui.url || "",
              origin: ui.origin || "web",
            }),
          });
          if (r && r.ok) {
            btn.textContent = "✅ 已保存";
            loadLibrary();
            showToast("已保存到图片库", "ok");
          } else {
            btn.textContent = "⭐ 保存到图库";
            btn.disabled = false;
            showToast("保存失败：" + ((r && r.error) || "未知错误"), "warn");
          }
        } catch (err) {
          btn.textContent = "⭐ 保存到图库";
          btn.disabled = false;
          showToast("保存失败：" + err.message, "warn");
        }
      };
      mediaWrap.appendChild(card);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    };
    const finishThinking = () => {
      stopThinking();                            // 结束播放，一次性补齐剩余思考
      undockThink();                             // 思考结束 → 思考框回归原位
      // 手机端：思考是从头展开显示的；收尾时如果太长就折起来，只留字数
      if (_autoThink && thinking.length > 500 && thinkBody.classList.contains("open")) {
        thinkBody.classList.remove("open");
        thinkArrow.textContent = "▸";
      }
      // ⚠️ 2026-11-08：原来无论什么模型都显示「未输出思考」，
      //   用户看到会以为坏了。其实**本地 qwen3-vl 不是推理模型，压根没有思考链**，
      //   只有 DeepSeek V4.1（已默认开思考）/ 推理模型才会有。
      const _isDSNow = String(_prov || "").indexOf("deepseek") === 0;
      thinkStatus.textContent = thinking
        ? "🧠 思考过程（" + thinking.length + " 字）"
        : (_isDSNow ? "🧠 本次没有思考内容" : "🧠 本地模型不输出思考链");
      if (thinking) thinkBody.textContent = thinking;
      else thinkBody.textContent = _isDSNow
        ? "（这次模型没有输出思考内容 —— 可能问题太简单，或该模型未开思考）"
        : "（本地 " + (_prov || "模型") + " 不是推理模型，没有思考过程。"
          + "想看思考过程请在顶栏把聊天模型切到 DeepSeek V4.1）";
      thinkBody.classList.remove("open");   // 完成后保持折叠（带动画）
      thinkArrow.textContent = "▸";
    };

    streaming = true;
    typingHintShown = false;
    aborted = false;
    // 长时间收不到任何数据（不是用户点终止）时自动断开的标记
    let _hardStall = false;
    $("#sendBtn").disabled = true;
    setStopVisible(true);
    abortCtl = new AbortController();
    // ⏳ 卡顿看门狗：**没有任何数据进来时，界面不能一声不吭**。
    //
    // 为什么需要（2026-09-22 用户拿着截图问"思考才憋出两个字然后卡着不动，正常吗"）：
    //   第 0.5 秒到第一个 token 之间是**纯等待**（Ollama 要先预填充整份提示词，
    //   启动后第一条约 2 万 token，实测 10~16 秒；并发时还可能被前一条占住几十秒）。
    //   这段时间界面只有一个不动的「🧠 思考中…」，用户完全无法分辨
    //   "在算" 还是 "死了"。这里每收到一块就重置计时，超过 4 秒就报出已等待时长。
    // ⚠️ 有数据进来后自然恢复成「思考中…（N 字）」——因为 updateThinkStatus 会覆盖它。
    let _stallT0 = 0;
    let _stallTimer = null;
    // 后端在"模型还没加载"时会先发一条 status（30B 冷启动实测约 20 秒）。
    // 存下来，让下面的等待提示带上**具体原因**，而不是只说"在准备"。
    let _backendStatus = "";
    const _clearStall = () => {
      if (_stallTimer) { clearInterval(_stallTimer); _stallTimer = null; }
    };
    const _armStall = () => {
      _clearStall();
      _stallT0 = Date.now();
      _stallTimer = setInterval(() => {
        const sec = Math.round((Date.now() - _stallT0) / 1000);
        // 3 分钟一个字节都没进来 → 连接已经卡死，别再让用户对着转圈等
        if (sec >= 1800 && !_hardStall) {   // 原来 240 秒就断言卡死；用户要求去掉限制
          _hardStall = true;
          _clearStall();
          try { abortCtl && abortCtl.abort(); } catch (e) { /* 忽略 */ }
          return;
        }
        if (sec >= 4) {
          thinkStatus.textContent = _backendStatus
            ? (_backendStatus + "　已等待 " + sec + " 秒")
            : ("⏳ 模型正在准备…已等待 " + sec
               + " 秒（大提示词要先读一遍；若前面还有任务在跑，会等它让出来）");
        }
      }, 1000);
    };
    _armStall();
    try {
      // ── 模型路由（2026-11-08 新增）─────────────────────────────
      // 本地模型走 /api/chat（带工具/记忆/RAG），DeepSeek 走 /api/chat/deepseek
      // （同样带工具：41 个全量 schema，见 _ds_tools）。Key 放请求头，不进 body、不进 URL。
      const _msEl = document.querySelector("#modelSelect");
      _prov = _msEl ? _msEl.value : "auto";   // ← 只赋值；声明已提到 doSend 顶部（见上）
      // 「本地·自动」= 跟随配置；如果配置的默认模型是云端模型，就别往本地通道发
      /* 🔒LOCK:default-model-ready —— 自迭代禁止修改本区块（与上面同属一处逻辑） */
      // 先等"配置里的默认模型"就绪（最多 1.5 秒），否则「本地·自动」会被误判成
      // 纯本地通道 → 后端拒绝 → 前端把错误吞掉 → 看起来像"一直没反应"。
      if (window.__defaultModel === undefined && window.__defaultModelPromise) {
        try {
          await Promise.race([
            window.__defaultModelPromise,
            new Promise((r) => setTimeout(r, 1500)),
          ]);
        } catch (e) { /* 拿不到就按"未知"处理 */ }
      }
      if (_prov === "auto" && /^deepseek/i.test(String(window.__defaultModel || ""))) {
        _prov = String(window.__defaultModel);
      }
      /* 🔒END:default-model-ready */
      const _isDS = _prov.indexOf("deepseek") === 0;
      const _dsKey = _isDS ? (localStorage.getItem("ds_api_key") || "") : "";
      if (_isDS && !_dsKey && !window.__dsEnv) {
        showToast("请先点右上角 🔑 DeepSeek 填入 API Key", "warn");
        streaming = false;
        return;
      }
      const _chatUrl = _isDS ? "/api/chat/deepseek" : "/api/chat";
      const _hdrs = { "Content-Type": "application/json" };
      // 两个 Key 都带上（都在请求头，不进 body/URL/日志）：
      //   · DeepSeek Key —— 云端对话要用；**本地模式也要**，因为代码生成走 V4.1
      //   · 图片 Key   —— 文生图/微改要用（两条通道都可能调 generate_image）
      if (_dsKey) _hdrs["X-DeepSeek-Key"] = _dsKey;
      const _imgKey = localStorage.getItem("img_api_key") || "";
      if (_imgKey) _hdrs["X-Image-Key"] = _imgKey;
      const _imgModel = localStorage.getItem("img_api_model") || "";
      if (_imgModel) _hdrs["X-Image-Model"] = _imgModel;

      const _payload = {
        messages: history, images_b64: mediaB64,
        // ★ 涂抹选区（若有）：后端据此走"局部重绘"，只改涂过的地方
        mask_b64: selMask ? [selMask] : null,
        docs: (docPayload && docPayload.length) ? docPayload : null,
        // 在开发台里说话 = 就是在写代码 → 后端**直接接入编程模型**，
        // 不再靠关键词猜意图（用户："自动接入编程的模型"）
        studio: !!(window.Studio && window.Studio.opened),
        stream: true, session_id: sessionId,
      };
      if (_isDS) {
        // ⚠️ 2026-11-09 修：这里原来把 images_b64 置空了，理由是"DeepSeek 不吃图片"——
        //    **这是错的**：V4.1 Flash 是多模态（input_modalities 含 image），
        //    实测能读截图。置空导致"粘贴了图，模型却说看不到"。
        //    现在图片照常发（后端会按 image_url 拼进最后一条 user 消息）；
        //    选区蒙版和文档仍然只在本地通道用，云端不支持就保持 null。
        _payload.model = _prov;
        _payload.mask_b64 = null;
        // ⚠️⚠️ 2026-11-24 修：原来这里是 `_payload.docs = null;`，理由写的是
        //   「云端不支持就保持 null」—— **这是错的**：文档是**纯文本**，
        //   云端通道完全能读（后端已把正文拼进系统提示）。
        //   置 null 的直接后果：用户拖进一份 PDF，界面上挂着附件卡片，
        //   模型却回答「没有看到任何附件」（用户实测报过，截图可证）。
        //   蒙版仍然不发（黑白图对模型没意义，只给 edit_image 用）。
        _payload.studio = false;
      } else if (_prov && _prov !== "auto") {
        // 本地模式指定了具体模型（下拉里选了 30B 或 8B）
        _payload.model = _prov;
      }

      // 微信内置浏览器（X5）会整段缓冲 fetch 流 → 直接走 XHR 增量读取
      const _isWeChat = /MicroMessenger/i.test(navigator.userAgent || "");
      let _bodyStr = JSON.stringify(_payload);
      let reader;
      if (_isWeChat) {
        let _xhrAbort = null;
        const _origAbort = abortCtl.abort.bind(abortCtl);
        abortCtl.abort = () => { try { _xhrAbort && _xhrAbort(); } catch (e) {} _origAbort(); };
        reader = makeXhrReader(_chatUrl, _hdrs, _bodyStr, (fn) => { _xhrAbort = fn; });
      } else {
      const resp = await fetch(_chatUrl, { method: "POST", headers: _hdrs,
        signal: abortCtl.signal,
        body: _bodyStr });
      if (!resp.ok) {
        const e = await resp.json();
        throw new Error(e.detail || resp.statusText);
      }
      // ⚠️ 2026-11-09：手机（尤其微信内置浏览器 / 老 Safari）没有
      //   ReadableStream，`resp.body` 可能是 null —— 直接 .getReader() 会抛错，
      //   表现就是"没有流式、甚至不出字"。这里做一个等价 shim：
      //   拿不到 reader 时，把整段 NDJSON 一次性读出来当"一个分片"喂给同一个循环，
      //   虽然不流式，但内容一定会出来。
      if (resp.body && typeof resp.body.getReader === "function") {
        reader = resp.body.getReader();
      } else {
        let sent = false;
        showToast("当前浏览器不支持流式输出，已改为整段显示（换 Chrome/Safari 可恢复流式）", "warn");
        reader = {
          read: async () => {
            if (sent) return { done: true, value: undefined };
            sent = true;
            const txt = await resp.text();
            return { done: false, value: new TextEncoder().encode(txt) };
          },
          cancel: async () => {},
        };
      }
      }   // ← 非微信分支结束
      const decoder = new TextDecoder();
      // 2026-11-09：**最后几个字被吞掉**的根因。
      //   NDJSON 最后一行可能没有结尾换行（或被切在半个字上），
      //   原代码 `if (done) break;` 直接退出循环，buf 里剩的那一截永远没人解析，
      //   表现就是"回答停在一半、光标还在闪"。
      //   修法：reader 结束时先 flush 解码器，再补一个换行，让残留走同一套解析。
      const _rawRead = reader.read.bind(reader);
      let _tailSent = false;
      reader.read = async () => {
        const r = await _rawRead();
        if (r.done && !_tailSent) {
          _tailSent = true;
          const rest = decoder.decode();
          return { done: false, value: new TextEncoder().encode((rest || "") + "\n") };
        }
        return r;
      };
      let buf = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        _armStall();                 // 收到数据 → 重新计时（不再是"卡住"状态）
        window.__lastStreamAt = Date.now();
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n"); buf = lines.pop();
        for (const line of lines) {
          if (!line.trim()) continue;
          let obj;
          try { obj = JSON.parse(line); } catch { continue; }
          // ★ 服务端在结束事件里带完整正文（2026-11-09）
          //   接收环节只要漏了一片（切在半个 JSON、XHR 缓冲吞尾…），界面上就会少字。
          //   这里直接以服务端原文为准做一次回填，彻底不依赖"猜哪里丢的"。
          if (obj.ping) { _armStall(); continue; }     // 服务端心跳：只是在跑长工具，别当成卡死
          /* 🔒LOCK:stream-error-order —— 自迭代禁止修改本区块
             【为什么锁】后端有 3 处返回**同一条事件里同时带 error 和 __end**
             （本地通道收到云端模型名的提示、Ollama 报错、超窗兜底）。
             只要 `__end` 排在 `error` 前面且带 `continue`，这些错误就会被整条吞掉，
             界面上一个字都不显示 —— 用户只能看到空白，以为是"卡了/慢了"。
             ⚠️ 正确顺序必须是：ping → error → __end。改动请先问用户。 */
          if (obj.error) {
            // `explained` = 后端已把原因翻成人话、也给了下一步怎么办。
            // 这类错误**不要**再补"（可能内存/模型未就绪，请查看状态）"——
            // 实测用户看到那句会去查显存，而真因（工具调用 JSON 写坏）跟硬件无关。
            // 少数错误事件可能还带完整正文（部分成功后失败），先回填再抛，别丢内容。
            if (typeof obj.answer === "string" && obj.answer) {
              answer = obj.answer;
              try { paintAnswer(true); } catch (e) { /* 重绘失败不影响报错 */ }
            }
            const _e = new Error(obj.error);
            if (obj.explained) _e.explained = true;
            throw _e;
          }
          if (obj.__end) {
            try { console.warn("[stream] __end local=", String(answer||"").length,
                               "server=", (obj.answer||"").length,
                               "尾=", JSON.stringify(String(obj.answer||"").slice(-26))); } catch (e) {}
            // 无条件以服务端为准：本地累计可能少（丢分片）或多（重复），都没意义
            if (typeof obj.answer === "string" && obj.answer) {
              try {
                if (obj.answer !== answer) {
                  console.warn("[stream] 以服务端正文为准：", answer.length, "→", obj.answer.length);
                }
              } catch (e) {}
              answer = obj.answer;
              try { paintAnswer(true); } catch (e) { /* 重绘失败不影响 */ }
            }
            continue;
          }
          /* 🔒END:stream-error-order */
          if (obj.message) {
            if (obj.message.content_reset) {
              // 后端「退回一轮」时要求撤回上一轮已经流出去的正文（深度询问没问问题 /
              // 要图却没画这两处会退回重来）。不清的话模型第二轮再答一遍，
              // 气泡里就是同一段话重复两遍（2026-11-24 实测复现）。
              // 收尾的 __end 仍以服务端正文为准，这里只保证中间过程不闪重复。
              answer = "";
              try { paintAnswer(true); } catch (e) { /* 重绘失败不影响 */ }
            }
            if (obj.message.thinking_reset) {
              // 后端因"思考吃满了输出空间"而加长上限重试：上一轮的思考已经作废。
              // 必须把面板和缓冲都清空 —— 否则新一轮的思考会直接接在旧的后面，
              // 界面上看起来就是"同一个思路说了两遍"（2026-09-19 用户反馈）。
              // ★ 2026-11-15：thinkPending 已并入 player，这里改成重置 player 的基准文本。
              thinking = "";
              _thinkPlayer.set("");
              thinkBody.textContent = "";
              updateThinkStatus();
            }
            if (obj.message.thinking) {
              pushThinking(obj.message.thinking);  // 进入平滑播放器，逐字实时渲染
              try { if (window.Sandbox) window.Sandbox.event({ kind: "think", text: obj.message.thinking }); } catch (e) {}
            }
            if (obj.message.content) {
              try { if (window.Sandbox) window.Sandbox.event({ kind: "answer", text: obj.message.content }); } catch (e) {}
              answer += obj.message.content;
              // 逐字流式时也过一遍闸：后端会先把"可能是工具调用壳子"的尾巴扣住，
              // 万一有变体漏过来，这里显示时也不会闪出一坨裸 JSON（`answer` 存的仍是原文）。
              paintAnswer(false);
            }
          }
          // ★ 2026-11-21 回复内嵌实时卡片：后端在工具结果里附带 cards 元数据
          //   （地图坐标 / 图片路径 / 文档名），这里先攒着，收尾时内嵌到气泡里。
          //   ⚠️ 必须在收尾渲染之前收集 —— done 事件里也带一份（历史回放要靠它）。
          if (obj.cards && obj.cards.length) {
            try { if (window.Sandbox) window.Sandbox.cards(obj.cards); } catch (e) {}
            try {
              liveCards = (window.LiveCard && typeof window.LiveCard.mergeLiveCards === "function")
                ? window.LiveCard.mergeLiveCards(liveCards, obj.cards)
                : liveCards.concat(obj.cards);
            } catch (e) { liveCards = liveCards.concat(obj.cards); }
            // ★ 2026-11-21 常驻工作台（frontend/artifacts.js）：工具一产出东西
            //   （t2i / 微改的图、pptx_maker、video、数字人视频）就堆到桌面上，
            //   关掉页面再回来还在 —— 不用往回翻聊天记录找文件。
            //   地图 / 天气这类"查了一下"的卡片由 addCards 自己筛掉，不进工作台。
            if (window.__Artifacts && typeof window.__Artifacts.addCards === "function") {
              try { window.__Artifacts.addCards(obj.cards); }
              catch (e) { /* 工作台坏了不能影响主回复 */ }
            }
          }
          if (obj.tool_start) addToolChip(obj.tool_start.name, obj.tool_start);
          if (obj.tool_end) finishMcpLives(obj.tool_end);
          if (obj.tool_start) {
            try { if (window.Sandbox) window.Sandbox.event({ kind: "tool", label: obj.tool_start.name || "工具", text: "" }); } catch (e) {}
          }
          // 一轮里同时发起多个工具时给个提示 —— 让用户知道这是并行执行、在省时间
          if (obj.tool_parallel) {
            addToolChip(`⚡ 并行执行 ${obj.tool_parallel} 个工具`);
            try { if (window.Sandbox) window.Sandbox.event({ kind: "tool", label: "并行 " + obj.tool_parallel + " 个工具", text: "" }); } catch (e) {}
          }
          if (obj.ui) {
            if (obj.ui.type === "sources") sourcesData = obj.ui;   // 稍后在回答下方渲染
            else if (obj.ui.type === "confirm") showConfirm(obj.ui);
            else if (obj.ui.type === "ask") showAskDialog(obj.ui);
            else if (obj.ui.type === "restart_ready") { if (window.__onRestartReady) window.__onRestartReady(obj.ui); }
            else if (obj.ui.type === "library") {
              // 模型动了生成文库 → 面板跟着刷新，让用户马上看到结果
              if (typeof loadDoclib === "function") loadDoclib(obj.ui.rel);
            }
            else if (obj.ui.type === "map") {
              // 地图卡片：同一轮里的多次地图查询合并成一张（见 pushMapCard）
              pushMapCard(obj.ui);
            }
            else if (obj.ui.type === "selfdev") {
              // 模型改了应用源码：给一张**可折叠**的改动卡片（默认收起，不撑页面）
              makeSelfdevCard(obj.ui);   // 收进本轮改动列表（不再一张张往下堆）
              messagesEl.scrollTop = messagesEl.scrollHeight;
            }
            else if (obj.ui.type === "code") {
              appendCodeCard(answerWrap, makeCodeCard(obj.ui));
              messagesEl.scrollTop = messagesEl.scrollHeight;
            }
            else if (obj.ui.type === "typing") {
              // AI 正在把代码**逐字**写进项目文件（后端是边生成边落盘的）。
              // 编辑器（内置 VS Code）自己盯着磁盘，会看到内容一点点长出来；
              // 这里只负责把状态说清楚，免得用户以为"它又在憋大招"。
              if (window.Studio && window.Studio.notify) window.Studio.notify(obj.ui);
              if (!window.Studio || !window.Studio.opened) {
                if (!typingHintShown) {
                  typingHintShown = true;
                  showToast("AI 正在写代码到项目文件（可在开发台看到它逐字敲）", "ok");
                }
              }
            }
            else if (obj.ui.type === "workspace") {
              // 模型改了工作区文件：
              // · 开发台开着 → notify 直接把那个文件切到编辑器里，用户不用复制
              // · 开发台没开 → **不强行弹出来打断阅读**，给一张卡片，点一下才打开
              if (window.Studio && window.Studio.notify) window.Studio.notify(obj.ui);
              if (obj.ui.act === "write" && window.Studio && !window.Studio.opened) {
                answerWrap.appendChild(makeWsCard(obj.ui));
                messagesEl.scrollTop = messagesEl.scrollHeight;
              }
            } else if (obj.ui.type === "subagent") {
              // 并行子智能体：由沙箱画布渲染成小卡片，这里不重复出图片卡
            } else addMedia(obj.ui);
            try { if (window.Sandbox) window.Sandbox.ui(obj.ui); } catch (e) {}
          }
          if (obj.note) { notes.push(obj.note); showToast(obj.note, "warn"); }
          // ⏳ 后端在模型**还没加载**时先发一条状态（30B 冷启动实测约 20 秒）。
          //    这段时间 Ollama 一个字都不吐，不提示的话界面上就是"完全没反应"。
          //    只改状态栏文案，不动回答气泡 —— 真正的思考/正文到了会覆盖它。
          if (obj.status) { _backendStatus = obj.status; thinkStatus.textContent = obj.status; }
          // ★ 2026-11-09：用户反复报「回答差最后那几个字」。
          //   后端在结束块里带了**整段完整正文**（done.text），但以前这里只 break、
          //   完全没用它 —— 增量流只要少发一个分片（扣住的尾巴没补发、最后一片被截断、
          //   网络收尾丢包），界面上就永远缺那一小段，没有任何补救机会。
          //   这里以 done.text 为准做一次兜底：比增量累积的长，就用它重绘。
          if (obj.done) {
            const _full = (typeof obj.text === "string") ? obj.text : "";
            if (_full && _full.length > answer.length) {
              answer = _full;
              paintAnswer(true);
            }
            // 后端 finalize 把超长回复切成了多段 → 收下 parts，收尾按段渲染
            if (Array.isArray(obj.parts) && obj.parts.length > 1) {
              answerParts = obj.parts.filter((p) => typeof p === "string" && p.trim());
              if (answerParts.length < 2) answerParts = null;
            }
            const _fullThink = (typeof obj.thinking === "string") ? obj.thinking : "";
            if (_fullThink && _fullThink.length > thinking.length) {
              thinking = _fullThink;
              updateThinkStatus();
              if (thinkBody.classList.contains("open")) thinkBody.textContent = thinking;
            }
          }
          if (obj.done || obj.__end) { finishMcpLives(null); break; }
          _lastEventAt = Date.now();
        }
        messagesEl.scrollTop = messagesEl.scrollHeight;
      }
      finishThinking();
      // 回答里带代码块的话渲染成可编辑卡片；否则维持原来的纯文本（不改变原有观感）
      // ⚠️ 收尾：最后一片 NDJSON 可能没有换行结尾（服务端异常断开时常见），
      //    它会被留在 buf 里、**静默丢掉** —— 用户看到的就是"最后一个字没了"。
      //    这里补处理一次（只取正文增量，够用且不会出错）。
      try {
        const _rest = (buf || "").trim();
        if (_rest) {
          const _o = JSON.parse(_rest);
          if (_o && _o.message && _o.message.content) answer += _o.message.content;
          // 残片如果正好是结束块（服务端把最后一行写了一半），同样拿它带的完整正文兜底
          if (_o && _o.done && typeof _o.text === "string" && _o.text.length > answer.length) {
            answer = _o.text;
          }
        }
        buf = "";
      } catch (e) { /* 残片解析不了就算了，别影响收尾 */ }
      // ⚠️ 2026-11-09 修「回答差最后几个字」：上面整段 JSON.parse 一旦失败就全丢，
      //   而流被切断时残留的往往正是最后那个 done 块的一半 —— 它的 "text"
      //   （整段完整正文）在切断点之前、通常是完整的，只是后面的 "thinking"
      //   没传完 → 整体 parse 失败 → 界面上就少了尾巴。这里做字段级抢救。
      try {
        const _rest2 = (buf || "").trim();
        if (_rest2) {
          for (const _seg of _rest2.split("\n").map((x) => x.trim()).filter(Boolean)) {
            let _o2 = null;
            try { _o2 = JSON.parse(_seg); } catch (e1) { _o2 = null; }
            if (_o2) {
              if (_o2.message && _o2.message.content) answer += _o2.message.content;
              if (_o2.done && typeof _o2.text === "string" && _o2.text.length > answer.length) {
                answer = _o2.text;
              }
              continue;
            }
            // —— 半截行：按字段抢救 ——
            const _mt = _seg.match(/"text"\s*:\s*"((?:[^"\\]|\\.)*)"/);
            if (_mt) {
              try {
                const _f = JSON.parse('"' + _mt[1] + '"');
                if (_f.length > answer.length) answer = _f;
              } catch (e2) { /* 转义序列被切断，救不回 */ }
            }
            const _mc = _seg.match(/"content"\s*:\s*"((?:[^"\\]|\\.)*)"/);
            if (_mc) {
              try { answer += JSON.parse('"' + _mc[1] + '"'); } catch (e3) { answer += _mc[1]; }
            }
            // 2026-11-09 再兜一层：**字符串被切断**（JSON 停在半个字中间、没有收尾引号）。
            // 上面两个正则都要求有结尾引号，这种残片会整体匹配失败 → 最后 1~2 个字就没了。
            // 这里退化成"能读多少读多少"，半个转义序列（末尾是 \）先丢掉再解码。
            if (!_mt && !_mc) {
              const _mt2 = _seg.match(/"text"\s*:\s*"([\s\S]*)$/);
              const _mc2 = _seg.match(/"content"\s*:\s*"([\s\S]*)$/);
              const _m2 = _mt2 || _mc2;
              if (_m2) {
                let _raw = _m2[1];
                if (/\\$/.test(_raw)) _raw = _raw.slice(0, -1);
                let _dec = "";
                try { _dec = JSON.parse('"' + _raw + '"'); }
                catch (e4) {
                  _dec = _raw.replace(/\\n/g, "\n").replace(/\\"/g, '"').replace(/\\\\/g, "\\");
                }
                if (_dec) {
                  if (_mt2) { if (_dec.length > answer.length) answer = _dec; }
                  else { answer += _dec; }
                  try { console.warn("[stream] 尾部残片已抢救", _dec.length, "字"); } catch (e5) {}
                }
              }
            }
          }
        }
        buf = "";
      } catch (e) { /* 收尾抢救失败也不影响主流程 */ }
      // ★ 2026-11-09 最终防线：先渲染，再**逐字核对尾部**。
      //   长度比对不可靠（markdown 符号会少几十个字），但"结尾有没有出现在屏幕上"骗不了人。
      // 纯文本模式（A/B 用）：地址栏带 ?plain=1 即生效，之后一直记住。
      //   若开了它就不再断字，说明问题在 markdown 渲染；若还断，问题在数据/传输。
      try {
        if (/[?&]plain=1/.test(location.search)) localStorage.setItem("render_style", "plain");
        if (/[?&]plain=0/.test(location.search)) localStorage.setItem("render_style", "md");
      } catch (e) { /* 忽略 */ }
      // 默认开启纯文本渲染（先保证"一个字都不少"），格式化模式可用 ?plain=0 关掉。
      // 统一走 renderFinal：纯文本 / 格式化 + 尾部核对（见函数定义处）
      renderFinal(answerBubble, answer, promptText);
      // 分段渲染（回复形态闸门）：后端 finalize 给了 parts 就按段渲染 ——
      // 第 1 段永远是结论，第 2 段起是详情/可展开的过程，段间有「第 i/n 段」分隔。
      // 失败就把渲染结果退回 renderFinal 的整段形态，绝不留白。
      try {
        if (answerParts && renderReplyParts(answerBubble, answerParts)) {
          answerBubble.style.whiteSpace = "";
          // 分段渲染会重设 innerHTML → 朗读按钮要重新挂回去
          try {
            if (typeof attachSpeak === "function") attachSpeak(answerBubble, answer);
          } catch (e) { /* 朗读按钮失败不影响正文 */ }
        }
      } catch (e) { /* 分段渲染失败就维持整段渲染结果 */ }
      // 边说边出画面：本轮工具产出的卡片内嵌到气泡顶部（没有卡片就什么都不做）
      try {
        if (liveCards.length) {
          liveCardsOf[answer] = liveCards;
          mountLiveCards(answerBubble, liveCards);
        }
      } catch (e) { /* 卡片失败不影响正文 */ }
      // 答完给张卡：正文都渲染完了，把天气/地图/文档/图片这几类结果做成
      // 可交互小卡挂在**回复末尾**（没有这几类产出就什么都不做）。
      try {
        if (liveCards.length && !answerBubble.querySelector(".rescards")) {
          mountResultCards(answerBubble, liveCards);
        }
      } catch (e) { /* 卡片失败不影响正文 */ }
      try { localStorage.setItem("__last_answer", String(answer || "")); } catch (e) {}
      if (!answer) {
        answerBubble.textContent = notes.length
          ? "⚠️ " + notes[notes.length - 1]
          : "⚠️ 模型这次没有输出内容，请再试一次或换个问法。";
        answerBubble.classList.add("empty-answer");
      }
      // 自动续写：结尾没有终止标点就补一条"从断开处继续"（最多 2 次，按用户消息重置）
      try {
        const _t = String(answer || "").trimEnd();
        const _cut = _t.length > 60 && !/[。！？!?….…”』」）)】\n`~；;：:]$/.test(_t);
        const _n = (window.__autoCont = (window.__autoCont || 0));
        if (_cut && !aborted && _n < 2 && !/上一条回复被截断/.test(promptText || "")) {
          window.__autoCont = _n + 1;
          setTimeout(() => {
            try {
              const inp = document.querySelector("#input");
              inp.value = "（系统）上一条回复被截断了（结尾停在「" + _t.slice(-6) + "」）。请从断开处继续写下去，不要重复前面的内容。";
              inp.dispatchEvent(new Event("input"));
              send();
            } catch (e) { /* 忽略 */ }
          }, 400);
        } else if (!_cut) { window.__autoCont = 0; }
      } catch (e) { /* 忽略 */ }
      if (answer) history.push({ role: "assistant", content: answer });
      // 检索来源：渲染成回答下方的可伸缩列表（默认折叠，点标题展开）
      if (sourcesData && sourcesData.items && sourcesData.items.length) {
        renderSources(answerWrap, sourcesData);
      }
      persistSession();   // 落盘，保证程序重启后能恢复这段对话
      // ★ 最后一道保险（2026-11-10）：从服务端回读这轮的完整正文，
      //   如果比屏幕上显示的长，就用服务端的重绘 —— 服务端是唯一真相。
      (async () => {
        try {
          if (!sessionId) return;
          const d = await api("/api/sessions/" + sessionId);
          const msgs = d.messages || [];
          const last = [...msgs].reverse().find((m) => m && m.role === "assistant");
          const srv = String((last && last.content) || "");
          if (srv.length > String(answer).length) {
            console.warn("[stream] 服务端原文更长，按它重绘：", answer.length, "→", srv.length);
            answer = srv;
            renderFinal(answerBubble, answer, promptText);
            // 重绘会把气泡洗掉 → 卡片要跟着补回来（否则回读一次卡片就没了）
            try {
              if (liveCards.length) mountLiveCards(answerBubble, liveCards);
            } catch (e) { /* 卡片失败不影响正文 */ }
            try {
              if (liveCards.length) mountResultCards(answerBubble, liveCards);
            } catch (e) { /* 卡片失败不影响正文 */ }
            for (let i = history.length - 1; i >= 0; i--) {
              if (history[i] && history[i].role === "assistant") { history[i].content = srv; break; }
            }
            try { persistSession(); } catch (e) { /* 忽略 */ }
          }
        } catch (e) { /* 回读失败不影响已显示内容 */ }
      })();
    } catch (err) {
      // ★ 2026-12-20：用户主动「终止 / 暂停 / 连接卡住」不是模型犯错 —— 绝不能标红、
      //   更不能进教训库（用户问「中断时为什么要标红？」）。只记一条普通状态。
      try {
        if (window.Sandbox) {
          if (aborted && _interjectText) {
            // ★ 2026-12-30 修（用户报：@ 员工发送后步骤显示「已中断」）：
            //   中途调整不是中断 —— 上一轮不作废、在岗员工继续干，只是按新要求接着做。
            window.Sandbox.event({ kind: "status",
              text: "老板中途调整要求 → 本轮不作废，接着按新要求继续（在岗员工继续干）" });
          } else if (aborted || pausedNow || _hardStall) {
            window.Sandbox.event({ kind: "status",
              text: aborted ? "用户主动中断了本轮（不是模型出错，不标红）"
                  : (pausedNow ? "用户暂停了本轮（不是模型出错，不标红）"
                               : "连接卡住，已自动断开（不是模型出错，不标红）") });
          } else {
            window.Sandbox.event({ kind: "error", text: (err && err.message) || String(err) });
          }
        }
      } catch (e) {}
      finishThinking();
      if (_hardStall) {
        // 不是用户点的终止，而是 3 分钟没有任何新内容（连接卡死）——
        // 必须说清「内容已保留」，否则用户会以为是自己误触了终止。
        const _keep = (answer || "").trim();
        answerBubble.textContent = (_keep ? _keep + "\n\n" : "")
          + "（⚠️ 已经 4 分钟没有任何新内容，连接像是卡住了，我已自动断开。"
          + "上面已生成的部分都保留着 —— 回一句「继续」我就接着往下写。）";
        answerBubble.classList.remove("empty-answer");
        if (answer) history.push({ role: "assistant", content: answerBubble.textContent });
        showToast("连接卡住了，已自动断开（内容已保留）");
        try { persistSession(); } catch (e) { /* 落盘失败不影响使用 */ }
      } else if (pausedNow) {
        // ★ 2026-11-23 用户要求：「暂停但是可以继续」。
        //   和「终止」的区别全在这里 —— 不写〔已终止〕作废标记，而是把已生成的部分
        //   当成一条**正常的助手消息**存进历史，再记下断点，点「▶ 继续」时
        //   模型能看到自己写到哪儿、接着往下写，不会重复也不会重来。
        answerBubble.classList.remove("empty-answer");
        const keepP = (answer || "").trim();
        answerBubble.textContent = keepP || "（已暂停：这一轮还没有输出内容）";
        history.push({ role: "assistant",
                       content: keepP || "（用户暂停了这次生成，还没有输出内容）" });
        pendingResume = { answer: keepP, prompt: String(promptText || "") };
        try { setResumeVisible(true); } catch (e) { /* 忽略 */ }
        try { persistSession(); } catch (e) { /* 落盘失败不影响使用 */ }
        if (typeof showToast === "function") {
          showToast(keepP ? "已暂停，点「▶ 继续」接着写" : "已暂停");
        }
      } else if (aborted && _interjectText) {
        // ★ 2026-12-23（用户要求）：用户中途调整了要求 —— **不是作废**。
        //   已完成的成果、上下文记忆全部保留，只让模型按新要求调整后接着做。
        answerBubble.classList.remove("empty-answer");
        const _keepI = String(answer || "").trim();
        const _markI = "〔用户中途调整要求〕上一轮执行中老板发来了新指令：「" + _interjectText
          + "」。已完成的成果和上面的内容都保留（不要推翻重做、不要当作废）；"
          + "请按新要求调整任务，接着把事做完。";
        answerBubble.textContent = _keepI ? _keepI + "\n\n" + _markI : _markI;
        history.push({ role: "assistant", content: answerBubble.textContent });
        try { persistSession(); } catch (e) { /* 落盘失败不影响使用 */ }
      } else if (aborted || (err && err.name === "AbortError")) {
        // 用户点了「■ 终止」：把已经生成出来的部分留着，别报成错误
        answerBubble.classList.remove("empty-answer");
        // ⚠️⚠️ **终止也必须往历史里写一条助手消息**（哪怕一个字都没生成）。
        //
        // 实测（2026-09-22 用户反馈）：点了终止之后，历史里只留下一条"没人回答的用户消息"，
        // 下一轮模型会把它当成**未完成的需求接着做** —— 用户问「红腹锦鸡长什么样」，
        // 图库里却混进一张上一条要的狐狸图。⚠️ 已复现：把这种历史直接发给后端，
        // 模型当场又调了一次 generate_image，而且**完全没回答这一轮真正的问题**。
        //
        // 文案要**对模型说话**（它会被写进提示词），用户看了也不突兀：
        // 明确"这条需求作废、别在新的一轮补做"。显示与落盘用**同一段文本**，
        // 免得刷新后两处不一致。
        const stopMark = "〔已终止〕用户主动中断了这次生成 —— 上面那条需求就此作废，"
                       + "不要在新的一轮里接着做，除非用户再次明确要求。";
        answerBubble.textContent = answer ? answer + "\n\n" + stopMark : stopMark;
        history.push({ role: "assistant",
                       content: (answer ? answer + "\n\n" : "") + stopMark });
        if (answer) {
          // 卡住被强制断开：把已有的正文留着，明确告诉用户"不是答完了"
          answerBubble.textContent = answer.trimEnd() +
            "\n\n（⚠️ 连接中断，以上是已生成的部分；可以点「发送」旁的终止后再问一次，或直接说「继续」）";
          history.push({ role: "assistant", content: String(answer) });
          try { persistSession(); } catch (e) { /* 忽略 */ }
        }
        showToast("连接中断，已保留已生成的内容");
        try { persistSession(); } catch (e) { /* 落盘失败不影响使用 */ }
      } else {
        // 后端已经解释过原因的（explained），正文里就是完整的人话，别再补尾巴。
        answerBubble.textContent = "❌ " + err.message
          + (err.explained ? "" : "（可能内存/模型未就绪，请查看状态）");
        answerBubble.classList.remove("empty-answer");
      }
    } finally {
      // 沙箱画布：这一轮结束（不管正常/出错/终止），收笔 + 存档（之后可重播）
      try { if (window.Sandbox) window.Sandbox.end(); } catch (e) {}
      streaming = false;
      _hardStall = false;
      abortCtl = null;
      // ★ 2026-12-23（用户要求）：这一轮收尾后 ——
      //   ① 有「中途调整」的新指令 → 立刻接着发（保留记忆和已完成情况）；
      //   ② 否则看有没有堆着的「待发送」卡片 → 自动接着发。
      if (_interjectText) {
        const _itTxt = _interjectText;
        _interjectText = "";
        // ★ 2026-12-30：中途调整的下一轮 —— 画布把上一轮还在跑的员工带过去（列表不清空）
        window.__sbxKeepSubs = true;
        setTimeout(function () { try { window.__sendChatText(_itTxt); } catch (e) {} }, 60);
      } else if (window.PendingQ && typeof window.PendingQ.onRoundEnd === "function") {
        try { window.PendingQ.onRoundEnd(); } catch (e) {}
      }
      // 2026-11-09：不管正常结束、被终止、还是流卡住，**必须把闪烁光标清掉**。
      //   原来 aborted 分支不碰气泡，结果"内容停一半 + 光标一直闪"。
      try {
        answerBubble.querySelectorAll(".stream-cursor").forEach((n) => n.remove());
      } catch (e) { /* 忽略 */ }
      _clearStall();                 // 别忘了停掉卡顿看门狗
      // ⚠️ 已经生成了一半才出错（网络断、后端异常）时，**绝不能把已生成的内容抹掉** ——
      //    catch 分支原本会直接把气泡替换成一行报错，用户看到的就是"回答突然只剩报错"。
      if (answer && !aborted && answerBubble.textContent.indexOf("❌") === 0) {
        answerBubble.textContent = answer + "\n\n" + answerBubble.textContent;
        history.push({ role: "assistant", content: answerBubble.textContent });
        try { persistSession(); } catch (e) { /* 落盘失败不影响使用 */ }
      }
      // 2026-11-10：收尾渲染那一步在某些路径下不执行（见 __last_answer=0 的探针），
      //   这里做最后兜底：还有 answer 但气泡里没有任何结构化标签 → 补渲染一次（带尾部核对）。
      try {
        if (answer && !isPlainMode() &&
            !answerBubble.querySelector("strong,b,ul,ol,pre,code,h1,h2,h3,table")) {
          renderFinal(answerBubble, answer, promptText);
        }
      } catch (e) { /* 忽略 */ }
      // ★ 2026-11-23：暂停的兜底 —— abort() 有时**不会抛错**（比如工具刚跑完、
      //   上游流已经自然结束），那样上面 catch 里的 pausedNow 分支压根不执行，
      //   pendingResume 一直是 null →「▶ 继续」按钮永远不出现，用户点了暂停就没法接着写。
      //   这里统一补一次：只要这轮是暂停、又没记下断点，就用已生成的内容补上。
      if (pausedNow && !pendingResume) {
        const _keepP = String(answer || "").trim();
        try { answerBubble.classList.remove("empty-answer"); } catch (e) { /* 忽略 */ }
        if (!answerBubble.textContent.trim()) {
          answerBubble.textContent = _keepP || "（已暂停：这一轮还没有输出内容）";
        }
        history.push({ role: "assistant",
                       content: _keepP || "（用户暂停了这次生成，还没有输出内容）" });
        pendingResume = { answer: _keepP, prompt: String(promptText || "") };
        try { setResumeVisible(true); } catch (e) { /* 忽略 */ }
        try { persistSession(); } catch (e) { /* 忽略 */ }
      }
      $("#sendBtn").disabled = false;
      setStopVisible(false);
    }
  }

  // ---------- 终止当前任务 ----------
  // ★ 2026-11-23 用户要求（最新）：「没有进行任务时就不要显示终止了，不然不知道当前状态」。
  //   所以这两个按钮**跟着任务状态走**：on=true（真的在跑）→ 出现；on=false（空闲）→ 收起。
  //   ⚠️ 之前为了修"一会有一会没有"改成过常驻显示，现在改回来 —— 但这次状态是可靠的：
  //     · 开始生成：doSend 里 `setStopVisible(true)`
  //     · 正常结束 / 出错 / 被终止 / 被暂停：finally、stopStreaming、pauseStream 都会调 false
  //     · 页面加载：初始化时调一次 false
  //   ⚠️ 同时设 style.display：`.btn` 自己有 display（inline-flex），会盖掉 [hidden] 的
  //     UA 默认样式，只写 hidden 的话按钮会"该消失却不消失"。
  function setStopVisible(on) {
    const show = !!on;
    const b = $("#stopBtn");
    if (b) {
      b.hidden = !show;
      b.style.display = show ? "" : "none";
      b.disabled = false;
      b.classList.toggle("running", show);
    }
    const p = $("#pauseBtn");
    if (p) {
      p.hidden = !show;
      p.style.display = show ? "" : "none";
      p.disabled = !show;
    }
    // ★ 2026-12-24（用户要求）：把「任务在跑」广播出去 —— 协作室的发送按钮跟着变红色「■ 终止」
    try {
      window.__taskRunning = show;
      window.dispatchEvent(new CustomEvent("task-running", { detail: show }));
    } catch (e) { /* 忽略 */ }
  }

  // 「▶ 继续」按钮：暂停之后才出现，点一下接着写
  function setResumeVisible(on) {
    const r = $("#resumeBtn");
    if (!r) return;
    r.hidden = !on;
    r.disabled = !on;
  }

  function stopStreaming() {
    const wasStreaming = !!streaming;
    aborted = true;
    // ★ 终止 = 真的不干了 → 把「可继续」的断点丢掉（暂停才留）
    pausedNow = false;
    pendingResume = null;
    try { setResumeVisible(false); } catch (e) { /* 忽略 */ }
    // ① 断掉前端的流（连接一断，服务端就会掐掉到 Ollama 的连接）
    try { abortCtl && abortCtl.abort(); } catch (e) { /* 忽略 */ }
    // ② 再补一刀：通知后端置位终止令牌 —— 工具跑在线程池里，光断连接管不到它，
    //    只有这个令牌能让它在当前这步做完后**不再继续下一轮**。
    //    ⚠️ 不管有没有在流式都要发：点的时候可能正好卡在工具里（界面已恢复）。
    try {
      fetch("/api/chat/stop", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId }),
      });
    } catch (e) { /* 忽略 */ }
    // ③ 立刻恢复界面，不用等 finally
    if (wasStreaming) {
      streaming = false;
      $("#sendBtn").disabled = false;
    }
    setStopVisible(false);
    if (typeof showToast === "function") {
      showToast(wasStreaming
        ? "已终止"
        : "已发出终止请求（后台任务会在当前这步做完时停下）", "warn");
    }
  }

  // ---------- 暂停（停下但保住进度） ----------
  // 和「■ 终止」的唯一区别在**收尾怎么记这一笔**：
  //   · 终止 → 历史里写〔已终止〕作废标记，模型下次不会自己接着做；
  //   · 暂停 → 把已生成的内容当助手消息存下来，并记住断点，等用户点「▶ 继续」。
  // 两者对后端做的事是同一件（abort 连接 + 置位终止令牌），
  // 因为工具跑在线程池里没法真"挂起"，能保证的是"当前这步做完就停"。
  function pauseStream() {
    if (!streaming) return;
    pausedNow = true;
    aborted = true;
    try { abortCtl && abortCtl.abort(); } catch (e) { /* 忽略 */ }
    // ★ 2026-11-23：这里**必须**打 /api/chat/pause，不能打 /api/chat/stop。
    //   两个接口底层动作一样（掐连接 + 置终止令牌），但后端会为 pause 记一个
    //   `_pause_flags` 标记 —— 原来这里错调 stop，那个标记永远是空的，
    //   日志里"用户暂停"和"用户终止"长得一模一样，事后根本分不清。
    try {
      fetch("/api/chat/pause", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId }),
      });
    } catch (e) { /* 忽略 */ }
    streaming = false;
    $("#sendBtn").disabled = false;
    setStopVisible(false);
    if (typeof showToast === "function") {
      showToast("已暂停：内容都留着，点「▶ 继续」接着写", "warn");
    }
  }

  // ---------- 继续（从断点接着写） ----------
  // 做法：暂停时已经把"已生成的部分"作为助手消息写进了 history，
  // 这里再发一条**不出现在界面上的**续写指令 —— doSend 只 push 历史 + 建回答卡，
  // 不 addMsg 用户气泡（气泡是 send() 里加的），所以不会多出一条「继续」的气泡。
  async function resumeStream() {
    const snap = pendingResume;
    if (!snap) { setResumeVisible(false); return; }
    if (streaming) {
      if (typeof showToast === "function") showToast("还在生成，先终止或等它结束", "warn");
      return;
    }
    pendingResume = null;
    setResumeVisible(false);
    const cont = "（接着上一条被暂停的回答继续写：不要重复已经写过的内容，直接从断点续上；"
               + "如果上一次有工具没跑完，先把它的结果用上再往下写。）";
    try {
      await doSend(cont, null, null);
    } catch (e) {
      if (typeof showToast === "function") showToast("继续失败：" + (e && e.message ? e.message : e), "warn");
    }
  }

  const stopBtnEl = $("#stopBtn");
  if (stopBtnEl) stopBtnEl.onclick = stopStreaming;
  const pauseBtnEl = $("#pauseBtn");
  if (pauseBtnEl) pauseBtnEl.onclick = pauseStream;
  const resumeBtnEl = $("#resumeBtn");
  if (resumeBtnEl) resumeBtnEl.onclick = resumeStream;
  setStopVisible(false);
  setResumeVisible(false);

  // ★ 2026-11-23：刷新页面后把「继续」找回来。
  //   pendingResume 只活在内存里，一刷新就没了 —— 断点内容还在 history 里，
  //   但按钮不出现，用户等于没法接着写，「暂停」这个功能就废了一半。
  //   后端 /api/chat/pause_state 本来就是为这件事写的，但**前端一次都没调用过**
  //   （grep 无命中，属死接口）。这里补上：加载时问一次，是暂停过就把按钮亮出来。
  //   ⚠️ 用户发了新消息后后端会清掉这个标记（见 _new_stop_token），
  //      所以不会出现"早就翻篇了还提示可以继续"。
  (async () => {
    try {
      const sid = String(sessionId || "");
      if (!sid || streaming) return;
      const r = await fetch("/api/chat/pause_state?session_id=" + encodeURIComponent(sid));
      const d = await r.json();
      if (d && d.paused && !pendingResume && !streaming) {
        pendingResume = { answer: "", prompt: "" };
        setResumeVisible(true);
      }
    } catch (e) { /* 后端没起 / 老版本没这个接口 → 忽略 */ }
  })();

  // ★ 2026-12-23（用户要求）：上一轮还没跑完时按回车 / 点发送 → 不是弹「等它结束」，
  //   而是变成一张「待发送」卡片（可折叠 / 拖动排序 / ✈ 立即插入 / 跑完自动发）。
  $("#sendBtn").onclick = function () {
    if (window.PendingQ && window.PendingQ.busy() && String(inputEl.value || "").trim()) {
      window.PendingQ.fromMain();
      return;
    }
    send();
  };
  inputEl.onkeydown = (e) => {
    if (e.key !== "Enter" || e.shiftKey) return;
    e.preventDefault();
    if (window.PendingQ && window.PendingQ.busy() && String(inputEl.value || "").trim()) {
      window.PendingQ.fromMain();
      return;
    }
    send();
  };
  function autoGrow() { inputEl.style.height = "auto"; inputEl.style.height = inputEl.scrollHeight + "px"; }
  inputEl.addEventListener("input", autoGrow);

  // 记住配置里的默认模型：「本地·自动」需要知道它是不是云端模型（2026-11-10）
  /* 🔒LOCK:default-model-ready —— 自迭代禁止修改本区块
     【为什么锁】这段决定「本地·自动」到底走本地通道还是云端通道。
     `__defaultModel` 是异步取 /api/config 得来的；如果发消息时它还没到，
     就会被判成纯本地通道，而 default_model 是云端模型时后端会直接拒绝
     （返回 {error, explained, __end}）→ 界面上只剩一个"…"，看着像卡死。
     所以必须：① 保存成可等待的 Promise；② 发消息前 await 它。
     改动请先问用户。 */
  window.__defaultModelPromise = (async () => {
    try {
      const d = await api("/api/config");
      window.__defaultModel = (d && d.config && d.config.default_model) || "";
    } catch (e) {
      // 拉不到就给个确定值（空串=不知道），否则下面"等它"的逻辑会一直等
      if (window.__defaultModel === undefined) window.__defaultModel = "";
    }
  })();
  /* 🔒END:default-model-ready */

  // 界面自更新重载后，把用户没发出去的草稿放回输入框（2026-11-09）
  try {
    const _draft = sessionStorage.getItem("draft_input");
    if (_draft) {
      sessionStorage.removeItem("draft_input");
      const _box = document.getElementById("input");
      if (_box && !_box.value.trim()) {
        _box.value = _draft;
        _box.dispatchEvent(new Event("input"));
      }
    }
  } catch (e) { /* 忽略 */ }

  // ---------- 初始化 ----------
  // 先恢复会话（含上次的历史消息），再跑其它轮询
  (async () => {
    const list = await loadSessions();
    if (sessionId) {
      try {
        const d = await api("/api/sessions/" + sessionId);
        const msgs = d.messages || [];
        if (msgs.length && renderHistory(msgs) > 0) {
          showToast("已恢复上次的对话记录", "ok");
        }
      } catch (e) { /* 恢复失败则用空白会话 */ }
    }
    renderSessions(list);
  })();

  // ---------- 界面自更新：改了前端不用用户手动刷新 ----------
  // 这个应用是 WebView2 窗口，**没有地址栏、也没有刷新按钮** ——
  // 原来每次改完界面都要让用户"自己刷新一下才看得到"，等于把开发成本转嫁给用户。
  // 现在后台比对前端的版本号（mtime+size），变了就自己重载。
  //
  // ⚠️ 三条**必须满足**才敢重载，否则宁可不更新：
  //   ① 没有正在生成 —— 中途重载会把这一轮回答打断，用户会以为"又崩了"；
  //   ② 输入框是空的 —— 否则用户打了一半的字会被冲掉；
  //   ③ 开发台没有未保存的改动 —— 否则改了一半的文件会丢。
  // 不满足就把 pendingReload 挂起，等下一轮轮询条件够了再重载（回答结束后会自动恢复聊天记录）。
  let feVersion = "";
  let pendingReload = false;
  let reloading = false;

  const _touchActivity = () => { window.__lastActivity = Date.now(); };
  try { _touchActivity(); setInterval(_touchActivity, 5000); } catch (e) {}

  const canReload = () => {
    if (streaming) return false;
    // 2026-11-09：原来"输入框有字就不重载"，结果用户输入框长期留着草稿 →
    //   前端更新永远不生效（改了几版都看不到效果）。现在改成**保存草稿再重载**。
    if (window.Studio && window.Studio.hasUnsaved && window.Studio.hasUnsaved()) return false;
    return true;
  };

  async function checkFrontendVersion() {
    if (reloading) return;
    let v = "";
    try {
      const d = await api("/api/frontend/version");
      v = d.version || "";
    } catch (e) { return; }          // 探测失败不影响使用
    if (!feVersion) {
      feVersion = v;
      // 把版本号显示在标题旁边：一眼能看出窗口跑的是哪份前端（太小看不到也没关系）
      try {
        const el = document.getElementById("uiVer");
        if (el) el.textContent = "v" + String(v).split(":").pop().slice(-6);
      } catch (e) {}
      return;
    }
    if (v === feVersion) return;
    feVersion = v;
    if (!canReload()) {
      // 2026-11-09：如果 streaming 卡死（异常后没复位），更新会永远等下去 ——
      // 加一条自愈：闲置超过 30 秒就强制重载（草稿会保存）。
      const _idle = Date.now() - (window.__lastActivity || 0);
      if (_idle > 30000) {
        try {
          const _box = document.getElementById("input");
          if (_box && _box.value.trim()) sessionStorage.setItem("draft_input", _box.value);
        } catch (e) { /* 忽略 */ }
        console.warn("[ui] 闲置 " + Math.round(_idle / 1000) + " 秒，强制加载新界面");
        location.reload();
        return;
      }
      if (!pendingReload) {
        pendingReload = true;
        showToast("界面有新版本，等这一轮结束会自动更新", "ok");
      }
      return;
    }
    reloading = true;
    showToast("界面已更新，正在重新加载…", "ok");
    // 给 toast 一点时间被看见，再重载（重载后会恢复聊天记录）
    try {
      const _box = document.getElementById("input");
      if (_box && _box.value.trim()) sessionStorage.setItem("draft_input", _box.value);
    } catch (e) { /* 忽略 */ }
    setTimeout(() => location.reload(), 900);
  }

  setInterval(checkFrontendVersion, 3000);
  // 挂起中时，每轮生成结束后立刻再试一次（不用干等下一个 3 秒）
  setInterval(() => { if (pendingReload) checkFrontendVersion(); }, 1200);

  // ---------- 绘图计算设备：徽标 + 切换菜单 ----------
  // 文生图与图片微改共用同一个 torch 环境，设备一致。
  // 切换是"有后果"的操作：后端会在新设备上跑一次真实运算、并把绘图引擎
  // 实际加载上去，两步都过了才算成功。所以这里必须把结果讲清楚，
  // 失败时尤其要说明**当前是什么模式**和**为什么失败**。
  let deviceSwitching = false;

  function renderDeviceBadge(kind, gpu) {
    const text = $("#deviceBadgeText");
    if (!text) return;
    text.textContent = kind === "gpu"
      ? ("⚡ GPU 加速" + (gpu ? "（" + gpu + "）" : ""))
      : "🖥 CPU 模式";
    const badge = $("#deviceBadge");
    badge.classList.toggle("gpu", kind === "gpu");
  }

  // 标记哪一项是"当前选择"：forced 是用户的选择（auto/cpu/gpu），
  // kind 是实际生效的设备（cpu/gpu）。两者要分开显示，
  // 否则"自动 → 实际 GPU"会被误标成"手动选了 GPU"。
  const MODE_LABEL = { auto: "自动（推荐）", gpu: "GPU 加速", cpu: "CPU 模式" };

  function markDeviceOptions(forced, kind) {
    ["auto", "gpu", "cpu"].forEach((m) => {
      const el = $("#devState" + m.charAt(0).toUpperCase() + m.slice(1));
      if (el) {
        // 「自动」选中时补一句实际用的是什么，避免用户猜
        el.textContent = (m === forced)
          ? (m === "auto" ? "当前·" + (kind === "gpu" ? "GPU" : "CPU") : "当前")
          : "";
      }
      const btn = document.querySelector(`.dev-opt[data-mode="${m}"]`);
      if (btn) btn.classList.toggle("active", m === forced);
    });
  }

  function setDeviceStatus(html, cls) {
    const el = $("#deviceStatus");
    if (!el) return;
    el.innerHTML = html || "";
    el.className = "dev-status" + (cls ? " " + cls : "");
    el.hidden = !html;
  }

  async function loadDevice() {
    const badge = $("#deviceBadge");
    if (!badge) return;
    try {
      const d = await api("/api/t2i/capability");
      renderDeviceBadge(d.kind, d.gpu);
      markDeviceOptions(d.forced || "auto", d.kind);
      badge.title = (d.kind === "gpu"
        ? `绘图使用显卡加速：${d.gpu || "未知型号"}`
        : `绘图使用 CPU，单张约 20 秒`)
        + `\ntorch ${d.torch || "?"}`
        + `\n选择：${MODE_LABEL[d.forced] || d.forced}`
        + (d.reason ? `\n${d.reason}` : "")
        + "\n点击可切换设备";
      badge.classList.remove("loading");
    } catch (e) {
      const text = $("#deviceBadgeText");
      if (text) text.textContent = "设备未知";
    }
  }

  async function switchDevice(mode) {
    if (deviceSwitching) return;
    deviceSwitching = true;
    const badge = $("#deviceBadge");
    badge.classList.add("loading");
    const label = MODE_LABEL[mode] || mode;
    setDeviceStatus(`⏳ 正在切换到「${label}」，并校验设备可用性…`, "busy");
    try {
      const r = await api("/api/t2i/device", {
        method: "POST",
        body: JSON.stringify({ mode }),
      });
      if (r.ok) {
        renderDeviceBadge(r.mode, r.gpu);
        markDeviceOptions(r.forced || mode, r.mode);
        const extra = r.note ? `<div class="dev-sub">${r.note}</div>` : "";
        setDeviceStatus(
          `<div class="dev-ok">✅ 已切换到「${label}」</div>`
          + `<div class="dev-sub">绘图实际使用：<b>`
          + `${r.mode === "gpu" ? "GPU 加速" : "CPU 模式"}`
          + `${r.gpu ? "（" + r.gpu + "）" : ""}</b>　已通过运行校验</div>` + extra,
          "ok");
        showToast(`设备已切换：${label}`, "ok");
      } else {
        const cur = r.mode === "gpu" ? "GPU 加速" : "CPU 模式";
        setDeviceStatus(
          `<div class="dev-fail">❌ 切换到「${label}」失败</div>`
          + `<div class="dev-sub">当前仍是：<b>${cur}</b></div>`
          + `<div class="dev-sub">失败原因：${r.reason || "未知"}</div>`, "fail");
        markDeviceOptions(r.forced || r.mode, r.mode);
        renderDeviceBadge(r.mode, r.gpu);
        showToast(`切换到「${label}」失败，当前为 ${cur}`, "warn");
      }
    } catch (e) {
      setDeviceStatus(`<div class="dev-fail">❌ 切换失败：${e.message || e}</div>`, "fail");
    } finally {
      deviceSwitching = false;
      badge.classList.remove("loading");
    }
  }

  (function bindDeviceMenu() {
    const badge = $("#deviceBadge");
    const menu = $("#deviceMenu");
    if (!badge || !menu) return;
    badge.addEventListener("click", (ev) => {
      ev.stopPropagation();
      menu.hidden = !menu.hidden;
      if (!menu.hidden) {
        // 打开时刷新一下当前状态，并清掉上一次的结果（避免误读成这次的）
        setDeviceStatus("");
        loadDevice();
      }
    });
    menu.querySelectorAll(".dev-opt").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        switchDevice(btn.dataset.mode);
      });
    });
    // 点别处收起；切换进行中不收起（要看结果）
    document.addEventListener("click", () => {
      if (!deviceSwitching) menu.hidden = true;
    });
    menu.addEventListener("click", (ev) => ev.stopPropagation());
  })();

  // ================== DeepSeek 接入（2026-11-08）==================
  // 模型选择 + API Key 管理。
  // ⚠️ Key 存 localStorage（**不写磁盘文件、不进日志、不进 URL**）。
  //   2026-11-08 从 sessionStorage 改为 localStorage：用户要求「每次退出重启
  //   需要保存 apikey 以及上次模型的使用状态」，关掉浏览器不能再丢。
  (() => {
    const sel = document.querySelector("#modelSelect");
    const btn = document.querySelector("#dsKeyBtn");
    if (!sel || !btn) return;

    const saved = localStorage.getItem("chat_provider");
    if (saved) sel.value = saved;

    // ★ 2026-11-10：把「对话最后选用的模型」镜像一份到本机 ——
    //   定时任务半夜跑时浏览器不在，后端只能靠这份记录决定用哪个模型。
    function syncChatModel() {
      try {
        fetch("/api/pref/chat_model", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: sel.value }) });
      } catch (e) { /* 同步失败不影响对话 */ }
    }
    if (saved) syncChatModel();

    sel.addEventListener("change", () => {
      localStorage.setItem("chat_provider", sel.value);
      syncChatModel();
      const isDS = sel.value.indexOf("deepseek") === 0;
      // ★ 2026-11-11：切到云端就把本地模型请出显存。
      //   为什么必须做：model_keep_alive 配的是 **4 小时**，切到 DeepSeek 之后
      //   本地模型毫无用处却一直占着显存（8B 实测 9GB / 12GB 卡），
      //   结果就是别的程序卡、再切回本地还要等重载。以前这里什么都不做。
      //   后端会先查 /api/ps，只卸真的加载着的，并等它真退出再返回。
      if (isDS) {
        fetch("/api/model/unload", { method: "POST" })
          .then((r) => r.json())
          .then((d) => {
            if (!d) return;
            if (d.ok && (d.freed || []).length) {
              showToast("已释放显存：" + d.freed.join("、")
                + (d.waited ? "（" + d.waited + "s）" : ""), "ok");
            } else if (!d.ok && d.error) {
              // Ollama 收下请求却没放显存 = 模型进程卡死，得人手动重启
              showToast(d.error, "warn");
            }
          })
          .catch(() => { /* 释放失败不影响对话 */ });
      }
      if (isDS && !localStorage.getItem("ds_api_key")) {
        showToast("已切到 DeepSeek，请点 🔑 填入 API Key", "warn");
      } else {
        showToast("本轮使用：" + sel.options[sel.selectedIndex].text, "ok");
      }
      // 状态卡片 / 自检面板都必须**立刻**跟着切过来（用户要求：
      // 「选用什么模型就显示什么模型的状态，检验也是一样」）
      if (typeof refreshHealth === "function") refreshHealth();
      window.dispatchEvent(new CustomEvent("model-changed", { detail: sel.value }));
    });

    btn.addEventListener("click", () => {
      const old = localStorage.getItem("ds_api_key") || "";
      const mask = document.createElement("div");
      mask.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:99999;display:flex;align-items:center;justify-content:center";
      mask.innerHTML = [
        '<div style="background:#1e1e22;color:#e8e8ea;border-radius:12px;padding:22px;width:min(480px,92vw);box-shadow:0 20px 60px rgba(0,0,0,.5)">',
        '  <h3 style="margin:0 0 6px;font-size:16px">🔑 DeepSeek API Key</h3>',
        '  <p style="margin:0 0 14px;font-size:12.5px;line-height:1.6;color:#9a9aa2">',
        '    存在<b>本机浏览器</b>（localStorage），关掉也不会丢；<br>同时存一份到本机数据目录，让<b>定时任务</b>半夜也能用云端模型。',
        '  </p>',
        '  <input id="dsKeyIn" type="password" placeholder="sk-..." style="width:100%;box-sizing:border-box;padding:9px 11px;border-radius:8px;border:1px solid #3a3a42;background:#141416;color:#e8e8ea;font-size:13px;font-family:monospace">',
        '  <div style="display:flex;gap:14px;margin:12px 0 4px;font-size:12.5px;flex-wrap:wrap">',
        '    <a href="https://platform.deepseek.com/api_keys" target="_blank" rel="noopener" style="color:#5aa9ff">创建 Key</a>',
        '    <a href="https://platform.deepseek.com/top_up" target="_blank" rel="noopener" style="color:#5aa9ff">充值</a>',
        '    <a href="https://platform.deepseek.com/usage" target="_blank" rel="noopener" style="color:#5aa9ff">查余额/用量</a>',
        '    <a href="#" id="dsKeyShow" style="color:#9a9aa2">显示</a>',
        '  </div>',
        '  <div id="dsKeyMsg" style="font-size:12.5px;min-height:18px;color:#f0b34a"></div>',
        '  <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:10px">',
        '    <button id="dsKeyCancel" style="padding:7px 14px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer">取消</button>',
        '    <button id="dsKeyClear" style="padding:7px 14px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#e06c6c;cursor:pointer">清除</button>',
        '    <button id="dsKeySave" style="padding:7px 16px;border-radius:8px;border:none;background:#3b82f6;color:#fff;cursor:pointer;font-weight:600">保存并校验</button>',
        '  </div>',
        '</div>'
      ].join("\n");
      document.body.appendChild(mask);

      const inp = mask.querySelector("#dsKeyIn");
      const msg = mask.querySelector("#dsKeyMsg");
      const close = () => mask.remove();
      inp.value = old;
      setTimeout(() => inp.focus(), 50);

      mask.querySelector("#dsKeyShow").onclick = (e) => {
        e.preventDefault();
        inp.type = inp.type === "password" ? "text" : "password";
        e.target.textContent = inp.type === "password" ? "显示" : "隐藏";
      };
      mask.querySelector("#dsKeyCancel").onclick = close;
      mask.querySelector("#dsKeyClear").onclick = () => {
        localStorage.removeItem("ds_api_key");
        fetch("/api/secret/clear", { method: "POST" }).catch(() => {});
        inp.value = "";
        msg.style.color = "#7bd88f";
        msg.textContent = "已清除本页保存的 Key";
      };
      mask.querySelector("#dsKeySave").onclick = async () => {
        const v = inp.value.trim();
        if (!v) { msg.style.color = "#e06c6c"; msg.textContent = "Key 不能为空"; return; }
        msg.style.color = "#f0b34a";
        msg.textContent = "正在校验…";
        try {
          const r = await fetch("/api/deepseek/check", {
            method: "POST", headers: { "X-DeepSeek-Key": v } });
          const d = await r.json();
          if (d.ok) {
            localStorage.setItem("ds_api_key", v);
            // ★ 2026-11-09：同时存一份到本机 —— 定时任务半夜跑时浏览器不在，
            //   只能靠这一份 Key 才能用云端模型（用户报「定时任务连不上 ollama」）。
            let stored = false;
            try {
              const sr = await (await fetch("/api/secret/save", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ key: v }) })).json();
              stored = !!(sr && sr.ok);
            } catch (e) { /* 存不上也不影响浏览器里用 */ }
            msg.style.color = "#7bd88f";
            msg.textContent = "✅ 可用" + (d.balance ? "，余额 " + d.balance + " " + d.currency : "")
              + (stored ? "（已存到本机，定时任务也能用）"
                        : "（本机保管失败，定时任务仍用本地模型）");
            setTimeout(close, 900);
          } else {
            msg.style.color = "#e06c6c";
            msg.textContent = "❌ " + (d.msg || "校验失败");
          }
        } catch (e) {
          msg.style.color = "#e06c6c";
          msg.textContent = "❌ 校验请求失败：" + e.message;
        }
      };
      mask.addEventListener("click", (e) => { if (e.target === mask) close(); });
    });
  })();

  // ================== 【🧠 模型】面板（2026-12-20 用户要求）==================
  // 用户原话：「把当前设置模型的按钮改成【模型】这个按钮，点开之后可以看见
  // 主智能体以及子智能体的两个选项，然后用户可以自定义选择当前的 api 或智能体」。
  // 做法：#modelSelect 原地下拉隐藏（其它代码照旧读它、监听它的 change），
  // 顶栏放一个【🧠 模型】按钮 → 点开面板：上半「主智能体」、下半「子智能体」。
  (() => {
    const btn = document.querySelector("#modelBtn");
    const sel = document.querySelector("#modelSelect");
    if (!btn || !sel) return;

    // 子智能体可选模型（与后端 deepseek_client.MODELS 对齐）
    const SUB_OPTS = [
      { v: "", label: "⚡ 自动（DS V4.1）" },
      { v: "deepseek-flash", label: "⚡ DS V4.1" },
      { v: "deepseek-flash-think", label: "🧠 DS V4.1 思考" },
      { v: "deepseek-v4-pro", label: "🔮 DS V4 Pro" },
    ];
    let subCur = "";
    let panel = null;

    function mainLabel() {
      try { return (sel.options[sel.selectedIndex] || {}).text || sel.value; }
      catch (e) { return sel.value; }
    }
    function refreshBtn() {
      const sub = (SUB_OPTS.find((o) => (o.v || "") === (subCur || "")) || SUB_OPTS[0]).label;
      btn.title = "模型：主智能体 " + mainLabel() + " ｜ 子智能体 " + sub +
        "\n点开分别选择（云端 API / 本地）";
    }
    function close() { if (panel) { panel.remove(); panel = null; } }

    function open() {
      if (panel) { close(); return; }
      panel = document.createElement("div");
      panel.className = "mdl-mask";
      panel.innerHTML =
        '<div class="mdl-box">' +
          '<div class="mdl-hd"><span>🧠 模型</span>' +
          '<button type="button" class="mdl-x" title="关闭">✕</button></div>' +
          '<div class="mdl-sub">主智能体（你自己这一轮用哪个）</div>' +
          '<div class="mdl-opts" id="mdlMain"></div>' +
          '<div class="mdl-sub">子智能体（派出去干活的人用哪个 · 任务开始前先定好）</div>' +
          '<div class="mdl-opts" id="mdlSub"></div>' +
          '<div class="mdl-tip">主智能体选完立刻生效；子智能体选完存到本机配置，' +
          '下次派活就按它来（用户设定优先于主智能体传参）。</div>' +
        '</div>';
      document.body.appendChild(panel);

      const mainBox = panel.querySelector("#mdlMain");
      for (const o of sel.options) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "mdl-opt" + (o.value === sel.value ? " on" : "");
        b.textContent = o.text;
        b.onclick = () => {
          if (sel.value !== o.value) {
            sel.value = o.value;
            sel.dispatchEvent(new Event("change", { bubbles: true }));
          }
          mainBox.querySelectorAll(".mdl-opt").forEach((x) => x.classList.remove("on"));
          b.classList.add("on");
          refreshBtn();
        };
        mainBox.appendChild(b);
      }

      const subBox = panel.querySelector("#mdlSub");
      const renderSub = () => {
        subBox.innerHTML = "";
        for (const o of SUB_OPTS) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "mdl-opt" + ((o.v || "") === (subCur || "") ? " on" : "");
          b.textContent = o.label;
          b.onclick = async () => {
            subCur = o.v;
            renderSub();
            refreshBtn();
            try {
              const r = await fetch("/api/config", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ subagent_model: subCur }),
              });
              const d = await r.json();
              if (d && d.ok) showToast("子智能体模型 → " + o.label.replace(/^\S+\s*/, ""), "ok");
            } catch (e) { showToast("子智能体模型保存失败", "warn"); }
          };
          subBox.appendChild(b);
        }
      };
      renderSub();

      panel.addEventListener("click", (e) => { if (e.target === panel) close(); });
      panel.querySelector(".mdl-x").onclick = close;
    }

    btn.addEventListener("click", (e) => { e.stopPropagation(); open(); });

    fetch("/api/config").then((r) => r.json()).then((d) => {
      const c = (d && d.config) || {};
      const v = String(c.subagent_model || "");
      subCur = SUB_OPTS.some((o) => o.v === v) ? v : "";
      refreshBtn();
    }).catch(() => refreshBtn());

    sel.addEventListener("change", refreshBtn);
    refreshBtn();
  })();

  // ================== 代码模型下拉（2026-11-08）==================
  // 用户要求：「代码生成与自我迭代用有用户自主切换的模型，一般用 DeepSeek V4.1」。
  // 和聊天模型（#modelSelect）分开：聊天用哪个 ≠ 写代码用哪个。
  (() => {
    const sel = document.querySelector("#codeModelSelect");
    if (!sel) return;

    const shortName = (c) => String(c.name || c.id)
      .replace("（推荐）", "")
      .replace("本地 ", "")
      .replace("DeepSeek ", "DS ")
      .replace("自动（有 DeepSeek Key 就用 V4.1）", "自动")
      .replace("DeepSeek V4.1 Flash", "DS V4.1")
      .replace("DeepSeek V4.1", "DS V4.1")
      .replace("DeepSeek V4 Pro", "DS V4 Pro")
      .replace("本机", "本地");

    async function load() {
      try {
        const d = await (await fetch("/api/code/models")).json();
        const haveKey = !!localStorage.getItem("ds_api_key");
        const inst = Array.isArray(d.installed) ? d.installed : [];
        sel.innerHTML = "";
        for (const c of d.choices) {
          const o = document.createElement("option");
          o.value = c.id;
          const isLocal = c.id.indexOf("local:") === 0;
          const lm = isLocal ? c.id.slice(6) : "";
          const okLocal = !isLocal || inst.indexOf(lm) >= 0;
          // 顶栏空间有限：auto 直接叫「自动」，其余用 shortName 压一压
          o.textContent = (isLocal ? "💻 " : "☁ ")
            + (c.id === "auto" ? "自动" : shortName(c))
            + (isLocal && !okLocal ? "（未下载）"
               : (!isLocal && c.id !== "auto" && !haveKey ? "（缺Key）" : ""));
          if (isLocal && !okLocal) o.disabled = true;
          sel.appendChild(o);
        }
        sel.value = d.current || "auto";
        sel.title = "写代码/自我迭代用：" + (sel.options[sel.selectedIndex] || {}).text
          + "\n（聊天用哪个模型是右边那个下拉，两者独立）";
      } catch (e) { /* ignore */ }
    }

    sel.onchange = async () => {
      try {
        const r = await (await fetch("/api/code/model", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: sel.value }) })).json();
        if (r.ok) {
          const isDS = String(sel.value).indexOf("deepseek") === 0;
          const hasKey = !!localStorage.getItem("ds_api_key");
          showToast("代码模型 → " + (sel.options[sel.selectedIndex] || {}).text
                    + (isDS && !hasKey ? "（还没填 Key，会退回本地）" : ""),
                    isDS && !hasKey ? "warn" : "ok");
        } else showToast(r.msg || "切换失败", "err");
      } catch (e) { showToast("切换失败：" + e.message, "err"); }
      load();
    };

    load();
  })();

  // ================== 定时任务面板（2026-11-08）==================
  // 用户要求：「智能体能够实现长期自动化或定时化任务」。
  // 后端调度线程每 20 秒检查一次到期任务，结果写回会话；这里只做管理界面。
  (() => {
    const list = document.querySelector("#schedList");
    const badge = document.querySelector("#schedBadge");
    const fold = document.querySelector("#schedFold");
    const body = document.querySelector("#schedBody");
    const float = document.querySelector("#schedFloat");
    if (!list) return;

    // ★ 2026-11-11：定时任务改成**独立浮层**（用户要求：不占对话/侧栏位置，
    //   「单开一个框，只可以读不能聊天」）。开合入口是顶栏那颗 ⏰（与「⚙ 上下文」
    //   同一套 pill 样式，插在 #selfDevBtn 前面，不改 index.html 的顶栏结构）。
    const openFloat = (on) => {
      if (!float) return;
      float.hidden = !on;
      if (on) load();
    };
    // 2026-11-13 用户要求：「定时任务移动到左侧工具栏」——
    // 原来这里往顶栏插一颗 ⏰ pill（后来被抽屉脚本收进「开发与工具」组，
    // 要翻两层才点得到）。现在入口是侧栏的 #autoPanel 分组：
    // 侧栏看概览和检索、点 ⤢ 开这个弹窗看全文，两个入口都能用。
    // 所以这里**不再创建任何顶栏按钮**。
    const closeBtn = document.querySelector("#schedClose");
    if (closeBtn) closeBtn.onclick = () => openFloat(false);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && float && !float.hidden) openFloat(false);
    });

    fold.onclick = () => {
      body.hidden = !body.hidden;
      fold.textContent = body.hidden ? "▸" : "▾";
    };

    // ★ 2026-11-11：结果查看窗。用户反馈「定时任务看不到结果在哪」——
    //   原来只有 last_preview 那 200 字，正文要翻对话才找得到。
    //   这里点「看结果」直接把最近一次的完整正文拉出来，只读、可滚动。
    const win = document.querySelector("#schedWin");
    const winBody = document.querySelector("#schedWinBody");
    const winTitle = document.querySelector("#schedWinTitle");
    const closeWin = () => { if (win) win.hidden = true; };
    const winCloseBtn = document.querySelector("#schedWinClose");
    if (winCloseBtn) winCloseBtn.onclick = closeWin;
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && win && !win.hidden) closeWin();
    });
    async function openResult(id, name) {
      if (!win) return;
      win.hidden = false;
      winTitle.textContent = "📄 " + (name || "运行结果");
      winBody.textContent = "读取中…";
      try {
        const d = await (await fetch("/api/schedule/result?id=" + encodeURIComponent(id))).json();
        if (!d || !d.ok) {
          winBody.textContent = "读取失败：" + ((d && d.error) || "未知原因");
          return;
        }
        const txt = d.text ||
          "这个任务还没有跑过，或者上次没留下正文。点「立即运行」跑一次就有结果了。";
        // 2026-11-13 用户要求：「结果窗口里把 markdown 渲染成排版（标题/表格/代码块）」。
        // 直接复用对话里那套 renderFinal —— 它自带"渲染丢了结尾就退回纯文本"的兜底，
        // 比在这里另写一套 markdown 解析稳。万一它不在当前作用域，就退纯文本，不会白屏。
        winBody.textContent = "";
        // renderFinal 产出的 markdown 样式全挂在 .bubble 下（.bubble .md-h / .md-ul …），
        // 所以套一层 .bubble 才能真的复用那套排版；气泡本身的底色/边框/内边距
        // 由 CSS 里的 .sched-md 盖掉，看起来还是这个结果窗，不会多出一个气泡。
        const host = document.createElement("div");
        host.className = "bubble sched-md";
        winBody.appendChild(host);
        try {
          if (typeof renderFinal === "function") {
            renderFinal(host, txt, "");
          } else {
            host.textContent = txt;
            host.style.whiteSpace = "pre-wrap";
          }
        } catch (e) {
          host.textContent = txt;
          host.style.whiteSpace = "pre-wrap";
        }
      } catch (e) {
        winBody.textContent = "读取失败：" + e.message;
      }
    }

    // 2026-11-13 用户要求：「时间精确到分钟，不要输入用选择分档的形式，
    // 也就是 24 档加 60 档那样」。原来是一个手打 HH:MM 的输入框，
    // 打错格式（9:0 / 09：00 / 9点）后端会直接拒。改成两个下拉，永远不会输错。
    const typeSel = document.querySelector("#schedType");
    const hourSel = document.querySelector("#schedHour");
    const minSel = document.querySelector("#schedMin");
    const timeIn = document.querySelector(".sched-time");   // 容器，整体显隐
    const everyIn = document.querySelector("#schedEvery");
    const pad2 = (i) => String(i).padStart(2, "0");
    if (hourSel && !hourSel.options.length) {
      hourSel.innerHTML = Array.from({ length: 24 }, (_, i) =>
        '<option value="' + pad2(i) + '"' + (i === 9 ? " selected" : "") + '>' +
        pad2(i) + " 时</option>").join("");
    }
    if (minSel && !minSel.options.length) {
      minSel.innerHTML = Array.from({ length: 60 }, (_, i) =>
        '<option value="' + pad2(i) + '"' + (i === 0 ? " selected" : "") + '>' +
        pad2(i) + " 分</option>").join("");
    }
    if (typeSel) {
      typeSel.onchange = () => {
        const daily = typeSel.value === "daily";
        if (timeIn) timeIn.hidden = !daily;
        if (everyIn) everyIn.hidden = daily;
      };
    }

    // ---------- 侧栏（⏰ 自动化）与弹窗共用同一套渲染 ----------
    // 2026-11-13 用户要求：「定时任务移动到左侧工具栏」「以卡片的形式展示，
    // 卡片不要太小也不要太大」。所以同一份数据渲染两处：
    //   侧栏 = 紧凑卡片（看结果 / 运行），弹窗 = 完整卡片（含暂停 / 删除）。
    const sideList = document.querySelector("#autoList");
    const sideNote = document.querySelector("#autoBackend");
    const searchIn = document.querySelector("#autoSearch");
    const searchClear = document.querySelector("#autoSearchClear");
    let lastJobs = [];
    let searching = false;

    function itemHtml(j, compact, runningId) {
      const st = (runningId && j.id === runningId) ? "⏳" : (j.enabled ? "🟢" : "⏸️");
      const last = j.last_run
        ? ("上次 " + String(j.last_run).slice(5, 16) + " " + (j.last_status || ""))
        : "还没跑过";
      const prev = j.last_preview
        ? '<div class="sched-prev">' +
          String(j.last_preview).replace(/</g, "&lt;").slice(0, compact ? 56 : 80) + '…</div>'
        : "";
      // 相关度只在检索结果里显示；普通列表里显示会满屏百分比，反而干扰
      const sc = (searching && j.score != null && j.score < 1)
        ? '<span class="sched-score" title="检索相关度">' + Math.round(j.score * 100) + '%</span>'
        : "";
      // 2026-11-15 用户要求「自动化任务可以点击删除任务」——
      // 原来侧栏紧凑卡片只有「看结果 / 运行」，删除必须打开大窗口才能点，这里补上。
      // 侧栏空间窄，用 ✕ 图标版（.sched-del 只占一个图标宽），大窗口保留文字版。
      // ★ 2026-11-15 用户要求「自检和反思这些不能删除，只能暂停」——
      //   内置任务（j.builtin：自我反思 / 代码自检 / 体验评估 / 抽空自检）一律不给删除按钮，
      //   那个位置换成「暂停 / 启用」。后端 remove() 也硬拦了一层，这里只是不让人误点。
      const canDel = !j.builtin;
      const delBtn = canDel
        ? (compact
          ? '<button data-act="del" class="sched-del" title="删除这个任务">✕</button>'
          : '<button data-act="del" class="sched-del" title="删除这个任务">删除</button>')
        : "";
      const togBtn = '<button data-act="toggle" title="' +
        (j.builtin ? "内置任务不能删除，只能暂停" : "暂停或启用这个任务") + '">' +
        (j.enabled ? "暂停" : "启用") + '</button>';
      const acts = compact
        ? '<button data-act="result">看结果</button>' +
          '<button data-act="run">运行</button>' +
          (canDel ? delBtn : togBtn)
        : '<button data-act="result">看结果</button>' +
          '<button data-act="run">立即运行</button>' +
          togBtn + delBtn;
      return '<div class="sched-item' + (compact ? " compact" : "") +
        '" data-id="' + j.id + '">' +
        '<div class="sched-hd">' + st + ' <b>' + (j.name || "") + '</b>' + sc + '</div>' +
        // 暂停中的任务别再显示「下次 xx」—— 会让人以为还会到点跑。
        // （调度器 scheduler._loop 里 `if not j.get("enabled"): continue` 确实会跳过，
        //   所以这里如实写「已暂停」，和实际行为一致。）
        '<div class="sched-meta">' +
        (j.enabled
          ? ((j.period || "") + ' · 下次 ' + (j.next_human || "-"))
          : ((j.period || "") + ' · 已暂停，不会自动跑')) +
        ' · ' + last + '</div>' +
        (j.channel_hint ? '<div class="sched-meta">上次用：' + j.channel_hint + '</div>' : '') +
        prev +
        '<div class="sched-acts">' + acts + '</div></div>';
    }

    const EMPTY_HTML = '<div class="hint" style="padding:6px 10px">还没有定时任务。' +
      '点下面的「＋ 新建任务」，或者直接在对话里说「每天早上九点帮我总结XX」。</div>';

    // ★ 2026-11-15 用户要求：「自检和反思那些不要归类在自动化任务里，另外分一个类」。
    // 后端 list_jobs 给了 builtin 字段（kind 非空即内置任务），这里按它分两组。
    // 2026-11-15 用户要求「自检和反思这些不能删除，只能暂停」——
    // 内置那组只渲染「暂停 / 启用」，不渲染删除；后端 remove() 也会拒绝。
    function groupHtml(jobs, compact, runningId) {
      const mine = jobs.filter((j) => !j.builtin);
      const inner = jobs.filter((j) => j.builtin);
      let h = "";
      if (mine.length) {
        h += '<div class="sched-group"><span>我的任务</span>' +
             '<i>' + mine.length + '</i></div>' +
             mine.map((j) => itemHtml(j, compact, runningId)).join("");
      }
      if (inner.length) {
        h += '<div class="sched-group inner"><span>智能体自检与反思</span>' +
             '<i>' + inner.length + '</i></div>' +
             inner.map((j) => itemHtml(j, compact, runningId)).join("");
      }
      return h;
    }

    function paint(jobs, runningId) {
      if (badge) badge.textContent = String(jobs.length);
      if (!jobs.length) {
        if (list) list.innerHTML = EMPTY_HTML;
        if (sideList) sideList.innerHTML = EMPTY_HTML;
        return;
      }
      if (list) list.innerHTML = groupHtml(jobs, false, runningId);
      if (sideList) sideList.innerHTML = groupHtml(jobs, true, runningId);
    }

    async function load() {
      try {
        const d = await (await fetch("/api/schedule")).json();
        const jobs = d.jobs || [];
        lastJobs = jobs;
        const runningId = (d.status || {}).running || "";
        // 检索状态下不要覆盖结果 —— 否则每 15 秒一次的轮询会把检索结果冲掉
        if (!searching) paint(jobs, runningId);
        else if (badge) badge.textContent = String(jobs.length);
      } catch (e) { /* ignore */ }
    }

    // ---------- 检索（用户要求：「定时任务内容也要支持检索，最好向量化提高召回率」）----------
    // 后端 /api/schedule/search 用 embed.py 的语义向量 + 字符 bigram 覆盖率混合打分，
    // 返回的 backend 字段如实说明这次走的是"向量+关键词"还是"仅关键词"，
    // 界面照实标注，不假装一直在用向量。
    let searchTimer = 0;
    function setNote(t) {
      if (!sideNote) return;
      sideNote.hidden = !t;
      sideNote.textContent = t || "";
    }
    async function doSearch() {
      if (!searchIn) return;
      const q = (searchIn.value || "").trim();
      if (searchClear) searchClear.hidden = !q;
      if (!q) {
        searching = false;
        setNote("");
        paint(lastJobs);
        return;
      }
      searching = true;
      setNote("检索中…");
      try {
        const d = await (await fetch("/api/schedule/search?q=" +
          encodeURIComponent(q))).json();
        if (!d.ok) { setNote("检索失败：" + (d.error || "")); return; }
        const items = d.items || [];
        const bk = d.backend === "vector+keyword" ? "语义向量 + 关键词"
                 : d.backend === "keyword" ? "仅关键词（向量后端不可用）"
                 : "全部";
        setNote("命中 " + items.length + " 条 · " + bk);
        paint(items);
      } catch (e) {
        setNote("检索失败：" + e.message);
      }
    }
    if (searchIn) {
      searchIn.addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(doSearch, 320);   // 打字防抖，别每敲一个字打一次后端
      });
      searchIn.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { clearTimeout(searchTimer); doSearch(); }
      });
    }
    if (searchClear) {
      searchClear.onclick = () => { searchIn.value = ""; doSearch(); };
    }

    const onAct = async (ev) => {
      const b = ev.target.closest("button[data-act]");
      if (!b) return;
      const box = b.closest(".sched-item");
      const id = box.dataset.id;
      const act = b.dataset.act;
      b.disabled = true;
      try {
        if (act === "result") {
          const nm = (box.querySelector(".sched-hd b") || {}).textContent || "";
          b.disabled = false;
          openResult(id, nm);
          return;
        }
        if (act === "run") {
          // 2026-11-09：改成"后台跑 + 轮询"。一次要 60~120 秒，
          // 原来同步 await，浏览器早就超时了，用户看到的就是"点了没反应"。
          b.textContent = "运行中…";
          const before = await fetch("/api/schedule").then((x) => x.json())
            .then((d) => ((d.jobs || []).find((x) => x.id === id) || {}).last_run || "")
            .catch(() => "");
          const r = await (await fetch("/api/schedule/run", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id }) })).json();
          if (!r.ok) {
            showToast("没能启动：" + (r.error || ""), "err");
            b.disabled = false; b.textContent = "立即运行"; return;
          }
          if (r.busy) { showToast(r.msg || "正在跑，稍等", "warn"); b.disabled = false; return; }
          showToast("已开始运行（通常 1~2 分钟），跑完会提示", "ok");
          let n = 0;
          const timer = setInterval(async () => {
            n++;
            try {
              const d = await (await fetch("/api/schedule")).json();
              const job = (d.jobs || []).find((x) => x.id === id) || {};
              if (job.last_run && job.last_run !== before) {
                clearInterval(timer);
                const bad = String(job.last_status || "").startsWith("error");
                showToast(bad ? ("运行失败：" + job.last_status)
                              : ("跑完了，结果已写回会话：「" + (job.name || "") + "」"),
                          bad ? "err" : "ok");
                load();
                if (typeof loadSessions === "function") loadSessions();
              } else if (n >= 100) {
                clearInterval(timer);
                showToast("还在跑（可能任务较重），稍后到会话里看结果", "warn");
                load();
              }
            } catch (e) { /* 忽略单次失败 */ }
          }, 3000);
          return;                       // 别急着把按钮恢复
        } else if (act === "toggle") {
          const cur = b.textContent === "暂停";
          const r = await (await fetch("/api/schedule/toggle", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, enabled: !cur }) })).json();
          if (!r.ok) showToast("没能切换：" + (r.error || ""), "err");
          else showToast(cur ? "已暂停，不会再到点自动跑" : "已启用，会按时自动跑", "ok");
        } else if (act === "del") {
          if (!confirm("删除这个定时任务？")) { b.disabled = false; return; }
          const r = await (await fetch("/api/schedule/delete", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id }) })).json();
          // ★ 内置任务后端会拒绝（ok:false + builtin:true），必须把原因说出来，
          //   否则用户点了删除没反应，会以为界面卡了。
          if (!r.ok) showToast(r.error || "删除失败", r.builtin ? "warn" : "err");
          else showToast("已删除", "ok");
        }
      } catch (e) { showToast("操作失败：" + e.message, "err"); }
      b.disabled = false;
      load();
    };

    // 侧栏和弹窗是两个独立容器，但按钮语义完全一样 —— 绑同一个处理器
    if (list) list.onclick = onAct;
    if (sideList) sideList.onclick = onAct;

    // ---------- 侧栏入口：⤢ 打开大窗口 / ＋ 新建任务 ----------
    const autoWinBtn = document.querySelector("#autoWinBtn");
    if (autoWinBtn) autoWinBtn.onclick = () => openFloat(true);
    const autoNewBtn = document.querySelector("#autoNewBtn");
    if (autoNewBtn) {
      autoNewBtn.onclick = () => {
        openFloat(true);
        const det = document.querySelector(".sched-new");
        if (det) det.open = true;
        setTimeout(() => {
          const p = document.querySelector("#schedPrompt");
          if (p) p.focus();
        }, 140);
      };
    }

    const addBtn = document.querySelector("#schedAdd");
    if (addBtn) {
      addBtn.onclick = async () => {
        const name = (document.querySelector("#schedName").value || "").trim();
        const prompt = (document.querySelector("#schedPrompt").value || "").trim();
        if (!prompt) { showToast("先写清楚到点要做什么", "warn"); return; }
        const daily = (typeSel.value === "daily");
        const body2 = {
          name: name || prompt.slice(0, 16),
          prompt,
          session: (typeof sessionId !== "undefined" ? sessionId : ""),
          model: (document.querySelector("#schedModel") || {}).value || "",
        };
        if (daily) {
          body2.at_time = ((hourSel && hourSel.value) || "09") + ":" +
                          ((minSel && minSel.value) || "00");
        } else {
          body2.every_minutes = parseInt(everyIn.value || "60", 10) || 60;
        }
        addBtn.disabled = true;
        try {
          const r = await (await fetch("/api/schedule", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body2) })).json();
          if (r.ok) {
            showToast("已添加定时任务", "ok");
            document.querySelector("#schedName").value = "";
            document.querySelector("#schedPrompt").value = "";
            load();
          } else showToast(r.error || "添加失败", "err");
        } catch (e) { showToast("添加失败：" + e.message, "err"); }
        addBtn.disabled = false;
      };
    }

    load();
    setInterval(load, 15000);
  })();

  // ================== 服务器是否已配好 Key（2026-11-09）==================
  // 服务器版把 Key 放在 /etc/multimodal.env 里 —— 浏览器就不用再填一次。
  (() => {
    fetch("/api/ds/env").then((r) => r.json()).then((d) => {
      window.__dsEnv = !!(d && d.has_key);
      if (window.__dsEnv) {
        const b = document.querySelector("#dsKeyBtn");
        if (b) { b.textContent = "🔑 已配置"; b.title = "服务器环境变量里已有 Key，本机不用再填"; }
      }
    }).catch(() => {});
  })();

  // ================== Key 状态探针（2026-11-08）==================
  // 只上报"有没有 Key"这个布尔值，**不上报 Key 本身**。
  // 用途：用户说"我明明填了"，服务端就能确认浏览器里到底有没有。
  (() => {
    const report = () => fetch("/api/ds/seen", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ has_key: !!localStorage.getItem("ds_api_key") }),
    }).catch(() => {});
    report();
    window.addEventListener("focus", report);
  })();

  // ================== 顶栏：性能档位 / 上下文（2026-11-08）==================
  // 用户反馈：这俩是日常聊天就要调的东西，不该藏在「🛠 自开发」面板里 —— 挪到顶栏。
  // 控件由本脚本插到 #selfDevBtn 前面（index.html 不动），面板里那份已删除，不留重复控件。
  (() => {
    const bar = document.querySelector(".tools-bar");
    const anchor = document.querySelector("#selfDevBtn");
    if (!bar || !anchor) return;
    const sel = document.createElement("select");
    sel.id = "perfSelect";
    sel.className = "pill pill-select";
    sel.title = "性能档位：决定默认的输出上限与上下文长度";
    const ctxBtn = document.createElement("button");
    ctxBtn.type = "button";
    ctxBtn.id = "perfCtxBtn";
    ctxBtn.className = "pill pill-btn";
    ctxBtn.title = "手动指定上下文长度（越大越能装长内容，但更吃显存、更慢）";
    ctxBtn.textContent = "⚙ 上下文 —";
    bar.insertBefore(sel, anchor);
    bar.insertBefore(ctxBtn, anchor);

    let last = null, panel = null, cloudCap = null;   // 云模型的真实能力（1M/393k）
    const show = (v, override) => v + (override > 0 ? "（自定义）" : "（跟随档位）");
    const paint = (d) => {
      last = d;
      sel.innerHTML = (d.profiles || []).map((x) => '<option value="' + x.id + '">' + x.name + "</option>").join("");
      if (d.profile) sel.value = d.profile;
      ctxBtn.textContent = "⚙ 上下文 " + Math.round(Number(d.num_ctx || 0) / 1024) + "k";
      // 自动读取到的模型上限，直接写在按钮 title 里（用户要求：先探测再给选项）
      try {
        const det = d.detected || {};
        if (det.model) {
          ctxBtn.title = "当前模型 " + det.model + "：" + Math.round((det.max_ctx || 0) / 1024)
            + "k 上下文上限（已自动读取）· 点这里手动调";
          sel.title = "性能档位（当前 " + d.name + "，输出上限 " + d.max_tokens
            + "；模型 " + det.model + " 支持 " + Math.round((det.max_ctx || 0) / 1024) + "k）";
        }
      } catch (e) {}
      if (!panel) return;
      const r = panel.querySelector("#perfCtxRange"), now = panel.querySelector("#perfCtxNow");
      if (r) { r.min = d.min_ctx; r.max = d.max_ctx; r.value = d.num_ctx; }
      if (now) now.textContent = show(d.num_ctx, d.override);
      const br = panel.querySelector("#perfBudRange"), bn = panel.querySelector("#perfBudNow");
      if (br) {
        br.min = d.min_budget || 16384;
        br.max = d.max_budget || d.num_ctx;
        br.value = (d.ctx_budget > 0) ? Math.min(d.ctx_budget, Number(br.max)) : d.num_ctx;
      }
      if (bn) bn.textContent = (d.ctx_budget > 0)
        ? (Math.round(d.ctx_budget / 1024) + "k（自定义）")
        : ("跟随窗口（" + Math.round(Number(d.ctx_budget_eff || d.num_ctx || 0) / 1024) + "k）");
    };
    const post = async (body, okMsg) => {
      try {
        const r = await (await fetch("/api/perf", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
        if (r.ok) {
          paint(r);
          showToast(okMsg, "ok");
          // ★ 上下文长度变了 → 占用比的分母就变了，通知圆环重算
          window.dispatchEvent(new CustomEvent("perf-changed", { detail: r }));
        } else showToast(r.error || "设置失败", "warn");
      } catch (e) { showToast("设置失败：" + e.message, "warn"); }
    };
    sel.onchange = () => post({ profile: sel.value }, "性能档位 → " + sel.options[sel.selectedIndex].text);
    ctxBtn.onclick = () => {
      if (panel) { panel.remove(); panel = null; return; }
      const d = last || { num_ctx: 40960, min_ctx: 4096, max_ctx: 131072, override: 0 };
      panel = document.createElement("div");
      panel.id = "perfPanel";
      panel.style.cssText = "position:fixed;right:16px;bottom:90px;width:300px;background:#1e1e22;border:1px solid #33333c;border-radius:12px;padding:14px;z-index:99999;color:#e8e8ea;font-size:12.5px;box-shadow:0 16px 40px rgba(0,0,0,.5)";
      panel.innerHTML =
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><b>上下文长度</b>' +
          '<span id="perfCtxNow" style="color:#5aa9ff">' + show(d.num_ctx, d.override) + "</span></div>" +
        '<input id="perfCtxRange" type="range" step="1024" min="' + d.min_ctx + '" max="' + d.max_ctx + '" value="' + d.num_ctx + '" style="width:100%;accent-color:#4f8bf9">' +
        '<div style="font-size:11px;color:#8a8a94;margin:6px 0 10px;line-height:1.6">拖动后松手才生效；「跟随档位」= 不单独指定。</div>' +
        // ★ 2026-12-25：历史预算（提示词上限）也能直接调，不再被写死
        '<div class="perf-bud-head"><b>历史预算</b><span id="perfBudNow" class="perf-bud-val"></span></div>' +
        '<input id="perfBudRange" type="range" step="1024" min="' + (d.min_budget || 16384) + '" max="' + (d.max_budget || d.num_ctx) + '" value="' + (d.ctx_budget > 0 ? d.ctx_budget : d.num_ctx) + '" style="width:100%;accent-color:#4f8bf9">' +
        '<div class="perf-bud-tip">提示词（历史 + 工具定义）的上限；「跟随窗口」= 不另设上限。</div>' +
        '<div class="perf-bud-row"><button id="perfBudFollow" type="button" class="perf-bud-btn">跟随窗口</button></div>' +
        '<div style="display:flex;gap:8px;justify-content:flex-end">' +
          '<button id="perfCtxFollow" type="button" style="padding:5px 10px;border-radius:8px;border:1px solid #3a4353;background:transparent;color:#9ad0ff;cursor:pointer">跟随档位</button>' +
          '<button id="perfCtxClose" type="button" style="padding:5px 10px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer">关闭</button>' +
        "</div>";
      document.body.appendChild(panel);
      const r = panel.querySelector("#perfCtxRange"), now = panel.querySelector("#perfCtxNow");
      r.oninput = () => { now.textContent = r.value + "（自定义）"; };   // 拖动只改文字
      r.onchange = () => post({ num_ctx: parseInt(r.value, 10) }, "上下文 → " + r.value);   // 松手才 POST
      panel.querySelector("#perfCtxFollow").onclick = () => post({ num_ctx: 0 }, "上下文 → 跟随档位");
      const br2 = panel.querySelector("#perfBudRange"), bn2 = panel.querySelector("#perfBudNow");
      if (br2) {
        br2.oninput = () => { bn2.textContent = Math.round(br2.value / 1024) + "k（自定义）"; };
        br2.onchange = () => post({ ctx_budget: parseInt(br2.value, 10) }, "历史预算 → " + Math.round(br2.value / 1024) + "k");
      }
      const bf = panel.querySelector("#perfBudFollow");
      if (bf) bf.onclick = () => post({ ctx_budget: 0 }, "历史预算 → 跟随窗口");
      panel.querySelector("#perfCtxClose").onclick = () => { panel.remove(); panel = null; };
    };
    (async () => {
      try { paint(await (await fetch("/api/perf")).json()); } catch (e) { /* 占位 */ }
      // ★ 再读一次**云模型**的真实参数（用户：V4.1 是 1M，别写死 128k）
      try {
        const key = localStorage.getItem("ds_api_key") || "";
        if (!key) return;
        const c = await (await fetch("/api/perf/cloud", {
          method: "POST", headers: { "X-DeepSeek-Key": key } })).json();
        if (!c.ok || !(c.models || []).length) return;
        const m = c.models.find((x) => x.id === "deepseek-flash") || c.models[0];
        cloudCap = m;
        if (last) {
          last.max_ctx = Math.max(Number(last.max_ctx || 0), Number(m.context_window || 0));
          last.max_out = Number(m.max_output_tokens || 0);
          last.cloud = m;
          ctxBtn.title = "云模型 " + (m.name || m.id) + "：上下文 "
            + Math.round((m.context_window || 0) / 1024) + "k、输出上限 "
            + Math.round((m.max_output_tokens || 0) / 1024) + "k（已自动读取）"
            + (m.modalities && m.modalities.indexOf("image") >= 0 ? " · 支持图片输入" : "");
          paint(last);
        }
      } catch (e) { /* 读不到就按本地能力 */ }
    })();
  })();

  // ================== 顶栏：完全访问开关（2026-11-08）==================
  // 用户要求：这不是"只在自开发里用"的开关 —— 日常让模型改后端/写文件也要它，
  // 所以放在顶栏，和 🛠 面板里那个读同一个后端状态（两边都能开关）。
  (() => {
    const bar = document.querySelector(".tools-bar");
    const anchor = document.querySelector("#selfDevBtn");
    if (!bar || !anchor) return;
    const b = document.createElement("button");
    b.type = "button";
    b.id = "fullAccessBtn";
    b.className = "pill pill-btn";
    b.title = "完全访问：允许模型改写 backend/ 等核心代码（关着只能改 frontend/ 与新建文件）";
    bar.insertBefore(b, anchor);
    let on = false;
    const paint = () => {
      b.textContent = on ? "🔓 完全访问·开" : "🔓 完全访问·关";
      b.style.color = on ? "#f0b34a" : "";
      b.style.borderColor = on ? "#7a5a20" : "";
    };
    const load = async () => {
      try { on = !!(await (await fetch("/api/selfdev/fullaccess")).json()).on; } catch (e) {}
      paint();
    };
    load();
    b.onclick = async () => {
      const tip = on
        ? "关闭后模型只能改 frontend/，改 backend/ 会被拒绝。确定关闭？"
        : "打开后模型可以改写后端核心代码（backend/），改坏了应用可能起不来。确定打开？";
      if (!confirm(tip)) return;
      b.disabled = true;
      try {
        const r = await (await fetch("/api/selfdev/fullaccess", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ on: !on }) })).json();
        if (r.ok) { on = !!r.on; paint(); showToast(r.msg || "已切换", "ok"); }
        else showToast("切换失败", "err");
      } catch (e) { showToast("切换失败：" + e.message, "err"); }
      b.disabled = false;
    };
    window.addEventListener("focus", load);
  })();

  // 服务器版锁定自开发 → 把 🛠 / 🔓 两个入口都藏起来（2026-11-09）
  (async () => {
    try {
      const d = await (await fetch("/api/selfdev/status")).json();
      if (d && d.locked) {
        ["#selfDevBtn", "#fullAccessBtn"].forEach((sel) => {
          const el = document.querySelector(sel);
          if (el) el.style.display = "none";
        });
        window.__selfdevLocked = true;
      }
    } catch (e) { /* 忽略 */ }
  })();

  // ================== 自开发面板（2026-11-08）==================
  // 用户要求：① 回撤要收进「🛠 自开发」里，点开才出现；
  //          ② 每个版本要标明**更新内容 + 日期**；
  //          ③ 回撤能力本身必须活到最后（不能因为某次自我迭代出错就退不回去）。
  // 第 ③ 点靠后端：备份镜像到项目外 + 独立 restore.py（应用起不来也能跑）。
  (() => {
    const btn = document.querySelector("#selfDevBtn");
    if (!btn) return;
    let on = false;

    const paint = () => {
      btn.classList.toggle("on", on);
      btn.textContent = on ? "🛠 自开发·开" : "🛠 自开发";
    };
    (async () => {
      try {
        const d = await (await fetch("/api/selfdev/status")).json();
        on = !!d.enabled;
        paint();
      } catch (e) { /* ignore */ }
    })();

    const fmtRel = (rel) => String(rel || "").split("/").pop();

    btn.addEventListener("click", async () => {
      let st = { enabled: on, mirror: "" };
      let hist = { batches: [], restore: "" };
      let vst = { ok: false };
      let vlist = { ok: false, items: [] };
      try {
        st = await (await fetch("/api/selfdev/status")).json();
        hist = await (await fetch("/api/selfdev/backups")).json();
        on = !!st.enabled;
        paint();
      } catch (e) { /* ignore */ }
      try { vst = await (await fetch("/api/version/status")).json(); } catch (e) { /* ignore */ }
      try { vlist = await (await fetch("/api/version/list?limit=30")).json(); } catch (e) { /* ignore */ }

      const mask = document.createElement("div");
      mask.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:99999;display:flex;align-items:center;justify-content:center;padding:16px";
      mask.innerHTML = [
        '<div style="background:#1e1e22;color:#e8e8ea;border-radius:14px;padding:20px 22px;width:min(640px,96vw);max-height:86vh;overflow:auto;box-shadow:0 20px 60px rgba(0,0,0,.55)">',
        '  <h3 style="margin:0 0 10px;font-size:16px">🛠 自开发</h3>',
        '  <div style="display:flex;align-items:center;gap:12px;padding:10px 12px;border:1px solid #2f3a4a;border-radius:10px;background:rgba(30,34,42,.6)">',
        '    <div style="flex:1;min-width:0">',
        '      <div style="font-size:13px">状态：<b id="sdState"></b></div>',
        '      <div style="font-size:11.5px;color:#8f8f99;margin-top:3px;line-height:1.6">',
        '        打开后模型能读写本应用源码并重启自己。改坏了用下面的历史回撤。</div>',
        '    </div>',
        '    <button id="sdToggle" style="flex:0 0 auto;padding:7px 14px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer"></button>',
        '    <button id="sdDemo" type="button" title="用顶栏选定的代码模型真跑一次写文件，验证自我迭代能力（只写 dev_note.md，不碰源码）" style="flex:0 0 auto;padding:7px 12px;border-radius:8px;border:1px solid #2a4a6a;background:transparent;color:#5aa9ff;cursor:pointer;white-space:nowrap">🧪 试一次迭代</button>',
        '    <button id="sdFull" type="button" title="完全访问：允许模型改写 backend/ 核心代码（风险自负）" style="flex:0 0 auto;padding:7px 12px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#9a9aa2;cursor:pointer;white-space:nowrap">🔓 完全访问·关</button>',
        '  </div>',
        '  <div id="sdVerBar" style="display:flex;align-items:center;gap:8px;margin-top:10px;padding:8px 12px;border:1px solid #2f3a4a;border-radius:10px;background:rgba(26,30,38,.65)">',
        '    <span id="sdVerTxt" style="flex:1;min-width:0;font-size:12px;color:#cfd6e2;line-height:1.6">当前版本：读取中…</span>',
        '    <button id="sdUndo" type="button" style="display:none;flex:0 0 auto;padding:6px 10px;border-radius:7px;border:1px solid #4a5a3a;background:transparent;color:#9fd88f;cursor:pointer;font-size:12px;white-space:nowrap">↩ 撤销上次回撤</button>',
        '  </div>',
        '  <div id="sdRescue"></div>',
        '  <div style="font-size:12.5px;color:#9a9aa2;margin:16px 0 6px">版本历史（git 快照，脚本直改也记；点「回滚」整批还原）<br><span style="color:#7f8794">快照是「改完之后」才打的 —— 撤销最近一次改动要选再上一版</span></div>',
        '  <div id="sdHist"></div>',
        '  <div id="sdMsg" style="font-size:12.5px;min-height:18px;color:#f0b34a;margin-top:8px"></div>',
        '  <div id="sdFoot" style="font-size:11px;color:#6f7787;line-height:1.7;margin-top:10px;border-top:1px solid #2a323e;padding-top:8px;word-break:break-all"></div>',
        '  <div style="display:flex;justify-content:flex-end;margin-top:10px">',
        '    <button id="sdClose" style="padding:7px 16px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer">关闭</button>',
        '  </div>',
        '</div>',
      ].join("\n");
      document.body.appendChild(mask);

      const close = () => mask.remove();
      const stateEl = mask.querySelector("#sdState");
      const tgEl = mask.querySelector("#sdToggle");
      const list = mask.querySelector("#sdHist");
      const msg = mask.querySelector("#sdMsg");
      const verTxt = mask.querySelector("#sdVerTxt");
      const undoBtn = mask.querySelector("#sdUndo");
      const say = (t, c) => { msg.style.color = c || "#f0b34a"; msg.textContent = t; };

      // ---- 全栈快照（崩溃救急）：在前端就能回滚，不用去桌面双击脚本 ----
      const rbox = mask.querySelector("#sdRescue");
      let rlist = { ok: false, items: [] };
      try { rlist = await (await fetch("/api/rescue/snapshots", { cache: "no-store" })).json(); } catch (e) { /* ignore */ }
      const rpaint = (d) => {
        if (!rbox) return;
        const items = (d && d.items) || [];
        const mb = (n) => ((n || 0) / 1048576).toFixed(1) + " MB";
        // 手动快照必须全部露出（是用户亲手存的，被截掉就等于没有）；其余按时间取前 6 个
        const manSet = new Set(items.filter((s) => s.man).map((s) => s.name));
        // 迭代前自动版本可能有 30 个，全列出来会把启动快照挤掉 —— 只露最近 5 个
        const itSet = new Set(items.filter((s) => s.iter).slice(0, 5).map((s) => s.name));
        const restSet = new Set(items.filter((s) => !s.man && !s.iter).slice(0, 6).map((s) => s.name));
        const show = items.filter((s) => manSet.has(s.name) || itSet.has(s.name) || restSet.has(s.name));
        rbox.innerHTML = [
          '<div style="font-size:12.5px;color:#9a9aa2;margin:16px 0 6px">全栈快照（源码 + data 状态；程序崩了也能用，点「回滚」整批还原）</div>',
          '<div style="max-height:260px;overflow:auto">',
          show.length ? show.map((s) => {
            // bad_ 快照是「回滚前自动备份」，内容是当时正在跑的代码，不是坏代码；
            // 标成灰色「回滚前备份」，避免被误读成代码坏了。它的 tag 也是「回滚前状态」，不再重复显示。
            const st = s.bad ? '<span style="color:#9a9aa2">回滚前备份</span>'
              : ((s.iter ? '<span style="color:#a78bfa" title="自我迭代动手前自动建的全栈版本">⚡迭代前</span> · ' : '')
                + (s.healthy ? '<span style="color:#7bd88f">健康</span>' : '<span style="color:#9a9aa2">未知</span>'));
            const nm = s.bad ? ''
              : ((s.man ? '<span style="color:#7fb8f0">📌 ' : '') + (s.tag || s.name) + (s.man ? '</span>' : ''));
            return '<div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid #262a32;font-size:12px">'
              + '<span style="flex:1;min-width:0;word-break:break-all">' + s.mtime_str + ' · '
              + nm + (nm ? ' · ' : '') + st + ' · ' + mb(s.size)
              + (s.app_exe ? ' · <span style="color:#c9a86a" title="这份快照含应用 exe（后端编译在里面），回滚时会连 exe 一起换回">含 exe</span>' : '')
              + '</span>'
              + '<button data-rsnap="' + s.name + '" style="flex:0 0 auto;padding:4px 10px;border-radius:6px;border:1px solid #4a3a3a;background:transparent;color:#e0a0a0;cursor:pointer;font-size:12px">回滚</button>'
              + '</div>';
          }).join("")
            : '<div style="font-size:12px;color:#6f7787;padding:4px 0">还没有快照（点下面「立即快照」建一个）</div>',
          '</div>',
          '<div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">',
          '  <button id="sdRSnap" style="padding:5px 12px;border-radius:7px;border:1px solid #2f3a4a;background:transparent;color:#5aa9ff;cursor:pointer;font-size:12px">＋ 立即快照</button>',
          '  <button id="sdRAuto" style="padding:5px 12px;border-radius:7px;border:1px solid #4a3a3a;background:transparent;color:#e0a0a0;cursor:pointer;font-size:12px">⟲ 自动回滚到最近健康版</button>',
          '</div>',
        ].join("");
      };
      rpaint(rlist);

      const rdo = async (btn, body, url, label) => {
        if (btn) { btn.disabled = true; btn.textContent = label; }
        try {
          const r = await (await fetch(url, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body || {}) })).json();
          if (r && r.ok) {
            // exe 被占用（应用正在运行）时不能自动重启：_swap_exe.bat 要等应用退出
            // 之后才换 exe，这时候重启只会把时机搅乱。提示用户关掉应用即可。
            const _ex = r.exe || null;
            if (_ex && _ex.reason === "pending") {
              say("✅ " + (r.msg || "完成"), "#7bd88f");
              if (btn) { btn.disabled = false; btn.textContent = "回滚"; }
              return;
            }
            if (r.partial) {
              say("⚠️ " + (r.msg || "部分完成"), "#e0a06a");
              if (window.__restartAppNow) { setTimeout(() => window.__restartAppNow(), 600); return; }
            } else {
              say("✅ " + (r.msg || "完成") + "，正在自动重启…", "#7bd88f");
              if (window.__restartAppNow) { setTimeout(() => window.__restartAppNow(), 600); return; }
            }
          } else {
            say("❌ " + ((r && r.error) || "失败"), "#e06c6c");
          }
        } catch (e) { say("❌ " + e.message, "#e06c6c"); }
        if (btn) { btn.disabled = false; btn.textContent = "回滚"; }
      };

      if (rbox) rbox.addEventListener("click", async (ev) => {
        const rb = ev.target.closest("button[data-rsnap]");
        if (rb) {
          const n = rb.dataset.rsnap;
          if (!confirm("回滚到快照 " + n + " 吗？\n\n· 回滚前会先把当前状态存一份（可再退回）\n· 源码和 data 状态会一起还原\n· 点「确定」后立刻回滚 → 自动重启（会短暂断开）")) return;
          await rdo(rb, { snap: n }, "/api/rescue/rollback", "回滚中…");
          return;
        }
        const ra = ev.target.closest("#sdRAuto");
        if (ra) {
          if (!confirm("自动回滚到最近一个「健康」快照吗？\n\n会逐个往前试，直到代码能正常启动。\n点「确定」后立刻回滚 → 自动重启。")) return;
          await rdo(ra, { snap: "" }, "/api/rescue/rollback", "回滚中…");
          return;
        }
        const rs = ev.target.closest("#sdRSnap");
        if (rs) {
          const tag = prompt("给这个快照起个名字（以后好认）：\n\n例如「改回滚前」「登录修好了」\n留空就用默认名", "改代码前");
          if (tag === null) return;   // 点了「取消」，什么都不做
          rs.disabled = true; rs.textContent = "快照中…";
          try {
            const r = await (await fetch("/api/rescue/snapshot", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ message: (tag || "").trim() || "手动快照" }) })).json();
            if (r && r.ok) {
              say("✅ " + (r.msg || "快照完成"), "#7bd88f");
              try { rlist = await (await fetch("/api/rescue/snapshots", { cache: "no-store" })).json(); } catch (e) {}
              rpaint(rlist);
            } else say("❌ " + ((r && r.error) || "快照失败"), "#e06c6c");
          } catch (e) { say("❌ " + e.message, "#e06c6c"); }
          const b2 = rbox.querySelector("#sdRSnap");
          if (b2) { b2.disabled = false; b2.textContent = "＋ 立即快照"; }
        }
      });

      const applyState = () => {
        stateEl.textContent = on ? "已开启" : "已关闭";
        stateEl.style.color = on ? "#7bd88f" : "#9a9aa2";
        tgEl.textContent = on ? "关闭自开发" : "打开自开发";
      };
      applyState();


      // ---- 用当前代码模型真跑一次迭代（只写 dev_note.md，零风险）----
      const demoBtn = mask.querySelector("#sdDemo");
      // ---- 完全访问开关（后端接口已就绪）----
      const faBtn = mask.querySelector("#sdFull");
      let faOn = false;
      const faPaint = () => {
        faBtn.textContent = faOn ? "🔓 完全访问·开" : "🔓 完全访问·关";
        faBtn.style.color = faOn ? "#f0b34a" : "#9a9aa2";
        faBtn.style.borderColor = faOn ? "#7a5a20" : "#3a3a42";
      };
      const toast = (m, k) => {
        try {
          if (typeof showToast === "function") showToast(m, k || "ok");
          else if (window.showToast) window.showToast(m, k || "ok");
        } catch (e) {}
      };
      (async () => {
        try { const d = await (await fetch("/api/selfdev/fullaccess")).json(); faOn = !!d.on; }
        catch (e) { /* ignore */ }
        faPaint();
      })();
      faBtn.onclick = async () => {
        const tip = faOn
          ? "关闭「完全访问」后，模型只能改 frontend/，改 backend/ 会被拒绝。\n\n确定关闭吗？"
          : "打开「完全访问」＝允许模型改写后端核心代码（backend/），改坏了应用可能起不来。\n\n风险自负，确定打开吗？";
        if (!confirm(tip)) return;
        faBtn.disabled = true;
        try {
          const r = await (await fetch("/api/selfdev/fullaccess", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ on: !faOn }) })).json();
          if (r.ok) {
            faOn = !!r.on; faPaint();
            toast(r.msg || (faOn ? "完全访问已开启" : "完全访问已关闭"));
          } else toast("切换失败", "err");
        } catch (e) { toast("切换失败：" + e.message, "err"); }
        faBtn.disabled = false;
      };
      if (demoBtn) demoBtn.onclick = async () => {
        demoBtn.disabled = true;
        demoBtn.textContent = "迭代中…";
        try {
          const r = await (await fetch("/api/selfdev/demo", {
            method: "POST",
            headers: { "X-DeepSeek-Key": localStorage.getItem("ds_api_key") || "" },
          })).json();
          if (r.ok) {
            say("✅ 迭代成功｜模型：" + r.who + "｜写入 " + r.rel
                + "（" + r.chars + " 字）\n" + (r.preview || "").slice(0, 120),
                "#7bd88f");
            demoBtn.textContent = "🧪 再试一次";
          } else {
            say("❌ 迭代失败｜模型：" + (r.who || "?") + "｜" + (r.error || ""), "#e06c6c");
            demoBtn.textContent = "🧪 试一次迭代";
          }
        } catch (e) {
          say("❌ " + e.message, "#e06c6c");
          demoBtn.textContent = "🧪 试一次迭代";
        }
        demoBtn.disabled = false;
      };

      tgEl.onclick = async () => {
        if (!on) {
          if (!confirm(
            "打开「自开发」后，模型将能够：\n" +
            "· 读/改本应用的源码（backend/、frontend/）\n" +
            "· 重启应用让改动生效\n\n" +
            "⚠️ 每次改动前都会自动备份（本机 + 项目外各一份），改坏了可以回撤。\n\n确定打开吗？"
          )) return;
        }
        try {
          const r = await (await fetch("/api/selfdev/toggle", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ on: !on }) })).json();
          if (r.ok) {
            on = !!r.enabled;
            applyState();
            paint();
            say(r.msg || "", on ? "#7bd88f" : "#9a9aa2");
          } else say("切换失败", "#e06c6c");
        } catch (e) { say("切换失败：" + e.message, "#e06c6c"); }
      };

      // ---- 版本历史：读 git 快照（2026-11-10 改）----
      // 旧版读的是 selfdev 改动日志，只记「用 selfdev 工具改的」；
      // 用脚本直接写文件（run_python）的改动完全记不到 —— 用户发现「最近几次没更新」。
      // git 快照不挑工具，任何改动在重启前都会被提交，所以改成读 git。
      const btnStyle = "flex:0 0 auto;padding:5px 10px;border-radius:7px;background:transparent;cursor:pointer;font-size:12px";
      const verPaint = () => {
        const run = (vst && vst.running) || {};
        const cur = (vst && vst.current) || {};
        let txt;
        if (!run.ok) {
          txt = "当前版本：读不到（" + ((vst && vst.error) || "git 不可用") + "）";
          verTxt.style.color = "#e0a0a0";
        } else {
          txt = "当前正在用：v" + (vst.total || "?") + " · " + (run.hash || "-")
            + (run.boot_at ? "（" + String(run.boot_at).slice(5, 16) + " 启动）" : "");
          txt += cur.dirty ? " · 有 " + cur.dirty + " 处未提交改动（重启前自动存快照）" : " · 工作区干净";
          // ★ 2026-11-15：一个任务一个版本 —— 让它看得见"本任务攒了几处、还没合并"
          const _tk = vst && vst.task;
          if (_tk && _tk.active) {
            txt += " · 本任务已改 " + (_tk.files || 0) + " 个文件（" + (_tk.steps || 0) +
                   " 步），**任务结束时合并成一个版本**";
          }
          verTxt.style.color = "#cfd6e2";
        }
        verTxt.textContent = txt;
        const u = vst && vst.undo;
        undoBtn.style.display = (u && u.ok) ? "" : "none";
        if (u && u.ok) undoBtn.title = "回到回滚前（" + String(u.undo.restore_hash || "").slice(0, 7) + "）";
      };
      const render = (data) => {
        const bs = (data && data.items) || [];
        if (!bs.length) {
          list.innerHTML = '<div style="font-size:12.5px;color:#8f8f99;padding:6px 0">还没有版本。模型改过一次源码、重启后，这里就会出现。</div>';
          return;
        }
        list.innerHTML = bs.map((b) => {
          const h = b.hash;
          // ★ 2026-11-15：任务被中断 / 失败时提交的版本带「（未完成）」，显示成灰色
          const _bad = /未完成/.test(b.subject || "");
          return '<div style="display:flex;gap:10px;align-items:flex-start;padding:9px 0;border-top:1px solid #2a2a31' +
            (_bad ? ";opacity:.6" : "") + '">' +
            '<div style="flex:1;min-width:0">' +
            '<div style="font-size:12.5px;color:' + (_bad ? "#9a9aa2" : "#cfd6e2") + '">' +
            (b.subject || "（没有说明）") + '</div>' +
            '<div style="font-size:11.5px;color:#828b99;margin-top:3px;line-height:1.6">' +
            '<span style="font-family:ui-monospace,monospace">' + h + '</span> · ' + (b.time || '') +
            ' · ' + (b.files || 0) + ' 个文件' +
            (b.same ? ' <span style="color:#8a92a0;border:1px solid #3a4150;border-radius:5px;padding:0 5px;margin-left:4px">＝当前代码，回滚无变化</span>' : '') +
            '</div>' +
            '</div>' +
            '<button data-hash="' + h + '"' + (b.same ? ' disabled title="这一版和当前代码完全一样，回滚也不会有变化"' : '') + ' style="' + btnStyle + ';border:1px solid #4a3a3a;color:#e0a0a0' + (b.same ? ';opacity:.4;cursor:not-allowed' : '') + '">回滚</button>' +
            '<button data-detail="' + h + '" style="' + btnStyle + ';border:1px solid #3a4a5a;color:#8ab6e0">看改动</button>' +
            '</div>' +
            '<div class="sd-batch-diff" data-for="' + h + '" hidden></div>';
        }).join("");
      };
      verPaint();
      render(vlist);

      // 「撤销上次回撤」：回到回滚前那一刻（后端回滚时会再存一个还原点，可反复）
      undoBtn.onclick = async () => {
        if (!confirm("确定撤销上一次回滚、把代码恢复到回滚前吗？\n\n点「确定」后：立刻恢复 → 自动重启应用（会短暂断开一下）")) return;
        undoBtn.disabled = true;
        undoBtn.textContent = "撤销中…";
        try {
          const r = await (await fetch("/api/version/undo", { method: "POST" })).json();
          say(r.ok ? "✅ " + (r.msg || "已撤销回滚") : "❌ " + (r.error || "撤销失败"),
              r.ok ? "#7bd88f" : "#e06c6c");
          if (r.ok) {
            try { vst = await (await fetch("/api/version/status")).json(); } catch (e) {}
            try { vlist = await (await fetch("/api/version/list?limit=30")).json(); } catch (e) {}
            verPaint(); render(vlist);
            if (window.__restartAppNow) setTimeout(() => window.__restartAppNow(), 500);
          }
        } catch (e) { say("❌ " + e.message, "#e06c6c"); }
        undoBtn.disabled = false;
        undoBtn.textContent = "↩ 撤销上次回撤";
      };

      list.onclick = async (ev) => {
        // ---- 精细退回：回到任务内某一步之前（2026-11-15）----
        const sb = ev.target.closest("button[data-step]");
        if (sb) {
          const h = sb.dataset.stephash;
          const i = parseInt(sb.dataset.step, 10);
          if (!confirm("把这一步之前的代码退回来吗？\n\n· 用那一步的备份还原对应文件\n"
            + "· 会生成一个新版本（可再退回）\n· 重启应用后生效")) return;
          sb.disabled = true; sb.textContent = "退回中…";
          try {
            const r = await (await fetch("/api/version/step_restore", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ hash: h, index: i }) })).json();
            say(r.ok ? "✅ " + (r.msg || "已退回") : "❌ " + (r.error || "退回失败"),
                r.ok ? "#7bd88f" : "#e06c6c");
            if (r.ok) {
              try { vst = await (await fetch("/api/version/status")).json(); } catch (e) {}
              try { vlist = await (await fetch("/api/version/list?limit=30")).json(); } catch (e) {}
              verPaint(); render(vlist);
            } else { sb.disabled = false; sb.textContent = "退回"; }
          } catch (e) {
            sb.disabled = false; sb.textContent = "退回";
            say("❌ " + e.message, "#e06c6c");
          }
          return;
        }
        // ---- git 版本：回滚 / 看改动 ----
        const rb = ev.target.closest("button[data-hash]");
        if (rb) {
          const h = rb.dataset.hash;
          if (!confirm("确定回滚到版本 " + h + " 吗？\n\n· 回滚前会自动存一个还原点，后悔可点「↩ 撤销上次回撤」\n· 点「确定」后：立刻回滚 → 自动重启应用（会短暂断开一下）")) return;
          rb.disabled = true; rb.textContent = "回滚中…";
          try {
            const r = await (await fetch("/api/version/rollback", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ hash: h }) })).json();
            if (r.ok) {
              rb.textContent = "✅ 已回滚";
              say("✅ " + (r.msg || "已回滚") + "，正在自动重启…", "#7bd88f");
              try { vst = await (await fetch("/api/version/status")).json(); } catch (e) {}
              try { vlist = await (await fetch("/api/version/list?limit=30")).json(); } catch (e) {}
              verPaint(); render(vlist);
              if (window.__restartAppNow) { setTimeout(() => window.__restartAppNow(), 500); return; }
            } else {
              rb.disabled = false; rb.textContent = "回滚";
              say("❌ " + (r.error || "回滚失败"), "#e06c6c");
            }
          } catch (e) { rb.disabled = false; rb.textContent = "回滚"; say("❌ " + e.message, "#e06c6c"); }
          return;
        }
        const dd = ev.target.closest("button[data-detail]");
        if (dd) {
          const box = list.querySelector('[data-for="' + dd.dataset.detail + '"]');
          if (!box) return;
          if (!box.hidden) { box.hidden = true; dd.textContent = "看改动"; return; }
          dd.disabled = true; dd.textContent = "读取…";
          let html = "";
          try {
            const d = await (await fetch("/api/version/detail?hash=" + encodeURIComponent(dd.dataset.detail))).json();
            if (!d.ok) html = '<div class="sd-diff-hd">读不到：' + (d.error || "") + '</div>';
            else html = (d.files || []).map((f) =>
              '<div class="sd-diff-hd">' + f.rel + ' <span style="color:#5fd08a">+' + f.added +
              '</span> <span style="color:#e07a7a">−' + f.deleted + '</span></div>').join("")
              || '<div class="sd-diff-hd">这个版本没有文件变更</div>';
            // ★ 2026-11-15：一个任务一个版本 —— 这里展开看「任务内的每一步」，
            //   并能精确退回某一步之前（版本列表上仍然只显示任务版本，不刷屏）。
            const _h = dd.dataset.detail;
            const sp = await (await fetch("/api/version/steps?hash=" + encodeURIComponent(_h))).json();
            if (sp && sp.ok && (sp.steps || []).length) {
              const esc = (s) => String(s == null ? "" : s)
                .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
                .replace(/"/g, "&quot;");
              if (sp.summary) {
                html += '<div class="sd-diff-hd" style="margin-top:8px;color:#9fb6d0">'
                  + '这次改了什么：' + esc(sp.summary) + '</div>';
              }
              html += '<div class="sd-diff-hd" style="margin-top:8px;color:#8ab6e0">'
                + '任务内的每一步（点「退回」= 回到这一步之前）</div>';
              html += sp.steps.map((s) =>
                '<div class="sd-diff-hd" style="display:flex;gap:8px;align-items:center">'
                + '<span style="flex:1;min-width:0">' + (s.i + 1) + '. ' + esc(s.act) + ' '
                + esc(s.rel) + ' <span style="color:#5fd08a">+' + (s.added || 0) + '</span> '
                + '<span style="color:#e07a7a">−' + (s.removed || 0) + '</span>'
                + (s.note ? '<span style="color:#828b99"> · ' + esc(s.note) + '</span>' : '')
                + '</span>'
                + ((s.can_restore || s.has_backup)
                   ? '<button data-step="' + s.i + '" data-stephash="' + _h + '" style="' + btnStyle
                     + ';border:1px solid #3a4a5a;color:#8ab6e0">退回</button>'
                   : '<span style="font-size:11px;color:#5a616b">无法退回</span>')
                + '</div>').join("");
            }
          } catch (e) { html = '<div class="sd-diff-hd">读取失败：' + e.message + '</div>'; }
          box.innerHTML = html;
          box.hidden = false;
          dd.disabled = false; dd.textContent = "收起改动";
          return;
        }

        const db = ev.target.closest("button[data-diff]");
        if (db) {
          const box = list.querySelector('[data-for="' + db.dataset.diff + '"]');
          if (!box) return;
          if (!box.hidden) { box.hidden = true; db.textContent = "看改动"; return; }
          db.disabled = true; db.textContent = "读取…";
          const rels = String(db.dataset.files || "").split(",").filter(Boolean);
          let html = "";
          for (const rel of rels) {
            try {
              const d = await (await fetch("/api/selfdev/diff?batch=" + encodeURIComponent(db.dataset.diff)
                + "&rel=" + encodeURIComponent(rel))).json();
              if (!d.ok) { html += '<div class="sd-diff-hd">' + rel + "（" + (d.error || "读不到") + "）</div>"; continue; }
              html += '<div class="sd-diff-hd">' + rel
                + ' <span style="color:#5fd08a">+' + d.added + '</span> <span style="color:#e07a7a">−' + d.removed + "</span></div>"
                + '<pre class="sd-pre" style="max-height:220px">' + String(d.diff || "")
                    .replace(/&/g, "&amp;").replace(/</g, "&lt;") + "</pre>";
            } catch (e) { html += '<div class="sd-diff-hd">' + rel + "（失败）</div>"; }
          }
          box.innerHTML = html || '<div class="sd-diff-hd">没有可显示的内容</div>';
          box.hidden = false;
          db.disabled = false; db.textContent = "收起改动";
          return;
        }
        const t = ev.target.closest("button[data-batch]");
        if (!t) return;
        const batch = t.dataset.batch;
        if (!confirm("确定回撤到「" + batch + "」这次改动之前吗？\n\n· 这一批改过的文件都会被还原\n· 点「确定」后：立刻回撤 → 自动重启应用（会短暂断开一下）")) return;
        t.disabled = true; t.textContent = "回撤中…";
        try {
          const r = await (await fetch("/api/selfdev/rollback_batch", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ batch: batch }) })).json();
          if (r.ok) {
            t.textContent = "✅ 已回撤";
            say("✅ " + (r.msg || "已回撤") + "，正在自动重启…", "#7bd88f");
            if (window.__restartAppNow) { setTimeout(() => window.__restartAppNow(), 500); return; }
          } else {
            t.disabled = false; t.textContent = "回撤";
            say("❌ " + (r.error || r.msg || "回撤失败"), "#e06c6c");
          }
        } catch (e) {
          t.disabled = false; t.textContent = "回撤";
          say("❌ " + e.message, "#e06c6c");
        }
      };

      // ---- 兜底说明：应用起不来时怎么退 ----
      const foot = mask.querySelector("#sdFoot");
      const mirror = hist.mirror || st.mirror || "";
      foot.innerHTML =
        "🛟 <b>最后一道保险</b>：备份同时存在项目外（" + (mirror || "本机") + "），"
        + "并附带独立脚本 restore.py。<br>"
        + "万一某次自我迭代把应用改到起不来，直接双击桌面上的 "
        + "<b>「回滚到上一版.bat」</b> 就能退回（不依赖应用本身）。";

      mask.querySelector("#sdClose").onclick = close;
      mask.addEventListener("click", (e) => { if (e.target === mask) close(); });
    });
  })();

  // ================== 绘图模型：云端 / 本地，可切换、可下载卸载（2026-11-08）==================
  // 用户要求：「可以切换生成和微改图片的模型，就像 LLM 可以切换本地和云端那样，
  //           然后图片模型也一样支持下载和卸载。」
  (() => {
    const btn = document.querySelector("#imgKeyBtn");
    const sel = document.querySelector("#imgModelSelect");
    if (!btn || !sel) return;

    let lastData = null;
    // 自动把浏览器里的 Key 同步到后端（2026-11-15 用户要求「一把 Key 多用」）：
    // 以前 Key 只在 localStorage，后端拿不到 → 每个功能都要单独配一次。
    // 这里静默补存一次，之后文生图 / 图像微改 / 数字人 / 定时任务全部共用。
    (async () => {
      try {
        const k = localStorage.getItem("img_api_key") || "";
        if (!k) return;
        const st = await (await fetch("/api/image/key/status")).json();
        if (st && st.has_key) return;
        await fetch("/api/image/key/save", { method: "POST", headers: { "X-Image-Key": k } });
      } catch (e) { /* 静默：同步失败不影响本地使用 */ }
    })();

    const paintBtn = () => {
      const has = !!localStorage.getItem("img_api_key");
      const backend = localStorage.getItem("img_backend") || "cloud";
      btn.classList.toggle("on", has || backend === "local");
      btn.title = has || backend === "local"
        ? "图片模型 / Key 已配置（点此修改）"
        : "还没配图片 API Key —— 点这里填，否则画不了图";
    };
    paintBtn();

    // ---------- 顶栏下拉：云端 + 本地（已装/未装都列出来）----------
    function renderSelect(d) {
      lastData = d;
      const backend = d.backend || "cloud";
      localStorage.setItem("img_backend", backend);
      const cur = d.cloud.model || "";
      // 以**后端配置为准**同步一次：配置里换了模型（比如在设置里改），
      // 前端 localStorage 别再拿旧名字去覆盖（否则后端改了也不生效）。
      if (cur) localStorage.setItem("img_api_model", cur);
      const _ed = d.cloud.model_edit || "";
      if (_ed) localStorage.setItem("img_api_model_edit", _ed);
      sel.innerHTML = "";
      const oc = document.createElement("option");
      oc.value = "cloud";
      oc.textContent = "☁️ 云端";
      oc.title = "云端模型：" + cur;
      sel.appendChild(oc);
      (d.local || []).forEach((m) => {
        const o = document.createElement("option");
        o.value = "local:" + m.id;
        o.textContent = (m.installed ? "💾 本地 · " : "⬇ 本地 · ") + m.name +
          (m.installed ? "" : "（未下载）");
        o.disabled = !m.installed;
        sel.appendChild(o);
      });
      // 回显当前选择
      const cfgLocal = (d.local || []).find((m) => m.current && m.role === "gen");
      if (backend === "local" && cfgLocal) sel.value = "local:" + cfgLocal.id;
      else sel.value = "cloud";
      paintBtn();
    }

    async function loadModels() {
      try {
        const d = await (await fetch("/api/image/models")).json();
        renderSelect(d);
        autoHeal(d);
        return d;
      } catch (e) { return null; }
    }

    // 自动修「503 没有可用通道」：用你浏览器里的 Key 问服务商有哪些图片模型，
    // 如果当前选的**不在清单里**，就自动切到第一个能用的（并把结果告诉你）。
    // 这是"充了钱还是 503"的唯一解法 —— 那是分组没这个模型的通道，不是余额问题。
    let _healBusy = false;
    async function autoHeal(d) {
      const key = localStorage.getItem("img_api_key") || "";
      if (!key || _healBusy) return;
      if ((d && d.backend) === "local") return;
      const cur = (d && d.cloud && d.cloud.model) || "";
      if (!cur) return;
      _healBusy = true;
      try {
        const r = await (await fetch("/api/image/discover", {
          method: "POST", headers: { "X-Image-Key": key } })).json();
        const cands = r.candidates || [];
        if (!cands.length) {
          // 清单拿到了但一个图片模型都没有 → 这是**分组权限问题**，必须让用户知道，
          // 否则他只会反复看到 503、以为充钱没生效。（每次打开只提示一次）
          if (r.ok && (r.models || []).length && !sessionStorage.getItem("img_nopic_warned")) {
            sessionStorage.setItem("img_nopic_warned", "1");
            showToast("你的图片 Key 只能用这几个模型："
                      + (r.models || []).slice(0, 3).join("、")
                      + " —— 里面没有能画图的，需要换分组/换服务商的 Key", "warn");
          }
          return;
        }
        if (cands.indexOf(cur) >= 0) return;       // 现在这个能用，不动
        const pick = cands[0];
        const sel2 = await (await fetch("/api/image/select", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ backend: "cloud", model: pick, role: "gen" }) })).json();
        if (sel2.ok) {
          localStorage.setItem("img_api_model", pick);
          showToast("原来的图片模型没有可用通道，已自动切换到 " + pick, "ok");
          const d2 = await (await fetch("/api/image/models")).json();
          renderSelect(d2);
        }
      } catch (e) { /* 静默 */ }
      finally { _healBusy = false; }
    }

    sel.onchange = async () => {
      const v = sel.value;
      try {
        if (v === "cloud") {
          const r = await (await fetch("/api/image/select", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ backend: "cloud" }) })).json();
          showToast(r.ok ? "已切到云端绘图" : (r.msg || "切换失败"), r.ok ? "ok" : "err");
        } else {
          const id = v.replace("local:", "");
          const r = await (await fetch("/api/image/select", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ backend: "local", model: id }) })).json();
          showToast(r.ok ? (r.msg || "已切到本地绘制") : (r.msg || "切换失败"),
                    r.ok ? "ok" : "err");
        }
      } catch (e) { showToast("切换失败：" + e.message, "err"); }
      loadModels();
      if (typeof refreshHealth === "function") refreshHealth();
    };

    // ---------- 🎨 面板：Key + 云端模型名 + 本地模型管理 ----------
    btn.addEventListener("click", async () => {
      const oldKey = localStorage.getItem("img_api_key") || "";
      const d = lastData || (await loadModels()) ||
        { cloud: { model: "gpt-image-2.5-flare", base: "https://xingpan.site/v1" }, local: [] };

      const mask = document.createElement("div");
      mask.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:99999;display:flex;align-items:center;justify-content:center;padding:16px";
      mask.innerHTML = [
        '<div style="background:#1e1e22;color:#e8e8ea;border-radius:14px;padding:20px 22px;width:min(560px,96vw);max-height:90vh;overflow:auto;box-shadow:0 20px 60px rgba(0,0,0,.55)">',
        '  <h3 style="margin:0 0 4px;font-size:16px">🎨 绘图模型</h3>',
        '  <p style="margin:0 0 14px;font-size:12px;line-height:1.7;color:#8f8f99">',
        '    云端 = 按张计费、不吃显卡；本地 = 要下载权重、画图时占满显存。<br>',
        '    服务：<b style="color:#c8c8d0">' + d.cloud.base + '</b>',
        '  </p>',

        '  <div style="font-size:12.5px;color:#9a9aa2;margin-bottom:6px">① 云端 API Key</div>',
        '  <input id="imgKeyIn" type="password" placeholder="sk-...（xingpan.site 的 Key）" style="width:100%;box-sizing:border-box;padding:9px 11px;border-radius:8px;border:1px solid #3a3a42;background:#141416;color:#e8e8ea;font-size:13px;font-family:monospace">',

        '  <div style="font-size:12.5px;color:#9a9aa2;margin:12px 0 6px">② 云端模型名（生成 / 微改，不同分组能用的不一样）</div>',
        '  <div style="display:flex;gap:8px">',
        '    <input id="imgModelIn" list="imgModelList" placeholder="gpt-image-2.5-flare" style="flex:1;padding:8px 10px;border-radius:8px;border:1px solid #3a3a42;background:#141416;color:#e8e8ea;font-size:12.5px;font-family:monospace">',
        '    <datalist id="imgModelList"></datalist>',
        '    <button id="imgModelListBtn" type="button" style="padding:7px 11px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer;white-space:nowrap">列出可用</button>',
        '    <button id="imgAutoBtn" type="button" style="padding:7px 11px;border-radius:8px;border:1px solid #2a4a6a;background:transparent;color:#5aa9ff;cursor:pointer;white-space:nowrap">自动选</button>',
        '  </div>',
        '  <div style="display:flex;gap:8px;margin-top:8px">',
        '    <input id="imgModelEditIn" list="imgModelList" placeholder="微改模型（留空＝同上）" style="flex:1;padding:8px 10px;border-radius:8px;border:1px solid #3a3a42;background:#141416;color:#e8e8ea;font-size:12.5px;font-family:monospace">',
        '  </div>',

        '  <div style="font-size:12.5px;color:#9a9aa2;margin:16px 0 6px">③ 本地模型（下载后可在顶栏切换）</div>',
        '  <div id="imgLocalList"></div>',

        '  <div id="imgTryBox" style="margin-top:10px"></div>',
        '  <div id="imgKeyMsg" style="font-size:12.5px;min-height:18px;color:#f0b34a;margin-top:10px"></div>',
        '  <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:8px">',
        '    <a href="https://xingpan.site" target="_blank" rel="noopener" style="color:#5aa9ff;font-size:12.5px;margin-right:auto;align-self:center">打开服务商</a>',
        '    <button id="imgTryBtn" style="padding:7px 14px;border-radius:8px;border:1px solid #2a4a6a;background:transparent;color:#5aa9ff;cursor:pointer">🧪 试画一张</button>',
        '    <button id="imgKeyCancel" style="padding:7px 14px;border-radius:8px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer">关闭</button>',
        '    <button id="imgKeySave" style="padding:7px 16px;border-radius:8px;border:none;background:#3b82f6;color:#fff;cursor:pointer;font-weight:600">保存</button>',
        '  </div>',
        '</div>'
      ].join("\n");
      document.body.appendChild(mask);

      const inp = mask.querySelector("#imgKeyIn");
      const modelIn = mask.querySelector("#imgModelIn");
      const modelEditIn = mask.querySelector("#imgModelEditIn");
      const modelList = mask.querySelector("#imgModelList");
      const localBox = mask.querySelector("#imgLocalList");
      const msg = mask.querySelector("#imgKeyMsg");
      const close = () => mask.remove();
      inp.value = oldKey;
      modelIn.value = d.cloud.model || "";
      modelEditIn.value = d.cloud.model_edit || "";

      const say = (t, c) => { msg.style.color = c || "#f0b34a"; msg.textContent = t; };

      // ---- 本地模型列表（下载 / 卸载 / 进度）----
      function renderLocal(data) {
        const list = (data && data.local) || [];
        const st = (data && data.status) || {};
        localBox.innerHTML = list.map((m) => {
          const pulling = st.status === "pulling" && st.model === m.id;
          const bar = pulling
            ? '<div style="margin-top:6px"><div style="height:6px;background:#2a2a31;border-radius:3px;overflow:hidden">' +
              '<div style="height:100%;width:' + (st.pct || 0) + '%;background:#3b82f6"></div></div>' +
              '<div style="font-size:11px;color:#8f8f99;margin-top:3px">' + (st.pct || 0) + '% · ' +
              (st.speed ? (st.speed / 1048576).toFixed(1) + ' MB/s' : '…') +
              (st.eta ? ' · 剩 ' + Math.round(st.eta / 60) + ' 分' : '') + '</div></div>'
            : '';
          const act = m.installed
            ? '<button data-act="rm" data-id="' + m.id + '" style="padding:5px 10px;border-radius:7px;border:1px solid #5a2a2a;background:transparent;color:#e06c6c;cursor:pointer;font-size:12px">🗑 卸载</button>'
            : (pulling
              ? '<button data-act="stop" style="padding:5px 10px;border-radius:7px;border:1px solid #3a3a42;background:transparent;color:#c8c8d0;cursor:pointer;font-size:12px">停止</button>'
              : '<button data-act="dl" data-id="' + m.id + '" style="padding:5px 10px;border-radius:7px;border:1px solid #2a4a6a;background:transparent;color:#5aa9ff;cursor:pointer;font-size:12px">⬇ 下载</button>');
          return '<div style="display:flex;align-items:center;gap:10px;padding:8px 0;border-top:1px solid #2a2a31">' +
            '<div style="flex:1;min-width:0">' +
            '<div style="font-size:13px">' + (m.installed ? '💾 ' : '') + m.name +
            (m.current ? ' <span style="color:#7bd88f;font-size:11px">当前</span>' : '') + '</div>' +
            '<div style="font-size:11.5px;color:#8f8f99">' + m.note + ' · ' +
            (m.installed ? m.size_gb + ' GB' : '约 ' + m.expect_gb + ' GB') + '</div>' +
            bar + '</div>' + act + '</div>';
        }).join("") || '<div style="font-size:12px;color:#8f8f99">（没有本地模型）</div>';
      }
      renderLocal(d);

      localBox.onclick = async (ev) => {
        const b = ev.target.closest("button");
        if (!b) return;
        const act = b.dataset.act;
        b.disabled = true;
        try {
          if (act === "dl") {
            const r = await (await fetch("/api/image/pull", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id: b.dataset.id }) })).json();
            say(r.msg || (r.ok ? "开始下载" : "下载失败"), r.ok ? "#f0b34a" : "#e06c6c");
            watch();
          } else if (act === "stop") {
            await fetch("/api/image/cancel", { method: "POST" });
            say("已请求停止（已下部分保留）", "#f0b34a");
            setTimeout(refresh, 1200);
          } else if (act === "rm") {
            if (!confirm("确定卸载这个本地模型吗？\n重装要重新下载好几 GB。")) { b.disabled = false; return; }
            const r = await (await fetch("/api/image/remove", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id: b.dataset.id }) })).json();
            say(r.msg || (r.ok ? "已卸载" : "卸载失败"), r.ok ? "#7bd88f" : "#e06c6c");
            refresh();
          }
        } catch (e) { say("操作失败：" + e.message, "#e06c6c"); }
        b.disabled = false;
      };

      let timer = null;
      async function refresh() {
        const d2 = await (await fetch("/api/image/models")).json();
        renderLocal(d2);
        renderSelect(d2);
      }
      function watch() {
        if (timer) clearInterval(timer);
        timer = setInterval(async () => {
          const st = await (await fetch("/api/image/status")).json();
          if (st.status !== "pulling") {
            clearInterval(timer); timer = null;
            await refresh();
            if (st.status === "done") say("✅ 下载完成", "#7bd88f");
            else if (st.status === "error") say("❌ " + (st.msg || "下载失败"), "#e06c6c");
            return;
          }
          await refresh();
        }, 1000);
      }
      // 打开时如果正在下载，接着显示进度
      fetch("/api/image/status").then((r) => r.json()).then((st) => {
        if (st.status === "pulling") watch();
      });
      mask.addEventListener("click", (e) => {
        if (e.target === mask) { if (timer) clearInterval(timer); close(); }
      });

      // ---- 自动选一个**真的能用**的图片模型 ----
      mask.querySelector("#imgAutoBtn").onclick = async () => {
        const k = inp.value.trim();
        if (!k) { say("先填 Key", "#e06c6c"); return; }
        say("正在问服务商有哪些模型可用…");
        try {
          const r = await (await fetch("/api/image/discover", {
            method: "POST", headers: { "X-Image-Key": k } })).json();
          if (!r.ok) { say("❌ " + (r.msg || "拿不到模型清单"), "#e06c6c"); return; }
          const c = r.candidates || [];
          if (!c.length) {
            say("❌ 你这个分组里**没有任何图片模型** —— 这是分组权限问题，"
                + "换分组或找服务商开通，充钱解决不了", "#e06c6c");
            return;
          }
          modelIn.value = c[0];
          localStorage.setItem("img_api_model", c[0]);
          await fetch("/api/image/select", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ backend: "cloud", model: c[0], role: "gen" }) });
          say("✅ 已切到 " + c[0] + "（共 " + c.length + " 个图片模型可用：" 
              + c.slice(0, 4).join("、") + "）", "#7bd88f");
          await loadModels();
        } catch (e) { say("❌ " + e.message, "#e06c6c"); }
      };

      // ---- 试画一张：一键自证 Key + 模型 + 保存路径 ----
      const tryBox = mask.querySelector("#imgTryBox");
      mask.querySelector("#imgTryBtn").onclick = async (e) => {
        const k = inp.value.trim();
        const mm = modelIn.value.trim();
        if (!k) { say("先填 Key 再试画", "#e06c6c"); return; }
        e.target.disabled = true;
        tryBox.innerHTML = "";
        say("正在试画（约 10~40 秒，按张计费）…");
        const t0 = Date.now();
        try {
          const r = await fetch("/api/t2i/generate", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Image-Key": k,
              "X-Image-Model": mm,
            },
            body: JSON.stringify({
              prompt: "a red fox sitting in an autumn forest, golden hour backlight, "
                    + "photorealistic, 35mm photograph, detailed fur",
              width: 1024, height: 1024,
            }),
          });
          const d = await r.json();
          const secs = ((Date.now() - t0) / 1000).toFixed(1);
          if (d.ok) {
            const sv = d.saved || {};
            tryBox.innerHTML =
              '<img src="data:image/png;base64,' + d.b64 + '" '
              + 'style="width:100%;border-radius:10px;display:block">'
              + '<div style="font-size:11.5px;color:#8f8f99;margin-top:6px;line-height:1.6">'
              + '模型 ' + (d.model || "") + ' · ' + (d.size || "") + ' · ' + secs + ' 秒<br>'
              + (sv.path
                  ? '✅ 已存图库：<span style="color:#7bd88f">' + sv.path + '</span>'
                  : '⚠️ 图出来了但没存进图库（看后端日志）')
              + '</div>';
            say("✅ 云端出图成功，这条链路是通的", "#7bd88f");
          } else {
            tryBox.innerHTML = "";
            say("❌ " + (d.error || "生成失败") + (d.hint ? "｜" + d.hint : ""), "#e06c6c");
          }
        } catch (err) {
          say("❌ " + err.message, "#e06c6c");
        } finally {
          e.target.disabled = false;
        }
      };

      // ---- 列出可用云端模型 ----
      mask.querySelector("#imgModelListBtn").onclick = async () => {
        const k = inp.value.trim();
        if (!k) { say("先填 Key 再列模型", "#e06c6c"); return; }
        say("正在拉取模型清单…");
        try {
          const r = await (await fetch("/api/image/check", {
            method: "POST", headers: { "X-Image-Key": k } })).json();
          if (!r.ok) { say("❌ " + (r.msg || "拉取失败"), "#e06c6c"); return; }
          const all = r.models || [];
          const guess = all.filter((n) => /image|dall|flux|sd|mj|midjourney|seedream|kolors/i.test(n));
          const use = guess.length ? guess : all;
          modelList.innerHTML = use.map((n) => '<option value="' + n + '"></option>').join("");
          say("✅ 共 " + all.length + " 个模型" + (guess.length ? "（" + guess.length + " 个图片相关）" : "") +
              "，点输入框右侧箭头选", "#7bd88f");
        } catch (e) { say("❌ " + e.message, "#e06c6c"); }
      };

      // ---- 保存 ----
      mask.querySelector("#imgKeyCancel").onclick = () => {
        if (timer) clearInterval(timer);
        close();
      };
      mask.querySelector("#imgKeySave").onclick = async () => {
        const v = inp.value.trim();
        const mMain = modelIn.value.trim();
        const mEdit = modelEditIn.value.trim();
        if (v) {
          say("正在校验 Key…");
          try {
            const r = await (await fetch("/api/image/check", {
              method: "POST", headers: { "X-Image-Key": v } })).json();
            if (!r.ok) { say("❌ " + (r.msg || "Key 无效"), "#e06c6c"); return; }
            localStorage.setItem("img_api_key", v);
            // 同步存到后端：这样文生图 / 图像微改 / 数字人后台 / 定时任务
            // 都能用这一把，不用各自再配一次（2026-11-15 用户要求）
            try {
              await fetch("/api/image/key/save", { method: "POST", headers: { "X-Image-Key": v } });
            } catch (e) { /* 后端没存上也不影响本次使用，localStorage 还在 */ }
          } catch (e) { say("❌ 校验失败：" + e.message, "#e06c6c"); return; }
        }
        if (mEdit) localStorage.setItem("img_api_model_edit", mEdit);
        else localStorage.removeItem("img_api_model_edit");
        // 云端模型名写进后端配置（不同 Key 用不同模型）
        try {
          if (mMain) {
            await fetch("/api/image/select", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ backend: "cloud", model: mMain, role: "gen" }) });
          }
          if (mEdit) {
            await fetch("/api/image/select", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ backend: "cloud", model: mEdit, role: "inpaint" }) });
          }
        } catch (e) { /* ignore */ }
        localStorage.setItem("img_backend", "cloud");
        say("✅ 已保存", "#7bd88f");
        paintBtn();
        await loadModels();
        setTimeout(close, 700);
      };
    });

    loadModels();
    // 有下载在跑时，顶栏也定期刷新一下状态
    setInterval(() => {
      fetch("/api/image/status").then((r) => r.json()).then((st) => {
        if (st.status === "pulling") loadModels();
      }).catch(() => {});
    }, 3000);
  })();

  // ================== 模型下载管理（2026-11-08）==================
  // 状态机：未下载 → [⬇ 下载] → 下载中（进度条 + 取消）→ 已完成（[🗑 删除]）
  // 下载在**后端线程**里跑，前端每 500ms 轮询 /api/model/status。
  // 为什么不用 SSE：下载可能几十分钟，长连接容易被代理掐断；轮询更稳。
  (() => {
    const box = document.querySelector("#modelDl");
    const btnPull = document.querySelector("#btnModelPull");
    const btnRemove = document.querySelector("#btnModelRemove");
    const prog = document.querySelector("#dlProgress");
    const fill = document.querySelector("#dlFill");
    const pctEl = document.querySelector("#dlPct");
    const spdEl = document.querySelector("#dlSpeed");
    const etaEl = document.querySelector("#dlEta");
    const btnCancel = document.querySelector("#btnDlCancel");
    if (!box || !btnPull) return;

    let pollTimer = null;
    let installedSet = new Set();
    let targetModel = "";

    const fmtSize = (b) => {
      if (!b) return "0 B";
      const u = ["B", "KB", "MB", "GB"];
      let i = 0, n = b;
      while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
      return n.toFixed(i >= 2 ? 1 : 0) + " " + u[i];
    };
    const fmtEta = (s) => {
      s = Number(s || 0);
      if (s <= 0) return "—";
      if (s < 60) return s + "s";
      if (s < 3600) return Math.floor(s / 60) + "m" + (s % 60) + "s";
      return Math.floor(s / 3600) + "h" + Math.floor((s % 3600) / 60) + "m";
    };

    // ⚠️⚠️ 2026-11-11 修：「下载模型」原来直接拿 config.default_model 当目标。
    //   而默认模型现在可以被设成**云端**模型（deepseek-flash）——云端模型名
    //   不是 Ollama 能 pull 的东西，于是点下载就去 `ollama pull deepseek-flash`，
    //   必然失败，用户看到的就是「本地模型下载不了」。
    //   这里只认本地模型名：默认模型是本地就用它，是云端就退回文档里的本地默认 8B。
    const LOCAL_FALLBACK = "qwen3-vl:8b";
    const CLOUD_RE = /^(deepseek|gpt-|chatgpt|o1|o3|o4|claude|gemini|glm|qwen-(max|plus|turbo|flash)|moonshot|kimi|doubao|ernie|hunyuan)/i;
    const isCloudName = (m) => CLOUD_RE.test(String(m || "").trim());

    function pickLocalModel(cfg) {
      const def = String((cfg && cfg.default_model) || "").trim();
      if (def && !isCloudName(def)) return def;
      return LOCAL_FALLBACK;
    }

    // 下载框要跟**顶栏当前选中的本地模型**走：
    //   选「🖥 本地 30B」就该能下载 30B，而不是永远盯着配置里的默认模型。
    //   选「本地·自动」或任意云端模型时，退回配置里的本地默认，再不行用 8B。
    let cfgCache = null;
    function resolveTarget() {
      const el = document.querySelector("#modelSelect");
      const v = el ? String(el.value || "") : "";
      if (v && v !== "auto" && !isCloudName(v)) return v;
      return pickLocalModel(cfgCache);
    }

    async function loadTarget() {
      try {
        const r = await fetch("/api/config");
        const d = await r.json();
        cfgCache = (d && d.config) || d || {};
      } catch (e) {
        cfgCache = null;
      }
      targetModel = resolveTarget();
    }

    async function refreshInstalled() {
      try {
        const r = await fetch("/api/model/installed");
        const d = await r.json();
        installedSet = new Set((d.models || []).map((m) => m.name));
      } catch (e) {
        installedSet = new Set();
      }
      renderDl();
    }

    let dlState = "idle";   // idle | pulling | verifying | done | error | cancelled

    // 三态互斥渲染：下载中 / 已安装 / 未安装
    // 用户要求（2026-11-08）：一切就绪时进度条必须收起，只留「卸载模型」。
    // 之前只用 hidden 控制，但 .dl-btn 有 display:flex，会把 [hidden] 盖掉
    // → 四个控件同时显示（截图里的 bug）。CSS 已加兜底，这里再严格互斥一次。
    function renderDl() {
      box.hidden = false;
      box.title = "当前配置的默认模型：" + targetModel;
      const has = installedSet.has(targetModel);
      const busy = (dlState === "pulling" || dlState === "verifying");

      if (busy) {
        prog.hidden = false;
        btnPull.hidden = true;
        btnRemove.hidden = true;
        return;
      }

      // 非下载态：进度条收起、取消按钮复位
      // （修「正在断开…」永久卡住：以前 cancelled/error 分支不复位文字）
      prog.hidden = true;
      btnCancel.textContent = "取消";
      btnCancel.disabled = false;

      btnPull.hidden = has;        // 已装 → 不显示「下载」
      btnRemove.hidden = !has;     // 未装 → 不显示「卸载/删除」
      // ⚠️⚠️ 2026-11-11 修：按钮的 disabled **必须在这里复位**。
      //   点「下载」时会先 btnPull.disabled = true 防重复点击，而下载失败/取消/
      //   完成之后，唯一会重新渲染的就是这个函数 —— 之前没清 disabled，
      //   结果报错一次按钮就永久变灰、点不动，只能刷新页面。
      btnPull.disabled = false;
      btnRemove.disabled = false;
      if (targetModel) btnPull.textContent = "⬇ 下载 " + targetModel;
    }

    function startPoll() {
      if (pollTimer) return;
      pollTimer = setInterval(async () => {
        try {
          const r = await fetch("/api/model/status");
          const d = await r.json();
          applyStatus(d);
        } catch (e) { /* 网络抖动，下一轮再试 */ }
      }, 500);
    }
    function stopPoll() {
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    }

    function applyStatus(d) {
      const st = d.status || "idle";
      // ⚠️ 先同步状态再渲染：render() 靠 dlState 判断该显示进度条还是按钮。
      // 之前忘了这一步，导致 cancelled/error 后 render 仍按旧状态画，
      // 界面上「正在断开…」「下载模型」「删除模型」同时挂着。
      dlState = st;

      if (st === "pulling" || st === "verifying") {
        renderDl();                     // 显示进度条、收起两个按钮
        const p = Number(d.percent || 0);
        fill.style.width = p + "%";
        pctEl.textContent = p.toFixed(1) + "%"
          + (d.total ? "　" + fmtSize(d.completed) + " / " + fmtSize(d.total) : "");
        spdEl.textContent = d.speed ? fmtSize(d.speed) + "/s" : "—";
        etaEl.textContent = "剩余 " + fmtEta(d.eta);
        btnCancel.textContent = st === "verifying" ? "校验中…" : "取消";
        btnCancel.disabled = (st === "verifying");
        return;
      }

      if (st === "done") {
        stopPoll();
        fill.style.width = "100%";
        showToast("✅ 模型下载完成：" + (d.model || targetModel), "ok");
        refreshInstalled();           // 内部 render() → 只剩「卸载模型」
        if (typeof refreshHealth === "function") refreshHealth();
        return;
      }

      if (st === "cancelled") {
        stopPoll();
        showToast("已取消（已下载部分保留，下次自动续传）", "warn");
        refreshInstalled();           // 内部 render() → 取消按钮文字复位
        return;
      }

      if (st === "error") {
        stopPoll();
        showToast("下载失败：" + (d.error || "未知错误"), "err");
        refreshInstalled();
        return;
      }

      // idle 或其他未知状态：收起进度条，按是否已安装决定显示哪个按钮
      stopPoll();
      renderDl();
    }

    btnPull.onclick = async () => {
      btnPull.disabled = true;
      try {
        const r = await fetch("/api/model/pull", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: targetModel }),
        });
        const d = await r.json();
        if (!d.ok) {
          showToast(d.msg || "启动下载失败", "err");
          btnPull.disabled = false;
          return;
        }
        // 立刻切到「下载中」态，避免点完之后界面还停在旧状态（有一瞬空窗）
        dlState = "pulling";
        renderDl();
        fill.style.width = "0%";
        pctEl.textContent = "0%";
        spdEl.textContent = "…";
        etaEl.textContent = "计算中";
        btnCancel.disabled = false;
        btnCancel.textContent = "取消";
        startPoll();
      } catch (e) {
        showToast("请求失败：" + e.message, "err");
        btnPull.disabled = false;
      }
    };

    btnCancel.onclick = async () => {
      btnCancel.disabled = true;
      btnCancel.textContent = "正在断开…";
      try {
        await fetch("/api/model/cancel", { method: "POST" });
      } catch (e) { /* ignore */ }
    };

    btnRemove.onclick = async () => {
      if (!confirm("确定删除模型 " + targetModel + " 吗？\n删除后需要重新下载（可能十几 GB）。")) return;
      btnRemove.disabled = true;
      try {
        const r = await fetch("/api/model/remove", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: targetModel }),
        });
        const d = await r.json();
        showToast(d.ok ? "已删除 " + targetModel : (d.msg || "删除失败"),
                  d.ok ? "ok" : "err");
        await refreshInstalled();
        if (typeof refreshHealth === "function") refreshHealth();
      } catch (e) {
        showToast("删除请求失败：" + e.message, "err");
      } finally {
        btnRemove.disabled = false;
      }
    };

    // 初始化：读默认模型 → 查已安装 → 若正在下载则接管进度
    (async () => {
      await loadTarget();
      await refreshInstalled();
      // 顶栏换模型 → 下载框跟着换目标（选 30B 就显示「下载 30B」）
      const sel = document.querySelector("#modelSelect");
      if (sel) {
        sel.addEventListener("change", async () => {
          await loadTarget();
          await refreshInstalled();
        });
      }
      try {
        const r = await fetch("/api/model/status");
        const d = await r.json();
        if (d.status === "pulling" || d.status === "verifying") {
          prog.hidden = false;
          btnPull.hidden = true;
          btnRemove.hidden = true;
          startPoll();
        }
      } catch (e) { /* ignore */ }
    })();
  })();


  // ================== 启动自检（2026-11-08）==================
  // 用户要求「每次启动全部验证并报告状态」。后端启动时已跑过一次，
  // 这里读缓存（毫秒级）；右键可现场重跑（约 5-10 秒）。
  // ★ 2026-11-08 追加：自检**跟随当前选用的模型** —— 用 30B 就查 30B 下没下载，
  //   用 DeepSeek 就只查云端通道（本地 Ollama/本地模型那两项标 ⚪ 不计分）。
  (() => {
    const btn = document.querySelector("#btnSelftest");
    if (!btn) return;
    const sum = document.querySelector("#stSummary");
    if (!sum) return;
    const det = document.querySelector("#stDetail");
    if (!det) return;

    let busy = false;

    function curModel() {
      const el = document.querySelector("#modelSelect");
      return el ? el.value : "auto";
    }

    function modelLabel(m) {
      const el = document.querySelector("#modelSelect");
      if (!el || !m || m === "auto") return "跟随配置";
      for (const o of el.options) if (o.value === m) return o.text.replace(/^\S+\s*/, "");
      return m;
    }

    async function load(rerun) {
      if (busy) return;
      busy = true;
      const m = curModel();
      sum.textContent = "🔄 自检中…（" + modelLabel(m) + "）";
      try {
        const q = "?model=" + encodeURIComponent(m) + (rerun ? "&run=1" : "");
        const r = await fetch("/api/selftest" + q);
        const d = await r.json();
        // 期间用户又切了模型 → 结果作废，重来
        if (curModel() !== m) { busy = false; return load(rerun); }
        const ok = d.ok_count || 0, total = d.total || 0, sk = d.skipped || 0;
        const good = total > 0 && ok === total;
        sum.textContent = (good ? "✅" : "⚠️") + " 自检 " + ok + "/" + total +
                          " · " + modelLabel(d.model || m) + (sk ? "（⚪" + sk + " 项不参与）" : "");
        // 写入自检缓存（2026-11-16）：每次结果都留一份，供 #selftestCacheList 回看
        if (typeof window.pushSelftestCache === "function") {
          try {
            window.pushSelftestCache({
              time: Date.now(),
              level: good ? "ok" : (total > 0 && ok + sk === total ? "skip" : "warn"),
              ok: ok,
              total: total,
              skipped: sk,
              model: d.model || m,
              items: d.items || [],
            });
          } catch (e) { /* 缓存失败不影响自检展示 */ }
        }
        det.innerHTML = (d.items || []).map((it) =>
          "<div class=\"st-row\"><span>" + (it.skip ? "⚪" : (it.ok ? "✅" : "❌")) + "</span>" +
          "<b>" + it.label + "</b>" +
          "<span class=\"st-det\">" + String(it.detail || "").replace(/</g, "&lt;") + "</span>" +
          (!it.ok && !it.skip && it.hint ? "<div class=\"st-hint\">→ " + String(it.hint).replace(/</g, "&lt;") + "</div>" : "") +
          "</div>").join("");
      } catch (e) {
        sum.textContent = "⚠️ 自检失败";
        det.textContent = String(e);
      } finally {
        busy = false;
      }
    }

    btn.onclick = () => { det.hidden = !det.hidden; };
    btn.oncontextmenu = (e) => { e.preventDefault(); det.hidden = false; load(true); };
    btn.title = "左键展开/收起详情；右键现场重跑（约 5-10 秒）";

    // 切模型 → 立即按新模型重查（缓存按模型分开，切回旧模型是毫秒级）
    window.addEventListener("model-changed", () => {
      det.hidden = false;
      load(false);
    });

    load(false);
    setInterval(() => load(false), 60000);
  })();

  // ================== 自检报告卡（2026-11-20）==================
  // 痛点：用户反复问「有没有问题」，每次都要重新跑一遍验证、再在聊天里解释一大段，
  // 白耗轮次。点这个按钮 → 后端把「环境自检 + 行为回归」聚合成一张卡片：
  //   · 通过项 ✅ 一行（名称 + 实测值 + 证据行号）
  //   · 失败项 ❌ + 证据（backend/xxx.py:123）+ 修复提示
  //   · 「用例文件无法加载」单独一栏 ⚠️（老脚本没提供 run()，不是系统坏了）
  // 数据来源：GET /api/selftest/report（后端 build_report），前端只负责画。
  (() => {
    const btn = document.querySelector("#btnSelftestReport");
    const box = document.querySelector("#selftestReport");
    if (!btn || !box) return;
    let busy = false;

    function esc(s) {
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }

    function curModel() {
      const el = document.querySelector("#modelSelect");
      return el ? el.value : "auto";
    }

    function row(icon, it) {
      it = it || {};
      const evi = it.evidence
        ? '<span class="st-rep-evi" title="证据位置">' + esc(it.evidence) + "</span>"
        : "";
      return '<div class="st-rep-row"><span>' + icon + "</span>" +
        '<span class="nm">' + esc(it.name) + "</span>" +
        '<span class="det">' + esc(it.detail) + "</span>" + evi + "</div>" +
        (it.hint ? '<div class="st-rep-hint">→ ' + esc(it.hint) + "</div>" : "");
    }

    function render(d) {
      const passed = d.passed || [];
      const failed = (d.failed || []).filter((x) => (x.severity || "error") === "error");
      const warns = (d.failed || []).filter((x) => (x.severity || "error") !== "error");
      const r = d.regress || {};
      const regTxt = r.ran === false
        ? "未跑回归"
        : ("回归 " + (r.passed || 0) + " 条通过" +
           (r.failed ? " / " + r.failed + " 条未通过" : "") +
           (r.seconds ? " · " + Number(r.seconds).toFixed(1) + "s" : ""));
      let html = '<div class="st-rep-head">' +
        "<b>" + (d.ok
          ? '<span class="st-rep-ok">✅ 自检通过</span>'
          : '<span class="st-rep-bad">❌ 有 ' + failed.length + " 项失败</span>") + "</b>" +
        '<span class="st-rep-sub">' + esc(d.time || "") + "</span>" +
        '<span class="st-rep-sub">通过 ' + passed.length + " / 失败 " + failed.length +
          (warns.length ? " / 无法加载 " + warns.length : "") + "</span>" +
        '<span class="st-rep-sub">' + esc(regTxt) + "</span>" +
        '<span class="st-rep-sub">' + esc(d.seconds || 0) + "s</span></div>";
      if (failed.length) {
        html += '<div class="st-rep-sec">❌ 失败（' + failed.length + "）</div>" +
          failed.map((it) => row("❌", it)).join("");
      }
      if (warns.length) {
        html += '<div class="st-rep-sec">⚠️ 用例文件无法加载（' + warns.length +
          "，测试写法过时，不影响系统本身）</div>" +
          warns.map((it) => row("⚠️", it)).join("");
      }
      html += '<div class="st-rep-sec">✅ 通过（' + passed.length + "）</div>" +
        (passed.length ? passed.map((it) => row("✅", it)).join("")
                       : '<div class="st-rep-wait">没有通过的项</div>');
      box.innerHTML = html;
      box.dataset.loaded = "1";
    }

    async function load() {
      if (busy) return;
      busy = true;
      btn.disabled = true;
      box.hidden = false;
      box.dataset.loaded = "";
      box.innerHTML = '<div class="st-rep-wait">🔄 正在跑自检 + 回归…' +
        "（约 10-20 秒）</div>";
      try {
        const q = "?model=" + encodeURIComponent(curModel()) + "&scope=quick";
        const resp = await fetch("/api/selftest/report" + q);
        const d = await resp.json();
        if (!d || !Array.isArray(d.passed)) {
          box.innerHTML = '<div class="st-rep-wait">❌ 后端拒绝：' +
            esc((d && (d.detail || d.error)) || "未知错误") + "</div>";
          return;
        }
        render(d);
      } catch (e) {
        box.innerHTML = '<div class="st-rep-wait">❌ 报告生成失败：' +
          esc(e && e.message ? e.message : e) + "</div>";
      } finally {
        busy = false;
        btn.disabled = false;
      }
    }

    btn.onclick = () => {
      // 已有报告 → 再点收起；收起状态下点 = 重新生成一份
      if (!box.hidden && box.dataset.loaded === "1") { box.hidden = true; return; }
      load();
    };
  })();

  // ================== 自检缓存列表（2026-11-16）==================
  // 每次自检结果都留一份，可回看历史、单条删除或清空。
  // 存储：localStorage.selftest_cache（数组，最新在前，最多 50 条）。
  // 每条：{ id, time, level, ok, total, skipped, model, items }
  //   level = "ok"（全绿）/ "warn"（有失败）/ "skip"（全跳过）
  // 渲染：time / level / 发现数（失败数），带删除按钮与「清空」按钮。
  (() => {
    const KEY = "selftest_cache";
    const MAX = 50;
    const listEl = document.querySelector("#selftestCacheList");
    const clearBtn = document.querySelector("#stCacheClear");
    if (!listEl) return;

    // 折叠（2026-11-20）：缓存最多 50 条，侧栏里一直展开会把下方内容顶得很远。
    // 点标题折叠，默认收起；收起时标题上仍显示「N 条 · 最近 HH:MM:SS 全绿」，信息不丢。
    const boxEl = document.querySelector("#selftestCacheBox");
    const toggleBtn = document.querySelector("#stCacheToggle");
    const countEl = document.querySelector("#stCacheCount");
    const FOLD_KEY = "selftest_cache_folded";
    function setFold(fold, persist) {
      if (boxEl) boxEl.classList.toggle("collapsed", !!fold);
      if (toggleBtn) toggleBtn.setAttribute("aria-expanded", fold ? "false" : "true");
      if (persist) {
        try { localStorage.setItem(FOLD_KEY, fold ? "1" : "0"); } catch (e) { /* 静默 */ }
      }
    }
    (function initFold() {
      let fold = true;                          // 默认收起
      try {
        const v = localStorage.getItem(FOLD_KEY);
        if (v !== null) fold = (v === "1");     // 用户上次的选择优先
      } catch (e) { /* 隐私模式：用默认值 */ }
      setFold(fold, false);
    })();
    if (toggleBtn) {
      toggleBtn.addEventListener("click", (e) => {
        e.preventDefault();
        setFold(!(boxEl && boxEl.classList.contains("collapsed")), true);
      });
    }

    function readAll() {
      try {
        const raw = localStorage.getItem(KEY);
        const arr = raw ? JSON.parse(raw) : [];
        return Array.isArray(arr) ? arr : [];
      } catch (e) { return []; }
    }
    function writeAll(arr) {
      try { localStorage.setItem(KEY, JSON.stringify(arr.slice(0, MAX))); }
      catch (e) { /* 隐私模式 / 配额满：静默忽略 */ }
    }
    function fmtTime(ts) {
      const d = new Date(Number(ts) || Date.now());
      const p = (n) => String(n).padStart(2, "0");
      return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " +
             p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
    }
    function levelOf(rec) {
      if (rec.level) return rec.level;
      const total = Number(rec.total || 0);
      const ok = Number(rec.ok || 0);
      const sk = Number(rec.skipped || 0);
      if (total > 0 && ok === total) return "ok";
      if (total > 0 && ok + sk === total) return "skip";
      return "warn";
    }
    function levelBadge(lv) {
      if (lv === "ok") return "✅ 全绿";
      if (lv === "skip") return "⚪ 全跳过";
      return "⚠️ 有失败";
    }
    function escHtml(s) {
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }

    // 标题摘要：收起时也能看到「N 条 · 最近 HH:MM:SS 全绿」
    function updateSummary(arr) {
      if (!countEl) return;
      if (!arr.length) { countEl.textContent = ""; return; }
      const lv = levelOf(arr[0]);
      const badge = lv === "ok" ? "全绿" : (lv === "skip" ? "全跳过" : "有失败");
      countEl.textContent = arr.length + " 条 · 最近 " + fmtTime(arr[0].time).slice(6) + " " + badge;
    }

    function render() {
      const arr = readAll();
      updateSummary(arr);
      if (!arr.length) {
        listEl.innerHTML = '<div class="st-cache-empty">暂无自检缓存</div>';
        if (clearBtn) clearBtn.hidden = true;
        return;
      }
      if (clearBtn) clearBtn.hidden = false;
      listEl.innerHTML = arr.map((rec) => {
        const lv = levelOf(rec);
        const total = Number(rec.total || 0);
        const ok = Number(rec.ok || 0);
        const sk = Number(rec.skipped || 0);
        const bad = Math.max(0, total - ok - sk);
        const found = bad > 0 ? bad : 0;
        const foundTxt = found > 0 ? ("发现 " + found + " 项问题") : "无问题";
        return '<div class="st-cache-item ' + lv + '" data-id="' + escHtml(rec.id) + '">' +
          '<span class="st-cache-time">' + escHtml(fmtTime(rec.time)) + '</span>' +
          '<span class="st-cache-lv">' + levelBadge(lv) + '</span>' +
          '<span class="st-cache-found">' + escHtml(foundTxt) +
            (total ? ' · ' + ok + '/' + total : '') + '</span>' +
          '<button type="button" class="st-cache-del" data-id="' + escHtml(rec.id) + '" ' +
            'title="删除这条缓存">✕</button>' +
          '</div>';
      }).join("");
    }

    // 单条删除
    listEl.addEventListener("click", (e) => {
      const b = e.target.closest(".st-cache-del");
      if (!b) return;
      e.preventDefault();
      e.stopPropagation();
      const id = b.getAttribute("data-id");
      if (id) deleteSelftestCache(id);
    });

    // 清空
    if (clearBtn) {
      clearBtn.addEventListener("click", (e) => {
        e.preventDefault();
        if (!readAll().length) return;
        if (typeof confirm === "function" && !confirm("清空全部自检缓存记录？")) return;
        clearSelftestCache();
      });
    }

    // 对外暴露：供自检流程写入 / 删除 / 清空
    window.loadSelftestCache = function () { render(); };
    window.deleteSelftestCache = function (id) {
      const arr = readAll().filter((r) => String(r.id) !== String(id));
      writeAll(arr);
      render();
    };
    window.clearSelftestCache = function () {
      writeAll([]);
      render();
    };
    // 结果指纹：只比"哪项过没过、失败原因是什么"，**不比耗时 ms**
    // （ms 每跑一次都不同，若把它算进去，每 60 秒的自动自检会被判成"变了"，去重永远失效）
    function resultSig(x) {
      return (x.items || []).map((it) =>
        [it.key || "", it.ok ? "1" : "0", it.skip ? "1" : "0",
         String(it.detail || "").replace(/\d+ms|\d+\.\d+s/g, "")].join("~")
      ).join("|");
    }

    window.pushSelftestCache = function (rec) {
      if (!rec) return;
      const arr = readAll();
      const item = {
        id: rec.id || (String(Date.now()) + "-" + Math.random().toString(36).slice(2, 8)),
        time: rec.time || Date.now(),
        level: rec.level || levelOf(rec),
        ok: Number(rec.ok || 0),
        total: Number(rec.total || 0),
        skipped: Number(rec.skipped || 0),
        model: rec.model || "",
        items: Array.isArray(rec.items) ? rec.items : [],
      };
      // 和最近一条结果完全一致 → 只刷新那条的时间，不新增。
      // 自检每 60 秒自动跑一次，若不去重，50 分钟就能把 50 条名额全堆成同一份结果。
      const top = arr[0];
      const same = top &&
        String(top.level) === String(item.level) &&
        Number(top.ok) === item.ok && Number(top.total) === item.total &&
        Number(top.skipped) === item.skipped &&
        String(top.model || "") === String(item.model || "") &&
        resultSig(top) === resultSig(item);
      if (same) {
        top.time = item.time;
        writeAll(arr);
        render();
        return;
      }
      arr.unshift(item);
      writeAll(arr);
      render();
    };

    // 历史堆积清理（2026-11-16）：去重只防「新增」，改之前每 60 秒已经堆了一批
    // 完全相同的记录。加载时做一次性压缩：相邻且结果指纹相同的只留最新一条
    // （不跨过中间的差异记录，保留 A→B→A 这种真实变化轨迹）。
    (function collapseOldDup() {
      const arr = readAll();
      if (arr.length < 2) return;
      const out = [];
      for (const r of arr) {
        const prev = out[out.length - 1];
        const same = prev &&
          String(prev.level) === String(r.level) &&
          Number(prev.ok) === Number(r.ok) &&
          Number(prev.total) === Number(r.total) &&
          Number(prev.skipped) === Number(r.skipped) &&
          String(prev.model || "") === String(r.model || "") &&
          resultSig(prev) === resultSig(r);
        if (!same) out.push(r);
      }
      if (out.length !== arr.length) writeAll(out);
    })();

    render();
  })();

  refreshHealth();
  loadToggles();
  loadMemory();
  loadKb();
  loadDoclib();
  loadAudioLib();
  loadLibrary();
  loadDevice();
  setInterval(refreshHealth, 5000);
  // ---------- 「新版本已就绪」：模型改完源码不自动重启，等用户点确认 ----------
  // 用户要求：不许悄悄重启把对话打断；弹一条提示，按下才重启，不按继续跑旧代码。
  (() => {
    let banner = null;
    let busy = false;

    function box() {
      // 消息区被清空（innerHTML=""）后旧节点会脱离 DOM，必须重建，
      // 否则 banner 变量还指着它、永远不会再显示。
      if (banner && !banner.isConnected) banner = null;
      if (banner) return banner;
      banner = document.createElement("div");
      banner.className = "restart-banner";
      banner.innerHTML =
        '<span class="rb-ico">🔄</span>' +
        '<span class="rb-text">新版本已就绪</span>' +
        '<button class="rb-go" type="button">立即重启</button>' +
        '<button class="rb-later" type="button" title="先不重启，继续用旧版本">稍后</button>';
      // ★ 2026-11-18：原来挂在 body 上（position:fixed 悬浮），会盖住正文。
      //   后来改成 #messages 内的 sticky 条 —— 但 sticky 在滚动容器里贴顶时
      //   仍会盖住下面滚上来的文字（用户截图复现）。
      //   最终方案：挂到 #messages **前面**，成为 .main 的直接子元素 ——
      //   不随消息滚动、不覆盖任何内容，靠右排列（见 style.css .restart-banner）。
      const msgs = document.getElementById("messages");
      if (msgs && msgs.parentNode) {
        msgs.parentNode.insertBefore(banner, msgs);
      } else {
        (document.querySelector(".main") || document.body).prepend(banner);
      }
      banner.querySelector(".rb-go").onclick = apply;
      banner.querySelector(".rb-later").onclick = later;
      return banner;
    }

    function show(d) {
      const b = box();
      const fs = (d && d.files) || [];
      const names = fs.slice(0, 2).map((f) => String(f).split("/").pop());
      // 用户要求（2026-11-11）：前端文件改动也要提示重启（重启后按 Ctrl+F5 才会用上新样式）
      const onlyFe = fs.length > 0 && fs.every((f) => String(f).startsWith("frontend/"));
      const tail = onlyFe ? "（前端改动 · 重启后 Ctrl+F5 生效）" : "";
      b.querySelector(".rb-text").textContent = names.length
        ? "新版本已就绪：" + names.join("、") + (fs.length > 2 ? " 等" : "") + tail
        : "新版本已就绪";
      b.classList.add("on");
    }

    function hide() { if (banner) banner.classList.remove("on"); }

    async function poll() {
      if (busy) return;
      try {
        const d = await (await fetch("/api/selfdev/pending", { cache: "no-store" })).json();
        if (d && d.pending) show(d); else hide();
      } catch (e) { /* 后端正在重启时连不上，忽略 */ }
    }

    async function apply() {
      if (busy) return;
      busy = true;
      const b = box();
      const go = b.querySelector(".rb-go");
      go.disabled = true;
      go.textContent = "重启中…";
      try {
        // ★ 用户要求（2026-11-16）：只有这个按钮点下去才跑代码自检，
        //   所以必须带上 src=ready 让后端区分是哪个入口。
        const r = await (await fetch("/api/selfdev/apply_restart", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ src: "ready" }),
        })).json();
        if (!r || !r.ok) {
          showToast("重启失败：" + ((r && r.error) || "原因未知"), "warn");
          go.disabled = false;
          go.textContent = "立即重启";
          busy = false;
          return;
        }
      } catch (e) { /* 服务已经断开去重启了，属正常 */ }
      let n = 0;
      const tick = setInterval(async () => {
        n++;
        try {
          const r = await fetch("/api/selfdev/pending", { cache: "no-store" });
          if (r.ok) { clearInterval(tick); location.reload(); return; }
        } catch (e) { /* 还没起来 */ }
        if (n >= 90) { clearInterval(tick); location.reload(); }
      }, 1000);
    }

    async function later() {
      hide();
      try { await fetch("/api/selfdev/dismiss_pending", { method: "POST" }); } catch (e) {}
    }

    // 后端推了「新版本就绪」事件 → 立刻显示，不用等轮询
    window.__onRestartReady = (d) => show(d);
    // 回撤版本后自动重启（用户要求：确认框点「确定」→ 回滚 → 立刻重启生效）
    window.__restartAppNow = apply;
    poll();
    setInterval(poll, 4000);
  })();

  // 上下文占用环写在**平级的另一个模块**里（技能模块后面），拿不到这里的
  // history / sessionId / showToast —— 用 window 钩子把引用暴露出去，
  // 和 __showSampling / __restartAppNow 同一套做法（箭头函数读的是最新值）。
  window.__ctxState = () => ({ messages: history, session: sessionId });
  window.__ctxToast = showToast;
  // ★ 2026-11-15：群聊是**平级的另一个 IIFE**，拿不到这里的 const ——
  //   群里渲染工具小条要用同一份「工具名 → 中文」映射。照 __ctxState 的做法
  //   挂到 window 上，而不是在群聊那边再抄一份（抄两份迟早走样）。
  window.__TOOL_LABELS = TOOL_LABELS;
})();

/* =====================================================================
   技能（skill）面板 —— 2026-11-10 用户要求：
     · 顶栏「⚡ 技能」点开弹层，列出全部技能，点条目看详情；
     · 支持新建 / 编辑 / 删除 / 启用开关；
     · 三种生效方式：手动（点「用它」注入下一轮）/ 常驻 / 自动（模型自己判断）。
   数据全在后端 data/skills.json，这里只做展示与增删改。
   ===================================================================== */
(function () {
  const btn = document.getElementById("skillBtn");
  if (!btn) return;

  const MODE_LABEL = { manual: "手动", always: "常驻", auto: "自动" };
  const MODE_HINT = {
    manual: "点「用它」注入到下一轮对话，只生效一次",
    always: "始终注入系统提示，每一轮都起作用",
    auto: "只把名称和触发词给模型，它自己判断该不该用"
  };
  let items = [];
  let openId = null;     // 展开详情的技能 id
  let editing = null;    // 正在编辑的数据（新建时是空对象）

  const sid = () => localStorage.getItem("ai_session_id") || "";
  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  async function call(url, body) {
    const opt = body === undefined ? {} :
      { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body) };
    const r = await fetch(url, opt);
    return await r.json();
  }

  let el = null;
  function layer() {
    if (el) return el;
    el = document.createElement("div");
    el.className = "confirm-layer sk-layer";
    el.innerHTML =
      '<div class="confirm-box sk-box">' +
        '<div class="sk-head">' +
          '<span class="sk-title">⚡ 技能</span>' +
          '<span class="sk-count"></span>' +
          '<span class="sk-head-acts">' +
            '<button type="button" class="btn sm sk-new">＋ 新建</button>' +
            '<button type="button" class="btn sm ghost sk-import">导入</button>' +
            '<button type="button" class="btn sm ghost sk-close">关闭</button>' +
          '</span>' +
        '</div>' +
        '<div class="sk-msg"></div>' +
        '<div class="sk-list"></div>' +
      '</div>';
    document.body.appendChild(el);
    el.addEventListener("click", (e) => { if (e.target === el) hide(); });
    el.querySelector(".sk-close").onclick = hide;
    el.querySelector(".sk-import").onclick = () => { openImport(); };
    el.querySelector(".sk-new").onclick = () => {
      openId = null; editing = { mode: "manual", enabled: true }; render();
    };
    el.querySelector(".sk-list").addEventListener("click", onList);
    return el;
  }

  function say(t, kind) {
    const m = layer().querySelector(".sk-msg");
    m.textContent = t || "";
    m.className = "sk-msg " + (kind || "");
    if (t) setTimeout(() => { if (m.textContent === t) m.textContent = ""; }, 3500);
  }

  function hide() {
    if (el) { el.remove(); el = null; }
    openId = null; editing = null;
  }

  function render() {
    const box = layer();
    box.querySelector(".sk-count").textContent =
      "共 " + items.length + " 个 · 已启用 " + items.filter(i => i.enabled).length + " 个";
    const list = box.querySelector(".sk-list");
    let html = "";

    if (editing) {
      const e = editing;
      html += '<div class="sk-edit">' +
        '<div class="sk-field"><label>名称</label>' +
          '<input class="sk-in-name" maxlength="60" value="' + esc(e.name) + '" placeholder="如：写周报"></div>' +
        '<div class="sk-field"><label>一句话描述</label>' +
          '<input class="sk-in-desc" maxlength="200" value="' + esc(e.desc) + '" placeholder="它解决什么问题（模型判断用不用时会看这句）"></div>' +
        '<div class="sk-field"><label>触发词</label>' +
          '<input class="sk-in-trig" value="' + esc((e.triggers || []).join("，")) + '" placeholder="用逗号分隔，如：周报，工作总结"></div>' +
        '<div class="sk-field"><label>生效方式</label>' +
          '<select class="sk-in-mode">' +
            ["manual", "always", "auto"].map(k =>
              '<option value="' + k + '"' + ((e.mode || "manual") === k ? " selected" : "") + '>' +
              MODE_LABEL[k] + " — " + MODE_HINT[k] + '</option>').join("") +
          '</select></div>' +
        '<div class="sk-field"><label>内容（做法 / 步骤 / 规范）</label>' +
          '<textarea class="sk-in-content" rows="10" placeholder="写清要模型怎么做：分几步、每步产出什么、有哪些禁忌">' +
          esc(e.content) + '</textarea></div>' +
        '<div class="sk-acts">' +
          '<button type="button" class="btn sm" data-act="save">保存</button>' +
          '<button type="button" class="btn sm ghost" data-act="cancel">取消</button>' +
        '</div></div>';
      list.innerHTML = html;
      return;
    }

    if (!items.length) {
      list.innerHTML = '<div class="sk-empty">还没有技能。点右上角「＋ 新建」加一个，' +
        '或者直接跟我说「加一个XX技能」。</div>';
      return;
    }

    html = items.map(function (it) {
      const open = openId === it.id;
      let row = '<div class="sk-item' + (it.enabled ? "" : " off") + '" data-id="' + esc(it.id) + '">' +
        '<div class="sk-row" data-act="open">' +
          '<span class="sk-name">' + esc(it.name) + '</span>' +
          '<span class="sk-mode m-' + esc(it.mode) + '">' + MODE_LABEL[it.mode] + '</span>' +
          '<span class="sk-desc">' + esc(it.desc || "（没有描述）") + '</span>' +
          '<span class="sk-sw" data-act="toggle" title="启用 / 关闭">' +
            '<i class="' + (it.enabled ? "on" : "") + '"></i></span>' +
          '<span class="sk-caret">' + (open ? "▾" : "▸") + '</span>' +
        '</div>';
      if (open) {
        row += '<div class="sk-detail">' +
          (it.triggers && it.triggers.length
            ? '<div class="sk-trig">触发词：' + it.triggers.map(esc).join("、") + '</div>' : "") +
          '<pre class="sk-content">' + esc(it.content || "（空）") + '</pre>' +
          '<div class="sk-acts">' +
            (it.mode === "manual"
              ? '<button type="button" class="btn sm" data-act="use">用它</button>' : "") +
            '<button type="button" class="btn sm ghost" data-act="share">分享</button>' +
            '<button type="button" class="btn sm ghost" data-act="edit">编辑</button>' +
            '<button type="button" class="btn sm ghost danger" data-act="del">删除</button>' +
          '</div></div>';
      }
      return row + '</div>';
    }).join("");
    list.innerHTML = html;
  }

  async function onList(e) {
    const t = e.target.closest("[data-act]");
    if (!t) return;
    const act = t.getAttribute("data-act");
    const item = t.closest(".sk-item");
    const id = item ? item.getAttribute("data-id") : "";

    if (act === "save") { await save(); return; }
    if (act === "cancel") { editing = null; render(); return; }
    if (!id) return;

    if (act === "open") {
      openId = openId === id ? null : id;
      render();
      return;
    }
    if (act === "toggle") {
      e.stopPropagation();
      const cur = items.find(i => i.id === id);
      if (!cur) return;
      const r = await call("/api/skills/toggle", { id: id, enabled: !cur.enabled });
      if (!r.ok) { say(r.error || "操作失败", "bad"); return; }
      await reload();
      say((r.item.enabled ? "已启用：" : "已关闭：") + r.item.name, "ok");
      return;
    }
    if (act === "use") {
      const r = await call("/api/skills/use", { id: id, session: sid() });
      if (!r.ok) { say(r.error || "用不了这个技能", "bad"); return; }
      say("已选「" + r.name + "」—— 下一条消息会按它来做（只生效一次）", "ok");
      return;
    }
    if (act === "share") {
      const cur = items.find(i => i.id === id);
      if (cur) await openShare(cur);
      return;
    }
    if (act === "edit") {
      const cur = items.find(i => i.id === id);
      if (cur) { editing = JSON.parse(JSON.stringify(cur)); openId = null; render(); }
      return;
    }
    if (act === "del") {
      const cur = items.find(i => i.id === id);
      if (!cur) return;
      if (!confirm("删除技能「" + cur.name + "」？删了就找不回来了。")) return;
      const r = await call("/api/skills/delete", { id: id });
      if (!r.ok) { say("删除失败（可能已经不存在）", "bad"); return; }
      await reload();
      say("已删除：" + cur.name, "ok");
      return;
    }
  }

  async function save() {
    const box = layer();
    const v = (sel) => { const n = box.querySelector(sel); return n ? n.value : ""; };
    const data = {
      name: v(".sk-in-name").trim(),
      desc: v(".sk-in-desc").trim(),
      content: v(".sk-in-content"),
      triggers: v(".sk-in-trig"),
      mode: v(".sk-in-mode") || "manual"
    };
    if (!data.name) { say("名称不能为空", "bad"); return; }
    const isNew = !editing || !editing.id;
    const r = isNew
      ? await call("/api/skills/create", data)
      : await call("/api/skills/update", Object.assign({ id: editing.id }, data));
    if (!r.ok) { say(r.error || "保存失败", "bad"); return; }
    editing = null;
    await reload();
    openId = r.item.id;
    render();
    say("已保存：" + r.item.name, "ok");
  }

  // ---------------- 分享 / 导入（2026-11-10 用户要求） ----------------
  //  分享：一段可直接粘给任何 AI 的话 + 机器可读分享码，可复制 / 下载 / 二维码 / 系统分享
  //  导入：把别人发来的整段内容粘回来，一键建成本地技能（重名自动加后缀）
  function modal(html) {
    const d = document.createElement("div");
    d.className = "confirm-layer sk-layer";
    d.innerHTML = '<div class="confirm-box sk-box sk-share">' + html + '</div>';
    document.body.appendChild(d);
    d.addEventListener("click", (e) => { if (e.target === d) d.remove(); });
    return d;
  }

  function fallbackCopy(t) {
    const ta = document.createElement("textarea");
    ta.value = t;
    ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (e) {}
    ta.remove();
  }

  function copyText(t) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(t).catch(() => fallbackCopy(t));
    }
    fallbackCopy(t);
    return Promise.resolve();
  }

  async function openShare(it) {
    const r = await call("/api/skills/share", { id: it.id });
    if (!r.ok) { say(r.error || "导出失败", "bad"); return; }
    const d = modal(
      '<div class="sk-head"><span class="sk-title">分享：' + esc(it.name) + '</span>' +
        '<span class="sk-head-acts"><button type="button" class="btn sm ghost sk-x">关闭</button></span></div>' +
      '<div class="sk-share-tip">下面这段可以直接发给别人，内容可改，改完再复制。' +
        '生效方式已固定建议为「自动」，对方可自行调整。</div>' +
      '<textarea class="sk-share-ta" rows="12" spellcheck="false"></textarea>' +
      '<div class="sk-acts sk-share-acts">' +
        '<button type="button" class="btn sm" data-s="copy">复制文本</button>' +
        '<button type="button" class="btn sm ghost" data-s="md">保存 .md</button>' +
        '<button type="button" class="btn sm ghost" data-s="qr">二维码</button>' +
        '<button type="button" class="btn sm ghost" data-s="sys">系统分享</button>' +
      '</div>' +
      '<div class="sk-share-msg"></div>' +
      '<div class="sk-qr"></div>'
    );
    const ta = d.querySelector(".sk-share-ta");
    ta.value = r.text;
    d.querySelector(".sk-x").onclick = () => d.remove();
    d.querySelector(".sk-share-acts").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-s]");
      if (!b) return;
      const act = b.getAttribute("data-s");
      const txt = ta.value;
      if (act === "copy") {
        await copyText(txt);
        const old = b.textContent;
        b.textContent = "已复制 ✓";
        setTimeout(() => { b.textContent = old; }, 1600);
      } else if (act === "md") {
        // 2026-11-10 用户反馈：点「下载 .md」没反应、也不知道存哪了。
        // 根因：原来直接 a.click() 触发浏览器下载，内嵌 WebView 会静默拦掉；
        //       而且 a 没挂到 DOM 上，某些浏览器同样不触发。改成后端真实写盘，
        //       把绝对路径显示出来（点一下就能打开所在文件夹）。
        const mb = d.querySelector(".sk-share-msg");
        const oldTxt = b.textContent;
        b.disabled = true;
        b.textContent = "保存中…";
        let sr = { ok: false, error: "请求失败" };
        try { sr = await call("/api/skills/save_md", { text: txt, name: it.name }); }
        catch (err) { sr = { ok: false, error: String((err && err.message) || err) }; }
        b.disabled = false;
        b.textContent = oldTxt;
        if (sr.ok) {
          mb.className = "sk-share-msg ok";
          mb.innerHTML = "已保存到：" +
            '<a class="path-link" href="javascript:void(0)" data-path="' + esc(sr.path) +
            '" title="点击打开所在文件夹">' + esc(sr.path) + "</a>" +
            "（" + sr.bytes + " 字节，点路径可直接打开）";
        } else {
          // 后端写不了盘时退回浏览器下载，这次挂到 DOM 上并明确告知去哪儿找
          const blob = new Blob([txt], { type: "text/markdown;charset=utf-8" });
          const a = document.createElement("a");
          a.href = URL.createObjectURL(blob);
          a.download = "技能-" + it.name + ".md";
          a.style.display = "none";
          document.body.appendChild(a);
          a.click();
          setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 5000);
          mb.className = "sk-share-msg bad";
          mb.textContent = "后端保存失败（" + (sr.error || "未知原因") +
            "），已改为浏览器下载：请到浏览器的「下载」目录里找「技能-" + it.name + ".md」";
        }
      } else if (act === "qr") {
        const box = d.querySelector(".sk-qr");
        const m = txt.match(/SKILL1:[A-Za-z0-9_\-=]+/);
        box.innerHTML = '<div class="sk-qr-tip">生成中…</div>';
        const q = await call("/api/skills/qr", m ? { text: m[0] } : { id: it.id });
        if (!q.ok) {
          box.innerHTML = '<div class="sk-qr-tip bad">' + esc(q.error || "生成失败") + '</div>';
          return;
        }
        box.innerHTML = '<img class="sk-qr-img" onclick="window.open(this.src)" alt="分享二维码" title="点击看原图" src="' + q.data_url + '">' +
          '<div class="sk-qr-tip">手机扫码 → 复制 → 粘到「导入」里即可原样重建</div>';
      } else if (act === "sys") {
        if (navigator.share) {
          try { await navigator.share({ title: "技能分享：" + it.name, text: txt }); }
          catch (err) {}
        } else {
          await copyText(txt);
          const old = b.textContent;
          b.textContent = "已复制（本机无系统分享）";
          setTimeout(() => { b.textContent = old; }, 2200);
        }
      }
    });
  }

  function openImport() {
    const d = modal(
      '<div class="sk-head"><span class="sk-title">导入技能</span>' +
        '<span class="sk-head-acts"><button type="button" class="btn sm ghost sk-x">关闭</button></span></div>' +
      '<div class="sk-share-tip">把别人发来的整段分享内容粘进来（带 SKILL1: 的分享码也认）。' +
        '重名会自动加「（导入1）」，不会覆盖你已有的技能。</div>' +
      '<textarea class="sk-share-ta sk-import-ta" rows="10" placeholder="粘贴分享内容…"></textarea>' +
      '<div class="sk-acts"><button type="button" class="btn sm sk-do">导入</button></div>' +
      '<div class="sk-msg sk-import-msg"></div>'
    );
    const ta = d.querySelector(".sk-import-ta");
    const msg = d.querySelector(".sk-import-msg");
    d.querySelector(".sk-x").onclick = () => d.remove();
    d.querySelector(".sk-do").onclick = async () => {
      if (!ta.value.trim()) {
        msg.textContent = "先粘贴内容"; msg.className = "sk-msg bad"; return;
      }
      const r = await call("/api/skills/import", { text: ta.value });
      if (!r.ok) {
        msg.textContent = r.error || "导入失败"; msg.className = "sk-msg bad"; return;
      }
      await reload();
      d.remove();
      openId = r.item.id;
      render();
      say("已导入：" + r.item.name, "ok");
    };
  }

  async function reload() {
    try {
      const d = await call("/api/skills");
      items = (d && d.items) || [];
    } catch (err) { items = []; }
    if (openId && !items.some(i => i.id === openId)) openId = null;
  }

  btn.addEventListener("click", async function () {
    layer();
    await reload();
    render();
  });

  // ================== 上下文占用环（2026-11-11）==================
  // 底栏那个小圆环：绿 → 橙 → 红，越接近上限越红。
  // · 容量（limit）由用户自己定（顶栏「⚙ 上下文」/ 性能档位），
  //   所以每次都重新问后端要 —— 换模型、改长度后比例会跟着变；
  // · 到 90% 就**自动压缩**：较早的对话压成要点摘要、最近的原文保留，
  //   这样既不顶爆窗口，又不会失忆（摘要里带着「必须记住」的关键信息）。
  (() => {
    const btn = document.querySelector("#ctxRing");
    const fg = document.querySelector("#ctxRingFg");
    const txt = document.querySelector("#ctxRingTxt");
    if (!btn || !fg || !txt) return;
    const C = 2 * Math.PI * 15.5;        // 圆周长（r=15.5），与 HTML 的 dasharray 一致
    let lastLen = -1, busy = false, compactAt = 0;

    // 0 → 绿；0.7 → 橙；1 → 红，中间线性过渡
    const colorOf = (r) => {
      const g = [34, 197, 94], o = [245, 158, 11], rd = [239, 68, 68];
      const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
      const c = r <= 0.7 ? mix(g, o, Math.max(0, r) / 0.7)
                         : mix(o, rd, Math.min(1, (r - 0.7) / 0.3));
      return "rgb(" + c.join(",") + ")";
    };
    const kk = (n) => (Number(n) >= 10000 ? (Number(n) / 10000).toFixed(1) + "万" : String(Number(n) || 0));

    const paint = (d) => {
      const r = Math.max(0, Math.min(1, Number(d.ratio) || 0));
      fg.style.strokeDashoffset = String(C * (1 - r));
      fg.style.stroke = colorOf(r);
      txt.textContent = r >= 0.995 ? "满" : Math.round(r * 100) + "%";
      txt.style.color = r >= 0.85 ? colorOf(r) : "#9a9aa2";
      btn.title = "上下文占用 " + (r * 100).toFixed(1) + "%\n"
        + "已用 " + kk(d.used) + " / " + kk(d.limit) + " token\n"
        + "· 系统提示 " + kk(d.prompt) + "\n"
        + "· 工具定义 " + kk(d.tools) + "\n"
        + "· 对话历史 " + kk(d.history)
        + (r >= 0.9 ? "\n\n已接近上限，会自动压缩较早的对话（保留要点）" : "");
    };
    const post = async (url, body) => {
      const res = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      return res.json();
    };

    // 会话消息与 sessionId 在**主模块**作用域里，本模块拿不到 —— 走主模块暴露的钩子。
    const st = () => (window.__ctxState ? window.__ctxState() : { messages: [], session: "" });

    async function refresh(force) {
      const s = st();
      const msgs = s.messages || [];
      if (busy) return;
      if (!force && msgs.length === lastLen) return;   // 没变化就不打扰后端
      busy = true;
      try {
        const d = await post("/api/context/usage", { messages: msgs, session: s.session || "" });
        if (!d || !d.ok) return;
        lastLen = msgs.length;
        paint(d);
        // 到 90% 就压：留余量，别等真顶爆（那时这一轮已经塞不下了）
        if (d.ratio >= 0.9 && msgs.length > 4 && (Date.now() - compactAt) > 20000) {
          compactAt = Date.now();
          const r = await post("/api/context/compact",
            { messages: msgs, session: s.session || "", target: 0.6 });
          if (r && r.ok && r.changed && (r.messages || []).length) {
            msgs.length = 0;                      // msgs 就是主模块那个 history 数组本身
            r.messages.forEach((m) => msgs.push(m));
            lastLen = msgs.length;
            if (window.__ctxToast) {
              window.__ctxToast("上下文已自动压缩：保留最近 " + (r.kept || 0)
                + " 条原文 + 较早对话的要点摘要（不会失忆）", "ok");
            }
            const d2 = await post("/api/context/usage", { messages: msgs, session: s.session || "" });
            if (d2 && d2.ok) paint(d2);
          }
        }
      } catch (e) { /* 读不到就保持原样，不打扰用户 */ }
      finally { busy = false; }
    }

    btn.addEventListener("click", () => refresh(true));
    window.addEventListener("model-changed", () => setTimeout(() => refresh(true), 300));
    window.addEventListener("perf-changed", () => setTimeout(() => refresh(true), 300));
    window.addEventListener("focus", () => refresh(false));
    setInterval(() => refresh(false), 1500);      // 只比长度，变了才真的请求
    setTimeout(() => refresh(true), 800);
  })();

  /* ============================================================
     多人协作群（Hive）· 2026-11-13
     ------------------------------------------------------------
     和单机模式共用一个页面，靠「模式标签」切换：
       单机 → 侧栏 6 个原有面板 + 主区聊天
       群聊 → 侧栏只有群列表 + 主区群聊界面
     ⚠️ 切换只改 hidden，不动任何布局骨架（避免又出现"页面被撑变形"）。
     ============================================================ */
  (function () {
    const tabs = document.getElementById("modeTabs");
    if (!tabs) return;

    const SINGLE_PANELS = ["kbPanel", "doclibPanel", "audioPanel",
                           "libraryPanel", "sessionsPanel", "memoryPanel"];
    const el = (id) => document.getElementById(id);

    let mode = "single";
    let curGid = "";
    let groups = [];
    let members = [];
    let myId = "";
    let myDev = "";
    let myName = "";
    let myProto = 0;      // 本机协议版本，用来标出「对方版本比我老」
    let netCls = "idle";  // 当前连接状态类别（online/connecting/offline/error/idle）
    let lastSeq = 0;
    let ws = null;
    let wsRetry = 0;
    let hiveTimer = null;

    function hEsc(s) {
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }

    // 统一请求：body 有就是 POST，没有就是 GET；第三参数可指定 DELETE
    async function api(path, body, method) {
      const opt = { method: method || (body ? "POST" : "GET"), headers: {} };
      if (body) {
        opt.headers["Content-Type"] = "application/json";
        opt.body = JSON.stringify(body);
      }
      const r = await fetch(path, opt);
      if (!r.ok) throw new Error("HTTP " + r.status);
      return await r.json();
    }

    // ---------------------------------------------------------- 浮层
    const modal = el("hiveModal");
    let modalOnOk = null;

    function openModal(opt) {
      el("hiveModalTitle").textContent = opt.title || "";
      el("hiveModalHint").textContent = opt.hint || "";
      const ta = el("hiveModalInput");
      if (opt.input != null) {
        ta.value = opt.input;
        ta.placeholder = opt.placeholder || "";
        ta.hidden = false;
        // 只读：能滚动看全文、能选中复制，但改不了（展示群记忆用）
        ta.readOnly = !!opt.readonly;
        ta.style.height = opt.readonly ? "260px" : "";
        ta.style.overflow = opt.readonly ? "auto" : "";
        // inputMode="password"：边打边整形（大写 + 只留合法字符 + 每 4 位补横杠）
        ta.dataset.mode = opt.inputMode || "";
      } else {
        ta.hidden = true;
        ta.readOnly = false;
        ta.style.height = "";
        ta.style.overflow = "";
      }
      // 第二个输入框（可选）：跨网络入群时填对方地址
      const ex = el("hiveModalExtra");
      if (opt.extra != null) {
        ex.value = opt.extra;
        ex.placeholder = opt.extraPlaceholder || "";
        ex.hidden = false;
      } else { ex.hidden = true; }
      const code = el("hiveModalCode");
      if (opt.code) { code.value = opt.code; code.hidden = false; }
      else { code.hidden = true; }
      // 复制按钮的两种来源：单行 code 框（密码/连接码），或上面的多行文本框
      const cp = el("hiveModalCopy");
      cp.hidden = !(opt.code || opt.copyInput);
      cp.dataset.from = opt.copyInput ? "input" : "code";
      // 精确指定「复制出去的那串字」：不填就复制整个框（旧行为）。
      // 「我的地址」用它，否则会把整段说明文字一起复制走。
      cp.dataset.value = opt.copyValue || "";
      cp.textContent = opt.copyLabel || (opt.copyInput ? "📋 复制" : "📋 复制密码");
      const ok = el("hiveModalOk");
      ok.hidden = !!opt.noOk;
      ok.textContent = opt.okText || "确定";
      modalOnOk = opt.onOk || null;
      modal.hidden = false;
      if (opt.input != null) setTimeout(() => ta.focus(), 50);
    }

    function closeModal() {
      modal.hidden = true;
      modalOnOk = null;
    }

    // 12 位密码手输最容易错：大小写、带空格、漏横杠、把 O/0 看混。
    // 边打边整形 —— 非法字符直接进不去，用户当场就能看出「这个字不是密码里的」。
    // 合法字符集与后端 PW_ALPHABET 完全一致（不含 0、1、I、L、O）。
    (function () {
      const ta = el("hiveModalInput");
      if (!ta) return;
      ta.addEventListener("input", () => {
        if (ta.dataset.mode !== "password") return;
        const atEnd = ta.selectionStart === ta.value.length;
        const raw = (ta.value || "").toUpperCase()
          .replace(/[^23456789ABCDEFGHJKMNPQRSTUVWXYZ]/g, "");
        const v = (raw.match(/.{1,4}/g) || []).join("-").slice(0, 14);
        ta.value = v;
        if (atEnd) { try { ta.setSelectionRange(v.length, v.length); } catch (e) {} }
      });
    })();

    el("hiveModalClose").addEventListener("click", closeModal);
    modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });
    el("hiveModalCopy").addEventListener("click", async () => {
      const b0 = el("hiveModalCopy");
      const src = b0.dataset.from === "input" ? el("hiveModalInput") : el("hiveModalCode");
      // copyValue 优先：只复制那串字，不复制整框
      const v = b0.dataset.value || src.value;
      try { await navigator.clipboard.writeText(v); }
      catch (e) {
        // ⚠️ 用 http://192.168.x.x 这类非安全地址访问时 navigator.clipboard 是
        // undefined，一定走这里。**绝不能** select() 可见的那个大文本框 ——
        // 那会把「【同一 WiFi】…」整段说明一起复制走（用户实测报过）。
        // 用隐藏 textarea 只装要复制的那串字。
        const ta = document.createElement("textarea");
        ta.value = v;
        ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); } catch (_) { /* 忽略 */ }
        ta.remove();
      }
      const b = el("hiveModalCopy");
      const old = b.textContent;
      b.textContent = "已复制 ✓";
      setTimeout(() => { b.textContent = old; }, 1400);
    });
    el("hiveModalOk").addEventListener("click", async () => {
      const fn = modalOnOk;
      const v = el("hiveModalInput").hidden ? "" : el("hiveModalInput").value;
      const ex = el("hiveModalExtra").hidden ? "" : el("hiveModalExtra").value;
      if (fn) {
        const keep = await fn(v, ex);
        if (keep === false) return;
      }
      closeModal();
    });

    // ---------------------------------------------------------- 模式切换
    function setMode(m) {
      mode = m;
      const isHive = m === "hive";
      // 全局拖拽处理在 document 捕获阶段，它要知道现在是不是群聊模式，
      // 才能把文件交给 addFiles 而不是单人模式的附件区。
      window.__hiveMode = isHive;
      Array.prototype.forEach.call(tabs.querySelectorAll(".mode-tab"), (b) => {
        b.classList.toggle("on", b.getAttribute("data-mode") === m);
      });
      // ★ 2026-11-13 用户要求：「群聊模式左侧的工具栏，生成文库、图片库等等都没了」。
      //   原来这里在群聊模式下把 6 个面板全藏了（p.hidden = isHive），
      //   侧栏只剩「协作群」一块，看起来就像工具栏消失了。
      //   现在两种模式左侧**完全一致**，群聊只是多一块「协作群」在最上面。
      SINGLE_PANELS.forEach((id) => {
        const p = el(id);
        if (p) p.hidden = false;
      });
      el("hivePanel").hidden = !isHive;
      el("hiveMain").hidden = !isHive;
      const msgs = document.querySelector(".messages");
      const comp = document.querySelector(".composer");
      if (msgs) msgs.hidden = isHive;
      if (comp) comp.hidden = isHive;
      try { localStorage.setItem("ui_mode", m); } catch (e) { /* 隐私模式 */ }

      if (isHive) {
        loadGroups();
        loadStatus();
        connectWs();
        if (!hiveTimer) hiveTimer = setInterval(loadStatus, 4000);
      } else if (hiveTimer) {
        clearInterval(hiveTimer);
        hiveTimer = null;
      }
    }

    Array.prototype.forEach.call(tabs.querySelectorAll(".mode-tab"), (b) => {
      b.addEventListener("click", () => setMode(b.getAttribute("data-mode")));
    });

    // ---------------------------------------------------------- 状态
    async function loadStatus() {
      try {
        const d = await api("/api/hive/status");
        paintStatus(d);
      } catch (e) { /* 后端没起来就保持原样 */ }
    }

    // 连接状态 → 灯的颜色 + 一句人话。
    // 四态：online（绿）/ connecting（黄闪）/ offline（灰）/ error（红）。
    // 「离线」和「异常」必须分开：前者是正常断线会自愈，后者是连不上、要人管。
    function netInfo(c) {
      // 2026-11-13：没有服务器了，这里说的是「直连了几个人」。
      // peers = 当前真实建连的对端数（不是成员总数 —— 成员可能没上线）。
      const st = c.state || (c.connected ? "online" : "offline");
      const lat = c.latency_ms ? " · " + Math.round(c.latency_ms) + "ms" : "";
      const n = Number(c.peers || 0);
      if (st === "error") {
        return { cls: "error", text: "连不上" + (c.error ? "：" + c.error : "") };
      }
      if (st === "online" && n > 0) {
        let s = "已直连 · " + n + " 人在线" + lat;
        if (c.compat === "older") s += " · 对方版本较老";
        else if (c.compat === "newer") s += " · 对方版本较新";
        return { cls: "online", text: s };
      }
      if (c.queued) {
        return { cls: "offline",
          text: "还没有人在线 · " + c.queued + " 条待发" };
      }
      return { cls: "idle",
        text: "还没有人连上（同一 WiFi 会自动发现，跨网络用连接码）" };
    }

    // 身份冲突（2026-11-13）：另一台机器和本机共用同一个 user_id。
    // 典型原因：把整个程序目录拷给了别人，data/hive/profile.json 一起带过去了。
    function paintIdConflict(cf) {
      const box = el("hiveIdWarn");
      if (!box) return;
      if (!cf) { box.hidden = true; return; }
      box.hidden = false;
      const t = el("hiveIdWarnText");
      if (t) {
        t.textContent = "身份冲突：另一台机器（" + (cf.addr || "?") + "）的 user_id 和本机一样，"
          + "多半是把整个程序目录拷过去了。这会让双方消息互相显示成「自己发的」。";
      }
    }

    function paintStatus(d) {
      if (!d || !d.ok) return;
      myId = d.hive.user_id;
      myName = d.hive.name;
      const c = d.client || {};
      myProto = c.proto || myProto;
      myDev = c.dev || "";
      // 身份冲突：对方和本机 user_id 一样但不是这台机器（拷贝了整个目录）
      paintIdConflict(c.uid_conflict);

      // 头部状态灯
      const ni = netInfo(c);
      if (ni.cls !== netCls) {
        netCls = ni.cls;
        renderGroups();          // 侧栏群列表的点也跟着变色
      }
      const net = el("hiveNet");
      if (net) {
        net.className = "hive-net " + ni.cls;
        const nt = el("hiveNetText");
        if (nt) nt.textContent = ni.text;
        net.title = [
          "方式：P2P 直连（不经过任何服务器）",
          "监听端口 " + (c.port || "?") + " · 局域网 " + (c.lan_ip || "?"),
          "协议 v" + (c.proto || "?") + " · 在线 " + (c.peers || 0) + " 人",
          c.queued ? c.queued + " 条消息等对方上线" : "",
          c.error ? "最近错误：" + c.error : "",
        ].filter(Boolean).join("\n");
      }

      // 侧栏菜单里那行文字也同步（详细版）
      const line = el("hiveStatusLine");
      if (line) {
        const bits = [ni.text];
        if (c.url) bits.push(c.url);
        if (c.queued) bits.push(c.queued + " 条待发");
        if (c.error && ni.cls !== "online") bits.push("上次错误：" + c.error);
        line.textContent = bits.join(" · ");
      }

      // 成员在线状态：status 带回来的 peers 只对「当前连着的那个群」有效
      if (Array.isArray(d.peers) && d.peers.length && curGid && c.gid === curGid) {
        members = d.peers;
        const side = el("hiveSide");
        if (side && !side.hidden) renderMembers();
      }

      if (curGid) {
        const meta = el("hiveGroupMeta");
        const g = (d.hive.group_list || []).find((x) => x.gid === curGid);
        if (meta && g) {
          meta.textContent = (g.kfp ? "指纹 " + g.kfp + " · " : "")
            + (g.owner === myId ? "我是群主" : "群主 " + (g.owner_name || "?"))
            + " · " + (g.members || 0) + " 人";
          // 身份/角色可能变（换身份、被转成管理员），按钮可见性跟着刷
          const db = el("hiveDelBtn");
          if (db) db.hidden = !(g.owner === myId);
        }
      }
    }

    // ---------------------------------------------------------- 群列表
    async function loadGroups() {
      try {
        const d = await api("/api/hive/groups");
        groups = d.groups || [];
        renderGroups();
        if (!curGid && groups.length) openGroup(groups[0].gid);
      } catch (e) { /* 忽略 */ }
    }

    // ---------------------------------------------------------- 群产物文件夹
    // 用户要求（2026-11-15）：每个群聊旁边有一个产物文件夹，AI 产出的东西
    // 统一下发到那里，任何群成员都能打开或下载。
    // 存储在后端 data/hive/groups/<gid>/artifacts/，与用户自己上传的 files/ 分开。
    let artGid = "";

    // ★ 2026-11-15：每个群「AI 正在工作」的实时状态 —— gid -> {mid, phase, asker, chars, ts}
    //   为什么需要：hd_stream 原来只在 `d.gid === curGid` 时才处理，没打开那个群
    //   就整帧丢掉 —— 成员在别的群 / 单聊界面时，完全不知道「群里 AI 正在跑」。
    //   现在无论看哪个群都先记状态，群列表上直接显示「⚙ AI 工作中」。
    const hdLiveByGid = {};

    function openArtifacts(gid) {
      if (!gid) { showToast("先选一个群", "warn"); return; }
      artGid = gid;
      const g = groups.find((x) => x.gid === gid);
      el("hiveArtGroup").textContent = g ? g.name : gid;
      el("hiveArt").hidden = false;
      bindArtDrop();
      loadArtifacts();
    }

    async function loadArtifacts() {
      const box = el("hiveArtList");
      if (!box || !artGid) return;
      box.innerHTML = '<div class="hive-art-item"><span class="hive-art-main">'
        + '<span class="hive-art-name">正在读取…</span></span></div>';
      let d;
      try {
        d = await api("/api/hive/" + encodeURIComponent(artGid) + "/artifacts");
      } catch (e) {
        box.innerHTML = '<div class="hive-art-item"><span class="hive-art-main">'
          + '<span class="hive-art-name">读取失败：' + hEsc(e.message) + "</span></span></div>";
        return;
      }
      if (!d || !d.ok) {
        box.innerHTML = '<div class="hive-art-item"><span class="hive-art-main">'
          + '<span class="hive-art-name">读取失败：' + hEsc((d && d.error) || "未知错误")
          + "</span></span></div>";
        return;
      }
      const list = d.artifacts || [];
      el("hiveArtHint").textContent = list.length
        ? ("共 " + list.length + " 个产物 · " + fmtSize(d.bytes)
           + "。任何群成员都能在这里打开或下载（文件本体各人本地各存一份）。")
        : "还没有产物。在群里 @hd 让它画张图、写个文档、做个网站，成品会自动出现在这里。";
      const gid = artGid;
      const base = "/api/hive/" + encodeURIComponent(gid) + "/files/";
      box.innerHTML = list.map((m) => {
        const fid = hEsc(m.fid || "");
        const nm = m.name || "文件";
        let ico = fileIco(m);
        if ((m.kind || "") === "image") ico = "🖼";
        else if ((m.kind || "") === "video") ico = "🎬";
        const ts = Number(m.ts || 0) * 1000;
        const when = ts ? new Date(ts).toLocaleString("zh-CN", {
          month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
        }) : "";
        // local=false：本机没有本体（后入群 / 换机器），点开会自动向群里要
        const sub = [fmtSize(m.size), when, m.source || "", m.by_name || "",
          m.local === false ? "本机暂无 · 点开自动补发" : ""]
          .filter(Boolean).join(" · ");
        return '<div class="hive-art-item">'
          + '<span class="hive-art-ico">' + ico + "</span>"
          + '<span class="hive-art-main">'
          + '<span class="hive-art-name" title="' + hEsc(nm) + '">' + hEsc(nm) + "</span>"
          + '<span class="hive-art-sub">' + hEsc(sub) + "</span>"
          + "</span>"
          + '<span class="hive-art-acts">'
          + '<button type="button" class="btn sm ghost" data-view="' + fid
          + '" data-name="' + hEsc(nm) + '" title="打开看看">打开</button>'
          + '<button type="button" class="btn sm ghost" data-dl="' + fid
          + '" data-name="' + hEsc(nm) + '" title="下载保存到本机">⬇</button>'
          // 删除（2026-11-15）：默认只删本机这一份释放磁盘；
          // **按住 Shift 点**才让全群一起删（后端 broadcast=1）。
          + '<button type="button" class="btn sm ghost hive-art-del" data-adel="' + fid
          + '" data-name="' + hEsc(nm)
          + '" title="删除本机这份（按住 Shift 点 = 让全群一起删）">🗑</button>'
          + "</span></div>";
      }).join("");
      // 取文件本体：先探测，再决定是显示还是提示补发。
      // 不能直接用 <a download> —— 后端返回 425「正在向群成员补发」时，
      // 浏览器会把那段提示文字当成文件存下来（用户拿到一个坏的 txt）。
      async function grab(fid, name, asDownload) {
        const u = base + encodeURIComponent(fid) + (asDownload ? "?download=1" : "");
        let r;
        try {
          r = await fetch(u);
        } catch (e) {
          showToast("取文件失败：" + e.message, "warn");
          return;
        }
        if (r.status === 425) {
          showToast("本机还没有这份文件，已向群里请求补发 —— 等几秒再点一次", "warn");
          return;
        }
        if (!r.ok) {
          showToast("这份文件暂时拿不到（" + r.status + "）", "warn");
          return;
        }
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        if (asDownload) {
          const a = document.createElement("a");
          a.href = url;
          a.download = name || "file";
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 30000);
        } else {
          window.open(url, "_blank");
          setTimeout(() => URL.revokeObjectURL(url), 60000);
        }
      }
      Array.prototype.forEach.call(box.querySelectorAll("[data-view]"), (b) => {
        b.addEventListener("click", () => grab(b.getAttribute("data-view"),
          b.getAttribute("data-name"), false));
      });
      Array.prototype.forEach.call(box.querySelectorAll("[data-dl]"), (b) => {
        b.addEventListener("click", () => grab(b.getAttribute("data-dl"),
          b.getAttribute("data-name"), true));
      });
      // 删除（2026-11-15）：ev.shiftKey 决定是"只删本机"还是"全群一起删"
      Array.prototype.forEach.call(box.querySelectorAll("[data-adel]"), (b) => {
        b.addEventListener("click", (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          delArtifact(b.getAttribute("data-adel"), b.getAttribute("data-name"),
            !!ev.shiftKey);
        });
      });
    }

    // 删一个产物。allMembers=true 时才广播给全群（用户要求：默认只删本机）
    async function delArtifact(fid, name, allMembers) {
      const gid = artGid;
      if (!gid || !fid) return;
      const tip = allMembers
        ? "⚠️ 你按住了 Shift：这会让**群里每个成员**都把「" + (name || fid)
          + "」删掉。\n\n确定要全员删除吗？"
        : "只删本机这一份「" + (name || fid) + "」？\n\n"
          + "别人那份不受影响。\n（想全群一起删，就按住 Shift 再点一次 🗑）";
      if (!confirm(tip)) return;
      try {
        const d = await api("/api/hive/" + encodeURIComponent(gid) + "/artifacts/"
          + encodeURIComponent(fid) + (allMembers ? "?broadcast=1" : ""),
          null, "DELETE");
        if (!d || !d.ok) throw new Error((d && d.error) || "删除失败");
        toast(allMembers ? "已通知全群删除：" + (name || fid) : "已删除本机这份：" + (name || fid));
      } catch (e) {
        toast("删除失败：" + (e && e.message ? e.message : e), "warn");
        return;
      }
      loadArtifacts();
    }

    // ---------------------------------------------------------- 拖拽 / 导入进群文件夹
    // 用户要求（2026-11-15）：「直接拖曳文件或导入文件进去，广播到每一位成员，
    // 大小不被限制」。走 hiveUploadBig（4MB 分片 + 断点续传），
    // 导入完成后后端会立刻分片广播本体，其他成员第一时间各存一份。
    function bindArtDrop() {
      const drop = el("hiveArtDrop"), inp = el("hiveArtInput"), pick = el("hiveArtPick");
      if (!drop || drop.dataset.bound === "1") return;
      drop.dataset.bound = "1";
      if (pick && inp) pick.addEventListener("click", () => inp.click());
      if (inp) {
        inp.addEventListener("change", () => {
          const fs = Array.prototype.slice.call(inp.files || []);
          inp.value = "";
          artUpload(fs);
        });
      }
      ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault(); e.stopPropagation(); drop.classList.add("over");
      }));
      ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault(); e.stopPropagation(); drop.classList.remove("over");
      }));
      drop.addEventListener("drop", (e) => {
        const dt = e.dataTransfer;
        let fs = [];
        if (dt && dt.files && dt.files.length) fs = [...dt.files];
        else if (dt && dt.items) {
          for (const it of dt.items) {
            if (it.kind === "file") { const f = it.getAsFile(); if (f) fs.push(f); }
          }
        }
        artUpload(fs);
      });
    }

    async function artUpload(files) {
      const arr = Array.prototype.slice.call(files || []);
      if (!arr.length) return;
      if (!artGid) { toast("先选一个群", "warn"); return; }
      const gid = artGid;
      const prog = el("hiveArtProg");
      if (prog) prog.hidden = false;
      let done = 0;
      for (const f of arr) {
        try {
          await hiveUploadBig(gid, f, {
            tag: "ai", source: "本机上传",
            onProgress: (p) => {
              if (!prog) return;
              const pct = p.total ? Math.round(p.got * 100 / p.total) : 0;
              const head = p.phase === "done" ? "✅ 完成" : (pct + "%");
              const tag = (p.resumed && p.phase === "start") ? "（断点续传）" : "";
              prog.innerHTML = "📤 " + hEsc(p.name) + "　" + head + " " + tag
                + '　<span style="opacity:.7">' + p.got + "/" + p.total + " 片</span>"
                + '<div class="hap-bar"><div class="hap-fill" style="width:'
                + pct + '%"></div></div>';
            },
          });
          done++;
        } catch (e) {
          alert("「" + f.name + "」上传失败：" + (e && e.message ? e.message : e));
        }
      }
      if (prog) {
        prog.innerHTML = "✅ 已导入 " + done + " 个文件，正在分片广播给所有成员…";
        setTimeout(() => { prog.hidden = true; prog.innerHTML = ""; }, 4000);
      }
      loadArtifacts();
    }

    function renderGroups() {
      const box = el("hiveGroupList");
      if (!box) return;
      if (!groups.length) {
        // 空状态要说清「我现在该点哪个」，而不是只陈述「还没有群」。
        box.innerHTML = '<div class="hive-empty2">'
          + '<b>还没有群</b>'
          + '<span>自己开一个 → 点上面的「＋ 建群」，输个名字就行</span>'
          + '<span>别人拉你 → 点「🔑 密码入群」，输他给你的 12 位密码</span>'
          + '</div>';
        return;
      }
      box.innerHTML = groups.map((g) => {
        const isCur = g.gid === curGid;
        const on = isCur ? " on" : "";
        const owner = g.owner === myId ? "群主" : (g.owner_name || "");
        // 只有当前群在 P2P 网络里，其它群不知道状态 → 保持中性灰
        let dot = "";
        if (isCur) dot = netCls === "idle" ? " offline" : " " + netCls;
        const stTxt = isCur
          ? (netCls === "online" ? "在线" : netCls === "connecting" ? "连接中"
            : netCls === "error" ? "连不上" : "离线")
          : "";
        return '<div class="hive-item' + on + '" data-gid="' + hEsc(g.gid) + '"'
          + (isCur ? ' title="' + hEsc(g.name + " · " + stTxt) + '"' : "")
          + ">"
          + '<span class="hi-dot' + dot + '"></span>'
          + '<span class="hi-name">' + hEsc(g.name) + "</span>"
          + '<span class="hi-meta">' + hEsc(owner) + " · " + (g.members || 0) + "人</span>"
          // AI 正在这个群里跑任务 → 即使当前没打开它也要看得见（2026-11-15）
          + (hdLiveByGid[g.gid]
            ? '<span class="hi-live" title="AI 正在这个群里工作">⚙</span>' : "")
          // 产物文件夹入口（2026-11-15）：就挂在群名这一行右端，
          // 用户说的「群聊旁边」就是这个位置 —— 不用先点进群才能看产物。
          + '<button type="button" class="hi-art" data-art="' + hEsc(g.gid) + '"'
          + ' title="「' + hEsc(g.name) + '」的产物文件夹">📁</button>'
          + "</div>";
      }).join("");
      Array.prototype.forEach.call(box.querySelectorAll(".hive-item"), (it) => {
        it.addEventListener("click", () => openGroup(it.getAttribute("data-gid")));
      });
      // 产物按钮必须 stopPropagation：不拦的话点它等于点整个条目，
      // 会顺手把群切过去（用户只是想看产物，不想换群）。
      Array.prototype.forEach.call(box.querySelectorAll(".hi-art"), (b) => {
        b.addEventListener("click", (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
          openArtifacts(b.getAttribute("data-art"));
        });
      });
    }

    // ---------------------------------------------------------- 打开群
    async function openGroup(gid) {
      curGid = gid;
      lastSeq = 0;
      renderGroups();
      const g = groups.find((x) => x.gid === gid);
      el("hiveGroupName").textContent = g ? g.name : gid;
      // 删除群只有群主能点：不是群主就干脆不显示（比点了报错友好）
      const delBtn = el("hiveDelBtn");
      if (delBtn) delBtn.hidden = !(g && g.owner === myId);
      el("hiveMsgs").innerHTML = '<p class="hint">正在读取消息…</p>';
      try {
        const d = await api("/api/hive/" + encodeURIComponent(gid)
          + "/messages?since=0&limit=200");
        members = d.members || [];
        const list = d.messages || [];
        lastSeq = list.reduce((a, m) => Math.max(a, m.seq || 0), 0);
        renderMsgs(list);
        renderMembers();
      } catch (e) {
        el("hiveMsgs").innerHTML = '<p class="hint">读消息失败：' + hEsc(e.message) + "</p>";
      }
      // 启动 P2P 网络：不传地址 = 局域网模式（UDP 广播自动发现同群的人）。
      // 完全不需要服务器，也不会有「没配地址就收不到」这种事。
      try {
        const cn = await api("/api/hive/connect", { gid: gid });
        // 老群（二维码时代）迁移到密码体系时会顺手生成密码，这里提醒一次，
        // 否则群主根本不知道密码是多少，也没法告诉别人。
        const mg = (cn && cn.migrate) || {};
        if (mg.migrated && mg.password) {
          setTimeout(() => {
            alert("这个群已启用「12 位密码进群」✅\n\n"
              + "入群密码：" + mg.password + "\n\n"
              + "把它告诉对方，他点「🔑 密码入群」输进去就能进。\n"
              + "（随时可以点右上角「🔑 密码」再看一次或重置）");
          }, 400);
        }
      } catch (e) { /* 忽略 */ }
      loadStatus();
      connectWs();
    }

    // ---------------------------------------------------------- 消息
    //
    // ★ 正文**复用单人模式的 renderFinal**（代码高亮 + 每块复制按钮 + 可点链接
    //   + 图片 + 表格 + Markdown 排版），不再自己写一套简易版 —— 用户要求
    //   两个模式「完全统一甚至更好」。群聊额外多的只有：谁说的、附件、引用、
    //   以及消息操作条（复制 / 引用 / 朗读）。
    //
    // ⚠️ 系统消息和「看不懂的新类型」**必须走纯文本**：它们是保真优先，
    //    走 Markdown 渲染反而可能把对方原样写的内容改形。

    // 当前这批消息的索引：引用块要按 mid 找回原文
    let msgIndex = {};
    let quoteMsg = null;

    function fmtSize(n) {
      n = Number(n) || 0;
      if (n < 1024) return n + " B";
      if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
      return (n / 1048576).toFixed(1) + " MB";
    }
    function fileIco(f) {
      const n = String((f && f.name) || "").toLowerCase();
      if (/\.pdf$/.test(n)) return "📕";
      if (/\.(docx?|rtf)$/.test(n)) return "📘";
      if (/\.(xlsx?|csv)$/.test(n)) return "📗";
      if (/\.(pptx?)$/.test(n)) return "📙";
      if (/\.(zip|rar|7z|tar|gz)$/.test(n)) return "🗜";
      if (/\.(py|js|ts|java|c|cpp|go|rs|json|html|css|md|txt|log|yml|yaml)$/.test(n)) return "📄";
      if ((f && f.kind) === "audio") return "🎵";
      return "📎";
    }

    function fileCards(m) {
      const fs = (m && m.files) || [];
      if (!fs.length) return "";
      const base = "/api/hive/" + encodeURIComponent(curGid) + "/files/";
      const out = [];
      fs.forEach((f) => {
        if (!f || !f.fid) return;
        const url = base + encodeURIComponent(f.fid);
        const nm = hEsc(f.name || "文件");
        // 📡 点对点直传：大文件走这条，**不经服务器**
        const p2p = '<button type="button" class="hf-p2p" data-p2p="' + hEsc(f.fid)
          + '" data-name="' + nm + '" title="点对点直传（G 级大文件，不经服务器）">📡</button>';
        if (f.kind === "image") {
          out.push('<span class="hf-wrap"><a href="' + url + '" target="_blank" rel="noopener">'
            + '<img class="hive-file-img" src="' + url + '" alt="' + nm + '" loading="lazy"></a>'
            + p2p + "</span>");
        } else if (f.kind === "video") {
          out.push('<span class="hf-wrap"><video class="hive-file-video" src="' + url
            + '" controls preload="metadata"></video>' + p2p + "</span>");
        } else if (f.kind === "audio") {
          out.push('<span class="hf-wrap"><audio src="' + url
            + '" controls preload="metadata" style="max-width:320px"></audio>' + p2p + "</span>");
        } else {
          out.push('<a class="hive-file-doc" href="' + url + '" download>'
            + '<span class="hf-ico">' + fileIco(f) + "</span>"
            + '<span class="hf-meta"><span class="hf-name">' + nm + "</span>"
            + '<span class="hf-size">' + fmtSize(f.size) + "</span></span>"
            + '<span class="hf-dl">⬇</span></a>' + p2p);
        }
      });
      return out.length ? '<div class="hive-files">' + out.join("") + "</div>" : "";
    }

    function refBlock(m) {
      if (!m || !m.ref) return "";
      const r = msgIndex[m.ref] || {};
      const who = hEsc(r.name || "成员");
      const t = String(r.text || "").replace(/\s+/g, " ").slice(0, 90) || "（原消息）";
      return '<div class="hive-ref"><b>' + who + "</b>：" + hEsc(t) + "</div>";
    }

    function mkAct(label, fn) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.onclick = (e) => { e.stopPropagation(); fn(); };
      return b;
    }

    async function copyText(t, box) {
      try { await navigator.clipboard.writeText(t); }
      catch (e) {
        const ta = document.createElement("textarea");
        ta.value = t;
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); } catch (_) { /* 忽略 */ }
        ta.remove();
      }
      // 反馈只改第一个按钮的文字，**不重建 innerHTML** ——
      // 重建会把按钮的 onclick 一起冲掉，之后就点不动了。
      const b = box && box.querySelector("button");
      if (b) {
        const o = b.textContent;
        b.textContent = "已复制 ✓";
        setTimeout(() => { try { b.textContent = o; } catch (_) { /* 忽略 */ } }, 1200);
      }
    }

    function setQuote(m) {
      quoteMsg = m;
      const bar = el("hiveQuoteBar");
      const tx = el("hiveQuoteTxt");
      if (!bar || !tx) return;
      const t = String(m.text || "").replace(/\s+/g, " ").slice(0, 60);
      tx.textContent = (m.name || "成员") + "：" + (t || "（附件消息）");
      bar.hidden = false;
      try { el("hiveText").focus(); } catch (e) { /* 忽略 */ }
    }

    function clearQuote() {
      quoteMsg = null;
      const bar = el("hiveQuoteBar");
      if (bar) bar.hidden = true;
    }

    function msgNode(m) {
    // ★ 2026-11-15：群聊里的「代码改动」卡片。
    //   用户反馈「群里造软件时看不到任何代码」—— 根因是后端压根没把
    //   selfdev / workspace 事件推给前端（单聊里 6452 行会渲染 diff 卡片）。
    //   这里用**和单人模式完全相同的一套 class**（.sd-list/.sd-row/.sd-pre），
    //   默认只占一行摘要，点「详情」才展开 diff，不会把聊天区撑变形。
    function codeChangesHtml(items) {
      const list = (items || []).filter((x) => x && (x.rel || x.project));
      if (!list.length) return "";
      let add = 0, del = 0;
      list.forEach((x) => {
        add += Number(x.added || 0); del += Number(x.removed || 0);
      });
      return '<div class="sd-list"><div class="sd-list-head">'
        + '<span class="sd-list-arrow">▾</span>'
        + '<span class="sd-list-title">🛠 本轮代码改动</span>'
        + '<span class="sd-list-sum">' + list.length + " 处 · "
        + '<span class="sd-add">+' + add + '</span> <span class="sd-del">−' + del
        + "</span></span></div>"
        + '<div class="sd-list-body">' + codeRowsHtml(list) + "</div></div>";
    }

    // 只生成「每个文件一行」那部分：实时卡片要往已有列表里追加，复用它。
    function codeRowsHtml(items) {
      const list = items || [];
      let rows = "";
      list.forEach((x, i) => {
        const actName = (x.type === "selfdev")
          ? (x.act === "apply" ? "代码模型重写"
            : (x.act === "patch" ? "局部替换" : "写入"))
          : (x.act === "project" ? "新建项目" : "写入文件");
        const rel = String(x.rel || x.project || "");
        const diff = String(x.diff || "");
        const body = diff ? diff.split("\n").map((ln) => {
          const esc = hEsc(ln);
          if (ln.indexOf("+++") === 0 || ln.indexOf("---") === 0
              || ln.indexOf("@@") === 0) return '<span class="l-hdr">' + esc + "</span>";
          if (ln.indexOf("+") === 0) return '<span class="l-add">' + esc + "</span>";
          if (ln.indexOf("-") === 0) return '<span class="l-del">' + esc + "</span>";
          return esc;
        }).join("\n") : "（没有差异内容；成品文件在群产物文件夹里）";
        rows += '<div class="sd-row" data-i="' + i + '">'
          + '<div class="sd-head"><span class="sd-badge">🛠 ' + hEsc(actName) + "</span>"
          + '<span class="sd-rel" title="' + hEsc(rel) + '">' + hEsc(rel) + "</span>"
          + '<span class="sd-stat"><span class="sd-add">+' + Number(x.added || 0)
          + '</span> <span class="sd-del">−' + Number(x.removed || 0) + "</span></span>"
          + '<button class="sd-toggle" type="button">详情 ▾</button></div>'
          + '<div class="sd-body" hidden><pre class="sd-pre">' + body + "</pre></div>"
          + "</div>";
      });
      return rows;
    }

    // 交互：点列表头收起整列；点「详情」或整行展开该文件的 diff。
    // 每次 innerHTML 重建都会产生新的 .sd-list 节点，所以用节点上的 __bound 判重。
    function bindCodeChanges(root) {
      if (!root) return;
      const list = root.querySelector(".sd-list");
      if (!list || list.__bound) return;
      list.__bound = true;
      const head = list.querySelector(".sd-list-head");
      const body = list.querySelector(".sd-list-body");
      if (head && body) {
        head.addEventListener("click", () => {
          const closed = !body.hidden;
          body.hidden = closed;
          head.querySelector(".sd-list-arrow").textContent = closed ? "▸" : "▾";
        });
      }
      list.querySelectorAll(".sd-row").forEach((row) => {
        const tg = row.querySelector(".sd-toggle");
        const bd = row.querySelector(".sd-body");
        const hd = row.querySelector(".sd-head");
        if (!tg || !bd) return;
        const toggle = () => {
          bd.hidden = !bd.hidden;
          tg.textContent = bd.hidden ? "详情 ▾" : "收起 ▴";
        };
        tg.addEventListener("click", (e) => { e.stopPropagation(); toggle(); });
        if (hd) hd.addEventListener("click", (e) => { if (e.target !== tg) toggle(); });
      });
    }

      const wrap = document.createElement("div");
      const type = m.type || "text";
      // ★ 2026-11-13 用户要求：「单人和群聊的版式必须完全一样」。
      //   所以这里直接复用单人模式的 class（.msg.bot / .msg.user / .bubble），
      //   不再另起一套 .hive-msg / .hmsg-bubble —— 两套样式迟早走样。
      //   只有系统消息保留 .hive-msg.sys：单人模式没有系统消息，它必须居中。
      // ★ 2026-11-13 用户反馈：「ai 的回答为什么会在右边？右边只能是用户的回答」。
      //   根因：AI 消息的 m.from 记的是**唤醒者**（谁 @ 的 hd），所以
      //   `m.from === myId` 成立 → 被判成「自己发的」→ 靠右绿气泡。
      //   正确规则：AI 回答**永远靠左**；只有「我自己说的话」靠右。
      //   剩下的人（其他成员）靠左，但用白底黑字气泡与 AI 区分开。
      const isAI = (type === "ai");
      const isMine = !isAI && m.from === myId && (!m.dev || !myDev || m.dev === myDev);
      let cls = (type === "system") ? "hive-msg sys"
        : isAI ? "msg bot"
        : isMine ? "msg user"
        : "msg member";
      if (type === "unknown") cls += " unknown";
      wrap.className = cls;
      wrap.setAttribute("data-mid", m.id || m.mid || "");
      // 跨版本：对方用更新版本发来的类型，本机不认识 —— **照样显示原文**，
      // 只标一句「你的版本看不懂」，而不是让消息凭空消失。
      // AI 消息的 m.name 记的是**唤醒者**的名字，直接显示就成了「我（由我唤醒）」，
      // 看着像自己发的。这里统一显示「@hd（由 我 唤醒）」。
      const whoName = isAI ? "🤖 @hd" : (m.name || m.from || "?");
      const who = type === "system" ? ""
        : '<span class="hmsg-who">' + hEsc(whoName)
          + (!isAI && m.from === myId && m.dev && myDev && m.dev !== myDev
            ? '<span class="hmsg-dup">（同身份的另一台设备）</span>' : "")
          + (isAI && m.by ? "（由 " + hEsc(m.by) + " 唤醒）" : "")
          + (type === "unknown"
            ? "（" + hEsc(m.orig_type || "新类型") + " · 你的版本看不懂，已按原文显示）"
            : "")
          + (m.pending ? " · 待发送" : "") + "</span>";
      // 思考过程：**默认收起**。它可能几千字，展开会把整个聊天记录冲走；
      // 但必须存下来且能点开 —— 后来进群的人也要能回看当时模型在想什么。
      let think = "";
      if (type === "ai" && m.thinking) {
        const tc = String(m.thinking).length;
        const dur = m.dur_ms ? " · 耗时 " + (m.dur_ms / 1000).toFixed(1) + "s" : "";
        // 和单人模式**同一个结构**：.bubble.think-hdr + .think-body，
        // 点击折叠、带过渡动画、位置也在正文气泡正上方（原来是 details.hmsg-think，
        // 原生折叠条，样式和位置都和单人模式不同 —— 用户截图指出来的就是这里）。
        think = '<div class="bubble think-hdr"><span>🧠 思考过程（'
          + tc + " 字" + dur + '）</span><span class="arrow">▸</span></div>'
          + '<div class="think-body">'
          + hEsc(m.thinking).replace(/\n/g, "<br>") + "</div>";
      }
      if (type === "ai" && m.cancelled) {
        think = '<div class="hmsg-cancel">⏹ 这次任务被取消了</div>' + think;
      }
      const ts = m.ts ? new Date(m.ts * 1000).toLocaleTimeString("zh-CN",
        { hour: "2-digit", minute: "2-digit" }) : "";

      // ★ 2026-11-15：代码改动卡片 —— 放在思考之下、正文之上。
      //   和单人模式位置一致（单人也是接在回答气泡后面那一列），
      //   默认只占一行摘要，不会把聊天记录冲走。
      const codesHtml = (type === "ai" && m.codes) ? codeChangesHtml(m.codes) : "";
      wrap.innerHTML = who + think
        + (codesHtml ? '<div class="hmsg-codes">' + codesHtml + "</div>" : "")
        + refBlock(m)
        + '<div class="bubble hmsg-body"></div>'
        + '<div class="hive-acts"></div>'
        + (ts ? '<span class="hmsg-ts">' + ts + "</span>" : "");

      // 思考卡片：点一下展开/收起（交互和单人模式一致，带 CSS 过渡）
      const th = wrap.querySelector(".think-hdr");
      if (th) {
        const tb = wrap.querySelector(".think-body");
        th.addEventListener("click", () => {
          const open = tb.classList.contains("open");
          tb.classList.toggle("open", !open);
          th.querySelector(".arrow").textContent = open ? "▸" : "▾";
        });
      }

      // 代码改动卡片：绑定折叠交互（和单人模式的 sd-card 行为一致）
      try { bindCodeChanges(wrap.querySelector(".hmsg-codes")); } catch (e) { /* 忽略 */ }

      const bubble = wrap.querySelector(".hmsg-body");
      const raw = String(m.text == null ? "" : m.text);
      if (type === "system" || type === "unknown" || m.pending) {
        bubble.textContent = raw;
        bubble.style.whiteSpace = "pre-wrap";
      } else {
        try { renderFinal(bubble, raw, "", true); }
        catch (e) {
          bubble.textContent = raw;
          bubble.style.whiteSpace = "pre-wrap";
        }
      }
      const fh = fileCards(m);
      if (fh) bubble.insertAdjacentHTML("beforeend", fh);

      const acts = wrap.querySelector(".hive-acts");
      if (type !== "system" && (raw || (m.files || []).length)) {
        if (raw) {
          acts.appendChild(mkAct("复制", () => copyText(raw, acts)));
          acts.appendChild(mkAct("引用", () => setQuote(m)));
        }
        if (type === "ai" && raw) {
          const b = mkAct("🔊", () => {});
          b.title = "朗读这段";
          b.onclick = (e) => { e.stopPropagation(); ttsPlay(raw, b); };
          acts.appendChild(b);
        }
        if (!acts.children.length) acts.remove();
      } else {
        acts.remove();
      }
      return wrap;
    }

    // ---------------------------------------------------------- @hd 实时进度
    // 每个正在跑的任务一张卡片：思考区和正文区边跑边刷新。
    // 用 mid 做 key —— 多人同时 @ 时各看各的（执行端是串行的，但卡片要分开）。
    const hdCards = {};

    // ★ 2026-11-15：思考框的增量渲染（hdCur / hdThinkAppend / hdThinkSet /
    //   hdThinkSeal 四个函数）已删除 —— 这套逻辑现在只有 livecard.js 的
    //   makeSession() 里一份，单聊和群聊共用。

    function hdEnsure(f) {
      const mid = f.mid || "?";
      let c = hdCards[mid];
      const box = el("hiveMsgs");
      if (c) {
        // ★ 2026-11-15 真 bug（实测抓到）：进群/刷新消息时 renderMsgs() 会
        //   `box.innerHTML = ""`，把**还在跑**的实时卡片一起冲掉。
        //   思考框因为已经 dock 到 body 上而幸存 → 出现「思考还在、工具条和正文没了」。
        //   这里**不重建**（重建会丢掉已收到的内容），把丢的那几块挂回去。
        // ⚠️ 只在 renderMsgs 打过标记时才检查（原来每帧两次全树查询）。
        if (c._lost) {
          c._lost = false;
          const docked = c.thinkNode && c.thinkNode.parentNode === document.body;
          if (docked) {
            // 思考框浮着（幸存）→ 其余几块按原顺序补回消息流
            [c.who, c.toolWrap, c.mediaWrap, c.answerWrap].forEach((n) => {
              if (n && n.parentNode !== box) box.appendChild(n);
            });
          } else {
            c.mount(box);        // 全部丢了 → 按单聊顺序整体重挂
            if (typeof hvThinkFollow !== "undefined" && hvThinkFollow) hvDock(c.thinkNode);
          }
        }
        return c;
      }
      const empty = box.querySelector(".hive-empty");
      if (empty) empty.remove();

      // ★★ 2026-11-15（用户要求）：「群功能彻底与单人模式统一，前端用完全一样的代码」。
      //   这里**不再手写 DOM** —— 卡片结构、思考卡、工具小条、代码改动列表、
      //   标题文案、光标、增量渲染，全部来自 livecard.js 的 makeSession()。
      //   单聊的 doSend 调的是**同一个函数**，所以两边不可能再走样。
      //   群聊唯一多出来的东西是「谁唤醒了模型」那一行（withWho）和「取消」按钮。
      const sess = window.LiveCard.makeSession({
        autoOpen: true,                       // 群里默认展开思考，和手机端单聊一致
        withWho: true,
        getText: () => sess.thinkingText(),
        whoText: (t, ph) => (t.asker || "成员") + " 唤醒了模型"
          + (ph === "queued" && t.ahead > 0 ? "（前面还有 " + t.ahead + " 个任务）" : ""),
      });
      sess.mount(box);                        // 顺序：昵称 → 思考卡 → 工具条 → 媒体 → 正文
      // 取消按钮放在工具小条末尾，位置和单聊「■ 终止」同义
      sess.addToolButton("取消", () => hdCancel(mid), "hd-cancel-chip");
      box.scrollTop = box.scrollHeight;

      // 兼容既有调用点（跟随视角 / 重绘兜底）：沿用旧字段名
      sess.node = sess.answerWrap;
      sess.thinkNode = sess.thinkWrap;
      // 跟随视角**只浮思考框**（和单聊一致）：_home 指工具条，归位时插回它前面
      sess.thinkNode._home = sess.toolWrap;
      hvDock(sess.thinkNode);

      hdCards[mid] = sess;
      return sess;
    }

    async function hdCancel(mid) {
      if (!curGid) return;
      // ★ 2026-11-25 用户报「按下终止没有反应」：
      //   原来点了之后界面**一点变化都没有**（后端如果正忙，请求要等一会儿），
      //   于是人会连点好几次。现在点下就先把按钮置灰、写上「正在取消…」，
      //   成功与否都能看见；失败再把按钮恢复并说明原因。
      const btn = el("hiveStopBtn");
      const oldTxt = btn ? btn.textContent : "";
      if (btn) { btn.disabled = true; btn.textContent = "⏳ 正在取消…"; }
      try {
        const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/hd/cancel",
          { task_id: mid });
        if (!d.ok) alert(d.error || "取消失败");
      } catch (e) { alert("取消失败：" + e.message); }
      finally {
        if (btn) { btn.disabled = false; btn.textContent = oldTxt || "■ 终止"; }
      }
    }

    // ★ 2026-11-15：原来的 hdAddCode（70 行手写 .sd-row）已删除。
    //   代码改动列表现在只有 livecard.js 的 makeCodeList() 一份，
    //   单聊和群聊调的是同一个函数 —— 不会再出现「一边有加粗一边没有」这种走样。

    // ★★ 2026-11-15（用户要求）：「群功能彻底与单人模式统一」。
    //   原来这里有 130 行，按 phase 手写思考/工具/代码/正文的渲染 —— 和单聊
    //   doSend 里那一大段是**两套实现**，同一个 bug 修两遍（丢帧残缺、O(n²)
    //   正文拼接、标题每帧重排…）。现在全部收进 LiveCard.makeSession().applyFrame，
    //   单聊和群聊的卡片表现来自**同一份代码**，群聊这边只剩「广播帧进来」这件事。
    function hdStream(f) {
      // ★ 2026-11-25：取消时后端会**先**推一帧 done（不等模型线程退出），
      //   线程真正结束时还会再推一帧。第二帧到达时卡片已经销毁，
      //   照旧交给 hdEnsure 会重新建一张空卡片再闪一下 —— 直接忽略。
      if (f.phase === "done" && !hdCards[f.mid || "?"]) {
        setStopBtn(false);
        return;
      }
      const c = hdEnsure(f);
      const ph = c.applyFrame(f);

      if (ph === "done") {
        setStopBtn(false);
        // 正式消息马上由 msg 事件补上（带完整思考和耗时），
        // 延时移除实时卡，别抢在正式消息前面闪一下。
        setTimeout(() => {
          try { c.destroy(); } catch (e) { /* 忽略 */ }
          delete hdCards[f.mid || "?"];
        }, 1200);
        return;
      }
      setStopBtn(true, f.mid);
      const box = el("hiveMsgs");
      box.scrollTop = box.scrollHeight;
    }

    // 输入区的「■ 终止」：有任务在跑才显示，点了取消当前那个。
    // 为什么还要这个按钮 —— 实时卡片上已经有「取消」了，但卡片可能被滚出视野，
    // 而用户盯着输入框的时候最想按的就是这里（和单人模式的位置一致）。
    let stopMid = "";
    function setStopBtn(on, mid) {
      const b = el("hiveStopBtn");
      if (!b) return;
      if (on && mid) stopMid = mid;
      b.hidden = !on;
      if (!on) stopMid = "";
    }

    // ---------------------------------------------------------- 底部工具条
    // ★ 2026-11-13 用户反馈「跟随视角这些按钮好像也没了」。
    //   单人模式输入框下面那一排（上下文环 / 采样 / 跟随最新 / 跟随视角）群聊里
    //   一个都没有。按钮已经补进 HTML，这里让它们**真的生效**，不是摆设：
    //   ① 跟随最新 → 接管 hiveMsgs 的滚动（做法和单人模式完全一致）
    //   ② 跟随视角 → 把正在跑的实时卡片浮到视口左上角
    //   ③ 上下文环 → 按群聊消息算占用
    //   采样按钮走 onclick="__showSampling()"，和单人模式共用一个面板，无需额外代码。
    let hvLastMsgs = [];        // 最近一次渲染的群消息（上下文环要用）

    // ① 跟随最新
    let hvFreeView = false, hvKeepTop = 0;
    function hvSyncFree() {
      const b = el("hvFreeViewBtn");
      if (!b) return;
      b.classList.toggle("fv-on", hvFreeView);
      b.textContent = hvFreeView ? "📌 自由查看中" : "⬇ 跟随最新";
      b.title = hvFreeView
        ? "已暂停自动滚动 —— 可以停在任意位置慢慢看。点一下恢复跟随最新"
        : "AI 有新内容时自动滚到最新。点一下暂停，就能停在某一步慢慢看";
    }
    (function bindHvFree() {
      const box = el("hiveMsgs");
      const b = el("hvFreeViewBtn");
      if (!box) return;
      // 和单人模式同一招：直接接管 scrollTop 的写入。
      // 群聊里有 4 处 `box.scrollTop = box.scrollHeight`，逐个改容易漏，
      // 拦截写入能一次全兜住（自由查看期间一律写回用户停留的位置）。
      const _d = Object.getOwnPropertyDescriptor(Element.prototype, "scrollTop");
      if (_d && _d.set) {
        Object.defineProperty(box, "scrollTop", {
          configurable: true,
          get() { return _d.get.call(this); },
          set(v) {
            if (hvFreeView) {
              const max = Math.max(0, box.scrollHeight - box.clientHeight);
              _d.set.call(this, Math.min(hvKeepTop, max));
              return;
            }
            _d.set.call(this, v);
          },
        });
      }
      if (b) {
        b.onclick = () => {
          hvFreeView = !hvFreeView;
          if (hvFreeView) hvKeepTop = box.scrollTop;
          hvSyncFree();
          if (!hvFreeView) box.scrollTop = box.scrollHeight;
        };
      }
      // 用户自己往上滚 → 自动进入自由查看，否则刚滚上去就被拽回底部
      box.addEventListener("scroll", () => {
        const gap = box.scrollHeight - box.scrollTop - box.clientHeight;
        if (!hvFreeView && gap > 60) { hvFreeView = true; hvSyncFree(); }
        if (hvFreeView) hvKeepTop = box.scrollTop;
      }, { passive: true });
      hvSyncFree();
    })();

    // ② 跟随视角：正在跑的实时卡片浮到视口左上角
    //    和单人模式共用同一个偏好（localStorage.think_follow），
    //    这样两种模式里选一次，切过去还是同一个行为。
    let hvThinkFollow = localStorage.getItem("think_follow") !== "0";
    function hvSyncThink() {
      const b = el("hvThinkFollowBtn");
      if (!b) return;
      b.classList.toggle("tf-on", hvThinkFollow);
      b.textContent = hvThinkFollow ? "🧠 跟随视角" : "📍 回到原位";
      b.setAttribute("aria-pressed", hvThinkFollow ? "true" : "false");
      b.title = hvThinkFollow
        ? "当前：跟随视角 —— 思考框固定在视口左上角，滚到哪都看得到。点一下改为「回到原位」"
        : "当前：回到原位 —— 思考框待在消息流原来的位置。点一下改为「跟随视角」";
    }
    // 把某张实时卡片按当前偏好摆好（.think-dock 的 fixed 样式与单人模式共用）
    // 群聊的「归位」：只把这张实时卡片放回群消息流，全局「跟随视角」不变
    function hvSendHome(node) {
      if (!node || !node.isConnected) return;
      node._noFollow = true;
      node.classList.remove("think-dock");
      node.style.left = node.style.top = node.style.width = node.style.bottom = "";
      // ★ 2026-11-15：归位要回到「正文节点之前」= 它原来的位置。
      //   原来无条件 appendChild(box) 是错的 —— 那样思考框会被丢到所有消息最下面，
      //   和这轮的工具条/正文彻底分家。_home 是 hdEnsure 里记下的正文节点。
      const home = node._home;
      if (home && home.isConnected && home.parentNode) {
        home.parentNode.insertBefore(node, home);
      } else {
        const box = el("hiveMsgs");
        if (box) box.appendChild(node);
      }
      // ★ 2026-11-13 同上：没有别的实时卡片在跟随时，把群聊的「跟随视角」开关一并关掉，
      //   否则开关仍显示「跟随视角」，用户点一次只是关掉它，得连点两次才恢复。
      if (hvThinkFollow) {
        const anyFloat = Object.keys(hdCards).some((k) => {
          const n = hdCards[k] && hdCards[k].thinkNode;
          return n && n.isConnected && n.classList.contains("think-dock") && !n._noFollow;
        });
        if (!anyFloat) {
          hvThinkFollow = false;
          try { localStorage.setItem("think_follow", "0"); } catch (e) { /* 隐私模式 */ }
          hvSyncThink();
        }
      }
      if (typeof showToast === "function") showToast("思考卡片已归位", "");
    }
    function hvDock(node) {
      if (!node || !node.isConnected) return;
      if (node._noFollow) return;   // 点过「归位」的卡片不再被跟随拽起来
      if (!hvThinkFollow) {
        if (node.classList.contains("think-dock")) {
          node.classList.remove("think-dock");
          node.style.left = node.style.top = node.style.width = "";
          const box = el("hiveMsgs");
          if (box) box.appendChild(node);
        }
        return;
      }
      if (!node.classList.contains("think-dock")) {
        node.classList.add("think-dock");
        document.body.appendChild(node);
      }
      try { placeThinkDock(node); } catch (e) { /* 顶层函数不可用时忽略 */ }
      // 单人模式那个函数在本文件顶层，正常同作用域；用 typeof 兜底，避免万一取不到就抛错
      if (typeof ensureThinkHome === "function") ensureThinkHome(node, hvSendHome);
    }
    (function bindHvThink() {
      const b = el("hvThinkFollowBtn");
      if (b) {
        b.onclick = () => {
          hvThinkFollow = !hvThinkFollow;
          try { localStorage.setItem("think_follow", hvThinkFollow ? "1" : "0"); } catch (e) { /* 隐私模式 */ }
          // 主动打开跟随 → 之前点过「归位」的卡片重新纳入跟随
          if (hvThinkFollow) {
            Object.keys(hdCards).forEach((k) => {
              const n = hdCards[k] && hdCards[k].thinkNode;
              if (n) n._noFollow = false;
            });
          }
          hvSyncThink();
          // 已存在的实时卡片立刻跟着动
          Object.keys(hdCards).forEach((k) => hvDock(hdCards[k] && hdCards[k].thinkNode));
          if (typeof showToast === "function") {
            showToast(hvThinkFollow ? "跟随视角：思考框固定在视口左上角" : "回到原位：思考框已放回消息流", "");
          }
        };
      }
      hvSyncThink();
    })();
    window.addEventListener("resize", () => {
      // ★ 2026-11-15：群聊的思考节点已和单人模式同构（.msg.bot），不再有 .hd-think-card。
      //   浮在 body 上的思考框统一带 .think-dock，直接用这个类重定位。
      document.querySelectorAll("body > .think-dock").forEach((n) => {
        try { placeThinkDock(n); } catch (e) { /* 忽略 */ }
      });
    });

    // ③ 上下文环：按群聊消息估算占用（群聊的「上下文」= 最近这些消息）
    (function hvCtx() {
      const btn = el("hvCtxRing"), fg = el("hvCtxRingFg"), txt = el("hvCtxRingTxt");
      if (!btn || !fg || !txt) return;
      const C = 2 * Math.PI * 15.5;
      let busy = false, lastN = -1;
      const colorOf = (r) => {
        const g = [34, 197, 94], o = [245, 158, 11], rd = [239, 68, 68];
        const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
        const c = r <= 0.7 ? mix(g, o, Math.max(0, r) / 0.7)
                           : mix(o, rd, Math.min(1, (r - 0.7) / 0.3));
        return "rgb(" + c.join(",") + ")";
      };
      const kk = (n) => (Number(n) >= 10000 ? (Number(n) / 10000).toFixed(1) + "万" : String(Number(n) || 0));
      async function refresh(force) {
        const msgs = hvLastMsgs.map((m) => ({
          role: (m.from === myId) ? "user" : "assistant",
          content: String(m.text || ""),
        }));
        if (busy) return;
        if (!force && msgs.length === lastN) return;
        busy = true;
        try {
          const res = await fetch("/api/context/usage", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ messages: msgs, session: "" }),
          });
          const d = await res.json();
          if (!d || !d.ok) return;
          lastN = msgs.length;
          const r = Math.max(0, Math.min(1, Number(d.ratio) || 0));
          fg.style.strokeDashoffset = String(C * (1 - r));
          fg.style.stroke = colorOf(r);
          txt.textContent = r >= 0.995 ? "满" : Math.round(r * 100) + "%";
          txt.style.color = r >= 0.85 ? colorOf(r) : "#9a9aa2";
          btn.title = "群聊上下文占用 " + (r * 100).toFixed(1) + "%\n"
            + "已用 " + kk(d.used) + " / " + kk(d.limit) + " token\n"
            + "· 按群里的 " + msgs.length + " 条消息估算";
        } catch (e) { /* 后端忙时忽略，下次轮询再来 */ }
        finally { busy = false; }
      }
      setInterval(() => refresh(false), 3000);
      setTimeout(() => refresh(true), 1200);
    })();

    const stopEl = el("hiveStopBtn");
    if (stopEl) {
      stopEl.addEventListener("click", () => {
        if (stopMid) hdCancel(stopMid);
        else {
          // 没拿到 mid（比如刚进群时任务已经在跑）：让后端按群取消
          hdCancel("");
        }
      });
    }

    function renderMsgs(list) {
      const box = el("hiveMsgs");
      box.innerHTML = "";
      // ★ 2026-11-15 修「响应太慢」：这里会把正在跑的实时卡片一起清掉。
      //   原来靠 hdEnsure 每帧 `document.body.contains()` 去发现（6.7 帧/秒 × 2 次
      //   全树查询），现在改成**这里打一个标记**，hdEnsure 只在标记为真时才检查/挂回。
      try {
        Object.keys(hdCards).forEach((k) => { hdCards[k]._lost = true; });
      } catch (e) { /* 还没初始化时忽略 */ }
      hvLastMsgs = Array.isArray(list) ? list : [];   // 上下文环要用
      // ⚠️ 索引必须**先**建好再渲染：引用块要靠它找回被引用的原文，
      //    边渲染边建的话，前面那条引用后面才渲染的消息就查不到了。
      msgIndex = {};
      list.forEach((m) => { if (m && m.id) msgIndex[m.id] = m; });
      if (!list.length) {
        box.innerHTML = '<p class="hint hive-empty">还没有消息，说点什么吧。</p>';
        return;
      }
      list.forEach((m) => box.appendChild(msgNode(m)));
      box.scrollTop = box.scrollHeight;
    }

    function addMsg(m) {
      const box = el("hiveMsgs");
      const empty = box.querySelector(".hive-empty");
      if (empty) empty.remove();
      if (m && m.id) msgIndex[m.id] = m;
      box.appendChild(msgNode(m));
      box.scrollTop = box.scrollHeight;
    }

    async function sendMsg() {
      const ta = el("hiveText");
      const text = (ta.value || "").trim();
      const files = pendingFiles.map((f) => f.meta).filter(Boolean);
      if (!text && !files.length) return;
      if (!curGid) { alert("先在左边选一个群"); return; }
      if (uploading) { alert("附件还在上传，等一下再发"); return; }
      ta.value = "";
      const refId = quoteMsg ? (quoteMsg.id || "") : "";
      try { atBtnSync(); } catch (e) { /* 函数在后面定义，首次调用可能未就绪 */ }
      try {
        const body = { text: text };
        if (files.length) body.extra = { files: files };
        if (refId) body.ref = refId;
        const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/send", body);
        if (!d.ok) { alert(d.error || "发送失败"); return; }
        // 发成功才清空附件与引用 —— 失败还留着，用户可以重发
        pendingFiles = [];
        renderAttachBar();
        clearQuote();
        // 没连中继时后端会本地落盘并推送；连了中继则等 WS 回执，避免重复显示
        if (d.sent && d.sent.msg && d.sent.local) { /* 已由广播推送 */ }
      } catch (e) {
        alert("发送失败：" + e.message);
      }
    }

    // ---------------------------------------------------------- 附件上传
    //
    // 流程：选文件 → 读成 dataURL → POST /upload 落盘 → 拿到 meta
    //      → 发消息时把 meta 列表放进 extra.files。
    // 为什么**先上传再发消息**：文件要先落进群目录才能被广播出去；
    // 而且上传失败时消息不该发出去（否则群里会出现一条指向空文件的消息）。
    let pendingFiles = [];        // [{name,size,kind,preview,meta,up}]
    let uploading = false;
    const HIVE_MAX_FILE = 20 * 1024 * 1024;

    function renderAttachBar() {
      const bar = el("hiveAttachBar");
      if (!bar) return;
      if (!pendingFiles.length) {
        bar.hidden = true;
        bar.innerHTML = "";
        return;
      }
      bar.hidden = false;
      bar.innerHTML = pendingFiles.map((f, i) => {
        const img = f.preview
          ? '<img src="' + f.preview + '" alt="">'
          : '<span class="hc-ico">' + fileIco({ name: f.name, kind: f.kind }) + "</span>";
        return '<div class="hive-chip' + (f.up ? " up" : "") + '">'
          + img
          + '<span class="hc-name" title="' + hEsc(f.name) + '">' + hEsc(f.name) + "</span>"
          + '<span class="hc-size">' + (f.up ? "上传中…" : fmtSize(f.size)) + "</span>"
          + '<button type="button" class="hc-x" data-del="' + i + '" title="移除">✕</button>'
          + "</div>";
      }).join("");
      Array.prototype.forEach.call(bar.querySelectorAll("[data-del]"), (b) => {
        b.addEventListener("click", () => {
          const i = parseInt(b.getAttribute("data-del"), 10);
          if (!isNaN(i)) pendingFiles.splice(i, 1);
          renderAttachBar();
        });
      });
    }

    // ---------------------------------------------------------- 分片上传（大小不限）
    // 2026-11-15 用户要求：「拖曳 / 导入文件进去，广播到每一位成员，大小不被限制」。
    // 为什么不用 readAsDataURL 一次性传：
    //   · 整个文件变 base64 要占 1.37 倍内存，2GB 文件浏览器直接崩；
    //   · 传到 90% 断网 / 关页面，只能从头再来。
    // 这里按 4MB 切片（和后端 HIVE_UP_CHUNK 一致），逐片传、失败重试 3 次；
    // 会话落在后端磁盘上，所以**关掉页面重开还能接着传**（按 name+size 找回）。
    const HIVE_UP_CHUNK = 4 * 1024 * 1024;

    function blobToB64(blob) {
      return new Promise((res, rej) => {
        const r = new FileReader();
        r.onload = () => {
          const s = String(r.result || "");
          const i = s.indexOf(",");
          res(i >= 0 ? s.slice(i + 1) : s);
        };
        r.onerror = () => rej(new Error("这一片读不出来"));
        r.readAsDataURL(blob);
      });
    }

    async function hiveUploadBig(gid, file, opts) {
      opts = opts || {};
      const onProg = typeof opts.onProgress === "function" ? opts.onProgress : function () {};
      const base = "/api/hive/" + encodeURIComponent(gid) + "/artifacts/upload/";
      const init = await api(base + "init", {
        name: file.name, size: file.size, mime: file.type || "",
        tag: opts.tag || "user", source: opts.source || "本机上传",
      });
      if (!init || !init.ok) throw new Error((init && init.error) || "初始化上传失败");
      const uid = init.upload_id;
      const chunk = Number(init.chunk) || HIVE_UP_CHUNK;
      const total = Number(init.total) || Math.max(1, Math.ceil(file.size / chunk));
      const got = new Set(init.received || []);
      onProg({ phase: "start", got: got.size, total: total,
               resumed: !!init.resumed, name: file.name });
      for (let i = 0; i < total; i++) {
        if (got.has(i)) continue;
        const blob = file.slice(i * chunk, Math.min(file.size, (i + 1) * chunk));
        const b64 = await blobToB64(blob);
        let last = "";
        let ok = false;
        for (let k = 0; k < 3; k++) {
          try {
            const r = await api(base + "chunk", { upload_id: uid, idx: i, data: b64 });
            if (r && r.ok) { ok = true; break; }
            last = (r && r.error) || "上传被拒绝";
          } catch (e) { last = e.message; }
          await new Promise((res) => setTimeout(res, 400 * (k + 1)));
        }
        if (!ok) throw new Error("第 " + (i + 1) + "/" + total + " 片失败：" + last);
        got.add(i);
        onProg({ phase: "up", got: got.size, total: total, name: file.name });
      }
      const fin = await api(base + "finish", { upload_id: uid });
      if (!fin || !fin.ok) throw new Error((fin && fin.error) || "合并失败");
      onProg({ phase: "done", got: total, total: total, name: file.name });
      return fin.file;
    }

    function readAsDataURL(file) {
      return new Promise((res, rej) => {
        const r = new FileReader();
        r.onload = () => res(String(r.result || ""));
        r.onerror = () => rej(new Error("这个文件读不出来"));
        r.readAsDataURL(file);
      });
    }

    async function addFiles(list) {
      if (!curGid) { alert("先在左边选一个群，再上传附件"); return; }
      const arr = Array.prototype.slice.call(list || []);
      if (!arr.length) return;
      uploading = true;
      for (const file of arr) {
        // 2026-11-15：去掉 20MB 上限（用户要求「大小不被限制」）。
        // 小图片仍走 dataURL 快路（本地缩略图秒出），大文件走分片，
        // 内存里永远只有一个 4MB 的切片，多大都不会把浏览器撑崩。
        const isImg = /^image\//.test(file.type || "");
        const item = {
          name: file.name, size: file.size,
          kind: isImg ? "image" : "doc",
          preview: "", meta: null, up: true,
        };
        pendingFiles.push(item);
        renderAttachBar();
        try {
          if (isImg && file.size <= 2 * 1024 * 1024) {
            const dataUrl = await readAsDataURL(file);
            item.preview = dataUrl;               // 缩略图先用本地 dataURL，秒出
            const r = await api("/api/hive/" + encodeURIComponent(curGid) + "/upload",
              { name: file.name, mime: file.type || "", data: dataUrl });
            if (!r.ok) throw new Error(r.error || "上传失败");
            item.meta = r.file;
            item.kind = r.file.kind || item.kind;
          } else {
            item.meta = await hiveUploadBig(curGid, file,
              { tag: "user", source: "本机上传" });
            item.kind = (item.meta && item.meta.kind) || item.kind;
          }
          item.up = false;
        } catch (e) {
          item.up = false;
          pendingFiles = pendingFiles.filter((x) => x !== item);
          alert("「" + file.name + "」上传失败：" + e.message);
        }
        renderAttachBar();
      }
      uploading = false;
    }

    // 三个上传入口（图片 / 文档 / 视频）走同一个 addFiles，
    // accept 只影响选择框过滤，最终按真实 mime 归类。
    el("hiveAttachBtn").addEventListener("click", () => el("hiveFileInput").click());
    el("hiveDocBtn").addEventListener("click", () => el("hiveDocInput").click());
    el("hiveVideoBtn").addEventListener("click", () => el("hiveVideoInput").click());
    ["hiveFileInput", "hiveDocInput", "hiveVideoInput"].forEach((id) => {
      const inp = el(id);
      if (inp) {
        inp.addEventListener("change", () => {
          addFiles(inp.files);
          inp.value = "";          // 清空，否则同一个文件选第二次不触发 change
        });
      }
    });

    // 拖拽：全局那套在 document 捕获阶段就接走了，所以这里把入口暴露给外层，
    // 由外层判断"当前是群聊模式"再转过来（见 app.js 的 drop 处理）。
    window.__hiveOnDrop = (files) => addFiles(files);
    window.__hiveMode = false;

    // 引用条关闭
    const qx = el("hiveQuoteX");
    if (qx) qx.addEventListener("click", clearQuote);

    el("hiveSendBtn").addEventListener("click", sendMsg);
    el("hiveText").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMsg(); }
    });

    // ---------------------------------------------------------- @hd 快捷开关
    // 点一下在开头插入「@hd 」，再点一下撤掉。手输 @hd 时按钮也会自动高亮，
    // 免得用户以为没生效又点一次（那就把刚写的指令撤掉了）。
    const HD_TAG = "@hd";
    // 判断开头是不是真的 @hd —— 后面紧跟字母数字的不算（@hdx / @hd2），
    // 否则点一下会把 @hd 削掉、剩下「x 干活」这种残句。和后端 parse_hd 一致。
    function hdAtStart(body) {
      if (body.slice(0, HD_TAG.length).toLowerCase() !== HD_TAG) return false;
      const nxt = body.slice(HD_TAG.length, HD_TAG.length + 1);
      return !(/[a-z0-9_]/i.test(nxt));
    }
    function atBtnSync() {
      const b = el("hiveAtBtn");
      const ta = el("hiveText");
      if (!b || !ta) return;
      const on = hdAtStart((ta.value || "").replace(/^\s+/, ""));
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    }

    function atBtnToggle() {
      const ta = el("hiveText");
      if (!ta) return;
      const body = (ta.value || "").replace(/^\s+/, "");
      if (hdAtStart(body)) {
        // 撤掉 @hd，连同紧跟的空白 / 标点，避免留下「 帮我写…」开头的空格
        ta.value = body.slice(HD_TAG.length).replace(/^[\s，,：:、]+/, "");
      } else {
        ta.value = HD_TAG + " " + body;
      }
      atBtnSync();
      ta.focus();
      try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (e) { /* 忽略 */ }
    }

    el("hiveAtBtn").addEventListener("click", atBtnToggle);
    el("hiveText").addEventListener("input", atBtnSync);
    atBtnSync();

    // ---------------------------------------------------------- 成员
    // 「3 分钟前」这种相对时间 —— 离线的人要能看出离开了多久
    function fmtAgo(ts) {
      if (!ts) return "";
      const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
      if (s < 60) return "刚刚";
      if (s < 3600) return Math.floor(s / 60) + " 分钟前";
      if (s < 86400) return Math.floor(s / 3600) + " 小时前";
      return Math.floor(s / 86400) + " 天前";
    }

    // 退出按钮显隐：群主退出会让群没有主人，所以不给按钮，只显示一句提示。
    // amOwner 由 renderMembers 算好传进来；没传就自己按成员表判断。
    function syncLeaveBtn(amOwner) {
      const btn = el("hiveLeaveBtn");
      const tip = el("hiveLeaveTip");
      if (!btn || !tip) return;
      if (amOwner === undefined) {
        amOwner = members.some((m) => (m.uid || m.user_id) === myId && m.role === "owner");
      }
      btn.hidden = !!amOwner || !curGid;
      tip.hidden = !amOwner || !curGid;
    }

    el("hiveLeaveBtn").addEventListener("click", async () => {
      if (!curGid) return;
      const g = groups.find((x) => x.gid === curGid);
      const nm = g ? g.name : curGid;
      if (!confirm("确定退出「" + nm + "」？\\n\\n"
        + "· 群里其他人会看到一条「你退出了群」的提示\\n"
        + "· 这个群会从你的列表里消失\\n"
        + "· 历史消息仍留在本机，重新用密码进群可以再回来")) return;
      const gid = curGid;
      try {
        const d = await api("/api/hive/" + encodeURIComponent(gid) + "/leave", {});
        if (!d.ok) { alert(d.error || "退出失败"); return; }
        // 退出成功：清掉当前会话，回到「未选择群」状态再刷新列表
        curGid = "";
        lastSeq = 0;
        members = [];
        el("hiveGroupName").textContent = "未选择群";
        el("hiveGroupMeta").textContent = "";
        el("hiveSide").hidden = true;
        el("hiveMsgs").innerHTML = '<p class="hint hive-empty">已退出「'
          + hEsc(nm) + "」。左边选一个群，或者点「＋ 建群」开一个新的。</p>";
        await loadGroups();
      } catch (e) { alert("退出失败：" + e.message); }
    });

    // ============================================================
    // 📡 点对点直传（G 级文件，不经任何服务器）
    // ------------------------------------------------------------
    // 连接信息靠「连接码」人工传递（二维码 / 复制粘贴），文件内容 TCP 直连。
    // 面板用 fixed 浮层，不参与消息区 flex 计算（避免又压扁输入框）。
    // ============================================================
    let p2pTimer = null;
    let p2pCurShare = "";

    function p2pFmtEta(s) {
      if (s === null || s === undefined) return "—";
      s = Math.max(0, Math.round(s));
      if (s < 60) return s + " 秒";
      if (s < 3600) return Math.floor(s / 60) + " 分 " + (s % 60) + " 秒";
      return Math.floor(s / 3600) + " 时 " + Math.floor((s % 3600) / 60) + " 分";
    }

    function p2pStateText(t) {
      const map = {
        waiting: "排队中", listening: "等待对方连接", handshake: "握手中",
        connecting: "连接中", transferring: "传输中", paused: "已暂停",
        done: "已完成", error: "失败", canceled: "已取消",
      };
      return map[t.state] || t.state || "";
    }

    function p2pOpen() {
      const m = el("p2pMask");
      if (!m) return;
      m.hidden = false;
      p2pRefresh();
      if (!p2pTimer) p2pTimer = setInterval(p2pRefresh, 1000);
    }

    function p2pClose() {
      const m = el("p2pMask");
      if (m) m.hidden = true;
      if (p2pTimer) { clearInterval(p2pTimer); p2pTimer = null; }
    }

    // 点附件上的 📡：把本机这个文件设为可共享，显示二维码 + 连接码
    async function p2pShare(fid, name) {
      if (!curGid) { alert("先选一个群"); return; }
      p2pOpen();
      const box = el("p2pShare");
      const code = el("p2pCode");
      const fn = el("p2pFname");
      const addr = el("p2pAddr");
      if (box) box.hidden = false;
      if (fn) fn.textContent = name || "准备中…";
      if (code) code.value = "正在开启监听…";
      if (addr) addr.textContent = "";
      try {
        const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/p2p/share",
          { fid: fid, upnp: true });
        if (!d.ok) {
          if (code) code.value = "";
          if (fn) fn.textContent = "开启失败";
          if (addr) addr.textContent = d.error || "";
          return;
        }
        p2pCurShare = d.code || "";
        if (code) code.value = d.code || "";
        if (fn) fn.textContent = name || "文件";
        if (addr) {
          const up = d.upnp || {};
          let tip = "本机地址 " + (d.lan_ip || "") + ":" + (d.port || "");
          if (up.ok) tip = "已用路由器映射到公网 " + (up.ip || "") + ":" + (d.port || "");
          else if (up.why) tip = "本机地址 " + (d.lan_ip || "") + ":" + (d.port || "")
            + "（" + up.why + "，公网需手动做端口映射或已组网）";
          addr.textContent = tip;
        }
        p2pRefresh();
      } catch (e) {
        if (code) code.value = "";
        if (addr) addr.textContent = "开启失败：" + e.message;
      }
    }

    // 共享本机任意文件：G 级文件的真正入口（不走上传，不复制，不占额外磁盘）
    async function p2pOpenFile() {
      const inp = el("p2pPath");
      const path = ((inp && inp.value) || "").trim().replace(/^["']|["']$/g, "");
      if (!path) { alert("先把文件的完整路径填进来"); return; }
      if (!curGid) { alert("先选一个群"); return; }
      const box = el("p2pShare");
      const code = el("p2pCode");
      const fn = el("p2pFname");
      const addr = el("p2pAddr");
      if (box) box.hidden = false;
      if (fn) fn.textContent = "正在开启…";
      if (code) code.value = "";
      if (addr) addr.textContent = "";
      try {
        const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/p2p/open",
          { path: path });
        if (!d.ok) {
          if (fn) fn.textContent = "开启失败";
          if (addr) addr.textContent = d.error || "";
          return;
        }
        p2pCurShare = d.code || "";
        if (code) code.value = d.code || "";
        if (fn) fn.textContent = d.name || "文件";
        if (addr) {
          const up = d.upnp || {};
          let tip = "本机地址 " + (d.lan_ip || "") + ":" + (d.port || "");
          if (up.ok) tip = "已用路由器映射到公网 " + (up.ip || "") + ":" + (d.port || "");
          else if (up.why) tip = "本机地址 " + (d.lan_ip || "") + ":" + (d.port || "")
            + "（" + up.why + "，公网需手动端口映射或已组网）";
          addr.textContent = tip + " · " + fmtSize(d.size || 0);
        }
        p2pRefresh();
      } catch (e) {
        if (fn) fn.textContent = "开启失败";
        if (addr) addr.textContent = e.message;
      }
    }

    async function p2pReceive() {
      const inp = el("p2pInput");
      const code = (inp && inp.value || "").trim();
      if (!code) { alert("先把连接码粘进来"); return; }
      if (!curGid) { alert("先选一个群"); return; }
      try {
        const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/p2p/receive",
          { code: code });
        if (!d.ok) { alert(d.error || "接收失败"); return; }
        if (inp) inp.value = "";
        p2pRefresh();
      } catch (e) { alert("接收失败：" + e.message); }
    }

    async function p2pAct(tid, act) {
      try {
        await api("/api/hive/" + encodeURIComponent(curGid) + "/p2p/"
          + encodeURIComponent(tid) + "/" + act, {});
        p2pRefresh();
      } catch (e) { /* 静默：下一秒轮询会刷新真实状态 */ }
    }

    async function p2pRefresh() {
      if (!curGid) return;
      const box = el("p2pList");
      if (!box || el("p2pMask").hidden) return;
      try {
        const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/p2p/transfers");
        if (!d.ok) return;
        const list = d.transfers || [];
        const bs = (d.beacons || []).filter((b) => b && b.code);
        // 局域网发现：同网段有人共享时会自动冒出来，点一下就收（公网仍需人工传码）
        const beaconHtml = bs.length
          ? '<div class="p2p-beacon"><div class="p2p-bt">📶 局域网里有人在共享（点一下就能收）</div>'
            + bs.map((b) => '<div class="p2p-brow">'
              + '<span class="p2p-name" title="' + hEsc(b.name || "") + '">'
              + hEsc(b.name || "文件") + "</span>"
              + '<span class="p2p-st">' + fmtSize(b.size || 0) + "</span>"
              + '<button class="p2p-mini" data-p2pcode="' + hEsc(b.code) + '">接收</button>'
              + "</div>").join("")
            + "</div>"
          : "";
        if (!list.length) {
          box.innerHTML = beaconHtml
            || '<p class="p2p-empty">还没有传输任务。点附件上的 📡 开始共享，或粘贴连接码接收。</p>';
          return;
        }
        box.innerHTML = beaconHtml + list.map((t) => {
          const total = t.total || 0;
          const done = t.done || 0;
          const pct = total ? Math.min(100, done * 100 / total) : 0;
          const up = t.dir === "send";
          const cls = t.state === "done" ? "done" : (t.state === "error" ? "err"
            : (t.state === "paused" ? "paused" : ""));
          let line = fmtSize(done) + " / " + fmtSize(total);
          if (t.state === "transferring" && t.speed) {
            line += " · " + fmtSize(t.speed) + "/s · 剩 " + p2pFmtEta(t.eta);
          }
          if (t.state === "listening") line = fmtSize(total) + " · 等对方粘贴连接码";
          if (t.state === "done") line = fmtSize(total) + " · 已完成";
          if (t.error) line = t.error;
          let acts = "";
          if (t.state === "transferring" || t.state === "connecting"
            || t.state === "handshake" || t.state === "listening") {
            acts += '<button class="p2p-mini" data-p2pact="pause" data-tid="' + hEsc(t.tid) + '">暂停</button>';
          } else if (t.state === "paused") {
            acts += '<button class="p2p-mini" data-p2pact="resume" data-tid="' + hEsc(t.tid) + '">继续</button>';
          }
          if (t.state !== "done" && t.state !== "canceled") {
            acts += '<button class="p2p-mini danger" data-p2pact="cancel" data-tid="' + hEsc(t.tid) + '">取消</button>';
          }
          return '<div class="p2p-item ' + cls + '">'
            + '<div class="p2p-item-top">'
            + '<span class="p2p-dir ' + (up ? "up" : "") + '">' + (up ? "发送" : "接收") + "</span>"
            + '<span class="p2p-name" title="' + hEsc(t.name || "") + '">' + hEsc(t.name || "文件") + "</span>"
            + '<span class="p2p-st ' + cls + '">' + hEsc(p2pStateText(t))
            + (t.peers ? " · " + t.peers + " 人" : "") + "</span></div>"
            + '<div class="p2p-bar"><i style="width:' + pct.toFixed(1) + '%"></i></div>'
            + '<div class="p2p-item-bottom"><span class="sp">' + hEsc(line) + "</span>"
            + acts + "</div></div>";
        }).join("");
      } catch (e) { /* 网络抖动时静默，下次轮询再说 */ }
    }



    // 打开 / 关闭
    if (el("p2pOpenBtn")) el("p2pOpenBtn").addEventListener("click", p2pOpen);
    if (el("p2pClose")) el("p2pClose").addEventListener("click", p2pClose);
    if (el("p2pMask")) {
      el("p2pMask").addEventListener("click", (ev) => {
        if (ev.target === el("p2pMask")) p2pClose();   // 点遮罩关闭
      });
    }
    if (el("p2pOpenFile")) el("p2pOpenFile").addEventListener("click", p2pOpenFile);
    if (el("p2pPath")) {
      el("p2pPath").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); p2pOpenFile(); }
      });
    }
    if (el("p2pGo")) el("p2pGo").addEventListener("click", p2pReceive);
    if (el("p2pInput")) {
      el("p2pInput").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); p2pReceive(); }
      });
    }
    if (el("p2pCopy")) {
      el("p2pCopy").addEventListener("click", async () => {
        const t = (el("p2pCode") && el("p2pCode").value) || p2pCurShare;
        if (!t) return;
        try {
          await navigator.clipboard.writeText(t);
          el("p2pCopy").textContent = "已复制 ✓";
          setTimeout(() => { if (el("p2pCopy")) el("p2pCopy").textContent = "复制连接码"; }, 1500);
        } catch (e) {
          // 剪贴板被拒（非 https 或没授权）：退化成选中让用户自己 Ctrl+C
          const ta = el("p2pCode");
          if (ta) { ta.focus(); ta.select(); }
          alert("浏览器不让自动复制，已帮你选中，按 Ctrl+C 复制");
        }
      });
    }
    // 附件上的 📡 + 传输卡片上的按钮（事件委托）
    if (el("hiveMsgs")) {
      el("hiveMsgs").addEventListener("click", (ev) => {
        const b = ev.target && ev.target.closest && ev.target.closest(".hf-p2p");
        if (!b) return;
        ev.preventDefault();
        ev.stopPropagation();
        p2pShare(b.getAttribute("data-p2p"), b.getAttribute("data-name") || "");
      });
    }
    if (el("p2pList")) {
      el("p2pList").addEventListener("click", (ev) => {
        // 局域网发现的一键接收
        const g = ev.target && ev.target.closest && ev.target.closest("[data-p2pcode]");
        if (g) {
          const inp = el("p2pInput");
          if (inp) inp.value = g.getAttribute("data-p2pcode") || "";
          p2pReceive();
          return;
        }
        const b = ev.target && ev.target.closest && ev.target.closest("[data-p2pact]");
        if (!b) return;
        p2pAct(b.getAttribute("data-tid"), b.getAttribute("data-p2pact"));
      });
    }

    function renderMembers() {
      const box = el("hiveMemList");
      if (!box) return;
      const onN = members.filter((m) => m.online).length;
      el("hiveMemCount").textContent = "(" + onN + "/" + members.length + ")";
      if (!members.length) {
        box.innerHTML = '<p class="hint">暂无成员</p>';
        syncLeaveBtn();
        return;
      }
      const amOwner = members.some((m) => m.user_id === myId && m.role === "owner");
      box.innerHTML = members.map((m) => {
        const uid = m.uid || m.user_id;
        const isMe = uid === myId;
        const st = m.state || (m.online ? "online" : "offline");
        const role = m.role === "owner" ? "群主" : (m.role === "admin" ? "管理" : "");
        // 状态文字：在线 / 离线 3 分钟前 / 异常
        let stTxt, tip;
        if (st === "online") {
          stTxt = "在线";
          tip = m.name + " · 在线";
        } else if (st === "error") {
          stTxt = "异常";
          tip = m.name + " · 异常（连过但报错了，可能是版本或网络问题）";
        } else {
          stTxt = m.last_seen ? fmtAgo(m.last_seen) : "离线";
          tip = m.name + " · 离线" + (m.last_seen ? "（最后在线 " + fmtAgo(m.last_seen) + "）" : "");
        }
        // 对方协议版本比本机老 → 标 vN，省得奇怪"他怎么没有新功能"
        const vTag = (m.v && myProto && m.v < myProto)
          ? '<span class="hm-v" title="对方客户端协议 v' + m.v
            + "，比你老，可能没有最新功能\">v" + m.v + "</span>"
          : "";
        const kick = (amOwner && !isMe)
          ? '<button class="hive-kick" data-uid="' + hEsc(uid) + '"'
            + ' data-name="' + hEsc(m.name) + '" title="移出群">踢</button>'
          : "";
        return '<div class="hive-mem' + (m.online ? "" : " off") + '" title="' + hEsc(tip) + '">'
          + '<i class="hm-dot ' + st + '"></i>'
          + '<span class="hm-name">'
          + (isMe ? "★ " : "") + hEsc(m.name) + "</span>"
          + (role ? '<span class="hm-role">' + role + "</span>" : "")
          + vTag
          + '<span class="hm-st ' + st + '">' + hEsc(stTxt) + "</span>"
          + kick + "</div>";
      }).join("");
      syncLeaveBtn(amOwner);
      Array.prototype.forEach.call(box.querySelectorAll(".hive-kick"), (b) => {
        b.addEventListener("click", async () => {
          const uid = b.getAttribute("data-uid");
          const nm = b.getAttribute("data-name");
          if (!confirm("确定把「" + nm + "」移出群？")) return;
          try {
            const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/kick",
              { user_id: uid });
            if (!d.ok) { alert(d.error || "踢人失败"); return; }
            if (curGid) openGroup(curGid);
          } catch (e) { alert("踢人失败：" + e.message); }
        });
      });
    }

    el("hiveMembersBtn").addEventListener("click", () => {
      const side = el("hiveSide");
      side.hidden = !side.hidden;
      if (!side.hidden) renderMembers();
    });

    // 产物文件夹（2026-11-15）
    if (el("hiveArtBtn")) {
      el("hiveArtBtn").addEventListener("click", () => openArtifacts(curGid));
    }
    if (el("hiveArtClose")) {
      el("hiveArtClose").addEventListener("click", () => { el("hiveArt").hidden = true; });
    }
    if (el("hiveArtRefresh")) {
      el("hiveArtRefresh").addEventListener("click", () => loadArtifacts());
    }
    if (el("hiveArtDir")) {
      el("hiveArtDir").addEventListener("click", async () => {
        if (!artGid) return;
        try {
          const r = await api("/api/hive/" + encodeURIComponent(artGid) + "/artifacts/open", {});
          if (!r || !r.ok) showToast("打不开：" + ((r && r.error) || "未知错误"), "warn");
        } catch (e) { showToast("打不开：" + e.message, "warn"); }
      });
    }
    // 点浮层外的空白处关闭（和建群向导一致的手感）
    if (el("hiveArt")) {
      el("hiveArt").addEventListener("click", (ev) => {
        if (ev.target === el("hiveArt")) el("hiveArt").hidden = true;
      });
    }

    // ---------------------------------------------------------- 入群密码（取代二维码）
    // 电脑没有摄像头，扫码这条路从来走不通；真正能用的一直是那串文本。
    // 现在换成 12 位密码：群主看得到、成员输得进，不用再传长串口令。
    async function showPassword() {
      if (!curGid) { alert("先选一个群"); return; }
      const gid = curGid;
      let d;
      try {
        d = await api("/api/hive/" + encodeURIComponent(gid) + "/invite");
      } catch (e) { alert("读取密码失败：" + e.message); return; }
      if (!d.ok) { alert(d.error || "读取密码失败"); return; }
      // 老群还没设过密码：群主点进来时直接生成一个
      if (!d.password && d.is_owner) {
        try {
          const r = await api("/api/hive/" + encodeURIComponent(gid) + "/password",
            { password: "" });
          if (r.ok) d = Object.assign({}, d, { password: r.password });
        } catch (e) { /* 下面照常提示 */ }
      }
      const pw = d.password || "";
      openModal({
        title: "「" + (el("hiveGroupName").textContent || "群") + "」的入群密码",
        hint: pw
          ? "把这 12 位密码告诉对方（微信、口头都行）。他点「🔑 密码入群」输进去，"
            + "同一个 WiFi 下就能直接进群 —— 不用传长串口令，也没有二维码。"
            + (d.is_owner
              ? "\n\n注意：重置密码会换群密钥，老成员必须用新密码重新进群。"
              : "\n\n只有群主能重置密码。")
          : "只有群主能看到入群密码。请让群主点「🔑 密码」查看后告诉你。",
        code: pw,
        noOk: !d.is_owner || !pw,
        okText: "重置密码",
        onOk: async () => {
          if (!confirm("重置后群密钥会变，所有老成员都必须用新密码重新进群。确定重置？")) {
            return false;
          }
          try {
            const r = await api("/api/hive/" + encodeURIComponent(gid) + "/password",
              { password: "" });
            if (!r.ok) { alert(r.error || "重置失败"); return false; }
            el("hiveModalCode").value = r.password || "";
            el("hiveModalCopy").hidden = false;
            el("hiveModalHint").textContent =
              "密码已更新。老成员需要用这个新密码重新进群。";
          } catch (e) { alert("重置失败：" + e.message); }
          return false;                       // 留在弹窗里，方便再复制一次
        },
      });
    }
    el("hiveQrBtn").addEventListener("click", showPassword);

    // ---------------------------------------------------------- 建群 / 入群
    // ---------------------------------------------------------- 建群向导
    function hsLog(level, text, ms) {
      const box = el("hsLog");
      if (!box) return;
      box.hidden = false;
      const d = document.createElement("div");
      d.className = "l " + (level || "info");
      d.innerHTML = '<span class="t">' + (ms != null ? ms + "ms" : "") + "</span>"
        + '<span class="m">' + hEsc(text) + "</span>";
      box.appendChild(d);
      box.scrollTop = box.scrollHeight;
    }

    function hsClearLog() {
      const box = el("hsLog");
      if (!box) return;
      box.innerHTML = "";
      box.hidden = true;
    }

    async function openSetup() {
      el("hsName").value = "";
      hsClearLog();
      el("hiveSetup").hidden = false;
      setTimeout(() => el("hsName").focus(), 50);
    }

    el("hiveCreateBtn").addEventListener("click", openSetup);
    el("hsClose").addEventListener("click", () => { el("hiveSetup").hidden = true; });
    el("hiveSetup").addEventListener("click", (e) => {
      if (e.target === el("hiveSetup")) el("hiveSetup").hidden = true;
    });

    el("hsCreate").addEventListener("click", async () => {
      const name = (el("hsName").value || "").trim();
      if (!name) { alert("群名不能为空"); el("hsName").focus(); return; }
      el("hsCreate").disabled = true;
      try {
        // 不再传任何服务器地址 —— 建群只做两件事：生成群密钥、启动 P2P 监听
        const d = await api("/api/hive/create", { name: name });
        if (!d.ok) { alert(d.error || "建群失败"); return; }
        el("hiveSetup").hidden = true;
        await loadGroups();
        openGroup(d.group.gid);
        // 建完只讲一件事：密码。顺手复制到剪贴板，省得他去抄。
        // （原来这里弹 6 行，含监听端口和局域网 IP，新手看完还是不知道该干什么）
        const pw = (d.group && d.group.password) || "";
        if (pw) {
          const pretty = (pw.match(/.{1,4}/g) || []).join("-");
          try { await navigator.clipboard.writeText(pretty); }
          catch (e) {
            // http:// 访问时没有 navigator.clipboard，退化成隐藏 textarea
            const t = document.createElement("textarea");
            t.value = pretty;
            t.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
            document.body.appendChild(t);
            t.select();
            try { document.execCommand("copy"); } catch (_) { /* 忽略 */ }
            t.remove();
          }
          setTimeout(() => {
            alert("群建好了 ✅\n\n入群密码：" + pretty + "（已复制）\n\n"
              + "把它发给对方，他点「🔑 密码入群」输进去就能进 —— "
              + "同一个 WiFi、不同网络都一样，不用给地址。");
          }, 300);
        }
      } catch (e) { alert("建群失败：" + e.message); }
      finally { el("hsCreate").disabled = false; }
    });

    // 2026-11-14：原来弹窗里有两个框（密码 + 对方地址），新手根本不知道第二个要不要填 ——
    // 而现在跨网络也靠中继目录按密码自动找群，地址只是兜底。所以默认只给密码一个框，
    // 只有「密码本身没错、但就是没找到群」时，才把地址框展开并告诉他去哪拿。
    function joinFlow(opt) {
      const o = opt || {};
      openModal({
        title: "密码入群",
        hint: o.showAddr
          ? "还是没找到群。让对方点群名旁边的「📡 我的地址」，"
            + "把「跨网」（punch:// 开头）那串整段复制给你，粘到下面的地址框里。\n"
            + "（如果你们连的是同一个 WiFi，应该不用填地址 —— 留空再试一次）"
          : "输入群主给你的 12 位密码，大小写都行。\n"
            + "不用管地址 —— 同一个 WiFi、不同网络都能直接进。",
        input: o.pw || "",
        inputMode: "password",
        placeholder: "XXXX-XXXX-XXXX",
        extra: o.showAddr ? (o.addr || "") : null,
        extraPlaceholder: "整段粘贴对方给的地址，如 punch://1.2.3.4:12510",
        okText: "进群",
        onOk: async (v, ex) => {
          const pw = (v || "").trim();
          if (!pw) { alert("密码不能为空"); return false; }
          // 地址兼容五种写法：punch://IP:端口 / udp:// / hive3:// / IP:端口 / 只写 IP
          // ⚠️ 必须剥掉 punch:// —— 它是 UDP 打洞地址，带前缀传给后端会变成
          //    host="punch://1.2.3.4"，socket 直接报 getaddrinfo failed。
          let raw = (ex || "").trim();
          let mode = "";
          if (/^(punch|udp):\/\//i.test(raw)) {
            mode = "punch";
            raw = raw.replace(/^(punch|udp):\/\//i, "");
          } else {
            raw = raw.replace(/^hive[23]?:\/\//i, "");
          }
          let host = "", port = 0;
          if (raw) {
            const m = raw.match(/^\[?([^\]]+?)\]?:(\d+)$/);
            if (m) { host = m[1]; port = parseInt(m[2], 10); }
            else { host = raw; }
          }
          let d;
          try {
            d = await api("/api/hive/join",
              { password: pw, host: host, port: port, mode: mode });
          } catch (e) { alert("入群失败：" + e.message); return false; }
          if (!d.ok) {
            // 没填地址、又没找到群 → 直接把地址框展开重来，别让他卡在这一步
            if (!raw && (d.stage === "notfound" || d.stage === "network")) {
              joinFlow({ showAddr: true, pw: pw });
              return false;
            }
            const stage = d.stage ? "（" + d.stage + "）" : "";
            alert((d.error || "入群失败") + stage);
            return false;
          }
          await loadGroups();
          openGroup(d.group.gid);
          // 已经进群了，只是没和对方建立直连 —— 必须说出来，
          // 否则用户会以为「进群了却收不到消息」是 bug。
          if (d.warn) {
            setTimeout(() => alert("已经进群了，但没能和对方建立直连：\n"
              + d.warn + "\n\n消息仍可通过服务器兜底收发。"), 300);
          }
          return true;
        },
      });
    }
    el("hiveJoinBtn").addEventListener("click", () => joinFlow());

    // ---------------------------------------------------------- 更多菜单
    const moreBtn = el("hiveMore");
    const menu = el("hiveMenu");
    moreBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      menu.hidden = !menu.hidden;
      moreBtn.setAttribute("aria-expanded", menu.hidden ? "false" : "true");
    });
    document.addEventListener("click", (e) => {
      if (menu.hidden) return;
      if (menu.contains(e.target) || moreBtn.contains(e.target)) return;
      menu.hidden = true;
      moreBtn.setAttribute("aria-expanded", "false");
    });

    el("hiveNameBtn").addEventListener("click", () => {
      openModal({
        title: "我的群昵称",
        hint: "群里其他人看到的名字。改完对之后的消息生效。",
        input: myName || "",
        placeholder: "昵称",
        onOk: async (v) => {
          const name = (v || "").trim();
          if (!name) { alert("昵称不能为空"); return false; }
          const d = await api("/api/hive/profile", { name: name });
          if (!d.ok) { alert("修改失败"); return false; }
          myName = d.profile.name;
          loadGroups();
          return true;
        },
      });
    });

    // 🧠 群记忆：按当前群聊内容重建，并把生成结果给用户看一眼
    el("hiveMemBtn").addEventListener("click", async () => {
      if (!curGid) { alert("先在左边选一个群"); return; }
      const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/memory/rebuild",
        { method: "POST", body: {} });
      if (!d.ok) { alert("重建失败：" + (d.error || "未知错误")); return; }
      let content = "";
      try {
        const g = await api("/api/hive/" + encodeURIComponent(curGid) + "/memory");
        content = g.content || "";
      } catch (e) { /* 忽略 */ }
      openModal({
        title: "🧠 群记忆已重建",
        hint: "依据最近 " + (d.msgs || 0) + " 条消息，共 " + (d.chars || 0)
          + " 字。@hd 干活时会自动带上这份记忆当背景。下面是生成的内容（只读，"
          + "再点一次「群记忆」会按最新聊天重新生成）：",
        input: content,
        readonly: true,
        okText: "知道了",
      });

    });

    // 🗑 删除群（仅群主）：二次确认，删的是本地这份，其他人会收到通知一起下线
    el("hiveDelBtn").addEventListener("click", async () => {
      if (!curGid) return;
      const g = groups.find((x) => x.gid === curGid) || {};
      const nm = g.name || curGid;
      if (!confirm("删除群「" + nm + "」？\n\n"
        + "· 群里的聊天记录、附件都会一起下线（移到 data/hive/_deleted，能捞回来）\n"
        + "· 其他成员会收到通知，本地这个群也一起消失\n"
        + "· 这个操作只有群主能做")) return;
      if (!confirm("再确认一次：真的删除「" + nm + "」？")) return;
      const d = await api("/api/hive/" + encodeURIComponent(curGid) + "/delete",
        { method: "POST", body: {} });
      if (!d.ok) { alert("删除失败：" + (d.error || "未知错误")); return; }
      curGid = "";
      toast("已删除群「" + nm + "」");
      loadGroups();
    });

    // 换一个新身份（只在身份冲突时出现）
    el("hiveIdRenew").addEventListener("click", async () => {
      const ok = confirm(
        "换一个新身份？\n\n"
        + "· 你会在群里变成一个新成员（旧身份显示为离线）\n"
        + "· 历史消息不受影响\n"
        + "· 只有在「两台机器共用一个身份」时才需要这么做"
      );
      if (!ok) return;
      const d = await api("/api/hive/profile/renew", {});
      if (!d.ok) { alert("换身份失败：" + (d.error || "未知错误")); return; }
      myId = (d.profile || {}).user_id || myId;
      el("hiveIdWarn").hidden = true;
      loadGroups();
      if (curGid) openGroup(curGid);
    });

    // 2026-11-14：公网中继配置。跨网络的群聊要靠一台公网服务器转发，
    // 但转发的是 mesh 层的密文 —— 服务器既看不到内容，也没有群密钥。
    // 密钥只在本机文件里，接口只回显掩码；只有「刚生成」那一刻会显示全文。
    el("hiveSrvBtn").addEventListener("click", async () => {
      let d = {};
      try { d = (await api("/api/hive/relay")) || {}; }
      catch (e) { d = { ok: false, error: e.message }; }
      const cfg = d.config || {};
      const live = d.live || {};
      let now = "还没配置（现在走局域网/直连）";
      if (cfg.url) {
        now = live.online
          ? "🟢 已连接 " + (live.rtt_ms || 0) + "ms"
          : "⚪ 未连接" + (live.error ? "：" + live.error : "（进群时会自动连）");
        if (live.online) {
          // 2026-11-14：多线路保障 —— 让用户看到「现在走哪条、还有几条备用」
          const cc = live.cand_count || 1;
          now += "\n   · 线路：" + (live.active_url || cfg.url || "");
          now += cc > 1
            ? "（共 " + cc + " 条候选，断一条自动换下一条）"
            : "（只有 1 条）";
          if (live.tls_unverified) {
            now += "\n   · 这条走 TLS 但证书未校验（用 IP 访问时的正常现象，内容仍是密文）";
          }
          if (live.heartbeat_fail) {
            now += "\n   · 心跳已救回 " + live.heartbeat_fail + " 次假死连接";
          }
          const ok = live.direct_ok || 0, bad = live.direct_fail || 0;
          now += "\n   · P2P 直连：" + ok + " 人";
          if (bad) now += "；" + bad + " 人打洞失败，暂时走服务器兜底";
          if (live.all_direct) now += "　✅ 全员直连，消息不经服务器";
          if (live.bypassed) now += "\n   · 已绕过服务器 " + live.bypassed + " 帧";
          if (live.signal_error) now += "\n   · ⚠️ " + live.signal_error;
          (live.p2p || []).forEach((p) => {
            now += "\n   · " + (p.name || p.uid || "?") + "："
              + (p.state === "ok" ? "直连"
                 : p.state === "connecting" ? "打洞中…"
                 : "失败（" + (p.err || "未知") + "）");
          });
        }
      }
      openModal({
        title: "🌐 中继服务器",
        hint: "服务器只做两件事：帮你和对方**交换地址**、在你打洞失败时兜底转发密文。"
          + "\n连上之后聊天走 P2P 直连，服务器收不到消息内容。\n当前：" + now + "\n\n"
          + "地址形如 hive4://你的IP:18765。密钥第一次保存会自动生成，"
          + "再把它填到服务器上（用 deploy 脚本则不用管）。",
        input: cfg.url || "",
        placeholder: "hive4://1.2.3.4:8765",
        extra: "",
        extraPlaceholder: cfg.token_set
          ? "密钥已设置（" + cfg.token_hint + "），留空不改"
          : "中继密钥（留空 = 自动生成）",
        okText: "保存",
        onOk: async (url, tok) => {
          const u = (url || "").trim();
          if (!u) { alert("先填服务器地址"); return false; }
          const body = { url: u, token: (tok || "").trim(), enabled: true };
          if (!body.token && !cfg.token_set) body.gen_token = true;
          let r = {};
          try { r = await api("/api/hive/relay", body) || {}; }
          catch (e) { alert("保存失败：" + e.message); return false; }
          if (!r.ok) { alert("保存失败：" + (r.error || "未知原因")); return false; }
          const newTok = (r.config || {}).token;
          if (newTok) {
            setTimeout(() => {
              openModal({
                title: "🔑 中继密钥已生成",
                hint: "把这串填到服务器（用 deploy 脚本会自动读本机这个文件，"
                  + "手动部署时作为 install 脚本的参数）。只显示这一次。",
                input: newTok, readonly: true,
                copyInput: true, copyValue: newTok, copyLabel: "📋 复制密钥",
                noOk: true,
              });
            }, 60);
            return true;
          }
          let t = {};
          try { t = await api("/api/hive/relay/probe_all", { url: u }) || {}; }
          catch (e) { t = { ok: false, error: e.message }; }
          if (t.ok) {
            alert("已保存。线路体检：" + t.alive + "/" + t.total + " 条可用"
              + (t.alive > 1 ? "（断一条会自动换下一条）"
                 : t.alive === 1 ? "（只有一条，没有冗余）"
                 : "（全都不通，检查服务器和防火墙）"));
          } else {
            alert("已保存，但探测失败：" + (t.error || "未知原因"));
          }
          return true;
        },
      });
    });

    // 2026-11-13：这个按钮原来填「云端中继地址」，后来叫「连接码」，
    // ---------------------------------------------------------- 密钥与部署（2026-11-14）
    // 两种密钥（SSH 私钥 / 中继密钥）都支持「拖文件」和「直接粘贴」，默认打码，
    // 点眼睛才向服务端要明文。配齐后能一键部署，日志在弹窗里实时滚。
    let dpTimer = null;

    function _dpEsc(s) {
      return String(s == null ? "" : s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
    }

    function _dpTag(id, ok, text) {
      const n = el(id);
      if (!n) return;
      n.textContent = text;
      n.className = "dp-tag " + (ok ? "ok" : "bad");
    }

    function buildDeployPanel() {
      const mask = document.createElement("div");
      mask.className = "dp-mask";
      mask.id = "dpMask";
      mask.hidden = true;
      mask.innerHTML = `
        <div class="dp-box">
          <div class="dp-head"><b>🔐 密钥与部署</b><button id="dpClose" title="关闭">✕</button></div>
          <div class="dp-body">
            <div class="dp-status" id="dpStatus">读取中…</div>

            <div class="dp-sec">
              <div class="dp-sec-h">服务器 <span class="dp-tag" id="dpSrvTag">未配置</span></div>
              <div class="dp-row"><input id="dpHost" placeholder="139.199.69.88（也可以直接粘 user@host:22）"></div>
              <div class="dp-row">
                <label>用户</label><input id="dpUser" class="dp-num" placeholder="root">
                <label>端口</label><input id="dpPort" class="dp-num" placeholder="22">
                <label>中继端口</label><input id="dpRelayPort" class="dp-num" placeholder="18765">
              </div>
              <div class="dp-row">
                <button class="btn sm" id="dpSrvSave">保存服务器</button>
                <button class="btn sm ghost" id="dpSrvClear">清除</button>
              </div>
            </div>

            <div class="dp-sec">
              <div class="dp-sec-h">SSH 私钥 <span class="dp-tag" id="dpSshTag">未配置</span></div>
              <div class="dp-drop" id="dpSshDrop">把私钥文件拖到这里，或点这里选文件</div>
              <input type="file" id="dpSshFile" hidden>
              <textarea id="dpSshText" placeholder="也可以直接粘贴私钥全文（-----BEGIN OPENSSH PRIVATE KEY----- …）"></textarea>
              <div class="dp-row">
                <button class="btn sm ghost" id="dpSshEye">👁 显示明文</button>
                <button class="btn sm" id="dpSshSave">保存私钥</button>
                <button class="btn sm ghost" id="dpSshClear">清除</button>
              </div>
              <div class="dp-hint" id="dpSshHint"></div>
            </div>

            <div class="dp-sec">
              <div class="dp-sec-h">中继密钥 <span class="dp-tag" id="dpTokTag">未配置</span></div>
              <div class="dp-drop" id="dpTokDrop">把密钥文件拖到这里，或点这里选文件</div>
              <input type="file" id="dpTokFile" hidden>
              <textarea id="dpTokText" placeholder="也可以直接粘贴中继密钥"></textarea>
              <div class="dp-row">
                <button class="btn sm ghost" id="dpTokEye">👁 显示明文</button>
                <button class="btn sm" id="dpTokSave">保存密钥</button>
                <button class="btn sm ghost" id="dpTokClear">清除</button>
              </div>
            </div>

            <div class="dp-sec">
              <div class="dp-sec-h">部署到服务器</div>
              <div class="dp-row">
                <button class="btn" id="dpRun">🚀 一键部署</button>
                <button class="btn sm ghost" id="dpRestart">只重启服务</button>
                <button class="btn sm ghost" id="dpStop" hidden>停止</button>
              </div>
              <pre class="dp-log" id="dpLog"></pre>
            </div>
          </div>
        </div>`;
      document.body.appendChild(mask);

      el("dpClose").addEventListener("click", closeDeployPanel);
      mask.addEventListener("click", (e) => { if (e.target === mask) closeDeployPanel(); });

      _dpBindDrop("dpSshDrop", "dpSshFile", "dpSshText");
      _dpBindDrop("dpTokDrop", "dpTokFile", "dpTokText");

      el("dpSshEye").addEventListener("click", () => _dpEye("ssh", "dpSshText", "dpSshEye"));
      el("dpTokEye").addEventListener("click", () => _dpEye("relay", "dpTokText", "dpTokEye"));

      el("dpSrvSave").addEventListener("click", async () => {
        const d = await api("/api/deploy/server", {
          host: el("dpHost").value.trim(),
          user: el("dpUser").value.trim() || "root",
          port: parseInt(el("dpPort").value, 10) || 22,
          relay_port: parseInt(el("dpRelayPort").value, 10) || 18765,
        }).catch((e) => ({ ok: false, error: e.message }));
        if (!d.ok) { alert("保存失败：" + (d.error || "未知原因")); return; }
        toast("服务器信息已保存");
        refreshDeploy();
      });
      el("dpSrvClear").addEventListener("click", async () => {
        if (!confirm("清除服务器信息？（已部署的服务不受影响）")) return;
        await api("/api/deploy/server/clear", {}).catch(() => null);
        toast("已清除");
        refreshDeploy();
      });

      el("dpSshSave").addEventListener("click", () => _dpSaveKey("ssh", "dpSshText", "dpSshEye"));
      el("dpTokSave").addEventListener("click", () => _dpSaveKey("relay", "dpTokText", "dpTokEye"));
      el("dpSshClear").addEventListener("click", () => _dpClearKey("ssh"));
      el("dpTokClear").addEventListener("click", () => _dpClearKey("relay"));

      el("dpRun").addEventListener("click", () => _dpStart(false));
      el("dpRestart").addEventListener("click", () => _dpStart(true));
      el("dpStop").addEventListener("click", async () => {
        await api("/api/deploy/stop", {}).catch(() => null);
      });
    }

    // 拖文件：拖进来读成文本填进 textarea（看得见、能核对），也支持点一下选文件。
    function _dpBindDrop(dropId, fileId, textId) {
      const drop = el(dropId), fi = el(fileId), ta = el(textId);
      const read = async (file) => {
        if (!file) return;
        if (file.size > 64 * 1024) {
          alert("这个文件 " + Math.round(file.size / 1024) + "KB，太大了。私钥/密钥一般只有几 KB，确认拖对了没。");
          return;
        }
        let txt = "";
        try { txt = await file.text(); } catch (e) { alert("读文件失败：" + e.message); return; }
        ta.value = txt;
        drop.textContent = "✅ 已读取 " + file.name + "（" + file.size + " 字节），内容在下方，核对后点保存";
      };
      drop.addEventListener("click", () => fi.click());
      fi.addEventListener("change", () => read(fi.files && fi.files[0]));
      ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault(); e.stopPropagation(); drop.classList.add("over");
      }));
      ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault(); e.stopPropagation(); drop.classList.remove("over");
      }));
      drop.addEventListener("drop", (e) => {
        const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        read(f);
      });
    }

    // 眼睛：默认不显示。点一下才向服务端要明文，再点收起。
    async function _dpEye(which, taId, btnId) {
      const ta = el(taId), btn = el(btnId);
      if (btn.dataset.on === "1") {
        ta.value = "";
        btn.dataset.on = "0";
        btn.textContent = "👁 显示明文";
        return;
      }
      const d = await api("/api/deploy/key?which=" + which + "&reveal=1")
        .catch((e) => ({ ok: false, error: e.message }));
      if (!d.ok || !d.text) { alert("还没有保存过，先把文件拖进来或粘贴内容再保存"); return; }
      ta.value = d.text;
      btn.dataset.on = "1";
      btn.textContent = "🙈 隐藏";
    }

    async function _dpSaveKey(which, taId, btnId) {
      const ta = el(taId);
      const txt = (ta.value || "").trim();
      if (!txt) { alert("先把文件拖进来，或者把内容粘进下面的框"); return; }
      const d = await api("/api/deploy/key", { which: which, text: txt })
        .catch((e) => ({ ok: false, error: e.message }));
      if (!d.ok) { alert("保存失败：" + (d.error || "未知原因")); return; }
      toast(which === "ssh" ? "SSH 私钥已保存" : "中继密钥已保存");
      ta.value = "";
      el(btnId).dataset.on = "0";
      el(btnId).textContent = "👁 显示明文";
      refreshDeploy();
    }

    async function _dpClearKey(which) {
      const nm = which === "ssh" ? "SSH 私钥" : "中继密钥";
      if (!confirm("清除" + nm + "？")) return;
      await api("/api/deploy/key/clear", { which: which }).catch(() => null);
      toast(nm + "已清除");
      refreshDeploy();
    }

    async function refreshDeploy() {
      const d = await api("/api/deploy/overview").catch(() => null);
      if (!d || !d.ok) { el("dpStatus").textContent = "读取失败（后端可能还没重启）。"; return; }
      const s = d.server || {}, k = d.ssh_key || {}, t = d.relay_token || {};
      const L = [];
      L.push("服务器：" + (s.configured ? s.host + ":" + s.port + "（" + s.user + "）" : "未配置"));
      L.push("SSH 私钥：" + (k.set
        ? (k.valid === false ? "已配置但格式有问题" : "已配置" + (k.fingerprint ? "　" + k.fingerprint : ""))
        : "未配置"));
      L.push("中继密钥：" + (t.set ? "已配置　" + (t.hint || "") : "未配置"));
      L.push(d.ready ? "✅ 三项齐全，可以部署了" : "⚠️ 还缺：" + ((d.missing || []).join("、")));
      el("dpStatus").textContent = L.join("\n");

      _dpTag("dpSrvTag", !!s.configured, s.configured ? "已配置" : "未配置");
      _dpTag("dpSshTag", !!k.set && k.valid !== false,
        k.set ? (k.valid === false ? "格式有问题" : "已配置") : "未配置");
      _dpTag("dpTokTag", !!t.set, t.set ? "已配置" : "未配置");
      el("dpSshHint").textContent = k.set
        ? (k.hint || "") + (k.size ? "　" + (Math.round(k.size / 102.4) / 10) + " KB" : "")
        : "";

      // 只在空的时候回填 —— 别把用户正在改的内容冲掉
      if (!el("dpHost").value) el("dpHost").value = s.host || "";
      if (!el("dpUser").value) el("dpUser").value = s.user || "root";
      if (!el("dpPort").value) el("dpPort").value = String(s.port || 22);
      if (!el("dpRelayPort").value) el("dpRelayPort").value = String(s.relay_port || 18765);

      if ((d.deploy || {}).state === "running") _dpPollLog();
    }

    async function _dpPollLog() {
      clearTimeout(dpTimer);
      const log = el("dpLog");
      if (!log) return;
      const since = parseInt(log.dataset.seq || "0", 10);
      const d = await api("/api/deploy/log?since=" + since).catch(() => null);
      if (!d || !d.ok) return;
      log.dataset.seq = String(d.seq);
      if (d.lines && d.lines.length) {
        const html = d.lines.map((x) => {
          const t = String(x.t || "");
          let cls = "";
          if (/✅|完成/.test(t)) cls = "dp-ok";
          else if (/❌|失败|⚠️|Traceback|Error/.test(t)) cls = "dp-err";
          return '<span class="' + cls + '">' + _dpEsc(t) + "</span>";
        }).join("\n");
        log.innerHTML += (log.innerHTML ? "\n" : "") + html;
        log.scrollTop = log.scrollHeight;
      }
      if (d.state === "running") {
        el("dpStop").hidden = false;
        el("dpRun").disabled = true;
        el("dpRestart").disabled = true;
        dpTimer = setTimeout(_dpPollLog, 800);
      } else {
        el("dpStop").hidden = true;
        el("dpRun").disabled = false;
        el("dpRestart").disabled = false;
        if (d.state === "done" || d.state === "failed") {
          toast(d.state === "done" ? "部署完成 ✅" : "部署失败，看日志");
          refreshDeploy();
        }
      }
    }

    async function _dpStart(restartOnly) {
      const log = el("dpLog");
      log.innerHTML = "";
      log.dataset.seq = "0";
      const d = await api("/api/deploy/run", { restart_only: !!restartOnly })
        .catch((e) => ({ ok: false, error: e.message }));
      if (!d.ok) { alert("启动失败：" + (d.error || "未知原因")); return; }
      _dpPollLog();
    }

    function openDeployPanel() {
      if (!el("dpMask")) buildDeployPanel();
      el("dpMask").hidden = false;
      el("dpLog").innerHTML = "";
      el("dpLog").dataset.seq = "0";
      refreshDeploy();
    }

    function closeDeployPanel() {
      clearTimeout(dpTimer);
      const m = el("dpMask");
      if (m) m.hidden = true;
    }

    el("deployBtn").addEventListener("click", openDeployPanel);
    // 现在改成「我的地址」—— 群主最常做的事就是把自己的地址发给别人。
    // 同一个 WiFi 下压根用不上地址（UDP 广播自动发现），只有跨网络才需要。
    el("hiveRelayBtn").addEventListener("click", async () => {
      if (!curGid) { alert("先在左边选一个群"); return; }
      let d = {};
      try {
        d = (await api("/api/hive/mesh/code?gid=" + encodeURIComponent(curGid))) || {};
      } catch (e) { d = { ok: false, error: e.message }; }
      if (!d.ok) {
        openModal({
          title: "📡 我的地址",
          hint: "拿不到地址：" + (d.error || "未知原因")
            + "\n\n点一下左边那个群的名字进入群聊，网络会自动启动，再回来看这里。",
          noOk: true,
        });
        return;
      }
      const lan = d.lan_addr || (d.lan_ip ? d.lan_ip + ":" + d.port : "");
      const wan = d.wan_addr || (d.public_ip ? d.public_ip + ":" + d.port : "");
      const ts = d.ts_addr || (d.tailscale_ip ? d.tailscale_ip + ":" + d.port : "");
      // 跨网打洞地址（本项目自带，不需要装任何外部软件）
      const punch = d.punch_code || (d.punch_addr ? "punch://" + d.punch_addr : "");
      // 要发出去的那一行：打洞优先（能穿透家用宽带 NAT），其次 Tailscale，再公网，最后本机
      const copyAddr = punch || ts || wan || lan;
      const copyWhat = punch ? "跨网" : (ts ? "Tailscale" : (wan ? "公网" : "本机"));
      const L = [];
      L.push("【同一 WiFi】对方只输密码就行，不用填地址");
      if (lan) L.push("    本机地址   " + lan);
      L.push("");
      if (punch) {
        L.push("【不同网络 · 推荐】把下面这行发给他，填进「对方地址」");
        L.push("    " + punch);
        L.push("    这是打洞地址，能穿透家用宽带的 NAT，不用公网 IP、不用装任何软件");
        L.push("    双方都在家庭宽带后面时，让他也把他的这行发给你，两边各连一次最稳");
      } else {
        L.push("【不同网络】现在没拿到打洞地址（可能断网，或公共 STUN 被挡了）");
        L.push("    稍等几秒再点开这个窗口重试；仍然没有的话，同一 WiFi 用上面的本机地址");
      }
      if (ts) {
        L.push("");
        L.push("（备用）Tailscale 地址 " + ts);
      }
      if (wan) {
        L.push("（备用）公网地址 " + wan + "，需要在路由器上做 " + d.port + " 端口映射");
      }
      if (copyAddr) {
        L.push("");
        L.push("（点「复制" + copyWhat + "地址」只会复制那一行地址本身，"
          + "不带上面这些说明）");
      }
      openModal({
        title: "📡 我的地址",
        hint: "这是「你」这台机器的地址，点下面的「复制地址」就能发给别人。\n"
          + "消息只在成员机器之间直连，不经过任何服务器。",
        input: L.join("\n"),
        readonly: true,
        copyInput: !!copyAddr,
        copyValue: copyAddr || "",
        copyLabel: "📋 复制" + copyWhat + "地址",
        extra: "",
        extraPlaceholder: "（可选）要主动连别人？把他的地址粘到这里，如 1.2.3.4:8899",
        okText: "连接",
        onOk: async (v, ex) => {
          const c = (ex || "").trim();
          // 没填对方地址 = 只是看看自己的地址，直接关掉
          if (!c) return true;
          try {
            const r = await api("/api/hive/mesh/connect", { gid: curGid, code: c });
            if (!r.ok) {
              alert("连不上：" + ((r.result || {}).error || r.error || "未知原因"));
              return false;
            }
          } catch (e) { alert("连接失败：" + e.message); return false; }
          loadStatus();
          return true;
        },
      });
    });

    // ---------------------------------------------------------- WebSocket
    function connectWs() {
      if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      try {
        ws = new WebSocket(proto + "//" + location.host + "/ws/hive");
      } catch (e) { return; }
      ws.onopen = () => { wsRetry = 0; };
      ws.onmessage = (ev) => {
        let d = null;
        try { d = JSON.parse(ev.data); } catch (e) { return; }
        if (d.type === "hello") { paintStatus(d); return; }
        // 群被群主删除：本机那份也下线了，列表要立刻跟着变
        if (d.type === "group_gone") {
          if (d.gid === curGid) { curGid = ""; }
          toast("群「" + (d.name || d.gid) + "」已被群主删除");
          loadGroups();
          return;
        }
        // 成员表变了（有人进群/退群/被踢）→ 立刻刷成员列表。
        // 原来只能靠 4 秒一次的轮询，别人进群后最多要等 4 秒才看到。
        if (d.type === "members" && d.gid === curGid) { loadStatus(); return; }
        // 有人上线/下线 → 立刻刷在线状态（顺带把积压附件补发的结果反映出来）
        if (d.type === "peers") { loadStatus(); return; }
        // 群文件夹有变化（有人导入 / 有人全员删）→ 面板正开着这个群就立刻刷新。
        // 2026-11-15：不加这条的话，别人拖进来的文件要等手动点「刷新」才看得见。
        if ((d.type === "artifact_put" || d.type === "artifact_del")
            && d.gid === artGid) {
          const _pa = el("hiveArt");
          if (_pa && !_pa.hidden) loadArtifacts();
          return;
        }
        // ★ 2026-11-15：原来条件是 `d.gid === curGid` —— 没打开那个群就把整帧丢掉，
        //   成员永远不知道群里 AI 在干什么。现在**先记群级状态**（群列表显示 ⚙），
        //   只有当前打开的那个群才把帧交给 hdStream 去建卡。
        if (d.type === "hd_stream" && d.frame) {
          const _f = d.frame, _g = d.gid;
          if (_f.phase === "done") {
            if (hdLiveByGid[_g]) { delete hdLiveByGid[_g]; renderGroups(); }
          } else {
            const _t = _f.task || {};
            const _was = !!hdLiveByGid[_g];
            hdLiveByGid[_g] = {
              mid: _f.mid || "",
              phase: _f.phase || "",
              asker: _t.asker || (hdLiveByGid[_g] || {}).asker || "",
              chars: _t.chars || 0,
              ts: Date.now(),
            };
            // 只在「从无到有」时刷列表，否则每帧都重排整个群列表
            if (!_was) renderGroups();
          }
          if (_g === curGid) hdStream(_f);
          return;
        }
        if (d.type === "msg" && d.gid === curGid && d.msg) {
          const s = d.msg.seq || 0;
          // 去重：seq 比当前小的说明已经显示过；-1 是本地待发，允许显示
          if (s > lastSeq || s === -1) {
            if (s > lastSeq) lastSeq = s;
            addMsg(d.msg);
          }
          return;
        }
        // 别人的附件收齐了：那条消息原本可能显示「传输中」，现在能点开了。
        // 直接重渲染那条消息节点（比局部替换附件区简单，也不会错位）。
        if (d.type === "file" && d.gid === curGid && d.file) {
          const fid = d.file.fid || "";
          const mid = d.file.mid || "";
          let hit = null;
          Object.keys(msgIndex).forEach((k) => {
            const m = msgIndex[k];
            if (hit) return;
            if (mid && k === mid) hit = m;
            else if (!mid && (m.files || []).some((f) => f && f.fid === fid)) hit = m;
          });
          if (hit) {
            (hit.files || []).forEach((f) => {
              if (f && f.fid === fid) { f.local = true; f.size = d.file.size || f.size; }
            });
            const node = el("hiveMsgs").querySelector('[data-mid="' + (hit.id || "") + '"]');
            if (node && node.parentNode) node.parentNode.replaceChild(msgNode(hit), node);
          }
        }
      };
      ws.onclose = () => {
        ws = null;
        wsRetry += 1;
        if (mode === "hive") setTimeout(connectWs, Math.min(1000 * wsRetry, 10000));
      };
      ws.onerror = () => { try { ws.close(); } catch (e) { /* 忽略 */ } };
    }

    // ---------------------------------------------------------- 启动
    let saved = "single";
    try { saved = localStorage.getItem("ui_mode") || "single"; } catch (e) { /* 忽略 */ }
    setMode(saved === "hive" ? "hive" : "single");
  })();

})();

/* =====================================================================
   AI 自我迭代抽屉（2026-11-15 用户要求）
     · 右侧滑入面板：AI 的自我反思 / 对用户的观察 / 可增加的功能 /
       网上最新技术动态 / 它想改什么；
     · 想改的会列成「动作」，**必须点批准才动手**（批准时可填备注，
       相当于给它的微调意见）；
     · 逐条批准、整批批准都支持；执行前自动备份，可一键回滚；
     · 显示「建议采纳率」= 真做了多少条 / 一共提了多少条。
   数据在后端 data/self_iterate/，纯本地。
   ===================================================================== */
(function () {
  const btn = document.getElementById("iterBtn");
  if (!btn) return;
  const dot = document.getElementById("iterDot");

  let el = null;          // 抽屉 DOM
  let data = null;        // overview 结果
  let busy = false;
  let noteFor = null;     // {id, kind:'approve'|'reject'} —— 备注框展开中
  let lastSent = "";      // 已上报过的最后一条用户消息（避免重复累积）

  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  // ★ 2026-11-16 计划缓存要做增删改查，PATCH / DELETE 得能发出去。
  //   原来这个函数只会 POST（第二个参数一律当 body），所以补一个 method 参数。
  async function api(url, body, method) {
    // 不传 body = 查询（GET）；传了 body = 提交（POST）。显式给 method 时以它为准。
    const m = method || (body === undefined ? "GET" : "POST");
    const noBody = (m === "GET" || m === "DELETE") || body === undefined;
    const opt = noBody ? { method: m } :
      { method: m, headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body) };
    try {
      const r = await fetch(url, opt);
      return await r.json();
    } catch (e) {
      return { ok: false, error: "请求失败：" + e.message };
    }
  }

  // ---- 自动化暂停开关（绿灯 = 运行中，暗灯 = 已暂停）
  // 用户要求：「可以增加一个暂停按钮，再次按下则继续，正常开启绿灯，暂停暗灯」。
  function paintPause(paused) {
    const box = el && el.querySelector(".iter-pause");
    if (!box) return;
    box.classList.toggle("off", !!paused);
    const dot = box.querySelector(".iter-pause-dot");
    if (dot) dot.title = paused ? "已暂停" : "运行中";
    const t = box.querySelector(".iter-pause-t");
    if (t) t.textContent = paused ? "已暂停" : "自动化";
    box.title = paused
      ? "自动化已暂停：定时反思 / 自检 / 评估 / 自动改代码都不会跑。再点一下恢复"
      : "自动化运行中（绿灯）。点一下暂停所有自动任务";
  }

  async function syncPause() {
    try {
      const d = await api("/api/selfiter/pause");
      if (d && d.ok) paintPause(d.paused);
    } catch (e) { /* 忽略：拿不到状态就不改灯 */ }
  }

  async function togglePause() {
    const box = el && el.querySelector(".iter-pause");
    if (box) box.disabled = true;
    try {
      const d = await api("/api/selfiter/pause", {});
      if (!d || !d.ok) {
        say((d && d.error) || "切换暂停失败", "bad");
        return;
      }
      paintPause(d.paused);
      say(d.paused
        ? "⏸ 自动化已暂停：定时反思、定时自检、抽空自检、自动评估、自动改代码都停了。手动操作照常。"
        : "▶️ 自动化已恢复：绿灯亮，定时任务会照常跑。",
        d.paused ? "warn" : "good");
    } finally {
      if (box) box.disabled = false;
    }
  }

  // ---- 顶栏红点：有等你批准的动作就亮
  async function refreshDot() {
    if (!dot) return;
    try {
      const d = await api("/api/selfiter/overview");
      if (!d || !d.ok) return;
      const n = (d.pending || 0) + (d.approved_waiting || 0);
      dot.hidden = n <= 0;
      dot.textContent = n > 0 ? (n > 9 ? "9+" : String(n)) : "";
      dot.title = n > 0 ? ("有 " + n + " 个动作等你批准") : "";
    } catch (e) { /* 忽略 */ }
  }

  // ---- 把最近几轮对话喂给后端，作为「最近发生了什么」的素材
  function grabRecent() {
    const out = [];
    try {
      const nodes = document.querySelectorAll(".messages .msg");
      const arr = Array.prototype.slice.call(nodes, -10);
      arr.forEach(function (n) {
        if (n.querySelector(".thinking") || n.classList.contains("tip")) return;
        const isUser = n.classList.contains("user");
        const t = (n.textContent || "").replace(/\s+/g, " ").trim().slice(0, 500);
        if (t) out.push({ role: isUser ? "user" : "bot", text: t });
      });
    } catch (e) { /* 忽略 */ }
    return out;
  }

  let pushing = false;
  // 已上报过的问答对指纹。原来每次把最近窗口整段重推，
  // 后端就记成好几条同样的问答，体验评估会误判「用户重复发送同一需求」。
  // ★ 2026-11-16 用户报「点完重启弹窗又出现」：这个 Set 原来只在内存里，
  //   刷新/重启后清空 → 前端把最近 10 条历史对话当新任务重推 → 后端又反思
  //   一轮 → 又改代码 → 弹窗再出现，形成死循环。所以必须持久化。
  const PUSH_LS = "iter_pushed_keys";
  const pushedKeys = new Set();
  try {
    const rawLS = localStorage.getItem(PUSH_LS);
    if (rawLS) (JSON.parse(rawLS) || []).forEach(function (k) { pushedKeys.add(k); });
  } catch (e) { /* 隐私模式 / 坏数据，忽略 */ }
  function savePushed() {
    try { localStorage.setItem(PUSH_LS, JSON.stringify(Array.from(pushedKeys).slice(-300))); } catch (e) {}
  }
  function sigKey(u, a) {
    return String(u || "").slice(0, 120) + "\u0000" + String(a || "").slice(0, 120);
  }
  // ★ 2026-11-16 用户报「每次启动都要自动迭代一轮，134 秒」：
  //   根因是页面一打开就把**当前可见的历史对话**当成新任务上报。指纹用渲染后的
  //   文本算，重启后重新渲染（时间戳/换行/截断标记）会让指纹对不上 → 整段重推
  //   → 后端当新需求 → 又跑一轮。所以页面加载后的第一次调用只「标记不发送」，
  //   之后只有真正新产生的问答才会被上报。
  let warmupDone = false;
  async function pushSignals(opts) {
    if (pushing) return;
    pushing = true;
    const markOnly = (opts && opts.markOnly) || !warmupDone;
    try {
      const arr = grabRecent();
      for (let i = 0; i < arr.length; i++) {
        if (arr[i].role !== "user") continue;
        const nxt = (arr[i + 1] && arr[i + 1].role === "bot") ? arr[i + 1].text : "";
        // 最后一条且还没有回复 → 多半还在流式输出，等下一轮再记
        if (!nxt && i >= arr.length - 1) continue;
        // 预热阶段：只标记「已配对」的历史问答，最后一条没回复的不标记，
        // 这样用户启动后立刻发的新需求仍然能被正常上报。
        const k = sigKey(arr[i].text, nxt);
        if (pushedKeys.has(k)) continue;
        pushedKeys.add(k);
        if (!markOnly) {
          const rr = await api("/api/selfiter/signal",
                               { user: arr[i].text, assistant: nxt });
          // ★ 被节流 / 启动冷却 / 配额挡掉的不算「已推送」：把指纹撤回来，
          //   否则这条真实需求会被永久跳过（启动后 3 分钟内的需求尤其容易撞上）。
          if (rr && rr.skipped && String(rr.skipped).indexOf("已经思考过") < 0) {
            pushedKeys.delete(k);
          }
        }
        i++;
      }
      warmupDone = true;
      if (pushedKeys.size > 400) {
        const keep = Array.from(pushedKeys).slice(-200);
        pushedKeys.clear();
        keep.forEach(function (x) { pushedKeys.add(x); });
      }
      savePushed();
    } finally {
      pushing = false;
    }
  }

  function say(t, kind) {
    if (!el) return;
    const m = el.querySelector(".iter-msg");
    m.textContent = t || "";
    m.className = "iter-msg " + (kind || "");
  }

  // ---- 运行状态（2026-11-15 用户要求「能看到正在自动自迭代」）----
  // 反思是同步阻塞的（抓网 + 论文评估 + LLM，十几到几十秒），原来中间只有一条
  // 静态提示，用户分不清是在跑还是卡死。这里每 1.5 秒拉一次后端状态。
  let status = null;
  let wasRunning = false;
  let pollTimer = null;

  async function pollStatus() {
    try {
      const d = await api("/api/selfiter/status");
      if (d && d.ok) status = d.status;
    } catch (e) { /* 忽略 */ }
    renderStatus();
  }

  function renderStatus() {
    if (!el) return;
    const bar = el.querySelector(".iter-runbar");
    const btn = document.getElementById("iterBtn");
    const s = status || {};
    if (btn) btn.classList.toggle("iter-running", !!s.running);
    if (!bar) return;
    if (!s.running) {
      bar.hidden = true;
      // 从「在跑」变成「跑完了」：自动刷一次列表，用户不用手动点刷新
      if (wasRunning) {
        wasRunning = false;
        load();
        loadActlog();
        loadExp();
        const err = s.error || "";
        // 技术错误翻成人话：用户不需要看 "不是合法 JSON" 这种词
        let msg;
        if (!err) {
          msg = "反思已完成，用时 " + (s.elapsed || 0) + " 秒";
        } else if (/json|合法/i.test(err)) {
          msg = "这轮模型输出格式没对上，已把原始输出存下来（data/self_iterate/last_bad_*.txt），下一轮会自动重试";
        } else if (/欠费|Arrearage/i.test(err)) {
          msg = "反思没跑成：云端账号欠费了，去控制台充值后再试";
        } else if (/Key|密钥/i.test(err)) {
          msg = "反思没跑成：还没填模型 Key";
        } else {
          msg = "上一轮反思失败：" + err;
        }
        say(msg, err ? "bad" : "good");
      }
      return;
    }
    wasRunning = true;
    bar.hidden = false;
    bar.innerHTML =
      '<div class="iter-run-h">' +
        '<span class="iter-run-spin"></span>' +
        '<b>正在自动自迭代</b>' +
        (s.trigger && s.trigger !== "manual"
          ? '<span class="iter-run-tag">' + esc(s.trigger) + '</span>' : '') +
        '<span class="iter-run-el">已 ' + (s.elapsed || 0) + ' 秒</span>' +
      '</div>' +
      '<div class="iter-run-d">' + esc(s.stage_label || "") +
        (s.detail ? ' · ' + esc(s.detail) : '') +
      '</div>';
  }

  function startPoll() {
    stopPoll();
    pollStatus();
    pollTimer = setInterval(pollStatus, 1500);
  }

  function stopPoll() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  function layer() {
    if (el) return el;
    el = document.createElement("div");
    el.className = "iter-layer";
    el.innerHTML =
      '<div class="iter-panel">' +
        '<div class="iter-head">' +
          '<span class="iter-title">🌱 AI 迭代想法</span>' +
          '<button type="button" class="btn sm ghost iter-pause" ' +
            'title="暂停 / 继续所有自动化（定时反思、定时自检、抽空自检、自动评估、自动改代码）">' +
            '<span class="iter-pause-dot"></span>' +
            '<span class="iter-pause-t">自动化</span>' +
          '</button>' +
          '<button type="button" class="btn sm ghost iter-close">关闭</button>' +
        '</div>' +
        '<div class="iter-stats"></div>' +
        // ★ 2026-11-15 用户要求：「反思自检评估以及抽空代码自检彻底成为这个项目的
        //   一项功能，不要放在自动化里面，而是放在迭代想法里面」。
        //   所以这几项不再出现在定时任务列表，常驻在这里：每项一行 ——
        //   节律 / 上次运行与摘要 / 暂停重启 / 立即运行 / 历史。
        // 2026-11-16 用户要求去掉「重启自检」，现在只剩三项：
        //   自我反思（每天 04:30）/ 代码自检（每天 05:10）/ 体验评估（每 120 分钟）。
        '<div class="iter-maint">' +
          '<div class="iter-maint-h">' +
            '<span class="iter-maint-t">🛠 自我维护</span>' +
            '<span class="iter-maint-sub">代码固有功能 · 不占定时任务</span>' +
          '</div>' +
          '<div class="iter-maint-list"></div>' +
        '</div>' +
        '<div class="iter-trust">' +
          '<label class="iter-sw">' +
            '<input type="checkbox" class="iter-trust-cb">' +
            '<span class="iter-sw-t">信任模式</span>' +
          '</label>' +
          '<span class="iter-trust-hint">开启后：我发现的问题、能升级的地方直接改，不用你批准（推荐的新功能仍要你点头）</span>' +
        '</div>' +
        // ★ 2026-11-22 用户要求：「增加一个叫【推荐卡片】的开关，开启时则可以在
        //   对话中直接推送等待批准，关闭时则只在【待批准】里进行推送」。
        '<div class="iter-trust">' +
          '<label class="iter-sw">' +
            '<input type="checkbox" class="iter-rec-cb">' +
            '<span class="iter-sw-t">推荐卡片</span>' +
          '</label>' +
          '<span class="iter-rec-hint">开启后：改进计划会直接在对话里推一张卡片（写清改进原因和好处，思路可展开）等你批；关闭后只进「待批准」面板</span>' +
        '</div>' +
        // ★ 2026-11-23 用户要求：「我想让他加速，但是我希望可以开启和关闭」。
        //   开 = 提高反思/自检/评估频率 + 单轮自动动作数；关 = 按快照逐项还原。
        '<div class="iter-trust">' +
          '<label class="iter-sw">' +
            '<input type="checkbox" class="iter-boost-cb">' +
            '<span class="iter-sw-t">加速</span>' +
          '</label>' +
          '<span class="iter-boost-hint">开启后：反思每 45 分钟、代码自检/体验评估每 8 小时、单轮自动动作 6→16；关闭即按快照还原原节律</span>' +
        '</div>' +
        '<div class="iter-bar">' +
          '<button type="button" class="btn sm iter-run">🔄 现在反思一次</button>' +
          '<button type="button" class="btn sm ghost iter-audit-btn">🔍 代码自检</button>' +
          '<button type="button" class="btn sm ghost iter-regress-btn">🧪 行为回归</button>' +
          '<button type="button" class="btn sm ghost iter-diag-btn">🩺 诊断不达标</button>' +
          '<button type="button" class="btn sm ghost iter-eval-btn">📊 评估体验</button>' +
          '<button type="button" class="btn sm ghost iter-eval-fix-btn">🔧 评估并改进</button>' +
          '<input class="iter-focus" maxlength="200" ' +
            'placeholder="这次想让我重点关注什么？（可留空）">' +
        '</div>' +
        '<div class="iter-runbar" hidden></div>' +
        '<div class="iter-msg"></div>' +
        '<div class="iter-restart" hidden>' +
          '<span>代码已改动，需要重启后端才生效。</span>' +
          '<button type="button" class="btn sm iter-restart-btn">🔁 一键重启</button>' +
        '</div>' +
        '<div class="iter-diag" hidden>' +
          '<input class="iter-diag-task" maxlength="300" placeholder="① 做的是什么任务（必填）">' +
          '<input class="iter-diag-exp" maxlength="300" placeholder="② 预期效果">' +
          '<input class="iter-diag-act" maxlength="300" placeholder="③ 实际结果">' +
          '<input class="iter-diag-evi" maxlength="300" placeholder="④ 证据 / 数值（可留空）">' +
          '<button type="button" class="btn sm iter-diag-go">开始诊断</button>' +
        '</div>' +
        '<div class="iter-body"></div>' +
      '</div>';
    document.body.appendChild(el);
    el.addEventListener("click", function (e) { if (e.target === el) hide(); });
    el.querySelector(".iter-close").onclick = hide;
    el.querySelector(".iter-run").onclick = runReflect;
    el.querySelector(".iter-audit-btn").onclick = runAudit;
    el.querySelector(".iter-regress-btn").onclick = runRegress;
    el.querySelector(".iter-restart-btn").onclick = doRestart;
    el.querySelector(".iter-trust-cb").onchange = onTrustToggle;
    el.querySelector(".iter-rec-cb").onchange = onRecToggle;
    el.querySelector(".iter-boost-cb").onchange = onBoostToggle;
    el.querySelector(".iter-pause").onclick = togglePause;
    el.querySelector(".iter-diag-btn").onclick = toggleDiag;
    el.querySelector(".iter-diag-go").onclick = runDiagnose;
    el.querySelector(".iter-eval-btn").onclick = function () { runEvaluate(false); };
    el.querySelector(".iter-eval-fix-btn").onclick = function () { runEvaluate(true); };
    el.querySelector(".iter-body").addEventListener("click", onBodyClick);
    el.querySelector(".iter-maint-list").addEventListener("click", onMaintClick);
    return el;
  }

  function hide() {
    stopPoll();
    if (el) { el.remove(); el = null; }
    noteFor = null;
    // 🩺 体检结果是**当时的快照**（账本 / 代码都可能已经变了）：关面板就丢掉，
    //   下次打开重新点一次，避免把旧结论当成当前状态。
    _rsiHealthLast = null;
  }

  function show() {
    layer();
    render();
    syncPause();
    load();
    loadExp();
    loadPapers();
    loadActlog();
    loadMaint();
    loadBoost();
    loadLoop();
    loadPlanCache();
    pushSignals();
    startPoll();
    feedProbe();
  }

  // ---------------------------------------------------------- 渲染
  const RISK_LABEL = { low: "低风险", mid: "中风险", high: "高风险" };
  // ★ 2026-11-16 用户报「这么多个失败」：熔断拦下的动作原来标成 failed，
  //   一片红且没有出路。现在熔断 = need_review（待人工复核），可以点按钮放行。
  const ST_LABEL = { pending: "待批准", approved: "已批准·待执行",
                     rejected: "已拒绝", done: "已执行", failed: "失败",
                     need_review: "⚠ 待人工复核" };

  function sec(title, inner) {
    return '<div class="iter-sec"><div class="iter-sec-t">' + esc(title) + '</div>' +
           inner + '</div>';
  }

  // 📊 图表（2026-11-25 用户要求「自迭代加入图表」）
  // 分两类，**绝不混在一起**：
  //   ① 固定图：全部来自后端真实统计（stats / fail_lessons.count），数字不可能编；
  //   ② 模型图：反思时自己画的 charts，后端已用本轮材料核对过数字，
  //      对不上的带 unverified 标记，这里如实标「未核实」，不假装可信。
  function chartBlockHtml(d, p) {
    const st = (d && d.stats) || {};
    const viz = (spec) => {
      try { return _vizHtml(JSON.stringify(spec)); } catch (e) {
        return '<div class="viz viz-err">图表渲染失败：' +
          esc(String((e && e.message) || e)) + "</div>";
      }
    };
    let out = "";
    const funnel = [
      { label: "提出", value: Number(st.proposed) || 0 },
      { label: "已批准", value: Number(st.approved) || 0 },
      { label: "真做了", value: Number(st.done) || 0 },
      { label: "失败", value: Number(st.failed) || 0 },
      { label: "被拒", value: Number(st.rejected) || 0 }
    ].filter((x) => x.value > 0);
    if (funnel.length >= 2) {
      out += '<div class="iter-chart">' + viz({
        type: "bar", title: "动作漏斗（全部历史 · 后端真实统计）",
        unit: "条", data: funnel
      }) + "</div>";
    }
    const rate = Number(st.rate) || 0;
    if (rate > 0) {
      out += '<div class="iter-chart">' + viz({
        type: "donut", title: "采纳率（真做了 ÷ 提出）", unit: "%",
        data: [{ label: "已落地", value: rate },
               { label: "未落地", value: Math.round((100 - rate) * 10) / 10 }]
      }) + "</div>";
    }
    // 失败归因：只画后端真给了 count 的，没 count 的一条都不画
    const fl = ((p && p.fail_lessons) || [])
      .filter((x) => x && Number(x.count) > 0);
    if (fl.length >= 2) {
      out += '<div class="iter-chart">' + viz({
        type: "bar", title: "本轮失败归因（真实次数）", unit: "次",
        data: fl.slice(0, 6).map((x) => ({
          label: String(x.kind || "其他"), value: Number(x.count)
        }))
      }) + "</div>";
    }
    // ② 模型自己画的图
    ((p && p.charts) || []).forEach(function (c) {
      if (!c || !Array.isArray(c.data) || c.data.length < 2) return;
      out += '<div class="iter-chart">' + viz({
        type: c.type || "bar",
        title: (c.title || "本轮结论图") +
          (c.unverified ? "（含未核实数字）" : "（数据来自本轮材料）"),
        unit: c.unit || "", data: c.data
      }) + (c.unverified
        ? '<div class="iter-chart-warn">⚠ 这几项在本轮材料里找不到对应数字，可能是推算：' +
          esc((c.miss || []).join("、")) + "</div>"
        : "") + "</div>";
    });
    if (!out) return "";
    return sec("📊 图表（真实统计 + 本轮结论）",
               '<div class="iter-charts">' + out + "</div>");
  }

  // 用户要求「两者都要：聊天区推一条摘要，详情在抽屉里」。
  // 抽屉和主聊天是两个独立作用域，拿不到 addMsg，所以直接往 .messages 插节点。
  // ⚠️ 用 textContent 不用 innerHTML —— 摘要里含用户原话，不能当 HTML 解析。
  function pushChat(text) {
    try {
      const box = document.querySelector(".messages");
      if (!box || !text) return;
      const d = document.createElement("div");
      d.className = "msg assistant";
      const b = document.createElement("div");
      b.className = "bubble iter-push";
      b.textContent = text;
      d.appendChild(b);
      box.appendChild(d);
      box.scrollTop = box.scrollHeight;
    } catch (e) { /* 聊天区可能还没渲染，忽略 */ }
  }

  // 🧾 改动证据卡（2026-11-17 用户要求）：把后端给的 evidence 压成一句话
  //   「针对 XX 失败 N 次 · 回归 通过/失败」。
  //   数据来源只有一个：后端（actlog 从近 300 条日志统计的 count + 真跑回归的结论）。
  //   前端**绝不补默认值** —— count 缺失就写「次数未知」，回归没跑就整段不写，
  //   否则又变成「卡片上有个看起来很像证据的假数字」。
  function eviText(evi) {
    if (!evi || typeof evi !== "object" || !evi.fail_kind) return "";
    const fk = String(evi.fail_kind);
    const cnt = (typeof evi.count === "number" && evi.count >= 0) ? evi.count : null;
    const rr = evi.regression ? String(evi.regression) : "";
    const rrTxt = rr === "pass" ? "通过" : rr === "fail" ? "失败"
      : rr === "skip" ? "跳过" : "";
    let seg = "针对 " + fk + " 失败" + (cnt === null ? "（次数未知）" : " " + cnt + " 次");
    if (rrTxt) seg += " · 回归 " + rrTxt;
    if (evi.phantom) seg += " · ⚠ 无真实失败依据";
    return seg;
  }

  function actionsHtml(actions) {
    actions = actions || [];
    if (!actions.length) {
      return '<div class="iter-li">这次没有提出要改代码的动作。</div>';
    }
    // ★ 2026-11-16 用户要求：「单个批准 / 批量批准都要，拒绝也共用勾选框；
    //   单个批准立即执行，批量批准先攒着，等你点「▶ 执行已批准的」」。
    let h = '<div class="iter-act-btns" style="margin-bottom:10px">' +
      '<button type="button" class="btn sm iter-all-ok">✓ 全部批准</button>' +
      '<button type="button" class="btn sm ghost iter-all-no">✕ 全部拒绝</button>' +
      '<button type="button" class="btn sm iter-sel-ok">✓ 批准选中</button>' +
      '<button type="button" class="btn sm ghost iter-sel-no">✕ 拒绝选中</button>' +
      '<button type="button" class="btn sm ghost iter-exec">▶ 执行已批准的</button>' +
      '<button type="button" class="btn sm ghost iter-rb">↩ 回滚已执行的</button>' +
      '</div>';
    actions.forEach(function (a) {
      const risk = a.risk || "mid";
      // done / failed 的动作已经跑完了，勾了也没用，不给勾选框。
      const pickable = (a.status !== "done" && a.status !== "failed");
      // 待人工复核也算「可勾选」——勾上后点「批准选中」就是批量放行。
      h += '<div class="iter-act risk-' + esc(risk) + ' st-' + esc(a.status) +
        '" data-id="' + esc(a.id) + '">' +
        '<div class="iter-act-head">' +
          (pickable ? '<input type="checkbox" class="iter-ck" title="勾选后可批量批准 / 拒绝">' : '') +
          '<span class="iter-act-t">' + esc(a.title) + '</span>' +
          '<span class="iter-risk">' + esc(RISK_LABEL[risk] || risk) + '</span>' +
          // ★ 2026-11-16 用户要求：单条「复核通过并执行」按钮明确落地。
          //   need_review 改造已生效（42 条已迁移），但单条放行按钮的 DOM 位置与
          //   操作路径一直没交付 —— 用户只能靠「批准选中」批量放行，单条没法点。
          //   这里在每行动作头右侧固定一颗「✅ 通过并执行」，只对 need_review 显示；
          //   点击直接调 /api/selfdev/review/approve?id=xxx（后端 force_execute 放行
          //   并重置熔断计数），成功后把本行状态就地改成「已批准·待执行」，
          //   再触发一次抽屉刷新，让「▶ 执行已批准的」能立刻把它跑掉。
          (a.status === 'need_review'
            ? '<button type="button" class="btn sm iter-approve-one" ' +
              'data-id="' + esc(a.id) + '" ' +
              'title="人工复核通过：放行这条动作并重置该文件的熔断计数，之后可点「▶ 执行已批准的」执行">' +
              '✅ 通过并执行</button>'
            : '') +
          '<span class="iter-act-st">' + esc(ST_LABEL[a.status] || a.status) + '</span>' +
        '</div>' +
        '<div class="iter-act-d">' + esc(a.detail) + '</div>' +
        '<div class="iter-act-f">' + esc((a.files || []).join(" · ") || "（未指定文件）") + '</div>';
      // 2026-11-15：用户问「创新到底有没有论文依据」。原来只按 has_paper
      // 分两色，而 has_paper 曾只看「有没有书名号」——模型写「无论文直接
      // 支撑X…可参考《Y》」也被算成有依据，编造的标题更看不出来。
      // 现在后端给出核验结果（level/score/rank/why），按四档展示：
      //   强依据 = 真实存在且全库前列；弱依据 = 真实但相关度中等；
      //   无依据 = 没引用或引了但不相关；引用存疑 = 库里查不到（疑似编造）。
      if (a.theory) {
        var pr = a.paper_rel || {};
        var lv = pr.level || (a.has_paper ? "weak" : "none");
        var LVL = { strong: "强依据", weak: "弱依据", disclaimed: "仅参考·非依据",
                    none: "无依据", unverified: "引用存疑", unknown: "未核验" };
        var lab = LVL[lv] || lv;
        if (pr.fabricated) lab += "·含编造";
        h += '<div class="iter-theory lv-' + esc(lv) + '">' +
             '<b>📄 ' + esc(lab) + '：</b>' + esc(a.theory) +
             (pr.why ? '<div class="iter-rel">核验：' + esc(pr.why) + '</div>' : '') +
             '</div>';
      }
      // 2026-11-15：用户要「详细说明实现了什么功能 / 改了什么」。
      // 后端从补丁归纳出「新建/修改 + 增删行 + 新增或动到的函数」，这里直接摊开讲。
      if (a.changelog && a.changelog.summary) {
        h += '<div class="iter-li iter-chg"><b>这次改了什么：</b>' +
             esc(a.changelog.summary) + '</div>';
      }
      // 🧾 改动证据卡：动作自带 evidence（{fail_kind, count, regression}）时，直接
      //   摊一句「针对 XX 失败 N 次 · 回归 通过/失败」，不用点开复核卡才知道依据。
      //   need_review 那条分支已经画了更详细的证据卡，这里不重复。
      if (a.status !== "need_review") {
        const _evTex = eviText(a.evidence);
        if (_evTex) h += '<div class="iter-li iter-act-evi">🔎 ' + esc(_evTex) + '</div>';
      }
      if (a.error) {
        // 2026-11-15：失败分类显示。用户问「为什么信任模式下迭代会显示失败」——
        // 查完 11 条历史失败发现：5 条是护栏**按设计**拦下的（反复修改熔断、
        // 拒绝占位式修补），6 条才是真问题（JSON 解析、文件截断、回归超时）。
        // 以前两者在界面上一模一样，都是红底「失败」，难怪看着像系统坏了。
        const FK = {
          guard: { t: "护栏拦截 · 正常", c: "#2b6cb0" },
          model: { t: "模型输出问题", c: "#b7791f" },
          env: { t: "环境/超时 · 可重跑", c: "#b7791f" },
          unsolved: { t: "功能未做成 · 已回滚", c: "#c53030" },
          other: { t: "其他", c: "#718096" }
        };
        const fk = a.fail_kind || "other";
        const f = FK[fk] || FK.other;
        h += '<div class="iter-li iter-fail fk-' + esc(fk) + '">' +
             '<b class="iter-fk-t" style="color:' + f.c + '">' +
             esc(f.t) + '</b>' + esc(a.error) + '</div>';
        // 2026-11-16：把失败分类与累计次数摊开显示，方便判断是偶发还是反复踩坑。
        // count 为 0 或缺失时不渲染（老数据没有这个字段）。
        const fkCount = Number(a.count);
        if (a.fail_kind && fkCount > 0) {
          h += '<div class="iter-li iter-fk-meta">针对：' +
               esc(String(a.fail_kind)) + ' ×' + esc(String(fkCount)) + '</div>';
        }
      }
      if (a.note) {
        h += '<div class="iter-li">你的备注：' + esc(a.note) + '</div>';
      }
      if (noteFor && noteFor.id === a.id) {
        h += '<textarea class="iter-note" placeholder="' +
          (noteFor.kind === "approve" ? "要不要补充点什么？（比如「只做最小改动」「注意别动 XX」），可留空" : "拒绝的理由（可留空）") +
          '"></textarea>' +
          '<div class="iter-act-btns" style="margin-top:8px">' +
            '<button type="button" class="btn sm iter-confirm">确认' +
              (noteFor.kind === "approve" ? "批准" : "拒绝") + '</button>' +
            '<button type="button" class="btn sm ghost iter-cancel">取消</button>' +
          '</div>';
      } else if (a.status === "pending" || a.status === "rejected") {
        // 「批准并执行」—— 单条批准按你的要求立即执行。
        h += '<div class="iter-act-btns">' +
          '<button type="button" class="btn sm iter-ok">✓ 批准并执行</button>' +
          '<button type="button" class="btn sm ghost iter-no">✕ 拒绝</button>' +
          '</div>';
      } else if (a.status === "need_review") {
        // ★ 2026-11-16 用户要求：「如果要人工复核就在前端一个审核的按钮」。
        //   熔断拦下的动作不是失败，是「等你点头」。点这个按钮 → 放行 + 重置该文件
        //   的熔断计数 + 立刻执行。想放弃就点「✕ 不做」。
        // ★ 2026-11-16 补充（摩擦点「只诊断不修复」）：复核前必须让用户**看得见证据**，
        //   否则「复核通过」等于盲签。这里把动作自带的 evidence / 目标文件 / 锚点
        //   全部摊开，并给出「点哪个按钮、改哪个文件」的定位提示。
        // ★ 2026-11-17 复核入口独立交付：证据卡必须显示「针对哪个真实失败 +
        //   计数 + 回归结果」，否则「复核通过」等于盲签。
        //   数据来源：后端 self_iterate 在动作结果里附的 evidence 对象
        //   （{fail_kind, count, regression}），由 actlog.aggregate_fail_kind
        //   从真实事件聚合，取不到就是 null —— 前端绝不猜常量。
        const eviObj = (a.evidence && typeof a.evidence === "object") ? a.evidence : null;
        const eviText = (a.evidence && typeof a.evidence === "string" && String(a.evidence).trim()) || "";
        const filesArr = Array.isArray(a.files) ? a.files.filter(Boolean) : [];
        const anchorText = (a.anchor && String(a.anchor).trim()) || "";
        // 证据卡主体：优先渲染结构化 evidence（fail_kind + count + regression），
        // 其次退回纯文本 evidence，最后给「无证据」提示。
        let eviBody = "";
        if (eviObj && eviObj.fail_kind) {
          const fk = String(eviObj.fail_kind);
          const cnt = (typeof eviObj.count === "number") ? eviObj.count : null;
          const rr = eviObj.regression ? String(eviObj.regression) : "";
          const rrLabel = rr === "pass" ? "✅ 回归通过"
            : rr === "fail" ? "❌ 回归失败"
            : rr === "skip" ? "⏭ 回归跳过" : "";
          eviBody = '<div class="iter-act-evidence-body">' +
            '<div class="iter-act-evidence-row iter-act-evi">' +
              '<b>🔎 ' + esc(eviText(eviObj) || ("针对 " + fk + " 失败")) + '</b>' +
            '</div>' +
            '<div class="iter-act-evidence-row">' +
              '<span class="iter-act-evidence-k">针对失败</span>' +
              '<code class="iter-act-evidence-v">' + esc(fk) + '</code>' +
            '</div>' +
            (cnt !== null
              ? '<div class="iter-act-evidence-row">' +
                '<span class="iter-act-evidence-k">真实计数</span>' +
                '<span class="iter-act-evidence-v">' + cnt + ' 次</span>' +
                '</div>'
              : '') +
            (rrLabel
              ? '<div class="iter-act-evidence-row">' +
                '<span class="iter-act-evidence-k">回归结果</span>' +
                '<span class="iter-act-evidence-v">' + esc(rrLabel) + '</span>' +
                '</div>'
              : '') +
            '</div>';
        } else if (eviText) {
          eviBody = '<div class="iter-act-evidence-body">' + esc(eviText) + '</div>';
        } else {
          eviBody = '<div class="iter-act-evidence-body iter-act-evidence-empty">' +
            '（这条动作没有附带 evidence —— 后端没查到真实失败记录，' +
            '请结合下方文件与锚点自行判断是否放行）</div>';
        }
        h += '<div class="iter-act-evidence">' +
          '<div class="iter-act-evidence-title">🔎 复核依据（点「复核通过并执行」前请先看这里）</div>' +
          eviBody +
          (filesArr.length
            ? '<div class="iter-act-evidence-files">涉及文件：' +
              filesArr.map(function (f) { return '<code class="iter-act-file">' + esc(String(f)) + '</code>'; }).join(" · ") +
              '</div>'
            : '') +
          (anchorText
            ? '<div class="iter-act-evidence-anchor">定位锚点：<code>' + esc(anchorText) + '</code></div>'
            : '') +
          '</div>' +
          '<div class="iter-act-btns">' +
          '<button type="button" class="btn sm iter-force" title="放行这条被护栏拦下的动作，并立刻执行（会重置该文件的熔断计数）">✔ 复核通过并执行</button>' +
          '<button type="button" class="btn sm ghost iter-no" title="放弃这条动作，不做任何改动">✕ 不做</button>' +
          '</div>' +
          '<div class="iter-act-hint">这是护栏在拦（同一文件 60 分钟内被改太多次），' +
          '不是出故障。确认没问题就放行。</div>' +
          '<div class="iter-act-locate">定位：文件 <code>' +
          (filesArr.length ? esc(filesArr.join(" · ")) : "（未指定）") +
          '</code>' +
          (anchorText ? ' · 选择器/锚点 <code>' + esc(anchorText) + '</code>' : '') +
          '</div>';
      } else if (a.status === "approved") {
        // 已批准但还没执行 —— 允许单条撤回（后端 reject 支持 approved→rejected）。
        h += '<div class="iter-act-btns">' +
          '<button type="button" class="btn sm ghost iter-no">✕ 撤销批准</button>' +
          '</div>';
      }
      h += '</div>';
    });
    return h;
  }

  function listHtml(items, kind) {
    items = items || [];
    if (!items.length) return '<div class="iter-li">（这次没有）</div>';
    return items.map(function (it) {
      let h = '<div class="iter-li">';
      if (kind === "fc") {                       // 未来业务预判
        h += '<b>' + esc(it.biz || "") + '</b>';
        if (it.confidence) h += ' <span class="iter-tag">把握 ' + esc(it.confidence) + '</span>';
        if (it.evidence) h += '<br>依据：' + esc(it.evidence);
        if (it.prepare) h += '<br>可以提前准备：' + esc(it.prepare);
        return h + '</div>';
      }
      if (kind === "nd") {                       // 当下痛点
        h += '<b>' + esc(it.pain || "") + '</b>';
        if (it.evidence) h += '<br>证据：' + esc(it.evidence);
        if (it.impact) h += '<br>影响：' + esc(it.impact);
        return h + '</div>';
      }
      if (kind === "q") {                        // 想问用户
        h += '<b>' + esc(it.q || "") + '</b>';
        if (it.why) h += '<br>为什么问：' + esc(it.why);
        const op = it.options || [];
        if (op.length) h += '<br>可选：' + op.map(function (x) { return esc(x); }).join(" / ");
        return h + '</div>';
      }
      if (kind === "w" && it.severity) {
        h += '<span class="iter-tag">' + esc(it.severity) + '</span>';
      }
      h += '<b>' + esc(it.title || "") + '</b>';
      if (it.detail) h += ' — ' + esc(it.detail);
      if (it.pain) h += '<br>对应痛点：' + esc(it.pain);
      if (it.why) h += '<br>为什么：' + esc(it.why);
      if (it.how) h += '<br>怎么做：' + esc(it.how);
      if (kind === "f") {
        if (it.anchor) h += '<br>改哪里：' + esc(it.anchor);
        if ((it.files || []).length) h += '<br>文件：' + esc((it.files || []).join(" · "));
        if (it.verify) h += '<br>怎么验证：' + esc(it.verify);
        if (it.theory) h += '<br>理论依据：' + esc(it.theory);
      }
      if (it.suggestion) h += '<br>建议：' + esc(it.suggestion);
      if (it.effort) h += ' <span class="iter-tag">工作量 ' + esc(it.effort) + '</span>';
      h += '</div>';
      return h;
    }).join("");
  }

  function techHtml(p) {
    const tk = p.tech_takeaways || [];
    const raw = p.tech_raw || {};
    let h = "";
    if (tk.length) {
      h += tk.map(function (t) {
        return '<div class="iter-tech"><b>' + esc(t.title || "") + '</b>' +
          (t.source ? ' <span class="iter-tag">' + esc(t.source) + '</span>' : "") +
          (t.url ? ' <a href="' + esc(t.url) + '" target="_blank" rel="noopener">原文</a>' : "") +
          '<br>' + esc(t.takeaway || "") +
          (t.applicable ? '<br><i>对我们：' + esc(t.applicable) + '</i>' : "") +
          '</div>';
      }).join("");
    }
    const names = { arxiv: "arXiv 论文", github: "GitHub 热门", hn: "Hacker News", cn: "中文技术媒体" };
    let rawH = "";
    Object.keys(raw).forEach(function (k) {
      const arr = raw[k] || [];
      if (!arr.length) return;
      rawH += '<div class="iter-tech" style="margin-top:6px"><b>' +
        esc(names[k] || k) + '</b><br>' +
        arr.map(function (it) {
          return '· <a href="' + esc(it.url || "#") + '" target="_blank" rel="noopener">' +
            esc(it.title || "") + '</a>';
        }).join("<br>") + '</div>';
    });
    if (!h && !rawH) return '<div class="iter-li">这次没抓到（可能没联网）。</div>';
    return h + (rawH ? '<details><summary class="iter-li" style="cursor:pointer">展开原始抓取结果</summary>' + rawH + '</details>' : "");
  }

  // ---------------------------------------------------------- 体验评估
  let expData = null;

  function scoreChip(v) {
    if (v === null || v === undefined) return "—";
    const n = Number(v);
    if (!isFinite(n)) return "—";
    const cls = n < 5 ? " bad" : (n < 7 ? " mid" : " good");
    return '<b class="iter-sc' + cls + '">' + n.toFixed(1) + '</b>';
  }

  function expHtml() {
    const e = expData;
    if (!e || !e.count) {
      return '<div class="iter-exp-empty">🎯 还没有体验评估。' +
        '点上面「📊 评估体验」，我会给最近几轮打分：任务完成度、过程效率、你的情绪，' +
        '并找出让你不爽的环节。</div>';
    }
    let h = '<div class="iter-sec"><div class="iter-sec-t">🎯 体验评估（已评 ' +
      e.count + ' 次）</div>' +
      '<div class="iter-exp-row">' +
        '<span class="iter-chip">完成度 ' + scoreChip(e.avg_completion) + ' / 10</span>' +
        '<span class="iter-chip">效率 ' + scoreChip(e.avg_efficiency) + ' / 10</span>' +
        (e.trend ? '<span class="iter-chip">趋势 ' + esc(e.trend) + '</span>' : '') +
      '</div>';
    if (e.frictions && e.frictions.length) {
      h += '<div class="iter-exp-sub">反复出现的摩擦点</div>';
      e.frictions.slice(0, 6).forEach(function (f) {
        h += '<div class="iter-li"><b>' + esc(f.tag || "") + '</b> ×' + (f.count || 1) +
          (f.detail ? '<br>' + esc(f.detail) : '') +
          (f.suggestion ? '<br><span class="iter-fix">→ ' + esc(f.suggestion) + '</span>' : '') +
          '</div>';
      });
    }
    if (e.suggestions && e.suggestions.length) {
      h += '<div class="iter-exp-sub">据此想到的改进</div>';
      e.suggestions.slice(0, 5).forEach(function (s) {
        h += '<div class="iter-li"><b>' + esc(s.title || "") + '</b>' +
          (s.kind ? ' <span class="iter-tag">' + esc(s.kind) + '</span>' : '') +
          (s.why ? '<br>' + esc(s.why) : '') +
          (s.how ? '<br><span class="iter-fix">→ ' + esc(s.how) + '</span>' : '') + '</div>';
      });
    }
    h += '</div>';
    return h;
  }

  async function loadExp() {
    const r = await api("/api/selfiter/experience");
    if (r && r.ok) expData = r;
    render();
  }

  async function runEvaluate(improve) {
    if (busy) return;
    busy = true;
    say(improve ? "评估中…不达标我会直接想出改法（约 20~40 秒）"
               : "评估中…给最近 10 轮打分，约 10~20 秒");
    await pushSignals();
    const r = await api("/api/selfiter/evaluate",
      { limit: 10, use_llm: true, improve: !!improve });
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "评估失败", "bad"); return; }
    const rec = r.record || {};
    const c = rec.avg_completion, ef = rec.avg_efficiency;
    let msg = "完成度 " + (c === null || c === undefined ? "—" : c) +
              " / 效率 " + (ef === null || ef === undefined ? "—" : ef);
    if (rec.overall) msg += " —— " + rec.overall;
    if (improve) {
      if (r.need_improve) {
        const acts = (((r.improve || {}).plan) || {}).actions || [];
        msg += " ｜ 需要改进：" + (r.reason || "") + "，已整理 " + acts.length + " 条动作。";
        if (r.need_restart) showRestart(true);
      } else {
        msg += " ｜ 暂时不需要专门改进。";
      }
    }
    say(msg, "good");
    if (improve) await load();
    await loadExp();
  }

  // ---------------------------------------------------------- 论文雷达
  // 后端：GET /api/selfiter/papers?only_high=true → {ok, items, stats}
  // 每篇带 eval（四维分数 + verdict + plan），plan 是分步骤落地计划。
  let papersData = null;

  async function loadPapers() {
    try {
      const r = await api("/api/selfiter/papers?only_high=true&top_k=8");
      if (r && r.ok) {
        papersData = r;
        if (el) render();     // 首次打开时数据是空的，拿到后重渲染一次
      }
    } catch (e) { /* 论文库拿不到不影响抽屉其它部分 */ }
    autoFetchCnki();          // 不 await：抓知网慢，不能挡住面板显示
  }

  // ★ 2026-11-19 用户要求「打开论文雷达时自动抓知网，确保库里有知网的论文」。
  //   ⚠️ 知网按 IP 限流（后端已有 4s 节流 + 10min 结果缓存 + 60s 熔断），
  //      这里再用内存标记挡一层：同一会话 30 分钟内只自动抓一次，
  //      否则每开一次抽屉都要等 4 秒以上。
  let cnkiAutoAt = 0;
  async function autoFetchCnki() {
    const now = Date.now();
    if (now - cnkiAutoAt < 30 * 60 * 1000) return;
    cnkiAutoAt = now;
    try {
      const q = encodeURIComponent("人工智能 多模态");
      const r = await api("/api/selfiter/papers/external?sources=CNKI&max_n=6&q=" + q);
      const n = ((r && r.items) || []).length;
      if (n) {
        say("已自动从知网抓回 " + n + " 篇（入库后参与向量检索）", "good");
        await loadPapersNoAuto();
      }
    } catch (e) { /* 知网抓不到不影响面板，notes 里会有原因 */ }
  }

  // 抓完刷新列表时别再触发一次自动抓（否则会互相递归）
  async function loadPapersNoAuto() {
    try {
      const r = await api("/api/selfiter/papers?only_high=true&top_k=8");
      if (r && r.ok) { papersData = r; if (el) render(); }
    } catch (e) { /* 同上 */ }
  }

  // ★ 2026-11-19 用户要求：论文雷达区放几个按钮，点一下直接跳转。
  //   有检索词就**带词**跳到该站的搜索结果页，没词就开首页。
  //   ⚠️ 只用各站公开、稳定的检索地址（和 backend 的 jump_url 同一套口径），
  //      不拼需要登录/动态参数的内部接口 —— 那种地址过两天就失效。
  const PAPER_SITES = {
    "CNKI":    { home: "https://www.cnki.net/",
                 q: "https://kns.cnki.net/kns8s/defaultresult/index?kw=" },
    "GitHub":  { home: "https://github.com/",
                 q: "https://github.com/search?type=repositories&q=" },
    "百度学术": { home: "https://xueshu.baidu.com/",
                 q: "https://xueshu.baidu.com/s?wd=" },
    "arXiv":   { home: "https://arxiv.org/",
                 q: "https://arxiv.org/search/?searchtype=all&query=" },
    // ★ 2026-11-19 新增两个免费学术站（和 backend jump_url 同口径）
    "Semantic Scholar": { home: "https://www.semanticscholar.org/",
                 q: "https://www.semanticscholar.org/search?q=" },
    "PubMed":  { home: "https://pubmed.ncbi.nlm.nih.gov/",
                 q: "https://pubmed.ncbi.nlm.nih.gov/?term=" },
  };

  // 站点按钮的显示名（中文短名，比英文全名好认）
  const PAPER_SITE_LABEL = {
    "CNKI": "知网", "GitHub": "GitHub", "百度学术": "百度学术",
    "arXiv": "arXiv", "Semantic Scholar": "Semantic Scholar", "PubMed": "PubMed",
  };

  function paperJumpUrl(site, q) {
    const s = PAPER_SITES[site];
    if (!s) return "";
    return q ? (s.q + encodeURIComponent(q)) : s.home;
  }

  // ★ 2026-11-19 用户要求：「在论文雷达这一节**外面**单独放一排（不进折叠）」，
  //   每个站一个按钮，常用所以常驻显示。
  // ★ 2026-11-19 晚 用户改口：「只剩下一排感觉更好一些」——两排压成一排，
  //   一个按钮同时干两件事：输入框有词就带词搜，没词就开首页。功能不丢，版面省一半。
  function paperSitesBar() {
    const sites = Object.keys(PAPER_SITES);
    const lbl = function (s) { return PAPER_SITE_LABEL[s] || s; };
    const btns = sites.map(function (s) {
      return '<button type="button" class="btn sm iter-site" data-site="' +
        esc(s) + '" title="' + esc("搜 " + lbl(s) + "（输入框有词就带词，空则开首页）") +
        '">' + esc(lbl(s)) + '</button>';
    }).join("");
    return '<div class="iter-sites">' +
      '<div class="iter-sites-t">📚 论文网站（有检索词就带词搜，输入框空则开首页）</div>' +
      '<div class="iter-sites-row">' + btns + '</div>' +
      '</div>';
  }

  // ★ 2026-11-19 用户要求「按作者或其他内容找出指定论文；不知道题目也能按主题找」。
  //   这里把检索框做成**条件语法**，一个输入框同时满足三种找法：
  //     「作者:张三」/「作者 张三」 → 按作者
  //     「2024」/「年:2024」        → 按年份
  //     「来源:CNKI」              → 按来源（arXiv/CNKI/GitHub/百度学术）
  //     其余                        → 当主题走向量检索（不知道题目时用这个）
  function parsePaperQuery(text) {
    let s = String(text || "").trim();
    const out = { q: "", author: "", year: 0, source: "" };
    const take = function (re, key) {
      const m = s.match(re);
      if (m) { out[key] = (m[1] || "").trim(); s = s.replace(m[0], " ").trim(); }
    };
    take(/作者[:：]?\s*([^\s]+)/, "author");
    take(/来源[:：]?\s*([^\s]+)/, "source");
    const ym = s.match(/^(?:年[:：])?(\d{4})$/);
    if (ym) { out.year = parseInt(ym[1], 10); s = ""; }
    out.q = s.trim();
    return out;
  }

  async function runPaperSearch(text) {
    if (busy) return;
    const p = parsePaperQuery(text);
    if (!p.q && !p.author && !p.year && !p.source) {
      say("先在输入框写条件：主题词，或「作者:张三」「2024」「来源:CNKI」", "warn");
      return;
    }
    busy = true;
    say("正在检索论文库…");
    const qs = ["top_k=8"];
    if (p.q) qs.push("q=" + encodeURIComponent(p.q));
    if (p.author) qs.push("author=" + encodeURIComponent(p.author));
    if (p.year) qs.push("year=" + p.year);
    if (p.source) qs.push("source=" + encodeURIComponent(p.source));
    const r = await api("/api/selfiter/papers?" + qs.join("&"));
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "检索失败", "bad"); return; }
    papersData = r;
    if (el) render();
    const cond = [];
    if (p.author) cond.push("作者 " + p.author);
    if (p.year) cond.push(p.year + " 年");
    if (p.source) cond.push("来源 " + p.source);
    if (p.q) cond.push("主题 " + p.q);
    say("检索到 " + ((r.items || []).length) + " 条（" + cond.join("｜") + "）",
        (r.items || []).length ? "good" : "warn");
  }

  // ★ 2026-11-19 用户要求「接入知网、GitHub、百度这些」。
  //   原来只有「跳转」按钮（点开对方网站自己搜），本应用里看不到任何结果。
  //   这里补一条真正抓取的链路：能抓的真抓，抓不到就**如实说被拦**并给跳转。
  let paperLive = null;

  async function runPaperLive(text) {
    if (busy) return;
    const p = parsePaperQuery(text);
    if (!p.q && !p.author) {
      say("实时抓取需要主题或作者（如「口型同步」或「作者:张三」）", "warn");
      return;
    }
    busy = true;
    say("正在实时检索知网 / 百度学术 / GitHub / arXiv…" +
        "（知网、百度学术常有反爬，抓不到会如实告诉你）");
    const qs = ["max_n=4"];
    if (p.q) qs.push("q=" + encodeURIComponent(p.q));
    if (p.author) qs.push("author=" + encodeURIComponent(p.author));
    const r = await api("/api/selfiter/papers/external?" + qs.join("&"));
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "实时检索失败", "bad"); return; }
    paperLive = r;
    if (el) render();
    const notes = Object.keys(r.notes || {}).map(function (k) {
      return k + " " + r.notes[k];
    }).join(" · ");
    say("实时抓到 " + (r.total || 0) + " 条｜" + notes,
        (r.total ? "good" : "warn"));
  }

  function paperLiveHtml() {
    const r = paperLive;
    if (!r) return "";
    const items = r.items || [];
    const notes = r.notes || {};
    const jumps = r.jumps || {};
    const noteTxt = Object.keys(notes).map(function (k) {
      return k + " " + notes[k];
    }).join(" · ");
    // 用 <details> 默认收起：不点开不占版面，符合「页面保持简洁」
    let h = '<details class="iter-li" style="margin-bottom:8px">' +
      '<summary><b>🌐 外部实时结果 ' + items.length + ' 条</b>　' +
      esc(noteTxt) + '</summary>';
    items.forEach(function (it) {
      const au = (it.authors || []).slice(0, 3).join("、");
      h += '<div style="margin:6px 0">· <b>' + esc(it.title || "") + '</b> ' +
        '<span class="iter-risk">' + esc(it.source || "") + '</span>' +
        (au ? '<br>　' + esc(au) + (it.year ? '（' + it.year + '）' : '') : '') +
        (it.url ? '<br>　<a href="' + esc(it.url) +
          '" target="_blank" rel="noopener">原文</a>' : '') +
        (it.summary ? '<br>　' + esc(String(it.summary).slice(0, 140)) : '') +
        '</div>';
    });
    const jl = Object.keys(jumps).map(function (k) {
      return '<a href="' + esc(jumps[k]) + '" target="_blank" rel="noopener">' +
        esc(k) + '</a>';
    }).join(" · ");
    if (jl) {
      h += '<div style="margin-top:6px">抓不到就去官网自己搜：' + jl + '</div>';
    }
    return h + '</details>';
  }

  function papersHtml() {
    const pd = papersData || {};
    const st = pd.stats || {};
    let h = '<div class="iter-stats" style="margin-bottom:8px">' +
      '<span class="iter-chip">累计 <b>' + (st.total || 0) + '</b> 篇</span>' +
      '<span class="iter-chip">已评估 <b>' + (st.evaluated || 0) + '</b></span>' +
      '<span class="iter-chip">值得做 <b>' + (st.adopted || 0) + '</b></span>' +
      (st.vec_ready ? '' : '<span class="iter-chip">⚠️ 向量模型未就绪，已退化为关键词</span>') +
      '</div>' +
      // 平台跳转：带上面输入框里的检索词一起跳（没词就开首页）
      '<div class="iter-act-btns" style="margin-bottom:8px">' +
        '<button type="button" class="btn sm ghost iter-paper-jump" data-site="CNKI">知网</button>' +
        '<button type="button" class="btn sm ghost iter-paper-jump" data-site="GitHub">GitHub</button>' +
        '<button type="button" class="btn sm ghost iter-paper-jump" data-site="百度学术">百度学术</button>' +
        '<button type="button" class="btn sm ghost iter-paper-jump" data-site="arXiv">arXiv</button>' +
      '</div>' +
      '<div class="iter-act-btns" style="margin-bottom:10px">' +
        '<button type="button" class="btn sm ghost iter-paper-eval">📡 评估未评估的论文</button>' +
        '<button type="button" class="btn sm ghost iter-paper-search">🔍 检索</button>' +
        '<button type="button" class="btn sm ghost iter-paper-live">🌐 实时抓取</button>' +
        '<input class="iter-focus iter-paper-q" maxlength="60" ' +
          'placeholder="主题 / 作者:张三 / 2024 / 来源:CNKI">' +
      '</div>' +
      paperLiveHtml();
    const items = pd.items || [];
    if (!items.length) {
      return h + '<div class="iter-li">还没有「值得做」的论文。' +
        '点上面的按钮评一批，或先点「🔄 现在反思一次」（会顺手抓最新的 arXiv / GitHub）。<br>' +
        '四维分是：<b>可行性</b>（本机能不能落）/ <b>创新性</b>（真新还是换皮）/ ' +
        '<b>效益</b>（对你有没有用）/ <b>效率</b>（省不省时间）。</div>';
    }
    items.forEach(function (it) {
      const ev = it.eval || {};
      const sc = function (k) {
        const x = ev[k] || {};
        return (x.score === null || x.score === undefined) ? "—" : x.score;
      };
      // ★ 2026-11-19：显示后端提炼的「核心」（一句话 + 3 条要点 + 有没有用）。
      //   没有 core 时退回原来的一句话结论，不留空白。
      const core = it.core || {};
      const coreTxt = core.core || ev.verdict_reason || "";
      const pts = core.points || [];
      h += '<div class="iter-act risk-low">' +
        '<div class="iter-act-head">' +
          // ★ 2026-11-19 修：后端字段是 zh_title，原来写成 title_zh，
          //   取不到就退回英文 title —— 中文标题白抓了，卡片上永远只有英文。
          '<span class="iter-act-t">' + esc(it.zh_title || it.title_zh || it.title || "") + '</span>' +
          '<span class="iter-risk">' + esc(ev.verdict || "") + '</span>' +
          '<span class="iter-act-st">均分 ' + (it.avg == null ? "—" : it.avg) + '</span>' +
        '</div>' +
        '<div class="iter-act-d">可行 ' + sc("feasibility") + ' · 创新 ' + sc("novelty") +
          ' · 效益 ' + sc("benefit") + ' · 效率 ' + sc("efficiency") + '<br>' +
          esc(coreTxt) +
          (pts.length ? ('<br>' + pts.map(function (p, i) {
            return (i + 1) + ". " + esc(p);
          }).join('<br>')) : '') +
          (core.useful ? ('<br><b>有没有用：</b>' + esc(core.useful)) : '') +
          '</div>';
      const plan = ev.plan || [];
      if (plan.length) {
        h += '<div class="iter-act-f">' + plan.map(function (s, i) {
          return (i + 1) + ". " + esc(s.step || "") +
            '（' + esc(s.risk || "?") + '/' + esc(s.effort || "?") +
            '，验证：' + esc(s.verify || "—") + '）';
        }).join("<br>") + '</div>';
      }
      if (it.url) {
        h += '<div class="iter-act-f"><a href="' + esc(it.url) + '" target="_blank" ' +
          'rel="noopener">' + esc(it.url) + '</a></div>';
      }
      h += '</div>';
    });
    return h;
  }

  async function runPaperEval(query) {
    if (busy) return;
    busy = true;
    say(query ? ("正在按「" + query + "」检索并做四维评估…约 20~30 秒")
              : "正在评估未评估的论文（可行性/创新性/效益/效率 + 落地计划）…约 20~30 秒");
    const r = await api("/api/selfiter/papers/evaluate",
      { query: query || "", max_n: 6 });
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "评估失败", "bad"); return; }
    if (!r.evaluated) {
      say((r.msg || "没有待评估的论文") + "（先去「🔄 现在反思一次」抓一批最新的）", "warn");
    } else {
      const miss = (r.missed || []).length;
      say("评估完成：" + r.evaluated + " 篇" +
          (miss ? ("，另有 " + miss + " 篇模型没返回结果（可再点一次）") : "") +
          "。结果已写进论文库，下次反思会用它。", "good");
    }
    await loadPapers();
    if (el) render();
  }

  // ---------------------------------------------------------- 自动执行日志
  // 后端：GET /api/selfiter/actlog?limit=20 → {ok, rows:[{ts,title,files,result,detail,backup,auto}]}
  let actlogData = null;

  async function loadActlog() {
    try {
      const r = await api("/api/selfiter/actlog?limit=20");
      if (r && r.ok) {
        actlogData = r.items || [];
        if (el) render();
      }
    } catch (e) { /* 日志拿不到不影响抽屉其它部分 */ }
  }

  // ---------------------------------------------------------- 自我维护
  // 自我反思 / 代码自检 / 体验评估 —— 用户要求它们「彻底成为这个项目的
  // 一项功能，放在迭代想法里面」，所以常驻在这个抽屉，不占定时任务列表。
  // 2026-11-16 用户要求去掉「重启自检」，只剩这三项。
  // 2026-11-16 二次清理：前端不再读 bootaudit.status / skipTip 等旧字段，
  //   侧栏只显示「每日 05:10 代码自检」这一条固定说明，避免与后端实际状态不一致。
  let maintData = [];

  async function loadMaint() {
    // 只拉剩下的三项（自我反思 / 代码自检 / 体验评估）。
    // 不再请求 /api/bootaudit —— 启动自检已整体关闭，读它的 status 只会
    // 拿到过期字段（skipTip 等），反而让侧栏显示不一致。
    const r = await api("/api/selfiter/maint");
    if (r && r.ok) { maintData = r.items || []; renderMaint(); }
  }

  function renderMaint() {
    const box = el && el.querySelector(".iter-maint-list");
    if (!box) return;
    const rows = maintData || [];
    if (!rows.length) { box.innerHTML = '<div class="iter-li">读取失败，稍后重试。</div>'; return; }
    box.innerHTML = rows.map(function (x) {
      const on = !!x.enabled;
      const last = x.last_run
        ? String(x.last_run).slice(5) + (x.last_seconds ? " · " + x.last_seconds + "s" : "")
        : "还没跑过";
      // 2026-11-16：重启自检已移除，说明行只放「上次摘要 / 这项是干什么的」，
      // 不再拼「本次未自检：xxx」（启动根本不再自检了）。
      // 2026-11-16 二次清理：代码自检这一项固定显示「每日 05:10 代码自检」，
      // 不再读 bootaudit.status / skipTip 等旧字段，避免侧栏与后端状态不一致。
      // ⚠️ 说明行有 max-height:3em + overflow:hidden（约两行），别塞长文案。
      const preview = (x.kind === "selfaudit")
        ? "每日 05:10 代码自检"
        : (x.last_preview || x.desc);
      return '<div class="iter-maint-row' + (on ? "" : " off") + '" data-kind="' + esc(x.kind) + '">' +
        '<span class="iter-maint-i">' + esc(x.icon || "·") + '</span>' +
        '<span class="iter-maint-n">' + esc(x.name) + '</span>' +
        '<span class="iter-maint-r">' + esc(x.rhythm) + '</span>' +
        '<span class="iter-maint-l">' + esc(last) + '</span>' +
        '<button type="button" class="btn sm ghost m-sw" title="暂停 / 重启这一项">' +
          (on ? "运行中" : "已暂停") + '</button>' +
        '<button type="button" class="btn sm ghost m-go">立即运行</button>' +
        '<button type="button" class="btn sm ghost m-his">历史</button>' +
        '<div class="iter-maint-p">' + esc(preview) + '</div>' +
        '<div class="iter-maint-hr-list" hidden></div>' +
      '</div>';
    }).join("");
  }

  async function onMaintClick(e) {
    const row = e.target.closest(".iter-maint-row");
    if (!row) return;
    const kind = row.getAttribute("data-kind");
    const cur = (maintData || []).filter(function (x) { return x.kind === kind; })[0] || {};

    if (e.target.closest(".m-sw")) {
      const r = await api("/api/selfiter/maint/toggle", { kind: kind, enabled: !cur.enabled });
      if (r && r.ok) { await loadMaint(); }
      else { say((r && r.error) || "切换失败", "bad"); }
      return;
    }

    if (e.target.closest(".m-go")) {
      const btn = row.querySelector(".m-go");
      btn.disabled = true; btn.textContent = "运行中…";
      say("正在运行「" + (cur.name || kind) + "」，可能要几十秒…");
      const r = await api("/api/selfiter/maint/run", { kind: kind, force: true });
      await loadMaint();
      const btn2 = row.querySelector(".m-go");
      if (btn2) { btn2.disabled = false; btn2.textContent = "立即运行"; }
      if (!r || !r.ok) { say("「" + (cur.name || kind) + "」失败：" + ((r && r.error) || ""), "bad"); }
      else if (r.skipped) { say("「" + (cur.name || kind) + "」跳过：" + (r.reason || ""), "warn"); }
      else { say("「" + (cur.name || kind) + "」完成（" + (r.seconds || 0) + " 秒）。", "good"); }
      return;
    }

    if (e.target.closest(".m-his")) {
      const box = row.querySelector(".iter-maint-hr-list");
      if (!box.hidden) { box.hidden = true; return; }
      box.hidden = false;
      box.textContent = "读取中…";
      const r = await api("/api/selfiter/maint/history?kind=" + encodeURIComponent(kind) + "&limit=8");
      const runs = (r && r.runs) || [];
      const files = (r && r.files) || [];
      if (!runs.length && !files.length) { box.textContent = "还没有历史记录。"; return; }
      let h2 = runs.map(function (x) {
        return '<div class="iter-maint-hr">' +
          '<span class="t">' + esc(String(x.ts || "").slice(5)) + '</span>' +
          '<span class="' + (x.ok ? "ok" : "bad") + '">' + esc(x.status || "") + '</span>' +
          '<span class="p">' + esc(x.preview || "") + '</span>' +
        '</div>';
      }).join("");
      // 完整正文落盘在 data/schedule_logs（含以前作为定时任务跑的那些），
      // 用户要求「历史保留、能翻到」，所以把文件名也列出来。
      if (files.length) {
        h2 += '<div class="iter-maint-hr"><span class="t">完整记录</span>' +
          '<span class="p">' + esc(files.map(function (f) { return f.name; }).join(" · ")) + '</span></div>';
      }
      box.innerHTML = h2;
    }
  }

  function actlogHtml() {
    const rows = actlogData || [];
    if (!rows.length) {
      return '<div class="iter-li">信任模式还没自动改过代码。开启信任模式后点「🔄 现在反思一次」，' +
        '改完这里会出现记录（时间 / 改了哪个文件 / 成功失败 / 备份位置）。</div>';
    }
    let h = '';
    rows.forEach(function (x) {
      const ok = x.result === "ok";
      // 2026-11-15：用户要「详细说明实现了什么功能 / 改了什么」。
      // changelog 是后端从补丁归纳的结构化摘要；老记录没有这个字段，退回原来的「改了：文件名」。
      const cl = x.changelog || {};
      const det = String(x.detail || "");
      const showDet = det && det !== cl.summary;
      let chg = "";
      if ((cl.files || []).length) {
        let rows2 = "";
        cl.files.forEach(function (f) {
          rows2 += '<div class="iter-chg-row">' +
            '<span class="iter-chg-f">' + esc(f.rel || "") + '</span>' +
            '<span class="iter-chg-n">' + (f.new_file ? "新建" : "修改") +
            ' <b>+' + (f.add || 0) + '</b> <i>−' + (f.del || 0) + '</i></span>' +
            ((f.added || []).length
              ? '<span class="iter-chg-s">新增 ' + esc((f.added || []).join("、")) + '</span>' : '') +
            ((f.touched || []).length
              ? '<span class="iter-chg-s">动到 ' + esc((f.touched || []).join("、")) + '</span>' : '') +
            '</div>';
        });
        chg = '<details class="iter-chg-det"><summary>逐文件明细</summary>' + rows2 + '</details>';
      }
      // 🧾 改动证据卡（2026-11-17 用户要求）：这张卡是「这次自动改动到底针对
      //   什么真实问题」的唯一凭据，必须显示「针对 XX 失败 N 次 · 回归 通过/失败」。
      //   数据来自后端 actlog 行的 evidence 字段：
      //     count      —— actlog 从**近 300 条日志**统计出的真实次数（不是猜的）
      //     regression —— 执行时真跑回归的结论 pass/fail/skip
      //   缺字段时宁可少写一句，也不在前端补默认值。
      const eviLine = eviText(x.evidence);
      h += '<div class="iter-act ' + (ok ? "risk-low" : "risk-high") + '">' +
        '<div class="iter-act-head">' +
          '<span class="iter-act-t">' + esc(x.title || x.action || "") + '</span>' +
          '<span class="iter-risk">' + (ok ? "成功" : "失败") + '</span>' +
          (x.auto ? '<span class="iter-act-st">自动</span>' : '') +
          '<span class="iter-act-st">' + esc(String(x.ts || "").slice(11)) + '</span>' +
        '</div>' +
        '<div class="iter-act-d">' +
          (x.feature ? '<b>实现了什么：</b>' + esc(x.feature) + '<br>' : '') +
          (cl.summary
            ? '<b>改了什么：</b>' + esc(cl.summary)
            : '改了：' + esc((x.files || []).join("、") || "—")) +
          (showDet ? '<br>' + esc(det) : '') +
          (x.backup ? '<br>备份：' + esc(x.backup) : '') +
          (eviLine ? '<div class="iter-act-evi">🔎 ' + esc(eviLine) + '</div>' : '') +
          '</div>' +
        chg +
        '</div>';
    });
    return h;
  }

  // ★ 2026-11-16 用户要求：「要，放在『🌱 迭代想法』顶部」。
  // 显示今天思考几次、生成几个计划（含上限）、自动执行几个。
  let loopStats = null;
  // ★ 2026-11-22 闭环进退（最近几轮是进步还是退步、进退多少、回滚原因）
  let loopGuard = null;

  function loadLoop() {
    fetch("/api/selfloop/stats")
      .then(function (r) { return r.json(); })
      .then(function (d) { loopStats = d; if (el) render(); })
      .catch(function () { /* 拿不到就不显示，不影响抽屉其它内容 */ });
    // 闭环数据单独拉：拿不到也只是少一个 chip，不能让上面那排 chip 跟着空掉
    fetch("/api/selfiter/loop")
      .then(function (r) { return r.json(); })
      .then(function (d) { loopGuard = d; if (el) render(); })
      .catch(function () { /* 同上 */ });
  }

  // ---------- 自循环状态卡（设置抽屉顶部，30 秒刷新）----------
  // ★ 2026-11-16 用户要求：设置抽屉顶部渲染一张状态卡，显示
  //   plans / triggers / runs / last_error / last_run_at，30 秒刷新一次。
  //   数据源 /api/selfloop/status（只读，不会触发思考）。
  //   为什么单独做一张卡而不是塞进「迭代想法」的 chip：
  //     · 迭代想法是「看它想了什么」，设置抽屉是「看它现在什么状态」；
  //     · 状态卡要能一眼看到 last_error（出问题时用户第一眼就该看到红字），
  //       chip 里塞错误信息会被挤成一团。
  let loopStatus = null;
  let _loopStatusTimer = 0;

  function fmtLoopTime(s) {
    const t = String(s || "").trim();
    if (!t) return "—";
    // 后端可能给 "2026-11-16 14:03:22" 或 ISO 串，只取「时:分」够看
    const m = t.match(/(\d{1,2}:\d{2})/);
    if (m) return m[1];
    return t.length > 16 ? t.slice(0, 16) : t;
  }

  function renderLoopStatus() {
    const box = document.getElementById("loopStatusCard");
    if (!box) return;
    const L = loopStatus;
    if (!L) {
      box.innerHTML = '<div class="loop-st-hint">正在读取自循环状态…</div>';
      return;
    }
    if (L.ok === false) {
      box.innerHTML = '<div class="loop-st-hint bad">读取失败：' +
        esc(String(L.error || "未知原因")) + '</div>';
      return;
    }
    const on = !!L.enabled;
    const err = String(L.last_error || "").trim();
    const dp = Number(L.daily_plans || 0);
    const plans = Number(L.plans || 0);
    const planTxt = dp > 0 ? (plans + "/" + dp) : String(plans);
    let h = '<div class="loop-st-head">' +
      '<span class="loop-st-title">🔁 自循环</span>' +
      '<span class="loop-st-dot ' + (on ? "on" : "off") + '" title="' +
        (on ? "已开启" : "已关闭") + '"></span>' +
      '<span class="loop-st-state">' + (on ? "运行中" : "已关闭") + '</span>' +
      (L.busy ? '<span class="loop-st-busy">正在思考…</span>' : '') +
      '<button type="button" class="loop-st-refresh" title="立刻刷新状态">↻</button>' +
      '</div>';
    h += '<div class="loop-st-grid">' +
      '<div class="loop-st-cell"><b>' + plans + '</b><i>计划' +
        (dp > 0 ? ' / ' + dp : '') + '</i></div>' +
      '<div class="loop-st-cell"><b>' + Number(L.triggers || 0) + '</b><i>触发</i></div>' +
      '<div class="loop-st-cell"><b>' + Number(L.runs || 0) + '</b><i>执行</i></div>' +
      '<div class="loop-st-cell"><b>' + esc(fmtLoopTime(L.last_run_at)) + '</b><i>上次运行</i></div>' +
      '</div>';
    if (err) {
      h += '<div class="loop-st-err" title="' + esc(err) + '">⚠ ' + esc(err) + '</div>';
    }
    box.innerHTML = h;
    const btn = box.querySelector(".loop-st-refresh");
    if (btn) btn.onclick = function () { loadLoopStatus(true); };
  }

  function loadLoopStatus(force) {
    const box = document.getElementById("loopStatusCard");
    if (!box) return;
    if (!force && box.dataset.busy === "1") return;
    box.dataset.busy = "1";
    fetch("/api/selfloop/status")
      .then(function (r) { return r.json(); })
      .then(function (d) { loopStatus = d || { ok: false, error: "空响应" }; renderLoopStatus(); })
      .catch(function (e) {
        loopStatus = { ok: false, error: (e && e.message) ? e.message : String(e) };
        renderLoopStatus();
      })
      .then(function () { box.dataset.busy = "0"; });
  }

  // 30 秒刷新：只在设置抽屉打开时跑，关掉就停 —— 别让后台一直轮询。
  function startLoopStatusTimer() {
    if (_loopStatusTimer) return;
    loadLoopStatus(true);
    _loopStatusTimer = setInterval(function () {
      const box = document.getElementById("loopStatusCard");
      // 抽屉关了 / 元素没了 → 停表，下次打开再启动
      if (!box || !box.offsetParent) { stopLoopStatusTimer(); return; }
      loadLoopStatus(false);
    }, 30000);
  }
  function stopLoopStatusTimer() {
    if (_loopStatusTimer) { clearInterval(_loopStatusTimer); _loopStatusTimer = 0; }
  }
  (function bindLoopStatus() {
    const box = document.getElementById("loopStatusCard");
    if (!box) return;
    // 设置抽屉是 <details>：打开时启动刷新，关闭时停表
    const drawer = box.closest("details");
    if (drawer) {
      drawer.addEventListener("toggle", function () {
        if (drawer.open) startLoopStatusTimer(); else stopLoopStatusTimer();
      });
      if (drawer.open) startLoopStatusTimer();
    } else {
      startLoopStatusTimer();
    }
  })();

  // 设置抽屉是 div（不是 <details>）：关着时 #loopStatusCard 的 offsetParent 为 null，
  // 定时器会自己停表；而 bindLoopStatus 只在页面加载时跑一次，再打开不会重跑 ——
  // 所以由抽屉的 open() 主动通知启动 / 停止（见 index.html ⑥ 抽屉开关）。
  window.__loopStatusStart = startLoopStatusTimer;
  window.__loopStatusStop = stopLoopStatusTimer;

  function loopChips() {
    const L = loopStats;
    if (!L || !L.ok) return "";
    if (!L.enabled) return '<span class="iter-chip off">活跃引擎已关</span>';
    // ⚠️ 一开始做成 5 个独立 chip，视觉自查指出「窄面板下排布过密、横向挤压」。
    //   合并成一个 + 一个「正在思考」提示，既够看又不挤。
    const lt = L.last_trigger || {};
    // ⚠️ 必须是 let：下面创意种子那段会 `tip += ...`。原来写成 const，
    //    结果只要今天想到过点子（cr.n > 0），这里就抛 TypeError，
    //    整个「迭代想法」抽屉顶部一排 chip 全都不渲染。
    let tip = "今天触发了 " + (L.triggers_today || 0) + " 次思考，"
              + "生成 " + (L.plans_today || 0) + "/" + (L.daily_plans || 0) + " 个计划，"
              + "自动执行 " + (L.runs_today || 0) + " 个"
              + (lt.at ? "；上次 " + lt.at + "（" + (lt.reason || "") + "）" : "");
    // 2026-11-16 用户反馈「看不到它在想什么」：把独立创意通道的点子摆上来，
    // 否则「活跃」只是个数字，用户感知不到创新。并入现有 chip，不新增控件
    // （窄面板下多一个 chip 就会横向挤压）。
    const cr = L.creative || {};
    if (cr.n) {
      tip += "；今天想到 " + cr.n + " 个新点子：" + (cr.titles || []).join("、");
    }
    // ★ 2026-11-16（用户要求「把成功率可能下降这点彻底解决」）：
    //   光有回滚不够，用户得能一眼看到「放开创新后有没有搞坏东西」。
    //   health 由后端 runtime_metrics 算（已剔除验证用例），这里只负责显示。
    const hl = L.health || {};
    const lv = hl.level || "unknown";
    const cls = lv === "good" ? "on" : (lv === "bad" ? "bad" : "warn");
    const rateTxt = (hl.rate === null || hl.rate === undefined) ? "—" : hl.rate + "%";
    let h = '<span class="iter-chip on" title="' + esc(tip) + '">' +
              '今日 思考 <b>' + (L.triggers_today || 0) + '</b> · 计划 <b>' +
              (L.plans_today || 0) + '/' + (L.daily_plans || 0) + '</b> · 执行 <b>' +
              (L.runs_today || 0) + '</b>' +
              (cr.n ? ' · 💡 新点子 <b>' + cr.n + '</b>' : '') + '</span>';
    h += '<span class="iter-chip ' + cls + '" title="' +
         esc("自动改动成功率 " + rateTxt + "（" + (hl.total || 0) + " 次真实改动，已剔除 " +
             (hl.probe_n || 0) + " 次验证用例）；回滚 " + (hl.rollback || 0) +
             " 次、熔断 " + (hl.fuse || 0) + " 次。" + (hl.tip || "")) + '">' +
         '成功率 <b>' + rateTxt + '</b>' +
         (hl.rollback ? ' · 回滚 ' + hl.rollback : '') + '</span>';
    if (cr.n) {
      h += '<span class="iter-chip on iter-creative" title="点一下让它重新想一批新点子（花一次调用）">' +
           '💡 换一批点子 ↻</span>';
    }
    // ★ 2026-11-22 用户要求「进退多少都得呈现，以及每次回滚的原因是什么」：
    //   把最近一轮的进退放进 chip（不新增控件，避免窄面板横向挤压）。
    const g = (loopGuard && loopGuard.ok) ? (loopGuard.stats || {}) : null;
    if (g && g.rounds) {
      const last = g.last || {};
      const dl = last.delta;
      const arrow = (dl === null || dl === undefined) ? "—" : (dl > 0 ? "↑" : (dl < 0 ? "↓" : "→"));
      const cls2 = (dl > 0) ? "on" : (dl < 0 ? "bad" : "");
      const rbTxt = (last.rollback && last.rollback.reason) ? last.rollback.reason : "";
      h += '<span class="iter-chip ' + cls2 + '" title="' + esc(
        "闭环评分 0-100（静态40 + 回归30 + 功能30）。最近一轮 " +
        (last.before === null || last.before === undefined ? "—" : last.before) + " → " +
        (last.after === null || last.after === undefined ? "—" : last.after) +
        "；共 " + g.rounds + " 轮，进步 " + (g.improved || 0) +
        "、退步 " + (g.regressed || 0) + "、回滚 " + (g.rollbacks || 0) +
        (rbTxt ? "；上次回滚原因：" + rbTxt : "")
      ) + '">闭环 ' + arrow +
      ((dl === null || dl === undefined) ? "—" : (dl > 0 ? "+" : "") + dl) +
      ' · 回滚 <b>' + (g.rollbacks || 0) + '</b></span>';
    }
    if (L.busy) h += '<span class="iter-chip busy">正在思考…</span>';
    return h;
  }

  // 点「换一批点子」→ 强制跳过 24 小时缓存重新生成
  function refreshCreative(node) {
    if (!node || node.dataset.busy === "1") return;
    node.dataset.busy = "1";
    const old = node.innerHTML;
    node.innerHTML = "💡 正在想新点子…";
    fetch("/api/selfloop/creative", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        node.innerHTML = old;
        node.dataset.busy = "0";
        if (d && d.ok) {
          if (typeof toast === "function") {
            toast("想到 " + d.n + " 个新点子：" + (d.titles || []).join("、"));
          }
          loadLoop();
        } else if (typeof toast === "function") {
          toast("没想出可用点子：" + ((d && d.error) || "未知原因"));
        }
      })
      .catch(function () { node.innerHTML = old; node.dataset.busy = "0"; });
  }

  // ---------- 分数曲线图（用户 2026-11-23 要求：肉眼可见的数据与图表） ----------
  // 双线的原因：综合指数看「现在多好」，加速指数看「修得多快」——
  // 只有后者出现斜率递增，才算真的在加速，光看一个分数永远看不出来。
  // ★ 2026-11-25（用户要求「显示时间和新数据」）：x 轴按**真实时间**铺点。
  //   每轮迭代追加一个采样点后，点与点的间隔从几分钟到几小时不等 ——
  //   按索引等距画等于把时间轴画假，时间标签会误导。后端 rsi_trend 现在保留
  //   t（秒级时间戳），这里用它算 x；没有 t 的老数据才退回按索引。
  function rsiSvgLine(pts, key, color) {
    const n = pts.length;
    if (!n) return "";
    const x0 = 34, x1 = 612, y0 = 10, y1 = 120;
    const tv = pts.map(function (p) { return typeof p.t === "number" ? p.t : null; })
                  .filter(function (v) { return v !== null; });
    const t0 = tv.length ? Math.min.apply(null, tv) : 0;
    const t1 = tv.length ? Math.max.apply(null, tv) : 0;
    const span = t1 - t0;
    // 点数由后端 limit 决定（默认请求 120，2026-11-27 起 limit 真正生效；
    // 原来硬编码 60，前端要 120 也只拿 60）。每轮迭代都会新增一个点，
    // 用户要「看到新的数据以及时间」—— 只有画出来才能悬停看具体时刻。
    const dot = n <= 60;
    let d = "", marks = "", on = false;
    for (let i = 0; i < n; i++) {
      const v = pts[i][key];
      if (typeof v !== "number") { on = false; continue; }
      const x = span > 0 && typeof pts[i].t === "number"
        ? x0 + (x1 - x0) * (pts[i].t - t0) / span
        : (n < 2 ? (x0 + x1) / 2 : x0 + (x1 - x0) * i / (n - 1));
      const y = y1 - (y1 - y0) * Math.max(0, Math.min(100, v)) / 100;
      d += (on ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1) + " ";
      on = true;
      if (dot) {
        marks += '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) +
          '" r="2.2" fill="' + color + '"><title>' +
          esc(String(pts[i].ts || "")) + " · " +
          (key === "score" ? "综合" : "加速") + " " + v + "</title></circle>";
      }
    }
    return d ? '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="2"/>' +
      marks : "";
  }

  // X 轴时间刻度：首点 / 中间点 / 末点各标一个 HH:MM，让「什么时候测的」可见。
  function rsiTimeAxis(pts) {
    if (!pts.length) return "";
    const pick = pts.length === 1 ? [0] : [0, Math.floor((pts.length - 1) / 2), pts.length - 1];
    const xs = [34, 323, 612], an = ["start", "middle", "end"];
    // 跨天时首末刻度必须带日期：真实历史有 11-23 → 11-25 的跨度，
    // 只写 HH:MM 会让人以为是同一天的两个时间点。
    const d0 = String(pts[0].ts || "").slice(5, 10);
    const dN = String(pts[pts.length - 1].ts || "").slice(5, 10);
    const multiDay = !!(d0 && dN && d0 !== dN);
    let out = "";
    pick.forEach(function (i, k) {
      const s = String(pts[i].ts || "");
      const hm = s.slice(11, 16);
      const md = s.slice(5, 10);
      if (!hm) return;
      const t = (multiDay && k !== 1 && md) ? (md + " " + hm) : hm;
      out += '<text x="' + xs[k] + '" y="130" fill="#7b8496" font-size="9" text-anchor="' +
        an[k] + '">' + esc(t) + "</text>";
    });
    return out;
  }

  // 2026-11-24（用户要求「教训要能被看见」）：教训正文挂在用户消息末尾（省缓存），
  // 界面上原本看不到。这里显示一行摘要，鼠标悬停可看全部条目。
  function injLine(li) {
    if (!li || !li.ok) return "";
    const ls = li.lines || [];
    const n = li.count || ls.length || 0;
    if (!n) return "";
    const t = String(li.iso || "").slice(11, 16);
    return '<div class="iter-rsi-sp" title="' + esc(ls.join(" / ")) + '">📌 上次注入教训 ' +
      n + ' 条 · ' + esc(t) + ' · ' + (li.chars || 0) + ' 字</div>';
  }

  // 形态标签：**全历史**与**最近窗口**两个口径并列显示。
  // 为什么要两个（2026-11-25 实测）：全 54 点判「③ 斜率递增」，但换到最近
  // 6 小时斜率是 +0.01 —— 只显示一个，会让人误以为「现在还在加速」。
  function trendLine(t) {
    if (!t || !t.shape) return "";
    const sgn = function (v) { return (v > 0 ? "+" : "") + v; };
    let s = "📈 全历史：" + t.shape;
    if (t.slope != null) s += "（" + sgn(t.slope) + " 分/时）";
    if (t.shape_recent) {
      s += " ｜ 最近 " + (t.recent_hours || 0).toFixed(1) + "h：" + t.shape_recent;
      if (t.slope_recent != null) s += "（" + sgn(t.slope_recent) + " 分/时）";
    }
    return '<div class="iter-rsi-sp">' + esc(s) + "</div>";
  }

  function rsiPaint(d) {
    const box = document.getElementById("iter-rsi");
    if (!box) return;
    if (!d || !d.ok) { box.innerHTML = '<div class="iter-li">分数曲线取不到</div>'; return; }
    const pts = ((d.trend || {}).points) || [];
    const ix = d.index || {}, sp = d.speed || {};
    let grid = "";
    [0, 50, 100].forEach(function (v) {
      const y = 120 - 110 * v / 100;
      grid += '<line x1="34" y1="' + y + '" x2="612" y2="' + y + '" stroke="#2a3140"/>' +
        '<text x="6" y="' + (y + 4) + '" fill="#7b8496" font-size="10">' + v + "</text>";
    });
    const bars = (ix.parts || []).map(function (p) {
      const w = Math.round((p.value || 0) * 100);
      return '<div class="iter-rsi-bar"><span>' + esc(p.name) + '</span>' +
        '<i style="width:' + w + '%"></i><b>' + w + '%</b></div>';
    }).join("");
    const spTxt = (sp.parts || []).map(function (p) {
      return esc(p.name) + " " + Math.round((p.value || 0) * 100) + "%（" + esc(p.detail) + "）";
    }).join(" · ");
    const lastTs = pts.length ? String(pts[pts.length - 1].ts || "") : "";
    box.innerHTML =
      '<div class="iter-rsi-top">综合 <b>' + (ix.score == null ? "—" : ix.score) +
      '</b> ｜ 加速 <b>' + (sp.score == null ? "—" : sp.score) + '</b> ｜ 采样 ' +
      ((d.trend && d.trend.total) || pts.length) + ' 点' +
      (d.trend && d.trend.shown < ((d.trend && d.trend.total) || 0)
        ? '（图上最近 ' + d.trend.shown + ' 点' +
          (d.trend.show_raw && d.trend.show_raw > d.trend.shown
            ? '，同分合并自 ' + d.trend.show_raw + ' 次采样' : '') + '）'
        : '') +
      (lastTs ? ' ｜ 最新 ' + esc(lastTs.slice(11, 16)) : "") + '</div>' +
      '<svg viewBox="0 0 620 132" class="iter-rsi-svg">' + grid +
      rsiSvgLine(pts, "score", "#6ea8fe") + rsiSvgLine(pts, "speed", "#7bd88f") +
      rsiTimeAxis(pts) + "</svg>" +
      '<div class="iter-rsi-legend"><i class="c1"></i>综合指数<i class="c2"></i>加速指数</div>' +
      trendLine(d.trend) +
      '<div class="iter-rsi-line">' + esc(d.line || "") + "</div>" +
      '<div class="iter-rsi-bars">' + bars + "</div>" +
      (spTxt ? '<div class="iter-rsi-sp">' + spTxt + "</div>" : "") +
      injLine(d.last_injected);
  }

  // 只拉曲线、不动加速开关（避免轮询把用户正在点的开关重绘掉）。
  function rsiFetch() {
    if (!document.getElementById("iter-rsi")) return;
    fetch("/api/selfiter/rsi?limit=120&show=60")
      .then(function (r) { return r.json(); })
      .then(rsiPaint)
      .catch(function () {
        const box = document.getElementById("iter-rsi");
        // 网络抖动时别把已经画好的图清空
        if (box && !box.querySelector("svg")) {
          box.innerHTML = '<div class="iter-li">分数曲线取不到（后端还没准备好）</div>';
        }
      });
  }

  let _rsiTimer = null;
  function rsiLoad() {
    if (!document.getElementById("iter-rsi")) return;
    rsiFetch();
    speedLoad();
    // 体检卡片：面板重绘过就把上次的结果按原样贴回来（不必再打一次接口）
    if (_rsiHealthLast) rsiHealthPaint(_rsiHealthLast);
    // ★ 2026-11-25（用户要求「每次迭代之后都刷新」）：面板开着时每 20 秒重拉一次。
    //   后端每轮迭代收尾都会追加一个采样点（rsi_sample_iter），
    //   所以线会自己往前长，不用手动刷新页面。面板关掉就自动停表。
    if (!_rsiTimer) {
      _rsiTimer = setInterval(function () {
        if (!document.getElementById("iter-rsi")) {
          clearInterval(_rsiTimer);
          _rsiTimer = null;
          return;
        }
        rsiFetch();
      }, 20000);
    }
  }

  // ---- 加速模式开关（2026-11-23 用户要求「可以开启和关闭」）----
  // 只调 /api/selfiter/speed：开启提高开工频率，关闭按快照还原。
  // 瓶颈（信任模式关着 / 某项上次失败）直接显示在开关下面，避免「开了却不动」。
  function speedPaint(s) {
    const bar = document.getElementById("iter-speed-bar");
    if (!bar) return;
    if (!s || !s.ok) {
      bar.innerHTML = '<span class="iter-li">加速状态取不到</span>';
      return;
    }
    const on = !!s.on;
    const bl = (s.bottlenecks || []).filter(function (x) { return !!x; });
    bar.innerHTML =
      '<button class="iter-speed-btn' + (on ? " on" : "") + '" type="button">' +
        (on ? "⚡ 加速中 · 点此关闭" : "⚡ 开启加速") + '</button>' +
      '<span class="iter-speed-txt">' + esc(s.label || "") + '</span>' +
      (bl.length ? '<div class="iter-speed-bl">' + bl.map(function (x) {
        return '<div>⚠️ ' + esc(x) + '</div>';
      }).join("") + '</div>' : "");
    const btn = bar.querySelector(".iter-speed-btn");
    if (!btn) return;
    btn.onclick = function () {
      btn.disabled = true;
      const old = btn.textContent;
      btn.textContent = "切换中…";
      fetch("/api/selfiter/speed", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ on: !on })
      }).then(function (r) { return r.json(); })
        .then(function (r) { speedPaint(r); rsiLoad(); })
        .catch(function () { btn.disabled = false; btn.textContent = old; });
    };
  }

  function speedLoad() {
    if (!document.getElementById("iter-speed-bar")) return;
    fetch("/api/selfiter/speed")
      .then(function (r) { return r.json(); })
      .then(speedPaint)
      .catch(function () {});
  }

  // ---------- 🩺 RSI 一键体检（账本值 vs 实时重算值并列，2026-11-25） ----------
  // 为什么要有这张卡：用户反复问「RSI 是不是完全正常」「曲线图是不是没更新」。
  // 界面上原来只显示**当场重算**的那个数，而曲线上的点是**上次采样落盘的账本值** ——
  // 两个数长得一模一样，却可能早就分叉了（代码改了、账本还没补点）。
  // 现在一次拉两个值并排显示，差超过阈值就把卡片边框标黄 + 提示「账本落后，建议重算」。
  // 后端：GET /api/rsi/health（只读，不采样、不写账本）。
  let _rsiHealthLast = null;

  function healthAgo(sec) {
    if (sec === null || sec === undefined || isNaN(Number(sec))) return "时间未知";
    const s = Number(sec);
    if (s < 0) return "刚刚";
    if (s < 90) return Math.round(s) + " 秒前";
    if (s < 5400) return Math.round(s / 60) + " 分钟前";
    if (s < 172800) return (s / 3600).toFixed(1) + " 小时前";
    return (s / 86400).toFixed(1) + " 天前";
  }

  function healthNum(v, dig) {
    if (v === null || v === undefined || v === "" || isNaN(Number(v))) return "—";
    return dig ? Number(v).toFixed(dig) : String(v);
  }

  // 卡片正文（纯函数：给什么画什么，方便反复重绘 / 面板重开时恢复上次结果）
  function rsiHealthHtml(d) {
    if (!d || d.ok === false) {
      const why = (d && (d.error || ((d.reasons || [])[0]))) || "后端没返回";
      return '<div class="iter-li">体检失败：' + esc(why) + "</div>";
    }
    const L = d.ledger_last || {}, V = d.live || {}, m = d.metrics || {};
    const same = d.consistent === true;
    // 两个值并排：左边账本（曲线），右边实时（代码）
    let out =
      '<div class="iter-hh-row"><span class="iter-hh-k">账本值（曲线最后一点）</span>' +
        '<b>' + healthNum(L.score, 1) + "</b>" +
        '<span class="iter-hh-ts">' + esc(L.ts || (L.exists === false ? "无采样" : "—")) + "</span></div>" +
      '<div class="iter-hh-row"><span class="iter-hh-k">实时重算（现在这套代码）</span>' +
        '<b>' + healthNum(V.score, 1) + "</b>" +
        '<span class="iter-hh-ts">' + esc(V.ts || "") + "</span></div>";
    // 差值 / 阈值 / 采样点数 / 新鲜度
    const diffTxt = (m.diff === null || m.diff === undefined)
      ? "差值 —" : ("差值 " + (m.diff > 0 ? "+" : "") + Number(m.diff).toFixed(2));
    out += '<div class="iter-hh-meta">' + esc(diffTxt) +
      "（阈值 " + healthNum(m.tol, 1) + "）｜账本 " + (m.samples || 0) + " 点" +
      (m.ledger_age_sec === null || m.ledger_age_sec === undefined
        ? "" : ("｜最后一点 " + esc(healthAgo(m.ledger_age_sec)))) +
      (m.stale ? "｜⚠️ 账本超时（新鲜度阈值 " + healthAgo(m.max_age_sec) + " 内）" : "") +
      (m.window ? "｜窗口 " + esc(m.window) : "") + "</div>";
    // 分项并列（三级校验的第②层：分项接近度；漂了只提示，不改判总分）
    const parts = m.parts || [];
    if (parts.length) {
      out += '<div class="iter-hh-parts">' + parts.map(function (p) {
        const lv = (p.ledger === null || p.ledger === undefined)
          ? "—" : Math.round(Number(p.ledger) * 100) + "%";
        const vv = (p.live === null || p.live === undefined)
          ? "—" : Math.round(Number(p.live) * 100) + "%";
        return '<div class="iter-hh-part' + (p.drift ? " drift" : "") + '">' +
          "<span>" + esc(p.name) + "</span><i>" + lv + " → " + vv + "</i></div>";
      }).join("") + "</div>";
    }
    out += '<div class="iter-hh-verdict">' + (same ? "✅ " : "⚠️ ") +
      esc(d.verdict || (same ? "一致" : "账本落后")) + "：" + esc(d.hint || "") + "</div>";
    return out;
  }

  function rsiHealthPaint(d) {
    const card = document.getElementById("iter-health-card");
    if (!card) return;
    _rsiHealthLast = d;
    card.hidden = false;
    card.className = "iter-health-card" + ((d && d.consistent === false) ? " warn" : "");
    card.innerHTML = rsiHealthHtml(d);
  }

  // 一键体检：只点才拉（不轮询 —— 实时重算要扫一遍账本，没必要每 20 秒跑一次）
  function showRsiHealthCard() {
    const card = document.getElementById("iter-health-card");
    if (!card) return;
    card.hidden = false;
    card.className = "iter-health-card";
    card.innerHTML = '<div class="iter-li">体检中…正在实时重算 RSI（只读，不改账本）</div>';
    fetch("/api/rsi/health")
      .then(function (r) { return r.json(); })
      .then(rsiHealthPaint)
      .catch(function () {
        card.className = "iter-health-card";
        card.innerHTML = '<div class="iter-li">体检取不到：后端没响应（改完代码要重启后端才生效）</div>';
      });
  }

  function render() {
    if (!el) return;
    const d = data || {};
    const st = d.stats || {};
    el.querySelector(".iter-stats").innerHTML =
      '<span class="iter-chip">采纳率 <b>' + (st.rate || 0) + '%</b></span>' +
      '<span class="iter-chip">提了 <b>' + (st.proposed || 0) + '</b> 条</span>' +
      '<span class="iter-chip">真做了 <b>' + (st.done || 0) + '</b> 条</span>' +
      '<span class="iter-chip">待批准 <b>' + (d.pending || 0) + '</b></span>' +
      '<span class="iter-chip">对话样本 <b>' + (d.signals || 0) + '</b></span>' +
      (d.audit ? '<span class="iter-chip">上次自检 <b>' + (d.audit.total || 0) +
                 '</b> 处 · ' + esc(String(d.audit.ts || "").slice(11, 16)) + '</span>' : '') +
      loopChips();

    const s = d.settings || {};
    const cb = el.querySelector(".iter-trust-cb");
    if (cb) cb.checked = !!s.trust_mode;
    const rcb = el.querySelector(".iter-rec-cb");
    if (rcb) rcb.checked = (s.rec_card === undefined ? true : !!s.rec_card);
    const rh = el.querySelector(".iter-rec-hint");
    if (rh) {
      rh.className = "iter-rec-hint" + (s.rec_card === false ? "" : " on");
    }
    const th = el.querySelector(".iter-trust-hint");
    if (th) {
      th.textContent = s.trust_mode
        ? "已开启：发现的问题/可升级处我直接改（不等批准）；推荐的新功能仍要你批准"
        : "开启后：发现的问题/可升级处我直接改（不等批准）；推荐的新功能仍要你批准";
      th.className = "iter-trust-hint" + (s.trust_mode ? " on" : "");
    }

    const body = el.querySelector(".iter-body");
    // ★ 常驻站点条放在最前面：用户要求「外面单独放一排、不进折叠、每次打开都在」
    let h = sec("📈 分数曲线（越陡 = 修得越快）",
      '<div class="iter-speed-bar" id="iter-speed-bar"><div class="iter-li">加速状态加载中…</div></div>' +
      // 🩺 一键体检（用户反复问「RSI 是不是完全正常」「曲线图是不是没更新」）：
      //   曲线上的点是**上次采样落盘的账本值**，实时重算是**现在这套代码**的值。
      //   一个按钮把两个值并排拉出来，不一致时卡片边框标黄。
      '<div class="iter-health" id="iter-health">' +
        '<button class="iter-health-btn" type="button">🩺 体检</button>' +
        '<span class="iter-health-hint">账本值 vs 实时重算值，点一下并列核对（不一致会标黄）</span>' +
        '<div class="iter-health-card" id="iter-health-card" hidden></div>' +
      '</div>' +
      '<div class="iter-rsi" id="iter-rsi"><div class="iter-li">加载中…</div></div>') +
      paperSitesBar() + expHtml() + sec("🛠️ 最近自动执行（信任模式）", actlogHtml());
    const p = d.latest;
    if (!p) {
      body.innerHTML = h + '<div class="iter-empty">还没有反思过。<br><br>' +
        '点上面的「🔄 现在反思一次」，我会先看最近的对话和网上的新技术（arXiv / GitHub / HackerNews / 中文媒体），' +
        '然后告诉你：我哪里做得不好、你在怎么用我、可以加什么功能、以及我想改哪些代码。<br><br>' +
        '⚠️ 想改的东西<b>不会自己动手</b>，都要你点批准。</div>' +
        sec("📡 论文雷达（向量检索 + 四维评估）", papersHtml());
      rsiLoad();
      return;
    }
    h += sec("⏳ 我打算做的改动（" + (p.actions || []).length + " 条，等你批准）",
             actionsHtml(p.actions));
    h += chartBlockHtml(d, p);
    h += sec("🪞 我对自己的反思", listHtml(p.weaknesses, "w"));
    h += sec("👤 我对你的观察", listHtml(p.user_insights, "u"));
    if ((p.forecast || []).length) {
      h += sec("🔮 我猜你接下来会做", listHtml(p.forecast, "fc"));
    }
    if ((p.needs || []).length) {
      h += sec("🧩 你当下卡在哪", listHtml(p.needs, "nd"));
    }
    h += sec("💡 可以加的功能（含为什么）", listHtml(p.features, "f"));
    // 论文回灌闭环：功能是先用真实论文校准过的（2026-11-15）
    var en = (p.paper && p.paper.enrich) || null;
    if (en && (en.papers || en.error)) {
      h += '<div class="iter-enrich">' + (en.papers
        ? "📚 已用 " + en.papers + " 篇真实论文校准，改进了 " + (en.changed || 0) + " 处" +
          (en.seconds ? "（" + en.seconds + "s）" : "")
        : "📚 论文库没召回到相关论文，theory 已如实留空（没有编造）") +
        (en.error ? '<div class="iter-enrich-err">' + esc(en.error) + "</div>" : "") +
        "</div>";
    }
    if ((p.questions || []).length) {
      h += sec("❓ 想问你（回答会改变我下一步）", listHtml(p.questions, "q"));
    }
    h += sec("📡 论文雷达（向量检索 + 四维评估）", papersHtml());
    h += sec("🌐 网上最新动态（抓到 " + (p.tech_total || 0) + " 条）", techHtml(p));
    h += sec("📜 历史反思", (d.history || []).map(function (x) {
      return '<div class="iter-hist">' + esc(x.ts) + " · " + esc(x.summary || "") +
             " · " + (x.actions || 0) + " 条动作</div>";
    }).join("") || '<div class="iter-li">（暂无）</div>');
    h += '<div class="iter-pc-wrap">' + planCacheHtml() + '</div>';
    body.innerHTML = h;
    // 分数曲线：容器已在 h 顶部渲染，这里拉数据把曲线画进去
    rsiLoad();
  }

  // ---------------------------------------------------- 计划缓存（可增删改查）
  // 用户 2026-11-16：「这个能不能不要每次启动都这样，能不能弄成缓存且可增删
  // 改查的形式？」—— 计划本来就是落盘的缓存，但界面只能看不能管。这里补管理。
  let planCache = { items: [], total: 0, q: "" };
  function planCacheHtml() {
    const rows = (planCache.items || []).map(function (x) {
      return '<div class="iter-pc-row" data-pid="' + esc(x.id) + '">' +
        '<div class="iter-pc-h"><span class="iter-pc-ts">' + esc(x.ts || x.id) + '</span>' +
        '<span class="iter-pc-n">' + (x.actions_total || 0) + ' 动作' +
          (x.actions_need_review ? ' · <b>' + x.actions_need_review + ' 待复核</b>' : '') +
        '</span>' +
        '<button class="iter-pc-ed" type="button" title="改摘要">改</button>' +
        '<button class="iter-pc-del" type="button" title="删除这条缓存">删</button></div>' +
        '<div class="iter-pc-sm">' + esc(x.summary || "") + '</div></div>';
    }).join("") || '<div class="iter-li">（还没有缓存的计划）</div>';
    return '<details class="iter-fold"><summary>📚 计划缓存（' +
      (planCache.total || 0) + ' 条）</summary>' +
      '<div class="iter-pc-bar">' +
        '<input class="iter-pc-q" placeholder="搜摘要 / id / 动作" value="' +
          esc(planCache.q || "") + '">' +
        '<button class="iter-pc-search" type="button">搜</button>' +
        '<button class="iter-pc-add" type="button">＋ 新建</button>' +
      '</div><div class="iter-pc-list">' + rows + '</div></details>';
  }
  async function loadPlanCache() {
    try {
      const r = await api("/api/selfiter/plans?limit=40&q=" +
                          encodeURIComponent(planCache.q || ""));
      if (r && r.ok) { planCache.items = r.items || []; planCache.total = r.total || 0; }
    } catch (e) { /* 后端还没更新时忽略 */ }
    const box = layer();
    const wrap = box && box.querySelector(".iter-pc-wrap");
    if (wrap) wrap.innerHTML = planCacheHtml();
  }

  // ---------------------------------------------------------- 动作
  async function load() {
    const d = await api("/api/selfiter/overview");
    if (d && d.ok) data = d;
    render();
    refreshDot();
  }

  async function runReflect() {
    if (busy) return;
    const box = layer();
    const focus = (box.querySelector(".iter-focus").value || "").trim();
    busy = true;
    say("反思中…先抓 arXiv / GitHub / HackerNews / 中文媒体，再让模型想一遍，约 20~40 秒");
    await pushSignals();
    const r = await api("/api/selfiter/reflect",
      { trigger: "manual", use_web: true, focus: focus });
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "反思失败", "bad"); return; }
    say("反思完成：" + ((r.plan && r.plan.summary) || ""), "good");
    if (r.notice) pushChat(r.notice);
    // 信任模式下，后端已经把动作提交到迭代队列 —— 立刻在聊天界面开卡片。
    if (r.task && r.task.ok) {
      feedStart();
      if (r.task.state === "waiting") {
        say("已有迭代在跑，这次计划排在第 " + (r.task.ahead || 1) +
            " 位，前面的结束后会自动接着执行。", "warn");
      }
    }
    if (r.need_restart) showRestart(true);
    await load();
  }

  async function onTrustToggle(e) {
    const on = !!(e && e.target && e.target.checked);
    if (on && !confirm("开启信任模式后，我会把「自己发现的问题、能升级的地方」直接改掉，" +
                       "不再等你批准（包括 main.py 这类高风险文件）。\n" +
                       "⚠️ 但「推荐的新功能」不会自动实现，仍然要你判断后再批准。\n" +
                       "改完只提示你重启，不会自动重启；每次改动仍然会先备份、可回滚。\n\n确定开启？")) {
      e.target.checked = false;
      return;
    }
    const r = await api("/api/selfiter/settings", { trust_mode: on });
    if (!r || !r.ok) {
      say((r && r.error) || "设置失败", "bad");
      e.target.checked = !on;
      return;
    }
    if (data && data.settings) data.settings.trust_mode = on;
    say(on ? "信任模式已开启：我发现的问题、能升级的地方直接改，改完提示你重启；推荐的新功能仍会等你批准。"
           : "信任模式已关闭：改代码前仍会等你批准。", on ? "warn" : "good");
  }

  // ★ 2026-11-22 用户要求加的【推荐卡片】开关。
  //   开：改进计划在对话里直接推卡片等批准（卡片写清改进原因 + 好处，思路可展开）
  //   关：只在「待批准」面板里推，不打扰对话
  async function loadBoost() {
    // 加速开关：面板一打开就同步真实状态，避免「显示开着其实没开」。
    try {
      const r = await api("/api/selfiter/maint/boost");
      const cb = el && el.querySelector(".iter-boost-cb");
      if (!cb) return;
      const on = !!(r && r.on);
      cb.checked = on;
      const hint = el.querySelector(".iter-boost-hint");
      if (hint) {
        hint.className = "iter-boost-hint" + (on ? " on" : "");
        hint.textContent = on
          ? ("加速中" + (r.effective ? "" : "（自动化已暂停，暂不生效）") +
             "：反思 45 分钟一次、自检/评估 8 小时一次、单轮自动动作 " +
             ((r.settings_now || {}).max_auto_actions || "-") + " 条")
          : "开启后：反思每 45 分钟、代码自检/体验评估每 8 小时、单轮自动动作 6→16；关闭即按快照还原原节律";
      }
    } catch (err) { /* 读不到就保持默认文案 */ }
  }

  async function onBoostToggle(e) {
    const on = !!(e && e.target && e.target.checked);
    const hint = el && el.querySelector(".iter-boost-hint");
    if (hint) hint.textContent = on ? "正在开启加速…" : "正在关闭加速…";
    const r = await api("/api/selfiter/maint/boost", { on: on });
    if (!r || !r.ok) {
      say((r && r.error) || "加速开关操作失败", "bad");
      if (e && e.target) e.target.checked = !on;
      loadBoost();
      return;
    }
    say(on ? "加速已开启：反思/自检/体验评估都会更勤，单轮自动动作也更多；随时可以关掉，关掉会按快照还原原节律。"
           : "加速已关闭：节律和执行强度都已按快照还原。", on ? "good" : "warn");
    loadBoost();
  }

  async function onRecToggle(e) {
    const on = !!(e && e.target && e.target.checked);
    const r = await api("/api/selfiter/settings", { rec_card: on });
    if (!r || !r.ok) {
      say((r && r.error) || "设置失败", "bad");
      e.target.checked = !on;
      return;
    }
    if (data && data.settings) data.settings.rec_card = on;
    const hint = el && el.querySelector(".iter-rec-hint");
    if (hint) hint.className = "iter-rec-hint" + (on ? " on" : "");
    say(on ? "推荐卡片已开启：以后改进计划会直接在对话里推卡片等你批。"
           : "推荐卡片已关闭：改进计划只进「待批准」面板，不再打扰对话。",
        on ? "good" : "warn");
  }

  async function runAudit() {
    if (busy) return;
    busy = true;
    say("代码自检中…扫 backend/*.py 和 frontend/*.js（语法 / 跨模块调用 / 路由一致性），约 5~15 秒");
    const r = await api("/api/selfiter/audit", { source: "manual", deep: false });
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "自检失败", "bad"); return; }
    const a = r.audit || {};
    const c = a.counts || {};
    let msg = "自检完成：" + (a.total || 0) + " 处（high " + (c.high || 0) +
              " / mid " + (c.mid || 0) + "），扫了 " + (a.files || 0) + " 个文件，用时 " +
              (a.seconds || 0) + " 秒。";
    const rg = r.regress || {};
    if (rg && rg.summary) {
      msg += rg.ok ? " 行为回归通过（" + (rg.passed || 0) + " 条）。"
                   : " ⚠️ 行为回归失败：" + rg.summary;
    }
    if (r.need_restart) { showRestart(true); msg += " 已自动修好，需要重启才生效。"; }
    say(msg, ((c.high || 0) > 0 || (rg && rg.ok === false)) ? "warn" : "good");
    await load();
  }

  async function runRegress() {
    if (busy) return;
    busy = true;
    say("行为回归中…真跑断言验关键流程（队列/裁剪/路径/嘴部几何/逻辑检查器），约 2 秒");
    const r = await api("/api/selfiter/regress", { scope: "quick" });
    busy = false;
    if (!r) { say("回归接口没响应", "bad"); return; }
    if (r.error) { say("回归跑不起来：" + r.error, "bad"); return; }
    const items = r.items || [];
    const bad = items.filter(function (i) { return !i.ok; });
    const lines = [];
    lines.push((r.ok ? "✅ 行为回归全部通过" : "❌ " + bad.length + " 条回归失败") +
      " · " + (r.passed || 0) + "/" + (r.total || 0) + " 条 · " +
      (r.seconds || 0) + " 秒" +
      (r.skipped ? " · 跳过 " + r.skipped + " 条（缺素材）" : ""));
    items.forEach(function (i) {
      const flag = i.skipped ? "◻" : (i.ok ? "✓" : "✗");
      lines.push(flag + " " + (i.name || "") + (i.why ? " —— " + i.why : ""));
    });
    say(lines.join("\n"), r.ok ? "good" : "bad");
  }

  async function doRestart() {
    if (busy) return;
    if (!confirm("现在重启后端？对话会短暂中断，页面会自动刷新。")) return;
    busy = true;
    say("重启中…页面会自己刷新");
    // ★ 用户要求（2026-11-16）：抽屉这个「一键重启」**不跑**代码自检。
    try { await api("/api/selfdev/apply_restart", { src: "drawer" }); } catch (e) { /* 重启时连接会断，属正常 */ }
    setTimeout(function () { location.reload(); }, 2500);
  }

  function showRestart(on) {
    const box = layer().querySelector(".iter-restart");
    if (box) box.hidden = !on;
  }

  function toggleDiag() {
    const box = layer().querySelector(".iter-diag");
    if (box) box.hidden = !box.hidden;
  }

  async function runDiagnose() {
    if (busy) return;
    const box = layer();
    const task = (box.querySelector(".iter-diag-task").value || "").trim();
    const exp = (box.querySelector(".iter-diag-exp").value || "").trim();
    const act = (box.querySelector(".iter-diag-act").value || "").trim();
    const evi = (box.querySelector(".iter-diag-evi").value || "").trim();
    if (!task) { say("先填「做的是什么任务」", "bad"); return; }
    busy = true;
    say("诊断中…让我判断这是不是代码的问题，约 10~25 秒");
    const r = await api("/api/selfiter/diagnose",
      { task: task, expected: exp, actual: act, evidence: evi });
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "诊断失败", "bad"); return; }
    let msg = "诊断：" + (r.is_code_issue ? "像是代码问题" : "不像代码问题") +
              "（置信度 " + (r.confidence || 0) + "）" +
              (r.reason ? " —— " + r.reason : "");
    if (r.need_restart) { showRestart(true); msg += " 已自动修好，需要重启才生效。"; }
    say(msg, r.is_code_issue ? "warn" : "good");
    await load();
  }

  // execute：true = 批准后立刻执行；false = 只标记「已批准」，等你点「▶ 执行已批准的」。
  // 用户明确要求：单个批准立即执行，批量批准先攒着。
  // ★ 2026-11-16 用户要求「如果要人工复核就在前端一个审核的按钮」。
  //   熔断拦下的动作 = 待人工复核，点这里放行：后端会重置这些文件的熔断计数，
  //   否则放行了执行时还会被同一道闸拦住。
  async function doForce(ids) {
    if (busy || !data || !data.latest) return;
    const pid = data.latest.id;
    busy = true; say("复核通过，正在放行…");
    let r;
    try {
      r = await api("/api/selfiter/force",
        { id: pid, action_ids: ids || null, execute: false });
    } catch (e) {
      busy = false;
      say("放行失败：" + (e && e.message ? e.message : e), "bad");
      return;
    }
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "放行失败", "bad"); return; }
    const n = (r.forced || []).length;
    say("已放行 " + n + " 条（熔断计数已重置），开始执行…", "good");
    await submitToFeed(pid, "approved");
    await load();
  }

  async function doApprove(ids, note, execute) {
    if (busy || !data || !data.latest) return;
    // ★ 勾选里含「待人工复核」的动作 → 先放行（重置熔断计数），
    //   否则批了也会在执行时被同一道闸拦下，用户看到的还是「失败」。
    const need = (data.latest.actions || []).filter(function (a) {
      return a.status === "need_review" && (!ids || ids.indexOf(a.id) >= 0);
    }).map(function (a) { return a.id; });
    if (need.length) {
      busy = true; say("正在放行待复核的 " + need.length + " 条…");
      const rf = await api("/api/selfiter/force",
        { id: data.latest.id, action_ids: need, execute: false });
      busy = false;
      if (!rf || !rf.ok) { say((rf && rf.error) || "放行失败", "bad"); return; }
    }
    busy = true; say("批准中…");
    const r = await api("/api/selfiter/approve",
      { id: data.latest.id, action_ids: ids, note: note || "" });
    busy = false; noteFor = null;
    if (!r || !r.ok) { say((r && r.error) || "批准失败", "bad"); return; }
    // 刚放行的那些已经是 approved，approve 不会再计一次，这里补上
    const n = (r.approved || 0) + need.length;
    if (execute === false) {
      say("已批准 " + n + " 条，先攒着。点「▶ 执行已批准的」才开始改代码。", "good");
      await load();
      return;
    }
    // 用户要求：手动批准时，没任务在跑就直接在聊天界面执行；有任务就排队等它结束。
    // ★ 2026-11-23：待批准属于二级迭代 —— 改完代码自动重启验证（source=approved）。
    await submitToFeed(data.latest.id, "approved");
    await load();
  }

  // 把计划提交到迭代队列 —— 没任务在跑立刻开跑，有任务在跑就排队（会自动接续）。
  async function submitToFeed(pid, source) {
    if (!pid) return null;
    let r;
    try {
      r = await api("/api/selfiter/enqueue", { id: pid, source: source || "manual" });
    } catch (e) {
      say("提交执行失败：" + (e && e.message ? e.message : e), "bad");
      return null;
    }
    if (!r || !r.ok) {
      say((r && r.error) || "提交执行失败", "bad");
      return null;
    }
    feedStart();
    if (r.state === "waiting") {
      say("已有迭代在跑，这个计划排在第 " + (r.ahead || 1) + " 位，前面的结束后会自动接着执行。", "warn");
    } else {
      say("开始迭代：在聊天界面里跑，显示详细操作和代码卡片；随时可以点「终止」。", "good");
    }
    return r;
  }

  async function doReject(ids, note) {
    if (busy || !data || !data.latest) return;
    busy = true; say("处理中…");
    const r = await api("/api/selfiter/reject",
      { id: data.latest.id, action_ids: ids, note: note || "" });
    busy = false; noteFor = null;
    if (!r || !r.ok) { say((r && r.error) || "操作失败", "bad"); return; }
    say("已拒绝 " + (r.rejected || 0) + " 条。", "good");
    await load();
  }

  async function doExecute() {
    if (busy || !data || !data.latest) return;
    // 2026-11-15 用户要求：执行要在聊天界面里跑（有「正在迭代中」和代码卡片），
    // 所以不再走同步的 /execute，改成提交到迭代队列。
    // ★ 2026-11-23：执行已批准的 = 二级迭代，改完自动重启验证（source=approved）。
    await submitToFeed(data.latest.id, "approved");
    await load();
  }

  async function doRollback() {
    if (busy || !data || !data.latest) return;
    if (!confirm("把这次已经执行过的改动全部回滚到改动前？")) return;
    busy = true; say("回滚中…");
    const r = await api("/api/selfiter/rollback", { id: data.latest.id });
    busy = false;
    if (!r || !r.ok) { say((r && r.error) || "没有可回滚的改动", "bad"); return; }
    say("已回滚 " + (r.rolled_back || 0) + " 条。", "good");
    await load();
  }

  // ================= 聊天界面里的迭代执行卡片 =================
  // 用户 2026-11-15 要求：迭代要像平时对话一样在聊天界面里跑 ——
  //   · 显示「正在迭代中」+ 详细操作 + 代码卡片；
  //   · 不阻塞聊天，随时可点「终止」；
  //   · 跑完收起成一条摘要（改了哪些文件 + 成败），点开看详情；
  //   · 已有任务在跑时，新任务显示「正在等待执行」并自动接续。
  // 实现：轮询 /api/selfiter/task?since=N 拿事件增量，按 tid 分组成卡片。
  let feedSeq = 0;
  let feedTimer = null;
  let feedRunningTid = null;

  function ifEsc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function feedRoot() { return document.getElementById("messages"); }

  function feedEnsure(tid) {
    const root = feedRoot();
    if (!root || !tid) return null;
    let el = root.querySelector('.iter-feed[data-tid="' + tid + '"]');
    if (el) return el;
    el = document.createElement("div");
    el.className = "msg bot iter-feed";
    el.setAttribute("data-tid", tid);
    el.setAttribute("data-state", "running");
    el.innerHTML =
      '<div class="bubble">' +
        '<div class="if-head">' +
          '<span class="if-dot"></span>' +
          '<span class="if-title">正在迭代中…</span>' +
          '<span class="if-elapsed"></span>' +
          '<span class="if-queue"></span>' +
          '<span class="if-btns">' +
            '<button type="button" class="btn sm ghost if-stop">⏹ 终止</button>' +
            '<button type="button" class="btn sm ghost if-fold">▴ 收起</button>' +
          '</span>' +
        '</div>' +
        '<div class="if-body">' +
          // 用户要求「流式输出思考过程」：模型每步在想什么，边跑边显示。
          // 默认收起 —— 思考过程很长，展开会把步骤和结果挤出屏幕。
          '<div class="if-think" data-fold="1">' +
            '<div class="if-think-title">🧠 思考过程（0 字）</div>' +
            '<div class="if-think-body" hidden></div>' +
          '</div>' +
          '<div class="if-queue-list" hidden></div>' +
          '<div class="if-steps"></div>' +
          '<div class="if-cards"></div>' +
        '</div>' +
        // ★ 2026-11-20：暂停条原来在 .if-body 里面，卡片一收起就跟着被藏掉，
        //   用户根本看不到「继续跑」。移到 bubble 下、body 外面 —— 收起也可见。
        '<div class="if-paused" hidden>' +
          // ★ 2026-11-20 用户报「显示的是上限个功能」：文案原来写死成「上限」，
          //   真实数字由 feedSync 填进 .if-paused-txt。
          '<span class="if-paused-txt"></span>' +
          '<button type="button" class="btn sm if-continue">▶ 继续跑</button>' +
        '</div>' +
      '</div>';
    root.appendChild(el);
    root.scrollTop = root.scrollHeight;
    return el;
  }

  function feedStep(el, text) {
    const box = el.querySelector(".if-steps");
    if (!box || !text) return;
    const d = document.createElement("div");
    d.className = "if-step";
    d.textContent = "· " + text;
    box.appendChild(d);
    while (box.children.length > 60) box.removeChild(box.firstChild);
  }

  // 思考过程的增量渲染。
  // ★ 2026-11-19 用户反馈：「最大字数卡在 4008 字就不变了」——
  //   根因就是这里原来只保留最近 4000 字（加 8 个字的前缀正好 4008）。
  //   用户明确选择「完全不截断，几万字也全留」，所以这里不再截断，
  //   只在用户展开时自动滚到底（收起状态下滚动没有意义）。
  // ★ 2026-11-19 用户要求「一字一字的实时输出，目前一卡一卡的」：
  //   后端是按 160 字左右的块推过来的，直接 textContent += 就会「一块一块蹦」。
  //   这里改成打字机：新文本先进待播队列，每帧只吐 1 个字
  //   （积压多时自动提速，免得几万字播半天）。
  function feedThink(el, text) {
    const box = el.querySelector(".if-think");
    if (!box || !text) return;
    const body = box.querySelector(".if-think-body");
    if (!body) return;
    box.__pend = (box.__pend || "") + text;
    if (box.__typing) return;
    box.__typing = true;
    const tick = function () {
      const b = box.querySelector(".if-think-body");
      const ttl = box.querySelector(".if-think-title");
      if (!b) { box.__typing = false; return; }
      const pend = box.__pend || "";
      if (!pend) { box.__typing = false; return; }
      // 积压越多吐得越快：保证「实时」不落后，又保留逐字观感
      const n = pend.length > 1200 ? 8 : (pend.length > 400 ? 4 : (pend.length > 120 ? 2 : 1));
      b.textContent += pend.slice(0, n);
      box.__pend = pend.slice(n);
      if (ttl) ttl.textContent = "🧠 思考过程（" + b.textContent.length + " 字）";
      if (!b.hidden) b.scrollTop = b.scrollHeight;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  function feedStatus(el, text, state) {
    const t = el.querySelector(".if-title");
    if (t && text) t.textContent = text;
    if (!state) return;
    // 排队中被提上来时（waiting → running）必须把外观也改回 running，
    // 否则这一条跑完了还挂着「正在等待执行」的样式，看起来像卡住了。
    el.setAttribute("data-state", state);
    // ★ 2026-11-23 用户报「终止按钮一会有一会没有」：
    //   原来只要 state !== "running" 就把 ⏹ 藏起来 —— 于是「等待重试（另一个执行
    //   正在进行）」「排队等待」这些**任务还在、根本没结束**的状态下按钮就消失了，
    //   用户想停却找不到按钮。改成：只有**终态**（done/cancelled/error）才藏，
    //   running / waiting / paused / retry 一律保留，随时能停。
    const stop = el.querySelector(".if-stop");
    if (stop) {
      stop.hidden = (state === "done" || state === "cancelled" || state === "error");
    }
  }

  function feedCard(el, ev) {
    const box = el.querySelector(".if-cards");
    if (!box) return;
    const files = ev.files || [];
    let add = 0, del = 0;
    const names = [];
    files.forEach(function (f) {
      if (names.indexOf(f.rel) < 0) names.push(f.rel);
      (f.hunks || []).forEach(function (h) {
        const a = (h.replace || "").split("\n").length;
        if (!h.find) { add += a; }
        else { add += a; del += (h.find || "").split("\n").length; }
      });
    });
    const card = document.createElement("div");
    card.className = "if-card " + (ev.ok ? "ok" : "bad");
    const stat = (add || del)
      ? '<span class="if-diff"><b>+' + add + '</b> <i>−' + del + '</i></span>' : "";
    card.innerHTML =
      '<div class="if-card-head">' +
        '<span class="if-card-ttl">' + ifEsc(ev.action_id || "") + " · " + ifEsc(ev.title || "") + "</span>" +
        stat +
        '<span class="if-card-files">' + ifEsc(names.join("、") || "（无目标文件）") + "</span>" +
        (ev.agent_steps ? '<span class="if-flag">🤖 直接操作 ' + ev.agent_steps + ' 步' +
          (ev.agent_secs ? " / " + ev.agent_secs + "s" : "") +
          (ev.agent_tries > 1 ? " · 第 " + ev.agent_tries + " 次尝试" : "") +
          (ev.agent_repairs ? " · 就地修复 " + ev.agent_repairs + " 轮" : "") + '</span>' : "") +
        (ev.rolled_back ? '<span class="if-flag">已自动回滚</span>' : "") +
        (ev.ok ? '<span class="if-ok">✓ 完成</span>' : '<span class="if-bad">✕ 失败</span>') +
        '<span class="if-card-toggle">▸</span>' +
      '</div>' +
      (ev.error ? '<div class="if-err">' + ifEsc(ev.error) + "</div>" : "") +
      '<div class="if-card-body" hidden></div>';
    const body = card.querySelector(".if-card-body");
    files.forEach(function (f) {
      (f.hunks || []).forEach(function (h) {
        const d = document.createElement("div");
        d.className = "if-hunk";
        const minus = h.find ? h.find.split("\n").map(function (l) { return "- " + l; }).join("\n") : "";
        const plus = h.replace ? h.replace.split("\n").map(function (l) { return "+ " + l; }).join("\n") : "";
        d.innerHTML = '<div class="if-file-name">' + ifEsc(f.rel) + "</div>" +
          '<pre class="if-code">' + ifEsc([minus, plus].filter(Boolean).join("\n")) + "</pre>";
        body.appendChild(d);
      });
    });
    if (!body.children.length) {
      body.innerHTML = '<div class="if-hunk"><div class="if-file-name">（这次没有产出改动内容）</div></div>';
    }
    card.querySelector(".if-card-head").onclick = function () {
      body.hidden = !body.hidden;
      const tg = card.querySelector(".if-card-toggle");
      if (tg) tg.textContent = body.hidden ? "▸" : "▾";
    };
    // 记下这个任务改过哪些文件 —— 跑完收起成摘要时要写进标题
    el.__files = el.__files || [];
    names.forEach(function (n) { if (el.__files.indexOf(n) < 0) el.__files.push(n); });
    box.appendChild(card);
  }

  // 等待队列明细：每个任务一行，写明要做什么功能，右侧可单独取消。
  function feedQueue(el, list) {
    const box = el.querySelector(".if-queue-list");
    if (!box) return;
    list = list || [];
    if (!list.length) {
      box.hidden = true; box.innerHTML = ""; box.__sig = ""; el.__qOpen = false;
      return;
    }
    // ★ 2026-11-20 修（用户报「排列方式也很奇怪」）：
    //   原来这里每轮轮询（300ms 一次）都无条件 hidden=false 重建一遍 ——
    //   ① 明细被强行顶出来，夹在思考过程和步骤中间，把卡片撑得很乱；
    //   ② 每 300ms 重建一次 DOM，列表一闪一闪。
    //   现在：内容没变就不重建；默认收起，点「后面还有 N 个等待」才展开。
    const sig = list.map(function (t) {
      // ★ 2026-11-20：计划丢失状态也要进签名，否则状态变了界面不刷新
      return (t.tid || "") + "|" + (t.title || t.plan_id || "") +
        (t.plan_missing ? "|miss" : "");
    }).join("\n");
    if (box.__sig === sig) { box.hidden = !el.__qOpen; return; }
    box.__sig = sig;
    box.innerHTML = list.map(function (t, i) {
      // ★ 2026-11-20 用户：「防止任务内容因中断 / 重启后丢失」——
      //   队列项现在带一份内容快照（brief）。悬停就能看到「原本要做什么」，
      //   计划文件真的丢了时明确标出来，而不是只剩一个看不懂的标题。
      const _acts = (t.brief && t.brief.actions) || [];
      const _tip = _acts.length ? _acts.join(" / ")
        : ((t.brief && t.brief.summary) || "");
      const _miss = t.plan_missing
        ? ' <span class="if-q-miss" title="计划文件已找不到，任务内容已保留在快照里">⚠️ 计划已丢失</span>'
        : "";
      return '<div class="if-q-item">' +
        '<span class="if-q-no">' + (i + 1) + "</span>" +
        '<span class="if-q-ttl" title="' + ifEsc(_tip) + '">' +
          ifEsc(t.title || t.plan_id || "（未命名任务）") + "</span>" + _miss +
        '<button type="button" class="if-q-x" data-tid="' + ifEsc(t.tid || "") +
          '" title="从队列里取消这个任务">×</button>' +
      "</div>";
    }).join("");
    // 默认收起：只有用户点过「后面还有 N 个等待」才展开
    box.hidden = !el.__qOpen;
  }

  // 每个功能验证通过后的 markdown 报告（用户要求「以 markdown 形式给出具体报告」）。
  function feedReport(el, ev) {
    const box = el.querySelector(".if-cards");
    if (!box) return;
    const d = document.createElement("div");
    d.className = "if-report";
    const ok = String(ev.text || "").indexOf("✅") >= 0;
    d.innerHTML =
      '<div class="if-report-hd">' + (ok ? "✅" : "⚠️") + " 迭代报告 · " +
        ifEsc(ev.title || "") + "</div>" +
      '<div class="if-report-md">' +
        (typeof mdToHtml === "function" ? mdToHtml(ev.text || "") : ifEsc(ev.text || "")) +
      "</div>";
    box.appendChild(d);
    const root = feedRoot();
    if (root) root.scrollTop = root.scrollHeight;
  }

  function feedFold(el, fold) {
    const body = el.querySelector(".if-body");
    const btn = el.querySelector(".if-fold");
    if (!body) return;
    body.hidden = !!fold;
    if (btn) btn.textContent = fold ? "▾ 展开" : "▴ 收起";
  }

  // 改完代码后，在卡片里留一行「需要重启 + 立即重启」。
  // 原来只有抽屉里的按钮，抽屉没打开就完全看不到提示。
  function feedRestartHint(el, files) {
    // 挂在 bubble 上而不是 .if-body 里 —— 跑完会把详情收起，
    // 挂在里面的话「需要重启」这条提示会跟着被藏掉。
    const box = el.querySelector(".bubble") || el;
    if (box.querySelector(".if-restart-hint")) return;
    const d = document.createElement("div");
    d.className = "if-restart-hint";
    d.innerHTML =
      '<span class="if-rh-txt">⚠️ 改了 ' + (files.length || 0) +
      ' 个文件，需要重启才生效</span>' +
      '<button type="button" class="btn sm if-restart">立即重启</button>';
    box.appendChild(d);
    const root = feedRoot();
    if (root) root.scrollTop = root.scrollHeight;
  }

  let feedFirst = true;

  // 单条事件 → 渲染。SSE 和轮询共用这一份，保证两条路的行为完全一致。
  function feedApplyEvent(ev) {
    if (!ev) return;
    const el = feedEnsure(ev.tid);
    if (!el) return;
    if (ev.kind === "status") feedStatus(el, ev.text, ev.state);
    else if (ev.kind === "think") feedThink(el, ev.text);
    else if (ev.kind === "step") feedStep(el, ev.text);
    else if (ev.kind === "code") feedCard(el, ev);
    else if (ev.kind === "report") feedReport(el, ev);
    else if (ev.kind === "error") feedStep(el, "错误：" + ev.text);
    else if (ev.kind === "restart") {
      // 改完要提示重启（用户明确要求）。抽屉可能没开着，所以除了
      // 抽屉里的按钮，也在聊天区留一条提示。
      feedStep(el, ev.text || "改了代码，需要重启才生效");
      el.setAttribute("data-restart", "1");
      feedRestartHint(el, ev.files || []);
      try { showRestart(true); } catch (e) { /* 抽屉没打开就算了 */ }
    }
  }

  // ★ 2026-11-19 用户选「SSE 为主，断线自动退回轮询」。
  let feedES = null;
  function feedStartSSE() {
    if (feedES) return;
    if (typeof EventSource === "undefined") { feedStart(); return; }
    try {
      feedES = new EventSource("/api/selfiter/stream?since=" + feedSeq);
    } catch (e) { feedES = null; feedStart(); return; }
    feedES.onmessage = function (m) {
      let ev;
      try { ev = JSON.parse(m.data); } catch (e) { return; }
      if (!ev || !ev.kind) return;
      if (ev.seq && ev.seq > feedSeq) feedSeq = ev.seq;
      if (feedFirst) { feedFirst = false; }
      feedApplyEvent(ev);
    };
    // 断线（多半是后端在自动重启）→ 关掉 SSE，退回轮询；轮询本身会重连后端
    feedES.onerror = function () {
      try { feedES.close(); } catch (e) {}
      feedES = null;
      feedStart();
    };
  }

  async function feedPoll() {
    let r;
    try {
      r = await api("/api/selfiter/task?since=" + feedSeq);
    } catch (e) { return; }
    if (!r || !r.ok) return;
    const evs = r.events || [];
    feedSeq = r.seq || feedSeq;
    // 首次拉取（刷新页面后）：只重建**最近一个**任务的卡片，
    // 否则几天前的历史会被一次性铺满聊天区。
    let only = null;
    if (feedFirst) {
      feedFirst = false;
      if (evs.length) only = evs[evs.length - 1].tid;
    }
    evs.forEach(function (ev) {
      if (only && ev.tid !== only) return;
      feedApplyEvent(ev);
    });
    const run = r.running;
    if (run) {
      feedRunningTid = run.tid;
      const el = feedEnsure(run.tid);
      if (el) {
        // ★ 2026-11-23：只要后端确实有任务在跑，⏹ 就必须在 ——
        //   别受上一次 waiting / paused 留下的 hidden 影响。
        const st0 = el.querySelector(".if-stop");
        if (st0) st0.hidden = false;
        const e2 = el.querySelector(".if-elapsed");
        if (e2) e2.textContent = run.elapsed + "s";
        const q = el.querySelector(".if-queue");
        if (q) {
          // 用户要求「等待进行的任务也要写明功能以及可以取消」——
          // 点这一行展开明细，每个任务带 × 单独取消。
          q.textContent = r.queue_len
            ? "（后面还有 " + r.queue_len + " 个任务等待 · 点这里看明细）" : "";
          q.style.cursor = r.queue_len ? "pointer" : "";
        }
        feedQueue(el, r.queue || []);
        const pz = el.querySelector(".if-paused");
        if (pz) pz.hidden = true;
        // ★ 2026-11-20 用户报「进行时也显示暂停条，没有变化」：
        //   暂停条挂在被暂停的那张旧卡上；点了「继续跑」后新任务开的是新卡片，
        //   旧卡片上的暂停条没人清，于是一边在跑一边还挂着「已暂停」。
        //   这里把除当前卡以外的暂停条全部收起来，并把旧卡状态改回 done。
        const feedRoot0 = feedRoot();
        if (feedRoot0) {
          Array.prototype.forEach.call(
            feedRoot0.querySelectorAll(".iter-feed"), function (c) {
              if (c === el) return;
              const p = c.querySelector(".if-paused");
              if (p && !p.hidden) p.hidden = true;
              if (c.getAttribute("data-state") === "paused") {
                c.setAttribute("data-state", "done");
              }
            });
        }
        // 点过「继续跑」/被恢复后，把上一轮的「暂停」外观收回来
        if (el.__folded) { el.__folded = false; feedFold(el, false); }
        if (el.getAttribute("data-state") === "paused") el.setAttribute("data-state", "running");
      }
    }
    // ★ 2026-11-20 用户报「好像卡住不动了」：
    //   达到连续上限时后端返回 state=paused 且 running=null。原来这段只在
    //   `if (run)` 里更新暂停条、只在 state==="idle" 时收尾卡片 —— 于是 paused
    //   状态下卡片永远停在「正在迭代中 37s」，看着就是卡死。
    if (!run && r.state === "paused") {
      const root = feedRoot();
      const cards = root ? root.querySelectorAll(".iter-feed") : [];
      const last = cards.length ? cards[cards.length - 1] : null;
      if (last) {
        last.setAttribute("data-state", "paused");
        // ★ 2026-11-23：暂停态也保留 ⏹ ——「暂停」只是停在这里还能继续，
        //   用户想彻底放弃时不该先把暂停条点掉才能终止。
        const stop = last.querySelector(".if-stop");
        if (stop) stop.hidden = false;
        const t = last.querySelector(".if-title");
        if (t) t.textContent = "⏸ 已暂停：本轮连续完成 " + (r.budget || 0) + " 个功能";
        const q = last.querySelector(".if-queue");
        if (q) q.textContent = "";
        feedQueue(last, []);
        const pz = last.querySelector(".if-paused");
        if (pz) pz.hidden = false;
        if (!last.__folded) { last.__folded = true; feedFold(last, true); }
      }
    }
    if (r.state === "idle" && !run) {
      // 全部跑完：把还在「running」外观的卡片收成摘要
      const root = feedRoot();
      if (root) {
        Array.prototype.forEach.call(
          root.querySelectorAll('.iter-feed[data-state="running"], ' +
                               '.iter-feed[data-state="waiting"], ' +
                               '.iter-feed[data-state="done"], ' +
                               '.iter-feed[data-state="cancelled"], ' +
                               '.iter-feed[data-state="error"]'),
          function (el) {
            if (el.__folded) return;
            el.__folded = true;
            const st = el.getAttribute("data-state");
            if (st === "running") el.setAttribute("data-state", "done");
            // 收起成摘要：标题里补上「改了哪些文件」，一眼能看出动了什么
            const t = el.querySelector(".if-title");
            const files = el.__files || [];
            if (t && files.length && t.textContent.indexOf("改了") < 0) {
              t.textContent += " · 改了 " + files.slice(0, 3).join("、") +
                (files.length > 3 ? " 等 " + files.length + " 个文件" : "");
            }
            feedFold(el, true);
            const stop = el.querySelector(".if-stop");
            if (stop) stop.hidden = true;
          });
      }
      feedRunningTid = null;
      feedStop();
      if (data && data.latest) load();
    }
  }

  // ★ 2026-11-19：用户要求「一字一字实时输出，现在一卡一卡」。
  //   1.2 秒一轮的话，思考内容要等一秒才蹦一块。改成 300ms 一轮；
  //   并且用「跑完再排下一轮」而不是 setInterval —— 网络慢时不会堆积请求。
  const FEED_POLL_MS = 300;        // SSE 不可用时的轮询间隔
  const FEED_POLL_SLOW = 1500;     // SSE 正常时只管状态刷新，慢一点省资源
  function feedStart() {
    if (feedTimer) return;
    feedTimer = 1;  // 占位：表示已在跑
    const loop = async function () {
      if (!feedTimer) return;
      try { await feedPoll(); } catch (e) { /* 单轮失败不影响下一轮 */ }
      if (feedTimer) feedTimer = setTimeout(loop, feedES ? FEED_POLL_SLOW : FEED_POLL_MS);
    };
    // ⚠️ 必须先同步拉一次（把 feedSeq 推到最新）再开 SSE ——
    //   否则 SSE 会以 since=0 连上去，后端把两千条历史事件整批重放，
    //   聊天区瞬间冒出一堆旧卡片。
    (async function () {
      try { await feedPoll(); } catch (e) { /* 第一次失败就按轮询走 */ }
      if (!feedTimer) return;
      feedStartSSE();
      loop();
    })();
  }

  // 低频探测：用户可能根本没打开抽屉（比如定时任务触发了反思），
  // 只要后端有任务在跑/在排队，就把聊天区的卡片轮询打开。
  // ⚠️ 探测**不推进** feedSeq —— 否则事件会被"消费掉"，真正轮询时就拿不到了。
  function feedProbe() {
    if (feedTimer || document.hidden) return;
    api("/api/selfiter/task?since=" + feedSeq).then(function (r) {
      if (r && r.ok && (r.running || r.queue_len)) feedStart();
    }).catch(function () {});
  }
  setInterval(feedProbe, 15000);
  setTimeout(feedProbe, 4000);

  function feedStop() {
    if (feedTimer) {
      clearTimeout(feedTimer);
      clearInterval(feedTimer);   // 兼容旧路径（万一还有地方是 setInterval）
      feedTimer = null;
    }
    if (feedES) {
      try { feedES.close(); } catch (e) { /* 已断开 */ }
      feedES = null;
    }
  }

  function onFeedClick(e) {
    const t = e.target;
    const el = t.closest ? t.closest(".iter-feed") : null;
    if (!el) return;
    if (t.classList.contains("if-stop")) {
      e.preventDefault();
      const tid = el.getAttribute("data-tid");
      api("/api/selfiter/cancel", { tid: tid }).then(function (r) {
        if (r && r.ok) {
          // 队列里的任务能直接摘掉，正在跑的只能等当前动作收尾 —— 提示要说准。
          if (r.state === "cancelled") say("已终止：这个任务已从等待队列移除，不会再跑", "warn");
          else say("已请求终止：当前这条动作做完就停（不会留改了一半的文件）", "warn");
        } else say((r && r.error) || "终止失败", "bad");
      });
      return;
    }
    if (t.classList.contains("if-think-title")) {
      e.preventDefault();
      const box = t.parentNode;
      const body = box ? box.querySelector(".if-think-body") : null;
      if (!body) return;
      body.hidden = !body.hidden;
      if (body.hidden) {
        box.setAttribute("data-fold", "1");
      } else {
        box.removeAttribute("data-fold");
        body.scrollTop = body.scrollHeight;
      }
      return;
    }
    if (t.classList.contains("if-fold")) {
      e.preventDefault();
      feedFold(el, !el.querySelector(".if-body").hidden);
      return;
    }
    if (t.classList.contains("if-restart")) {
      e.preventDefault();
      doRestart();
      return;
    }
    // 从等待队列里取消某一个任务
    if (t.classList.contains("if-q-x")) {
      e.preventDefault();
      e.stopPropagation();
      const tid = t.getAttribute("data-tid") || "";
      api("/api/selfiter/queue_drop", { tid: tid }).then(function (r) {
        if (r && r.ok) say("已从等待队列里取消", "ok");
        else say((r && r.error) || "取消失败", "warn");
      });
      return;
    }
    // 点「后面还有 N 个任务等待」→ 展开/收起明细
    if (t.classList.contains("if-queue")) {
      e.preventDefault();
      const ql = el.querySelector(".if-queue-list");
      if (ql && ql.innerHTML) ql.hidden = !ql.hidden;
      return;
    }
    // 达到连续上限后点「继续跑」
    if (t.classList.contains("if-continue")) {
      e.preventDefault();
      api("/api/selfiter/continue", {}).then(function (r) {
        if (r && r.ok) say("继续跑队列里剩下的 " + (r.queue_len || 0) + " 个任务", "ok");
        else say((r && r.error) || "继续失败", "warn");
      });
      return;
    }
  }
  document.addEventListener("click", onFeedClick);

  // 收集当前勾选的动作 id（批量批准 / 拒绝共用同一批勾选）。
  function pickedIds() {
    const box = layer();
    if (!box) return [];
    const arr = Array.prototype.slice.call(box.querySelectorAll(".iter-ck"));
    const out = [];
    arr.forEach(function (x) {
      if (!x.checked) return;
      const c = x.closest ? x.closest(".iter-act") : null;
      const id = c ? c.getAttribute("data-id") : "";
      if (id) out.push(id);
    });
    return out;
  }

  // 勾选状态变化后同步批量按钮的可用性 / 计数（没有勾选时批量按钮置灰）。
  function syncPickBar() {
    const box = layer();
    if (!box) return;
    const n = pickedIds().length;
    const all = box.querySelectorAll(".iter-ck").length;
    box.querySelectorAll(".iter-sel-ok, .iter-sel-no").forEach(function (b) {
      b.disabled = n === 0;
      b.classList.toggle("has-pick", n > 0);
    });
    const cnt = box.querySelector(".iter-pick-count");
    if (cnt) cnt.textContent = n ? ("已选 " + n + " / " + all) : "未勾选";
    const master = box.querySelector(".iter-ck-all");
    if (master) {
      master.checked = all > 0 && n === all;
      master.indeterminate = n > 0 && n < all;
    }
  }

  // 全选 / 全不选（表头那个总勾选框）。
  function togglePickAll(on) {
    const box = layer();
    if (!box) return;
    box.querySelectorAll(".iter-ck").forEach(function (x) { x.checked = !!on; });
    syncPickBar();
  }

  function onBodyClick(e) {
    const t = e.target;
    const card = t.closest ? t.closest(".iter-act") : null;

    if (!card) {
      // 批量操作：批量一律「先攒着」，不立刻执行（用户明确要求）。
      if (t.classList.contains("iter-all-ok")) { noteFor = null; doApprove(null, "", false); return; }
      if (t.classList.contains("iter-all-no")) { noteFor = null; doReject(null, ""); return; }
      if (t.classList.contains("iter-ck-all")) {
        togglePickAll(t.checked);
        return;
      }
      if (t.classList.contains("iter-sel-ok") || t.classList.contains("iter-sel-no")) {
        const ids = pickedIds();
        if (!ids.length) { say("先在动作前面勾几条，再点这个。", "warn"); return; }
        noteFor = null;
        if (t.classList.contains("iter-sel-ok")) doApprove(ids, "", false);
        else doReject(ids, "");
        // 批量操作后清空勾选，避免误触下一批
        togglePickAll(false);
        return;
      }
      // 🩺 RSI 一键体检（账本值 vs 实时重算值并列）—— 只在点的时候拉，不轮询
      if (t.classList.contains("iter-health-btn")) { showRsiHealthCard(); return; }
      // ---- 计划缓存：搜 / 新建 / 改 / 删（用户 2026-11-16 要求可增删改查）
      if (t.classList.contains("iter-pc-search")) {
        const qb = layer() && layer().querySelector(".iter-pc-q");
        planCache.q = qb ? qb.value.trim() : "";
        loadPlanCache();
        return;
      }
      if (t.classList.contains("iter-pc-add")) {
        const sm = window.prompt("新建一条计划缓存（一句话摘要）：");
        if (!sm || !sm.trim()) return;
        api("/api/selfiter/plans", { summary: sm.trim() }).then(function (r) {
          if (!r || !r.ok) { say((r && r.error) || "新建失败", "bad"); return; }
          say("已新建：" + sm.trim(), "good");
          loadPlanCache();
        });
        return;
      }
      const pcRow = t.closest ? t.closest(".iter-pc-row") : null;
      if (pcRow && t.classList.contains("iter-pc-ed")) {
        const pid = pcRow.getAttribute("data-pid") || "";
        const cur = pcRow.querySelector(".iter-pc-sm");
        const sm2 = window.prompt("改摘要（只改文字，不动动作）：",
                                  cur ? cur.textContent : "");
        if (sm2 === null || !sm2.trim()) return;
        api("/api/selfiter/plans/" + encodeURIComponent(pid),
            { summary: sm2.trim() }, "PATCH").then(function (r) {
          if (!r || !r.ok) { say((r && r.error) || "改失败", "bad"); return; }
          say("已改：" + sm2.trim(), "good");
          loadPlanCache();
        });
        return;
      }
      if (pcRow && t.classList.contains("iter-pc-del")) {
        const pid2 = pcRow.getAttribute("data-pid") || "";
        if (!window.confirm("删除这条计划缓存？\n" + pid2 +
                            "\n（连同它的动作记录，删了不可恢复）")) return;
        api("/api/selfiter/plans/" + encodeURIComponent(pid2), {}, "DELETE")
          .then(function (r) {
            if (!r || !r.ok) { say((r && r.error) || "删除失败", "bad"); return; }
            say("已删除：" + pid2, "good");
            loadPlanCache();
          });
        return;
      }
      if (t.classList.contains("iter-exec")) { doExecute(); return; }
      if (t.classList.contains("iter-rb")) { doRollback(); return; }
      if (t.classList.contains("iter-paper-eval")) {
        const box = layer();
        const qi = box ? box.querySelector(".iter-paper-q") : null;
        runPaperEval(qi ? (qi.value || "").trim() : "");
        return;
      }
      // 按条件检索论文库（作者 / 年份 / 来源 / 主题）
      if (t.classList.contains("iter-paper-search")) {
        const box = layer();
        const qi = box ? box.querySelector(".iter-paper-q") : null;
        runPaperSearch(qi ? (qi.value || "").trim() : "");
        return;
      }
      // 实时抓取外部源（知网/百度学术/GitHub/arXiv）
      if (t.classList.contains("iter-paper-live")) {
        const box = layer();
        const qi = box ? box.querySelector(".iter-paper-q") : null;
        runPaperLive(qi ? (qi.value || "").trim() : "");
        return;
      }
      // 平台跳转：读「论文雷达」的检索框，有词就带词，没词开首页
      // ★ 2026-11-19 晚 站点条压成一排后只有一个类 iter-site，两种行为合一
      if (t.classList.contains("iter-site")) {
        const site = t.getAttribute("data-site") || "";
        const box = layer();
        const qi = box ? box.querySelector(".iter-paper-q") : null;
        const q = qi ? (qi.value || "").trim() : "";
        const url = paperJumpUrl(site, q);
        if (url) window.open(url, "_blank", "noopener");
        return;
      }
      if (t.classList.contains("iter-paper-jump")) {
        const site = t.getAttribute("data-site") || "";
        const box = layer();
        const qi = box ? box.querySelector(".iter-paper-q") : null;
        const q = qi ? (qi.value || "").trim() : "";
        const url = paperJumpUrl(site, q);
        if (url) window.open(url, "_blank", "noopener");
        return;
      }
      // ★ 2026-11-16：点「💡 换一批点子」→ 强制跳过 24h 缓存重想一批。
      //   原来只能去删 data/self_iterate/creative.json，用户不可能知道这路径。
      if (t.classList.contains("iter-creative")) {
        refreshCreative(t);
        return;
      }
      return;
    }
    const id = card.getAttribute("data-id");
    if (t.classList.contains("iter-ck")) { syncPickBar(); return; }   // 点勾选框只改选中状态，别弹备注框
    if (t.classList.contains("iter-ok") || t.classList.contains("iter-no")) {
      noteFor = { id: id, kind: t.classList.contains("iter-ok") ? "approve" : "reject" };
      render();
      return;
    }
    // ★ 2026-11-16：熔断动作的人工放行（单条）
    if (t.classList.contains("iter-force")) { doForce([id]); return; }
    if (t.classList.contains("iter-confirm")) {
      const ta = card.querySelector(".iter-note");
      const note = ta ? ta.value : "";
      // 单条批准 → 立即执行（execute=true）；单条拒绝 → 只标记。
      if (noteFor && noteFor.kind === "approve") doApprove([id], note, true);
      else doReject([id], note);
      return;
    }
    if (t.classList.contains("iter-cancel")) { noteFor = null; render(); }
  }

  btn.addEventListener("click", function (e) {
    e.preventDefault();
    if (el) hide(); else show();
  });

  refreshDot();
  setInterval(refreshDot, 60000);
  // 每 20 秒静默补记一次最近对话 —— 用户可能一直不打开抽屉，
  // 但「每日自我反思」和点按钮反思都需要「最近发生了什么」当素材。
  setInterval(function () { if (!document.hidden) pushSignals(); }, 20000);
})();
