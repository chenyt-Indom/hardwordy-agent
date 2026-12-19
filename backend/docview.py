# -*- coding: utf-8 -*-
"""docx → HTML：让沙箱预览直接显示「Word 里真实长什么样」。

用户 2026-12-20：「预览我是要直接看到正在操作的 Word 当前实时真实的界面」。
之前沙箱预览只把 docx 正文抽成 600 字纯文本 —— 看不出排版。
这里按 Word 里的真实排版渲染成 A4 白纸（标题层级 / 字号 / 颜色 / 加粗 /
表格 / 图片 / 背景色），前端用 iframe 显示，任务进行中轮询刷新。
"""

from __future__ import annotations

import base64
import html
import os

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

_CSS = """
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:#e6e9ee;font-family:"Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif;color:#1f2937}
.page{width:100%;max-width:794px;margin:14px auto;background:#fff;box-shadow:0 2px 14px rgba(15,23,42,.18);padding:48px 58px;min-height:760px;font-size:15px;line-height:1.7}
h1{font-size:24px;font-weight:700;margin:18px 0 10px;padding-bottom:6px;border-bottom:2px solid #c7d2e0}
h2{font-size:20px;font-weight:700;margin:16px 0 8px}
h3{font-size:17px;font-weight:700;margin:14px 0 6px}
h4{font-size:15px;font-weight:700;margin:12px 0 6px}
p{margin:0 0 8px}
.dw-tbl{width:100%;border-collapse:collapse;margin:10px 0 14px;font-size:13.5px}
.dw-tbl td{border:1px solid #94a3b8;padding:5px 8px;vertical-align:top}
.dw-img{max-width:100%;display:block;margin:8px auto}
.dw-bg{padding:8px 12px;border-left:4px solid #3b82f6;background:#eff6ff;margin:8px 0}
"""


def esc(s) -> str:
    return html.escape(str(s or ""), quote=True)


def outline_level(p) -> int:
    try:
        pPr = p._p.pPr
        if pPr is not None:
            el = pPr.find(qn("w:outlineLvl"))
            if el is not None:
                v = el.get(qn("w:val"))
                if v is not None:
                    return int(v) + 1
    except Exception:                                       # noqa: BLE001
        return 0
    return 0


def align_of(p) -> str:
    try:
        a = p.alignment
        if a is None:
            return ""
        s = str(a)
        if "CENTER" in s:
            return "center"
        if "RIGHT" in s:
            return "right"
        if "JUSTIFY" in s:
            return "justify"
    except Exception:                                       # noqa: BLE001
        return ""
    return ""


def para_bg(p) -> str:
    try:
        pPr = p._p.pPr
        if pPr is not None:
            shd = pPr.find(qn("w:shd"))
            if shd is not None:
                fill = shd.get(qn("w:fill"))
                if fill and fill.upper() not in ("FFFFFF", "AUTO", "NONE"):
                    return "#" + fill
    except Exception:                                       # noqa: BLE001
        return ""
    return ""


def cell_bg(cell) -> str:
    try:
        tcPr = cell._tc.tcPr
        if tcPr is not None:
            shd = tcPr.find(qn("w:shd"))
            if shd is not None:
                fill = shd.get(qn("w:fill"))
                if fill and fill.upper() not in ("FFFFFF", "AUTO", "NONE"):
                    return fill
    except Exception:                                       # noqa: BLE001
        return ""
    return ""


def run_html(run) -> str:
    t = esc(run.text)
    if not t:
        return ""
    t = t.replace("\n", "<br>")
    st = []
    try:
        if run.bold:
            st.append("font-weight:700")
        if run.italic:
            st.append("font-style:italic")
        if run.underline:
            st.append("text-decoration:underline")
        if run.font and run.font.size is not None:
            st.append("font-size:%.1fpx" % (run.font.size.pt * 1.333))
        try:
            if run.font and run.font.color and run.font.color.rgb is not None:
                st.append("color:#" + str(run.font.color.rgb))
        except Exception:                                   # noqa: BLE001
            pass
        try:
            if getattr(run.font, "highlight_color", None) is not None:
                st.append("background:#fff59d")
        except Exception:                                   # noqa: BLE001
            pass
    except Exception:                                       # noqa: BLE001
        pass
    if st:
        return '<span style="%s">%s</span>' % (";".join(st), t)
    return t


def images_in(p, doc):
    out = []
    try:
        for blip in p._p.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            if not rid:
                continue
            try:
                part = doc.part.related_parts[rid]
                b = part.blob
                mime = getattr(part, "content_type", "") or "image/png"
                out.append('<img class="dw-img" src="data:%s;base64,%s" alt="">' % (
                    mime, base64.b64encode(b).decode("ascii")))
            except Exception:                               # noqa: BLE001
                continue
    except Exception:                                       # noqa: BLE001
        return out
    return out


def para_html(p, doc) -> str:
    text = "".join(run_html(r) for r in p.runs)
    imgs = images_in(p, doc)
    if not text.strip() and not imgs:
        return ""
    style = []
    al = align_of(p)
    if al:
        style.append("text-align:" + al)
    try:
        fli = p.paragraph_format.first_line_indent
        if fli is not None and fli.pt > 0:
            style.append("text-indent:%.1fpx" % (fli.pt * 1.333))
    except Exception:                                       # noqa: BLE001
        pass
    try:
        sb = p.paragraph_format.space_before
        sa = p.paragraph_format.space_after
        if sb is not None:
            style.append("margin-top:%.1fpx" % (sb.pt * 1.333))
        if sa is not None:
            style.append("margin-bottom:%.1fpx" % (sa.pt * 1.333))
    except Exception:                                       # noqa: BLE001
        pass
    st = (' style="%s"' % ";".join(style)) if style else ""
    body = text + "".join(imgs)
    lvl = outline_level(p)
    if 1 <= lvl <= 4:
        return "<h%d%s>%s</h%d>" % (lvl, st, body, lvl)
    bg = para_bg(p)
    if bg:
        return '<div class="dw-bg" style="background:%s">%s</div>' % (bg, body)
    return "<p%s>%s</p>" % (st, body)


def table_html(tbl) -> str:
    rows_html = []
    for row in tbl.rows:
        cells = []
        for cell in row.cells:
            parts = []
            for p in cell.paragraphs:
                for r in p.runs:
                    parts.append(run_html(r))
            txt = "".join(parts)
            fill = cell_bg(cell)
            cs = (' style="background:#%s"' % fill) if fill else ""
            cells.append("<td%s>%s</td>" % (cs, txt))
        rows_html.append("<tr>%s</tr>" % "".join(cells))
    return '<table class="dw-tbl">%s</table>' % "".join(rows_html)


def docx_to_html(rel: str) -> dict:
    """生成文库里的 .docx → 可直接放进 iframe 的完整 HTML。"""
    try:
        from . import doclib as _dl
        path = _dl.file_path(str(rel or "").strip())
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": "找不到文件：%s" % e}
    if not os.path.isfile(path):
        return {"ok": False, "error": "文件不存在"}
    if not path.lower().endswith(".docx"):
        return {"ok": False, "error": "不是 .docx 文件"}
    try:
        doc = Document(path)
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "error": "打不开这个 docx：%s" % e}

    parts = []
    nblk = 0
    for child in doc.element.body.iterchildren():
        try:
            if child.tag == qn("w:p"):
                h = para_html(Paragraph(child, doc), doc)
            elif child.tag == qn("w:tbl"):
                h = table_html(Table(child, doc))
            else:
                continue
        except Exception:                                   # noqa: BLE001
            continue
        if h:
            parts.append(h)
            nblk += 1

    body = "".join(parts) or "<p>（空文档）</p>"
    out = ("<!doctype html><html><head><meta charset='utf-8'>"
           "<style>%s</style></head><body><div class='page'>%s</div></body></html>"
           % (_CSS, body))
    return {"ok": True, "html": out, "blocks": nblk, "chars": len(out)}
