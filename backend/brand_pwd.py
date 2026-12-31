# -*- coding: utf-8 -*-
"""品牌密码的强哈希存储（2027-01-01 用户要求「全部堵上」）。

旧：brand.py 里是单轮 sha256(硬编码盐 + 密码) —— 能看到源码的人可以离线爆破。
新：PBKDF2-HMAC-SHA256，随机盐 16 字节，200,000 轮，存在 data/brand_pwd.json。

· 密码本身没变，只是换了个更难爆破的存储方式；
· 不动 brand.py（那文件被品牌闸门保护着，改它要密码）；
· 校验顺序：有 PBKDF2 记录 → 用它；没有 → 返回 None，调用方回落
  brand.verify_password，旧校验通过时自动 enroll() 升级。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from typing import Any, Dict, Optional

from . import config

ROUNDS = 200_000
_LOCK = threading.Lock()


def _path() -> str:
    return config.data("brand_pwd.json")


def _read() -> Dict[str, Any]:
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def exists() -> bool:
    return bool(_read().get("hash"))


def enroll(pwd: str) -> bool:
    """把密码存成 PBKDF2 哈希（自动升级时调用）。"""
    try:
        salt = os.urandom(16)
        h = hashlib.pbkdf2_hmac("sha256", str(pwd or "").encode("utf-8"), salt, ROUNDS)
        d = {"algo": "pbkdf2_hmac_sha256", "rounds": ROUNDS,
             "salt": salt.hex(), "hash": h.hex(),
             "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        with _LOCK:
            tmp = _path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, _path())
        return True
    except Exception:
        return False


def verify(pwd: str) -> Optional[bool]:
    """True=对 / False=错 / None=还没有 PBKDF2 记录（请回落旧校验）。"""
    d = _read()
    if not d.get("hash") or not d.get("salt"):
        return None
    try:
        salt = bytes.fromhex(d["salt"])
        rounds = int(d.get("rounds") or ROUNDS)
        got = hashlib.pbkdf2_hmac("sha256", str(pwd or "").encode("utf-8"), salt, rounds)
        return hmac.compare_digest(got.hex(), str(d["hash"]))
    except Exception:
        return None
