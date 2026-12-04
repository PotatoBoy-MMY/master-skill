#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pdfplumber",
#   "pypdfium2",
#   "pillow",
# ]
# ///
"""
程序作用 (Purpose):
    `study-paper` Skill 的 PDF 解析、章节索引定位、整页渲染与论文原图精细裁剪工具。
    通过 PEP 723 声明依赖（`pdfplumber`、`pypdfium2`、`pillow`），由 `uv run` 自动隔离解析运行环境，
    无需用户手动配置系统级 `poppler` 或安装全局 Python 包。提供三个子命令：
    1. `extract`: 逐页提取正文写入 `fulltext.txt` 并生成 `page_line_ranges`、自动识别章节标题（`sections`）
       和图表题注（`Figure N` / `Table N`）及建议裁剪坐标（`suggested_box`），可选渲染含图页或提取嵌入位图。
    2. `render-pages`: 按页码或范围（如 `"1,2,4-6"`）将指定页面渲染为 PNG，供多模态 Agent 目视定位图表坐标。
    3. `crop`: 按归一化 `[0, 1]` 左上角坐标系 `x0,y0,x1,y1` 高分辨率裁剪原论文图表为 PNG，直接混排在讲解中。

程序如何运行 (How to Run):
    使用 `uv run` 执行（首次联网运行会自动在 `uv` 缓存拉取上述 3 个轮子，之后离线秒开）：
    - `uv run scripts/paper_pdf.py extract --pdf <paper.pdf> --out-dir <dir> [--render-figure-pages] [--extract-rasters] [--page-dpi 150] --output <out.json>`
    - `uv run scripts/paper_pdf.py render-pages --pdf <paper.pdf> --pages "1,3-5" --out-dir <dir> [--dpi 150] --output <out.json>`
    - `uv run scripts/paper_pdf.py crop --pdf <paper.pdf> --page 3 --box 0.08,0.10,0.92,0.48 --out-image <fig1.png> [--dpi 250] [--pad 0.01] --output <out.json>`

程序的输入和输出 (Inputs & Outputs):
    - 输入：合法 PDF 文件路径（`--pdf`）、输出目录或目标图片路径、裁剪坐标（归一化 `[0, 1]`，格式 `x0,y0,x1,y1`）。
    - 输出：向 `--output` 路径写入结构化 JSON；`extract` 还会生成 `<out-dir>/fulltext.txt` 和 `<out-dir>/manifest.json`；
      `render-pages` 与 `crop` 生成 PNG 图片。标准输出仅打印简短状态提示。

注意事项 (Caveats):
    - 运行前先校验前 1024 字节是否包含 `%PDF-` 文件头；若为 HTML 付费墙或空文件立即以退出码 `1` 报错。
    - 学术论文中的矢量插图往往不是单一嵌入位图，因此推荐使用 `extract --render-figure-pages` + `crop` 对齐精确区域，
      不要仅依赖 `--extract-rasters`。
    - 若全篇平均每页提取字符数少于 50，结果会标记 `likely_scanned_pdf: true`，提示该 PDF 可能是纯扫描版（无文本层）。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

import pdfplumber
from PIL import Image
import pypdfium2 as pdfium


PDF_MAGIC = b"%PDF-"
PDF_HEADER_SEARCH_BYTES = 1024
HTML_MARKERS = (b"<!doctype html", b"<html", b"<head", b"<body")

_CAPTION_RE = re.compile(
    r"^(Figure|Fig\.?|Table)\s+(\d+[A-Za-z]?)\s*[:.\-—]?\s*(.*)$",
    re.IGNORECASE,
)

_NUMBERED_SECTION_RE = re.compile(
    r"^(?:(\d+(?:\.\d+){0,2})|([IVX]{1,5}))\.?\s+([A-Z][A-Za-z0-9\s\-:,/()]{2,80})$"
)

_NAMED_SECTIONS = {
    "abstract",
    "introduction",
    "background",
    "related work",
    "related works",
    "preliminaries",
    "methodology",
    "method",
    "methods",
    "approach",
    "experiments",
    "experimental setup",
    "evaluation",
    "results",
    "discussion",
    "limitations",
    "conclusion",
    "conclusions",
    "acknowledgments",
    "acknowledgements",
    "references",
    "appendix",
}


class PdfProcessError(Exception):
    """Raised on invalid PDF inputs or out-of-range arguments."""


def validate_pdf_header(pdf_path: Path) -> None:
    """Validates `%PDF-` magic header within the first 1024 bytes."""
    if not pdf_path.is_file():
        raise PdfProcessError(f"PDF file not found: {pdf_path}")
    size = pdf_path.stat().st_size
    if size == 0:
        raise PdfProcessError(f"PDF file is empty (0 bytes): {pdf_path}")
    with open(pdf_path, "rb") as fh:
        head = fh.read(PDF_HEADER_SEARCH_BYTES)
    if PDF_MAGIC in head:
        return
    low = head.lower()
    if any(m in low for m in HTML_MARKERS):
        raise PdfProcessError(
            f"File '{pdf_path}' is an HTML page (likely paywall/login), not a valid PDF."
        )
    raise PdfProcessError(
        f"File '{pdf_path}' does not have a valid %PDF- header (starts with {head[:20]!r})."
    )


def clamp01(val: float) -> float:
    return round(max(0.0, min(1.0, float(val))), 4)


def normalize_bbox_xyxy(
    x0: float, top: float, x1: float, bottom: float, page_w: float, page_h: float
) -> list[float]:
    w = max(page_w, 1.0)
    h = max(page_h, 1.0)
    nx0 = clamp01(x0 / w)
    ny0 = clamp01(top / h)
    nx1 = clamp01(x1 / w)
    ny1 = clamp01(bottom / h)
    if nx1 <= nx0:
        nx1 = clamp01(nx0 + 0.01)
    if ny1 <= ny0:
        ny1 = clamp01(ny0 + 0.01)
    return [nx0, ny0, nx1, ny1]


def render_pdfium_page_to_pil(pdfium_page: Any, dpi: int) -> Image.Image:
    """Renders a pypdfium2 page to a PIL RGB Image."""
    scale = float(dpi) / 72.0
    bitmap = pdfium_page.render(scale=scale)
    try:
        pil_img = bitmap.to_pil()
        if pil_img.mode not in ("RGB", "RGBA"):
            pil_img = pil_img.convert("RGB")
        return pil_img
    finally:
        if hasattr(bitmap, "close"):
            bitmap.close()


def detect_section_headings(page_text: str, page_num: int, page_start_line: int) -> list[dict[str, Any]]:
    """Heuristically detects section headings with their 1-based line number in fulltext.txt."""
    headings: list[dict[str, Any]] = []
    for offset, raw_line in enumerate(page_text.splitlines()):
        line = raw_line.strip()
        if not line or len(line) > 100 or len(line) < 3:
            continue
        if line.endswith(".") and not re.match(r"^\d+\.", line):
            continue
        low_clean = re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", line).strip().lower()
        is_named = low_clean in _NAMED_SECTIONS
        is_numbered = bool(_NUMBERED_SECTION_RE.match(line))
        if is_named or is_numbered:
            headings.append({
                "title": line,
                "page": page_num,
                "line": page_start_line + offset,
            })
    return headings


def _group_words_into_lines(words: list[dict[str, Any]], y_tol: float = 3.5) -> list[dict[str, Any]]:
    """Groups pdfplumber word dicts into visual text lines with bounding boxes."""
    if not words:
        return []
    sorted_words = sorted(words, key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))
    lines: list[dict[str, Any]] = []
    cur_words: list[dict[str, Any]] = [sorted_words[0]]
    cur_top = float(sorted_words[0]["top"])

    for w in sorted_words[1:]:
        if abs(float(w["top"]) - cur_top) <= y_tol:
            cur_words.append(w)
        else:
            lines.append(_finalize_word_line(cur_words))
            cur_words = [w]
            cur_top = float(w["top"])
    if cur_words:
        lines.append(_finalize_word_line(cur_words))
    return lines


def _finalize_word_line(words: list[dict[str, Any]]) -> dict[str, Any]:
    words_sorted = sorted(words, key=lambda w: float(w["x0"]))
    text = " ".join(str(w["text"]).strip() for w in words_sorted if str(w.get("text", "")).strip())
    return {
        "text": text,
        "x0": min(float(w["x0"]) for w in words_sorted),
        "top": min(float(w["top"]) for w in words_sorted),
        "x1": max(float(w["x1"]) for w in words_sorted),
        "bottom": max(float(w["bottom"]) for w in words_sorted),
    }


def _compute_suggested_figure_box(
    caption_line: dict[str, Any],
    graphic_boxes: list[tuple[float, float, float, float]],
    page_w: float,
    page_h: float,
) -> list[float]:
    """Estimates normalized [x0, y0, x1, y1] figure region near a Figure caption."""
    cap_top = float(caption_line["top"])
    cap_bottom = float(caption_line["bottom"])
    cap_x0 = float(caption_line["x0"])
    cap_x1 = float(caption_line["x1"])

    # Prefer graphic elements positioned above the caption on the page
    above_boxes = [
        b for b in graphic_boxes
        if b[3] <= cap_top + 12.0 and b[1] < cap_top and (cap_top - b[3]) <= page_h * 0.65
    ]
    if above_boxes:
        ux0 = min(b[0] for b in above_boxes)
        uy0 = min(b[1] for b in above_boxes)
        ux1 = max(b[2] for b in above_boxes)
        uy1 = max(max(b[3] for b in above_boxes), cap_bottom)
        return normalize_bbox_xyxy(
            min(ux0, cap_x0) - 6.0,
            uy0 - 6.0,
            max(ux1, cap_x1) + 6.0,
            uy1 + 4.0,
            page_w,
            page_h,
        )

    # Fallback: clean band above the caption (or below if caption sits at very top)
    if cap_top > page_h * 0.22:
        band_top = max(page_h * 0.05, cap_top - page_h * 0.34)
        return normalize_bbox_xyxy(
            page_w * 0.06, band_top, page_w * 0.94, cap_bottom + 4.0, page_w, page_h
        )
    band_bottom = min(page_h * 0.95, cap_bottom + page_h * 0.34)
    return normalize_bbox_xyxy(
        page_w * 0.06, max(0.0, cap_top - 4.0), page_w * 0.94, band_bottom, page_w, page_h
    )


def _collect_page_graphics(page: Any, page_w: float, page_h: float) -> list[tuple[float, float, float, float]]:
    """Collects non-trivial raster and vector bounding boxes on a pdfplumber page."""
    boxes: list[tuple[float, float, float, float]] = []
    for img in getattr(page, "images", []) or []:
        w = float(img.get("x1", 0)) - float(img.get("x0", 0))
        h = float(img.get("bottom", 0)) - float(img.get("top", 0))
        if w >= 24 and h >= 24:
            boxes.append((float(img["x0"]), float(img["top"]), float(img["x1"]), float(img["bottom"])))

    for rect in getattr(page, "rects", []) or []:
        w = float(rect.get("x1", 0)) - float(rect.get("x0", 0))
        h = float(rect.get("bottom", 0)) - float(rect.get("top", 0))
        # Ignore full-page frames or tiny hairlines
        if w >= 20 and h >= 15 and not (w > page_w * 0.92 and h > page_h * 0.92):
            boxes.append((float(rect["x0"]), float(rect["top"]), float(rect["x1"]), float(rect["bottom"])))

    for curve in getattr(page, "curves", []) or []:
        w = float(curve.get("x1", 0)) - float(curve.get("x0", 0))
        h = float(curve.get("bottom", 0)) - float(curve.get("top", 0))
        if w >= 12 and h >= 12:
            boxes.append((float(curve["x0"]), float(curve["top"]), float(curve["x1"]), float(curve["bottom"])))

    return boxes


def cmd_extract(args: argparse.Namespace) -> dict[str, Any]:
    pdf_path = Path(args.pdf).expanduser().resolve()
    validate_pdf_header(pdf_path)

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    fulltext_path = out_dir / "fulltext.txt"
    manifest_path = out_dir / "manifest.json"

    pages_dir = out_dir / "pages"
    rasters_dir = out_dir / "rasters"
    if args.render_figure_pages:
        pages_dir.mkdir(parents=True, exist_ok=True)
    if args.extract_rasters:
        rasters_dir.mkdir(parents=True, exist_ok=True)

    full_lines: list[str] = []
    page_line_ranges: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    rendered_pages: list[dict[str, Any]] = []
    extracted_rasters: list[dict[str, Any]] = []
    figure_page_nums: set[int] = set()
    total_chars = 0

    pdfium_doc = None
    try:
        pdfium_doc = pdfium.PdfDocument(str(pdf_path))
        with pdfplumber.open(str(pdf_path)) as plumber_pdf:
            num_pages = len(pdfium_doc)
            raster_idx = 0

            for idx in range(num_pages):
                page_num = idx + 1
                p_pdfium = pdfium_doc[idx]
                text_page = p_pdfium.get_textpage()
                try:
                    raw_text = text_page.get_text_range() or ""
                finally:
                    if hasattr(text_page, "close"):
                        text_page.close()

                clean_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
                total_chars += len(clean_text)

                start_line = len(full_lines) + 1
                full_lines.append(f"--- PAGE {page_num} START ---")
                body_start_line = len(full_lines) + 1
                if clean_text:
                    full_lines.extend(clean_text.splitlines())
                full_lines.append(f"--- PAGE {page_num} END ---")
                end_line = len(full_lines)

                page_line_ranges.append({
                    "page": page_num,
                    "start_line": start_line,
                    "end_line": end_line,
                    "char_count": len(clean_text),
                })

                sections.extend(detect_section_headings(clean_text, page_num, body_start_line))

                p_plumber = plumber_pdf.pages[idx]
                try:
                    page_w = float(p_plumber.width or 612.0)
                    page_h = float(p_plumber.height or 792.0)
                    words = p_plumber.extract_words(keep_blank_chars=False) or []
                    visual_lines = _group_words_into_lines(words)
                    graphic_boxes = _collect_page_graphics(p_plumber, page_w, page_h)

                    for vline in visual_lines:
                        m_cap = _CAPTION_RE.match(vline["text"])
                        if not m_cap:
                            continue
                        kind_word = m_cap.group(1).lower()
                        num_label = m_cap.group(2)
                        cap_box = normalize_bbox_xyxy(
                            vline["x0"], vline["top"], vline["x1"], vline["bottom"], page_w, page_h
                        )
                        if kind_word.startswith("fig"):
                            figure_page_nums.add(page_num)
                            sugg_box = _compute_suggested_figure_box(
                                vline, graphic_boxes, page_w, page_h
                            )
                            figures.append({
                                "label": f"Figure {num_label}",
                                "page": page_num,
                                "caption_snippet": vline["text"][:200],
                                "caption_box": cap_box,
                                "suggested_box": sugg_box,
                            })
                        else:
                            tables.append({
                                "label": f"Table {num_label}",
                                "page": page_num,
                                "caption_snippet": vline["text"][:200],
                                "caption_box": cap_box,
                            })

                    if args.extract_rasters:
                        for img_obj in getattr(p_plumber, "images", []) or []:
                            iw = float(img_obj.get("x1", 0)) - float(img_obj.get("x0", 0))
                            ih = float(img_obj.get("bottom", 0)) - float(img_obj.get("top", 0))
                            if iw < 60 or ih < 60:
                                continue
                            raster_idx += 1
                            norm_box = normalize_bbox_xyxy(
                                float(img_obj["x0"]),
                                float(img_obj["top"]),
                                float(img_obj["x1"]),
                                float(img_obj["bottom"]),
                                page_w,
                                page_h,
                            )
                            pil_page = render_pdfium_page_to_pil(p_pdfium, 200)
                            px0 = max(0, int(norm_box[0] * pil_page.width))
                            py0 = max(0, int(norm_box[1] * pil_page.height))
                            px1 = min(pil_page.width, int(norm_box[2] * pil_page.width))
                            py1 = min(pil_page.height, int(norm_box[3] * pil_page.height))
                            if px1 > px0 and py1 > py0:
                                r_path = rasters_dir / f"page_{page_num}_raster_{raster_idx}.png"
                                pil_page.crop((px0, py0, px1, py1)).save(r_path)
                                extracted_rasters.append({
                                    "page": page_num,
                                    "image_path": str(r_path),
                                    "box": norm_box,
                                })
                finally:
                    p_plumber.close()

            if args.render_figure_pages:
                pages_to_render = sorted(figure_page_nums) if figure_page_nums else ([1] if num_pages >= 1 else [])
                for pnum in pages_to_render:
                    pil_img = render_pdfium_page_to_pil(pdfium_doc[pnum - 1], args.page_dpi)
                    out_png = pages_dir / f"page_{pnum}.png"
                    pil_img.save(out_png)
                    rendered_pages.append({
                        "page": pnum,
                        "image_path": str(out_png),
                        "width_px": pil_img.width,
                        "height_px": pil_img.height,
                    })
    finally:
        if pdfium_doc is not None:
            pdfium_doc.close()

    fulltext_path.write_text("\n".join(full_lines) + "\n", encoding="utf-8")
    avg_chars = round(total_chars / max(len(page_line_ranges), 1), 1)
    likely_scanned = avg_chars < 50.0

    manifest = {
        "status": "ok",
        "source_pdf": str(pdf_path),
        "out_dir": str(out_dir),
        "fulltext_file": str(fulltext_path),
        "manifest_file": str(manifest_path),
        "num_pages": len(page_line_ranges),
        "total_chars": total_chars,
        "avg_chars_per_page": avg_chars,
        "likely_scanned_pdf": likely_scanned,
        "page_line_ranges": page_line_ranges,
        "sections": sections,
        "figures": figures,
        "tables": tables,
        "rendered_pages": rendered_pages,
        "extracted_rasters": extracted_rasters,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def parse_page_spec(spec: str, num_pages: int) -> list[int]:
    """Parses page spec like `'1,2,4-6'` into sorted unique 1-based page numbers."""
    pages: set[int] = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            pieces = token.split("-", 1)
            try:
                start = int(pieces[0].strip())
                end = int(pieces[1].strip())
            except ValueError as exc:
                raise PdfProcessError(f"Invalid page range '{token}'.") from exc
            if start > end or start < 1 or end > num_pages:
                raise PdfProcessError(
                    f"Page range '{token}' out of bounds (1..{num_pages})."
                )
            pages.update(range(start, end + 1))
        else:
            try:
                p = int(token)
            except ValueError as exc:
                raise PdfProcessError(f"Invalid page number '{token}'.") from exc
            if p < 1 or p > num_pages:
                raise PdfProcessError(f"Page {p} out of bounds (1..{num_pages}).")
            pages.add(p)
    if not pages:
        raise PdfProcessError("No valid pages specified.")
    return sorted(pages)


def cmd_render_pages(args: argparse.Namespace) -> dict[str, Any]:
    pdf_path = Path(args.pdf).expanduser().resolve()
    validate_pdf_header(pdf_path)
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.dpi <= 0:
        raise PdfProcessError("--dpi must be positive.")

    rendered: list[dict[str, Any]] = []
    pdfium_doc = None
    try:
        pdfium_doc = pdfium.PdfDocument(str(pdf_path))
        num_pages = len(pdfium_doc)
        target_pages = parse_page_spec(args.pages, num_pages)
        for pnum in target_pages:
            pil_img = render_pdfium_page_to_pil(pdfium_doc[pnum - 1], args.dpi)
            out_png = out_dir / f"page_{pnum}.png"
            pil_img.save(out_png)
            rendered.append({
                "page": pnum,
                "image_path": str(out_png),
                "width_px": pil_img.width,
                "height_px": pil_img.height,
            })
    finally:
        if pdfium_doc is not None:
            pdfium_doc.close()

    return {
        "status": "ok",
        "source_pdf": str(pdf_path),
        "dpi": args.dpi,
        "rendered_pages": rendered,
    }


def parse_norm_box(box_str: str) -> tuple[float, float, float, float]:
    parts = [p.strip() for p in box_str.split(",")]
    if len(parts) != 4:
        raise PdfProcessError(f"Invalid --box '{box_str}': expected 4 comma-separated floats x0,y0,x1,y1.")
    try:
        x0, y0, x1, y1 = (float(v) for v in parts)
    except ValueError as exc:
        raise PdfProcessError(f"Invalid numeric values in --box '{box_str}'.") from exc
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise PdfProcessError(
            f"Normalized --box '{box_str}' must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1."
        )
    return x0, y0, x1, y1


def cmd_crop(args: argparse.Namespace) -> dict[str, Any]:
    pdf_path = Path(args.pdf).expanduser().resolve()
    validate_pdf_header(pdf_path)
    if args.dpi <= 0:
        raise PdfProcessError("--dpi must be positive.")
    if args.pad < 0:
        raise PdfProcessError("--pad cannot be negative.")

    x0, y0, x1, y1 = parse_norm_box(args.box)
    pad = float(args.pad)
    px_norm = (
        max(0.0, x0 - pad),
        max(0.0, y0 - pad),
        min(1.0, x1 + pad),
        min(1.0, y1 + pad),
    )

    out_image = Path(args.out_image).expanduser().resolve()
    out_image.parent.mkdir(parents=True, exist_ok=True)

    pdfium_doc = None
    try:
        pdfium_doc = pdfium.PdfDocument(str(pdf_path))
        num_pages = len(pdfium_doc)
        if args.page < 1 or args.page > num_pages:
            raise PdfProcessError(f"--page {args.page} out of bounds (1..{num_pages}).")
        pil_img = render_pdfium_page_to_pil(pdfium_doc[args.page - 1], args.dpi)
        left = max(0, int(round(px_norm[0] * pil_img.width)))
        top = max(0, int(round(px_norm[1] * pil_img.height)))
        right = min(pil_img.width, int(round(px_norm[2] * pil_img.width)))
        bottom = min(pil_img.height, int(round(px_norm[3] * pil_img.height)))
        if right <= left or bottom <= top:
            raise PdfProcessError("Crop region collapsed to zero pixels.")
        cropped = pil_img.crop((left, top, right, bottom))
        cropped.save(out_image)
        crop_w, crop_h = cropped.width, cropped.height
    finally:
        if pdfium_doc is not None:
            pdfium_doc.close()

    return {
        "status": "ok",
        "source_pdf": str(pdf_path),
        "page": args.page,
        "dpi": args.dpi,
        "box_requested": [x0, y0, x1, y1],
        "box_padded": [round(v, 4) for v in px_norm],
        "out_image": str(out_image),
        "width_px": crop_w,
        "height_px": crop_h,
    }


def write_output(data: dict[str, Any], output_path: str) -> None:
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract PDF text/sections/figure captions, render pages, and crop figures."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_ext = subparsers.add_parser("extract", help="Extract text, section index, and figure captions.")
    p_ext.add_argument("--pdf", required=True, help="Input PDF path.")
    p_ext.add_argument("--out-dir", required=True, help="Directory for fulltext.txt and renders.")
    p_ext.add_argument(
        "--render-figure-pages",
        action="store_true",
        help="Render full-page PNGs for pages containing detected Figure captions.",
    )
    p_ext.add_argument(
        "--extract-rasters",
        action="store_true",
        help="Extract embedded raster images >= 60x60 pt.",
    )
    p_ext.add_argument("--page-dpi", type=int, default=150, help="DPI for rendered figure pages.")
    p_ext.add_argument("--output", required=True, help="Output JSON file path.")

    p_ren = subparsers.add_parser("render-pages", help="Render selected PDF pages to PNG.")
    p_ren.add_argument("--pdf", required=True, help="Input PDF path.")
    p_ren.add_argument("--pages", required=True, help='Page spec e.g. "1,2,4-6".')
    p_ren.add_argument("--out-dir", required=True, help="Directory to save page PNGs.")
    p_ren.add_argument("--dpi", type=int, default=150, help="Rendering DPI (default: 150).")
    p_ren.add_argument("--output", required=True, help="Output JSON file path.")

    p_crop = subparsers.add_parser("crop", help="Crop a normalized [0,1] region from a PDF page.")
    p_crop.add_argument("--pdf", required=True, help="Input PDF path.")
    p_crop.add_argument("--page", type=int, required=True, help="1-based page number.")
    p_crop.add_argument("--box", required=True, help="Normalized top-left box: x0,y0,x1,y1.")
    p_crop.add_argument("--out-image", required=True, help="Output PNG file path.")
    p_crop.add_argument("--dpi", type=int, default=250, help="Rendering DPI (default: 250).")
    p_crop.add_argument("--pad", type=float, default=0.01, help="Normalized padding (default: 0.01).")
    p_crop.add_argument("--output", required=True, help="Output JSON file path.")

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    dispatch = {
        "extract": cmd_extract,
        "render-pages": cmd_render_pages,
        "crop": cmd_crop,
    }

    try:
        result = dispatch[args.command](args)
        write_output(result, args.output)
        print(f"Success! Result written to: {Path(args.output).expanduser().resolve()}")
    except PdfProcessError as exc:
        err_payload = {"status": "error", "command": args.command, "error": str(exc)}
        try:
            write_output(err_payload, args.output)
        except OSError:
            pass
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
