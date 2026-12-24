# -*- coding: utf-8 -*-
"""横向协同硬机制 最小单测（2026-12-25）

覆盖（监督员打回时点名的 3 条 + 静态接线核对）：
  ① collab_contract_text(me, peers) 输出含「交通岗 ↔ 景点岗」等硬约束要点
  ② parse_collab_decl(text) 能从三行声明里抽出三行并压成一行
  ③ board_text(board, lock) 在 board[sid]["collab"] 存在时显示「协同：…」
  ④ 静态接线：①契约注入 spawn_subagents ②协同闸门 ③协同声明落板 都在 subagent.py 里

运行：python backend/_feature_tests/test_collab_contract_20261225.py
（退出码 0 = 全过，1 = 有失败）
"""
import os
import sys
import threading

try:  # Windows 控制台默认 GBK，打不出「↔」等符号 —— 统一走 UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import subagent as sa  # noqa: E402

P = 0
F = 0
FAILS = []


def ck(name, cond, detail=""):
    global P, F
    if cond:
        P += 1
        print("  [PASS] %s" % name)
    else:
        F += 1
        FAILS.append(name + ((" | " + str(detail)) if detail else ""))
        print("  [FAIL] %s%s" % (name, (" | " + str(detail)) if detail else ""))


def t_contract_text():
    txt = sa.collab_contract_text("交通岗", [("景点岗", "景点票务研究员")])
    ck("① 契约含同伴名", "景点岗" in txt and "交通岗" in txt, txt[:120])
    ck("① 契约含「交通岗 ↔ 景点岗」范例", "交通岗 ↔ 景点岗" in txt)
    ck("① 契约写明 tell_peer 硬要求", "tell_peer" in txt and "至少 tell_peer 一次" in txt)
    ck("① 契约含三行声明模板",
       all(k in txt for k in ("我打算怎么做", "我需要谁给什么", "我能给谁什么")))
    ck("① 契约标注硬性", "【横向协同契约（硬性" in txt)


def t_parse_decl():
    ans = ("我打算怎么做：先把 7 天路线排出来，再按天算通勤耗时。\n"
           "我需要谁给什么：交通岗给我每天两点间的真实耗时。\n"
           "我能给谁什么：每天起点/终点、景点顺序、闭馆时间与预约时段。\n"
           "剩下的正文……")
    out = sa.parse_collab_decl(ans)
    ck("② 三行都抽到了", all(k in out for k in ("我打算怎么做：", "我需要谁给什么：", "我能给谁什么：")), out)
    ck("② 压成一行（无换行）", ("\n" not in out) and (" ｜ " in out), repr(out))
    ck("② 一行抽不到返回空串", sa.parse_collab_decl("没有任何声明的普通回复") == "")
    # 兼容带 markdown 加粗的三行
    md = "**我打算怎么做**：A\n**我需要谁给什么**：B\n**我能给谁什么**：C"
    out2 = sa.parse_collab_decl(md)
    ck("② 兼容 markdown 加粗三行", all(k in out2 for k in ("我打算怎么做：", "我需要谁给什么：", "我能给谁什么：")), out2)


def t_board_text():
    _lock = threading.Lock()
    board = {
        "sid-1": {"id": "sid-1", "name": "交通岗", "role": "交通", "state": "tool",
                  "t": 2.0, "collab": "我打算怎么做：按天排通勤 ｜ 我需要谁给什么：景点顺序",
                  "last": "在查高德"},
    }
    out = sa.board_text(board, _lock)
    ck("③ board_text 显示「协同：…」", "协同：" in out and "我打算怎么做" in out, out)
    ck("③ 有 collab 时不再退回显示「负责：」", "负责：" not in out, out)
    # 没有 collab 时仍退回「负责：任务」—— 不影响老行为
    board2 = {"sid-2": {"id": "sid-2", "name": "景点岗", "state": "tool", "t": 1.0,
                        "task": "查门票与预约"}}
    out2 = sa.board_text(board2, _lock)
    ck("③ 无 collab 时仍显示「负责：」", "负责：查门票与预约" in out2, out2)


def t_wiring_static():
    p = os.path.join(ROOT, "backend", "subagent.py")
    src = open(p, "r", encoding="utf-8").read()
    ck("④ 接线：spawn_subagents 同批 ≥2 注入契约",
       "if len(specs) >= 2:" in src and "+ collab_contract_text(_sp[\"name\"], _prs))" in src)
    ck("④ 接线：协同闸门提醒都在", "【协同闸门】" in src and "_collab_seen[\"n\"] == 0" in src)
    ck("④ 接线：协同声明自动落板", "_bc[\"collab\"] = _cdecl[:240]" in src)
    ck("④ 接线：tell_peer / meet 计数在 _exec 里", "_collab_seen[\"n\"] += 1" in src)


def main():
    print("=" * 64)
    print("横向协同硬机制 最小单测（test_collab_contract_20261225.py）")
    print("=" * 64)
    for t in (t_contract_text, t_parse_decl, t_board_text, t_wiring_static):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            import traceback
            globals()["F"] = F + 1
            FAILS.append("%s 抛异常 | %r" % (t.__name__, e))
            print("  [FAIL] %s 抛异常：%r" % (t.__name__, e))
            traceback.print_exc()
    print("\n" + "=" * 64)
    print("通过 %d / 失败 %d" % (P, F))
    if FAILS:
        print("失败清单：")
        for x in FAILS:
            print("  - " + x)
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
