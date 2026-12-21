import math
import os
from math import hypot
from pathlib import Path
import re

import cv2
import numpy as np
import pymupdf

from .schemas import (
    InvalidPdfError,
    PageClassification,
    PageInfo,
    PdfTooLargeError,
    PlanRegion,
    ScaleCalibration,
    SheetType,
    UNIT_TO_METERS,
)

MAX_PDF_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_PDF_MEDIABOX_PT = 14400.0
MAX_RENDER_DIM_PX = 8192
MAX_RENDER_PIXELS = 40_000_000


def clamp_render_dpi(
    rect: pymupdf.Rect,
    requested_dpi: int,
    *,
    max_dim_px: int = MAX_RENDER_DIM_PX,
    max_pixels: int = MAX_RENDER_PIXELS,
    max_mediabox_pt: float | None = MAX_PDF_MEDIABOX_PT,
) -> int:
    """
    Guard PyMuPDF get_pixmap() against oversized MediaBox / raster OOM bombs.
    Rejects pages whose largest dimension exceeds max_mediabox_pt (when enabled)
    and clamps DPI so output stays within max_dim_px and max_pixels.
    """
    w_pt = max(float(getattr(rect, "width", 0.0)), 1.0)
    h_pt = max(float(getattr(rect, "height", 0.0)), 1.0)
    max_pt = max(w_pt, h_pt)
    if max_mediabox_pt is not None and max_pt > float(max_mediabox_pt):
        raise InvalidPdfError(
            f"PDF page MediaBox ({w_pt:.0f} x {h_pt:.0f} pt) exceeds maximum allowed dimension "
            f"({float(max_mediabox_pt):.0f} pt)."
        )
    dpi_cap_dim = (72.0 * float(max_dim_px)) / max_pt
    dpi_cap_area = 72.0 * math.sqrt(float(max_pixels) / (w_pt * h_pt))
    clamped = min(float(max(1, int(requested_dpi))), dpi_cap_dim, dpi_cap_area)
    return max(1, int(math.floor(clamped)))

def get_max_import_pages() -> int:
    try:
        val = int(os.environ.get("ASEO_MAX_IMPORT_PAGES", "40"))
        return max(1, val)
    except (TypeError, ValueError):
        return 40

DEFAULT_RENDER_DPI = 150

SHEET_NUM_RE = re.compile(r"^(?:[A-Z]{1,2}-?\d{1,3}[A-Z]?)$")

# Words to split apart after collapsing single-character AutoCAD spacing (e.g. "FRONTELEVATION" -> "FRONT ELEVATION")
COMPOUND_KEYWORDS = (
    "TABLEOFCONTENTS",
    "VICINITYMAP",
    "EXTERIORPERSPECTIVE",
    "SITEDEVELOPMENTPLAN",
    "SITEDEVELOPMENT",
    "LOTPLAN",
    "BASEMENTFLOORPLAN",
    "GROUNDFLOORPLAN",
    "FIRSTFLOORPLAN",
    "SECONDFLOORPLAN",
    "THIRDFLOORPLAN",
    "FOURTHFLOORPLAN",
    "FIFTHFLOORPLAN",
    "SIXTHFLOORPLAN",
    "MEZZANINEFLOORPLAN",
    "TYPICALFLOORPLAN",
    "STRUCTURALFLOORPLAN",
    "STRUCTURALPLAN",
    "FOUNDATIONPLAN",
    "FRAMINGPLAN",
    "BEAMPLAN",
    "SLABPLAN",
    "ROOFDECKPLAN",
    "FLOORPLAN",
    "ROOFPLAN",
    "FRONTELEVATION",
    "REARELEVATION",
    "LEFTELEVATION",
    "RIGHTELEVATION",
    "SIDEELEVATION",
    "ELEVATIONS",
    "ELEVATION",
    "CROSSSECTION",
    "LONGITUDINALSECTION",
    "TRANSVERSECTION",
    "SECTION",
    "DOORSANDWINDOWSSCHEDULE",
    "DOORSANDWINDOWS",
    "SCHEDULE",
)

COMPOUND_REPLACEMENTS = {
    "TABLEOFCONTENTS": "TABLE OF CONTENTS",
    "VICINITYMAP": "VICINITY MAP",
    "EXTERIORPERSPECTIVE": "EXTERIOR PERSPECTIVE",
    "SITEDEVELOPMENTPLAN": "SITE DEVELOPMENT PLAN",
    "SITEDEVELOPMENT": "SITE DEVELOPMENT",
    "LOTPLAN": "LOT PLAN",
    "BASEMENTFLOORPLAN": "BASEMENT FLOOR PLAN",
    "GROUNDFLOORPLAN": "GROUND FLOOR PLAN",
    "FIRSTFLOORPLAN": "FIRST FLOOR PLAN",
    "SECONDFLOORPLAN": "SECOND FLOOR PLAN",
    "THIRDFLOORPLAN": "THIRD FLOOR PLAN",
    "FOURTHFLOORPLAN": "FOURTH FLOOR PLAN",
    "FIFTHFLOORPLAN": "FIFTH FLOOR PLAN",
    "SIXTHFLOORPLAN": "SIXTH FLOOR PLAN",
    "MEZZANINEFLOORPLAN": "MEZZANINE FLOOR PLAN",
    "TYPICALFLOORPLAN": "TYPICAL FLOOR PLAN",
    "STRUCTURALFLOORPLAN": "STRUCTURAL FLOOR PLAN",
    "STRUCTURALPLAN": "STRUCTURAL PLAN",
    "FOUNDATIONPLAN": "FOUNDATION PLAN",
    "FRAMINGPLAN": "FRAMING PLAN",
    "BEAMPLAN": "BEAM PLAN",
    "SLABPLAN": "SLAB PLAN",
    "ROOFDECKPLAN": "ROOF DECK PLAN",
    "FLOORPLAN": "FLOOR PLAN",
    "ROOFPLAN": "ROOF PLAN",
    "FRONTELEVATION": "FRONT ELEVATION",
    "REARELEVATION": "REAR ELEVATION",
    "LEFTELEVATION": "LEFT ELEVATION",
    "RIGHTELEVATION": "RIGHT ELEVATION",
    "SIDEELEVATION": "SIDE ELEVATION",
    "ELEVATIONS": "ELEVATIONS",
    "ELEVATION": "ELEVATION",
    "CROSSSECTION": "CROSS SECTION",
    "LONGITUDINALSECTION": "LONGITUDINAL SECTION",
    "TRANSVERSECTION": "TRANSVERSE SECTION",
    "SECTION": "SECTION",
    "DOORSANDWINDOWSSCHEDULE": "DOORS AND WINDOWS SCHEDULE",
    "DOORSANDWINDOWS": "DOORS AND WINDOWS",
    "SCHEDULE": "SCHEDULE",
}

FLOOR_TITLE_RE = re.compile(
    r"\b((?:BASEMENT|GROUND|FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|MEZZANINE|TYPICAL|UPPER|LOWER|ROOF\s+DECK)"
    r"(?:\s+[A-Z0-9\-]{1,12}){0,2}\s*(?:FLOOR\s+PLAN|PLAN)|[A-Z0-9\-]{1,12}\s+FLOOR\s+PLAN|ROOF\s+DECK\s+PLAN|ROOF\s+PLAN)\b",
    re.IGNORECASE,
)

# Cross-reference phrases inside callouts/notes that should never be treated as standalone plan titles
_CROSS_REF_PHRASES = (
    "SEE ",
    "REFER TO",
    "UP TO ",
    "DOWN TO ",
    "OPEN TO BELOW",
    "OPEN BELOW",
    "ABOVE",
    "BELOW",
)

# Canonical level matching rules (ordered specifically: ROOF DECK before ROOF)
_CANONICAL_LEVEL_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ROOF DECK", ("RD", "ROOF DECK", "ROOFDECK")),
    ("ROOF BEAM", ("RB", "ROOF BEAM", "ROOF")),
    ("ROOF LINE", ("ROOF", "RL", "RB")),
    ("ROOF PLAN", ("ROOF", "RB", "RL")),
    ("ROOF", ("ROOF", "RB", "RL")),
    ("PENTHOUSE", ("PH", "PENTHOUSE")),
    ("MEZZANINE", ("MEZZ", "MZ", "MEZZANINE")),
    ("BASEMENT", ("B1", "BASEMENT", "BSMT")),
    ("GROUND", ("GF", "G/F", "GROUND", "1F")),
    ("FIRST", ("1F", "GF")),
    ("1ST", ("1F", "GF")),
    ("SECOND", ("2F", "2ND")),
    ("2ND", ("2F", "2ND")),
    ("THIRD", ("3F", "3RD")),
    ("3RD", ("3F", "3RD")),
    ("FOURTH", ("4F", "4TH")),
    ("4TH", ("4F", "4TH")),
    ("FIFTH", ("5F", "5TH")),
    ("5TH", ("5F", "5TH")),
    ("SIXTH", ("6F", "6TH")),
    ("6TH", ("6F", "6TH")),
)

_DIR_VIEW_PART = r"(?:FRONT|REAR|BACK|LEFT\s+SIDE|RIGHT\s+SIDE|NORTH|SOUTH|EAST|WEST|SIDE|LEFT|RIGHT)(?:\s*\([A-Z0-9\s/-]{1,20}\))?"
COMBINED_ELEVATION_TITLE_RE = re.compile(
    rf"\b({_DIR_VIEW_PART})\s*(?:&|AND|/)\s*({_DIR_VIEW_PART})\s+ELEVATIONS?\b",
    re.IGNORECASE,
)
GENERAL_TITLE_RE = re.compile(
    r"\b("
    r"TABLE OF CONTENTS|VICINITY MAP|EXTERIOR PERSPECTIVE|"
    r"SITE DEVELOPMENT PLAN|SITE DEVELOPMENT|LOT PLAN|"
    r"(?:BASEMENT|GROUND|FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|MEZZANINE|TYPICAL)?\s*FLOOR PLAN|"
    r"ROOF DECK PLAN|ROOF PLAN|"
    rf"{_DIR_VIEW_PART}(?:\s*(?:&|AND|/)\s*{_DIR_VIEW_PART})*\s+ELEVATIONS?(?:\s*\([A-Z0-9\s/-]{{1,20}}\))?|"
    r"(?:(?:FRONT|REAR|BACK|LEFT\s+SIDE|RIGHT\s+SIDE|NORTH|SOUTH|EAST|WEST|SIDE|LEFT|RIGHT)\s+)*ELEVATIONS?(?:\s*\([A-Z0-9\s/-]{1,20}\))?|"
    r"(?:CROSS|LONGITUDINAL)\s+SECTION(?:\s*[A-Z0-9]+(?:\s*-\s*[A-Z0-9]+)?)?|"
    r"SECTION\s+[A-Z0-9]+(?:\s*-\s*[A-Z0-9]+)?|SECTION|"
    r"DOORS AND WINDOWS SCHEDULE|SCHEDULE OF DOORS AND WINDOWS|DOORS AND WINDOWS|SCHEDULE"
    r")(?=\s|$|[:/|,\.])",
    re.IGNORECASE,
)
ELEVATION_VIEW_TITLE_RE = re.compile(
    r"\b("
    rf"{_DIR_VIEW_PART}\s+ELEVATIONS?(?:\s*\([A-Z0-9\s/-]{{1,20}}\))?"
    r"|(?:CROSS|LONGITUDINAL)\s+SECTION(?:\s*[A-Z0-9]+(?:\s*-\s*[A-Z0-9]+)?)?"
    r"|SECTION\s+(?!THROUGH\b|CUT\b|AT\b|OF\b|DETAIL\b)[A-Z0-9]+(?:\s*-\s*[A-Z0-9]+)?"
    r")(?=\s|$|[:/|,\.])",
    re.IGNORECASE,
)


def validate_pdf_bytes(data: bytes, max_bytes: int = MAX_PDF_SIZE_BYTES) -> None:
    if not data:
        raise InvalidPdfError("Uploaded file is empty.")
    if len(data) > max_bytes:
        raise PdfTooLargeError(
            f"PDF exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB."
        )
    if not data.startswith(b"%PDF-"):
        raise InvalidPdfError("Invalid PDF file: missing %PDF- header.")


def normalize_spaced_text(text: str) -> str:
    """
    Collapse AutoCAD spaced-out single-character runs such as:
      'F L O O R  P L A N' -> 'FLOOR PLAN'
      'L\\nO\\nT\\n \\nP\\nL\\nA\\nN' -> 'LOT PLAN'
      'B A S E M E N T F L O O R P L A N' -> 'BASEMENT FLOOR PLAN'
      'C\\nR\\nO\\nS\\nS\\n \\nS\\nE\\nC\\nT\\nI\\nO\\nN' -> 'CROSS SECTION'
    """
    if not text:
        return ""

    # Preserve explicit space-only lines (word breaks between vertically split letters)
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"\n[ \t]+\n", "  ", s)
    # Collapse runs of 3+ single letters separated by single space or single newline
    s = re.sub(
        r"(?<![A-Za-z])([A-Za-z])(?:[ \t\n]([A-Za-z])){2,}(?![A-Za-z])",
        lambda m: re.sub(r"\s+", "", m.group(0)),
        s,
    )
    # Normalize remaining whitespace
    s = re.sub(r"\s+", " ", s).strip().upper()

    # Re-insert clean word boundaries for merged AutoCAD architectural titles
    for compact in COMPOUND_KEYWORDS:
        repl = COMPOUND_REPLACEMENTS[compact]
        if compact == repl:
            s = re.sub(rf"{compact}(?![A-Z])", f" {repl} ", s)
        elif compact in s:
            s = s.replace(compact, f" {repl} ")

    return re.sub(r"\s+", " ", s).strip()


def classify_page(page: pymupdf.Page) -> tuple[PageClassification, int, int, int, float]:
    """Classify a PDF page as 'vector', 'scanned', or 'hybrid' using PyMuPDF metrics."""
    drawings = page.get_drawings()
    drawing_count = len(drawings)

    words = page.get_text("words")
    text_word_count = len(words)

    images = page.get_images(full=True)
    image_count = len(images)

    page_area = max(float(page.rect.width * page.rect.height), 1.0)
    covered_area = 0.0
    seen_xrefs: set[int] = set()
    rot_mat = page.rotation_matrix
    for img in images:
        xref = img[0]
        if xref in seen_xrefs:
            continue
        seen_xrefs.add(xref)
        try:
            for rect in page.get_image_rects(xref):
                disp_rect = rect * rot_mat
                clipped = disp_rect & page.rect
                if not clipped.is_empty:
                    covered_area += float(clipped.width * clipped.height)
        except Exception:
            continue

    image_coverage = round(min(covered_area / page_area, 1.0), 4)

    has_significant_vectors = drawing_count >= 6
    has_large_raster = image_count > 0 and image_coverage >= 0.35

    if has_significant_vectors and has_large_raster:
        classification: PageClassification = "hybrid"
    elif has_significant_vectors:
        classification = "vector"
    elif has_large_raster:
        if drawing_count >= 2 or text_word_count >= 15:
            classification = "hybrid"
        else:
            classification = "scanned"
    elif drawing_count > 0 or text_word_count > 0:
        classification = "vector"
    else:
        classification = "scanned"

    return classification, drawing_count, image_count, text_word_count, image_coverage


def _to_display_rect_px(
    bbox: tuple[float, float, float, float],
    page: pymupdf.Page,
    width_px: int,
    height_px: int,
) -> tuple[float, float, float, float]:
    """Transform an unrotated PyMuPDF bbox into rendered PNG display pixel coordinates."""
    r = pymupdf.Rect(bbox) * page.rotation_matrix
    ox = float(page.rect.x0)
    oy = float(page.rect.y0)
    sx = width_px / max(float(page.rect.width), 1.0)
    sy = height_px / max(float(page.rect.height), 1.0)
    x0 = (float(r.x0) - ox) * sx
    y0 = (float(r.y0) - oy) * sy
    x1 = (float(r.x1) - ox) * sx
    y1 = (float(r.y1) - oy) * sy
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _extract_text_blocks_px(page: pymupdf.Page, width_px: int, height_px: int) -> list[dict]:
    """
    Extract text blocks & lines in rendered PNG display pixel coordinates (respecting page rotation),
    with spaced-letter normalization applied to both block and line text.
    """
    items: list[dict] = []
    text_dict = page.get_text("dict")
    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        block_lines: list[str] = []
        max_font = 0.0
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            raw_line = " ".join(str(s.get("text", "")).strip() for s in spans if str(s.get("text", "")).strip())
            if raw_line:
                block_lines.append(raw_line)
            max_font = max(max_font, max((float(s.get("size", 0.0)) for s in spans), default=0.0))

        raw_block = "\n".join(block_lines).strip()
        if not raw_block:
            continue
        norm = normalize_spaced_text(raw_block)
        if not norm:
            continue
        x0, y0, x1, y1 = _to_display_rect_px(block.get("bbox", (0, 0, 0, 0)), page, width_px, height_px)
        items.append(
            {
                "raw": raw_block,
                "norm": norm,
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "cx": (x0 + x1) * 0.5,
                "cy": (y0 + y1) * 0.5,
                "font_size": max_font,
            }
        )
    return items


def _extract_sheet_number(
    words: list,
    page: pymupdf.Page,
    width_px: int,
    height_px: int,
) -> str:
    """
    Strictly extract sheet_number from the bottom-right title block corner ONLY:
    x >= 80% of page width and y >= 84% of page height (in display pixel coords).
    Never picks up section-cut callouts (e.g. 'A12') inside the drawing area.
    """
    min_x = width_px * 0.80
    min_y = height_px * 0.84

    candidates: list[tuple[float, str]] = []
    for w in words:
        raw = str(w[4]).strip().upper().rstrip(".,;:")
        if not SHEET_NUM_RE.match(raw):
            continue
        x0, y0, x1, y1 = _to_display_rect_px(w[:4], page, width_px, height_px)
        cx = (x0 + x1) * 0.5
        cy = (y0 + y1) * 0.5
        if cx >= min_x and cy >= min_y:
            # Prefer discipline-prefixed sheet codes (A1..A14, S1..S10, etc.)
            if raw[0] in ("A", "S", "E", "P", "M", "C"):
                dist_corner = hypot((width_px - cx) / max(width_px, 1), (height_px - cy) / max(height_px, 1))
                candidates.append((dist_corner, raw))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]
    return ""


def classify_sheet_type_from_text(norm_upper_text: str) -> SheetType:
    """
    Classify an architectural PDF sheet strictly from its own normalized embedded text
    (never relying on Page 1 TOC), with smart fallback clues when main titles use SHX vector strokes.
    """
    t = norm_upper_text
    if "TABLE OF CONTENTS" in t or "EXTERIOR PERSPECTIVE" in t:
        return "cover_toc"
    if (
        "STRUCTURAL PLAN" in t
        or "STRUCTURAL FLOOR PLAN" in t
        or "FRAMING PLAN" in t
        or "FOUNDATION PLAN" in t
        or "BEAM PLAN" in t
        or "SLAB PLAN" in t
    ):
        return "structural_plan"
    if "FLOOR PLAN" in t or "ROOF DECK PLAN" in t:
        return "floor_plan"
    if "VICINITY MAP" in t or "VICINITY" in t:
        return "cover_toc"
    if "LOT PLAN" in t or "SITE DEVELOPMENT" in t:
        return "lot_site"
    if "ROOF PLAN" in t and "ROOF DECK PLAN" not in t:
        return "roof_plan"
    if "CROSS SECTION" in t or "LONGITUDINAL SECTION" in t or "TRANSVERSE SECTION" in t:
        return "section"
    if "ELEVATION" in t:
        return "elevation"
    if re.search(r"\bSECTION\b", t):
        return "section"
    if "DOORS AND WINDOWS" in t or "SCHEDULE" in t or ("NO. OF SETS" in t and "DOOR TYPE" in t):
        return "schedule_detail"

    # Smart fallback clues when main sheet title uses AutoCAD SHX vector strokes
    if ("NATURAL GRADE" in t or "BUILDING HEIGHT" in t) and ("FINISHED FLOOR" in t or "LEVEL" in t):
        return "elevation"
    if ("BEARING" in t or "TIE POINT" in t or re.search(r"[NS]\s*\d+[°º]\s*\d+", t)) and "LOT" in t:
        return "lot_site"
    if "NO. OF SETS" in t or "DOOR TYPE" in t or "WINDOW TYPE" in t:
        return "schedule_detail"
    return "unknown"


def _extract_sheet_title(blocks: list[dict], sheet_type: SheetType, full_norm: str) -> str:
    """Extract clean human-readable sheet title from normalized callout/title text."""
    matched_titles: list[str] = []
    seen: set[str] = set()

    if sheet_type in ("floor_plan", "structural_plan"):
        for blk in sorted(blocks, key=lambda x: (x["cx"], x["cy"])):
            for m in FLOOR_TITLE_RE.finditer(blk["norm"]):
                title = re.sub(r"\s+", " ", m.group(1)).strip(" -:/|")
                if title and title not in seen:
                    seen.add(title)
                    matched_titles.append(title)
        if not matched_titles:
            for m in FLOOR_TITLE_RE.finditer(full_norm):
                title = re.sub(r"\s+", " ", m.group(1)).strip(" -:/|")
                if title and title not in seen:
                    seen.add(title)
                    matched_titles.append(title)
        if matched_titles:
            return " / ".join(matched_titles[:4])

    for blk in sorted(blocks, key=lambda x: (-x["font_size"], x["cy"], x["cx"])):
        for m in GENERAL_TITLE_RE.finditer(blk["norm"]):
            title = re.sub(r"\s+", " ", m.group(1)).strip(" -:/|")
            if title and title not in seen:
                seen.add(title)
                matched_titles.append(title)
    if not matched_titles:
        for m in GENERAL_TITLE_RE.finditer(full_norm):
            title = re.sub(r"\s+", " ", m.group(1)).strip(" -:/|")
            if title and title not in seen:
                seen.add(title)
                matched_titles.append(title)
    if matched_titles:
        specific_views = [t for t in matched_titles if t.upper() not in ("ELEVATION", "SECTION")]
        if (
            specific_views
            and any(t.upper() in ("ELEVATION", "SECTION") for t in matched_titles)
            and any("ELEVATION" in t.upper() or "SECTION" in t.upper() for t in specific_views)
        ):
            matched_titles = specific_views
        return " / ".join(matched_titles[:4])
    return ""


def _detect_center_viewport_divider_x_vector(
    page: pymupdf.Page,
    width_px: int,
    height_px: int,
) -> float | None:
    """
    Search strictly between 46% and 56% of page width for a true vertical frame divider
    spanning >= 80% of the active drawing height (above bottom 12% title block).
    """
    rot_mat = page.rotation_matrix
    ox = float(page.rect.x0)
    oy = float(page.rect.y0)
    sx = width_px / max(float(page.rect.width), 1.0)
    sy = height_px / max(float(page.rect.height), 1.0)

    top_y = height_px * 0.03
    usable_h = height_px * 0.88
    min_x = width_px * 0.46
    max_x = width_px * 0.56
    min_div_span = (usable_h - top_y) * 0.80

    vert_segments: list[tuple[float, float, float]] = []
    for drawing in page.get_drawings():
        for item in drawing.get("items", []):
            if item[0] == "l":
                p1 = item[1] * rot_mat
                p2 = item[2] * rot_mat
                x1, y1 = (float(p1.x) - ox) * sx, (float(p1.y) - oy) * sy
                x2, y2 = (float(p2.x) - ox) * sx, (float(p2.y) - oy) * sy
                if abs(x2 - x1) <= 3.0 and abs(y2 - y1) >= 20.0:
                    xc = (x1 + x2) * 0.5
                    ys, ye = max(min(y1, y2), top_y), min(max(y1, y2), usable_h)
                    if min_x <= xc <= max_x and ye - ys >= 20.0:
                        vert_segments.append((xc, ys, ye))
            elif item[0] == "re":
                r = item[1] * rot_mat
                x0, y0 = (float(r.x0) - ox) * sx, (float(r.y0) - oy) * sy
                x1, y1 = (float(r.x1) - ox) * sx, (float(r.y1) - oy) * sy
                if abs(x1 - x0) <= 4.0 and abs(y1 - y0) >= 20.0:
                    xc = (x0 + x1) * 0.5
                    ys, ye = max(min(y0, y1), top_y), min(max(y0, y1), usable_h)
                    if min_x <= xc <= max_x and ye - ys >= 20.0:
                        vert_segments.append((xc, ys, ye))

    if not vert_segments:
        return None

    vert_segments.sort(key=lambda t: t[0])
    clusters: list[list[tuple[float, float, float]]] = [[vert_segments[0]]]
    for seg in vert_segments[1:]:
        mean_x = sum(s[0] for s in clusters[-1]) / len(clusters[-1])
        if abs(seg[0] - mean_x) <= 8.0:
            clusters[-1].append(seg)
        else:
            clusters.append([seg])

    best_x: float | None = None
    best_span = 0.0
    for cl in clusters:
        span = max(s[2] for s in cl) - min(s[1] for s in cl)
        if span >= min_div_span and span > best_span:
            best_span = span
            best_x = sum(s[0] for s in cl) / len(cl)
    return best_x


def _detect_center_viewport_divider_x_raster(png_path: Path) -> float | None:
    """
    Scan rendered grayscale PNG columns strictly between 46% and 56% of image width
    (above bottom 12% title block and below top 3% border).
    Require a vertical frame divider spanning >= 80% of the active drawing height so
    interior walls or Grid E lines that stop short of the outer frame never cause a split.
    """
    if not png_path.exists():
        return None
    img = cv2.imread(str(png_path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    ih, iw = img.shape[:2]
    y0 = int(ih * 0.03)
    y1 = int(ih * 0.88)
    x0 = int(iw * 0.46)
    x1 = int(iw * 0.56)
    if y1 <= y0 or x1 <= x0:
        return None

    dark = img[y0:y1, x0:x1] < 200
    if dark.shape[1] >= 3:
        band_dark = dark.copy()
        band_dark[:, 1:] |= dark[:, :-1]
        band_dark[:, :-1] |= dark[:, 1:]
    else:
        band_dark = dark

    col_coverage = band_dark.mean(axis=0)
    best_idx = int(np.argmax(col_coverage))
    if float(col_coverage[best_idx]) >= 0.80:
        return float(x0 + best_idx)
    return None


def _is_cross_ref_or_note_block(norm_text: str) -> bool:
    """Return True if a normalized text block is a cross-reference callout or long note paragraph."""
    if not norm_text:
        return True
    if any(phrase in norm_text for phrase in _CROSS_REF_PHRASES):
        return True
    if len(norm_text) > 90 or norm_text.count(".") >= 2:
        return True
    return False


def match_title_to_project_level(title: str, project_levels: list | None) -> str:
    """
    Deterministically map a region name or sheet title (e.g. 'GROUND FLOOR PLAN', '2ND FLOOR PLAN',
    'ROOF DECK PLAN', 'ROOF PLAN') to a matching level.id in project_levels.
    Returns '' when no confident match exists.
    """
    if not title or not project_levels:
        return ""
    norm = normalize_spaced_text(title)
    if not norm:
        return ""

    upper_to_id: dict[str, str] = {}
    for lv in project_levels:
        lid = lv.id if hasattr(lv, "id") else (lv.get("id", "") if isinstance(lv, dict) else str(lv))
        lid = str(lid).strip()
        if lid:
            upper_to_id[lid.upper()] = lid
    if not upper_to_id:
        return ""

    # 1. Canonical keyword rules (ROOF DECK is checked strictly before ROOF and stops fallthrough)
    for kw, candidates in _CANONICAL_LEVEL_RULES:
        if kw in norm:
            for cand in candidates:
                if cand in upper_to_id:
                    return upper_to_id[cand]
            # Avoid falling through from ROOF DECK to generic ROOF
            if kw == "ROOF DECK":
                return ""

    # 2. Numeric floor / basement patterns (e.g., "7TH FLOOR PLAN", "LEVEL 7", "B2 PLAN")
    m_fl = re.search(r"\b(\d+)(?:ST|ND|RD|TH)?\s*(?:FLOOR|FLR|LEVEL|LVL)\b", norm)
    if m_fl:
        cand = f"{m_fl.group(1)}F"
        if cand in upper_to_id:
            return upper_to_id[cand]
    m_bsmt = re.search(r"\b(?:BASEMENT\s*(\d+)|B(\d+))\b", norm)
    if m_bsmt:
        num = m_bsmt.group(1) or m_bsmt.group(2)
        cand = f"B{num}"
        if cand in upper_to_id:
            return upper_to_id[cand]

    # 3. Whole-word exact ID match (e.g. "GF", "2F", "RD", "ROOF", "MEZZ")
    for lid_upper, lid in sorted(upper_to_id.items(), key=lambda kv: -len(kv[0])):
        if len(lid_upper) >= 2 and re.search(rf"\b{re.escape(lid_upper)}\b", norm):
            return lid

    return ""


def auto_assign_region_floor_levels(
    pages: list[PageInfo],
    regions: list[PlanRegion],
    project_levels: list | None,
) -> int:
    """
    Auto-populate PlanRegion.floor_level from region name (or parent page sheet_title for single-region pages)
    against project_levels without ever overwriting a non-empty user-assigned floor_level.
    """
    if not project_levels or not regions:
        return 0

    page_by_num = {p.page_number: p for p in pages}
    plan_count_by_page: dict[int, int] = {}
    for r in regions:
        if r.region_type == "plan":
            plan_count_by_page[r.page_number] = plan_count_by_page.get(r.page_number, 0) + 1

    mapped = 0
    for reg in regions:
        if reg.region_type != "plan" or reg.floor_level.strip():
            continue
        matched = match_title_to_project_level(reg.name, project_levels)
        if not matched and plan_count_by_page.get(reg.page_number, 0) == 1:
            pg = page_by_num.get(reg.page_number)
            if pg is not None and pg.sheet_title:
                matched = match_title_to_project_level(pg.sheet_title, project_levels)
        if matched:
            reg.floor_level = matched
            mapped += 1
    return mapped


def build_floor_plan_regions(
    page: pymupdf.Page,
    png_path: Path,
    page_number: int,
    width_px: int,
    height_px: int,
    blocks: list[dict],
    sheet_title: str,
) -> tuple[int, list[PlanRegion]]:
    """Detect single vs dual floor plan viewports (pixel + vector divider + titles) and create PlanRegions."""
    margin_x = round(width_px * 0.025, 2)
    margin_y = round(height_px * 0.03, 2)
    usable_bottom = round(height_px * 0.88, 2)
    usable_h = round(usable_bottom - margin_y, 2)

    divider_x = _detect_center_viewport_divider_x_raster(png_path)
    if divider_x is None:
        divider_x = _detect_center_viewport_divider_x_vector(page, width_px, height_px)
    split_x = divider_x if divider_x is not None else (width_px * 0.5)

    # Collect candidate plan titles, filtering out cross-reference callouts & long note paragraphs
    raw_matches: list[dict] = []
    for blk in blocks:
        if blk["cy"] > usable_bottom + height_px * 0.04:
            continue
        if _is_cross_ref_or_note_block(blk["norm"]):
            continue
        norm_txt = blk["norm"]
        norm_len = max(len(norm_txt), 1)
        bx0 = float(blk.get("x0", blk["cx"]))
        bx1 = float(blk.get("x1", blk["cx"]))
        bw = max(bx1 - bx0, 0.0)
        for m in FLOOR_TITLE_RE.finditer(norm_txt):
            title = re.sub(r"\s+", " ", m.group(1)).strip(" -:/|")
            if not title:
                continue
            mx0 = bx0 + (m.start() / norm_len) * bw
            mx1 = bx0 + (m.end() / norm_len) * bw
            mcx = (mx0 + mx1) * 0.5
            raw_matches.append(
                {
                    "title": title,
                    "cx": mcx,
                    "x0": mx0,
                    "x1": mx1,
                    "font_size": float(blk.get("font_size", 0.0) or 0.0),
                }
            )

    # Prefer prominent/title-sized headings over small annotation text when font_size is available
    max_font = max((item["font_size"] for item in raw_matches), default=0.0)
    if max_font > 0.0:
        prominent_matches = [item for item in raw_matches if item["font_size"] >= max_font * 0.72]
    else:
        prominent_matches = raw_matches

    distinct_titles = list(
        dict.fromkeys(item["title"] for item in sorted(prominent_matches, key=lambda x: x["cx"]))
    )

    # Suppress a false center divider if a single prominent plan title spans across divider_x
    if divider_x is not None and len(distinct_titles) == 1:
        if any(item["x0"] < divider_x < item["x1"] for item in prominent_matches):
            divider_x = None
            split_x = width_px * 0.5

    left_titles: list[str] = []
    right_titles: list[str] = []
    for item in sorted(prominent_matches, key=lambda x: x["cx"]):
        title = item["title"]
        if item["cx"] < split_x:
            if title not in left_titles:
                left_titles.append(title)
        else:
            if title not in right_titles:
                right_titles.append(title)

    has_opposite_distinct = bool(left_titles) and bool(right_titles) and (set(left_titles) != set(right_titles))
    is_dual = (divider_x is not None) or has_opposite_distinct

    if is_dual:
        sx_round = round(split_x, 2)
        left_name = (
            left_titles[0]
            if left_titles
            else (distinct_titles[0] if distinct_titles else f"Page {page_number} Left Plan")
        )
        right_name = (
            right_titles[0]
            if right_titles
            else (distinct_titles[1] if len(distinct_titles) >= 2 else f"Page {page_number} Right Plan")
        )
        left_w = max(20.0, round(sx_round - margin_x - 4.0, 2))
        right_x = round(sx_round + 4.0, 2)
        right_w = max(20.0, round((float(width_px) - margin_x) - right_x, 2))
        regions = [
            PlanRegion(
                region_id=f"reg-p{page_number}-L",
                page_number=page_number,
                name=left_name,
                x_px=margin_x,
                y_px=margin_y,
                width_px=left_w,
                height_px=usable_h,
                auto_detected=True,
            ),
            PlanRegion(
                region_id=f"reg-p{page_number}-R",
                page_number=page_number,
                name=right_name,
                x_px=right_x,
                y_px=margin_y,
                width_px=right_w,
                height_px=usable_h,
                auto_detected=True,
            ),
        ]
        return 2, regions

    single_name = distinct_titles[0] if distinct_titles else (sheet_title or f"Page {page_number} Floor Plan")
    return 1, [
        PlanRegion(
            region_id=f"reg-p{page_number}-1",
            page_number=page_number,
            name=single_name,
            x_px=margin_x,
            y_px=margin_y,
            width_px=max(20.0, round(float(width_px) - 2.0 * margin_x, 2)),
            height_px=usable_h,
            auto_detected=True,
        )
    ]


def build_elevation_regions(
    page: pymupdf.Page,
    png_path: Path,
    page_number: int,
    width_px: int,
    height_px: int,
    blocks: list[dict],
    sheet_title: str,
    sheet_type: str = "elevation",
) -> tuple[int, list[PlanRegion]]:
    """Split multi-view elevation/section sheets (Left/Right or Top/Bottom) into separate regions."""
    margin_x = round(width_px * 0.025, 2)
    margin_y = round(height_px * 0.03, 2)
    usable_bottom = round(height_px * 0.88, 2)
    usable_h = max(20.0, round(usable_bottom - margin_y, 2))
    full_w = max(20.0, round(float(width_px) - 2.0 * margin_x, 2))

    raw_matches: list[dict] = []
    for blk in blocks:
        if blk["cy"] > usable_bottom + height_px * 0.04:
            continue
        if _is_cross_ref_or_note_block(blk["norm"]):
            continue
        norm_txt = blk["norm"]
        norm_len = max(len(norm_txt), 1)
        bx0 = float(blk.get("x0", blk["cx"]))
        bx1 = float(blk.get("x1", blk["cx"]))
        bw = max(bx1 - bx0, 0.0)
        by0 = float(blk.get("y0", blk["cy"]))
        by1 = float(blk.get("y1", blk["cy"]))
        for m in ELEVATION_VIEW_TITLE_RE.finditer(norm_txt):
            title = re.sub(r"\s+", " ", m.group(1)).strip(" -:/|")
            if not title:
                continue
            mx0 = bx0 + (m.start() / norm_len) * bw
            mx1 = bx0 + (m.end() / norm_len) * bw
            mcx = (mx0 + mx1) * 0.5
            raw_matches.append(
                {
                    "title": title,
                    "cx": mcx,
                    "cy": float(blk["cy"]),
                    "x0": mx0,
                    "x1": mx1,
                    "y0": by0,
                    "y1": by1,
                    "font_size": float(blk.get("font_size", 0.0) or 0.0),
                }
            )

    max_font = max((item["font_size"] for item in raw_matches), default=0.0)
    prominent_matches = (
        [item for item in raw_matches if item["font_size"] >= max_font * 0.68]
        if max_font > 0.0
        else raw_matches
    )

    # Deduplicate same-title occurrences, preserving first prominent match per title
    by_title: dict[str, dict] = {}
    for item in sorted(prominent_matches, key=lambda x: (-x["font_size"], x["cy"], x["cx"])):
        key = item["title"].upper()
        if key not in by_title:
            by_title[key] = item
    unique_items = list(by_title.values())

    divider_x = _detect_center_viewport_divider_x_raster(png_path)
    if divider_x is None:
        divider_x = _detect_center_viewport_divider_x_vector(page, width_px, height_px)

    if len(unique_items) >= 2:
        xs = [it["cx"] for it in unique_items]
        ys = [it["cy"] for it in unique_items]
        x_spread = max(xs) - min(xs)
        y_spread = max(ys) - min(ys)

        # Case 1: Stacked Top / Bottom multi-elevation or multi-section views
        if divider_x is None and y_spread >= usable_h * 0.22 and x_spread < width_px * 0.25:
            stacked = sorted(unique_items, key=lambda it: it["cy"])[:2]
            top_it, bot_it = stacked[0], stacked[1]
            if top_it["cy"] >= margin_y + usable_h * 0.28 and bot_it["cy"] >= margin_y + usable_h * 0.65:
                # Titles sit below each elevation drawing
                split_y = min(bot_it["y0"] - 16.0, top_it["y1"] + max(10.0, height_px * 0.018))
            elif top_it["cy"] <= margin_y + usable_h * 0.25 and bot_it["cy"] <= margin_y + usable_h * 0.68:
                # Titles sit above each elevation drawing
                split_y = max(top_it["y1"] + 16.0, bot_it["y0"] - max(10.0, height_px * 0.018))
            else:
                split_y = 0.5 * (top_it["cy"] + bot_it["cy"])
            split_y = max(margin_y + 24.0, min(usable_bottom - 24.0, round(split_y, 2)))
            top_h = max(20.0, round(split_y - margin_y - 2.0, 2))
            bot_y = round(split_y + 2.0, 2)
            bot_h = max(20.0, round(usable_bottom - bot_y, 2))
            return 2, [
                PlanRegion(
                    region_id=f"reg-p{page_number}-elev-T",
                    page_number=page_number,
                    name=top_it["title"],
                    region_type="elevation",
                    floor_level="",
                    x_px=margin_x,
                    y_px=margin_y,
                    width_px=full_w,
                    height_px=top_h,
                    auto_detected=True,
                ),
                PlanRegion(
                    region_id=f"reg-p{page_number}-elev-B",
                    page_number=page_number,
                    name=bot_it["title"],
                    region_type="elevation",
                    floor_level="",
                    x_px=margin_x,
                    y_px=bot_y,
                    width_px=full_w,
                    height_px=bot_h,
                    auto_detected=True,
                ),
            ]

        # Case 2: Side-by-side Left / Right multi-elevation views
        by_x = sorted(unique_items, key=lambda it: it["cx"])
        if divider_x is not None:
            split_x = float(divider_x)
        elif x_spread >= width_px * 0.22:
            split_x = max(width_px * 0.30, min(width_px * 0.70, 0.5 * (by_x[0]["cx"] + by_x[-1]["cx"])))
        else:
            split_x = None

        if split_x is not None:
            left_it = next((it for it in by_x if it["cx"] < split_x), by_x[0])
            right_it = next((it for it in reversed(by_x) if it["cx"] >= split_x), by_x[-1])
            if left_it["title"].upper() != right_it["title"].upper() or divider_x is not None:
                sx_round = round(split_x, 2)
                left_w = max(20.0, round(sx_round - margin_x - 4.0, 2))
                right_x = round(sx_round + 4.0, 2)
                right_w = max(20.0, round((float(width_px) - margin_x) - right_x, 2))
                return 2, [
                    PlanRegion(
                        region_id=f"reg-p{page_number}-elev-L",
                        page_number=page_number,
                        name=left_it["title"],
                        region_type="elevation",
                        floor_level="",
                        x_px=margin_x,
                        y_px=margin_y,
                        width_px=left_w,
                        height_px=usable_h,
                        auto_detected=True,
                    ),
                    PlanRegion(
                        region_id=f"reg-p{page_number}-elev-R",
                        page_number=page_number,
                        name=right_it["title"],
                        region_type="elevation",
                        floor_level="",
                        x_px=right_x,
                        y_px=margin_y,
                        width_px=right_w,
                        height_px=usable_h,
                        auto_detected=True,
                    ),
                ]

    if divider_x is not None:
        sx_round = round(float(divider_x), 2)
        left_w = max(20.0, round(sx_round - margin_x - 4.0, 2))
        right_x = round(sx_round + 4.0, 2)
        right_w = max(20.0, round((float(width_px) - margin_x) - right_x, 2))
        base_label = "Elevation" if sheet_type == "elevation" else "Section"
        combined_names: tuple[str, str] | None = None
        for blk in blocks:
            if _is_cross_ref_or_note_block(blk["norm"]):
                continue
            cm = COMBINED_ELEVATION_TITLE_RE.search(blk["norm"])
            if cm:
                v1 = f"{' '.join(cm.group(1).split())} ELEVATION"
                v2 = f"{' '.join(cm.group(2).split())} ELEVATION"
                combined_names = (v1, v2)
                break
        left_nm = combined_names[0] if combined_names else f"Left {base_label}"
        right_nm = combined_names[1] if combined_names else f"Right {base_label}"
        return 2, [
            PlanRegion(
                region_id=f"reg-p{page_number}-elev-L",
                page_number=page_number,
                name=left_nm,
                region_type="elevation",
                floor_level="",
                x_px=margin_x,
                y_px=margin_y,
                width_px=left_w,
                height_px=usable_h,
                auto_detected=True,
            ),
            PlanRegion(
                region_id=f"reg-p{page_number}-elev-R",
                page_number=page_number,
                name=right_nm,
                region_type="elevation",
                floor_level="",
                x_px=right_x,
                y_px=margin_y,
                width_px=right_w,
                height_px=usable_h,
                auto_detected=True,
            ),
        ]

    # Check plural / combined heading (e.g. "FRONT (SOUTH) & REAR (NORTH) ELEVATIONS") when no individual view titles matched
    combined_match = None
    for blk in sorted(blocks, key=lambda x: (-float(x.get("font_size", 0.0) or 0.0), x["cy"])):
        if _is_cross_ref_or_note_block(blk["norm"]):
            continue
        cm = COMBINED_ELEVATION_TITLE_RE.search(blk["norm"])
        if cm:
            combined_match = cm
            break
    if combined_match is None and sheet_title:
        combined_match = COMBINED_ELEVATION_TITLE_RE.search(sheet_title)
    if combined_match is not None:
        view_1 = f"{' '.join(combined_match.group(1).split())} ELEVATION"
        view_2 = f"{' '.join(combined_match.group(2).split())} ELEVATION"
        split_mode = "lr"
        split_coord = round(width_px * 0.5, 2)
        if png_path.exists():
            img_gray = cv2.imread(str(png_path), cv2.IMREAD_GRAYSCALE)
            if img_gray is not None and img_gray.size > 0:
                ry0 = max(0, int(round(margin_y)))
                ry1 = min(img_gray.shape[0], int(round(usable_bottom)))
                rx0 = max(0, int(round(margin_x)))
                rx1 = min(img_gray.shape[1], int(round(width_px - margin_x)))
                roi = img_gray[ry0:ry1, rx0:rx1]
                if roi.shape[0] > 40 and roi.shape[1] > 40:
                    ink = (roi < 240).astype(np.float32)
                    row_prof = ink.mean(axis=1)
                    col_prof = ink.mean(axis=0)
                    r_lo = int(roi.shape[0] * 0.30)
                    r_hi = max(r_lo + 1, int(roi.shape[0] * 0.70))
                    c_lo = int(roi.shape[1] * 0.35)
                    c_hi = max(c_lo + 1, int(roi.shape[1] * 0.65))
                    best_ry = r_lo + int(np.argmin(row_prof[r_lo:r_hi]))
                    best_cx = c_lo + int(np.argmin(col_prof[c_lo:c_hi]))
                    h_min = float(row_prof[best_ry])
                    v_min = float(col_prof[best_cx])
                    top_ink = float(ink[:best_ry, :].mean()) > 0.002 if best_ry > 10 else False
                    bot_ink = float(ink[best_ry + 1 :, :].mean()) > 0.002 if best_ry < roi.shape[0] - 10 else False
                    left_ink = float(ink[:, :best_cx].mean()) > 0.002 if best_cx > 10 else False
                    right_ink = float(ink[:, best_cx + 1 :].mean()) > 0.002 if best_cx < roi.shape[1] - 10 else False
                    if top_ink and bot_ink and h_min <= 0.015 and (h_min < v_min or not (left_ink and right_ink) or v_min > 0.015):
                        split_mode = "tb"
                        split_coord = round(margin_y + best_ry, 2)
                    elif left_ink and right_ink and v_min <= 0.025:
                        split_mode = "lr"
                        split_coord = round(margin_x + best_cx, 2)
        if split_mode == "tb":
            split_y = max(margin_y + 24.0, min(usable_bottom - 24.0, split_coord))
            top_h = max(20.0, round(split_y - margin_y - 2.0, 2))
            bot_y = round(split_y + 2.0, 2)
            bot_h = max(20.0, round(usable_bottom - bot_y, 2))
            return 2, [
                PlanRegion(
                    region_id=f"reg-p{page_number}-elev-T",
                    page_number=page_number,
                    name=view_1,
                    region_type="elevation",
                    floor_level="",
                    x_px=margin_x,
                    y_px=margin_y,
                    width_px=full_w,
                    height_px=top_h,
                    auto_detected=True,
                ),
                PlanRegion(
                    region_id=f"reg-p{page_number}-elev-B",
                    page_number=page_number,
                    name=view_2,
                    region_type="elevation",
                    floor_level="",
                    x_px=margin_x,
                    y_px=bot_y,
                    width_px=full_w,
                    height_px=bot_h,
                    auto_detected=True,
                ),
            ]
        sx_round = max(margin_x + 24.0, min(float(width_px) - margin_x - 24.0, split_coord))
        left_w = max(20.0, round(sx_round - margin_x - 4.0, 2))
        right_x = round(sx_round + 4.0, 2)
        right_w = max(20.0, round((float(width_px) - margin_x) - right_x, 2))
        return 2, [
            PlanRegion(
                region_id=f"reg-p{page_number}-elev-L",
                page_number=page_number,
                name=view_1,
                region_type="elevation",
                floor_level="",
                x_px=margin_x,
                y_px=margin_y,
                width_px=left_w,
                height_px=usable_h,
                auto_detected=True,
            ),
            PlanRegion(
                region_id=f"reg-p{page_number}-elev-R",
                page_number=page_number,
                name=view_2,
                region_type="elevation",
                floor_level="",
                x_px=right_x,
                y_px=margin_y,
                width_px=right_w,
                height_px=usable_h,
                auto_detected=True,
            ),
        ]

    single_name = (
        unique_items[0]["title"]
        if len(unique_items) == 1
        else (sheet_title or ("Elevation" if sheet_type == "elevation" else "Section"))
    )
    return 1, [
        PlanRegion(
            region_id=f"reg-p{page_number}-elev-1",
            page_number=page_number,
            name=single_name,
            region_type="elevation",
            floor_level="",
            x_px=margin_x,
            y_px=margin_y,
            width_px=full_w,
            height_px=round(height_px * 0.85, 2),
            auto_detected=True,
        )
    ]



def estimate_raster_skew_deg_from_array(img: np.ndarray | None, max_skew_deg: float = 5.0) -> float:
    """
    Estimate dominant page skew angle in degrees within [-max_skew_deg, +max_skew_deg]
    from a grayscale numpy image array using Canny + probabilistic Hough line segments.
    Returns 0.0 if the image is unskewed (< 0.15 deg) or has insufficient linear structure.
    """
    if img is None or img.size == 0:
        return 0.0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape[:2]
    # Downscale very large scans for fast skew estimation
    scale = min(1.0, 1400.0 / max(h, w, 1))
    if scale < 1.0:
        gray = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    min_len = max(40, int(min(gray.shape[:2]) * 0.08))
    lines = cv2.HoughLinesP(edges, 1, np.pi / 360.0, threshold=60, minLineLength=min_len, maxLineGap=12)
    if lines is None or len(lines) < 4:
        return 0.0

    angles: list[tuple[float, float]] = []
    for seg in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = map(float, seg)
        dx, dy = x2 - x1, y2 - y1
        length = float(np.hypot(dx, dy))
        if length < min_len:
            continue
        ang = float(np.degrees(np.arctan2(dy, dx)))
        # Normalize near-horizontal and near-vertical segments to [-45, 45]
        if -45.0 <= ang <= 45.0:
            dev = ang
        elif ang > 45.0:
            dev = ang - 90.0
        else:
            dev = ang + 90.0
        if abs(dev) <= max_skew_deg:
            angles.append((dev, length))

    if len(angles) < 4:
        return 0.0

    # Length-weighted median
    angles.sort(key=lambda pair: pair[0])
    total_w = sum(w_i for _, w_i in angles)
    half_w = total_w * 0.5
    acc = 0.0
    median_deg = 0.0
    for deg, w_i in angles:
        acc += w_i
        if acc >= half_w:
            median_deg = deg
            break
    if abs(median_deg) < 0.15:
        return 0.0
    return round(max(-max_skew_deg, min(max_skew_deg, median_deg)), 2)


def estimate_raster_skew_deg(png_path: Path, max_skew_deg: float = 5.0) -> float:
    """
    Estimate dominant page skew angle in degrees within [-max_skew_deg, +max_skew_deg]
    for scanned/raster plans using Canny + probabilistic Hough line segments.
    Returns 0.0 if the page is unskewed (< 0.15 deg) or has insufficient linear structure.
    """
    if not png_path.exists():
        return 0.0
    img = cv2.imread(str(png_path), cv2.IMREAD_GRAYSCALE)
    return estimate_raster_skew_deg_from_array(img, max_skew_deg=max_skew_deg)


def deskew_image_array(img: np.ndarray, skew_deg: float) -> np.ndarray:
    """Apply affine rotation deskew via cv2.warpAffine when |skew_deg| > 0.2 deg."""
    if img is None or img.size == 0 or abs(float(skew_deg)) <= 0.2:
        return img
    h, w = img.shape[:2]
    mat = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), float(skew_deg), 1.0)
    border_val: int | tuple[int, int, int] = 255 if img.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(
        img,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )


def inspect_and_render_pdf(
    pdf_path: Path,
    pages_dir: Path,
    dpi: int = DEFAULT_RENDER_DPI,
    start_page_index: int = 0,
    project_levels: list | None = None,
) -> tuple[list[PageInfo], list[PlanRegion]]:
    """
    Inspect pages of a PDF starting at 0-based start_page_index, render PNG previews into pages_dir,
    classify each sheet strictly from its own normalized text, and auto-create PlanRegions for floor plans.
    """
    pages_dir.mkdir(parents=True, exist_ok=True)
    try:
        doc = pymupdf.open(pdf_path)
    except Exception as exc:
        raise InvalidPdfError(f"Unable to open PDF document: {exc}") from exc

    try:
        if len(doc) == 0:
            raise InvalidPdfError("PDF document contains no pages.")
        max_pages = get_max_import_pages()
        if len(doc) > max_pages:
            raise InvalidPdfError(
                f"PDF document has {len(doc)} pages (maximum allowed is {max_pages} pages per import)."
            )

        pages: list[PageInfo] = []
        regions: list[PlanRegion] = []
        start_idx = max(0, int(start_page_index))
        for idx in range(start_idx, len(doc)):
            page = doc[idx]
            page_number = idx + 1
            classification, drawing_count, image_count, text_word_count, image_coverage = (
                classify_page(page)
            )
            effective_dpi = clamp_render_dpi(page.rect, dpi)
            pix = page.get_pixmap(dpi=effective_dpi, alpha=False)
            image_filename = f"page_{page_number:03d}.png"
            png_path = pages_dir / image_filename
            pix.save(str(png_path))
            skew_deg = estimate_raster_skew_deg(png_path) if classification in ("scanned", "hybrid") else 0.0
            if abs(skew_deg) > 0.2:
                raw_bgr = cv2.imread(str(png_path), cv2.IMREAD_COLOR)
                if raw_bgr is not None and raw_bgr.size > 0:
                    cv2.imwrite(str(png_path), deskew_image_array(raw_bgr, skew_deg))

            width_px = int(pix.width)
            height_px = int(pix.height)
            blocks = _extract_text_blocks_px(page, width_px, height_px)
            words = page.get_text("words")
            full_norm = normalize_spaced_text(page.get_text("text"))

            sheet_number = _extract_sheet_number(words, page, width_px, height_px)
            sheet_type = classify_sheet_type_from_text(full_norm)
            sheet_title = _extract_sheet_title(blocks, sheet_type, full_norm)

            viewport_count = 1
            if sheet_type in ("floor_plan", "structural_plan", "roof_plan"):
                viewport_count, page_regions = build_floor_plan_regions(
                    page,
                    png_path,
                    page_number,
                    width_px,
                    height_px,
                    blocks,
                    sheet_title,
                )
                regions.extend(page_regions)
            elif sheet_type in ("elevation", "section"):
                viewport_count, page_regions = build_elevation_regions(
                    page,
                    png_path,
                    page_number,
                    width_px,
                    height_px,
                    blocks,
                    sheet_title,
                    sheet_type=sheet_type,
                )
                regions.extend(page_regions)

            pages.append(
                PageInfo(
                    page_number=page_number,
                    width_pt=round(float(page.rect.width), 3),
                    height_pt=round(float(page.rect.height), 3),
                    width_px=width_px,
                    height_px=height_px,
                    dpi=effective_dpi,
                    classification=classification,
                    drawing_count=drawing_count,
                    image_count=image_count,
                    text_word_count=text_word_count,
                    image_coverage=image_coverage,
                    image_filename=image_filename,
                    sheet_number=sheet_number,
                    sheet_title=sheet_title,
                    sheet_type=sheet_type,
                    viewport_count=viewport_count,
                    skew_deg=skew_deg,
                )
            )
        if project_levels:
            auto_assign_region_floor_levels(pages, regions, project_levels)
        return pages, regions
    finally:
        doc.close()


def compute_scale_metrics(
    x1_px: float,
    y1_px: float,
    x2_px: float,
    y2_px: float,
    known_distance: float,
    unit: str,
) -> tuple[float, float, float, float]:
    """Return (pixel_distance, real_distance_m, meters_per_px, pixels_per_m)."""
    if unit not in UNIT_TO_METERS:
        raise ValueError(f"Unsupported calibration unit: {unit}")
    pixel_distance = hypot(x2_px - x1_px, y2_px - y1_px)
    if pixel_distance <= 1e-6:
        raise ValueError("Calibration points must be distinct (non-zero pixel distance).")
    if known_distance <= 0:
        raise ValueError("Known distance must be positive.")

    real_distance_m = known_distance * UNIT_TO_METERS[unit]
    meters_per_px = real_distance_m / pixel_distance
    pixels_per_m = pixel_distance / real_distance_m
    return pixel_distance, real_distance_m, meters_per_px, pixels_per_m


def px_to_plan_m(
    x_px: float,
    y_px: float,
    calibration: ScaleCalibration,
) -> tuple[float, float]:
    """
    Convert image pixel coordinates (origin top-left, +Y down) into plan meters
    (origin at calibration.origin_px, +X right, +Y up) compatible with
    backend.app.geometry.plan_to_staad(x_m, y_plan_m, elevation_m).
    """
    x_m = round((x_px - calibration.origin_px.x_px) * calibration.meters_per_px, 4)
    y_m = round((calibration.origin_px.y_px - y_px) * calibration.meters_per_px, 4)
    return x_m, y_m


_SCALE_CALLOUT_RE = re.compile(
    r"(?:SCALE\s*[:=]?\s*)?\b1\s*[:/]\s*(\d{2,4})\s*M?\b",
    re.IGNORECASE,
)
_IMPERIAL_SCALE_RE = re.compile(
    r"(?:SCALE\s*[:=]?\s*)?\b(\d+)\s*/\s*(\d+)\s*(?:\"|IN\.?|'')?\s*=\s*1\s*(?:'|FT\.?)\s*(?:-\s*0\s*(?:\"|IN\.?|'')?)?",
    re.IGNORECASE,
)
_NTS_RE = re.compile(r"\b(?:N\.?T\.?S\.?|NOT\s+TO\s+SCALE)\b", re.IGNORECASE)
_DIM_TOKEN_RE = re.compile(r"^\s*(\d+(?:\.\d{1,3})?)\s*(?:m|mm)?\s*$", re.IGNORECASE)


def detect_scale_callout_from_page(
    pdf_path: Path,
    page_info: PageInfo,
    region: PlanRegion | None = None,
) -> tuple[int, float, str] | None:
    """
    Parse metric (1:20 .. 1:1000) or imperial (e.g. '1/4\" = 1\'-0\"') architectural/structural
    scale callouts from embedded PDF text on `page_info` (or `region`) and return:
      (scale_denominator, pixels_per_m, matched_text)
    Returns None if the sheet/region is explicitly marked NTS / NOT TO SCALE or no valid
    scale callout is found.
    """
    if not pdf_path.is_file():
        return None
    doc = pymupdf.open(str(pdf_path))
    try:
        if page_info.page_number < 1 or page_info.page_number > len(doc):
            return None
        page = doc[page_info.page_number - 1]
        blocks = _extract_text_blocks_px(page, page_info.width_px, page_info.height_px)
        candidates: list[tuple[int, int, str]] = []
        has_nts_in_scope = False
        for blk in blocks:
            txt = blk.get("norm") or normalize_spaced_text(blk.get("raw", ""))
            if not txt:
                continue
            in_reg = True
            if region is not None:
                cx = float(blk.get("cx", 0.0))
                cy = float(blk.get("cy", 0.0))
                in_reg = (
                    region.x_px <= cx <= (region.x_px + region.width_px)
                    and region.y_px <= cy <= (region.y_px + region.height_px)
                )
            if in_reg and _NTS_RE.search(txt):
                has_nts_in_scope = True
            for m in _SCALE_CALLOUT_RE.finditer(txt):
                denom = int(m.group(1))
                if denom < 20 or denom > 1000:
                    continue
                score = (2 if "SCALE" in txt.upper() else 1) + (2 if in_reg else 0)
                candidates.append((score, denom, m.group(0).strip()))
            for im in _IMPERIAL_SCALE_RE.finditer(txt):
                num = int(im.group(1))
                den = int(im.group(2))
                if num <= 0 or den <= 0:
                    continue
                # inches on paper per 12 inches real -> denominator = 12 * den / num
                imp_denom = int(round((12.0 * den) / float(num)))
                if imp_denom < 12 or imp_denom > 1000:
                    continue
                score = (2 if "SCALE" in txt.upper() else 1) + (2 if in_reg else 0)
                candidates.append((score, imp_denom, im.group(0).strip()))
        if not candidates:
            return None
        # Reject if NTS is declared and no high-confidence scale callout exists inside the region
        if has_nts_in_scope and not any(c[0] >= 4 for c in candidates):
            return None
        candidates.sort(key=lambda item: (-item[0], item[1]))
        _, denom, matched = candidates[0]
        dpi = max(float(page_info.dpi or DEFAULT_RENDER_DPI), 72.0)
        pixels_per_m = round(((1000.0 / float(denom)) / 25.4) * dpi, 4)
        return denom, pixels_per_m, matched
    finally:
        doc.close()


def infer_scale_from_grid_dimensions(
    pdf_path: Path,
    page_info: PageInfo,
    x_grids: list,
    y_grids: list,
    callout_ppm: float,
    region: PlanRegion | None = None,
) -> tuple[bool, str, float | None]:
    """
    Cross-validate a paper-scale `callout_ppm` against embedded numeric bay dimensions
    between adjacent grid lines to catch 'Fit-to-Paper' PDF print scaling (1.4x-2.0x errors).
    Returns (verified_by_dimensions, warning_message, inferred_ppm).
    """
    if callout_ppm <= 0 or not pdf_path.is_file():
        return False, "", None
    if len(x_grids) < 2 and len(y_grids) < 2:
        return False, "", None

    doc = pymupdf.open(str(pdf_path))
    try:
        if page_info.page_number < 1 or page_info.page_number > len(doc):
            return False, "", None
        page = doc[page_info.page_number - 1]
        words = page.get_text("words")
        dim_tokens: list[tuple[float, float, float]] = []  # (cx, cy, meters)
        for w in words:
            raw = str(w[4]).strip().replace(",", "")
            m = _DIM_TOKEN_RE.match(raw)
            if not m:
                continue
            val = float(m.group(1))
            # Interpret 1.50..25.00 as meters, 1500..25000 as millimeters
            if 1.5 <= val <= 25.0 and "." in m.group(1):
                val_m = val
            elif 1500.0 <= val <= 25000.0 and "." not in m.group(1):
                val_m = val / 1000.0
            else:
                continue
            x0, y0, x1, y1 = _to_display_rect_px(w[:4], page, page_info.width_px, page_info.height_px)
            cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            if region is not None:
                if not (
                    region.x_px - 40 <= cx <= region.x_px + region.width_px + 40
                    and region.y_px - 40 <= cy <= region.y_px + region.height_px + 40
                ):
                    continue
            dim_tokens.append((cx, cy, val_m))

        if not dim_tokens:
            return False, "", None

        implied_ppms: list[float] = []
        xs = sorted(x_grids, key=lambda g: g.coord_px)
        for i in range(len(xs) - 1):
            g1, g2 = xs[i], xs[i + 1]
            bay_px = abs(g2.coord_px - g1.coord_px)
            if bay_px < 20.0:
                continue
            mid_x = 0.5 * (g1.coord_px + g2.coord_px)
            tol_x = max(18.0, bay_px * 0.22)
            y_lo = min(g1.y1_px, g1.y2_px, g2.y1_px, g2.y2_px) - 90.0
            y_hi = max(g1.y1_px, g1.y2_px, g2.y1_px, g2.y2_px) + 90.0
            matched = [
                val_m for (cx, cy, val_m) in dim_tokens
                if abs(cx - mid_x) <= tol_x and y_lo <= cy <= y_hi
            ]
            if matched:
                # Pick token closest to callout_ppm if multiple, else median
                best_m = min(matched, key=lambda vm: abs((bay_px / vm) - callout_ppm))
                implied_ppms.append(bay_px / best_m)

        ys = sorted(y_grids, key=lambda g: g.coord_px)
        for i in range(len(ys) - 1):
            g1, g2 = ys[i], ys[i + 1]
            bay_px = abs(g2.coord_px - g1.coord_px)
            if bay_px < 20.0:
                continue
            mid_y = 0.5 * (g1.coord_px + g2.coord_px)
            tol_y = max(18.0, bay_px * 0.22)
            x_lo = min(g1.x1_px, g1.x2_px, g2.x1_px, g2.x2_px) - 90.0
            x_hi = max(g1.x1_px, g1.x2_px, g2.x1_px, g2.x2_px) + 90.0
            matched = [
                val_m for (cx, cy, val_m) in dim_tokens
                if abs(cy - mid_y) <= tol_y and x_lo <= cx <= x_hi
            ]
            if matched:
                best_m = min(matched, key=lambda vm: abs((bay_px / vm) - callout_ppm))
                implied_ppms.append(bay_px / best_m)

        if not implied_ppms:
            return False, "", None
        implied_ppms.sort()
        inferred = round(implied_ppms[len(implied_ppms) // 2], 4)
        rel_diff = abs(inferred - callout_ppm) / max(callout_ppm, 1e-6)
        if rel_diff > 0.08:
            warn = (
                f"SCALE_MISMATCH_FIT_TO_PAPER: Paper scale callout implies {callout_ppm:.1f} px/m, "
                f"but grid bay dimensions imply {inferred:.1f} px/m ({rel_diff * 100:.1f}% difference — "
                f"sheet may be plotted 'Fit to Paper'). Confirm with 2-point calibration."
            )
            return False, warn, inferred
        return True, "", inferred
    finally:
        doc.close()
