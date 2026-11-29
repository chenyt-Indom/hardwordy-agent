/* =====================================================================
   MCP 插件面板 v2 —— 2026-11-29 重做
     · 三个标签页：已安装 / 推荐 / 市场
     · 卡片式列表，深色主题，颜色全走 CSS 变量（切浅色不会瞎）
     · 接入 / 更新 都有**真实进度条**（后端 job 轮询，不是假动画）
     · 插件工具清单动态拉取，能填参数直接「试调」
     · 对话里的推荐卡片也由这个文件渲染（window.__mcpRecCard）
   ⚠️ 仍然是独立文件：只复用 .confirm-layer / .confirm-box 外壳，
      页面骨架（顶栏/输入区/消息区）一个像素都没动。
   ===================================================================== */
(function () {
  const btn = document.getElementById("mcpBtn");
  if (!btn) return;

  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  async function get(url) {
    try {
      const r = await fetch(url);
      return await r.json();
    } catch (e) { return { ok: false, error: String(e) }; }
  }

  async function post(url, body) {
    try {
      const r = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {})
      });
      return await r.json();
    } catch (e) { return { ok: false, error: String(e) }; }
  }

  // ---------------------------------------------------------------- 状态
  let el = null;
  let tab = "installed";        // installed | recommend | market
  let servers = [];             // 已装
  let updates = {};             // id -> {state, current, latest}
  let cat = { items: [], github: [] };
  let q = "";                   // 市场搜索词
  let catLoading = false;       // 市场搜索进行中（要有可见反馈）
  let recQ = "";                // 推荐页搜索词
  let recs = [];                // 推荐结果
  let recLoading = false;
  let recMode = "";             // "" | personal（结合记忆和上下文）| search（按输入词）
  let recSrc = [];              // 个性化推荐用到的依据：你的需求 / 长期记忆 / 本对话记忆 / 最近对话
  let recLoaded = false;        // 个性化推荐是否已拉过一次（避免每次切 tab 都重算）
  let editing = null;           // 手动添加/编辑
  let view = "tabs";            // tabs | edit | import | install
  let installTarget = null;     // 正在安装的清单条目
  let installParams = {};
  let job = null;               // {id, percent, stage, done, ok, error, kind}
  let jobTimer = null;
  let busy = false;
  let msg = "", msgKind = "";
  let openTools = {};           // sid -> bool
  let toolsCache = {};          // sid -> [tool]
  let tryForm = null;           // {sid, tool, schema}
  let tryResult = "";
  let refreshing = false;       // 已接入页正在刷新
  let hist = [];                // 删除历史（最多 20 条，新的在前）
  let histMax = 20;             // 后端给的上限
  let histLoading = false;

  // ---------------------------------------------------------------- 样式
  function style() {
    if (document.getElementById("mcpStyle")) return;
    const s = document.createElement("style");
    s.id = "mcpStyle";
    s.textContent = `
.mcp-box{width:min(820px,95vw);padding:0;overflow:hidden;display:flex;flex-direction:column;max-height:88vh}
.mcp-head{display:flex;align-items:center;justify-content:space-between;gap:10px;
  padding:14px 18px 10px;border-bottom:1px solid var(--border);flex-shrink:0}
.mcp-title{font-size:15px;font-weight:600;color:var(--text);display:flex;align-items:center;gap:7px}
.mcp-title i{font-style:normal;font-size:15px}
.mcp-head-acts{display:flex;gap:6px;flex-wrap:wrap}
.mcp-tabs{display:flex;gap:2px;padding:0 12px;border-bottom:1px solid var(--border);flex-shrink:0}
.mcp-tab{background:none;border:none;border-bottom:2px solid transparent;color:var(--muted);
  padding:9px 14px;font-size:13px;cursor:pointer;font-family:inherit;transition:color .15s}
.mcp-tab:hover{color:var(--text)}
.mcp-tab.on{color:var(--text);border-bottom-color:var(--accent);font-weight:600}
.mcp-tab .n{display:inline-block;min-width:16px;padding:0 5px;margin-left:5px;border-radius:8px;
  background:var(--panel2);color:var(--muted);font-size:11px;line-height:16px;text-align:center}
.mcp-tab.on .n{background:var(--accent);color:#fff}
.mcp-tab .n.hot{background:var(--green);color:#0b1a12}
.mcp-body{padding:14px 18px 18px;overflow:auto;flex:1;min-height:120px}
.mcp-status{padding:8px 18px;border-top:1px solid var(--border);font-size:12px;
  color:var(--muted);flex-shrink:0;min-height:33px;line-height:1.6}
.mcp-status.err{color:var(--danger)}
.mcp-status.ok{color:var(--green)}

/* 进度条 */
.mcp-prog-wrap{margin:10px 0 14px;padding:12px 14px;background:var(--panel2);
  border:1px solid var(--border);border-radius:12px}
.mcp-prog-top{display:flex;justify-content:space-between;gap:10px;font-size:12.5px;
  color:var(--text);margin-bottom:8px}
.mcp-prog-top b{font-weight:600}
.mcp-prog-top span{color:var(--muted);font-variant-numeric:tabular-nums}
.mcp-prog{height:6px;background:var(--bg);border-radius:4px;overflow:hidden}
.mcp-prog > i{display:block;height:100%;width:0;border-radius:4px;
  background:linear-gradient(90deg,var(--accent),var(--green));transition:width .35s ease}
.mcp-prog.done > i{background:var(--green)}
.mcp-prog.fail > i{background:var(--danger)}

/* 卡片 */
.mcp-card{background:var(--panel2);border:1px solid var(--border);border-radius:12px;
  padding:13px 15px;margin-bottom:10px;transition:border-color .15s}
.mcp-card:hover{border-color:var(--line-soft,#333a4a)}
.mcp-card-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.mcp-card-name{font-size:13.5px;font-weight:600;color:var(--text)}
.mcp-card-desc{font-size:12.5px;color:var(--muted);line-height:1.65;margin-top:6px}
.mcp-card-acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
.mcp-chip{font-size:11px;padding:2px 7px;border-radius:6px;background:var(--bg);
  color:var(--muted);border:1px solid var(--border);font-weight:400;white-space:nowrap}
.mcp-chip.on{background:rgba(52,199,123,.14);color:var(--green);border-color:rgba(52,199,123,.3)}
.mcp-chip.off{background:rgba(229,83,75,.13);color:var(--danger);border-color:rgba(229,83,75,.3)}
.mcp-chip.new{background:rgba(79,139,249,.15);color:var(--accent);border-color:rgba(79,139,249,.35)}
.mcp-chip.warn{background:rgba(240,180,41,.13);color:#f0b429;border-color:rgba(240,180,41,.3)}
.mcp-chip.val{background:rgba(52,199,123,.12);color:var(--green);border-color:rgba(52,199,123,.3)}
/* 推荐理由：和自迭代卡片同一套语义（价值 + 为什么） */
.mcp-why{font-size:12px;color:var(--text);background:var(--bg);border-left:2px solid var(--accent);
  border-radius:0 8px 8px 0;padding:7px 10px;margin-top:8px;line-height:1.7;opacity:.92}
.mcp-why b{color:var(--accent);font-weight:600;margin-right:6px}
/* 接入按钮下方的 GitHub 超链接 */
.mcp-gh{display:inline-block;margin-top:9px;font-size:12px;color:var(--accent);
  text-decoration:none;border-bottom:1px dashed rgba(79,139,249,.5);line-height:1.5;
  cursor:pointer;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* 已接入顶部工具条：只占一行，不动页面骨架 */
.mcp-toolbar{display:flex;align-items:center;gap:8px;justify-content:space-between;margin-bottom:10px}
.mcp-toolbar .mcp-sub{margin:0}
/* 接入历史：列表形式，一条一行 */
.mcp-hist{margin-top:16px;border-top:1px solid var(--border);padding-top:12px}
.mcp-hist-row{display:flex;align-items:center;gap:8px;padding:8px 0;
  border-bottom:1px dashed var(--border);font-size:12.5px;flex-wrap:wrap}
.mcp-hist-row:last-child{border-bottom:none}
.mcp-hist-name{font-weight:600;color:var(--text);flex-shrink:0}
.mcp-hist-time{color:var(--muted);font-size:11.5px;flex-shrink:0}
.mcp-hist-row .mcp-gh{margin-top:0;flex:1;min-width:120px}
.mcp-hist-row .mcp-btn{padding:3px 9px;font-size:11.5px;margin-left:auto}
.mcp-gh:hover{color:var(--green);border-bottom-color:var(--green)}

.mcp-btn{border:1px solid var(--border);background:var(--panel);color:var(--text);
  font-size:12px;padding:5px 11px;border-radius:8px;cursor:pointer;font-family:inherit;
  transition:background .15s,border-color .15s,color .15s;white-space:nowrap}
.mcp-btn:hover{background:var(--panel2);border-color:var(--accent);color:var(--accent)}
.mcp-btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.mcp-btn.primary:hover{filter:brightness(1.12);color:#fff}
.mcp-btn.danger:hover{border-color:var(--danger);color:var(--danger);background:rgba(229,83,75,.08)}
.mcp-btn:disabled{opacity:.45;cursor:not-allowed}

.mcp-empty{font-size:12.5px;color:var(--muted);padding:22px 6px;line-height:1.8;text-align:center}
/* 搜索/计算中：必须有可见反馈（用户 2026-11-29：「不能什么反应都没有」） */
.mcp-loading{display:flex;align-items:center;justify-content:center;gap:9px;
  font-size:12.5px;color:var(--muted);padding:20px 6px;line-height:1.7}
.mcp-loading i{width:13px;height:13px;flex-shrink:0;border-radius:50%;
  border:2px solid var(--border);border-top-color:var(--accent);
  animation:mcp-spin .8s linear infinite}
.mcp-loading b{color:var(--text);font-weight:600}
@keyframes mcp-spin{to{transform:rotate(360deg)}}

/* 表单 */
.mcp-form{display:flex;flex-direction:column;gap:7px}
.mcp-form label{font-size:12px;color:var(--muted);margin-top:4px}
.mcp-form input,.mcp-form select,.mcp-form textarea{
  width:100%;box-sizing:border-box;padding:8px 10px;border-radius:8px;
  border:1px solid var(--border);background:var(--field-bg,#2a3140);
  color:var(--text);font-size:13px;font-family:inherit;outline:none}
.mcp-form input:focus,.mcp-form textarea:focus{border-color:var(--accent)}
.mcp-form textarea{min-height:60px;resize:vertical;
  font-family:Consolas,Menlo,monospace;font-size:12.5px}
.mcp-form .hint{font-size:11.5px;color:var(--muted);line-height:1.5}
.mcp-foot{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}

/* 工具清单 */
.mcp-tools{margin-top:10px;border-top:1px dashed var(--border);padding-top:10px}
.mcp-tool{display:flex;align-items:flex-start;gap:8px;padding:6px 0;font-size:12.5px}
.mcp-tool-name{font-family:Consolas,Menlo,monospace;color:var(--text);flex-shrink:0}
.mcp-tool-desc{color:var(--muted);flex:1;line-height:1.55;min-width:0}
.mcp-tool .mcp-btn{padding:3px 8px;font-size:11.5px}
.mcp-pre{margin-top:8px;padding:10px;background:var(--bg);border:1px solid var(--border);
  border-radius:8px;font-family:Consolas,Menlo,monospace;font-size:12px;color:var(--text);
  max-height:240px;overflow:auto;white-space:pre-wrap;word-break:break-word}
.mcp-sub{font-size:11.5px;color:var(--muted);margin:2px 0 10px}
.mcp-search{display:flex;gap:6px;margin-bottom:14px}
.mcp-search input{flex:1;box-sizing:border-box;padding:8px 11px;border-radius:9px;
  border:1px solid var(--border);background:var(--field-bg,#2a3140);color:var(--text);
  font-size:13px;font-family:inherit;outline:none}
.mcp-search input:focus{border-color:var(--accent)}
.mcp-src{font-size:11px;color:var(--muted);margin:14px 0 8px;
  border-top:1px solid var(--border);padding-top:12px}

/* 对话里的推荐卡片 */
.mcp-rec{background:var(--panel2);border:1px solid var(--border);border-radius:12px;
  padding:12px 14px;margin:6px 0}
.mcp-rec-head{font-size:12.5px;color:var(--muted);margin-bottom:8px}
.mcp-rec-item{padding:9px 0;border-top:1px solid var(--border)}
.mcp-rec-item:first-of-type{border-top:none}
.mcp-rec-name{font-size:13px;font-weight:600;color:var(--text)}
.mcp-rec-desc{font-size:12px;color:var(--muted);line-height:1.6;margin:4px 0 8px}
`;
    document.head.appendChild(s);
  }

  // ---------------------------------------------------------------- 外壳
  function layer() {
    if (el) return el;
    style();
    el = document.createElement("div");
    el.className = "confirm-layer";
    el.innerHTML =
      '<div class="confirm-box mcp-box">' +
        '<div class="mcp-head">' +
          '<span class="mcp-title"><i>🔌</i>MCP 插件</span>' +
          '<span class="mcp-head-acts">' +
            '<button type="button" class="mcp-btn" data-act="add">＋ 手动添加</button>' +
            '<button type="button" class="mcp-btn" data-act="import">从链接导入</button>' +
            '<button type="button" class="mcp-btn" data-act="github">🐙 GitHub</button>' +
            '<button type="button" class="mcp-btn" data-act="close">关闭</button>' +
          '</span>' +
        '</div>' +
        '<div class="mcp-tabs"></div>' +
        '<div class="mcp-body"></div>' +
        '<div class="mcp-status"></div>' +
      '</div>';
    document.body.appendChild(el);
    el.addEventListener("click", (e) => { if (e.target === el) hide(); });
    el.querySelector(".mcp-box").addEventListener("click", onAct);
    el.querySelector(".mcp-box").addEventListener("submit", (e) => e.preventDefault());
    return el;
  }

  function hide() { if (el) el.style.display = "none"; }

  function show() {
    layer().style.display = "";
    render();
    refreshAll();
    if (tab === "recommend") loadPersonalRecs(false);
  }

  function say(t, kind) {
    msg = t || ""; msgKind = kind || "";
    paintStatus();
  }

  function paintStatus() {
    if (!el) return;
    const n = el.querySelector(".mcp-status");
    n.className = "mcp-status " + (msgKind || "");
    n.textContent = msg || "插件工具会按语义自动触发，正常说话就行，不用点名。";
  }

  // ---------------------------------------------------------------- 数据
  async function refreshAll() {
    const [s, c, hh] = await Promise.all([
      get("/api/mcp/status"),
      get("/api/mcp/catalog?github=0"),
      get("/api/mcp/history")
    ]);
    if (s && s.ok) servers = s.servers || [];
    else say((s && s.error) || "读取已装插件失败", "err");
    if (c && c.ok) cat = c;
    if (hh && hh.ok) { hist = hh.items || []; if (hh.max) histMax = hh.max; }
    render();
    checkUpdates();          // 后台查，不阻塞
  }

  async function checkUpdates() {
    const r = await get("/api/mcp/updates");
    if (!r || !r.ok) return;
    const m = {};
    (r.items || []).forEach((x) => { m[x.id] = x; });
    updates = m;
    render();
  }

  async function loadTools(sid, force) {
    if (toolsCache[sid] && !force) return toolsCache[sid];
    const r = await get("/api/mcp/tools?sid=" + encodeURIComponent(sid));
    toolsCache[sid] = (r && r.ok) ? (r.tools || []) : [];
    return toolsCache[sid];
  }

  // ---------------------------------------------------------------- 渲染
  function render() {
    if (!el) return;
    paintStatus();
    const pending = Object.values(updates).filter((x) => x.state === "newer").length;
    const tabs = [
      ["installed", "已安装", servers.length, ""],
      ["recommend", "推荐", "", pending ? "hot" : ""],
      ["market", "市场", "", ""]
    ];
    el.querySelector(".mcp-tabs").innerHTML = tabs.map(([k, label, n, hot]) =>
      '<button type="button" class="mcp-tab' + (tab === k ? " on" : "") +
      '" data-act="tab" data-tab="' + k + '">' + label +
      (n !== "" ? '<span class="n' + (hot ? " hot" : "") + '">' + n + "</span>" : "") +
      (k === "recommend" && pending ? '<span class="n hot">' + pending + "</span>" : "") +
      "</button>").join("");

    const body = el.querySelector(".mcp-body");
    if (view === "edit") body.innerHTML = formHtml();
    else if (view === "import") body.innerHTML = importHtml();
    else if (view === "install") body.innerHTML = installHtml();
    else if (tab === "recommend") body.innerHTML = recommendHtml();
    else if (tab === "market") body.innerHTML = marketHtml();
    else body.innerHTML = installedHtml();
  }

  function progHtml() {
    if (!job) return "";
    const pct = Math.max(0, Math.min(100, job.percent || 0));
    const cls = job.done ? (job.ok ? " done" : " fail") : "";
    return '<div class="mcp-prog-wrap">' +
      '<div class="mcp-prog-top"><b>' + esc(job.stage || "处理中…") +
      '</b><span>' + pct + '%</span></div>' +
      '<div class="mcp-prog' + cls + '"><i style="width:' + pct + '%"></i></div>' +
      '</div>';
  }

  // ---------------- 已安装
  function installedHtml() {
    let h = progHtml();
    // 顶部刷新键（用户 2026-11-29：「已接入也加一个刷新」）
    h += '<div class="mcp-toolbar">' +
      '<span class="mcp-sub">已接入 ' + servers.length + ' 个插件</span>' +
      '<button type="button" class="mcp-btn" data-act="refresh"' +
      (refreshing ? " disabled" : "") + ' title="重新读取插件状态、工具数和版本">' +
      (refreshing ? "刷新中…" : "↻ 刷新") + "</button></div>";
    if (refreshing) {
      h += '<div class="mcp-loading"><i></i><span>正在重新读取插件状态…</span></div>';
    }
    if (!servers.length) {
      return h + '<div class="mcp-empty">还没有接入任何插件。<br>' +
        '去「市场」挑一个，或者点右上角「从链接导入」贴 GitHub 地址。<br><br>' +
        '接入后我在对话里会自动挑相关的工具来用，不用你点名。</div>' + histHtml();
    }
    h += servers.map((s) => {
      const u = updates[s.id] || {};
      const chips = [
        s.transport === "http" ? "http" : "stdio",
        (s.tool_count || 0) + " 个工具",
        s.connected ? "已连接" : (s.command_missing ? "程序未安装" : "未连接")
      ];
      let tag = s.enabled
        ? '<span class="mcp-chip on">启用中</span>'
        : '<span class="mcp-chip off">已停用</span>';
      let upd = "";
      if (u.state === "newer") {
        upd = '<span class="mcp-chip new">新版 ' + esc(u.latest) + "</span>";
      } else if (u.state === "latest") {
        upd = '<span class="mcp-chip">已最新</span>';
      } else if (u.state === "unknown" && u.error) {
        upd = '<span class="mcp-chip warn" title="' + esc(u.error) + '">版本未知</span>';
      }
      const cmd = s.transport === "http" ? (s.url || "")
        : [s.command].concat(s.args || []).join(" ");
      return '<div class="mcp-card">' +
        '<div class="mcp-card-top"><span class="mcp-card-name">' + esc(s.name) + "</span>" +
          tag + upd +
          chips.map((c) => '<span class="mcp-chip">' + esc(c) + "</span>").join("") +
        "</div>" +
        '<div class="mcp-card-desc" title="' + esc(cmd) + '">' + esc(cmd) + "</div>" +
        ghLink(s.homepage) +
        '<div class="mcp-card-acts">' +
          '<button type="button" class="mcp-btn" data-act="tools" data-id="' + esc(s.id) + '">' +
            (openTools[s.id] ? "收起工具" : "看工具") + "</button>" +
          '<button type="button" class="mcp-btn" data-act="test" data-id="' + esc(s.id) + '">测试连接</button>' +
          (u.state === "newer" || u.state === "unknown"
            ? '<button type="button" class="mcp-btn primary" data-act="update" data-id="' +
              esc(s.id) + '">' + (u.state === "newer" ? "更新到 " + esc(u.latest) : "检查并更新") +
              "</button>"
            : "") +
          '<button type="button" class="mcp-btn" data-act="toggle" data-id="' + esc(s.id) +
            '" data-on="' + (s.enabled ? "0" : "1") + '">' + (s.enabled ? "停用" : "启用") + "</button>" +
          '<button type="button" class="mcp-btn" data-act="edit" data-id="' + esc(s.id) + '">编辑</button>' +
          '<button type="button" class="mcp-btn danger" data-act="del" data-id="' + esc(s.id) + '">删除</button>' +
        "</div>" +
        (openTools[s.id] ? '<div class="mcp-tools" data-tools="' + esc(s.id) + '">' +
          '<div class="mcp-sub">加载中…</div></div>' : "") +
        "</div>";
    }).join("");
    h += histHtml();
    // 工具面板是异步填的
    Object.keys(openTools).forEach((sid) => {
      if (openTools[sid]) fillTools(sid);
    });
    return h;
  }

  // 接入历史：删除插件时自动留档（含地址），随时能一键接回；只留最新 20 条
  function histHtml() {
    if (!hist.length) return "";
    let h = '<div class="mcp-hist">' +
      '<div class="mcp-sub">接入历史（' + hist.length + "/" + (histMax || 20) +
      " 条，最多保留 20 条）—— 删掉的插件可以从这里接回去</div>";
    h += hist.map((x) => {
      // 年份省掉，一行放得下
      const when = String(x.deleted_at || "").replace(/^\d{4}-/, "");
      return '<div class="mcp-hist-row">' +
        '<span class="mcp-hist-name">' + esc(x.name || x.id) + "</span>" +
        '<span class="mcp-hist-time">' + esc(when) + "</span>" +
        ghLink(x.homepage, "源码 ↗") +
        '<button type="button" class="mcp-btn primary" data-act="restore" data-hid="' +
          esc(x.id) + '">重新接入</button>' +
        "</div>";
    }).join("");
    return h + "</div>";
  }

  async function fillTools(sid) {
    const box = el && el.querySelector('[data-tools="' + sid + '"]');
    if (!box) return;
    const list = await loadTools(sid, false);
    const cur = el.querySelector('[data-tools="' + sid + '"]');
    if (!cur) return;
    if (!list.length) {
      cur.innerHTML = '<div class="mcp-sub">这个插件还没拉到工具。先点一次「测试连接」。</div>';
      return;
    }
    cur.innerHTML = '<div class="mcp-sub">共 ' + list.length +
      ' 个工具 —— 插件升级后这里会自动跟着变（重新打开即可）</div>' +
      list.map((t) => {
        const nm = t.name || "";
        const ds = String(t.desc || "").replace(/\s+/g, " ").slice(0, 110);
        return '<div class="mcp-tool"><span class="mcp-tool-name">' + esc(nm) + "</span>" +
          '<span class="mcp-tool-desc">' + esc(ds) + "</span>" +
          '<button type="button" class="mcp-btn" data-act="tryopen" data-id="' + esc(sid) +
          '" data-tool="' + esc(nm) + '">试调</button></div>';
      }).join("") + (tryForm && tryForm.sid === sid ? tryHtml() : "");
  }

  function tryHtml() {
    const f = tryForm;
    if (!f) return "";
    const props = (f.schema && f.schema.properties) || {};
    const req = (f.schema && f.schema.required) || [];
    const keys = Object.keys(props);
    const fields = keys.length ? keys.map((k) => {
      const p = props[k] || {};
      const typ = p.type || "string";
      const need = req.indexOf(k) >= 0 ? " *" : "";
      const dv = f.args && f.args[k] != null ? String(f.args[k]) : "";
      return '<label>' + esc(k) + need + (p.description ? " — " + esc(p.description) : "") + "</label>" +
        '<input data-arg="' + esc(k) + '" data-typ="' + esc(typ) + '" value="' + esc(dv) +
        '" placeholder="' + esc(typ) + '">';
    }).join("") : '<div class="hint">这个工具没有参数，直接点「执行」。</div>';
    return '<div class="mcp-tools" style="border-top:1px solid var(--border);margin-top:8px">' +
      '<div class="mcp-sub">试调 ' + esc(f.tool) + "（参数按 JSON 解析，解析不了当字符串）</div>" +
      '<div class="mcp-form">' + fields + "</div>" +
      '<div class="mcp-foot">' +
        '<button type="button" class="mcp-btn primary" data-act="tryrun">执行</button>' +
        '<button type="button" class="mcp-btn" data-act="tryclose">取消</button>' +
      "</div>" +
      (tryResult ? '<div class="mcp-pre">' + esc(tryResult) + "</div>" : "") +
      "</div>";
  }

  // ---------------- 推荐
  // 打开推荐页就自动算一次「结合你的记忆和上下文」的推荐（用户 2026-11-29 要求：
  // 「紧密通过向量检索长短期记忆以及上下文进行推送」）。
  async function loadPersonalRecs(force) {
    if (recLoading) return;
    if (recLoaded && !force) return;
    recLoading = true; render();
    const sid = (localStorage.getItem("ai_session_id") || "").trim();
    // 刷新时把当前这一屏的 key 带上去，让后端换一批 ——
    // 不传的话后端输入完全一样，算出来必然还是同样 5 个（用户反馈「没刷新」）。
    const skip = force
      ? (recs || []).map((x) => x && x.key).filter(Boolean).join(",")
      : "";
    const r = await get("/api/mcp/recommend_personal?limit=5&sid=" +
      encodeURIComponent(sid) + "&text=" + encodeURIComponent(recQ) +
      (skip ? "&skip=" + encodeURIComponent(skip) : ""));
    recLoading = false;
    if (r && r.ok) {
      recs = r.items || [];
      recSrc = r.sources || [];
      recMode = "personal";
      recLoaded = true;
      say(r.note || "");
    } else {
      say((r && r.error) || "推荐加载失败", "err");
    }
    render();
  }

  function recommendHtml() {
    let h = progHtml();
    h += '<div class="mcp-search">' +
      '<input id="mcpRecQ" value="' + esc(recQ) + '" ' +
      'placeholder="也可以直接说你要做什么，比如「读写本地文件」…">' +
      '<button type="button" class="mcp-btn primary" data-act="recsearch"' +
      (recLoading ? " disabled" : "") + ">" +
      (recLoading ? "搜索中…" : "按这句话找") + "</button>" +
      '<button type="button" class="mcp-btn" data-act="recagain"' +
      (recLoading ? " disabled" : "") + ' title="重新按你的记忆和上下文算一遍">↻ 刷新推荐</button></div>';

    // 计算/搜索期间必须有可见反馈，否则点了按钮像没反应（用户 2026-11-29 要求）
    if (recLoading) {
      h += '<div class="mcp-loading"><i></i><span>正在' +
        (recQ.trim() ? "按你的描述搜索插件…" : "结合<b>你的记忆和最近在做的事</b>挑选插件…") +
        "</span></div>";
    } else if (recMode === "personal") {
      h += '<div class="mcp-sub">结合 ' +
        esc((recSrc || []).join(" + ") || "你的上下文") +
        " 挑出这些（按提效价值排序，同类只留一个）：</div>";
    } else if (recs.length) {
      h += '<div class="mcp-sub">根据「' + esc(recQ) + "」找到这些：</div>";
    }
    if (recs.length) {
      h += recs.map((x) => recCard(x, "rec")).join("");
    } else if (!recLoading) {
      h += recQ
        ? '<div class="mcp-empty">没找到匹配的插件。换个说法试试（比如「读写本地文件」）。</div>'
        : '<div class="mcp-empty">点「↻ 刷新推荐」，我按你的记忆和最近在做的事挑几个。</div>';
    }

    const notInstalled = (cat.items || []).filter((x) => !x.installed && !x.rejected);
    if (notInstalled.length) {
      h += '<div class="mcp-src">还没接入的内置精选（' + notInstalled.length + " 个）</div>" +
        notInstalled.map((x) => recCard(x, "builtin")).join("");
    }
    if (!h.replace(/<[^>]+>/g, "").trim()) {
      h = '<div class="mcp-empty">内置插件都装过了。去「市场」搜搜 GitHub 上的第三方插件。</div>';
    }
    return h;
  }

  // 必填项数量：need 里带 auto 的（比如 SQLite 的 .db 路径）**不算必填** ——
  // 留空由后端自动配好（用户 2026-11-29：「DB文件地址我不想要手动填啊」）。
  function mustFill(x) {
    const nd = (x.need || []).filter((n) => !n.auto).length;
    return nd + Object.keys(x.env || {}).length;
  }

  // 源码链接：桌面壳（pywebview）里 <a target="_blank"> 点了没反应 —— 新窗口请求
  // 被壳吞掉了。统一改成 data-act="openurl"，由 onAct 用 window.open 打开
  // （壳会把它交给系统浏览器，app.js 里其它外链也是这么做的）。
  function ghLink(url, label) {
    if (!/^https?:\/\//i.test(url || "")) return "";
    return '<a class="mcp-gh" href="' + esc(url) + '" data-act="openurl" data-url="' +
      esc(url) + '" title="' + esc(url) + '" rel="noopener noreferrer">' +
      (label || (/github\.com/i.test(url) ? "在 GitHub 上查看源码 ↗" : "查看主页 / 源码 ↗")) +
      "</a>";
  }

  function recCard(x, src) {
    const rt = x.runtime === "pypi" ? "Python"
      : x.runtime === "builtin" ? "内置"
      : x.runtime === "git" ? "GitHub" : "npm";
    const needs = (x.need || []).filter((n) => !n.auto).length;
    const envs = Object.keys(x.env || {}).length;
    const tip = (needs || envs)
      ? '<span class="mcp-chip warn">需填 ' + (needs + envs) + " 项配置</span>" : "";
    // 价值分：只有个性化推荐才有（后端按匹配度 + 通用提效基线算，1~10）
    const valChip = x.value
      ? '<span class="mcp-chip val" title="结合你的记忆和上下文评估的提效价值">价值 ' +
        x.value + "/10</span>" : "";
    // GitHub 链接：有 homepage 就放在接入按钮**下方**，点了直接跳仓库
    const ghUrl = /^https?:\/\//i.test(x.homepage || "") ? x.homepage : "";
    const gh = ghLink(ghUrl);
    return '<div class="mcp-card">' +
      '<div class="mcp-card-top"><span class="mcp-card-name">' + esc(x.name) + "</span>" +
        '<span class="mcp-chip">' + rt + "</span>" + tip + valChip +
        // 个性化推荐的 score 是画像相似度，可能很低，别显示成「匹配 12%」误导人
        (src === "rec" && x.score && !x.value ? '<span class="mcp-chip new">匹配 ' +
          Math.round(x.score * 100) + "%</span>" : "") +
      "</div>" +
      '<div class="mcp-card-desc">' + esc(x.desc || "") + "</div>" +
      (x.why ? '<div class="mcp-why"><b>为什么推给你</b>' + esc(x.why) + "</div>" : "") +
      '<div class="mcp-card-acts">' +
        (x.installed
          ? '<span class="mcp-chip on">已接入</span>'
          : '<button type="button" class="mcp-btn primary" data-act="install" data-key="' +
            esc(x.key) + '">接入</button>') +
        (src === "builtin" || src === "rec"
          ? '<button type="button" class="mcp-btn" data-act="reject" data-key="' +
            esc(x.key) + '">不感兴趣</button>' : "") +
      "</div>" + gh + "</div>";
  }

  // ---------------- 市场
  function marketHtml() {
    let h = '<div class="mcp-search">' +
      '<input id="mcpQ" value="' + esc(q) + '" placeholder="搜插件：文件、数据库、浏览器、GitHub…">' +
      '<button type="button" class="mcp-btn primary" data-act="search"' +
      (catLoading ? " disabled" : "") + ">" +
      (catLoading ? "搜索中…" : "搜索") + "</button></div>";
    if (catLoading) {
      return h + '<div class="mcp-loading"><i></i><span>正在搜索<b>内置 · npm · GitHub</b> 上的插件…</span></div>';
    }
    const nB = (cat.items || []).length, nN = (cat.npm || []).length;
    const nG = (cat.github || []).length;
    if (q) {
      h += '<div class="mcp-src">「' + esc(q) + "」共 " + (nB + nN + nG) +
        " 条：内置 " + nB + " · npm " + nN + " · GitHub " + nG + "</div>";
    }
    if (cat.fallback) {
      h += '<div class="mcp-empty">没有精确匹配，下面是全部内置插件。</div>';
    }
    (cat.notes || []).forEach((n) => { h += '<div class="mcp-empty">' + esc(n) + "</div>"; });
    if (!nB) {
      if (!cat.fallback) h += '<div class="mcp-empty">没有匹配的内置插件。</div>';
    } else {
      h += (cat.items || []).map((x) => recCard(x, "market")).join("");
    }
    if (nN) {
      h += '<div class="mcp-src">npm 上搜到的 MCP 插件（可直接接入，装完工具会自动出现）</div>' +
        cat.npm.map((x) => recCard(x, "npm")).join("");
    }
    if (cat.github && cat.github.length) {
      h += '<div class="mcp-src">GitHub 上的第三方结果（点进去看 README，用「从链接导入」接入）</div>' +
        cat.github.map((g) => '<div class="mcp-card">' +
          '<div class="mcp-card-top"><span class="mcp-card-name">' + esc(g.name) + "</span>" +
            '<span class="mcp-chip">★ ' + (g.stars || 0) + "</span>" +
            '<span class="mcp-chip">第三方</span></div>' +
          '<div class="mcp-card-desc">' + esc(g.desc || "（无描述）") + "</div>" +
          '<div class="mcp-card-acts">' +
            '<button type="button" class="mcp-btn" data-act="opengh" data-url="' +
              esc(g.homepage) + '">打开仓库</button>' +
            '<button type="button" class="mcp-btn" data-act="importurl" data-url="' +
              esc(g.homepage) + '">尝试导入</button>' +
          "</div></div>").join("");
    }
    return h;
  }

  // ---------------- 表单
  function formHtml() {
    const d = editing || {};
    const isHttp = (d.transport || "stdio") === "http";
    const args = (d.args || []).join("\n");
    const env = Object.keys(d.env || {}).map((k) => k + "=" + d.env[k]).join("\n");
    return '<div class="mcp-form">' +
      '<label>名称</label><input id="mcpFName" value="' + esc(d.name || "") + '" placeholder="GitHub">' +
      '<label>类型</label><select id="mcpFTrans">' +
        '<option value="stdio"' + (isHttp ? "" : " selected") + ">stdio（本机命令）</option>" +
        '<option value="http"' + (isHttp ? " selected" : "") + ">http（远程地址）</option></select>" +
      '<div id="mcpFStdioBox"' + (isHttp ? " hidden" : "") + ">" +
        '<label>命令</label><input id="mcpFCmd" value="' + esc(d.command || "") + '" placeholder="npx">' +
        '<div class="hint">从 README 抄来的路径可以直接贴：<code>&lt;你的用户名&gt;</code>、' +
        '<code>%LOCALAPPDATA%</code>、<code>~</code> 保存时会自动换成真实路径。</div>' +
        '<label>参数（每行一个）</label><textarea id="mcpFArgs">' + esc(args) + "</textarea>" +
        '<label>环境变量（每行 KEY=VALUE）</label><textarea id="mcpFEnv">' + esc(env) + "</textarea>" +
      "</div>" +
      '<div id="mcpFHttpBox"' + (isHttp ? "" : " hidden") + ">" +
        '<label>URL</label><input id="mcpFUrl" value="' + esc(d.url || "") + '" placeholder="https://…/mcp">' +
      "</div>" +
      '<label>超时（秒）</label><input id="mcpFTimeout" type="number" min="5" max="600" value="' +
        esc(d.timeout || 30) + '">' +
      '<label>本地仓库路径（可选 —— 填了就能检测 git 更新）</label>' +
      '<input id="mcpFRepo" value="' + esc(d.repo_path || "") + '" placeholder="D:\\code\\some-mcp-repo">' +
      '<div class="mcp-foot">' +
        '<button type="button" class="mcp-btn primary" data-act="save">保存并测试</button>' +
        '<button type="button" class="mcp-btn" data-act="back">返回</button>' +
      "</div></div>";
  }

  function importHtml() {
    return '<div class="mcp-form">' +
      '<label>贴 GitHub 仓库 / README 链接</label>' +
      '<input id="mcpFUrl2" placeholder="https://github.com/owner/repo">' +
      '<div class="hint">只从 README 里的 mcpServers 配置块提取；抠不到会如实说没找到，不瞎猜命令。</div>' +
      '<div class="mcp-foot">' +
        '<button type="button" class="mcp-btn primary" data-act="doimport">抓取配置</button>' +
        '<button type="button" class="mcp-btn" data-act="back">返回</button>' +
      "</div></div>";
  }

  function installHtml() {
    const it = installTarget || {};
    const needs = it.need || [];
    const envs = it.env || {};
    let fields = "";
    needs.forEach((nd) => {
      const auto = !!nd.auto;
      fields += '<label>' + esc(nd.label || nd.key) + (auto ? "" : " *") + "</label>" +
        '<input data-param="' + esc(nd.key) + '" value="' +
        esc(installParams[nd.key] || nd.default || "") + '"' +
        (auto ? ' placeholder="留空自动配置' +
                 (nd.auto_value ? "：" + esc(nd.auto_value) : "") + '"' : "") + ">";
      if (auto && nd.auto_value) {
        fields += '<div class="hint">不填就用这个：<code>' + esc(nd.auto_value) +
          "</code>（文件不存在会自动建好，不用你动手）</div>";
      }
    });
    Object.keys(envs).forEach((k) => {
      fields += '<label>' + esc(k) + " — " + esc(envs[k]) + "</label>" +
        '<input data-param="' + esc(k) + '" type="password" value="' +
        esc(installParams[k] || "") + '" placeholder="必填">';
    });
    return progHtml() +
      '<div class="mcp-card"><div class="mcp-card-top">' +
        '<span class="mcp-card-name">' + esc(it.name) + "</span>" +
        '<span class="mcp-chip">' + esc(it.pkg || "") + "</span></div>" +
        '<div class="mcp-card-desc">' + esc(it.desc || "") + "</div></div>" +
      '<div class="mcp-form">' + (fields || '<div class="hint">这个插件不需要额外配置。</div>') +
      '<div class="mcp-foot">' +
        '<button type="button" class="mcp-btn primary" data-act="doinstall">' +
        (job && !job.done ? "接入中…" : "确认接入") + "</button>" +
        '<button type="button" class="mcp-btn" data-act="back">返回</button>' +
      "</div></div>";
  }

  // ---------------------------------------------------------------- 任务轮询
  function watchJob(jid, onDone) {
    if (jobTimer) clearInterval(jobTimer);
    job = { id: jid, percent: 0, stage: "准备中…", done: false, ok: false };
    render();
    jobTimer = setInterval(async () => {
      const r = await get("/api/mcp/job?sid=" + encodeURIComponent(jid));
      if (!r || !r.ok || !r.job) {
        clearInterval(jobTimer); jobTimer = null;
        job = Object.assign(job || {}, { done: true, ok: false, stage: "任务丢失（可能后端重启了）" });
        render(); return;
      }
      job = r.job;
      render();
      if (job.done) {
        clearInterval(jobTimer); jobTimer = null;
        if (onDone) onDone(job);
      }
    }, 450);
  }

  // ---------------------------------------------------------------- 动作
  async function onAct(e) {
    const t = e.target.closest("[data-act]");
    if (!t) return;
    const act = t.getAttribute("data-act");
    const id = t.getAttribute("data-id") || "";

    if (act === "close") return hide();

    // 已接入页的刷新键：重新读状态 + 工具数 + 版本
    if (act === "refresh") {
      if (refreshing) return;
      refreshing = true; say("正在刷新插件状态…", "info"); render();
      await refreshAll();
      refreshing = false; render();
      const nNew = Object.values(updates).filter((x) => x.state === "newer").length;
      say("已刷新：共 " + servers.length + " 个插件" +
          (nNew ? "，有 " + nNew + " 个可以更新" : "，状态都是最新的"), "ok");
      return;
    }

    // 源码 / 主页链接：壳里 <a target="_blank"> 点了没反应，统一用 window.open
    if (act === "openurl") {
      if (e.preventDefault) e.preventDefault();
      const url = t.getAttribute("data-url") || "";
      if (!/^https?:\/\//i.test(url)) return say("链接地址无效：" + (url || "（空）"), "err");
      try {
        window.open(url, "_blank", "noopener");
        say("已交给系统浏览器打开：" + url, "ok");
      } catch (err) {
        say("打不开浏览器，请手动复制：" + url, "err");
      }
      return;
    }
    if (act === "github") {
      hide();
      if (window.__ghPanel) window.__ghPanel.open();
      else alert("GitHub 面板还没加载（刷新一下页面：Ctrl+F5）");
      return;
    }
    if (act === "tab") {
      tab = t.getAttribute("data-tab"); view = "tabs"; render();
      if (tab === "recommend") loadPersonalRecs(false);
      return;
    }
    if (act === "back") { view = "tabs"; job = null; return render(); }
    if (act === "add") { editing = { transport: "stdio", timeout: 30 }; view = "edit"; return render(); }
    if (act === "import") { view = "import"; return render(); }

    if (act === "edit") {
      const s = servers.find((x) => x.id === id);
      editing = s ? JSON.parse(JSON.stringify(s)) : {};
      view = "edit"; return render();
    }

    if (act === "search") {
      q = (el.querySelector("#mcpQ") || {}).value || "";
      catLoading = true; say("搜索中…", "info"); render();
      const r = await get("/api/mcp/catalog?q=" + encodeURIComponent(q) + "&github=1");
      catLoading = false;
      if (r && r.ok) { cat = r; say(""); }
      else say((r && r.error) || "搜索失败", "err");
      return render();
    }

    if (act === "recsearch") {
      recQ = (el.querySelector("#mcpRecQ") || {}).value || "";
      if (!recQ.trim()) return say("先说一下你要做什么", "err");
      recLoading = true; render();
      const r = await get("/api/mcp/recommend?text=" + encodeURIComponent(recQ));
      recLoading = false;
      recs = (r && r.items) || [];
      recMode = "search"; recSrc = [];
      say(r && r.ok ? "找到 " + recs.length + " 个匹配" : ((r && r.error) || "查找失败"),
          r && r.ok ? "ok" : "err");
      return render();
    }

    if (act === "recagain") { recLoaded = false; return loadPersonalRecs(true); }

    if (act === "reject") {
      const key = t.getAttribute("data-key");
      const r = await post("/api/mcp/reject", { key: key });
      recs = recs.filter((x) => x.key !== key);
      recLoaded = false;      // 下次进推荐页会重算，把被忽略的那条补上
      say(r && r.ok ? "已忽略，之后不再推它" : "操作失败", r && r.ok ? "ok" : "err");
      const c = await get("/api/mcp/catalog?github=0");
      if (c && c.ok) cat = c;
      return render();
    }

    if (act === "install") {
      const key = t.getAttribute("data-key");
      const item = (cat.items || []).concat(cat.npm || []).concat(recs)
        .find((x) => x.key === key);
      if (!item) return say("找不到这个插件条目", "err");
      installTarget = item; installParams = {}; job = null;
      const needCount = mustFill(item);
      if (!needCount) { view = "install"; render(); return doInstall(); }
      view = "install"; return render();
    }

    if (act === "doinstall") return doInstall();

    if (act === "update") {
      const s = servers.find((x) => x.id === id);
      if (!s) return;
      say("正在更新 " + s.name + "…", "info");
      const r = await post("/api/mcp/update", { id: id });
      if (!r || !r.ok) return say((r && r.error) || "更新启动失败", "err");
      watchJob(r.job, async (j) => {
        if (j.ok) {
          const before = (updates[id] || {}).current || "";
          const now = (j.result && j.result.count) || 0;
          say("已更新到 " + ((j.result && j.result.version) || "最新版") +
              (now ? "，现在有 " + now + " 个工具（插件加的新功能会直接出现在「看工具」里）" : ""),
              "ok");
          toolsCache[id] = null;
          await refreshAll();
        } else {
          say("更新失败：" + (j.error || "未知原因"), "err");
        }
      });
      return render();
    }

    if (act === "toggle") {
      const on = t.getAttribute("data-on") === "1";
      const r = await post("/api/mcp/toggle", { id: id, enabled: on });
      say(r.ok ? (on ? "已启用" : "已停用") : (r.error || "操作失败"), r.ok ? "ok" : "err");
      return refreshAll();
    }

    if (act === "del") {
      if (!confirm("删除这个插件？它的工具会从模型那里消失。")) return;
      const r = await post("/api/mcp/delete", { id: id });
      say(r.ok ? "已删除，配置已存进「接入历史」，随时能接回来"
               : (r.error || "删除失败"), r.ok ? "ok" : "err");
      return refreshAll();
    }

    // 从历史接回：成功要给出明确反馈（用户 2026-11-29 要求）
    if (act === "restore") {
      const hid = t.getAttribute("data-hid") || "";
      if (!hid) return;
      t.disabled = true;
      say("正在从历史接回…", "info");
      const r = await post("/api/mcp/history/restore", { id: hid });
      if (!r || !r.ok) {
        say("接回失败：" + ((r && r.error) || "未知原因"), "err");
        t.disabled = false;
        return;
      }
      const srv = r.server || {};
      const nm = srv.name || hid;
      say("已重新接入「" + nm + "」，正在测试连接…", "info");
      await refreshAll();
      const tr = await post("/api/mcp/test", { id: srv.id || hid, job: 1 });
      if (!tr || !tr.ok) {
        say("「" + nm + "」已接回，但连接测试没启动：" + ((tr && tr.error) || ""), "err");
        return render();
      }
      watchJob(tr.job, async (j) => {
        const cnt = (j.result && j.result.count) || 0;
        say(j.ok ? "✅「" + nm + "」已接回，连接成功，发现 " + cnt + " 个工具"
                 : "「" + nm + "」已接回，但连接失败：" + (j.error || ""), j.ok ? "ok" : "err");
        await refreshAll();
      });
      return render();
    }

    if (act === "test") {
      say("连接测试中（stdio 首次启动要几秒）…", "info");
      const r = await post("/api/mcp/test", { id: id, job: 1 });
      if (!r || !r.ok) return say((r && r.error) || "测试启动失败", "err");
      watchJob(r.job, async (j) => {
        toolsCache[id] = null;
        const cnt = (j.result && j.result.count) || 0;
        say(j.ok ? "连接成功，发现 " + cnt + " 个工具"
                 : "连接失败：" + (j.error || ""), j.ok ? "ok" : "err");
        await refreshAll();
      });
      return render();
    }

    if (act === "tools") {
      openTools[id] = !openTools[id];
      tryForm = null; tryResult = "";
      render();
      return;
    }

    if (act === "tryopen") {
      const tool = t.getAttribute("data-tool");
      const list = await loadTools(id, false);
      const def = list.find((x) => x.name === tool) || {};
      tryForm = { sid: id, tool: tool, schema: def.schema || {}, args: {} };
      tryResult = "";
      render();
      return;
    }

    if (act === "tryclose") { tryForm = null; tryResult = ""; return render(); }

    if (act === "tryrun") {
      const f = tryForm;
      if (!f) return;
      const args = {};
      el.querySelectorAll("[data-arg]").forEach((inp) => {
        const k = inp.getAttribute("data-arg");
        const typ = inp.getAttribute("data-typ");
        const v = inp.value;
        if (v === "") return;
        if (typ === "number" || typ === "integer") {
          const n = Number(v); args[k] = isNaN(n) ? v : n;
        } else if (typ === "boolean") {
          args[k] = v === "true" || v === "1";
        } else if (typ === "object" || typ === "array") {
          try { args[k] = JSON.parse(v); } catch (e) { args[k] = v; }
        } else { args[k] = v; }
      });
      say("执行 " + f.tool + " …", "info");
      const r = await post("/api/mcp/try", { id: f.sid, tool: f.tool, args: args });
      tryResult = r.ok ? String(r.result || "(空结果)") : "失败：" + (r.error || "");
      say(r.ok ? "执行成功" : "执行失败", r.ok ? "ok" : "err");
      return render();
    }

    if (act === "save") {
      const g = (sel) => (el.querySelector(sel) || {}).value || "";
      const trans = g("#mcpFTrans") || "stdio";
      const body = { name: g("#mcpFName").trim(), transport: trans,
                     timeout: parseInt(g("#mcpFTimeout"), 10) || 30 };
      const repo = g("#mcpFRepo").trim();
      if (repo) body.repo_path = repo;
      if (editing && editing.id) body.id = editing.id;
      if (trans === "http") body.url = g("#mcpFUrl").trim();
      else {
        body.command = g("#mcpFCmd").trim();
        body.args = g("#mcpFArgs").split("\n").map((s) => s.trim()).filter(Boolean);
        const env = {};
        g("#mcpFEnv").split("\n").forEach((line) => {
          const i = line.indexOf("=");
          if (i > 0) env[line.slice(0, i).trim()] = line.slice(i + 1).trim();
        });
        body.env = env;
      }
      if (!body.name) return say("先给插件起个名字", "err");
      if (trans === "http" && !body.url) return say("http 类型要填 URL", "err");
      if (trans === "stdio" && !body.command) return say("stdio 类型要填命令", "err");
      say("保存中…", "info");
      const r = await post("/api/mcp/save", body);
      if (!r.ok) return say("保存失败：" + (r.error || ""), "err");
      view = "tabs"; tab = "installed";
      job = { id: "", percent: 5, stage: "已保存，正在测试连接…", done: false, ok: false };
      render();
      const tr = await post("/api/mcp/test", { id: r.server.id, job: 1 });
      if (!tr || !tr.ok) {
        job = null;
        say("已保存，但测试启动失败：" + ((tr && tr.error) || ""), "err");
        return refreshAll();
      }
      watchJob(tr.job, async (j) => {
        toolsCache[r.server.id] = null;
        const cnt = (j.result && j.result.count) || 0;
        say(j.ok ? "已保存，连接成功，发现 " + cnt + " 个工具"
                 : "已保存，但连接失败：" + (j.error || ""), j.ok ? "ok" : "err");
        await refreshAll();
      });
    }

    if (act === "doimport" || act === "importurl") {
      let url = t.getAttribute("data-url") || "";
      if (act === "doimport") url = (el.querySelector("#mcpFUrl2") || {}).value || "";
      if (!url.trim()) return say("先贴一个链接", "err");
      say("抓取中…", "info");
      const r = await post("/api/mcp/from_url", { url: url.trim() });
      if (!r.ok) return say(r.error || "抓取失败", "err");
      const f = (r.found || [])[0];
      if (!f) return say("没提取到配置", "err");
      editing = Object.assign({ timeout: 30 }, f);
      view = "edit";
      say("从 README 提取到了配置，确认后点「保存并测试」", "ok");
      return render();
    }

    if (act === "opengh") {
      const u = t.getAttribute("data-url");
      if (u) window.open(u, "_blank", "noopener");
      return;
    }
  }

  async function doInstall() {
    const it = installTarget;
    if (!it) return;
    const params = {};
    el.querySelectorAll("[data-param]").forEach((inp) => {
      params[inp.getAttribute("data-param")] = inp.value.trim();
    });
    // 自动配置项（nd.auto）留空是**正常**的 —— 后端会自己配好，别在这里拦
    const need = (it.need || []).filter((nd) => !params[nd.key] && !nd.auto);
    if (need.length) return say("还有必填项没填：" + need.map((x) => x.label || x.key).join("、"), "err");
    const envMiss = Object.keys(it.env || {}).filter((k) => !params[k]);
    if (envMiss.length) return say("这些密钥必须填：" + envMiss.join("、"), "err");

    say("开始接入 " + it.name + "…", "info");
    const r = await post("/api/mcp/install", { key: it.key, params: params });
    if (!r || !r.ok) return say((r && r.error) || "接入启动失败", "err");
    watchJob(r.job, async (j) => {
      if (j.ok) {
        const res = j.result || {};
        const af = res.auto_filled || {};
        const afKeys = Object.keys(af);
        say("接入成功：" + it.name + "，发现 " + (res.count || 0) + " 个工具" +
            (afKeys.length ? "；已自动配置 " + afKeys.map((k) => af[k]).join("、") : ""), "ok");
        view = "tabs"; tab = "installed"; installTarget = null;
        recs = recs.filter((x) => x.key !== it.key);
        await refreshAll();
      } else {
        say("接入失败：" + (j.error || "未知原因"), "err");
        view = "install";
        render();
      }
    });
    render();
  }

  // ---------------------------------------------------------------- 对话内推荐卡片
  // app.js 遇到 ```mcp_rec 会调它。参数是一段 JSON 字符串。
  window.__mcpRecCard = function (src) {
    let data = null;
    try { data = JSON.parse(src); } catch (e) { return ""; }
    const items = (data && data.items) || [];
    if (!items.length) return "";
    return '<div class="mcp-rec" data-rec="1">' +
      '<div class="mcp-rec-head">🔌 检测到你可能需要这些插件</div>' +
      items.map((x) => {
        const need = (x.need || []).length + Object.keys(x.env || {}).length;
        return '<div class="mcp-rec-item" data-key="' + esc(x.key) + '">' +
          '<div class="mcp-rec-name">' + esc(x.name) +
            (need ? '<span class="mcp-chip warn" style="margin-left:6px">需填 ' + need + " 项配置</span>" : "") +
          "</div>" +
          '<div class="mcp-rec-desc">' + esc(x.desc || "") + "</div>" +
          '<div class="mcp-card-acts">' +
            '<button type="button" class="mcp-btn primary" data-recact="install" data-key="' +
              esc(x.key) + '">批准并接入</button>' +
            '<button type="button" class="mcp-btn" data-recact="reject" data-key="' +
              esc(x.key) + '">不需要</button>' +
          "</div></div>";
      }).join("") + "</div>";
  };

  // 对话卡片上的按钮：批准 → 打开面板并直接进入接入表单；拒绝 → 记下来不再推
  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-recact]");
    if (!t) return;
    const act = t.getAttribute("data-recact");
    const key = t.getAttribute("data-key");
    if (act === "reject") {
      await post("/api/mcp/reject", { key: key });
      const box = t.closest(".mcp-rec-item");
      if (box) box.innerHTML = '<div class="mcp-rec-desc">已忽略，之后不再推荐。</div>';
      return;
    }
    if (act === "install") {
      show();
      tab = "recommend"; view = "tabs";
      const c = await get("/api/mcp/catalog?github=0");
      if (c && c.ok) cat = c;
      const item = (cat.items || []).find((x) => x.key === key);
      if (!item) { say("没找到这个插件，去市场搜一下", "err"); return render(); }
      installTarget = item; installParams = {}; job = null;
      const needCount = mustFill(item);
      if (!needCount) { view = "install"; render(); return doInstall(); }
      view = "install"; render();
      say("填好下面的配置，点「确认接入」", "info");
    }
  });

  // 类型切换
  document.addEventListener("change", (e) => {
    if (!el || e.target.id !== "mcpFTrans") return;
    const isHttp = e.target.value === "http";
    const a = el.querySelector("#mcpFStdioBox");
    const b = el.querySelector("#mcpFHttpBox");
    if (a) a.hidden = isHttp;
    if (b) b.hidden = !isHttp;
  });

  // 搜索框回车
  document.addEventListener("keydown", (e) => {
    if (!el || el.style.display === "none") return;
    if (e.key !== "Enter") return;
    if (e.target.id === "mcpQ") { e.preventDefault(); onAct({ target: el.querySelector('[data-act="search"]') || document.body }); }
    if (e.target.id === "mcpRecQ") { e.preventDefault(); onAct({ target: el.querySelector('[data-act="recsearch"]') || document.body }); }
  });

  btn.addEventListener("click", () => show());
})();
