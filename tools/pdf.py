"""The plan's PDF, made from its page with ReportLab: no browser, the same on Windows and on a Mac.

write_pdf(page, file) reads the page map.build_map or multiday.page wrote (with the printed map
pictures) and lays it out on letter paper. The content is the page's, so a new line, row or table needs
nothing here; the look is this file's, after the page's print style, with sizes in its CSS px. It knows
the elements those pages use (headings, paragraphs, lists, tables, pictures, the warnings box, the
legend's symbols, the anchorages' numbers, a trip's day boxes); any other is read as a plain block of its
contents. tools/selftest.py compares the PDF's words and links with the page's.

The fonts are in tools/fonts/ (free to pass on, licences beside them): Archivo, the page's own type, as
fixed weights made from its variable font, and DejaVu Sans for a character Archivo lacks (⚠).

CLI:  uv run -m tools.pdf --check map.html plan.pdf     what the page says that the PDF lacks (exit code 1)
      (making one: uv run -m tools.map route.json --pdf plan.pdf)
"""
from __future__ import annotations

import argparse
import base64
import re
import sys
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr
from reportlab import rl_config
from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, Image, PageBreak, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

from .common import utf8_console, write_atomic

rl_config.useA85 = 0        # pictures kept as they are, not written as text (25 % smaller files)
FONTS = Path(__file__).resolve().parent / "fonts"
MARGIN_X, MARGIN_Y = 5.4 * mm, 7 * mm       # as map.PRINT_PAGE

PX = 0.75                   # a CSS px in points
INK, SOFT, RULE, LINK = "#101418", "#5b6670", "#d9dee2", "#0b57a8"
COLOR = {"r-good": "#1b7f3b", "r-bad": "#b3261e", "r-not-advised": "#b3261e", "r-great": "#0b5d2a",
         "r-acceptable": "#a35f00", "minus": "#b3261e", "red": "#cc0000"}
for n, f in {"L": "Regular", "LB": "Bold", "LI": "Italic", "LS": "SemiBold", "LT": "Title"}.items():
    pdfmetrics.registerFont(TTFont(n, str(FONTS / f"Archivo-{f}.ttf")))
pdfmetrics.registerFont(TTFont("DJ", str(FONTS / "DejaVuSans.ttf")))
pdfmetrics.registerFontFamily("L", normal="L", bold="LB", italic="LI", boldItalic="LI")
for n in ("LS", "LT", "DJ"):
    pdfmetrics.registerFontFamily(n, normal=n, bold="LB" if n == "LS" else n, italic=n, boldItalic=n)
HAS, HAS2 = (           # the characters each has
    pdfmetrics.getFont(n).face.charToGlyph for n in ("L", "DJ"))
VOID = {"img", "br", "meta", "link", "polyline", "path", "circle", "line", "input", "hr"}
SKIP = {"script", "style", "head", "title"}


class Node:
    __slots__ = ("tag", "at", "kids")

    def __init__(self, tag, at=()):
        self.tag, self.at, self.kids = tag, dict(at), []

    @property
    def cls(self):
        return (self.at.get("class") or "").split()

    def find(self, tag):
        for k in self.kids:
            if isinstance(k, Node):
                if k.tag == tag:
                    yield k
                yield from k.find(tag)


class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, at):
        n = Node(tag, at)
        self.stack[-1].kids.append(n)
        if tag not in VOID:
            self.stack.append(n)

    def handle_startendtag(self, tag, at):
        self.stack[-1].kids.append(Node(tag, at))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, d):
        self.stack[-1].kids.append(d)


def text(s: str) -> str:
    """Text as paragraph markup; a character the main font lacks in the second font."""
    if s.isascii():
        return escape(s)
    out = []
    for c in s:
        if ord(c) < 127 or ord(c) in HAS or c in "\xa0\u200b":
            out.append(escape(c))
        else:
            out.append(f'<font name="DJ">{c if ord(c) in HAS2 else "?"}</font>')
    return "".join(out)


def inline(n, size: float, nowrap=False) -> str:
    if isinstance(n, str):
        s = re.sub(r"[ \t\r\n]+", " ", n)
        return text(s.replace(" ", "\xa0") if nowrap else s)
    nowrap = nowrap or "nw" in n.cls
    if n.tag in SKIP or n.tag == "svg":
        return ""
    if n.tag == "br":
        return "<br/>"
    if "gap" in n.cls:
        return "\xa0" * 8
    small = size * 0.83 if n.tag == "small" else 13 * PX if "small" in n.cls else size
    s = "".join(inline(k, small, nowrap) for k in n.kids)
    if n.tag == "a" and n.at.get("href"):
        s = f'<a href={quoteattr(n.at["href"])} color="{LINK}"><u>{s}</u></a>'
    if n.tag in ("i", "em"):
        s = f"<i>{s}</i>"
    if n.tag in ("b", "strong") or "red" in n.cls:
        s = f"<b>{s}</b>"
    for c in n.cls:
        if c in COLOR:
            s = f'<font color="{COLOR[c]}">{s}</font>'
    if n.tag == "small":
        s = f'<font size="{small:.2f}">{s}</font>'
    return s


def style(px: float, lead=1.5, color=INK, font="L", **kw) -> ParagraphStyle:
    kw.setdefault("alignment", TA_LEFT)
    return ParagraphStyle(f"s{px}{color}{font}", fontName=font, fontSize=px * PX, leading=px * PX * lead,
                          textColor=HexColor(color), splitLongWords=1, **kw)


def para(n, st, markup=None):
    return Paragraph(markup if markup is not None else "".join(inline(k, st.fontSize) for k in n.kids).strip(), st)


class KeepWithNext(CondPageBreak):
    """Before a heading: a new page when what follows it would not start on this one (keep_headings)."""
    def __init__(self):
        super().__init__(0)


def keep_headings(out: list, aw: float) -> list:
    """Every heading's room: itself with the first line after it, or a table's head and first two rows."""
    for i, f in enumerate(out):
        if not isinstance(f, KeepWithNext):
            continue
        need, texts = 0.0, 0
        for g in out[i + 1:i + 8]:
            if isinstance(g, (PageBreak, CondPageBreak)):
                break
            h = g.wrap(aw, 9999)[1] + g.getSpaceBefore()
            if isinstance(g, Table):
                need += sum(g._rowHeights[:g.repeatRows + 2])
                break
            need += h
            texts += not isinstance(g, Spacer)
            if texts == 2:
                break
        f.height = min(need, (letter[1] - 2 * MARGIN_Y) / 2)
    return out


class Badge(Flowable):
    """The numbered circle of an anchorage."""
    def __init__(self, s, color):
        super().__init__()
        self.s, self.color = s, color
        self.width = self.height = 24 * PX

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c, r = self.canv, self.width / 2
        c.setStrokeColor(HexColor("#b4b8bb")); c.setLineWidth(0.6); c.circle(r, r, r, stroke=1, fill=0)
        c.setFillColor(HexColor(self.color)); c.circle(r, r, r - 1.7, stroke=0, fill=1)
        c.setFillColor(white); c.setFont("LB", 13 * PX); c.drawCentredString(r, r - 13 * PX * 0.35, self.s)


class Symbol(Flowable):
    """A legend's small drawing: polylines, M/L/H paths and circles."""
    def __init__(self, svg):
        super().__init__()
        self.svg = svg
        self.width, self.height = float(svg.at["width"]) * PX, float(svg.at["height"]) * PX

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.translate(0, self.height); c.scale(PX, -PX); c.setLineCap(1); c.setLineJoin(1)
        full = lambda h: "#" + "".join(x * 2 for x in h[1:]) if len(h) == 4 else h
        for tag in ("polyline", "path", "circle"):
            for e in self.svg.find(tag):
                c.setStrokeColor(HexColor(full(e.at["stroke"]))); c.setLineWidth(float(e.at["stroke-width"]))
                if tag == "circle":
                    c.setFillColor(HexColor(full(e.at["fill"])))
                    c.circle(*(float(e.at[k]) for k in ("cx", "cy", "r")), stroke=1, fill=1)
                    continue
                p, x, y = c.beginPath(), 0.0, 0.0
                d = e.at.get("d") or "M" + e.at["points"].replace(" ", "L")
                for op, a in re.findall(r"([MLHV])([^MLHV]*)", d):
                    v = [float(q) for q in re.findall(r"-?[\d.]+", a)]
                    x, y = (v[0], y) if op == "H" else (x, v[0]) if op == "V" else v[:2]
                    (p.moveTo if op == "M" else p.lineTo)(x, y)
                c.drawPath(p, stroke=1, fill=0)


class Row(Flowable):
    """Items side by side, wrapped to the next line when full (flex-wrap)."""
    def __init__(self, items, gap, vgap=1.5):          # items: each a list of flowables set beside each other
        super().__init__()
        self.items, self.gap, self.vgap = items, gap, vgap

    def wrap(self, aw, ah):
        x = y = line = 0.0
        self.at = []
        for it in self.items:
            size = [f.wrap(min(aw, natural(f)), ah) for f in it]
            w, h = sum(s[0] for s in size) + 3 * (len(it) - 1), max(s[1] for s in size)
            if x and x + w > aw:
                x, y, line = 0.0, y + line + self.vgap, 0.0
            for f, s in zip(it, size):
                self.at.append((f, x, y, s[1], h)); x += s[0] + 3
            x += self.gap - 3
            line = max(line, h)
        self.width, self.height = aw, y + line
        return aw, self.height

    def draw(self):
        for f, x, y, h, line in self.at:
            f.drawOn(self.canv, x, self.height - y - (line + h) / 2)


def natural(f) -> float:
    """The width of a flowable on one line."""
    return widths(f)[1] + 0.5 if isinstance(f, Paragraph) else f.width


def widths(p) -> tuple[float, float]:
    """A cell's least width (its longest word) and its width on one line."""
    if not isinstance(p, Paragraph):
        return p.width, p.width
    least = full = here = word = 0.0
    for fr in p.frags:
        if getattr(fr, "lineBreak", False):
            full, here = max(full, here), 0.0
            continue
        sw = lambda s: pdfmetrics.stringWidth(s, fr.fontName, fr.fontSize)
        here += sw(fr.text)
        parts = fr.text.split(" ")
        for i, s in enumerate(parts):
            word = (word if i == 0 else 0.0) + sw(s)
            least = max(least, word)
    return least, max(full, here)


def table(n, aw: float):
    th, td = style(9.5, color=SOFT, font="LS"), style(9.5)
    bold, minus = style(9.5, font="LS"), style(9.5, color=COLOR["minus"], font="LS")
    rows, heads = [], 0
    for tr in n.find("tr"):
        cells = []
        for c in tr.kids:
            if not isinstance(c, Node):
                continue
            badge = next((s for s in c.find("span") if "an" in s.cls), None)
            if badge:
                cells.append(Badge("".join(badge.kids), re.search(r"#\w+", badge.at["style"])[0]))
            else:
                st = th if c.tag == "th" else minus if "minus" in c.cls else bold if "win-best" in tr.cls else td
                cells.append(para(c, st, "".join(inline(k, st.fontSize, "nw" in c.cls) for k in c.kids)))
        heads += all(c.tag == "th" for c in tr.kids if isinstance(c, Node))
        rows.append(cells)
    cols = max(map(len, rows))
    padx, pady = 5 * PX, 3 * PX
    lo, hi = [0.0] * cols, [0.0] * cols
    for r in rows:
        for i, c in enumerate(r):
            a, b = widths(c)
            lo[i], hi[i] = max(lo[i], a + 2 * padx + 0.6), max(hi[i], b + 2 * padx + 0.6)
    # as a browser does: every column its least width, the rest shared by what each still wants
    if sum(hi) <= aw:
        w = [h * aw / sum(hi) for h in hi]
    elif sum(lo) >= aw:
        w = [x * aw / sum(lo) for x in lo]
    else:
        k = (aw - sum(lo)) / (sum(hi) - sum(lo))
        w = [a + (b - a) * k for a, b in zip(lo, hi)]
    t = Table(rows, colWidths=w, repeatRows=heads, splitInRow=1, hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), padx),
                           ("RIGHTPADDING", (0, 0), (-1, -1), padx), ("TOPPADDING", (0, 0), (-1, -1), pady),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), pady + 1),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.75, HexColor(RULE))]))
    return t


def bullets(n, px, bullet="•", gap=4, indent=20, lead=1.5):
    back = 13 if bullet == "•" else 16
    st = style(px, lead, spaceBefore=gap * PX, leftIndent=indent * PX, bulletIndent=(indent - back) * PX,
               bulletFontName="DJ" if bullet == "⚠" else "L", bulletFontSize=px * PX)
    return [Paragraph("".join(inline(k, st.fontSize) for k in li.kids).strip(), st, bulletText=bullet) for li in n.find("li")]


def box(flow, aw, border, fill=None, pad=(9, 14), width=3, radius=4.5):
    t = Table([[f] for f in flow], colWidths=[aw])
    y, x = pad[0] * PX, pad[1] * PX
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), width, HexColor(border)), ("ROUNDEDCORNERS", [radius] * 4),
                           ("LEFTPADDING", (0, 0), (-1, -1), x), ("RIGHTPADDING", (0, 0), (-1, -1), x),
                           ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
                           ("TOPPADDING", (0, 0), (-1, 0), y), ("BOTTOMPADDING", (0, -1), (-1, -1), y)]
                          + ([("BACKGROUND", (0, 0), (-1, -1), HexColor(fill))] if fill else [])))
    return t


def flow(n, aw: float, accent: str) -> list:
    """The flowables of a block."""
    out = []
    for k in n.kids:
        if isinstance(k, str):
            if k.strip():
                out.append(Paragraph(text(k.strip()), style(11)))
            continue
        c = k.cls
        if k.tag in SKIP or "dz" in c or k.at.get("id") == "map":
            continue
        if k.tag == "h1":
            big = 20 if any("days" in d.cls for d in n.find("div")) else 26       # a trip's page, a plan's
            out += [Spacer(0, 3 if big == 26 else 0), para(k, style(big, 1.05 if big == 26 else 1.35, font="LT")), Spacer(0, (8 if big == 26 else 2) * PX)]
        elif k.tag == "h2":
            m = re.search(r"margin-top:(\d+)px", k.at.get("style", ""))
            out += [KeepWithNext(), Spacer(0, float(m[1]) * PX if m else 0),
                    para(k, style(15, 1.5, font="LB")), Spacer(0, (2 if "marine" in n.cls else 10) * PX)]
        elif "eta" in c:
            m = "".join(f'<font color="{accent}">{inline(x, 17 * PX)}</font>' if isinstance(x, Node) and x.tag == "b"
                        else inline(x, 17 * PX) for x in k.kids)
            out.append(Paragraph(m, style(17, font="LB")))
        elif "figs" in c:
            items = [[Paragraph(f'<font color="{SOFT}">{inline(li.kids[0], 11)}</font><br/><font size="{15 * PX}"><b>'
                                f'{inline(li.kids[1], 11)}</b></font>', style(11, 1.6))] for li in k.find("li")]
            out += [Spacer(0, 10 * PX), Row(items, 28 * PX), Spacer(0, 11 * PX)]
        elif "legend" in c:
            items = []
            for s in (x for x in k.kids if isinstance(x, Node)):
                items.append([Symbol(g) for g in s.find("svg")] + [Paragraph(inline(s, 13 * PX).strip(), style(13, color=SOFT))])
            out += [Spacer(0, 6 * PX), Row(items, 10 * PX)]
        elif "warn" in c:
            red = style(15, 1.5, "#a31600", "LB", spaceAfter=4)
            inner = [para(h, red) for h in k.find("h2")] + [p for u in k.find("ul") for p in bullets(u, 11, "⚠")]
            out += [Spacer(0, 10 * PX), box(inner, aw, "#c21a00", "#fff1ec")]
        elif "marine" in c:
            out.append(Spacer(0, 8 * PX))
            for x in (x for x in k.kids if isinstance(x, Node)):
                out += [Row([[Paragraph(inline(li, 11 * PX), style(11))] for li in x.find("li")], 18 * PX, 4), Spacer(0, 4)] if x.tag == "ul" \
                    else flow_one(x, aw, accent)
        elif "days" in c:
            days = [x for x in k.kids if isinstance(x, Node)]
            per = min(len(days), int((aw / PX + 12) // 264))      # min-width 230 + padding + border + gap
            for i in range(0, len(days), per):
                row = days[i:i + per]
                w = (aw - 12 * PX * (len(row) - 1)) / len(row)
                boxes = [box(day(d), w, "#99aabb", pad=(10, 10), width=1.5) for d in row]
                hs = [b.wrap(w, 9999)[1] for b in boxes]
                out.append(Spacer(0, 12 * PX))
                if len(row) > 1 and max(hs) < 650:
                    boxes = [box(day(d) + [Spacer(0, max(hs) - h - 3)], w, "#99aabb", pad=(10, 10), width=1.5)
                             if max(hs) - h > 3 else b for b, d, h in zip(boxes, row, hs)]
                    t = Table([sum(([b, ""] for b in boxes), [])[:-1]], colWidths=([w, 12 * PX] * len(row))[:-1])
                    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")] + [(p, (0, 0), (-1, -1), 0) for p in
                                          ("LEFTPADDING", "RIGHTPADDING", "TOPPADDING", "BOTTOMPADDING")]))
                    out.append(t)
                else:
                    for d, h in zip(row, hs):
                        out.append(CondPageBreak(min(box(day(d), aw, "#99aabb", pad=(10, 10)).wrap(aw, 9999)[1], 700)))
                        out += [box(day(d), aw, "#99aabb", pad=(10, 10), width=1.5), Spacer(0, 6)]
        elif k.tag == "table":
            out.append(table(k, aw))
        elif k.tag == "ul":
            why = "why" in c
            out += ([Spacer(0, 6 * PX)] if why else []) + bullets(k, 13 if why else 11, gap=2 if why else 4)
        elif k.tag == "figure":
            for im in k.find("img"):
                w, h = float(im.at["width"]), float(im.at["height"])
                raw = BytesIO(base64.b64decode(im.at["src"].split(",", 1)[1]))
                k2 = min(1.0, (letter[1] - 2 * MARGIN_Y) / (aw * h / w))       # never taller than the page
                out += [PageBreak(), Image(raw, aw * k2, aw * h / w * k2)]
        elif k.tag == "p":
            if "small" in c:
                out.append(Spacer(0, 13 * PX))
            st = (style(13, color=SOFT, font="LS") if "boat" in c else style(11, color=SOFT, font="LI") if "prompt" in c
                  else style(11, color=SOFT) if "src" in c else style(13, color=SOFT) if "small" in c
                  else style(14, 1.35, "#4a545c") if "sub" in c else style(14, 1.35) if "note" in c else style(11))
            out += [para(k, st), Spacer(0, (2 if "sub" in c else 10 if "prompt" in c else 6 if c else 3) * PX)]
        else:                                          # section, div
            if {"notes", "legs", "assum", "sources"} & set(c):
                out.append(Spacer(0, 14 * PX))
            out += flow(k, aw, accent)
    return out


def flow_one(x, aw, accent):
    n = Node("div")
    n.kids = [x]
    return flow(n, aw, accent)


def day(d) -> list:
    out = []
    for k in d.kids:
        if k.tag == "h2":
            out.append(para(k, style(15, 1.35, font="LB")))
        elif k.tag == "ul":
            out += bullets(k, 14, gap=2, indent=18, lead=1.35)
        else:
            out.append(para(k, style(14, 1.35)))
    return out


def write_pdf(page: str, pdf_file: str | Path) -> Path:
    """The page (its HTML) as a PDF file, written whole or not at all; its folder is made if missing."""
    tree = Tree()
    tree.feed(page)
    body = next(tree.root.find("body"))
    aw = letter[0] - 2 * MARGIN_X
    accent = re.search(r"--accent:(#\w+)", page)
    title = next(tree.root.find("title"), None)
    buf = BytesIO()
    doc = BaseDocTemplate(buf, pagesize=letter, title="".join(title.kids) if title else "", author="", lang="en")
    doc.addPageTemplates(PageTemplate(frames=[Frame(MARGIN_X, MARGIN_Y, aw, letter[1] - 2 * MARGIN_Y, 0, 0, 0, 0)]))
    out = keep_headings(flow(body, aw, accent[1] if accent else INK), aw)
    while out and isinstance(out[-1], Spacer):     # a gap after the last line would start an empty page when the page is full
        out.pop()
    for i in range(len(out) - 1, 0, -1):           # nor may one before a page break (the map after a full page 1)
        if isinstance(out[i], PageBreak):
            while i and isinstance(out[i - 1], Spacer):
                i -= 1
                del out[i]
    doc.build(out)
    write_atomic(pdf_file, buf.getvalue())
    return Path(pdf_file).resolve()


def lost(page: str, pdf_file: str | Path) -> list[str]:
    """What the page says or links to that the PDF lacks: each text that is not in the PDF letter for
    letter (spaces and line ends aside), each missing address. What only the screen shows is left out."""
    from pypdf import PdfReader
    r = PdfReader(str(pdf_file))
    bare = lambda s: re.sub(r"\s+", "", s)
    have = bare("".join(p.extract_text() for p in r.pages))
    uris = {a.get("/A", {}).get("/URI") for p in r.pages for a in (x.get_object() for x in p.get("/Annots") or [])}
    tree = Tree()
    tree.feed(page)
    out = []

    def walk(n: Node) -> None:
        if n.tag in SKIP or {"dz", "printnote"} & set(n.cls) or n.at.get("id") == "map":
            return
        if n.tag == "a" and n.at.get("href") and n.at["href"] not in uris:
            out.append(f"link {n.at['href']}")
        for k in n.kids:
            if isinstance(k, Node):
                walk(k)
            elif bare(k) and bare(k) not in have:
                out.append(k.strip())
    walk(next(tree.root.find("body")))
    return out


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", nargs=2, metavar=("PAGE", "PDF"), required=True)
    a = ap.parse_args()
    missing = lost(Path(a.check[0]).read_text(encoding="utf-8"), a.check[1])
    print("\n".join(["The PDF lacks:"] + missing) if missing else "The PDF has every word and link of the page")
    sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
