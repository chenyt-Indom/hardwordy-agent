/* 磁盘清理面板（cleanup.js）—— 2026-12-30 老板要求：
 * 截图/备份/缓存会一直堆在 data/ 里 → 给「⚡ 一键释放」和「🕒 定期清除」两个键。
 * 挂载点：#sdSlotClean（设置抽屉里「🧹 磁盘清理」那一节的占位）。
 * 不改任何布局骨架，只往占位里填控件。
 */
(function () {
  "use strict";

  function $(id) { return document.getElementById(id); }

  function api(path, body) {
    var opt = body ? {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    } : { method: "GET" };
    return fetch(path, opt).then(function (r) { return r.json(); });
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;" })[c];
    });
  }

  var DATA = { scan: null, cfg: null };

  function render() {
    var box = $("sdSlotClean");
    if (!box) return false;
    var s = DATA.scan, cfg = DATA.cfg || (s && s.config) || {};
    if (!s) {
      box.innerHTML = '<span class="cl-hint">正在统计占用…</span>';
      return true;
    }
    var rows = (s.cats || []).map(function (c) {
      var on = (cfg.cats || []).indexOf(c.id) >= 0;
      return '<label class="cl-row" data-cl="' + esc(c.id) + '" title="' + esc(c.note) + '">' +
        '<input type="checkbox" class="cl-cb" value="' + esc(c.id) + '"' + (on ? " checked" : "") + '>' +
        '<span class="cl-nm">' + esc(c.label) + '</span>' +
        '<span class="cl-sz">' + esc(c.human) + ' · ' + c.files + ' 个</span></label>';
    }).join("");

    var on = !!cfg.enabled;
    var last = cfg.last_run ? new Date(cfg.last_run * 1000).toLocaleString() : "还没清过";

    box.innerHTML =
      '<div class="cl-head">可清理 <b>' + esc(s.total_human) + '</b>' +
      ' <small>／ data 共 ' + esc(humanBytes(s.data_bytes)) + '</small></div>' +
      '<div class="cl-list">' + rows + '</div>' +
      '<div class="cl-btns">' +
      '<button type="button" class="pill pill-btn" id="clRunBtn" title="把勾选的类别立刻清掉（释放磁盘）">⚡ 一键释放</button>' +
      '<button type="button" class="pill pill-btn" id="clCfgBtn" title="打开后按间隔自动清掉旧文件，不用手动点">🕒 定期清除：' + (on ? "开" : "关") + '</button>' +
      '</div>' +
      '<div class="cl-foot" id="clFoot">上次清理：' + esc(last) +
      (on ? ' ｜ 每 ' + (cfg.interval_hours || 24) + ' 小时自动清 ' + (cfg.keep_days || 7) + ' 天前的文件' : '') +
      '</div>';

    var rb = $("clRunBtn");
    if (rb) rb.onclick = doRun;
    var cb = $("clCfgBtn");
    if (cb) cb.onclick = doToggle;
    return true;
  }

  function humanBytes(n) {
    n = Number(n || 0);
    var u = ["B", "KB", "MB", "GB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n.toFixed(0) : n.toFixed(1)) + " " + u[i];
  }

  function picked() {
    var out = [];
    var cbs = document.querySelectorAll("#sdSlotClean .cl-cb");
    for (var i = 0; i < cbs.length; i++) {
      if (cbs[i].checked) out.push(cbs[i].value);
    }
    return out;
  }

  function setFoot(msg) {
    var f = $("clFoot");
    if (f) f.textContent = msg;
  }

  function doRun() {
    var ids = picked();
    if (!ids.length) { setFoot("先勾一个要清的类别"); return; }
    var btn = $("clRunBtn");
    if (btn) { btn.disabled = true; btn.textContent = "清理中…"; }
    api("/api/cleanup/run", { ids: ids, keep_days: 0 }).then(function (r) {
      if (!r || r.ok === false) throw new Error((r && r.error) || "失败");
      setFoot("✓ 已释放 " + r.freed_human + "（" + r.freed_files + " 个文件）");
      return api("/api/cleanup/scan");
    }).then(function (s) {
      if (s && s.ok) { DATA.scan = s; DATA.cfg = s.config; }
      render();
      setFoot("✓ 清理完成，已刷新占用");
    }).catch(function (e) {
      setFoot("清理失败：" + ((e && e.message) || e));
      if (btn) { btn.disabled = false; btn.textContent = "⚡ 一键释放"; }
    });
  }

  function doToggle() {
    var cfg = DATA.cfg || {};
    var next = !cfg.enabled;
    var ids = picked();
    if (!ids.length) ids = cfg.cats || [];
    api("/api/cleanup/config", {
      enabled: next, interval_hours: cfg.interval_hours || 24,
      keep_days: cfg.keep_days || 7, cats: ids
    }).then(function (c) {
      DATA.cfg = c;
      render();
      setFoot(next ? "✓ 已开启定期清除：每 " + (c.interval_hours || 24) + " 小时清一次旧文件" : "已关闭定期清除");
    }).catch(function (e) {
      setFoot("设置失败：" + ((e && e.message) || e));
    });
  }

  function boot() {
    var tries = 0;
    (function wait() {
      if (render()) {
        api("/api/cleanup/scan").then(function (s) {
          if (s && s.ok) { DATA.scan = s; DATA.cfg = s.config; render(); }
        }).catch(function () { /* 后端未重启时静默 */ });
        return;
      }
      if (++tries < 60) setTimeout(wait, 500);
    })();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
  window.__cleanupBoot = boot;
})();
