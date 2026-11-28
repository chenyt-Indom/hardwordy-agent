/* 启动自检前端（用户 2026-11-29 要求）
 *
 * 三件事：
 *   ① 顶栏状态灯：绿=全部接通 / 黄=非关键项失败 / 红=关键项（MCP·向量·模型）失败
 *   ② 每次启动在消息区推一条卡片：通不通、耗时、两项召回率
 *   ③ 失败时卡片里给「一键重连」（后端会丢掉 MCP 连接 + 重探向量再跑一遍）
 *
 * 刻意独立成一个文件、不碰 app.js 的内部函数：它只读 #bootPill 和 #messages，
 * 不新增布局骨架（顶栏加一个小 pill、消息区追加 div.msg.bot）。
 */
(function () {
  "use strict";

  var API_LATEST = "/api/bootcheck/latest";
  var API_RUN = "/api/bootcheck/run";
  var API_RE = "/api/bootcheck/reconnect";
  var LS_SHOWN = "bootcheck_shown_boot";   // 记住已推过卡的 boot_id（刷新不重复推）
  var timer = null;
  var busy = false;
  var lastReport = null;

  function $(id) { return document.getElementById(id); }

  function tone(status) {
    if (status === "green") { return "ok"; }
    if (status === "yellow") { return "warn"; }
    if (status === "red") { return "bad"; }
    return "idle";
  }

  function pct(v) {
    return (typeof v === "number") ? Math.round(v * 100) + "%" : "—";
  }

  function setPill(status, text, title) {
    var dot = $("bootDot");
    var tx = $("bootPillText");
    var pill = $("bootPill");
    if (dot) {
      dot.className = "boot-dot " + tone(status);
    }
    if (tx) { tx.textContent = text; }
    if (pill && title) { pill.title = title; }
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text != null) { e.textContent = text; }
    return e;
  }

  /* 召回率一行：三项分开报，别混成一个数 */
  function recallLine(rec) {
    if (!rec || rec.error) { return "召回率：未测到" + (rec && rec.error ? "（" + rec.error + "）" : ""); }
    var parts = [];
    var m = rec.mcp || {};
    if (typeof m.rate === "number") {
      parts.push("MCP 工具 " + pct(m.rate) + "（" + m.hit + "/" + m.n + "）");
    } else if (m.note) {
      parts.push("MCP 工具：跳过");
    }
    var sk = rec.skill || {};
    if (typeof sk.rate === "number") {
      parts.push("技能 " + pct(sk.rate) + "（" + sk.hit + "/" + sk.n + "）");
    }
    var kb = rec.kb || {};
    if (typeof kb.rate === "number") {
      parts.push("知识库 " + pct(kb.rate) + "（" + kb.hit + "/" + kb.n + "，代理指标）");
    }
    return "召回率：" + parts.join(" · ") + (rec.cached ? "（缓存）" : "");
  }

  function buildCard(rep) {
    var box = el("div", "bc-card " + tone(rep.status));
    var head = el("div", "bc-head");
    head.appendChild(el("span", "bc-ico",
      rep.status === "green" ? "✅" : (rep.status === "yellow" ? "⚠️" : "❌")));
    head.appendChild(el("b", null, "启动自检 " + (rep.summary || "")));
    head.appendChild(el("span", "bc-sub",
      "· " + ((rep.elapsed_ms || 0) / 1000).toFixed(1) + "s · " + (rep.at || "")));
    box.appendChild(head);

    (rep.checks || []).forEach(function (c) {
      var row = el("div", "bc-row");
      row.appendChild(el("span", "bc-k",
        c.ok ? (c.level === "skip" ? "○" : "✓") : "✕"));
      row.appendChild(el("span", "bc-name", c.name || c.id));
      row.appendChild(el("span", "bc-v", (c.detail || "") +
        (c.ms != null ? "（" + c.ms + "ms" + (c.retried ? "·重试后" : "") + "）" : "")));
      box.appendChild(row);
    });

    box.appendChild(el("div", "bc-recall", recallLine(rep.recall)));

    var acts = el("div", "bc-acts");
    var b1 = el("button", "bc-btn", "重新自检");
    b1.onclick = function () { fire(API_RUN); };
    acts.appendChild(b1);
    if (rep.status !== "green") {
      var b2 = el("button", "bc-btn primary", "一键重连");
      b2.onclick = function () { reconnect(b2); };
      acts.appendChild(b2);
    }
    box.appendChild(acts);
    return box;
  }

  function appendToChat(rep) {
    var host = $("messages");
    if (!host) { return false; }
    var wrap = el("div", "msg bot");
    var bubble = el("div", "bubble");
    bubble.appendChild(buildCard(rep));
    wrap.appendChild(bubble);
    host.appendChild(wrap);
    try { host.scrollTop = host.scrollHeight; } catch (e) { /* 忽略 */ }
    return true;
  }

  function fire(url) {
    if (busy) { return; }
    busy = true;
    setPill("running", "自检中…", "正在重跑启动自检…");
    fetch(url, { method: "POST" })
      .then(function (r) { return r.json(); })
      .then(function () { busy = false; poll(true); })
      .catch(function () { busy = false; setPill("idle", "自检失败", "请求失败，点一下重试"); });
  }

  function reconnect(btn) {
    if (busy) { return; }
    busy = true;
    btn.disabled = true;
    btn.textContent = "重连中…";
    setPill("running", "重连中…", "正在丢掉旧连接、重新握手…");
    fetch(API_RE, { method: "POST" })
      .then(function (r) { return r.json(); })
      .then(function (rep) {
        busy = false;
        render(rep, true);
      })
      .catch(function () {
        busy = false;
        btn.disabled = false;
        btn.textContent = "一键重连";
        setPill("idle", "重连失败", "请求失败，稍后再试");
      });
  }

  /* showCard=true 时无条件推卡（手动重跑/重连的结果要让用户看到） */
  function render(rep, showCard) {
    lastReport = rep;
    if (!rep) {
      setPill("idle", "自检中…", "启动自检还没出结果");
      return;
    }
    var toneKey = rep.status;
    var text = rep.status === "green" ? "依赖全通"
      : (rep.status === "yellow" ? "依赖告警" : "依赖未通");
    var title = "启动自检：" + (rep.summary || "") + " · " + (rep.at || "") +
      "（悬停看明细，点击重跑）";
    setPill(toneKey, text, title);

    var key = String(rep.boot_id || rep.at || "");
    var shown = "";
    try { shown = localStorage.getItem(LS_SHOWN) || ""; } catch (e) { /* 忽略 */ }
    if (showCard || (key && key !== shown)) {
      if (appendToChat(rep)) {
        try { localStorage.setItem(LS_SHOWN, key); } catch (e) { /* 忽略 */ }
      }
    }
  }

  function poll(forceCard) {
    if (timer) { clearTimeout(timer); timer = null; }
    fetch(API_LATEST).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || !d.ok) {
        /* 后端还没重启到带 /api/bootcheck 的版本时就是这个分支 —— 别装作正常 */
        setPill("idle", "待重启", "自检接口还没就绪（重启应用后生效）");
        timer = setTimeout(function () { poll(forceCard); }, 5000);
        return;
      }
      if (d.running) {
        setPill("running", "自检中…", "启动自检正在后台跑，不阻塞使用");
        timer = setTimeout(function () { poll(forceCard); }, 2000);
        return;
      }
      render(d.report, forceCard);
    }).catch(function () {
      timer = setTimeout(function () { poll(forceCard); }, 4000);
    });
  }

  function mount() {
    var pill = $("bootPill");
    if (pill) {
      pill.onclick = function () { fire(API_RUN); };
    }
    /* 等 app.js 把历史消息渲染完再推卡，避免被覆盖（1.2 秒足够） */
    setTimeout(function () { poll(false); }, 1200);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }

  window.__bootcheck = { refresh: function () { poll(true); }, last: function () { return lastReport; } };
})();
