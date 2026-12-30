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

  var DATA = { status: null, timer: 0, running: false, enabled: false, keep: false, session: false, mouse: false };

  var MOUSE_OPS = ["click", "left_click", "lclick", "dblclick", "double_click",
    "right_click", "rclick", "move", "drag", "scroll", "type", "key"];

  function needsMouse(steps) {
    for (var i = 0; i < (steps || []).length; i++) {
      var st = steps[i] || {};
      var op = String(st.op || st.action || st.type || "").toLowerCase();
      if (MOUSE_OPS.indexOf(op) >= 0) return true;
      if (needsMouse(st.then) || needsMouse(st.else) || needsMouse(st.steps)) return true;
    }
    return false;
  }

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
      '    <button id="maMouse" class="ma-btn" title="鼠标控制按钮：关着时不会动鼠标/键盘，开了才真的点">🖱 鼠标控制：关</button>',
      '    <button id="maShot" class="ma-btn">📷 截图</button>',
      '    <button id="maOverlay" class="ma-btn">🪟 悬浮窗</button>',
      '  </div>',
      '  <label class="ma-switch" title="打开后才允许运行；任务结束或点停止会自动关回">',
      '    <input type="checkbox" id="maEnable"><span id="maSwTx">总开关：关</span>',
      '  </label>',
      '  <label class="ma-switch" title="常驻会话：跑完不关总开关，可以继续往队列里追加步骤，直到点停止">',
      '    <input type="checkbox" id="maKeep"><span>常驻会话（跑完可接着追加）</span>',
      '  </label>',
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
    var mb = $("maMouse");
    if (mb) mb.onclick = doMouse;
    var pb = $("maShot");
    if (pb) pb.onclick = doShot;
    var ob = $("maOverlay");
    if (ob) ob.onclick = doOverlay;
    var sw = $("maEnable");
    if (sw) sw.onchange = function () { doSwitch(sw.checked); };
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

  function setSw(on) {
    on = !!on;
    DATA.enabled = on;
    var sw = $("maEnable");
    if (sw) sw.checked = on;
    var tx = $("maSwTx");
    if (tx) tx.textContent = "总开关：" + (on ? "开" : "关");
  }

  function setMouse(on) {
    on = !!on;
    DATA.mouse = on;
    var b = $("maMouse");
    if (b) {
      b.textContent = "🖱 鼠标控制：" + (on ? "开" : "关");
      b.className = "ma-btn" + (on ? " ma-on" : "");
    }
  }

  function doMouse() {
    var next = !DATA.mouse;
    setMouse(next);
    api("/api/mouseauto/mouse_enabled", { mouse_enabled: next }).then(function (r) {
      if (r && r.ok) {
        setMouse(!!r.mouse_enabled);
        if (r.mouse_enabled) {
          setStat("鼠标控制已打开 —— 现在可以点鼠标/敲键盘了");
        } else {
          DATA.running = false;
          pollStop();
          setStat("鼠标控制已关闭 —— 不会再动鼠标/键盘（正在跑的任务已停）");
        }
      } else {
        setStat("鼠标控制切换失败：" + ((r && r.error) || "未知"), "ma-err");
      }
    }).catch(function (e) {
      setStat("鼠标控制请求失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function doSwitch(on) {
    setSw(on);
    api("/api/mouseauto/enabled", { enabled: !!on }).then(function (r) {
      if (r && r.ok) {
        setSw(!!r.enabled);
        if (r.enabled) {
          setStat("总开关已打开 —— 可以运行了");
        } else {
          DATA.running = false;
          pollStop();
          setStat("总开关已关闭 —— 正在跑的任务已停止，不会再执行");
        }
      } else {
        setStat("开关失败：" + ((r && r.error) || "未知"), "ma-err");
      }
    }).catch(function (e) {
      setStat("开关请求失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function doRun() {
    var steps = parseSteps();
    if (!steps) return;
    if (!DATA.enabled) {
      setStat("总开关是关的 —— 先把上面「总开关」打开再运行", "ma-err");
      return;
    }
    if (needsMouse(steps) && !DATA.mouse) {
      setStat("「🖱 鼠标控制」按钮是关的 —— 先把它打开再运行", "ma-err");
      return;
    }
    var keepEl = $("maKeep");
    var keep = !!(keepEl && keepEl.checked);
    setStat("启动中…");
    api("/api/mouseauto/run", { steps: steps, loop: 1, keep: keep }).then(function (r) {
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
      setSw(false);
      setStat("已停止 · 总开关已自动关回");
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
      if (typeof s.enabled !== "undefined") setSw(!!s.enabled);
      if (typeof s.mouse_enabled !== "undefined") setMouse(!!s.mouse_enabled);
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
