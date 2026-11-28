# -*- coding: utf-8 -*-
"""临时：只打印 feature 用例名单（不执行），用来定位慢用例。用完即删。"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend import regress                                  # noqa: E402

base = regress._CASES + regress._load_dynamic()
names = [c["name"] for c in base if c["name"].startswith("feature.")]
_a = (sys.argv[1] if len(sys.argv) > 1 else "0").replace(",", " ").split()
lo = int(_a[0]) if _a else 0
hi = int(_a[1]) if len(_a) > 1 else len(names)
print("feature 用例共 %d 条，下面 %d~%d：" % (len(names), lo, hi - 1))
for i, n in enumerate(names):
    if lo <= i < hi:
        print("%3d  %s" % (i, n))
