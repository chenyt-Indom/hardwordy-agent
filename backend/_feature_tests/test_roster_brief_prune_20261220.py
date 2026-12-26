# -*- coding: utf-8 -*-
"""回归测试（2026-12-20 用户要求）：

  ① active_brief：当前「子智能体清单」文字版 —— 名字与在岗名单完全一致、不多不少；
  ② prune_members：主智能体亲自点名撤下「跟本次任务毫无关联」的，其余（有一点点关系的）留下；
  ③ 工具 prune_subagents：schema 已注册 + dispatch 能跑通；
  ④ 系统提示里确实写进了三条规则（自动派 / 开工先看清单 / 收尾分工报告）。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import collab_room  # noqa: E402

_TMP = tempfile.mkdtemp()
collab_room._data_dir = lambda: _TMP

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def reset_files():
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)
    os.makedirs(_TMP, exist_ok=True)
    collab_room._LAST_MENTION.update({"text": "", "names": [], "t": 0.0})


def hire(name, task, role="研究员", this_round=True):
    """this_round=False = 模拟「上一轮干过活」的员工（本轮没派过他 → 可以被撤下）。"""
    g = collab_room.room_gen()
    collab_room.upsert_member(name, role=role, task=task, deliverable="一份结果",
                              gen=(g if this_round else g - 1))
    collab_room.add_active(name, gen=g)


def test_active_brief_matches_active_exactly():
    reset_files()
    hire("查价格", "查三家供应商的报价")
    hire("写方案", "写最终方案")
    brief = collab_room.active_brief()
    assert "共 2 位" in brief, brief
    for nm in ("查价格", "写方案"):
        assert nm in brief, brief
    # ★ 2026-12-26：每行新增「上级 主智能体」字段 → 字面查「主智能体」会误判；
    #   改为查「清单里没有主智能体这一条」（带序号的条目）。
    assert "1) 主智能体" not in brief and "3) 主智能体" not in brief, "清单只列子智能体，不该混进主智能体"
    # 在岗名单是空的 → 明确说 0 位（不能凭空列人）
    reset_files()
    b0 = collab_room.active_brief()
    assert "0 位" in b0, b0


def test_prune_members_drops_only_named():
    reset_files()
    hire("查价格", "查三家供应商的报价", this_round=False)
    hire("写方案", "写最终方案", this_round=False)
    r = collab_room.prune_members(drop=["查价格"], reason="跟这次无关")
    assert r["dropped"] == ["查价格"], r
    assert r["kept"] == ["写方案"], r
    assert collab_room.active_members() == ["主智能体", "写方案"], collab_room.active_members()
    assert "写方案" in r["brief"] and "查价格" not in r["brief"], r["brief"]


def test_prune_members_never_drops_main():
    reset_files()
    hire("写方案", "写最终方案")
    r = collab_room.prune_members(drop=["主智能体"])
    assert "主智能体" in r["active"], r
    assert r["dropped"] == [], "主智能体不允许被撤下"


def test_prune_subagents_tool_registered_and_dispatchable():
    from backend import tools
    names = []
    try:
        for s in tools.make_schemas(web=False, kb=False, code_exec=False):
            names.append((s.get("function") or {}).get("name"))
    except Exception:                                       # noqa: BLE001
        pass
    if names:
        assert "prune_subagents" in names, "prune_subagents 没进工具表"
    reset_files()
    hire("查价格", "查三家供应商的报价", this_round=False)
    out = tools.dispatch("prune_subagents", {"drop": ["查价格"], "reason": "无关"},
                         [], {})
    assert "撤下" in out and "查价格" in out, out
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()


def test_prompt_has_three_new_rules():
    p = os.path.join(_ROOT, "backend", "main.py")
    with open(p, "r", encoding="utf-8") as f:
        src = f.read()
    assert "自动派 —— 不用等用户开口" in src, "缺「自动派」规则"
    assert "能派则派，除非没必要" in src, "缺「能派则派」口径"
    assert "开工先看清单" in src, "缺「开工先看清单」规则"
    assert "prune_subagents(drop=[名字])" in src, "缺 prune_subagents 引导"
    assert "智能体分工报告" in src, "缺「收尾分工报告」规则"
    assert "当前子智能体清单" in src, "缺「子智能体清单」注入"
    assert "不多不少" in src, "缺「名单不多不少」约束"


def test_unrelated_sentence_clears_all():
    """边界：完全无关的一句话 → 在岗员工全撤（只剩主智能体）。"""
    reset_files()
    hire("查价格", "查三家供应商的报价")
    hire("写方案", "写最终方案")
    hire("查路线", "查公交线路和换乘")
    res = collab_room.prune_active("今天天气怎么样")
    assert res["kept"] == [], res
    assert collab_room.active_members() == ["主智能体"], collab_room.active_members()


def test_mentioned_member_never_dropped():
    """边界：老板 @ 了谁 → 那个人必留（名字命中 +10 分）。"""
    reset_files()
    hire("查价格", "查三家供应商的报价")
    hire("写方案", "写最终方案")
    res = collab_room.prune_active("@查价格 帮我看下")
    assert "查价格" in res["kept"], res
    assert "查价格" in collab_room.active_members(), collab_room.active_members()


def test_hive_path_also_injects_brief():
    """群聊路径也要挂【协作室·当前子智能体清单】（验证班组查出的缺口）。"""
    p = os.path.join(_ROOT, "backend", "main.py")
    with open(p, "r", encoding="utf-8") as f:
        src = f.read()
    assert "_cr_hive.active_brief(include_main=True)" in src, "群聊路径没挂 active_brief"
    assert "名单为空才整节删掉" in src, "分工报告的判定口径没统一（在岗名单为空才删）"
    assert "没派就整节删掉" not in src, "旧口径还在（与注入文案冲突）"


def test_prune_members_drops_explicit_even_if_served():
    """★ 2026-12-20（用户口径纠正）：撤不撤由**主智能体**判断 —— 主智能体点名 drop 的必须撤下。

    以前这里被「本轮干过活」自动保护挡住 → 工具返回「撤下 无」（用户实测报的 bug）。
    「干过活」的保护只留给自动清点（sweep_active / prune_active），且只认**本任务世代**。
    """
    reset_files()
    hire("复核员", "复核撤下机制")
    r = collab_room.prune_members(drop=["复核员"], reason="这是另一个任务，跟他无关")
    assert r["dropped"] == ["复核员"], r
    assert r["protected"] == [], r
    assert "复核员" not in collab_room.active_members(), collab_room.active_members()


if __name__ == "__main__":
    _tests = [test_active_brief_matches_active_exactly, test_prune_members_drops_only_named,
              test_prune_members_never_drops_main,
              test_prune_subagents_tool_registered_and_dispatchable,
              test_prompt_has_three_new_rules,
              test_unrelated_sentence_clears_all, test_mentioned_member_never_dropped,
              test_hive_path_also_injects_brief,
              test_prune_members_drops_explicit_even_if_served]
    _ok = 0
    for _t in _tests:
        try:
            _t()
            print("PASS", _t.__name__)
            _ok += 1
        except Exception as _e:                             # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAIL", _t.__name__, _e)
    print("通过 %d / 失败 %d" % (_ok, len(_tests) - _ok))
    sys.exit(0 if _ok == len(_tests) else 1)
