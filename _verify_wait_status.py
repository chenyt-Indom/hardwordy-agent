"""临时自检：验证本轮「等待态上报」改动（语法 + 关键逻辑）。用完可删。"""
import io
import os
import py_compile
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass
ok = True

# 1) backend/subagent.py 语法
try:
    py_compile.compile(os.path.join(ROOT, "backend", "subagent.py"), doraise=True)
    print("[OK] backend/subagent.py 语法通过")
except Exception as e:  # noqa: BLE001
    ok = False
    print("[FAIL] subagent.py 语法：", e)

# 2) 关键片段在不在
src = io.open(os.path.join(ROOT, "backend", "subagent.py"), encoding="utf-8").read()
need = [
    'if _wait_sig.get("__caller__") != _w_do:',
    'member_activity_set(_caller, doing=_w_do, state="wait",',
    '"no_sub": True',
    'if not e2.get("no_sub"):',
    '_w_t0 = time.time()',
    'sub_ctx["emit_live"] = _emit',
    '_live = ctx.get("emit_live")',
    '_cb["t"] = time.time()',
]
for n in need:
    print(("[OK] 找到 " if n in src else "[FAIL] 缺少 ") + n)
    ok = ok and (n in src)

# 3) 前端 sandbox.js：括号平衡 + 关键片段
js = io.open(os.path.join(ROOT, "frontend", "sandbox.js"), encoding="utf-8").read()
need_js = [
    'if (u.state === "wait") {',
    'if (s2.state === "wait") last = "⏳ " + (s2._doing || s2._wait || "等待中");',
    'else if (hit.state === "wait" && t.state === "run") hit.state = "run";',
    's.state === "wait" ? "等待：" + String(s._wait || s._doing || "等上级决策").slice(0, 26)',
    's._wait || "", s._doing || "",',
    'if (s.state === "done" || s.state === "error") return;',
    'if (wait) sum.push("等待 " + wait);',
]
for n in need_js:
    print(("[OK] 找到 " if n in js else "[FAIL] 缺少 ") + n)
    ok = ok and (n in js)

bal = 0
in_s = None
esc = False
i = 0
line = 1
prev_sig = ""      # 上一个有意义的非空白字符（判断 / 是正则还是除号）
while i < len(js):
    c = js[i]
    if c == "\n":
        line += 1
    if in_s:
        if esc:
            esc = False
        elif c == "\\":
            esc = True
        elif c == in_s:
            in_s = None
    elif c == "/" and js[i + 1:i + 2] == "/":
        j2 = js.find("\n", i)
        i = (len(js) if j2 < 0 else j2)
        continue
    elif c == "/" and js[i + 1:i + 2] == "*":
        j2 = js.find("*/", i)
        i = (len(js) if j2 < 0 else j2 + 2)
        continue
    elif c == "/" and prev_sig in ("", "(", ",", "=", ":", "!", "[", "{", ";", "?", "&", "|", "+"):
        # 正则字面量：跳到未转义的 /
        k = i + 1
        cls = False
        while k < len(js):
            if js[k] == "\\":
                k += 2
                continue
            if js[k] == "[":
                cls = True
            elif js[k] == "]":
                cls = False
            elif js[k] == "/" and not cls:
                break
            k += 1
        i = k + 1
        prev_sig = "/"
        continue
    else:
        if c in ("'", '"', "`"):
            in_s = c
        elif c == "{":
            bal += 1
            prev_sig = "{"
        elif c == "}":
            bal -= 1
            prev_sig = "}"
            if bal < 0:
                print("[FAIL] 第 %d 行出现多余的 }" % line)
                ok = False
                break
        elif not c.isspace():
            prev_sig = c
    i += 1
print("[%s] sandbox.js 花括号余额 = %d" % ("OK" if bal == 0 else "FAIL", bal))
ok = ok and bal == 0

# 4) 逻辑演练：模拟「领导等组员交差」时生成的文案
specs = [{"name": "模式策划A", "key": "a"}, {"name": "模式策划B", "key": "b"},
         {"name": "复核员", "key": "c"}]
results = {"a": {"state": "done"}}
_w_tot = len(specs)
_w_dn = sum(1 for _sp in specs if _sp["key"] in results)
_w_left = [str(_sp["name"]) for _sp in specs if _sp["key"] not in results][:3]
_w_do = ("等组员交差：已交 %d/%d（还在等 %s）· 已等 %d 秒（后台巡检中）"
         % (_w_dn, _w_tot, "、".join(_w_left) or "-", 37))
_w_wf = "组员交差 %d/%d：还在等 %s" % (_w_dn, _w_tot, "、".join(_w_left) or "-")
print("[INFO] doing =", _w_do, "| 长度", len(_w_do))
print("[INFO] wait_for =", _w_wf, "| 长度", len(_w_wf))
if len(_w_do) > 60:
    print("[FAIL] doing 超过 collab_room 的 60 字上限，会被截断")
    ok = False

print("\n总结果：", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
