/* ★ 2026-12-23（用户要求）：「待发送」卡片队列 + 协作室 / 主输入框共用一个输入状态。

   · 协作室输入框 与 主聊天输入框 共用同一份文字（一边打字，另一边实时同步）
   · 发送 = 先变成一张「待发送」卡片：
       ✈ 立即发送（正在跑就打断当前轮：保留上一轮记忆和已完成情况，按新要求接着做）
       ✎ 改一下这条指令（已经发出去的也能改，改完立刻转达给智能体）
       🗑 删掉
   · 可以叠多条、点标题折叠 / 展开、按住 ⋮⋮ 拖动调整顺序
   · 上一轮跑完还没点 ✈ → 自动发出去
*/
(function () {
  if (window.PendingQ) return;

  var items = [];          // [{id, text, st:'wait'|'sent', fold, editing, rid}]
  var seq = 1;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function oneLine(s) {
    var t = String(s || "").replace(/\s+/g, " ").trim();
    return t.length > 56 ? t.slice(0, 56) + "…" : t;
  }
  function find(id) {
    for (var i = 0; i < items.length; i++) if (items[i].id === id) return items[i];
    return null;
  }
  function busy() { return !!(window.__chatBusy && window.__chatBusy()); }

  /* ---------- 协作室输入框 / 主输入框 共用一个状态 ---------- */
  var sharedVal = "";
  function inputs() {
    return Array.prototype.slice.call(document.querySelectorAll("#input, .sbx-room-inp"));
  }
  function setShared(v, from) {
    sharedVal = String(v == null ? "" : v);
    inputs().forEach(function (el) {
      if (el === from || el.value === sharedVal) return;
      el.value = sharedVal;
      try { el.dispatchEvent(new Event("input", { bubbles: true })); } catch (e) { /* 忽略 */ }
    });
  }
  function syncInputs() {
    inputs().forEach(function (el) {
      if (!el.value && sharedVal) el.value = sharedVal;
    });
  }
  window.SharedInput = { get: function () { return sharedVal; }, set: setShared };

  document.addEventListener("input", function (ev) {
    var el = ev.target;
    if (!el || !el.matches) return;
    if (el.id !== "input" && !el.classList.contains("sbx-room-inp")) return;
    if (el.value === sharedVal) return;
    setShared(el.value, el);
  }, true);

  /* ---------- 卡片渲染 ---------- */
  function render() {
    var boxes = document.querySelectorAll("[data-pendq]");
    if (!boxes.length) return;
    var h = "";
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var open = it.editing || !it.fold;
      h += '<div class="pendq-card' + (open ? "" : " fold") + (it.st === "sent" ? " sent" : "") +
             '" draggable="true" data-pq="' + it.id + '">' +
             '<div class="pendq-hd">' +
               '<span class="pendq-grip" title="按住拖动，调整顺序">⋮⋮</span>' +
               '<span class="pendq-ttl" data-act="fold" title="点一下折叠 / 展开">' +
                 (it.st === "sent" ? "✅ 已发送 · " : "📝 待发送 · ") + esc(oneLine(it.text)) + '</span>' +
               (it.st === "wait"
                  ? '<button type="button" class="pendq-b" data-act="send" title="立即转达（不打断当前轮，智能体下一步就按新要求做）">✈</button>'
                 : "") +
               '<button type="button" class="pendq-b" data-act="edit" title="改一下这条指令">✎</button>' +
               '<button type="button" class="pendq-b" data-act="del" title="删掉">🗑</button>' +
             '</div>' +
             '<div class="pendq-bd">' +
               (it.editing
                 ? '<textarea class="pendq-ta" data-ta="' + it.id + '">' + esc(it.text) + '</textarea>' +
                   '<div class="pendq-ed">' +
                     '<button type="button" class="pendq-ok" data-act="save">保存</button>' +
                     '<button type="button" class="pendq-cancel" data-act="cancel">取消</button>' +
                   '</div>'
                 : '<div class="pendq-tx">' + esc(it.text) + '</div>') +
             '</div>' +
           '</div>';
    }
    for (var b = 0; b < boxes.length; b++) boxes[b].innerHTML = h;
  }

  /* ---------- 发送 ---------- */
  function sendItem(it) {
    if (!it || it.st === "sent") return;
    // ★ 2026-12-25（修重复发送）：@主智能体 的卡片已经「立刻转达」过了（it.pre）
    //   → 只收起卡片，绝不再发第二遍（用户点 ✈ 也不会重复）。
    if (it.pre) {
      // 已立刻转达过 → 绝不再发第二遍；给一次「已发送」反馈，600ms 后收起（和正常发送一致）
      it.st = "sent";
      render();
      setTimeout(function () {
        items = items.filter(function (x) { return x.id !== it.id; });
        render();
      }, 600);
      return;
    }
    var mid = busy();
    it.st = "sent";
    render();
    // ① 记进协作室（mid=1 → 中途调整：不重洗在岗名单，保留记忆与已完成情况）
    try {
      fetch("/api/sandbox/room/send", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: it.text, mid: mid })
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d && d.item && d.item.id) it.rid = d.item.id;
      }).catch(function () { /* 忽略 */ });
    } catch (e) { /* 忽略 */ }
    // ② 送给主对话：正在跑就打断当前轮（保留记忆），否则直接发
    if (typeof window.__interjectText === "function") window.__interjectText(it.text);
    else if (typeof window.__sendChatText === "function") window.__sendChatText(it.text);
    // ★ 2026-12-23（用户要求）：发出去的卡片自动消失（不留一堆「已发送」占地方）。
    //   想改已经发出去的指令 → 在协作室那条老板消息上点 ✎ 改（改完立刻转达给智能体）。
    setTimeout(function () {
      items = items.filter(function (x) { return x.id !== it.id; });
      render();
    }, 600);
  }

  function submit(text, opts) {
    var t = String(text || "").trim();
    if (!t) return null;
    var it = { id: seq++, text: t, st: "wait", fold: false, editing: false, rid: 0 };
    items.push(it);
    render();
    // ★ 2026-12-25（用户要求）：opts.hold = 强制先排队（协作室回车在任务运行中走这条：
    //   就算 busy() 状态有偏差，也绝不打断当前轮）
    if (opts && opts.hold) {
      if (opts.pingMain) relayMain(it);     // @主智能体：卡片照旧排队，但内容立刻转达给它
      return it;
    }
    if (!busy()) { sendItem(it); return it; }
    if (opts && opts.pingMain) relayMain(it);
    return it;
  }

  // ★ 2026-12-25（用户要求）：@主智能体 → **卡片照旧留在「待发送」列表里排队**，
  //   但同时把这条内容立刻转达给主智能体（room/send mid=1 → whisper → 主智能体
  //   马上收到「老板刚说的」并行动，不用等这一轮跑完 / 不用等卡片 flush）。
  //   已预转达过的卡片在 flush 时只收起、不重复发。
  function relayMain(it) {
    if (!it || it.pre) return;
    it.pre = true;
    // ★ 2026-12-25（用户要求）：卡片外观保持「📝 待发送」原样（✈ 按钮也在），只内部标 pre
    //   → 点 ✈ 不会再发第二遍，只给「已发送」反馈后收起。
    try {
      fetch("/api/sandbox/room/send", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: it.text, mid: true })
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d && d.item && d.item.id) it.rid = d.item.id;
      }).catch(function () { /* 忽略 */ });
    } catch (e) { /* 忽略 */ }
  }

  // 上一轮跑完 → 堆着的「待发送」卡片自动接着发
  function flush() {
    if (busy()) return;
    for (var i = 0; i < items.length; i++) {
      if (items[i].st === "wait") {
        // ★ 2026-12-25：已经「立刻转达」过的（@主智能体）→ 不重复发一遍，只把卡片收掉
        if (items[i].pre) { items.splice(i, 1); render(); i--; continue; }
        sendItem(items[i]); return;
      }
    }
  }
  function onRoundEnd() { setTimeout(flush, 30); }

  // 主输入框按回车（正在跑的时候）：文字进待发送卡片
  function fromMain() {
    var el = document.getElementById("input");
    if (!el) return null;
    var t = String(el.value || "").trim();
    if (!t) return null;
    el.value = "";
    setShared("", el);
    try { el.dispatchEvent(new Event("input", { bubbles: true })); } catch (e) { /* 忽略 */ }
    // ★ 2026-12-25（用户要求 · 改回）：主输入框在跑任务时发的话 → 一律进「待发送」卡片排队；
    //   只有 @主智能体 的那条会另外立刻转达给它（卡片照样留着）。
    return submit(t, { pingMain: /@\s*主智能体/.test(t) });
  }

  function saveEdit(it, card) {
    var ta = card ? card.querySelector(".pendq-ta") : null;
    var v = ta ? String(ta.value || "").trim() : "";
    if (!v) return;
    it.text = v;
    it.editing = false;
    render();
    if (it.st === "sent" || it.pre) {
      // 已经发出去的指令改完 → 立刻转达给智能体（在岗员工下一次调工具就能偷听到）
      try {
        fetch("/api/sandbox/room/update", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: it.rid || 0, text: v })
        }).catch(function () { /* 忽略 */ });
      } catch (e) { /* 忽略 */ }
    }
  }

  /* ---------- 点击（折叠 / 发送 / 改 / 删） ---------- */
  document.addEventListener("click", function (ev) {
    var t = ev.target;
    if (!t || !t.closest) return;
    var box = t.closest("[data-pendq]");
    if (!box) return;
    var btn = t.closest("[data-act]");
    if (!btn) return;
    var card = btn.closest(".pendq-card");
    if (!card) return;
    var id = parseInt(card.getAttribute("data-pq"), 10);
    var it = find(id);
    if (!it) return;
    var act = btn.getAttribute("data-act");
    if (act === "fold") {
      it.fold = !it.fold;
      if (it.fold) it.editing = false;
      render();
    } else if (act === "send") {
      sendItem(it);
    } else if (act === "edit") {
      it.editing = true; it.fold = false; render();
      var ta = box.querySelector('.pendq-ta[data-ta="' + it.id + '"]');
      if (ta) { ta.focus(); try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (e) {} }
    } else if (act === "save") {
      saveEdit(it, card);
    } else if (act === "cancel") {
      it.editing = false; render();
    } else if (act === "del") {
      items = items.filter(function (x) { return x.id !== it.id; });
      render();
    }
  });

  /* ---------- 拖动调整顺序（只挪 DOM 节点，拖完再同步数组） ---------- */
  var dragEl = null, dragBox = null;
  function syncOrder() {
    if (!dragBox) return;
    var nodes = dragBox.querySelectorAll(".pendq-card");
    var next = [], i;
    for (i = 0; i < nodes.length; i++) {
      var it = find(parseInt(nodes[i].getAttribute("data-pq"), 10));
      if (it) next.push(it);
    }
    for (i = 0; i < items.length; i++) if (next.indexOf(items[i]) < 0) next.push(items[i]);
    items = next;
  }
  document.addEventListener("dragstart", function (ev) {
    var c = ev.target && ev.target.closest ? ev.target.closest(".pendq-card") : null;
    if (!c) return;
    dragEl = c; dragBox = c.parentNode;
    c.classList.add("dragging");
    try {
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", c.getAttribute("data-pq") || "");
    } catch (e) { /* 忽略 */ }
  });
  document.addEventListener("dragover", function (ev) {
    if (!dragEl) return;
    var c = ev.target && ev.target.closest ? ev.target.closest(".pendq-card") : null;
    if (!c || c === dragEl || c.parentNode !== dragEl.parentNode) return;
    ev.preventDefault();
    try { ev.dataTransfer.dropEffect = "move"; } catch (e) { /* 忽略 */ }
    var r = c.getBoundingClientRect();
    var after = (ev.clientY - r.top) > (r.height / 2);
    c.parentNode.insertBefore(dragEl, after ? c.nextSibling : c);
  });
  document.addEventListener("drop", function (ev) { if (dragEl) ev.preventDefault(); });
  document.addEventListener("dragend", function () {
    if (!dragEl) return;
    dragEl.classList.remove("dragging");
    dragEl = null;
    syncOrder();
    dragBox = null;
    render();
  });

  /* ---------- 动态出现的协作室输入框 / 容器：自动同步 ---------- */
  if (window.MutationObserver) {
    var mo = new MutationObserver(function (muts) {
      var need = false;
      for (var i = 0; i < muts.length && !need; i++) {
        var added = muts[i].addedNodes;
        for (var j = 0; j < added.length; j++) {
          var n = added[j];
          if (!n || n.nodeType !== 1) continue;
          if ((n.matches && (n.matches("[data-pendq]") || n.matches(".sbx-room-inp"))) ||
              (n.querySelector && n.querySelector("[data-pendq], .sbx-room-inp"))) { need = true; break; }
        }
      }
      if (need) { syncInputs(); render(); }
    });
    try { mo.observe(document.documentElement, { childList: true, subtree: true }); } catch (e) { /* 忽略 */ }
  }

  /* ---------- 样式 ---------- */
  (function () {
    if (document.getElementById("pendq-css")) return;
    var st = document.createElement("style");
    st.id = "pendq-css";
    st.textContent = [
      ".pendq{display:flex;flex-direction:column;gap:6px;margin:0 0 6px}",
      ".pendq:empty{display:none}",
      ".pendq-room{flex:none;max-height:34vh;overflow:auto}",
      ".pendq-card{border:1px solid #c7d2fe;border-radius:10px;background:#f8faff;padding:5px 8px;font-size:12px}",
      ".pendq-card.sent{border-color:#bbf7d0;background:#f6fef9}",
      ".pendq-card.fold .pendq-bd{display:none}",
      ".pendq-card.dragging{opacity:.45}",
      ".pendq-hd{display:flex;align-items:center;gap:4px;min-width:0}",
      ".pendq-grip{cursor:grab;color:#94a3b8;font-size:11px;flex:none;user-select:none}",
      ".pendq-ttl{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer;color:#1e293b;font-weight:600}",
      ".pendq-b{border:0;background:transparent;cursor:pointer;font-size:13px;padding:1px 3px;border-radius:5px;flex:none;line-height:1.2}",
      ".pendq-b:hover{background:#e0e7ff}",
      ".pendq-bd{padding:3px 2px 1px}",
      ".pendq-tx{white-space:pre-wrap;word-break:break-word;color:#334155;max-height:110px;overflow:auto;line-height:1.55}",
      ".pendq-ta{width:100%;box-sizing:border-box;border:1px solid #a5b4fc;border-radius:6px;padding:4px 6px;font:inherit;font-size:12px;min-height:52px;resize:vertical}",
      ".pendq-ed{display:flex;gap:6px;justify-content:flex-end;margin-top:3px}",
      ".pendq-ok,.pendq-cancel{border:1px solid #cbd5e1;background:#fff;border-radius:6px;padding:1px 8px;font-size:11px;cursor:pointer}",
      ".pendq-ok{background:#4f46e5;color:#fff;border-color:#4f46e5}"
    ].join("\n");
    (document.head || document.documentElement).appendChild(st);
  })();

  window.PendingQ = {
    submit: submit,
    flush: flush,
    onRoundEnd: onRoundEnd,
    fromMain: fromMain,
    busy: busy,
    render: render,
    items: function () { return items; }
  };

  function init() { syncInputs(); render(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else setTimeout(init, 0);
})();
