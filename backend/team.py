# -*- coding: utf-8 -*-
"""团队名单表（2027-01-01 用户要求）

用户原话：
    「品牌解锁我要改成一段名单式的表格，然后表格可以展开收缩，
      只有输入密码才能改，否则一直就是展示那个表，然后表格的列数和行数
      要我能自己增加和删减，点开表格就弹出一张卡片出现在屏幕中央，
      然后要能打开和关闭，因为我们是一个团队，不止我一个人」

约定：
  · 数据落在 data/team.json（可迁移，跟着数据目录走）
  · 读：公开（GET /api/team）—— 谁都能看，但改不了
  · 写：必须先输过品牌密码（brand.unlock_state()["unlocked"] 为 True），
        跟「解锁品牌」共用同一个 5 分钟窗口，不另开一套密码
  · 上限：8 列 × 60 行、单元格 60 字 —— 防手滑贴进一篇文章把面板撑爆
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List

from . import config

MAX_COLS = 8
MAX_ROWS = 60
MAX_CELL = 60

_LOCK = threading.Lock()

DEFAULT: Dict[str, Any] = {
    "columns": ["姓名", "角色", "职责", "联系方式"],
    "rows": [
        ["陈宇桐", "主理人 / 开发者", "架构设计与核心开发", ""],
        ["", "", "", ""],
        ["", "", "", ""],
    ],
    "updated_at": "",
}


def _path() -> str:
    return config.data("team.json")


def clean_cell(v: Any) -> str:
    """单元格清洗：去换行、去首尾空格、截到 MAX_CELL 字。"""
    s = str("" if v is None else v).replace("\r", " ").replace("\n", " ").strip()
    return s[:MAX_CELL]


def clean_table(columns: Any, rows: Any) -> Dict[str, Any]:
    """把前端传来的表结构规整到合法范围内（列数/行数/字数都有上限）。"""
    cols = [clean_cell(c) for c in (columns or [])][:MAX_COLS]
    cols = [c or ("列%d" % (i + 1)) for i, c in enumerate(cols)]
    if not cols:
        cols = list(DEFAULT["columns"])
    out_rows: List[List[str]] = []
    for r in (rows or [])[:MAX_ROWS]:
        if not isinstance(r, (list, tuple)):
            r = []
        line = [clean_cell(r[i]) if i < len(r) else "" for i in range(len(cols))]
        out_rows.append(line)
    if not out_rows:
        out_rows = [["" for _ in cols]]
    return {"columns": cols, "rows": out_rows}


def load() -> Dict[str, Any]:
    """读名单；文件不存在/损坏时回落到默认名单（不抛错，界面照常能看）。"""
    p = _path()
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            t = clean_table(d.get("columns"), d.get("rows"))
            t["updated_at"] = str(d.get("updated_at") or "")
            return t
        except Exception:  # noqa: BLE001 —— 文件坏了就回默认，不挡界面
            pass
    return {"columns": list(DEFAULT["columns"]),
            "rows": [list(r) for r in DEFAULT["rows"]], "updated_at": ""}


def save(columns: Any, rows: Any) -> Dict[str, Any]:
    """保存名单（调用方必须先确认已解锁）。原子写：先写 .tmp 再 os.replace。"""
    t = clean_table(columns, rows)
    t["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    p = _path()
    with _LOCK:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(t, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    return t


def summary() -> Dict[str, Any]:
    """给 /api/team 用：表 + 更新日期 + 已填行数 + 上限。"""
    t = load()
    filled = sum(1 for r in t["rows"] if any(str(c).strip() for c in r))
    return {"columns": t["columns"], "rows": t["rows"],
            "updated_at": t.get("updated_at", ""),
            "cols": len(t["columns"]), "rows_count": len(t["rows"]),
            "filled": filled, "max_cols": MAX_COLS, "max_rows": MAX_ROWS}
