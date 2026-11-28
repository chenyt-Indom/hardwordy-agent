/* =====================================================================
   MCP 插件面板 —— 2026-11-28
     · 顶栏「⋯ 更多」里的「🔌 MCP」点开这个弹层；
     · 列出已配置的 MCP 服务器：类型 / 工具数 / 连接状态；
     · 支持 添加 / 编辑 / 测试连接 / 启停 / 删除 / 从 GitHub 链接导入。
   ⚠️ 刻意做成**独立文件**，只复用已有的 .confirm-layer / .confirm-box 外壳，
      不往 app.js 和 style.css 里塞东西 —— 页面骨架一点没动。
   ===================================================================== */
(function () {
  const btn = document.getElementById("mcpBtn");
  if (!btn) return;

  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  async function api(url, body) {
    const opt = body === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    };
    try {
      const r = await fetch(url, opt);
      return await r.json();
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  }

  let el = null;
  let servers = [];
  let view = "list";      // list | edit | import
  let editing = null;     // 正在编辑的服务器（新建时为 {}）
  let msg = "";
  let msgKind = "";
  let busy = false;

  function style() {
    if (document.getElementById("mcpStyle")) return;
    const s = document.createElement("style");
    s.id = "mcpStyle";
    s.textContent = [
      ".mcp-box{width:min(760px,94vw)}",
      ".mcp-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px}",
      ".mcp-title{font-size:16px;font-weight:600;color:#f0b429}",
      ".mcp-head-acts{display:flex;gap:6px;flex-wrap:wrap}",
      ".mcp-msg{font-size:12.5px;line-height:1.5;margin:6px 0;min-height:16px}",
      ".mcp-msg.err{color:#ff8a8a}.mcp-msg.ok{color:#5fd18b}.mcp-msg.info{color:#9fb3c8}",
      ".mcp-row{display:flex;align-items:center;gap:10px;padding:9px 4px;border-bottom:1px solid var(--border)}",
      ".mcp-row:last-child{border-bottom:none}",
      ".mcp-name{font-size:13.5px;font-weight:600;color:var(--text)}",
      ".mcp-meta{font-size:12px;color:#9fb3c8;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
      ".mcp-tag{font-size:11px;padding:1px 6px;border-radius:6px;background:#1d2530;color:#9fb3c8;margin-left:6px;font-weight:400}",
      ".mcp-tag.on{background:#173d2a;color:#5fd18b}.mcp-tag.off{background:#3a1d1d;color:#ff8a8a}",
      ".mcp-acts{display:flex;gap:5px;flex-shrink:0}",
      ".mcp-form{display:flex;flex-direction:column;gap:8px;margin-top:6px}",
      ".mcp-form label{font-size:12.5px;color:#9fb3c8}",
      ".mcp-form input,.mcp-form select,.mcp-form textarea{width:100%;box-sizing:border-box;padding:7px 9px;border-radius:8px;border:1px solid var(--border);background:#0b0e13;color:var(--text);font-size:13px;font-family:inherit}",
      ".mcp-form textarea{min-height:64px;resize:vertical;font-family:Consolas,Menlo,monospace;font-size:12.5px}",
      ".mcp-foot{display:flex;gap:8px;margin-top:12px}",
      ".mcp-empty{font-size:13px;color:#9fb3c8;padding:18px 4px;line-height:1.7}"
    ].join("");
    document.head.appendChild(s);
  }

  function layer() {
    if (el) return el;
    style();
    el = document.createElement("div");
    el.className = "confirm-layer";
    el.innerHTML =
      '<div class="confirm-box mcp-box">' +
        '<div class="mcp-head">' +
          '<span class="mcp-title">🔌 MCP 插件</span>' +
          '<span class="mcp-head-acts">' +
            '<button type="button" class="btn sm" data-act="add">＋ 添加</button>' +
            '<button type="button" class="btn sm ghost" data-act="import">从链接导入</button>' +
            '<button type="button" class="btn sm ghost" data-act="reload">刷新</button>' +
            '<button type="button" class="btn sm ghost" data-act="close">关闭</button>' +
          '</span>' +
        '</div>' +
        '<div class="mcp-msg"></div>' +
        '<div class="mcp-body"></div>' +
      '</div>';
    document.body.appendChild(el);
    el.addEventListener("click", (e) => { if (e.target === el) hide(); });
    el.querySelector(".mcp-box").addEventListener("click", onAct);
    return el;
  }

  function hide() {
    if (el) el.style.display = "none";
  }

  function show() {
    layer().style.display = "";
    render();
  }

  function say(t, kind) {
    msg = t || "";
    msgKind = kind || "";
    render();
  }

  // ---------------------------------------------------------------- 视图
  function render() {
    if (!el) return;
    el.querySelector(".mcp-msg").className = "mcp-msg " + (msgKind || "");
    el.querySelector(".mcp-msg").textContent = msg;
    const body = el.querySelector(".mcp-body");
    if (view === "edit") body.innerHTML = formHtml();
    else if (view === "import") body.innerHTML = importHtml();
    else body.innerHTML = listHtml();
  }

  function listHtml() {
    if (!servers.length) {
      return '<div class="mcp-empty">还没有配置任何 MCP 服务器。<br>' +
        '· 点「＋ 添加」手动填一条（命令 + 参数，或远程 URL）；<br>' +
        '· 或者点「从链接导入」，贴一个 GitHub 仓库地址，我会从 README 里把配置抠出来。<br><br>' +
        '配好之后，你在对话里正常提要求就行 —— 我会自动挑相关的插件工具来用，' +
        '不用你点名。</div>';
    }
    return servers.map((s) => {
      const tag = s.transport === "http" ? "http" : "stdio";
      const st = s.enabled
        ? '<span class="mcp-tag on">启用</span>'
        : '<span class="mcp-tag off">停用</span>';
      const conn = s.connected ? "已连接" : "未连接";
      const cmd = s.transport === "http"
        ? (s.url || "")
        : ([s.command].concat(s.args || []).join(" "));
      return '<div class="mcp-row">' +
        '<div class="mcp-name">' + esc(s.name) +
          '<span class="mcp-tag">' + tag + '</span>' + st + '</div>' +
        '<div class="mcp-meta" title="' + esc(cmd) + '">' +
          esc(s.tool_count) + ' 个工具 · ' + conn + ' · ' + esc(cmd) + '</div>' +
        '<div class="mcp-acts">' +
          '<button type="button" class="btn sm ghost" data-act="test" data-id="' + esc(s.id) + '">测试</button>' +
          '<button type="button" class="btn sm ghost" data-act="edit" data-id="' + esc(s.id) + '">编辑</button>' +
          '<button type="button" class="btn sm ghost" data-act="toggle" data-id="' + esc(s.id) + '" data-on="' + (s.enabled ? "0" : "1") + '">' +
            (s.enabled ? "停用" : "启用") + '</button>' +
          '<button type="button" class="btn sm ghost" data-act="del" data-id="' + esc(s.id) + '">删除</button>' +
        '</div></div>';
    }).join("");
  }

  function formHtml() {
    const d = editing || {};
    const isHttp = (d.transport || "stdio") === "http";
    const args = (d.args || []).join("\n");
    const env = Object.keys(d.env || {}).map((k) => k + "=" + d.env[k]).join("\n");
    return '<div class="mcp-form">' +
      '<label>名称（随便起，用来区分）</label>' +
      '<input id="mcpFName" value="' + esc(d.name || "") + '" placeholder="GitHub">' +
      '<label>类型</label>' +
      '<select id="mcpFTrans">' +
        '<option value="stdio"' + (isHttp ? "" : " selected") + '>stdio（本机命令，如 npx / python）</option>' +
        '<option value="http"' + (isHttp ? " selected" : "") + '>http（远程地址）</option>' +
      '</select>' +
      '<div id="mcpFStdioBox"' + (isHttp ? ' hidden' : '') + '>' +
        '<label>命令（要在 PATH 里；Windows 上 npx 会自动找 npx.cmd）</label>' +
        '<input id="mcpFCmd" value="' + esc(d.command || "") + '" placeholder="npx">' +
        '<label>参数（每行一个）</label>' +
        '<textarea id="mcpFArgs" placeholder="-y&#10;@modelcontextprotocol/server-github">' + esc(args) + '</textarea>' +
        '<label>环境变量（每行 KEY=VALUE，比如密钥；只存本机）</label>' +
        '<textarea id="mcpFEnv">' + esc(env) + '</textarea>' +
      '</div>' +
      '<div id="mcpFHttpBox"' + (isHttp ? '' : ' hidden') + '>' +
        '<label>URL</label>' +
        '<input id="mcpFUrl" value="' + esc(d.url || "") + '" placeholder="https://example.com/mcp">' +
      '</div>' +
      '<label>超时（秒）</label>' +
      '<input id="mcpFTimeout" type="number" min="5" max="600" value="' + esc(d.timeout || 30) + '">' +
      '<div class="mcp-foot">' +
        '<button type="button" class="btn sm" data-act="save"' + (busy ? " disabled" : "") + '>' +
          (busy ? "保存并测试中…" : "保存并测试") + '</button>' +
        '<button type="button" class="btn sm ghost" data-act="back">返回</button>' +
      '</div></div>';
  }

  function importHtml() {
    return '<div class="mcp-form">' +
      '<label>贴一个 GitHub 仓库 / 文件链接（也可以贴 README 地址）</label>' +
      '<input id="mcpFUrl2" placeholder="https://github.com/owner/repo">' +
      '<div class="mcp-foot">' +
        '<button type="button" class="btn sm" data-act="doimport"' + (busy ? " disabled" : "") + '>' +
          (busy ? "抓取中…" : "抓取配置") + '</button>' +
        '<button type="button" class="btn sm ghost" data-act="back">返回</button>' +
      '</div>' +
      '<div class="mcp-empty" style="padding-top:8px">只从 README 里的 mcpServers 配置块提取，' +
      '抠不到就如实告诉你没找到 —— 不会瞎猜一条命令给你（猜错会执行到别的东西）。</div>' +
      '</div>';
  }

  // ---------------------------------------------------------------- 动作
  async function refresh() {
    const r = await api("/api/mcp/status");
    if (r && r.ok) {
      servers = r.servers || [];
    } else {
      servers = [];
      msg = (r && r.error) || "读取失败";
      msgKind = "err";
    }
    render();
  }

  function readForm() {
    const g = (id) => (el.querySelector(id) || {}).value || "";
    const trans = g("#mcpFTrans") || "stdio";
    const body = {
      name: g("#mcpFName").trim(),
      transport: trans,
      timeout: parseInt(g("#mcpFTimeout"), 10) || 30
    };
    if (editing && editing.id) body.id = editing.id;
    if (trans === "http") {
      body.url = g("#mcpFUrl").trim();
    } else {
      body.command = g("#mcpFCmd").trim();
      body.args = g("#mcpFArgs").split("\n").map((s) => s.trim()).filter(Boolean);
      const env = {};
      g("#mcpFEnv").split("\n").forEach((line) => {
        const i = line.indexOf("=");
        if (i > 0) env[line.slice(0, i).trim()] = line.slice(i + 1).trim();
      });
      body.env = env;
    }
    return body;
  }

  async function onAct(e) {
    const t = e.target.closest("[data-act]");
    if (!t) return;
    const act = t.getAttribute("data-act");
    const id = t.getAttribute("data-id") || "";
    if (act === "close") return hide();
    if (act === "reload") { msg = ""; return refresh(); }
    if (act === "add") { editing = { transport: "stdio", timeout: 30 }; view = "edit"; msg = ""; return render(); }
    if (act === "import") { view = "import"; msg = ""; return render(); }
    if (act === "back") { view = "list"; msg = ""; return render(); }

    if (act === "edit") {
      const s = servers.find((x) => x.id === id);
      editing = s ? JSON.parse(JSON.stringify(s)) : {};
      view = "edit"; msg = ""; return render();
    }

    if (act === "toggle") {
      busy = true; msg = "切换中…"; msgKind = "info"; render();
      const on = t.getAttribute("data-on") === "1";
      const r = await api("/api/mcp/toggle", { id: id, enabled: on });
      busy = false;
      msg = r.ok ? (on ? "已启用" : "已停用") : (r.error || "操作失败");
      msgKind = r.ok ? "ok" : "err";
      await refresh();
      return;
    }

    if (act === "del") {
      if (!confirm("删除这个 MCP 服务器？它的工具会从模型那里消失（配置也会删掉）。")) return;
      busy = true; msg = "删除中…"; msgKind = "info"; render();
      const r = await api("/api/mcp/delete", { id: id });
      busy = false;
      msg = r.ok ? "已删除" : (r.error || "删除失败");
      msgKind = r.ok ? "ok" : "err";
      await refresh();
      return;
    }

    if (act === "test") {
      busy = true; msg = "连接测试中（stdio 首次启动可能要几秒）…"; msgKind = "info"; render();
      const r = await api("/api/mcp/test", { id: id });
      busy = false;
      if (r.ok) {
        msg = "连接成功，发现 " + r.count + " 个工具：" +
          (r.tools || []).slice(0, 6).map((x) => x.name).join("、") +
          ((r.tools || []).length > 6 ? " …" : "");
        msgKind = "ok";
      } else {
        msg = "连接失败：" + (r.error || "未知原因");
        msgKind = "err";
      }
      await refresh();
      return;
    }

    if (act === "save") {
      const body = readForm();
      if (!body.name) return say("先给这个服务器起个名字", "err");
      if (body.transport === "http" && !body.url) return say("http 类型要填 URL", "err");
      if (body.transport === "stdio" && !body.command) return say("stdio 类型要填命令", "err");
      busy = true; say("保存并测试中…", "info");
      const r = await api("/api/mcp/save", body);
      if (!r.ok) { busy = false; return say("保存失败：" + (r.error || ""), "err"); }
      const t = await api("/api/mcp/test", { id: r.server.id });
      busy = false;
      if (t.ok) {
        msg = "已保存，连接成功，发现 " + t.count + " 个工具";
        msgKind = "ok";
        view = "list";
      } else {
        msg = "已保存，但连接失败：" + (t.error || "");
        msgKind = "err";
        editing = r.server;
        view = "edit";
      }
      await refresh();
      return;
    }

    if (act === "doimport") {
      const url = ((el.querySelector("#mcpFUrl2") || {}).value || "").trim();
      if (!url) return say("先贴一个链接", "err");
      busy = true; say("抓取中…", "info");
      const r = await api("/api/mcp/from_url", { url: url });
      busy = false;
      if (!r.ok) return say(r.error || "抓取失败", "err");
      const f = (r.found || [])[0];
      if (!f) return say("没提取到配置", "err");
      editing = Object.assign({ timeout: 30 }, f);
      view = "edit";
      say("从 README 提取到了配置，确认无误后点「保存并测试」。", "ok");
      return;
    }
  }

  // 类型切换时显隐对应的输入区（用事件委托，重建 DOM 也不用重新绑）
  if (el) el.addEventListener("change", () => {});

  btn.addEventListener("click", async () => {
    show();
    await refresh();
  });

  document.addEventListener("change", (e) => {
    if (!el || e.target.id !== "mcpFTrans") return;
    const isHttp = e.target.value === "http";
    const a = el.querySelector("#mcpFStdioBox");
    const b = el.querySelector("#mcpFHttpBox");
    if (a) a.hidden = isHttp;
    if (b) b.hidden = !isHttp;
  });
})();
