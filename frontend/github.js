/* =====================================================================
   GitHub 面板 —— 2026-11-29 用户要求
     「前端增加一个 GitHub 的登录窗口，可以直接登录，支持版本上传、
      浏览、插件、版本下拉上传等各种任务」
   · 登录两种：Personal Access Token（默认）/ OAuth Device Flow（8 位码）
   · 登录后四个标签：仓库（浏览）/ 版本（Release + 附件）/ 推送（代码）/ 插件
   · 版本号下拉可选已有 tag / Release，也能现场新建
   · 上传、推送都是**真实进度条**（后端 job 轮询，不是假动画）
   ⚠️ 独立文件，只复用 .confirm-layer / .confirm-box 外壳，
      页面骨架（顶栏/输入区/消息区）一个像素都没动。
   ===================================================================== */
(function () {
  var esc = function (s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  };
  var sleep = function (ms) { return new Promise(function (r) { setTimeout(r, ms); }); };
  var focusEl = function (id) {
    var n = document.getElementById(id);
    if (!n || !n.focus) return;
    try { n.focus(); if (n.select) n.select(); } catch (e) { /* 忽略 */ }
  };
  var fmtSize = function (n) {
    n = Number(n || 0);
    if (n > 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n > 1024) return (n / 1024).toFixed(0) + " KB";
    return n + " B";
  };

  async function get(url) {
    try { var r = await fetch(url); return await r.json(); }
    catch (e) { return { ok: false, error: String(e && e.message || e) }; }
  }
  async function post(url, body) {
    try {
      var r = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {})
      });
      return await r.json();
    } catch (e) { return { ok: false, error: String(e && e.message || e) }; }
  }

  // ------------------------------------------------------------ 状态
  var st = {
    ready: false, logged: false, user: null, enc: "", clientId: "",
    tab: "repos", loginTab: "device",
    account: "", pwdShow: false, errField: "", errMsg: "", lastUser: "", pwdCache: "",
    helpUrl: "", owner: "",
    repos: [], repoScope: "mine", repoQ: "", repoLoading: false,
    repo: null,            // {full, items, path, releases}
    relRepo: "", relTagMode: "", relTagNew: "", relTitle: "", relBody: "",
    relDraft: false, relPre: false, relFile: null, relReleases: [],
    pushRepo: "", pushBranch: "main", pushMsg: "", pushProj: "",
    pluginQ: "", plugins: [], pluginLoading: false,
    browseRepo: "", browsePath: "", browseItems: [], browseFile: null,
    browseBusy: false, browseSub: "", browseSubItems: [], browseSubBusy: false,
    job: null, busy: false, msg: "", msgKind: "",
    device: null, devTimer: null
  };

  var el = null;

  // ------------------------------------------------------------ 样式
  function style() {
    if (document.getElementById("ghStyle")) return;
    var s = document.createElement("style");
    s.id = "ghStyle";
    s.textContent = [
      ".gh-box{width:min(880px,96vw);padding:0;overflow:hidden;display:flex;flex-direction:column;max-height:90vh}",
      ".gh-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:13px 18px 10px;border-bottom:1px solid var(--border);flex-shrink:0}",
      ".gh-title{font-size:15px;font-weight:600;color:var(--text);display:flex;align-items:center;gap:7px;min-width:0}",
      ".gh-title i{font-style:normal}",
      ".gh-user{font-size:12px;color:var(--accent);font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
      ".gh-acts{display:flex;gap:6px;flex-wrap:wrap;flex-shrink:0}",
      ".gh-tabs{display:flex;gap:2px;padding:0 12px;border-bottom:1px solid var(--border);flex-shrink:0;overflow-x:auto}",
      ".gh-tab{background:none;border:none;border-bottom:2px solid transparent;color:var(--muted);padding:9px 13px;font-size:13px;cursor:pointer;font-family:inherit;white-space:nowrap}",
      ".gh-tab:hover{color:var(--text)}",
      ".gh-tab.on{color:var(--text);border-bottom-color:var(--accent);font-weight:600}",
      ".gh-body{padding:14px 18px 18px;overflow:auto;flex:1;min-height:140px}",
      ".gh-status{padding:8px 18px;border-top:1px solid var(--border);font-size:12px;color:var(--muted);flex-shrink:0;min-height:33px;line-height:1.6;word-break:break-word}",
      ".gh-status.err{color:var(--danger)}.gh-status.ok{color:var(--green)}",
      ".gh-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}",
      ".gh-row > input[type=text],.gh-row > select{flex:1;min-width:140px}",
      ".gh-in,.gh-sel,.gh-ta{width:100%;box-sizing:border-box;padding:8px 10px;border-radius:8px;border:1px solid var(--border);background:var(--field-bg,#2a3140);color:var(--text);font-size:13px;font-family:inherit;outline:none}",
      ".gh-in:focus,.gh-sel:focus,.gh-ta:focus{border-color:var(--accent)}",
      ".gh-ta{min-height:64px;resize:vertical;font-family:inherit}",
      ".gh-lbl{display:block;font-size:12px;color:var(--muted);margin:8px 0 4px}",
      ".gh-btn{border:1px solid var(--border);background:var(--panel);color:var(--text);font-size:12px;padding:6px 12px;border-radius:8px;cursor:pointer;font-family:inherit;white-space:nowrap}",
      ".gh-btn:hover{background:var(--panel2);border-color:var(--accent);color:var(--accent)}",
      ".gh-btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}",
      ".gh-btn.primary:hover{filter:brightness(1.12);color:#fff}",
      ".gh-btn.danger:hover{border-color:var(--danger);color:var(--danger)}",
      ".gh-btn:disabled{opacity:.45;cursor:not-allowed}",
      ".gh-card{background:var(--panel2);border:1px solid var(--border);border-radius:12px;padding:11px 13px;margin-bottom:9px}",
      ".gh-card-top{display:flex;gap:8px;align-items:center;flex-wrap:wrap}",
      ".gh-name{font-size:13.5px;font-weight:600;color:var(--text);word-break:break-all}",
      ".gh-desc{font-size:12px;color:var(--muted);line-height:1.6;margin-top:5px;word-break:break-word}",
      ".gh-chip{font-size:11px;padding:2px 7px;border-radius:6px;background:var(--bg);color:var(--muted);border:1px solid var(--border)}",
      ".gh-chip.priv{color:#f0b429;border-color:rgba(240,180,41,.35);background:rgba(240,180,41,.12)}",
      ".gh-chip.on{color:var(--green);border-color:rgba(52,199,123,.3);background:rgba(52,199,123,.14)}",
      ".gh-empty{font-size:12.5px;color:var(--muted);padding:20px 6px;text-align:center;line-height:1.8}",
      ".gh-prog-wrap{margin:6px 0 12px;padding:10px 12px;background:var(--panel2);border:1px solid var(--border);border-radius:10px}",
      ".gh-prog-top{display:flex;justify-content:space-between;gap:10px;font-size:12px;color:var(--text);margin-bottom:7px}",
      ".gh-prog{height:6px;background:var(--bg);border-radius:4px;overflow:hidden}",
      ".gh-prog > i{display:block;height:100%;width:0;border-radius:4px;background:linear-gradient(90deg,var(--accent),var(--green));transition:width .3s ease}",
      ".gh-prog.done > i{background:var(--green)}.gh-prog.fail > i{background:var(--danger)}",
      ".gh-code{margin-top:8px;padding:9px 11px;max-height:170px;overflow:auto;background:#0b0e13;border:1px solid var(--border);border-radius:8px;font-family:Consolas,Menlo,monospace;font-size:11.5px;line-height:1.5;color:#d9e2f1;white-space:pre-wrap;word-break:break-word}",
      ".gh-code-big{font-size:22px;letter-spacing:4px;font-weight:700;color:var(--accent);text-align:center;padding:10px 0;font-family:Consolas,Menlo,monospace}",
      ".gh-hint{font-size:11.5px;color:var(--muted);line-height:1.6;margin-top:6px}",
      ".gh-crumb{font-size:12px;color:var(--muted);margin-bottom:8px;word-break:break-all}",
      ".gh-crumb b{color:var(--text)}",
      ".gh-file{display:flex;justify-content:space-between;gap:10px;padding:6px 4px;border-bottom:1px solid var(--border);font-size:12.5px}",
      ".gh-file:last-child{border-bottom:none}",
      ".gh-file span{color:var(--muted);font-size:11.5px}",
      ".gh-log{font-family:Consolas,Menlo,monospace;font-size:11.5px;color:#9fb0c8;white-space:pre-wrap;word-break:break-word;max-height:180px;overflow:auto}",
      ".gh-tabline{display:flex;gap:6px;margin-bottom:12px;flex-wrap:wrap}",
      ".gh-tabline .gh-btn.on{border-color:var(--accent);color:var(--accent)}",
      ".gh-login{max-width:470px;margin:4px auto 0}",
      ".gh-in.bad{border-color:var(--danger)}",
      ".gh-pwd{position:relative}",
      ".gh-pwd .gh-in{padding-right:40px}",
      ".gh-eye{position:absolute;right:5px;top:50%;transform:translateY(-50%);background:none;border:none;color:var(--muted);cursor:pointer;font-size:14px;padding:4px 7px;border-radius:6px;line-height:1}",
      ".gh-eye:hover{color:var(--accent);background:var(--panel2)}",
      ".gh-err{font-size:12px;color:var(--danger);margin-top:7px;line-height:1.6;min-height:17px}",
      ".gh-note{font-size:11.5px;color:var(--muted);line-height:1.7;margin-top:10px;padding:9px 11px;background:var(--panel2);border:1px solid var(--border);border-radius:9px}",
      ".gh-filebody{max-height:320px;margin-top:8px;white-space:pre}",
      ".gh-note b{color:var(--text)}"
    ].join("\n");
    document.head.appendChild(s);
  }

  // ------------------------------------------------------------ 外壳
  function layer() {
    if (el) return el;
    style();
    el = document.createElement("div");
    el.className = "confirm-layer";
    el.innerHTML =
      '<div class="confirm-box gh-box">' +
        '<div class="gh-head">' +
          '<span class="gh-title"><i>🐙</i>GitHub<span class="gh-user" id="ghUser"></span></span>' +
          '<span class="gh-acts" id="ghActs"></span>' +
        '</div>' +
        '<div class="gh-tabs" id="ghTabs"></div>' +
        '<div class="gh-body" id="ghBody"></div>' +
        '<div class="gh-status" id="ghStatus"></div>' +
      '</div>';
    document.body.appendChild(el);
    el.addEventListener("click", function (e) { if (e.target === el) hide(); });
    el.querySelector(".gh-box").addEventListener("click", onAct);
    el.querySelector(".gh-box").addEventListener("submit", function (e) { e.preventDefault(); });
    el.querySelector(".gh-box").addEventListener("input", onInput);
    el.querySelector(".gh-box").addEventListener("change", onChange);
    el.querySelector(".gh-box").addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      var id = e.target && e.target.id;
      if (id !== "ghAccount" && id !== "ghPassword") return;
      e.preventDefault();
      var btn = el.querySelector('[data-act="login-submit"]');
      if (btn && !btn.disabled) btn.click();
    });
    return el;
  }

  function hide() { if (el) el.style.display = "none"; }

  function say(t, kind) {
    st.msg = t || ""; st.msgKind = kind || "";
    var n = el && document.getElementById("ghStatus");
    if (!n) return;
    n.className = "gh-status " + (st.msgKind || "");
    n.textContent = st.msg || "登录信息只存在本机（加密），不会上传到任何第三方。";
  }

  async function open() {
    layer().style.display = "";
    say("正在读取登录状态…");
    await refreshStatus();
  }

  async function refreshStatus() {
    var r = await get("/api/github/status");
    if (!r || !r.ok) {
      st.logged = false;
      say((r && r.error) || "读取状态失败（后端还没重启？）", "err");
      render();
      return;
    }
    st.logged = !!r.logged_in;
    st.user = r.user || null;
    st.enc = r.enc || "";
    st.clientId = r.client_id || "";
    st.lastUser = r.last_user || st.lastUser || "";
    if (r.error) say(r.error, "err");
    else if (st.logged) say("已登录 " + (st.user && st.user.login ? "@" + st.user.login : ""), "ok");
    else if (r.has_token) {
      st.errField = "password";
      st.errMsg = "本机保存的 token 已失效（被撤销或过期），请重新登录";
      say(st.errMsg, "err");
    } else say("还没登录 GitHub —— 点「🌐 开始浏览器登录」最省事（不用复制 token）", "");
    render();
    if (st.logged) loadRepos();
  }

  // ------------------------------------------------------------ 数据
  async function loadRepos() {
    st.repoLoading = true; render();
    var r = await get("/api/github/repos?scope=" + encodeURIComponent(st.repoScope) +
      "&q=" + encodeURIComponent(st.repoQ || "") + "&page=1");
    st.repoLoading = false;
    if (r && r.ok) {
      st.repos = r.items || [];
      if (!st.relRepo && st.repos.length) st.relRepo = st.repos[0].full_name;
      if (!st.pushRepo && st.repos.length) st.pushRepo = st.repos[0].full_name;
      say("仓库 " + st.repos.length + " 个" + (r.scope === "public" ? "（全站搜索）" : "（含私有）"), "ok");
    } else {
      say((r && r.error) || "读仓库失败", "err");
    }
    render();
    if (st.relRepo) loadRelMeta(st.relRepo);
  }

  async function openRepo(full) {
    st.repo = { full: full, path: "", items: [], releases: [] };
    render();
    var [c, rel] = await Promise.all([
      get("/api/github/contents?full=" + encodeURIComponent(full) + "&path="),
      get("/api/github/releases?full=" + encodeURIComponent(full))
    ]);
    if (!st.repo) return;
    if (c && c.ok) st.repo.items = c.items || [];
    if (rel && rel.ok) st.repo.releases = rel.items || [];
    if ((!c || !c.ok) && (!rel || !rel.ok)) {
      say((c && c.error) || (rel && rel.error) || "读仓库失败", "err");
    }
    render();
  }

  async function browsePath(path) {
    if (!st.repo) return;
    var r = await get("/api/github/contents?full=" + encodeURIComponent(st.repo.full) +
      "&path=" + encodeURIComponent(path));
    if (r && r.ok) { st.repo.path = path; st.repo.items = r.items || []; render(); }
    else say((r && r.error) || "读目录失败", "err");
  }

  async function loadRelMeta(full) {
    if (!full) return;
    var [rel, tg] = await Promise.all([
      get("/api/github/releases?full=" + encodeURIComponent(full)),
      get("/api/github/tags?full=" + encodeURIComponent(full))
    ]);
    st.relReleases = (rel && rel.ok) ? (rel.items || []) : [];
    st.relTags = (tg && tg.ok) ? (tg.items || []) : [];
    render();
  }

  async function loadPlugins() {
    st.pluginLoading = true; render();
    var r = await get("/api/github/plugins?q=" + encodeURIComponent(st.pluginQ || "mcp"));
    st.pluginLoading = false;
    if (r && r.ok) {
      st.plugins = r.items || [];
      say("找到 " + st.plugins.length + " 个插件" + (r.warn ? "（" + r.warn + "）" : ""),
        st.plugins.length ? "ok" : "");
    } else say((r && r.error) || "搜插件失败", "err");
    render();
  }

  // ------------------------------------------------------------ 任务轮询
  async function pollJob(jid, onTick) {
    for (var i = 0; i < 900; i++) {
      var r = await get("/api/github/job?job=" + encodeURIComponent(jid));
      if (!r || !r.ok) throw new Error((r && r.error) || "读任务失败");
      var j = r.job || {};
      if (onTick) onTick(j);
      if (j.done) return j;
      await sleep(700);
    }
    throw new Error("任务超时（超过 10 分钟）");
  }

  function jobBox() {
    var j = st.job;
    if (!j) return "";
    var cls = j.done ? (j.ok ? "done" : "fail") : "";
    return '<div class="gh-prog-wrap">' +
      '<div class="gh-prog-top"><b>' + esc(j.title || "任务") + '</b><span>' +
      (j.done ? (j.ok ? "完成" : "失败") : (j.percent || 0) + "%") + '</span></div>' +
      '<div class="gh-prog ' + cls + '"><i style="width:' + (j.done && j.ok ? 100 : (j.percent || 0)) + '%"></i></div>' +
      '<div class="gh-hint">' + esc(j.stage || "") + '</div>' +
      (j.error ? '<div class="gh-code">' + esc(j.error) + '</div>' : "") +
      (j.result && j.result.logs ? '<div class="gh-code gh-log">' + esc((j.result.logs || []).join("\n")) + '</div>' : "") +
      (j.result && j.result.asset_url ? '<div class="gh-hint">附件：<a href="' + esc(j.result.asset_url) + '" target="_blank">' + esc(j.result.asset || "下载") + '</a></div>' : "") +
      '</div>';
  }

  // ------------------------------------------------------------ 渲染
  function render() {
    if (!el) return;
    document.getElementById("ghUser").textContent =
      st.logged && st.user && st.user.login ? "@" + st.user.login : "";
    document.getElementById("ghActs").innerHTML = st.logged
      ? '<button type="button" class="gh-btn" data-act="refresh">刷新</button>' +
        '<button type="button" class="gh-btn danger" data-act="logout">退出登录</button>' +
        '<button type="button" class="gh-btn" data-act="close">关闭</button>'
      : '<button type="button" class="gh-btn" data-act="close">关闭</button>';

    var tabs = document.getElementById("ghTabs");
    if (!st.logged) { tabs.innerHTML = ""; }
    else {
      var list = [["repos", "📚 仓库"], ["browse", "🔍 浏览"], ["release", "🏷 版本"], ["push", "⬆ 推送代码"], ["plugins", "🔌 插件"]];
      tabs.innerHTML = list.map(function (t) {
        return '<button type="button" class="gh-tab' + (st.tab === t[0] ? " on" : "") +
          '" data-act="tab" data-tab="' + t[0] + '">' + t[1] + '</button>';
      }).join("");
    }

    var body = document.getElementById("ghBody");
    if (!st.logged) body.innerHTML = viewLogin();
    else if (st.tab === "repos") body.innerHTML = viewRepos();
    else if (st.tab === "browse") body.innerHTML = viewBrowse();
    else if (st.tab === "release") body.innerHTML = viewRelease();
    else if (st.tab === "push") body.innerHTML = viewPush();
    else body.innerHTML = viewPlugins();

    var n = document.getElementById("ghStatus");
    n.className = "gh-status " + (st.msgKind || "");
    n.textContent = st.msg || "登录信息只存在本机（加密），不会上传到任何第三方。";

    // 粘完 token 自动提交：省掉「再点一次登录」
    var pin = document.getElementById("ghPassword");
    if (pin && !pin.getAttribute("data-paste")) {
      pin.setAttribute("data-paste", "1");
      pin.addEventListener("paste", function () {
        setTimeout(function () {
          var v = (document.getElementById("ghPassword") || {}).value || "";
          if (v.trim().length >= 20 && !st.busy) {
            var b = document.querySelector('[data-act="login-submit"]');
            if (b && b.click) b.click();
          }
        }, 150);
      });
    }
  }

  function viewLogin() {
    var t = st.loginTab;
    var head = '<div class="gh-tabline">' +
      '<button type="button" class="gh-btn' + (t === "device" ? " on" : "") + '" data-act="login-tab" data-t="device">🌐 浏览器登录</button>' +
      '<button type="button" class="gh-btn' + (t === "pat" ? " on" : "") + '" data-act="login-tab" data-t="pat">用 Token 登录</button>' +
      '</div>';
    if (t === "pat") {
      return head +
        '<div class="gh-login">' +
        '<label class="gh-lbl">GitHub 账号（选填）</label>' +
        '<input class="gh-in' + (st.errField === "account" ? " bad" : "") + '" id="ghAccount" type="text"' +
        ' placeholder="用户名或邮箱；留空则按 token 自动识别" autocomplete="username" spellcheck="false" value="' + esc(st.account) + '">' +
        '<label class="gh-lbl">密码 / Personal Access Token</label>' +
        '<div class="gh-pwd">' +
        '<input class="gh-in' + (st.errField === "password" ? " bad" : "") + '" id="ghPassword" type="' +
        (st.pwdShow ? "text" : "password") + '" placeholder="粘贴 ghp_… / github_pat_…（粘贴后自动登录）"' +
        ' autocomplete="current-password" spellcheck="false" value="' + esc(st.pwdCache) + '">' +
        '<button type="button" class="gh-eye" data-act="pwd-eye" title="显示 / 隐藏密码">' +
        (st.pwdShow ? "🙈" : "👁") + '</button>' +
        '</div>' +
        '<div class="gh-err" id="ghLoginErr">' + esc(st.errMsg) + '</div>' +
        (st.owner && st.errField === "account"
          ? '<div class="gh-row"><button type="button" class="gh-btn" data-act="use-owner">' +
            '改用 @' + esc(st.owner) + ' 登录</button></div>' : '') +
        '<div class="gh-row">' +
        '<button type="button" class="gh-btn primary" data-act="login-submit"' + (st.busy ? " disabled" : "") + '>' +
        (st.busy ? "登录中…" : "登录 GitHub") + '</button>' +
        '<button type="button" class="gh-btn" data-act="open-token-page">🔗 生成 token（权限已勾好）</button>' +
        (st.lastUser ? '<button type="button" class="gh-btn" data-act="fill-last">填入上次账号 @' +
          esc(st.lastUser) + '</button>' : '') +
        '</div>' +
        '<div class="gh-note">⚠️ <b>GitHub 从 2021 年起关闭了「账号 + 密码」登录</b>（VS Code、GitHub Desktop 同样是走 token / 浏览器授权，没有密码这条路）。' +
        '点上面 <b>生成 token</b> → 页面里权限已勾好 → 滚到底点 <b>Generate token</b> → 复制 <b>ghp_</b> 开头那串 → 粘到密码栏，会自动登录。' +
        '<br>账号栏可留空，登录后自动显示是谁；填了会核对，防登错号。' +
        '<br>token 用 ' + (st.enc === "dpapi" ? "<b>Windows DPAPI 加密</b>（绑当前用户）" : "<b>本机混淆存储</b>") +
        ' 存在 data/secrets.json，接口不回显；右上角「登出」一键删除。</div>' +
        '</div>';
    }
    var hasCid = !!String(st.clientId || "").trim();
    var cidBlock = hasCid ? "" :
      '<div class="gh-card">' +
      '<div class="gh-desc"><b>还差一步：填一次 Client ID</b>（只需一次，之后永久记住）</div>' +
      '<div class="gh-hint">点下面按钮打开 GitHub 建一个 OAuth App（免费，约 30 秒）：<br>' +
      '① Application name 随便写，如 hardwordy<br>' +
      '② Homepage URL 填 http://127.0.0.1<br>' +
      '③ <b>务必勾上 Enable Device Flow</b>（不勾会报错）<br>' +
      '④ 点 Register application → 复制页面上的 <b>Client ID</b> → 粘到下面输入框</div>' +
      '<div class="gh-row"><button type="button" class="gh-btn" data-act="open-oauth-new">① 创建 OAuth App</button></div>' +
      '</div>';
    return head +
      '<div class="gh-desc">点下面按钮 → 应用给出 8 位码 → 浏览器里点一下确认 → 这里自动登录。<b>token 不用你复制</b>。</div>' +
      cidBlock +
      '<label class="gh-lbl">Client ID' + (hasCid ? '（已保存，可修改）' : '') + '</label>' +
      '<input class="gh-in" id="ghClientId" type="text" placeholder="Ov23li…（创建后复制过来）" value="' + esc(st.clientId) + '">' +
      '<div class="gh-row" style="margin-top:12px">' +
      '<button type="button" class="gh-btn primary" data-act="device-start"' + (st.busy ? " disabled" : "") + '>🌐 开始浏览器登录</button>' +
      '</div>' +
      (st.device ? '<div class="gh-card"><div class="gh-desc">在浏览器打开下面的地址，输入这串码：</div>' +
        '<div class="gh-code-big">' + esc(st.device.user_code) + '</div>' +
        '<div class="gh-row"><a class="gh-btn" href="' + esc(st.device.verification_uri) + '" target="_blank">打开 ' + esc(st.device.verification_uri) + '</a>' +
        '<button type="button" class="gh-btn" data-act="device-copy">复制码</button>' +
        '<button type="button" class="gh-btn" data-act="device-cancel">取消</button></div>' +
        '<div class="gh-hint" id="ghDevHint">已开始自动轮询，授权后这里会自动登录。</div></div>' : "");
  }

  function repoOptions(sel) {
    if (!st.repos.length) return '<option value="">（先到「仓库」页加载列表）</option>';
    return st.repos.map(function (r) {
      return '<option value="' + esc(r.full_name) + '"' + (r.full_name === sel ? " selected" : "") + '>' +
        esc(r.full_name) + (r.private ? " 🔒" : "") + '</option>';
    }).join("");
  }

  function viewRepos() {
    var h = '<div class="gh-row">' +
      '<select class="gh-sel" id="ghScope" style="max-width:150px">' +
      '<option value="mine"' + (st.repoScope === "mine" ? " selected" : "") + '>我的仓库</option>' +
      '<option value="public"' + (st.repoScope === "public" ? " selected" : "") + '>全站搜索</option>' +
      '</select>' +
      '<input class="gh-in" id="ghRepoQ" type="text" placeholder="' +
      (st.repoScope === "mine" ? "按名字过滤" : "搜 GitHub 公开仓库，如 mcp server") + '" value="' + esc(st.repoQ) + '">' +
      '<button type="button" class="gh-btn" data-act="repo-search">搜索</button>' +
      '</div>';

    if (st.repo) {
      h += '<div class="gh-crumb"><a href="#" data-act="repo-back">← 返回列表</a> · <b>' + esc(st.repo.full) + '</b>' +
        (st.repo.path ? " / " + esc(st.repo.path) : "") + '</div>';
      h += st.repo.items.length
        ? st.repo.items.map(function (f) {
            return '<div class="gh-file">' +
              (f.type === "dir"
                ? '<a href="#" data-act="repo-dir" data-path="' + esc(f.path) + '">📁 ' + esc(f.name) + '</a>'
                : '<a href="' + esc(st.repo.full ? "https://github.com/" + st.repo.full + "/blob/HEAD/" + f.path : "#") + '" target="_blank">📄 ' + esc(f.name) + '</a>') +
              '<span>' + (f.size != null ? fmtSize(f.size) : "") + '</span></div>';
          }).join("")
        : '<div class="gh-empty">这个目录是空的</div>';
      h += '<div class="gh-lbl" style="margin-top:14px">已有 Release（' + st.repo.releases.length + '）</div>';
      h += st.repo.releases.length
        ? st.repo.releases.map(function (r) {
            return '<div class="gh-file"><a href="' + esc(r.url) + '" target="_blank">' + esc(r.tag) + '</a>' +
              '<span>' + (r.draft ? "草稿" : "") + (r.pre ? " 预发布" : "") + ' ' +
              (r.assets || []).length + ' 个附件</span></div>';
          }).join("")
        : '<div class="gh-empty">还没有 Release</div>';
      return h;
    }

    if (st.repoLoading) return h + '<div class="gh-empty">加载中…</div>';
    if (!st.repos.length) return h + '<div class="gh-empty">没有仓库。点上面的「搜索」拉一次；<br>私有仓库需要 token 有 repo 权限。</div>';
    return h + st.repos.map(function (r) {
      return '<div class="gh-card"><div class="gh-card-top">' +
        '<a class="gh-name" href="#" data-act="repo-open" data-full="' + esc(r.full_name) + '">' + esc(r.full_name) + '</a>' +
        (r.private ? '<span class="gh-chip priv">私有</span>' : '') +
        (r.lang ? '<span class="gh-chip">' + esc(r.lang) + '</span>' : '') +
        '<span class="gh-chip">★ ' + (r.stars || 0) + '</span></div>' +
        '<div class="gh-desc">' + esc(r.desc || "（没有描述）") + '</div></div>';
    }).join("");
  }

  // ------------------------------------------------------------ 浏览（2026-11-29）
  async function loadBrowse(repo, path) {
    st.browseRepo = repo || ""; st.browsePath = path || "";
    st.browseFile = null; st.browseSub = ""; st.browseSubItems = [];
    if (!repo) { render(); return; }
    st.browseBusy = true; render();
    var r = await get("/api/github/tree?full=" + encodeURIComponent(repo) +
      "&path=" + encodeURIComponent(path || ""));
    st.browseBusy = false;
    if (r && r.ok) {
      st.browseItems = r.items || [];
      say("目录 " + (st.browsePath || "/") + "：" + st.browseItems.length + " 项", "ok");
    } else { st.browseItems = []; say((r && r.error) || "读目录失败", "err"); }
    render();
  }

  async function openBrowseFile(path) {
  // ★ 2026-11-29：进入「浏览」页时保证有内容 —— 没有仓库列表就先拉，
  //   拉完自动打开第一个仓库；都失败时页面里会有明确的提示和重试按钮。
  async function ensureBrowse() {
    if (!st.repos.length) {
      st.browseBusy = true; render();
      await loadRepos();
      st.browseBusy = false;
    }
    if (!st.browseRepo && st.repos.length) {
      await loadBrowse(st.repos[0].full_name, "");
    } else {
      render();
    }
  }
    st.browseBusy = true; render();
    var r = await get("/api/github/file?full=" + encodeURIComponent(st.browseRepo) +
      "&path=" + encodeURIComponent(path));
    st.browseBusy = false;
    if (r && r.ok) { st.browseFile = r; say("已读取 " + path, "ok"); }
    else say((r && r.error) || "读文件失败", "err");
    render();
  }

  async function loadBrowseSub(kind) {
    if (st.browseSub === kind) { st.browseSub = ""; st.browseSubItems = []; render(); return; }
    st.browseSub = kind; st.browseSubBusy = true; st.browseSubItems = []; render();
    var r = await get("/api/github/" + kind + "?full=" + encodeURIComponent(st.browseRepo));
    st.browseSubBusy = false;
    if (r && r.ok) {
      st.browseSubItems = (r.items || []).map(function (x) {
        if (kind === "branches") return (x.name || "") + "  " + (x.sha || "");
        if (kind === "commits") return (x.sha || "") + "  " + (x.date || "").slice(0, 16) + "  " + (x.msg || "");
        return "#" + x.number + " [" + x.state + "] " + (x.title || "");
      });
      say(kind + "：" + st.browseSubItems.length + " 条", "ok");
    } else say((r && r.error) || "读取失败", "err");
    render();
  }

  function viewBrowse() {
    var h = '<div class="gh-row">' +
      '<select class="gh-sel" id="ghBrowseRepo" style="max-width:330px">' +
      (st.repos.length
        ? '<option value="">（选一个仓库）</option>' + st.repos.map(function (r) {
            return '<option value="' + esc(r.full_name) + '"' +
              (r.full_name === st.browseRepo ? " selected" : "") + '>' +
              esc(r.full_name) + (r.private ? " 🔒" : "") + '</option>';
          }).join("")
        : '<option value="">（先到「仓库」页加载列表）</option>') +
      '</select>' +
      '<button type="button" class="gh-btn" data-act="browse-pull"' +
      (st.browseRepo ? "" : " disabled") + '>⬇ 拉取到当前项目</button>' +
      '</div>';

    if (!st.browseRepo) {
      return h + '<div class="gh-empty">选一个仓库，就能在这里看目录、读文件、翻分支/提交/Issue/PR。' +
        '<br>（在对话里说「看看我 GitHub 上那个仓库」我也能自己读）' +
        '<br><button type="button" class="gh-btn" data-act="browse-load" ' +
        'style="margin-top:10px">↻ 加载我的仓库</button></div>';
    }
    h += '<div class="gh-crumb"><b>' + esc(st.browseRepo) + '</b>' +
      (st.browsePath ? " / " + esc(st.browsePath) : "") +
      (st.browsePath ? ' · <a href="#" data-act="browse-up">↑ 上一层</a>' : '') + '</div>';
    if (st.browseBusy) return h + '<div class="gh-empty">读取中…</div>';

    if (st.browseFile) {
      return h + '<div class="gh-row"><button type="button" class="gh-btn" data-act="browse-close-file">← 返回目录</button>' +
        '<span class="gh-hint" style="margin:0">' + esc(st.browseFile.path) + ' · ' +
        (st.browseFile.lines || 0) + ' 行</span></div>' +
        '<pre class="gh-code gh-filebody">' + esc(st.browseFile.text || "") + '</pre>' +
        (st.browseFile.truncated ? '<div class="gh-hint">文件太大，只显示前 6 万字。</div>' : '');
    }

    h += st.browseItems.length
      ? st.browseItems.map(function (f) {
          return '<div class="gh-file">' +
            (f.type === "dir"
              ? '<a href="#" data-act="browse-dir" data-path="' + esc(f.path) + '">📁 ' + esc(f.name) + '</a>'
              : '<a href="#" data-act="browse-file" data-path="' + esc(f.path) + '">📄 ' + esc(f.name) + '</a>') +
            '<span>' + (f.type === "dir" ? "" : fmtSize(f.size)) + '</span></div>';
        }).join("")
      : '<div class="gh-empty">这个目录是空的</div>';

    h += '<div class="gh-row" style="margin-top:12px">' +
      [["branches", "分支"], ["commits", "提交"], ["issues", "Issue"], ["pulls", "PR"]]
        .map(function (x) {
          return '<button type="button" class="gh-btn' + (st.browseSub === x[0] ? " on" : "") +
            '" data-act="browse-sub" data-kind="' + x[0] + '">' + x[1] + '</button>';
        }).join("") + '</div>';
    if (st.browseSub) {
      h += st.browseSubBusy ? '<div class="gh-empty">读取中…</div>'
        : (st.browseSubItems.length
          ? st.browseSubItems.map(function (s) {
              return '<div class="gh-file"><span style="color:var(--text);font-size:12.5px">' +
                esc(s) + '</span></div>';
            }).join("")
          : '<div class="gh-empty">没有内容</div>');
    }
    return h;
  }

  function viewRelease() {
    var tags = (st.relTags || []).map(function (t) { return t.name; });
    (st.relReleases || []).forEach(function (r) {
      if (r.tag && tags.indexOf(r.tag) < 0) tags.push(r.tag);
    });
    var mode = st.relTagMode;
    var h = '<div class="gh-row"><span class="gh-lbl" style="margin:0">仓库</span>' +
      '<select class="gh-sel" id="ghRelRepo">' + repoOptions(st.relRepo) + '</select></div>';

    h += '<label class="gh-lbl">版本号（tag）</label>' +
      '<div class="gh-row">' +
      '<select class="gh-sel" id="ghRelTag" style="max-width:220px">' +
      '<option value="__new__"' + (mode === "__new__" || !mode ? " selected" : "") + '>＋ 新建版本号…</option>' +
      tags.map(function (t) {
        return '<option value="' + esc(t) + '"' + (mode === t ? " selected" : "") + '>' + esc(t) + '</option>';
      }).join("") + '</select>' +
      '<input class="gh-in" id="ghRelTagNew" type="text" placeholder="v1.0.0" value="' +
      esc(mode && mode !== "__new__" ? mode : st.relTagNew) + '" style="max-width:200px">' +
      '</div>' +
      '<div class="gh-hint">下拉选已有的 tag / Release；也可以直接输入一个新版本号（会自动建 tag）。</div>';

    h += '<label class="gh-lbl">标题</label><input class="gh-in" id="ghRelTitle" type="text" placeholder="留空就用版本号" value="' + esc(st.relTitle) + '">';
    h += '<label class="gh-lbl">说明（支持 Markdown）</label><textarea class="gh-ta" id="ghRelBody" placeholder="这次更新了什么…">' + esc(st.relBody) + '</textarea>';
    h += '<div class="gh-row" style="margin-top:10px">' +
      '<label class="gh-hint" style="margin:0"><input type="checkbox" id="ghRelDraft"' + (st.relDraft ? " checked" : "") + '> 草稿</label>' +
      '<label class="gh-hint" style="margin:0"><input type="checkbox" id="ghRelPre"' + (st.relPre ? " checked" : "") + '> 预发布</label>' +
      '</div>';
    h += '<label class="gh-lbl">要上传的文件（zip / exe / 任意，可留空只建 Release）</label>' +
      '<div class="gh-row"><input class="gh-in" id="ghRelFile" type="file" style="padding:6px">' +
      (st.relFile ? '<span class="gh-chip">' + esc(st.relFile.name) + ' · ' + fmtSize(st.relFile.size) + '</span>' : '') +
      '</div>';
    h += '<div class="gh-row" style="margin-top:10px">' +
      '<button type="button" class="gh-btn primary" data-act="release-publish"' + (st.busy ? " disabled" : "") + '>发布</button>' +
      '<button type="button" class="gh-btn" data-act="release-reload">刷新已有版本</button>' +
      '</div>';
    h += jobBox();

    h += '<div class="gh-lbl" style="margin-top:14px">已有 Release（' + (st.relReleases || []).length + '）</div>';
    h += (st.relReleases || []).length
      ? st.relReleases.map(function (r) {
          return '<div class="gh-card"><div class="gh-card-top">' +
            '<a class="gh-name" href="' + esc(r.url) + '" target="_blank">' + esc(r.tag) + '</a>' +
            (r.draft ? '<span class="gh-chip">草稿</span>' : '') +
            (r.pre ? '<span class="gh-chip">预发布</span>' : '') +
            '<span class="gh-chip">' + (r.assets || []).length + ' 附件</span>' +
            '<span style="flex:1"></span>' +
            '<button type="button" class="gh-btn" data-act="release-edit" data-id="' + esc(r.id) + '">改说明</button>' +
            '<button type="button" class="gh-btn danger" data-act="release-del" data-id="' + esc(r.id) + '" data-tag="' + esc(r.tag) + '">删除</button>' +
            '</div>' +
            ((r.assets || []).length ? '<div class="gh-desc">附件：' + (r.assets || []).map(function (a) { return esc(a.name); }).join("、") + '</div>' : '') +
            '<div class="gh-edit" id="ghEdit' + esc(r.id) + '" hidden>' +
            '<textarea class="gh-ta" id="ghEditTa' + esc(r.id) + '" placeholder="新的说明…"></textarea>' +
            '<div class="gh-row" style="margin-top:6px"><button type="button" class="gh-btn primary" data-act="release-save" data-id="' + esc(r.id) + '">保存</button></div>' +
            '</div></div>';
        }).join("")
      : '<div class="gh-empty">这个仓库还没有 Release</div>';
    return h;
  }

  function viewPush() {
    var h = '<div class="gh-row"><span class="gh-lbl" style="margin:0">推到仓库</span>' +
      '<select class="gh-sel" id="ghPushRepo">' + repoOptions(st.pushRepo) + '</select></div>' +
      '<div class="gh-row">' +
      '<input class="gh-in" id="ghPushBranch" type="text" placeholder="分支" value="' + esc(st.pushBranch || "main") + '" style="max-width:150px">' +
      '<input class="gh-in" id="ghPushProj" type="text" placeholder="项目名（留空＝开发台当前项目）" value="' + esc(st.pushProj) + '">' +
      '</div>' +
      '<label class="gh-lbl">提交说明</label>' +
      '<input class="gh-in" id="ghPushMsg" type="text" placeholder="这次改了什么" value="' + esc(st.pushMsg) + '">' +
      '<div class="gh-hint">认证用登录的 token，<b>不会写进 .git/config</b>，也不会出现在日志里。' +
      '目标仓库必须是已存在的空仓库或已有仓库（GitHub 上先建好）。</div>' +
      '<div class="gh-row" style="margin-top:10px">' +
      '<button type="button" class="gh-btn primary" data-act="push-run"' + (st.busy ? " disabled" : "") + '>提交并推送</button>' +
      '</div>' + jobBox();
    return h;
  }

  function viewPlugins() {
    var h = '<div class="gh-row">' +
      '<input class="gh-in" id="ghPluginQ" type="text" placeholder="搜 MCP 插件，如 数据库 / 天气 / browser" value="' + esc(st.pluginQ) + '">' +
      '<button type="button" class="gh-btn" data-act="plugin-search">搜索</button>' +
      '</div>' +
      '<div class="gh-hint">搜的是 GitHub + 内置清单里的 MCP 插件；点「接入」会装进 MCP 面板（装完就能被模型自动调用）。</div>';
    if (st.pluginLoading) return h + '<div class="gh-empty">搜索中…</div>';
    if (!st.plugins.length) return h + '<div class="gh-empty">还没搜。输入关键词点「搜索」。</div>';
    return h + st.plugins.map(function (p) {
      return '<div class="gh-card"><div class="gh-card-top">' +
        '<span class="gh-name">' + esc(p.name) + '</span>' +
        '<span class="gh-chip">' + esc(p.src === "github" ? "GitHub" : (p.runtime || "内置")) + '</span>' +
        (p.stars ? '<span class="gh-chip">★ ' + esc(p.stars) + '</span>' : '') +
        '</div><div class="gh-desc">' + esc(p.desc || "（没有描述）") + '</div>' +
        '<div class="gh-row" style="margin-top:8px">' +
        '<button type="button" class="gh-btn primary" data-act="plugin-install" data-key="' + esc(p.key) + '">接入</button>' +
        (p.url ? '<a class="gh-btn" href="' + esc(p.url) + '" target="_blank">打开仓库</a>' : '') +
        '</div></div>';
    }).join("");
  }

  // ------------------------------------------------------------ 交互
  function onInput(e) {
    var id = e.target && e.target.id;
    if (!id) return;
    if (id === "ghAccount") {
      st.account = e.target.value;
      if (st.errField) {
        st.errField = ""; st.errMsg = "";
        var errBox = document.getElementById("ghLoginErr");
        if (errBox) errBox.textContent = "";
        var bads = el ? el.querySelectorAll(".gh-in.bad") : [];
        for (var bi = 0; bi < bads.length; bi++) bads[bi].classList.remove("bad");
      }
    }
    else if (id === "ghRepoQ") st.repoQ = e.target.value;
    else if (id === "ghRelTagNew") { st.relTagNew = e.target.value; st.relTagMode = e.target.value; }
    else if (id === "ghRelTitle") st.relTitle = e.target.value;
    else if (id === "ghRelBody") st.relBody = e.target.value;
    else if (id === "ghPushBranch") st.pushBranch = e.target.value;
    else if (id === "ghPushMsg") st.pushMsg = e.target.value;
    else if (id === "ghPushProj") st.pushProj = e.target.value;
    else if (id === "ghPluginQ") st.pluginQ = e.target.value;
    else if (id === "ghBrowseRepo") loadBrowse(e.target.value, "");
  }

  function onChange(e) {
    var id = e.target && e.target.id;
    if (!id) return;
    if (id === "ghScope") { st.repoScope = e.target.value; st.repoQ = ""; st.repo = null; loadRepos(); }
    else if (id === "ghRelRepo") { st.relRepo = e.target.value; loadRelMeta(st.relRepo); }
    else if (id === "ghRelTag") {
      st.relTagMode = e.target.value;
      if (e.target.value !== "__new__") st.relTagNew = e.target.value;
      render();
    }
    else if (id === "ghRelDraft") st.relDraft = e.target.checked;
    else if (id === "ghRelPre") st.relPre = e.target.checked;
    else if (id === "ghRelFile") { st.relFile = (e.target.files || [])[0] || null; render(); }
    else if (id === "ghPushRepo") st.pushRepo = e.target.value;
  }

  async function onAct(e) {
    var t = e.target.closest("[data-act]");
    if (!t) return;
    var act = t.getAttribute("data-act");
    e.preventDefault();

    if (act === "close") { hide(); return; }
    if (act === "refresh") { await refreshStatus(); return; }
    if (act === "tab") {
      st.tab = t.getAttribute("data-tab"); st.job = null; render();
      // ★ 2026-11-29：以前这里要求 st.repos 已经加载好才自动打开仓库，
      //   用户点「浏览」时仓库列表还在路上 → 页面只有一句「先到仓库页加载列表」，
      //   看起来就是「浏览页没有显示」。现在改成：没有列表就自己拉，拉完自动打开第一个。
      if (st.tab === "browse") { await ensureBrowse(); }
      return;
    }

    if (act === "browse-load") { await ensureBrowse(); return; }

    if (act === "login-tab") { st.loginTab = t.getAttribute("data-t"); render(); return; }

    if (act === "pwd-eye") {
      var eyeVal = (document.getElementById("ghPassword") || {}).value || "";
      st.pwdShow = !st.pwdShow;
      render();
      var eyeInp = document.getElementById("ghPassword");
      if (eyeInp) { eyeInp.value = eyeVal; if (eyeInp.focus) eyeInp.focus(); }
      return;
    }

    if (act === "fill-last") {
      st.account = st.lastUser || "";
      st.errField = ""; st.errMsg = "";
      render();
      var lastInp = document.getElementById("ghPassword");
      if (lastInp && lastInp.focus) lastInp.focus();
      return;
    }

    if (act === "use-owner") {
      if (!st.owner) return;
      st.account = st.owner; st.errField = ""; st.errMsg = "";
      render();
      var b2 = document.querySelector('[data-act="login-submit"]');
      if (b2 && b2.click) b2.click();
      return;
    }

    if (act === "open-token-page") {
      var tkUrl = st.helpUrl ||
        "https://github.com/settings/tokens/new?scopes=repo,read:user,user:email&description=hardwordy-github";
      var w = null;
      try { w = window.open(tkUrl, "_blank"); } catch (e) { w = null; }
      if (!w) {
        say("浏览器拦了新窗口，请手动打开这个地址：" + tkUrl, "err");
        return;
      }
      say("已在新标签打开 GitHub：权限已勾好，点底部 Generate token，复制后粘回密码栏");
      return;
    }

    if (act === "login-submit") {
      var accInp = document.getElementById("ghAccount");
      var pwdInp = document.getElementById("ghPassword");
      var accV = (accInp ? accInp.value : (st.account || "")).trim();
      var pwdV = pwdInp ? pwdInp.value.trim() : "";
      st.account = accV;
      if (!pwdV) {
        st.errField = "password"; st.errMsg = "请填密码 / Personal Access Token";
        render(); focusEl("ghPassword"); return;
      }
      st.busy = true; st.errField = ""; st.errMsg = ""; st.pwdCache = pwdV;
      render(); say("正在向 GitHub 校验账号…");
      var lr2 = await post("/api/github/login", { account: accV, password: pwdV });
      st.busy = false;
      if (!lr2 || !lr2.ok) {
        st.errField = (lr2 && lr2.field) || "";
        st.errMsg = (lr2 && lr2.error) || "登录失败";
        if (lr2 && lr2.help_url) st.helpUrl = lr2.help_url;
        st.owner = (lr2 && lr2.owner) || "";
        say(st.errMsg, "err");
        render();
        focusEl(st.errField === "account" ? "ghAccount" : "ghPassword");
        return;
      }
      st.logged = true;
      st.user = lr2.user || null;
      st.lastUser = (lr2.user || {}).login || accV;
      st.errField = ""; st.errMsg = ""; st.pwdCache = "";
      await refreshStatus();
      say("登录成功：@" + (((lr2.user || {}).login) || accV), "ok");
      render();
      return;
    }

    if (act === "logout") {
      if (!window.confirm("退出登录会删掉本机保存的 token，确定？")) return;
      st.busy = true; render();
      var lr = await post("/api/github/logout", {});
      st.busy = false;
      if (!lr || !lr.ok) { say((lr && lr.error) || "登出失败", "err"); render(); return; }
      if (lr.still_env) {
        // 本机保存的 token 已删，但环境变量还在、仍算登录 —— 别假装登出成功
        say(lr.warning || "环境变量 GITHUB_TOKEN 还在，仍处于登录状态", "err");
        await refreshStatus();
        return;
      }
      stopDevicePoll();
      st.device = null; st.logged = false; st.user = null;
      st.repo = null; st.repos = []; st.repoQ = ""; st.repoLoading = false;
      st.relRepo = ""; st.relTagMode = ""; st.relTagNew = ""; st.relReleases = [];
      st.pushRepo = ""; st.job = null; st.tab = "repos"; st.loginTab = "device";
      st.errField = ""; st.errMsg = ""; st.pwdShow = false; st.pwdCache = "";
      if (lr.warning) say(lr.warning, "err");
      else say("已退出登录" + (lr.last_user ? "（@" + lr.last_user + "）" : "") +
               "，本机 token 已删除", "ok");
      render();
      return;
    }

    if (act === "device-start") {
      var cid = (document.getElementById("ghClientId") || {}).value || "";
      st.busy = true; render(); say("正在向 GitHub 申请设备码…");
      var d = await post("/api/github/device/start", { client_id: cid });
      st.busy = false;
      if (!d || !d.ok) { say((d && d.error) || "申请失败", "err"); render(); return; }
      st.device = d; st.clientId = d.client_id || cid;
      try { await navigator.clipboard.writeText(d.user_code); } catch (e) {}
      say("设备码 " + d.user_code + " 已复制，正在打开浏览器…（" + Math.round((d.expires_in || 900) / 60) + " 分钟内有效）", "ok");
      render();
      try { window.open(d.verification_uri || "https://github.com/login/device", "_blank"); } catch (e) {}
      startDevicePoll();
      return;
    }

    if (act === "open-oauth-new") {
      try { window.open("https://github.com/settings/applications/new", "_blank"); } catch (e) {}
      say("已打开创建页：记得勾 Enable Device Flow，注册后复制 Client ID", "ok");
      return;
    }

    if (act === "device-copy") {
      if (st.device && st.device.user_code) {
        try { await navigator.clipboard.writeText(st.device.user_code); say("已复制：" + st.device.user_code, "ok"); }
        catch (err) { say("复制失败，手动抄一下：" + st.device.user_code, "err"); }
      }
      return;
    }

    if (act === "device-cancel") {
      stopDevicePoll(); st.device = null; say("已取消"); render(); return;
    }

    if (act === "browse-open") { await loadBrowse(t.getAttribute("data-full"), ""); return; }
    if (act === "browse-dir") { await loadBrowse(st.browseRepo, t.getAttribute("data-path")); return; }
    if (act === "browse-file") { await openBrowseFile(t.getAttribute("data-path")); return; }
    if (act === "browse-close-file") { st.browseFile = null; render(); return; }
    if (act === "browse-up") {
      var bp = (st.browsePath || "").split("/").filter(Boolean);
      bp.pop();
      await loadBrowse(st.browseRepo, bp.join("/"));
      return;
    }
    if (act === "browse-sub") { await loadBrowseSub(t.getAttribute("data-kind")); return; }
    if (act === "browse-pull") {
      if (!st.browseRepo) return;
      t.disabled = true;
      say("正在把 " + st.browseRepo + " 拉到当前项目（本地改动会先自动暂存）…");
      var pr = await post("/api/github/pull", { repo: st.browseRepo });
      t.disabled = false;
      if (!pr || !pr.ok) {
        say("拉取失败：" + ((pr && pr.error) || "未知错误"), "err"); render(); return;
      }
      say("已拉进项目「" + pr.project + "」（分支 " + pr.branch + "）：" +
        ((pr.logs || []).slice(-1)[0] || "完成"), "ok");
      render();
      return;
    }

    if (act === "repo-search") { await loadRepos(); return; }
    if (act === "repo-open") { await openRepo(t.getAttribute("data-full")); return; }
    if (act === "repo-back") { st.repo = null; render(); return; }
    if (act === "repo-dir") { await browsePath(t.getAttribute("data-path")); return; }

    if (act === "release-reload") { await loadRelMeta(st.relRepo); say("已刷新", "ok"); return; }

    if (act === "release-publish") {
      var repo = st.relRepo || (document.getElementById("ghRelRepo") || {}).value;
      if (!repo) { say("先选一个仓库（到「仓库」页加载列表）", "err"); return; }
      var sel = (document.getElementById("ghRelTag") || {}).value || "";
      var tag = sel === "__new__" ? (st.relTagNew || "").trim() : sel;
      if (!tag) { say("版本号不能为空（例如 v1.0.0）", "err"); return; }
      st.busy = true; render(); say("准备发布 " + tag + "…");
      var tid = "";
      if (st.relFile) {
        say("正在把文件传到本机（" + fmtSize(st.relFile.size) + "）…");
        var up = await uploadLocal(st.relFile, function (p) {
          say("传到本机 " + Math.round(p * 100) + "%…");
        });
        if (!up || !up.ok) { st.busy = false; say((up && up.error) || "文件传输失败", "err"); render(); return; }
        tid = up.tmp;
      }
      var pr = await post("/api/github/release/publish", {
        repo: repo, tag: tag,
        name: (st.relTitle || "").trim(), body: st.relBody || "",
        draft: !!st.relDraft, prerelease: !!st.relPre,
        tmp: tid, reuse: true
      });
      if (!pr || !pr.ok) { st.busy = false; say((pr && pr.error) || "发布失败", "err"); render(); return; }
      try {
        var done = await pollJob(pr.job, function (j) { st.job = j; render(); });
        st.busy = false;
        if (done.ok) { say("发布成功：" + tag + (done.result && done.result.asset ? "（含附件 " + done.result.asset + "）" : ""), "ok"); await loadRelMeta(repo); }
        else say(done.error || "发布失败", "err");
      } catch (err) { st.busy = false; say(String(err.message || err), "err"); }
      render();
      return;
    }

    if (act === "release-edit") {
      var box = document.getElementById("ghEdit" + t.getAttribute("data-id"));
      if (box) box.hidden = !box.hidden;
      return;
    }

    if (act === "release-save") {
      var rid = t.getAttribute("data-id");
      var ta = document.getElementById("ghEditTa" + rid);
      var txt = ta ? ta.value : "";
      var rr = await post("/api/github/release/update", {
        repo: st.relRepo, id: rid, patch: { body: txt }
      });
      if (rr && rr.ok) { say("说明已更新", "ok"); await loadRelMeta(st.relRepo); }
      else say((rr && rr.error) || "更新失败", "err");
      return;
    }

    if (act === "release-del") {
      var tag2 = t.getAttribute("data-tag");
      if (!window.confirm("删除 Release " + tag2 + "？（只删发布记录，tag 和代码会保留）")) return;
      var dr = await post("/api/github/release/delete", {
        repo: st.relRepo, id: t.getAttribute("data-id")
      });
      if (dr && dr.ok) { say("已删除 " + tag2, "ok"); await loadRelMeta(st.relRepo); }
      else say((dr && dr.error) || "删除失败", "err");
      return;
    }

    if (act === "push-run") {
      var prepo = st.pushRepo || (document.getElementById("ghPushRepo") || {}).value;
      if (!prepo) { say("先选一个仓库", "err"); return; }
      st.busy = true; render(); say("正在推送…");
      var pu = await post("/api/github/push", {
        repo: prepo, branch: st.pushBranch || "main",
        message: st.pushMsg || "", project: st.pushProj || ""
      });
      if (!pu || !pu.ok) { st.busy = false; say((pu && pu.error) || "推送失败", "err"); render(); return; }
      try {
        var pd = await pollJob(pu.job, function (j) { st.job = j; render(); });
        st.busy = false;
        say(pd.ok ? ("推送成功：" + prepo + " · 分支 " + (pd.result && pd.result.branch)) : (pd.error || "推送失败"), pd.ok ? "ok" : "err");
      } catch (err) { st.busy = false; say(String(err.message || err), "err"); }
      render();
      return;
    }

    if (act === "plugin-search") { await loadPlugins(); return; }
    if (act === "plugin-install") {
      var key = t.getAttribute("data-key");
      t.disabled = true; say("正在接入 " + key + "（首次要下依赖，可能要几十秒）…");
      var ir = await post("/api/mcp/install", { key: key, params: {} });
      if (!ir || !ir.ok) { t.disabled = false; say((ir && ir.error) || "接入失败", "err"); return; }
      try {
        var ij = await pollMcpJob(ir.job, function (j) {
          say("接入中 " + (j.percent || 0) + "% · " + (j.stage || ""));
        });
        if (ij.ok) say("接入成功：" + (ij.result && ij.result.name || key) +
          "（" + ((ij.result && ij.result.count) || 0) + " 个工具）", "ok");
        else say(ij.error || "接入失败", "err");
      } catch (err) { say(String(err.message || err), "err"); }
      t.disabled = false;
      return;
    }
  }

  function startDevicePoll() {
    stopDevicePoll();
    var d = st.device;
    if (!d) return;
    var iv = Math.max(5, Number(d.interval || 5)) * 1000;
    st.devTimer = setInterval(async function () {
      var r = await post("/api/github/device/poll", {
        client_id: d.client_id || st.clientId, device_code: d.device_code
      });
      var hint = document.getElementById("ghDevHint");
      if (!r) return;
      if (r.state === "pending") { if (hint) hint.textContent = "还没授权，继续等…"; return; }
      if (r.state === "slow_down") {
        if (hint) hint.textContent = "GitHub 要求放慢轮询，稍等…";
        return;
      }
      if (r.state === "ok") {
        stopDevicePoll(); st.device = null;
        say("登录成功：" + ((r.user || {}).login || ""), "ok");
        await refreshStatus();
        return;
      }
      stopDevicePoll();
      if (hint) hint.textContent = "失败：" + (r.error || "未知错误");
      say(r.error || "设备码登录失败", "err");
    }, iv);
  }

  function stopDevicePoll() {
    if (st.devTimer) { clearInterval(st.devTimer); st.devTimer = null; }
  }

  function uploadLocal(file, onProg) {
    return new Promise(function (res) {
      try {
        var fd = new FormData();
        fd.append("file", file, file.name);
        var xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/github/upload");
        xhr.upload.onprogress = function (e) {
          if (e.lengthComputable && onProg) onProg(e.loaded / Math.max(1, e.total));
        };
        xhr.onload = function () {
          try { res(JSON.parse(xhr.responseText)); }
          catch (e) { res({ ok: false, error: "本机返回无法解析" }); }
        };
        xhr.onerror = function () { res({ ok: false, error: "传到本机失败" }); };
        xhr.send(fd);
      } catch (e) { res({ ok: false, error: String(e && e.message || e) }); }
    });
  }

  async function pollMcpJob(jid, onTick) {
    for (var i = 0; i < 900; i++) {
      // ⚠️ 参数名必须是 sid：后端 /api/mcp/job 读的是 sid（github.js 之前写 job，
      //    后端收到空串 → 永远「没有这个任务（可能已过期）」，接入 100% 失败）
      var r = await get("/api/mcp/job?sid=" + encodeURIComponent(jid));
      if (!r || !r.ok) throw new Error((r && r.error) || "读任务失败");
      var j = r.job || {};
      if (onTick) onTick(j);
      if (j.done) return j;
      await sleep(800);
    }
    throw new Error("接入超时");
  }

  // 供 mcp.js 调用
  window.__ghPanel = { open: open, close: hide };
})();
