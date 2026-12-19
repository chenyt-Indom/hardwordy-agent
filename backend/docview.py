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


# ------------------------------------------------------------------ PPTX
_PPT_CSS = """
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:#e6e9ee;font-family:"Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif;color:#1f2937}
.slides{padding:14px 12px}
.slide{position:relative;background:#fff;border-radius:8px;box-shadow:0 2px 12px rgba(15,23,42,.18);margin:0 auto 14px;padding:26px 34px 34px;min-height:300px}
.slide .sno{position:absolute;right:14px;bottom:10px;font-size:11px;color:#94a3b8}
.slide h1{font-size:22px;font-weight:700;margin:0 0 12px;padding:0 0 8px;border-bottom:2px solid #e2e8f0}
.slide ul{margin:0 0 8px;padding-left:22px}
.slide li{font-size:14px;line-height:1.75;margin:3px 0}
.slide p{font-size:14px;line-height:1.7;margin:0 0 6px}
.slide .pimg{max-width:100%;max-height:240px;display:block;margin:8px auto;border-radius:4px}
.slide .dw-tbl{width:100%;border-collapse:collapse;margin:8px 0;font-size:12.5px}
.slide .dw-tbl td{border:1px solid #94a3b8;padding:4px 7px;vertical-align:top}
"""


def _iter_shapes(shapes):
    """展平组合形状（group），保持原有顺序。"""
    for sh in shapes:
        try:
            if getattr(sh, "shape_type", None) == 6:        # GROUP
                for s2 in _iter_shapes(sh.shapes):
                    yield s2
                continue
        except Exception:                                       # noqa: BLE001
            pass
        yield sh


def pptx_to_html(rel: str) -> dict:
    """生成文库里的 .pptx → 可直接放进 iframe 的 HTML（每页一张白卡片）。"""
    try:
        from . import doclib as _dl
        path = _dl.file_path(str(rel or "").strip())
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "error": "找不到文件：%s" % e}
    if not os.path.isfile(path):
        return {"ok": False, "error": "文件不存在"}
    if not path.lower().endswith((".pptx", ".pptm")):
        return {"ok": False, "error": "不是 .pptx 文件"}
    try:
        from pptx import Presentation
        prs = Presentation(path)
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "error": "打不开这个 pptx：%s" % e}

    slides_html = []
    img_budget = 6 * 1024 * 1024
    total = 0
    for idx, slide in enumerate(prs.slides, 1):
        blocks = []
        title_done = False
        for sh in _iter_shapes(slide.shapes):
            try:
                if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                    paras = [p.text.strip() for p in sh.text_frame.paragraphs]
                    paras = [t for t in paras if t]
                    if not paras:
                        continue
                    txt = "\n".join(paras)
                    is_ph = bool(getattr(sh, "is_placeholder", False))
                    if not title_done and ((is_ph and len(txt) <= 90)
                                           or (not blocks and len(paras) == 1 and len(txt) <= 40)):
                        blocks.append("<h1>%s</h1>" % esc(txt))
                        title_done = True
                    else:
                        blocks.append("<ul>%s</ul>" % "".join("<li>%s</li>" % esc(t) for t in paras))
                elif getattr(sh, "has_table", False) and sh.has_table:
                    rows = []
                    for row in sh.table.rows:
                        cells = [esc(c.text.strip()) for c in row.cells]
                        rows.append("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in cells))
                    blocks.append('<table class="dw-tbl">%s</table>' % "".join(rows))
                elif getattr(sh, "shape_type", None) == 13:      # PICTURE
                    if img_budget > 0:
                        try:
                            img = sh.image
                            blob = img.blob
                            if len(blob) <= img_budget:
                                img_budget -= len(blob)
                                total += 1
                                b64 = base64.b64encode(blob).decode("ascii")
                                blocks.append('<img class="pimg" src="data:%s;base64,%s">'
                                              % (img.content_type, b64))
                        except Exception:                          # noqa: BLE001
                            pass
            except Exception:                                      # noqa: BLE001
                continue
        if not blocks:
            blocks.append("<p style='color:#94a3b8'>（本页无文字内容）</p>")
        slides_html.append('<div class="slide">%s<span class="sno">%d / %d</span></div>'
                           % ("".join(blocks), idx, len(prs.slides)))

    body = "".join(slides_html) or "<p>（空演示文稿）</p>"
    out = ("<!doctype html><html><head><meta charset='utf-8'><style>%s</style></head>"
           "<body><div class='slides'>%s</div></body></html>" % (_PPT_CSS, body))
    return {"ok": True, "html": out, "blocks": len(slides_html), "chars": len(out)}


# ------------------------------------------------------------------ XLSX
_XLS_CSS = """
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:#eef2f6;font-family:"Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif;color:#1f2937}
.xwrap{padding:14px 12px}
.xsh{margin:14px 4px 6px;font-size:15px;font-weight:700;color:#0f172a}
.xsh:first-child{margin-top:2px}
.xgrid{border-collapse:collapse;background:#fff;font-size:12.5px;box-shadow:0 1px 6px rgba(15,23,42,.1)}
.xgrid th{background:#eef2ff;border:1px solid #cbd5e1;padding:5px 8px;font-weight:700;text-align:left;white-space:nowrap}
.xgrid td{border:1px solid #dbe2ea;padding:4px 8px;vertical-align:top}
.xgrid tr:nth-child(even) td{background:#f8fafc}
.xmore{margin:4px 4px 0;font-size:11.5px;color:#94a3b8}
"""


def xlsx_to_html(rel: str) -> dict:
    """生成文库里的 .xlsx → 可直接放进 iframe 的 HTML（每个工作表一张表）。"""
    try:
        from . import doclib as _dl
        path = _dl.file_path(str(rel or "").strip())
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "error": "找不到文件：%s" % e}
    if not os.path.isfile(path):
        return {"ok": False, "error": "文件不存在"}
    if not path.lower().endswith((".xlsx", ".xlsm")):
        return {"ok": False, "error": "不是 .xlsx 文件"}
    try:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True, read_only=True)
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "error": "打不开这个 xlsx：%s" % e}

    parts = []
    nsheet = 0
    for ws in wb.worksheets:
        try:
            maxr = min(int(ws.max_row or 1), 200)
            maxc = min(int(ws.max_column or 1), 24)
            rows = [r for r in ws.iter_rows(min_row=1, max_row=maxr, max_col=maxc, values_only=True)]
        except Exception:                                       # noqa: BLE001
            continue
        if not rows or all(all(v is None for v in r) for r in rows):
            continue
        trs = []
        for ri, r in enumerate(rows):
            tds = []
            for v in r:
                if v is None:
                    v = ""
                elif isinstance(v, float) and v.is_integer():
                    v = int(v)
                tag = "th" if ri == 0 else "td"
                tds.append("<%s>%s</%s>" % (tag, esc(v), tag))
            trs.append("<tr>%s</tr>" % "".join(tds))
        more = ""
        try:
            if (ws.max_row or 0) > maxr:
                more = '<div class="xmore">仅预览前 %d 行（共 %d 行）</div>' % (maxr, ws.max_row)
        except Exception:                                       # noqa: BLE001
            pass
        parts.append('<div class="xsh">%s</div><table class="xgrid">%s</table>%s'
                     % (esc(ws.title), "".join(trs), more))
        nsheet += 1

    body = "".join(parts) or "<p style='color:#94a3b8'>（空工作簿）</p>"
    out = ("<!doctype html><html><head><meta charset='utf-8'><style>%s</style></head>"
           "<body><div class='xwrap'>%s</div></body></html>" % (_XLS_CSS, body))
    return {"ok": True, "html": out, "blocks": nsheet, "chars": len(out)}


def doc_to_html(rel: str) -> dict:
    """按扩展名分派：.docx / .pptx / .xlsx 都渲染成 iframe 里能直接看的成品。"""
    low = str(rel or "").strip().lower()
    if low.endswith(".docx"):
        return docx_to_html(rel)
    if low.endswith((".pptx", ".pptm")):
        return pptx_to_html(rel)
    if low.endswith((".xlsx", ".xlsm")):
        return xlsx_to_html(rel)
    return {"ok": False, "error": "这种格式暂不支持成品预览（支持 docx / pptx / xlsx）"}
