/* 屏幕自动化面板（mouse_auto.js）—— 2026-12-31 老板要求：
 * 「能操控鼠标持续多轮点击 + 自动点击输入栏并输入内容」→ 给设置抽屉加一节入口。
 * 后端：backend/mouse_auto.py  /api/mouseauto/*（run / stop / status / screenshot）
 * 挂载点：#sdSlotAuto（设置抽屉「🖱 屏幕自动化」那一节的占位）。
 * 只往占位里填控件，不动任何布局骨架。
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
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  var DATA = { status: null, timer: 0, running: false };

  var DEFAULT_STEPS = '[\n  {"op":"click","x":100,"y":200},\n  {"op":"type","text":"你好"},\n  {"op":"key","keys":"enter"}\n]';

  function render() {
    var slot = $("sdSlotAuto");
    if (!slot) return false;
    if (slot.getAttribute("data-ready") === "1") return true;

    slot.innerHTML = [
      '<div class="ma-wrap">',
      '  <textarea id="maSteps" class="ma-ta" spellcheck="false" placeholder="步骤 JSON 数组"></textarea>',
      '  <div class="ma-row">',
      '    <button id="maRun" class="ma-btn ma-go">▶ 运行</button>',
      '    <button id="maStop" class="ma-btn">⏹ 停止</button>',
      '    <button id="maShot" class="ma-btn">📷 截图</button>',
      '    <button id="maOverlay" class="ma-btn">🪟 悬浮窗</button>',
      '  </div>',
      '  <div class="ma-stat" id="maStat">空闲 · 屏幕 2560×1600</div>',
      '</div>'
    ].join("");

    slot.setAttribute("data-ready", "1");
    var ta = $("maSteps");
    if (ta) ta.value = DEFAULT_STEPS;

    var rb = $("maRun");
    if (rb) rb.onclick = doRun;
    var sb = $("maStop");
    if (sb) sb.onclick = doStop;
    var pb = $("maShot");
    if (pb) pb.onclick = doShot;
    var ob = $("maOverlay");
    if (ob) ob.onclick = doOverlay;
    return true;
  }

  function setStat(txt, cls) {
    var el = $("maStat");
    if (!el) return;
    el.textContent = txt;
    el.className = "ma-stat" + (cls ? " " + cls : "");
  }

  function parseSteps() {
    var ta = $("maSteps");
    if (!ta) return null;
    var raw = String(ta.value || "").trim();
    if (!raw) { setStat("步骤是空的", "ma-err"); return null; }
    try {
      var v = JSON.parse(raw);
      if (!Array.isArray(v)) { setStat("步骤必须是 JSON 数组 [ … ]", "ma-err"); return null; }
      return v;
    } catch (e) {
      setStat("JSON 解析失败：" + ((e && e.message) || e), "ma-err");
      return null;
    }
  }

  function doRun() {
    var steps = parseSteps();
    if (!steps) return;
    setStat("启动中…");
    api("/api/mouseauto/run", { steps: steps, loop: 1 }).then(function (r) {
      if (r && r.ok) {
        DATA.running = true;
        setStat("运行中 · " + steps.length + " 步");
        pollStart();
      } else {
        setStat("启动失败：" + ((r && (r.error || r.msg)) || "未知"), "ma-err");
      }
    }).catch(function (e) {
      setStat("请求失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function doStop() {
    api("/api/mouseauto/stop", {}).then(function () {
      DATA.running = false;
      pollStop();
      setStat("已停止");
    }).catch(function (e) {
      setStat("停止失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function doShot() {
    api("/api/mouseauto/screenshot", {}).then(function (r) {
      if (r && r.ok) {
        setStat("截图已存：" + (r.path || r.name || ""));
      } else {
        setStat("截图失败：" + ((r && (r.error || r.msg)) || "未知"), "ma-err");
      }
    }).catch(function (e) {
      setStat("截图请求失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function doOverlay() {
    api("/api/overlay/status").then(function (s) {
      var running = !!(s && s.running);
      return api(running ? "/api/overlay/stop" : "/api/overlay/start", {}).then(function (r) {
        if (r && r.ok) {
          setStat(running ? "悬浮窗已关闭" : "悬浮窗已打开（置顶 · 可拖动）");
        } else {
          setStat("悬浮窗操作失败：" + ((r && r.error) || "未知"), "ma-err");
        }
      });
    }).catch(function (e) {
      setStat("悬浮窗请求失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function pollOnce() {
    api("/api/mouseauto/status").then(function (s) {
      if (!s) return;
      DATA.status = s;
      var st = String(s.state || "idle");
      if (st === "running" || st === "paused") {
        setStat(st + " · 第 " + (s.step_i || 0) + "/" + (s.step_total || 0) + " 步 · " +
          (Number(s.elapsed || 0).toFixed(1)) + "s");
        DATA.running = true;
      } else if (st === "error") {
        setStat("出错：" + (s.error || "未知"), "ma-err");
        DATA.running = false;
        pollStop();
      } else {
        setStat("空闲 · 屏幕 " + ((s.screen || []).join("×") || "—"));
        DATA.running = false;
        pollStop();
      }
    }).catch(function () { /* 后端未重启时静默 */ });
  }

  function pollStart() {
    pollStop();
    pollOnce();
    DATA.timer = setInterval(pollOnce, 700);
  }

  function pollStop() {
    if (DATA.timer) { clearInterval(DATA.timer); DATA.timer = 0; }
  }

  function boot() {
    var tries = 0;
    (function wait() {
      if (render()) {
        pollOnce();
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
  window.__mouseAutoBoot = boot;
})();
