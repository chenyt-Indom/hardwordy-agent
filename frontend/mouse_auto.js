/* 屏幕自动化面板（mouse_auto.js）—— 2026-12-31 用户要求改版：
 *   ① 原来设置抽屉里那 5 个按钮（运行 / 停止 / 鼠标控制 / 截图 / 悬浮窗）→ 合并成 2 个按钮；
 *   ② 挪到「主界面正上方」（#maTopbar，顶栏那一行的最左边）；
 *   ③ 悬浮窗不用手动开：任务一开始自动弹出，任务结束 / 点 ⏹ 停止 → 自动消失（后端负责）；
 *   ④ 抽屉里只留「步骤 JSON + 常驻会话 + 状态」，改步骤用。
 * 后端：backend/mouse_auto.py  /api/mouseauto/*（run / stop / status / enabled / mouse_enabled）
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

  var DATA = { status: null, timer: 0, running: false, enabled: false, mouse: false };

  var MOUSE_OPS = ["click", "left_click", "lclick", "dblclick", "double_click",
    "drag", "move", "scroll", "type", "key", "right_click", "rclick"];

  function needsMouse(steps) {
    if (!steps) return false;
    if (!Array.isArray(steps)) {
      return needsMouse(steps.then) || needsMouse(steps.else) || needsMouse(steps.steps);
    }
    for (var i = 0; i < steps.length; i++) {
      var st = steps[i] || {};
      var op = String(st.op || st.action || st.type || "").toLowerCase();
      if (MOUSE_OPS.indexOf(op) >= 0) return true;
      if (needsMouse(st.then) || needsMouse(st.else) || needsMouse(st.steps)) return true;
    }
    return false;
  }

  var DEFAULT_STEPS = '[\n  {"op":"click","x":100,"y":200},\n  {"op":"type","text":"你好"},\n  {"op":"key","keys":"enter"}\n]';

  // ---------------------------------------------------------------- 主界面正上方：两个按钮
  function renderTop() {
    var bar = $("maTopbar");
    if (!bar) return false;
    if (bar.getAttribute("data-ready") === "1") return true;
    bar.innerHTML = [
      '<button type="button" id="maTopMouse" class="ma-topbtn" ',
      'title="鼠标控制：开着才允许动鼠标/键盘（关着时只读步骤照常，但不会碰鼠标）">🖱 鼠标控制：关</button>',
      '<button type="button" id="maTopRun" class="ma-topbtn ma-go" ',
      'title="运行当前步骤（步骤在 ⚙ 设置 → 🖱 屏幕自动化 里改）；跑起来后这里变成 ⏹ 停止">▶ 运行</button>'
    ].join("");
    bar.setAttribute("data-ready", "1");
    $("maTopMouse").onclick = doTopMouse;
    $("maTopRun").onclick = doTopRun;
    paintTop();
    return true;
  }

  function paintTop() {
    var mb = $("maTopMouse"), rb = $("maTopRun");
    if (mb) {
      mb.textContent = "🖱 鼠标控制：" + (DATA.mouse ? "开" : "关");
      mb.className = "ma-topbtn" + (DATA.mouse ? " ma-on" : "");
    }
    if (rb) {
      rb.textContent = DATA.running ? "⏹ 停止" : "▶ 运行";
      rb.className = "ma-topbtn " + (DATA.running ? "ma-stop" : "ma-go");
    }
  }

  // ---------------------------------------------------------------- 设置抽屉：只留步骤 + 常驻
  function render() {
    var slot = $("sdSlotAuto");
    if (!slot) return false;
    if (slot.getAttribute("data-ready") === "1") return true;

    slot.innerHTML = [
      '<div class="ma-wrap">',
      '  <textarea id="maSteps" class="ma-ta" spellcheck="false" placeholder="步骤 JSON 数组"></textarea>',
      '  <label class="ma-switch" title="常驻会话：跑完不关总开关，可以继续往队列里追加步骤，直到点停止">',
      '    <input type="checkbox" id="maKeep"><span>常驻会话（跑完可接着追加）</span>',
      '  </label>',
      '  <div class="ma-stat" id="maStat">空闲</div>',
      '  <div class="ma-hint">▶ 运行 / ⏹ 停止 / 🖱 鼠标控制 在主界面正上方（标题栏那排）；悬浮窗会在任务开始时自动弹出、结束自动消失。</div>',
      '</div>'
    ].join("");

    slot.setAttribute("data-ready", "1");
    var ta = $("maSteps");
    if (ta) ta.value = DEFAULT_STEPS;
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
      if (!Array.isArray(v)) { setStat("步骤必须是 JSON 数组", "ma-err"); return null; }
      return v;
    } catch (e) {
      setStat("步骤 JSON 解析失败：" + ((e && e.message) || e), "ma-err");
      return null;
    }
  }

  // ---------------------------------------------------------------- 两个按钮的动作
  function doTopMouse() {
    var next = !DATA.mouse;
    DATA.mouse = next; DATA.enabled = next;
    paintTop();
    api("/api/mouseauto/enabled", { enabled: next }).then(function (r1) {
      return api("/api/mouseauto/mouse_enabled", { mouse_enabled: next }).then(function (r2) {
        DATA.enabled = !!(r1 && r1.enabled);
        DATA.mouse = !!(r2 && r2.mouse_enabled);
        paintTop();
        if (DATA.mouse) {
          setStat("鼠标控制已打开 —— 可以点 ▶ 运行了");
        } else {
          DATA.running = false;
          pollOnce();
          setStat("鼠标控制已关闭 —— 不会再动鼠标/键盘");
        }
      });
    }).catch(function (e) {
      setStat("鼠标控制切换失败：" + ((e && e.message) || e), "ma-err");
      pollOnce();
    });
  }

  function doTopRun() {
    if (DATA.running) { doStop(); return; }
    var steps = parseSteps();
    if (!steps) return;
    if (!DATA.mouse || !DATA.enabled) {
      setStat("先点最左边「🖱 鼠标控制：关」把它打开，再点 ▶ 运行", "ma-err");
      return;
    }
    var keepEl = $("maKeep");
    var keep = !!(keepEl && keepEl.checked);
    DATA.running = true;
    paintTop();
    setStat("启动中…");
    api("/api/mouseauto/run", { steps: steps, loop: 1, keep: keep }).then(function (r) {
      if (r && r.ok) {
        setStat("运行中 · " + steps.length + " 步");
        pollStart();
      } else {
        DATA.running = false;
        paintTop();
        setStat("启动失败：" + ((r && r.error) || "未知"), "ma-err");
      }
    }).catch(function (e) {
      DATA.running = false;
      paintTop();
      setStat("运行请求失败：" + ((e && e.message) || e), "ma-err");
    });
  }

  function doStop() {
    DATA.running = false;
    paintTop();
    setStat("已发送停止指令…");
    api("/api/mouseauto/stop", {}).then(function () {
      pollOnce();
    }).catch(function () { pollOnce(); });
  }

  // ---------------------------------------------------------------- 状态轮询
  function pollOnce() {
    return api("/api/mouseauto/status").then(function (s) {
      if (!s) return;
      DATA.status = s;
      var st = String(s.state || "idle");
      DATA.running = (st === "running" || st === "paused");
      DATA.enabled = !!s.enabled;
      DATA.mouse = !!s.mouse_enabled;
      paintTop();
      var scr = (s.screen || []).join("×") || "—";
      if (DATA.running) {
        setStat("运行中 · 第 " + (s.step_i || 0) + "/" + (s.step_total || 0) + " 步 · " +
          (s.elapsed || 0) + "s · 屏幕 " + scr);
      } else if (st === "error") {
        setStat("出错了：" + (s.error || "未知"), "ma-err");
      } else if (st === "done" || st === "stopped") {
        setStat((st === "done" ? "已完成" : "已停止") + " · 屏幕 " + scr);
      } else {
        setStat("空闲 · 屏幕 " + scr);
      }
    }).catch(function () { /* 后端未重启时静默 */ });
  }

  function pollStart() {
    pollStop();
    pollOnce();
    DATA.timer = setInterval(pollOnce, 600);
  }

  function pollStop() {
    if (DATA.timer) { clearInterval(DATA.timer); DATA.timer = 0; }
  }

  function boot() {
    var tries = 0;
    (function wait() {
      renderTop();
      render();
      if ($("maTopbar") || tries > 60) {
        pollOnce();
        if (!DATA.timer) DATA.timer = setInterval(pollOnce, 1500);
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
