#!/usr/bin/env python3
"""Generate PDF/DOCX/PPTX from README and report_source.json; never run tests.

Usage: python docs/generate_submission.py [--results path/to/results.json]
Results schema: [{"scope": "...", "command": "...", "result": "...",
                  "evidence": "actual output / artifact location"}]
Only supply observed results. Omission explicitly means not reported, not PASS.
"""
from __future__ import annotations

import argparse
import json
import re
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches as DocInches, Pt as DocPt
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    Image as PDFImage, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate,
    Spacer, Table, TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
BASENAME = "Laporan_Finpro_CoolMesh_Kelompok15"


def plain(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    return text.replace("**", "").replace("`", "")


def rich(text: str) -> str:
    return escape(plain(text)).replace("\n", "<br/>")


def blocks(markdown: str):
    """Parse the intentionally small Markdown subset used by this report."""
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line or line == "---":
            i += 1
            continue
        if line.startswith("```"):
            code = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            yield "code", "\n".join(code)
            i += 1
            continue
        heading = re.match(r"(#{2,4}) (.+)", line)
        if heading:
            yield "heading", (len(heading[1]) - 1, heading[2])
            i += 1
            continue
        image = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", line)
        if image:
            yield "image", (image[1], ROOT / image[2])
            i += 1
            continue
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            if len({len(row) for row in rows}) != 1:
                raise ValueError("Inconsistent Markdown table column count")
            yield "table", rows
            continue
        if line.startswith("- "):
            yield "bullet", line[2:]
            i += 1
            continue
        paragraph = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not lines[i].startswith(("#", "|", "!", "- ", "```")):
            paragraph.append(lines[i].strip())
            i += 1
        yield "paragraph", " ".join(paragraph)


def diagram(title: str, lines: list[str], destination: Path, arrows: bool) -> None:
    width = 1600
    margin, gap = 50, 30 if arrows else 10
    font = ImageFont.load_default(size=28)
    title_font = ImageFont.load_default(size=38)
    wrapped = [textwrap.wrap(line, width=91) for line in lines]
    heights = [max(68, len(parts) * 37 + 20) for parts in wrapped]
    height = 140 + sum(heights) + gap * (len(lines) - 1) + 35
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.text((margin, 35), title, font=title_font, fill="#12364a")
    top = 125
    for index, (parts, box_height) in enumerate(zip(wrapped, heights)):
        draw.rounded_rectangle((margin, top, width - margin, top + box_height), radius=12,
                               fill="#edf5f7", outline="#226078", width=3)
        draw.multiline_text((margin + 20, top + 12), "\n".join(parts), font=font,
                            fill="#102b39", spacing=9)
        top += box_height
        if arrows and index < len(lines) - 1:
            draw.line((width // 2, top, width // 2, top + gap - 5), fill="#226078", width=4)
            draw.polygon([(width // 2 - 8, top + gap - 13),
                          (width // 2 + 8, top + gap - 13),
                          (width // 2, top + gap - 3)], fill="#226078")
        top += gap
    image.save(destination)


def picture_size(path: Path, max_width: float, max_height: float) -> tuple[float, float]:
    with Image.open(path) as image:
        width, height = image.size
    scale = min(max_width / width, max_height / height)
    return width * scale, height * scale


def add_report_results(body: list, results: list[dict]) -> None:
    body.append(("heading", (1, "Appendix C: Recorded Software Verification")))
    if not results:
        body.append(("paragraph", "Tidak ada hasil eksekusi software terkini yang disertakan pada generasi ini. Status: belum dilaporkan. Ini bukan hasil PASS atau FAIL. Rangkaian hardware belum dibangun; acceptance fisik belum dilakukan."))
        return
    body.append(("paragraph", "Catatan berikut diberikan dari eksekusi aktual. Setiap hasil hanya berlaku untuk lingkup dan versi kode saat perintah tersebut dijalankan; hasil software tidak membuktikan keberhasilan hardware atau cloud."))
    for item in results:
        body.append(("heading", (2, item["scope"])))
        body.append(("code", item["command"]))
        body.append(("paragraph", item["result"]))
        body.append(("code", item["evidence"]))


def make_docx(meta: dict, body: list) -> None:
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = DocInches(8.27), DocInches(11.69)
    section.top_margin = section.bottom_margin = DocInches(0.8)
    section.left_margin = section.right_margin = DocInches(0.8)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", DocPt(10)
    normal.paragraph_format.space_after = DocPt(6)
    doc.core_properties.title = meta["title"]
    doc.core_properties.author = meta["group"]
    for text in [meta["course"], meta["institution"], meta["title"], meta["subtitle"], meta["group"]]:
        p = doc.add_paragraph(text, "Title" if text == meta["title"] else "Subtitle")
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for name, npm in meta["members"]:
        doc.add_paragraph(f"{name} - {npm}").alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph(meta["year"]).alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_page_break()
    doc.add_heading("Preface", level=1)
    doc.add_paragraph(meta["preface"])
    doc.add_heading("Contents", level=1)
    for kind, value in body:
        if kind == "heading":
            doc.add_paragraph("    " * (value[0] - 1) + value[1])
    for kind, value in body:
        if kind == "heading":
            level, text = value
            if level == 1:
                doc.add_page_break()
            doc.add_heading(text, level=level)
        elif kind == "image":
            caption, path = value
            width, height = picture_size(path, 6.5, 5.3)
            p = doc.add_paragraph()
            p.paragraph_format.keep_with_next = True
            p.add_run().add_picture(str(path), width=DocInches(width), height=DocInches(height))
            doc.add_paragraph(caption, "Caption")
        elif kind == "table":
            table = doc.add_table(rows=0, cols=len(value[0]))
            table.style = "Light Shading Accent 1"
            for row in value:
                cells = table.add_row().cells
                for cell, text in zip(cells, row):
                    cell.text = plain(text)
                    for run in cell.paragraphs[0].runs:
                        run.font.size = DocPt(9)
        elif kind == "code":
            p = doc.add_paragraph()
            run = p.add_run(value)
            run.font.name, run.font.size = "Courier New", DocPt(8)
        else:
            doc.add_paragraph(plain(value), "List Bullet" if kind == "bullet" else "Normal")
    doc.save(DOCS / f"{BASENAME}.docx")


def make_pdf(meta: dict, body: list) -> None:
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("BodyReport", parent=styles["BodyText"], fontSize=9, leading=13,
                              spaceAfter=7, splitLongWords=True))
    styles.add(ParagraphStyle("CellReport", parent=styles["BodyReport"], fontSize=8, leading=10, spaceAfter=0))
    styles.add(ParagraphStyle("CodeReport", parent=styles["BodyReport"], fontName="Courier", fontSize=7, leading=10))
    styles.add(ParagraphStyle("CoverReport", parent=styles["Title"], alignment=TA_CENTER, spaceAfter=22))
    story = [Spacer(1, 35)]
    for text in [meta["course"], meta["institution"], meta["title"], meta["subtitle"], meta["group"]]:
        story.append(Paragraph(rich(text), styles["CoverReport"]))
    for name, npm in meta["members"]:
        story.append(Paragraph(rich(f"{name} - {npm}"), styles["BodyReport"]))
    story.extend([Paragraph(meta["year"], styles["BodyReport"]), PageBreak(),
                  Paragraph("Preface", styles["Heading1"]), Paragraph(rich(meta["preface"]), styles["BodyReport"]),
                  Paragraph("Contents", styles["Heading1"])])
    for kind, value in body:
        if kind == "heading":
            story.append(Paragraph(rich(value[1]), styles["BodyReport"]))
    usable_width = A4[0] - 100
    for kind, value in body:
        if kind == "heading":
            level, text = value
            if level == 1:
                story.append(PageBreak())
            story.append(Paragraph(rich(text), styles[f"Heading{level}"]))
        elif kind == "image":
            caption, path = value
            width, height = picture_size(path, usable_width, 380)
            story.append(KeepTogether([PDFImage(str(path), width=width, height=height),
                                       Paragraph(rich(caption), styles["Caption"] if "Caption" in styles else styles["BodyReport"])]))
        elif kind == "table":
            cells = [[Paragraph(rich(cell), styles["CellReport"]) for cell in row] for row in value]
            table = Table(cells, colWidths=[usable_width / len(value[0])] * len(value[0]), repeatRows=1, hAlign="LEFT")
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcecf2")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9daeb5")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.extend([table, Spacer(1, 9)])
        elif kind == "code":
            wrapped = "\n".join("\n".join(textwrap.wrap(line, width=100, replace_whitespace=False)) or " " for line in value.splitlines())
            story.append(Paragraph(escape(wrapped).replace("\n", "<br/>"), styles["CodeReport"]))
        else:
            story.append(Paragraph(("&#8226; " if kind == "bullet" else "") + rich(value), styles["BodyReport"]))

    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawString(50, 28, "CoolMesh RTOS | Kelompok 15 | Rangkaian hardware belum dibangun")
        canvas.drawRightString(A4[0] - 50, 28, str(document.page))
        canvas.restoreState()

    SimpleDocTemplate(str(DOCS / f"{BASENAME}.pdf"), pagesize=A4, rightMargin=50, leftMargin=50,
                      topMargin=45, bottomMargin=50, title=meta["title"], author=meta["group"]).build(
                          story, onFirstPage=footer, onLaterPages=footer)


def textbox(slide, text: str, x: float, y: float, w: float, h: float, size: int, color="12364A"):
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = shape.text_frame
    frame.word_wrap = True
    for index, line in enumerate(text.splitlines()):
        p = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        p.text = line
        p.font.size = Pt(size)
        p.font.color.rgb = RGBColor.from_string(color)
        p.space_after = Pt(14)
    return shape


def make_slides(meta: dict, results: list[dict]) -> None:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    deck.core_properties.title, deck.core_properties.author = meta["title"], meta["group"]
    slide_sources = list(meta["slides"])
    if results:
        for item in results:
            slide_sources.append({"title": "Recorded verification | " + item["scope"],
                                  "bullets": [item["command"], item["result"], "Bukti lengkap: Appendix C laporan; bukan verifikasi hardware."],
                                  "speaker": "Tubagus Dafa Izza Fariz", "notes": item["evidence"]})
    for index, source in enumerate(slide_sources):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        textbox(slide, source["title"], 0.55, 0.3, 12.2, 0.8, 28)
        if "image" in source:
            path = ROOT / source["image"]
            width, height = picture_size(path, 11.8, 5.25)
            slide.shapes.add_picture(str(path), Inches((13.333 - width) / 2), Inches(1.25),
                                     width=Inches(width), height=Inches(height))
            textbox(slide, source["caption"], 0.6, 6.5, 12.1, 0.5, 13)
        else:
            textbox(slide, "\n".join("• " + line for line in source["bullets"]), 0.7, 1.45, 11.9,
                    3.0 if index == 0 else 5.0, 22)
            if index == 0:
                textbox(slide, "\n".join(f"{name} - {npm}" for name, npm in meta["members"]),
                        0.9, 4.2, 11.7, 2.5, 20)
        textbox(slide, f"IOT15-CoolMesh | {index + 1} | Rangkaian hardware belum dibangun", 0.6, 7.1, 12.1, 0.3, 10)
        slide.notes_slide.notes_text_frame.text = source["speaker"] + ": " + source["notes"]
    deck.save(DOCS / "Presentasi_Finpro_CoolMesh_Kelompok15.pptx")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, help="JSON containing observed verification records")
    args = parser.parse_args()
    meta = json.loads((DOCS / "report_source.json").read_text(encoding="utf-8"))
    results = json.loads(args.results.read_text(encoding="utf-8")) if args.results else []
    if not isinstance(results, list):
        raise ValueError("Results must be a list of observed records")
    for item in results:
        if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip()
                                             for key in ("scope", "command", "result", "evidence")):
            raise ValueError("Each result requires nonempty scope, command, result, evidence strings")
    diagram("CoolMesh RTOS - alur implementasi terkini", meta["flow"], DOCS / "images/current_flow.png", True)
    diagram("CoolMesh RTOS - skematik koneksi tegangan rendah", meta["wiring"], DOCS / "images/current_wiring.png", False)
    markdown = (ROOT / meta["body_source"]).read_text(encoding="utf-8")
    body = list(blocks(markdown[markdown.index("## Introduction"):]))
    add_report_results(body, results)
    make_docx(meta, body)
    make_pdf(meta, body)
    make_slides(meta, results)
    print("Generated PDF, DOCX, PPTX and current diagrams. No tests or hardware checks were run.")


if __name__ == "__main__":
    main()
