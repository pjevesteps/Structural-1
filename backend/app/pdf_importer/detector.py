from dataclasses import dataclass, field
from functools import lru_cache
import math
from math import hypot
from pathlib import Path
from typing import Any
from uuid import uuid4
import re

import cv2
import numpy as np
import pymupdf

from .inspector import (
    clamp_render_dpi,
    deskew_image_array,
    estimate_raster_skew_deg_from_array,
    px_to_plan_m,
)


def _load_deskewed_page_image(
    png_path: Path,
    skew_deg: float,
    grayscale: bool = True,
) -> np.ndarray | None:
    """
    Load rendered page image and apply cv2.warpAffine deskew if |skew_deg| > 0.2 deg
    and the image on disk still carries matching residual tilt (preventing double rotation).
    """
    if not png_path.exists():
        return None
    flag = cv2.IMREAD_GRAYSCALE if grayscale else cv2.IMREAD_COLOR
    img = cv2.imread(str(png_path), flag)
    if img is None or img.size == 0:
        return img
    if abs(float(skew_deg)) > 0.2:
        residual = estimate_raster_skew_deg_from_array(img)
        if abs(residual) > 0.2:
            img = deskew_image_array(img, float(skew_deg))
    return img
from .schemas import (
    BeamCandidate,
    ColumnCandidate,
    DetectedChbWall,
    DetectedLevel,
    DetectedOpening,
    DetectionMethod,
    ExtractionOptions,
    GridCandidate,
    PageInfo,
    PlanRegion,
    Point2D,
    PointPx,
    ReviewStatus,
    ScaleCalibration,
)

LABEL_PATTERN = re.compile(r"^[A-Za-z0-9]{1,3}'?$")

NON_FLOOR_DATUM_EXCLUDE = (
    "CEILING",
    "FIREWALL",
    "PARAPET",
    "NATURAL GRADE",
    "NAT. GRADE",
    "NAT GRADE",
    "NGL",
    "GRADE LINE",
    "APEX",
    "ROAD",
    "SIDEWALK",
    "SILL",
    "LINTEL",
    "COPING",
    "RIDGE",
    "BUILDING HEIGHT",
    "SCALE",
)

STRUCTURAL_FLOOR_KEYWORDS = (
    "BASEMENT",
    "GROUND FLOOR LINE",
    "GROUND FLOOR",
    "GROUND FLR LINE",
    "GROUND FLR",
    "FIRST FLOOR LINE",
    "FIRST FLOOR",
    "1ST FLOOR LINE",
    "1ST FLOOR",
    "1ST FLR LINE",
    "1ST FLR",
    "SECOND FLOOR LINE",
    "SECOND FLOOR",
    "2ND FLOOR LINE",
    "2ND FLOOR",
    "2ND FLR LINE",
    "2ND FLR",
    "THIRD FLOOR LINE",
    "THIRD FLOOR",
    "3RD FLOOR LINE",
    "3RD FLOOR",
    "3RD FLR LINE",
    "3RD FLR",
    "FOURTH FLOOR",
    "4TH FLOOR",
    "4TH FLR",
    "FIFTH FLOOR",
    "5TH FLOOR",
    "5TH FLR",
    "SIXTH FLOOR",
    "6TH FLOOR",
    "6TH FLR",
    "MEZZANINE",
    "PENTHOUSE",
    "ROOF DECK",
    "ROOF LINE",
    "ROOF BEAM LINE",
    "ROOF BEAM",
    "TOP OF ROOF BEAM",
    "TOP OF SLAB",
    "EAVES LINE",
    "FINISHED FLOOR",
    "FLOOR FINISHED",
    "FLOOR LINE",
)
_SHORT_FLOOR_ABBR_RE = re.compile(
    r"\b(?:GF|GFL|RB|RBL|FFL|TOS|[1-9]FL?|LEVEL\s*\d+)\b",
    re.IGNORECASE,
)
NTH_FLOOR_RE = re.compile(
    r"\b(?:\d+(?:ST|ND|RD|TH)\s+(?:FLOOR|FLR)(?:\s+LINE)?|\d+FL?)\b",
    re.IGNORECASE,
)
MM_STORY_DIM_RE = re.compile(r"^\s*([1-9]\d{3}(?:\.\d+)?)\s*(?:mm)?\s*$", re.IGNORECASE)
METER_STORY_DIM_RE = re.compile(r"^\s*(\d+\.\d{1,3})\s*(?:m|M|mts?\.?)?\s*$")
MIN_STORY_STEP_M = 1.50

ELEV_VALUE_RE = re.compile(
    r"(?:\b(?:EL\.?|ELEV\.?|FFL\.?)\s*)?(?:\+-|([+\-\u00b1]?))\s*(\d+(?:\.\d+)?)\s*(?:m|M|mts?\.?|meters?)\b",
    re.IGNORECASE,
)
ELEV_PREFIX_ONLY_RE = re.compile(
    r"\b(?:EL\.?|ELEV\.?|FFL\.?)\s*(?:\+-|([+\-\u00b1]?))\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
BARE_SIGNED_ELEV_RE = re.compile(
    r"(?:^|[\s(:=/A-Za-z])(\+-|[+\-\u00b1])\s*(\d+\.\d{1,3})(?=$|[\s),;/mM|\]])"
)
LEVEL_TAG_RE = re.compile(
    r"\b(LEVEL\s*\d+|BASEMENT(?:\s*\d+)?|"
    r"GROUND\s+(?:FLOOR|FLR)(?:\s+LINE)?|GFL|GF|"
    r"FIRST\s+(?:FLOOR|FLR)(?:\s+LINE)?|1ST\s+(?:FLOOR|FLR)(?:\s+LINE)?|1FL|1F|"
    r"SECOND\s+(?:FLOOR|FLR)(?:\s+LINE)?|2ND\s+(?:FLOOR|FLR)(?:\s+LINE)?|2FL|2F|"
    r"THIRD\s+(?:FLOOR|FLR)(?:\s+LINE)?|3RD\s+(?:FLOOR|FLR)(?:\s+LINE)?|3FL|3F|"
    r"FOURTH\s+(?:FLOOR|FLR)(?:\s+LINE)?|4TH\s+(?:FLOOR|FLR)(?:\s+LINE)?|4FL|4F|"
    r"FIFTH\s+(?:FLOOR|FLR)(?:\s+LINE)?|5TH\s+(?:FLOOR|FLR)(?:\s+LINE)?|5FL|5F|"
    r"SIXTH\s+(?:FLOOR|FLR)(?:\s+LINE)?|6TH\s+(?:FLOOR|FLR)(?:\s+LINE)?|6FL|6F|"
    r"\d+(?:ST|ND|RD|TH)\s+(?:FLOOR|FLR)(?:\s+LINE)?|"
    r"MEZZANINE|PENTHOUSE|ROOF\s+DECK|ROOF\s+LINE|ROOF\s+BEAM(?:\s+LINE)?|TOP\s+OF\s+ROOF\s+BEAM|RBL|RB|"
    r"TOP\s+OF\s+SLAB|TOS|EAVES\s+LINE)\b",
    re.IGNORECASE,
)


@dataclass
class DetectionOutput:
    method_used: str
    grids: list[GridCandidate]
    columns: list[ColumnCandidate]
    beams: list[BeamCandidate] = field(default_factory=list)
    openings: list[DetectedOpening] = field(default_factory=list)
    chb_walls: list[DetectedChbWall] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    notice: str | None = None


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


def _index_to_letters(idx: int) -> str:
    """0 -> A, 1 -> B, ..., 25 -> Z, 26 -> AA."""
    result = ""
    n = idx
    while True:
        result = chr(ord("A") + (n % 26)) + result
        n = n // 26 - 1
        if n < 0:
            break
    return result


def _round_mm(value_mm: float, step: float = 10.0) -> float:
    rounded = round(value_mm / step) * step
    return max(100.0, float(rounded))


def _estimate_column_dims_mm(
    width_px: float,
    height_px: float,
    calibration: ScaleCalibration | None,
    pixels_per_meter: float | None = None,
) -> tuple[float, float]:
    ppm = (
        calibration.pixels_per_m
        if calibration is not None
        else (pixels_per_meter if (pixels_per_meter is not None and pixels_per_meter > 0) else None)
    )
    if ppm is None or ppm <= 0:
        return 400.0, 400.0
    w_mm = (width_px / ppm) * 1000.0
    d_mm = (height_px / ppm) * 1000.0
    if 120.0 <= w_mm <= 3000.0 and 120.0 <= d_mm <= 3000.0:
        return _round_mm(w_mm), _round_mm(d_mm)
    return 400.0, 400.0


def _region_bounds(page_info: PageInfo, region: PlanRegion | None) -> tuple[float, float, float, float]:
    if region is None:
        return 0.0, 0.0, float(page_info.width_px), float(page_info.height_px)
    return (
        float(region.x_px),
        float(region.y_px),
        float(region.x_px + region.width_px),
        float(region.y_px + region.height_px),
    )


def _exclude_region_boxes(exclude_regions: list[PlanRegion] | None) -> list[tuple[float, float, float, float]]:
    if not exclude_regions:
        return []
    return [
        (float(r.x_px), float(r.y_px), float(r.x_px + r.width_px), float(r.y_px + r.height_px))
        for r in exclude_regions
    ]


class PageCoordinateTransform:
    """Single source of truth for mapping PyMuPDF unrotated page geometry to display pixels."""

    def __init__(self, page: pymupdf.Page, page_info: PageInfo) -> None:
        self.rot_mat = page.rotation_matrix
        self.ox = float(page.rect.x0)
        self.oy = float(page.rect.y0)
        self.sx = page_info.width_px / max(page.rect.width, 1e-6)
        self.sy = page_info.height_px / max(page.rect.height, 1e-6)

    def point_to_px(self, pt: pymupdf.Point) -> tuple[float, float]:
        p = pt * self.rot_mat
        return (float(p.x) - self.ox) * self.sx, (float(p.y) - self.oy) * self.sy

    def rect_to_px(self, rect: pymupdf.Rect) -> tuple[float, float, float, float]:
        r = rect * self.rot_mat
        x0 = (float(r.x0) - self.ox) * self.sx
        y0 = (float(r.y0) - self.oy) * self.sy
        x1 = (float(r.x1) - self.ox) * self.sx
        y1 = (float(r.y1) - self.oy) * self.sy
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def bbox_to_px(self, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
        return self.rect_to_px(pymupdf.Rect(float(x0), float(y0), float(x1), float(y1)))


def _point_in_any_box(x: float, y: float, boxes: list[tuple[float, float, float, float]]) -> bool:
    for ex0, ey0, ex1, ey1 in boxes:
        if ex0 <= x <= ex1 and ey0 <= y <= ey1:
            return True
    return False


def _segment_excluded_by_boxes(
    axis: str,
    coord: float,
    lo: float,
    hi: float,
    boxes: list[tuple[float, float, float, float]],
) -> bool:
    if not boxes:
        return False
    mid = 0.5 * (lo + hi)
    if axis == "x":
        return _point_in_any_box(coord, mid, boxes)
    return _point_in_any_box(mid, coord, boxes)


def _mask_image_exclude_boxes(
    img: np.ndarray,
    offset_x: float,
    offset_y: float,
    boxes: list[tuple[float, float, float, float]],
) -> np.ndarray:
    if not boxes:
        return img
    masked = img.copy()
    h, w = masked.shape[:2]
    for ex0, ey0, ex1, ey1 in boxes:
        x0 = max(0, int(math.floor(ex0 - offset_x)))
        y0 = max(0, int(math.floor(ey0 - offset_y)))
        x1 = min(w, int(math.ceil(ex1 - offset_x)))
        y1 = min(h, int(math.ceil(ey1 - offset_y)))
        if x1 > x0 and y1 > y0:
            masked[y0:y1, x0:x1] = 255
    return masked


def _in_outer_border_margin(
    axis: str,
    coord: float,
    span_start: float,
    span_end: float,
    bounds: tuple[float, float, float, float],
    margin_ratio: float,
) -> bool:
    """Return True if a segment lies within the outer border_margin_ratio of bounds edges."""
    bx0, by0, bx1, by1 = bounds
    bw = max(bx1 - bx0, 1.0)
    bh = max(by1 - by0, 1.0)
    lo, hi = min(span_start, span_end), max(span_start, span_end)

    if margin_ratio <= 0.0:
        return False
    margin_x = bw * margin_ratio
    margin_y = bh * margin_ratio

    if axis == "x":
        if coord <= bx0 + margin_x or coord >= bx1 - margin_x:
            return True
        if hi <= by0 + margin_y or lo >= by1 - margin_y:
            return True
        return False

    if coord <= by0 + margin_y or coord >= by1 - margin_y:
        return True
    if hi <= bx0 + margin_x or lo >= bx1 - margin_x:
        return True
    return False


def _clip_segment_to_bounds(
    axis: str,
    coord: float,
    span_start: float,
    span_end: float,
    bounds: tuple[float, float, float, float],
) -> tuple[float, float] | None:
    bx0, by0, bx1, by1 = bounds
    lo, hi = min(span_start, span_end), max(span_start, span_end)
    if axis == "x":
        if coord < bx0 or coord > bx1:
            return None
        clipped_lo = max(lo, by0)
        clipped_hi = min(hi, by1)
        return (clipped_lo, clipped_hi) if clipped_hi > clipped_lo else None
    if coord < by0 or coord > by1:
        return None
    clipped_lo = max(lo, bx0)
    clipped_hi = min(hi, bx1)
    return (clipped_lo, clipped_hi) if clipped_hi > clipped_lo else None


def _cluster_1d(items: list[tuple[float, float, float]], tol: float) -> list[dict]:
    """
    Cluster colinear segments by primary coordinate within `tol` px.
    Each item is (coord, span_start, span_end) where span_start <= span_end.
    """
    if not items:
        return []
    sorted_items = sorted(items, key=lambda t: t[0])
    clusters: list[list[tuple[float, float, float]]] = [[sorted_items[0]]]
    for item in sorted_items[1:]:
        cluster_mean = sum(x[0] for x in clusters[-1]) / len(clusters[-1])
        if abs(item[0] - cluster_mean) <= tol:
            clusters[-1].append(item)
        else:
            clusters.append([item])

    results = []
    for cl in clusters:
        coord = sum(x[0] for x in cl) / len(cl)
        intervals = sorted((min(x[1], x[2]), max(x[1], x[2])) for x in cl)
        merged: list[tuple[float, float]] = [intervals[0]]
        for s, e in intervals[1:]:
            if s <= merged[-1][1] + 2.0:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        covered = sum(e - s for s, e in merged)
        max_single = max(e - s for s, e in merged)
        min_span = merged[0][0]
        max_span = merged[-1][1]
        results.append(
            {
                "coord": coord,
                "min_span": min_span,
                "max_span": max_span,
                "span": max_span - min_span,
                "covered": covered,
                "max_single": max_single,
                "count": len(cl),
            }
        )
    return results


def _cluster_qualifies_as_grid(
    cl: dict,
    min_span_px: float,
    merge_dashed: bool,
) -> bool:
    if cl["span"] < min_span_px:
        return False
    if not merge_dashed:
        return cl["max_single"] >= min_span_px
    if cl["max_single"] >= min_span_px * 0.65:
        return True
    if cl["covered"] >= cl["span"] * 0.25:
        return True
    if cl["count"] >= 3 and cl["covered"] >= cl["span"] * 0.10:
        return True
    return False


def _find_grid_label(
    axis: str,
    coord: float,
    span_min: float,
    span_max: float,
    words: list[tuple[int, float, float, str]],
    used_word_indices: set[int],
    endpoint_radius_px: float = 65.0,
) -> str | None:
    """Match a short (1-3 char alphanumeric, optional prime like 1') grid label near either endpoint."""
    best_idx: int | None = None
    best_label: str | None = None
    best_score = float("inf")

    for w_idx, wx, wy, text in words:
        if w_idx in used_word_indices:
            continue
        cleaned = text.strip()
        if not LABEL_PATTERN.match(cleaned):
            continue

        if axis == "x":
            d_start = hypot(wx - coord, wy - span_min)
            d_end = hypot(wx - coord, wy - span_max)
            perp = abs(wx - coord)
            inside = span_min + 4.0 < wy < span_max - 4.0
        else:
            d_start = hypot(wx - span_min, wy - coord)
            d_end = hypot(wx - span_max, wy - coord)
            perp = abs(wy - coord)
            inside = span_min + 4.0 < wx < span_max - 4.0

        end_dist = min(d_start, d_end)
        if end_dist > endpoint_radius_px or perp > 32.0:
            continue

        penalty = 18.0 if inside and end_dist > 12.0 else 0.0
        score = end_dist + perp * 0.5 + penalty
        if score < best_score:
            best_score = score
            best_idx = w_idx
            best_label = cleaned

    if best_idx is not None:
        used_word_indices.add(best_idx)
    return best_label


def _extract_rect_from_drawing(
    drawing: dict,
    rot_mat: pymupdf.Matrix,
    ox: float,
    oy: float,
    sx: float,
    sy: float,
):
    """Extract axis-aligned rectangle bounds in display px (respecting page.rotation_matrix)."""
    items = drawing.get("items", [])
    rects: list[tuple[float, float, float, float]] = []
    line_segs: list[tuple[float, float, float, float]] = []

    for item in items:
        op = item[0]
        if op == "re":
            r = item[1] * rot_mat
            x0 = (float(r.x0) - ox) * sx
            y0 = (float(r.y0) - oy) * sy
            x1 = (float(r.x1) - ox) * sx
            y1 = (float(r.y1) - oy) * sy
            rects.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        elif op == "qu":
            q = item[1]
            pts = [p * rot_mat for p in (q.ul, q.ur, q.ll, q.lr)]
            xs = [(float(p.x) - ox) * sx for p in pts]
            ys = [(float(p.y) - oy) * sy for p in pts]
            rects.append((min(xs), min(ys), max(xs), max(ys)))
        elif op == "l":
            p1 = item[1] * rot_mat
            p2 = item[2] * rot_mat
            line_segs.append(
                (
                    (float(p1.x) - ox) * sx,
                    (float(p1.y) - oy) * sy,
                    (float(p2.x) - ox) * sx,
                    (float(p2.y) - oy) * sy,
                )
            )

    if not rects and len(line_segs) in (4, 5):
        xs = [v for seg in line_segs for v in (seg[0], seg[2])]
        ys = [v for seg in line_segs for v in (seg[1], seg[3])]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        w, h = x1 - x0, y1 - y0
        if w > 2.0 and h > 2.0:
            axis_aligned = all(
                abs(seg[0] - seg[2]) <= 1.5 or abs(seg[1] - seg[3]) <= 1.5
                for seg in line_segs
            )
            if axis_aligned and (drawing.get("closePath") or drawing.get("fill") is not None):
                rects.append((x0, y0, x1, y1))
                line_segs = []

    return rects, line_segs


def _format_grid_ref(x_label: str, y_label: str) -> str:
    """Format intersection grid reference putting alphabetic axis first when mixed (e.g. A-1, A-1', B-3)."""
    x_alpha = bool(re.match(r"^[A-Za-z]+'?$", x_label.strip()))
    y_alpha = bool(re.match(r"^[A-Za-z]+'?$", y_label.strip()))
    if x_alpha and not y_alpha:
        return f"{x_label}-{y_label}"
    return f"{y_label}-{x_label}"


def _box_iou(a: dict, b: dict) -> float:
    ix0 = max(a["x0"], b["x0"])
    iy0 = max(a["y0"], b["y0"])
    ix1 = min(a["x1"], b["x1"])
    iy1 = min(a["y1"], b["y1"])
    iw = max(0.0, ix1 - ix0)
    ih = max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max((a["x1"] - a["x0"]) * (a["y1"] - a["y0"]), 1e-6)
    area_b = max((b["x1"] - b["x0"]) * (b["y1"] - b["y0"]), 1e-6)
    return inter / max(area_a + area_b - inter, 1e-6)


def _fill_brightness(fill) -> float:
    """Return approximate luminance in [0.0, 1.0] for a PyMuPDF drawing fill tuple."""
    if fill is None:
        return 1.0
    if isinstance(fill, (int, float)):
        return float(fill)
    vals = [float(v) for v in fill]
    if len(vals) == 1:
        return vals[0]
    if len(vals) == 3:
        return (vals[0] + vals[1] + vals[2]) / 3.0
    if len(vals) >= 4:
        c, m, y, k = vals[0], vals[1], vals[2], vals[3]
        return (1.0 - (c + m + y) / 3.0) * (1.0 - k)
    return 1.0


def _extract_text_word_boxes_px(
    page: pymupdf.Page,
    page_info: PageInfo,
    pad_px: float = 3.0,
) -> list[tuple[float, float, float, float, float, float, float, float]]:
    """
    Return all embedded PDF word bounding boxes in rendered pixel coordinates:
    (raw_x0, raw_y0, raw_x1, raw_y1, pad_x0, pad_y0, pad_x1, pad_y1).
    """
    rot_mat = page.rotation_matrix
    ox = float(page.rect.x0)
    oy = float(page.rect.y0)
    sx = float(page_info.width_px) / max(float(page.rect.width), 1.0)
    sy = float(page_info.height_px) / max(float(page.rect.height), 1.0)
    boxes: list[tuple[float, float, float, float, float, float, float, float]] = []
    for w_item in page.get_text("words"):
        txt = str(w_item[4]).strip()
        if not txt:
            continue
        wr = pymupdf.Rect(w_item[:4]) * rot_mat
        x0 = (float(wr.x0) - ox) * sx
        y0 = (float(wr.y0) - oy) * sy
        x1 = (float(wr.x1) - ox) * sx
        y1 = (float(wr.y1) - oy) * sy
        x0, x1 = min(x0, x1), max(x0, x1)
        y0, y1 = min(y0, y1), max(y0, y1)
        if x1 > x0 and y1 > y0:
            p = pad_px if len(txt) >= 2 else min(pad_px, 1.0)
            boxes.append((x0, y0, x1, y1, x0 - p, y0 - p, x1 + p, y1 + p))
    return boxes


def _overlaps_text_boxes(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    text_boxes: list[tuple[float, float, float, float, float, float, float, float]],
    max_overlap_ratio: float = 0.25,
) -> bool:
    """Return True if candidate center lies inside a text box or padded overlap exceeds max_overlap_ratio."""
    if not text_boxes:
        return False
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    cand_area = max((x1 - x0) * (y1 - y0), 1e-6)
    for rx0, ry0, rx1, ry1, tx0, ty0, tx1, ty1 in text_boxes:
        if rx0 <= cx <= rx1 and ry0 <= cy <= ry1:
            return True
        ix0 = max(x0, tx0)
        iy0 = max(y0, ty0)
        ix1 = min(x1, tx1)
        iy1 = min(y1, ty1)
        if ix1 > ix0 and iy1 > iy0:
            inter = (ix1 - ix0) * (iy1 - iy0)
            if inter / cand_area > max_overlap_ratio:
                return True
    return False


def _verify_uniform_gray_interior(
    full_img: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    inset_px: int = 1,
    min_mid_gray_ratio: float = 0.70,
    max_black_ratio: float = 0.20,
    max_std_dev: float = 35.0,
) -> bool:
    """Strict uniform mid-gray interior check: kills text anti-aliasing and high-contrast furniture."""
    h_full, w_full = full_img.shape[:2]
    ix0 = max(0, int(round(x0)) + inset_px)
    iy0 = max(0, int(round(y0)) + inset_px)
    ix1 = min(w_full, int(round(x1)) - inset_px)
    iy1 = min(h_full, int(round(y1)) - inset_px)
    if ix1 - ix0 < 2 or iy1 - iy0 < 2:
        return False
    interior = full_img[iy0:iy1, ix0:ix1]
    if interior.size < 4:
        return False
    mid_gray_ratio = float(np.mean((interior >= 60) & (interior <= 215)))
    black_ratio = float(np.mean(interior < 50))
    std_dev = float(np.std(interior))
    return (
        mid_gray_ratio >= min_mid_gray_ratio
        and black_ratio <= max_black_ratio
        and std_dev <= max_std_dev
    )


def _verify_vector_hatched_interior(
    full_img: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    opts: ExtractionOptions,
) -> bool:
    """Verify a closed 4-corner vector rectangle truly contains repeating hatch strokes (not hollow/pitch-black)."""
    h_full, w_full = full_img.shape[:2]
    bw = max(x1 - x0, 1.0)
    bh = max(y1 - y0, 1.0)
    inset = max(1, int(min(bw, bh) * 0.12))
    ix0 = max(0, int(round(x0)) + inset)
    iy0 = max(0, int(round(y0)) + inset)
    ix1 = min(w_full, int(round(x1)) - inset)
    iy1 = min(h_full, int(round(y1)) - inset)
    if ix1 - ix0 < 2 or iy1 - iy0 < 2:
        return False
    interior = full_img[iy0:iy1, ix0:ix1]
    if interior.size < 4:
        return False

    non_white_ratio = float(np.mean(interior < 235))
    solid_black_ratio = float(np.mean(interior < 35))
    if non_white_ratio < opts.column_min_fill_ratio or solid_black_ratio > 0.85:
        return False

    gx = cv2.Sobel(interior, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(interior, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(gx, gy)
    canny = cv2.Canny(interior, 40, 120)
    edge_density = max(float(np.mean(canny > 0)), float(np.mean(mag > 55.0)))

    ih, iw = interior.shape[:2]
    active_quads = 4
    if ih >= 4 and iw >= 4:
        mh, mw = ih // 2, iw // 2
        quads = (
            interior[:mh, :mw],
            interior[:mh, mw:],
            interior[mh:, :mw],
            interior[mh:, mw:],
        )
        active_quads = sum(1 for q in quads if float(np.mean(q < 235)) >= 0.15)
    return edge_density >= 0.16 and active_quads >= 3


def _merge_touching_boxes(
    boxes: list[tuple[float, float, float, float]],
    tol_px: float = 2.0,
) -> list[tuple[float, float, float, float]]:
    """
    Merge touching or overlapping bounding boxes within tol_px (e.g., AutoCAD SOLID
    column hatches exported as two adjacent right triangles sharing a diagonal).
    """
    if not boxes:
        return []
    n = len(boxes)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        ax0, ay0, ax1, ay1 = boxes[i]
        for j in range(i + 1, n):
            bx0, by0, bx1, by1 = boxes[j]
            if (
                ax0 - tol_px <= bx1
                and bx0 - tol_px <= ax1
                and ay0 - tol_px <= by1
                and by0 - tol_px <= ay1
            ):
                union(i, j)

    groups: dict[int, list[tuple[float, float, float, float]]] = {}
    for i, box in enumerate(boxes):
        groups.setdefault(find(i), []).append(box)

    merged: list[tuple[float, float, float, float]] = []
    for grp in groups.values():
        merged.append(
            (
                min(b[0] for b in grp),
                min(b[1] for b in grp),
                max(b[2] for b in grp),
                max(b[3] for b in grp),
            )
        )
    return merged


def _numpy_erode_3x3(mask: np.ndarray) -> np.ndarray:
    """Pure-NumPy 3x3 binary erosion (zero cv2/scipy dependency)."""
    if mask.shape[0] < 3 or mask.shape[1] < 3:
        return np.zeros_like(mask, dtype=bool)
    out = np.zeros_like(mask, dtype=bool)
    out[1:-1, 1:-1] = (
        mask[:-2, :-2]
        & mask[:-2, 1:-1]
        & mask[:-2, 2:]
        & mask[1:-1, :-2]
        & mask[1:-1, 1:-1]
        & mask[1:-1, 2:]
        & mask[2:, :-2]
        & mask[2:, 1:-1]
        & mask[2:, 2:]
    )
    return out


def _numpy_dilate_3x3(mask: np.ndarray) -> np.ndarray:
    """Pure-NumPy 3x3 binary dilation (zero cv2/scipy dependency)."""
    if mask.shape[0] < 3 or mask.shape[1] < 3:
        return mask.copy()
    out = np.zeros_like(mask, dtype=bool)
    out[1:-1, 1:-1] = (
        mask[:-2, :-2]
        | mask[:-2, 1:-1]
        | mask[:-2, 2:]
        | mask[1:-1, :-2]
        | mask[1:-1, 1:-1]
        | mask[1:-1, 2:]
        | mask[2:, :-2]
        | mask[2:, 1:-1]
        | mask[2:, 2:]
    )
    return out


def _detect_dark_columns_raster_200dpi_numpy(
    pdf_path: Path,
    page_info: PageInfo,
    bounds: tuple[float, float, float, float],
    effective_ppm: float | None,
    text_boxes: list[tuple[float, float, float, float, float, float, float, float]],
    opts: ExtractionOptions,
    title_block_y: float,
    margin_ratio: float,
) -> list[dict]:
    """
    200 DPI PyMuPDF + pure-NumPy raster fallback for solid black or densely hatched
    rectangular columns when vector detection finds < 2 columns in a floor plan region.
    Uses ONLY pymupdf + numpy (zero cv2/scipy).
    """
    fallback_dpi = 200.0
    scale_to_200 = fallback_dpi / max(float(page_info.dpi), 1.0)
    scale_from_200 = 1.0 / scale_to_200

    doc = pymupdf.open(pdf_path)
    try:
        page = doc[page_info.page_number - 1]
        safe_dpi = clamp_render_dpi(page.rect, int(fallback_dpi))
        pix = page.get_pixmap(dpi=safe_dpi, colorspace=pymupdf.csGRAY)
        img200 = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    finally:
        doc.close()

    h200, w200 = img200.shape[:2]
    bx0, by0, bx1, by1 = bounds
    rx0 = max(0, int(round(bx0 * scale_to_200)))
    ry0 = max(0, int(round(by0 * scale_to_200)))
    rx1 = min(w200, int(round(bx1 * scale_to_200)))
    ry1 = min(h200, int(round(by1 * scale_to_200)))
    if rx1 - rx0 < 6 or ry1 - ry0 < 6:
        return []

    crop = img200[ry0:ry1, rx0:rx1]
    # Dark pixels (solid black or dense dark hatch) -> fast OpenCV 3x3 opening + connectedComponentsWithStats
    dark_u8 = (crop < 100).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    opened = cv2.morphologyEx(dark_u8, cv2.MORPH_OPEN, kernel)

    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(opened, connectivity=4)
    if num_labels <= 1:
        return []

    # Size thresholds at 200 DPI
    if effective_ppm is not None and effective_ppm > 0:
        ppm200 = effective_ppm * scale_to_200
        min_px200 = max(6.0, min(opts.min_column_size_m, 0.18) * ppm200)
        max_px200 = max(min_px200 + 6.0, max(opts.max_column_size_m, 1.50) * ppm200)
    else:
        pt_to_200 = fallback_dpi / 72.0
        min_px200 = 4.0 * pt_to_200
        max_px200 = 45.0 * pt_to_200

    max_aspect = max(3.0, float(opts.column_max_aspect_ratio))
    results: list[dict] = []

    for lbl in range(1, num_labels):
        min_x = int(stats[lbl, cv2.CC_STAT_LEFT])
        min_y = int(stats[lbl, cv2.CC_STAT_TOP])
        bw200 = float(stats[lbl, cv2.CC_STAT_WIDTH])
        bh200 = float(stats[lbl, cv2.CC_STAT_HEIGHT])
        max_x = min_x + int(bw200) - 1
        max_y = min_y + int(bh200) - 1
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if not (min_px200 <= bw200 <= max_px200 and min_px200 <= bh200 <= max_px200):
            continue
        aspect = max(bw200, bh200) / max(min(bw200, bh200), 1e-6)
        if aspect > max_aspect:
            continue
        fill_ratio = float(area) / max(bw200 * bh200, 1.0)
        if fill_ratio < 0.50:
            continue

        x0 = (rx0 + min_x) * scale_from_200
        y0 = (ry0 + min_y) * scale_from_200
        x1 = (rx0 + max_x + 1) * scale_from_200
        y1 = (ry0 + max_y + 1) * scale_from_200
        cx = (x0 + x1) * 0.5
        cy = (y0 + y1) * 0.5
        if not (bx0 <= cx <= bx1 and by0 <= cy <= by1):
            continue
        if cy >= title_block_y:
            continue
        if margin_ratio > 0.0 and _in_outer_border_margin("x", cx, y0, y1, bounds, margin_ratio):
            continue
        if _overlaps_text_boxes(x0, y0, x1, y1, text_boxes):
            continue

        results.append(
            {
                "cx": cx,
                "cy": cy,
                "w": x1 - x0,
                "h": y1 - y0,
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "source": "raster_200dpi",
                "fill_kind": "solid_black_raster",
                "base_conf": 0.79,
            }
        )
    return results


def _load_grayscale_image(
    pdf_path: Path | None,
    png_path: Path | None,
    page_info: PageInfo,
) -> np.ndarray | None:
    if png_path is not None and png_path.exists():
        img = cv2.imread(str(png_path), cv2.IMREAD_GRAYSCALE)
        if img is not None:
            return img
    if pdf_path is not None and pdf_path.exists():
        doc = pymupdf.open(pdf_path)
        try:
            page = doc[page_info.page_number - 1]
            safe_dpi = clamp_render_dpi(page.rect, int(page_info.dpi or 150))
            pix = page.get_pixmap(dpi=safe_dpi, colorspace=pymupdf.csGRAY)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()
            return arr
        finally:
            doc.close()
    return None


def detect_shaded_hatched_columns(
    pdf_path: Path | None,
    png_path: Path | None,
    page_info: PageInfo,
    calibration: ScaleCalibration | None = None,
    options: ExtractionOptions | None = None,
    region: PlanRegion | None = None,
    grids: list[GridCandidate] | None = None,
    pixels_per_meter: float | None = None,
    origin_px: PointPx | None = None,
    use_vector: bool = True,
    exclude_regions: list[PlanRegion] | None = None,
) -> list[ColumnCandidate]:
    """
    Hybrid vector + strict mid-gray raster detector for shaded or hatched square/rectangular columns.
    - Masks out all embedded PDF text word bounding boxes (never flags dimension numbers or room labels).
    - Never uses morphological closing on dark pixels (which fuses text into fake boxes).
    - Vector path detects solid non-white/non-black rectangular fills and closed 4-corner vector
      rectangles containing interior parallel/cross hatch strokes.
    - Raster path isolates strictly mid-gray pixels (60..215) with light 3x3 opening and uniform-gray
      interior verification (mid_gray >= 0.70, black <= 0.20, std_dev <= 35.0).
    """
    opts = options if options is not None else ExtractionOptions()
    full_img = _load_grayscale_image(pdf_path, png_path, page_info)
    if full_img is None:
        return []

    exclude_boxes = _exclude_region_boxes(exclude_regions)
    if exclude_boxes:
        full_img = _mask_image_exclude_boxes(full_img, 0.0, 0.0, exclude_boxes)

    full_h, full_w = full_img.shape[:2]
    bounds = _region_bounds(page_info, region)
    bx0, by0, bx1, by1 = bounds
    region_id = region.region_id if region is not None else None
    margin_ratio = opts.border_margin_ratio if region is None else 0.0
    title_block_y = float(page_info.height_px) * 0.88
    min_rect_ratio = max(float(opts.column_min_rectangularity), 0.78)

    # Resolve effective scale (pixels per meter)
    effective_ppm: float | None = None
    if calibration is not None and calibration.confirmed:
        effective_ppm = calibration.pixels_per_m
    elif pixels_per_meter is not None and pixels_per_meter > 0:
        effective_ppm = pixels_per_meter
    elif calibration is not None:
        effective_ppm = calibration.pixels_per_m

    if effective_ppm is not None and effective_ppm > 0:
        min_px = max(4.0, opts.min_column_size_m * effective_ppm)
        max_px = max(min_px + 4.0, opts.max_column_size_m * effective_ppm)
    else:
        dpi_scale = float(page_info.dpi) / 150.0
        min_px = 8.0 * dpi_scale
        max_px = 36.0 * dpi_scale

    effective_origin: PointPx | None = origin_px
    if effective_origin is None:
        if region is not None and region.origin_px is not None:
            effective_origin = region.origin_px
        elif calibration is not None:
            effective_origin = calibration.origin_px

    text_boxes: list[tuple[float, float, float, float]] = []
    verified: list[dict] = []

    # --- 1. Embedded Text Masking + Primary Vector Path (PyMuPDF) ---
    if pdf_path is not None and pdf_path.exists():
        doc = pymupdf.open(pdf_path)
        try:
            page = doc[page_info.page_number - 1]
            text_boxes = _extract_text_word_boxes_px(page, page_info, pad_px=3.0)

            if use_vector:
                rot_mat = page.rotation_matrix
                ox = float(page.rect.x0)
                oy = float(page.rect.y0)
                sx = float(page_info.width_px) / max(float(page.rect.width), 1.0)
                sy = float(page_info.height_px) / max(float(page.rect.height), 1.0)

                closed_stroke_rects: list[tuple[float, float, float, float]] = []
                short_segments: list[tuple[float, float, float, float, float]] = []
                dark_fill_subshapes: list[tuple[float, float, float, float]] = []
                pt_to_px = (sx + sy) * 0.5
                dark_min_px = (
                    max(4.0, min(opts.min_column_size_m, 0.18) * effective_ppm)
                    if (effective_ppm is not None and effective_ppm > 0)
                    else 4.0 * pt_to_px
                )
                dark_max_px = (
                    max(dark_min_px + 4.0, max(opts.max_column_size_m, 1.50) * effective_ppm)
                    if (effective_ppm is not None and effective_ppm > 0)
                    else 45.0 * pt_to_px
                )
                dark_max_aspect = max(3.0, float(opts.column_max_aspect_ratio))

                for drawing in page.get_drawings():
                    fill = drawing.get("fill")
                    items = drawing.get("items", [])
                    has_curve = any(it[0] == "c" for it in items)
                    has_explicit_rect = any(it[0] in ("re", "qu") for it in items)
                    rects, line_segs = _extract_rect_from_drawing(drawing, rot_mat, ox, oy, sx, sy)

                    # 1a-dark. Collect dark fill-only & polygonal/triangulated vector sub-shapes (RGB luminance < 0.25)
                    if fill is not None and not (has_curve and not has_explicit_rect):
                        avg_rgb_dark = _fill_brightness(fill)
                        if avg_rgb_dark < 0.25:
                            cand_boxes: list[tuple[float, float, float, float]] = list(rects)
                            if not cand_boxes and len(line_segs) >= 2:
                                xs_l = [v for seg in line_segs for v in (seg[0], seg[2])]
                                ys_l = [v for seg in line_segs for v in (seg[1], seg[3])]
                                lx0, lx1 = min(xs_l), max(xs_l)
                                ly0, ly1 = min(ys_l), max(ys_l)
                                if lx1 - lx0 >= 1.5 and ly1 - ly0 >= 1.5:
                                    cand_boxes.append((lx0, ly0, lx1, ly1))
                            elif not cand_boxes and drawing.get("rect") is not None:
                                dr = drawing["rect"] * rot_mat
                                dx0 = (float(dr.x0) - ox) * sx
                                dy0 = (float(dr.y0) - oy) * sy
                                dx1 = (float(dr.x1) - ox) * sx
                                dy1 = (float(dr.y1) - oy) * sy
                                dx0, dx1 = min(dx0, dx1), max(dx0, dx1)
                                dy0, dy1 = min(dy0, dy1), max(dy0, dy1)
                                if dx1 - dx0 >= 1.5 and dy1 - dy0 >= 1.5:
                                    cand_boxes.append((dx0, dy0, dx1, dy1))

                            for cx0, cy0, cx1, cy1 in cand_boxes:
                                cw_b = cx1 - cx0
                                ch_b = cy1 - cy0
                                if cw_b <= dark_max_px * 1.15 and ch_b <= dark_max_px * 1.15:
                                    mcx, mcy = (cx0 + cx1) * 0.5, (cy0 + cy1) * 0.5
                                    if bx0 <= mcx <= bx1 and by0 <= mcy <= by1 and mcy < title_block_y:
                                        dark_fill_subshapes.append((cx0, cy0, cx1, cy1))

                    # 1a. Solid filled rectangles (non-white, and non-pure-black unless any_filled)
                    if fill is not None and not (has_curve and not has_explicit_rect):
                        avg_rgb = _fill_brightness(fill)
                        is_non_white = avg_rgb < 0.92
                        is_non_black = avg_rgb >= 0.15
                        fill_allowed = (
                            is_non_white
                            if opts.column_fill_mode == "any_filled"
                            else (is_non_white and is_non_black)
                        )
                        if fill_allowed:
                            for x0, y0, x1, y1 in rects:
                                w = x1 - x0
                                h = y1 - y0
                                if not (min_px <= w <= max_px and min_px <= h <= max_px):
                                    continue
                                aspect = max(w, h) / max(min(w, h), 1e-6)
                                if aspect > opts.column_max_aspect_ratio:
                                    continue
                                cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                                if not (bx0 <= cx <= bx1 and by0 <= cy <= by1):
                                    continue
                                if cy >= title_block_y:
                                    continue
                                if margin_ratio > 0.0 and _in_outer_border_margin("x", cx, y0, y1, bounds, margin_ratio):
                                    continue
                                if _overlaps_text_boxes(x0, y0, x1, y1, text_boxes):
                                    continue

                                if opts.column_fill_mode == "any_filled":
                                    inset = max(1, int(min(w, h) * 0.12))
                                    ix0 = max(0, int(round(x0)) + inset)
                                    iy0 = max(0, int(round(y0)) + inset)
                                    ix1 = min(full_w, int(round(x1)) - inset)
                                    iy1 = min(full_h, int(round(y1)) - inset)
                                    if ix1 <= ix0 or iy1 <= iy0:
                                        continue
                                    if float(np.mean(full_img[iy0:iy1, ix0:ix1] < 235)) < opts.column_min_fill_ratio:
                                        continue
                                    fill_kind = "filled"
                                else:
                                    if not _verify_uniform_gray_interior(full_img, x0, y0, x1, y1):
                                        continue
                                    fill_kind = "gray_shaded"

                                verified.append(
                                    {
                                        "cx": cx,
                                        "cy": cy,
                                        "w": w,
                                        "h": h,
                                        "x0": x0,
                                        "y0": y0,
                                        "x1": x1,
                                        "y1": y1,
                                        "source": "vector",
                                        "fill_kind": fill_kind,
                                        "base_conf": 0.83,
                                    }
                                )

                    # 1b. Collect closed 4-corner vector rectangles & short segments for true vector hatches
                    if opts.column_fill_mode == "shaded_or_hatched":
                        if fill is None and not (has_curve and not has_explicit_rect):
                            for x0, y0, x1, y1 in rects:
                                w = x1 - x0
                                h = y1 - y0
                                if not (min_px <= w <= max_px and min_px <= h <= max_px):
                                    continue
                                aspect = max(w, h) / max(min(w, h), 1e-6)
                                if aspect > opts.column_max_aspect_ratio:
                                    continue
                                cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                                if not (bx0 <= cx <= bx1 and by0 <= cy <= by1) or cy >= title_block_y:
                                    continue
                                if margin_ratio > 0.0 and _in_outer_border_margin("x", cx, y0, y1, bounds, margin_ratio):
                                    continue
                                if _overlaps_text_boxes(x0, y0, x1, y1, text_boxes):
                                    continue
                                closed_stroke_rects.append((x0, y0, x1, y1))

                        for lx1, ly1, lx2, ly2 in line_segs:
                            seg_len = hypot(lx2 - lx1, ly2 - ly1)
                            if 2.0 <= seg_len <= max_px * 1.55:
                                mx = (lx1 + lx2) * 0.5
                                my = (ly1 + ly2) * 0.5
                                if bx0 <= mx <= bx1 and by0 <= my <= by1 and my < title_block_y:
                                    short_segments.append((lx1, ly1, lx2, ly2, seg_len))

                # Evaluate closed 4-corner vector rectangles that enclose >= 4 interior hatch strokes
                if opts.column_fill_mode == "shaded_or_hatched" and closed_stroke_rects and short_segments:
                    for x0, y0, x1, y1 in closed_stroke_rects:
                        w = x1 - x0
                        h = y1 - y0
                        max_hatch_len = hypot(w, h) * 1.08
                        tol = 1.5
                        interior_strokes = 0
                        for lx1, ly1, lx2, ly2, seg_len in short_segments:
                            if seg_len > max_hatch_len:
                                continue
                            if (
                                x0 - tol <= lx1 <= x1 + tol
                                and y0 - tol <= ly1 <= y1 + tol
                                and x0 - tol <= lx2 <= x1 + tol
                                and y0 - tol <= ly2 <= y1 + tol
                            ):
                                # Exclude segments lying right on the rectangle's 4 outer border edges
                                on_v_edge = (abs(lx1 - x0) <= 1.2 and abs(lx2 - x0) <= 1.2) or (
                                    abs(lx1 - x1) <= 1.2 and abs(lx2 - x1) <= 1.2
                                )
                                on_h_edge = (abs(ly1 - y0) <= 1.2 and abs(ly2 - y0) <= 1.2) or (
                                    abs(ly1 - y1) <= 1.2 and abs(ly2 - y1) <= 1.2
                                )
                                if not (on_v_edge or on_h_edge):
                                    interior_strokes += 1
                                    if interior_strokes >= 4:
                                        break
                        if interior_strokes >= 4 and _verify_vector_hatched_interior(full_img, x0, y0, x1, y1, opts):
                            verified.append(
                                {
                                    "cx": (x0 + x1) * 0.5,
                                    "cy": (y0 + y1) * 0.5,
                                    "w": w,
                                    "h": h,
                                    "x0": x0,
                                    "y0": y0,
                                    "x1": x1,
                                    "y1": y1,
                                    "source": "vector",
                                    "fill_kind": "hatched",
                                    "base_conf": 0.82,
                                }
                            )

                # 1c. Merge touching dark fill sub-shapes (e.g., split AutoCAD SOLID triangles within 2 pt)
                if dark_fill_subshapes and opts.column_fill_mode in ("any_filled", "shaded_or_hatched"):
                    # In shaded_or_hatched mode when >= 2 shaded/hatched columns already exist,
                    # gate dark fills to grid-intersection proximity so off-grid pitch-black icons
                    # (e.g., stoves/fixtures) stay rejected while on-grid solid-black RC columns pass.
                    require_grid_for_dark = (
                        opts.column_fill_mode == "shaded_or_hatched" and len(verified) >= 2
                    )
                    dark_grid_tol = (
                        max(0.25 * effective_ppm, 12.0)
                        if effective_ppm
                        else 18.0
                    )
                    _grids = grids or []
                    xg_coords = [g.coord_px for g in _grids if g.axis == "x"]
                    yg_coords = [g.coord_px for g in _grids if g.axis == "y"]
                    merged_dark = _merge_touching_boxes(dark_fill_subshapes, tol_px=2.0 * pt_to_px)
                    for x0, y0, x1, y1 in merged_dark:
                        w = x1 - x0
                        h = y1 - y0
                        if not (dark_min_px <= w <= dark_max_px and dark_min_px <= h <= dark_max_px):
                            continue
                        aspect = max(w, h) / max(min(w, h), 1e-6)
                        if aspect > dark_max_aspect:
                            continue
                        cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                        if not (bx0 <= cx <= bx1 and by0 <= cy <= by1) or cy >= title_block_y:
                            continue
                        if require_grid_for_dark:
                            near_x = any(abs(cx - gx) <= dark_grid_tol for gx in xg_coords)
                            near_y = any(abs(cy - gy) <= dark_grid_tol for gy in yg_coords)
                            if not (near_x and near_y):
                                continue
                        if margin_ratio > 0.0 and _in_outer_border_margin("x", cx, y0, y1, bounds, margin_ratio):
                            continue
                        if _overlaps_text_boxes(x0, y0, x1, y1, text_boxes):
                            continue
                        inset = max(1, int(min(w, h) * 0.12))
                        ix0 = max(0, int(round(x0)) + inset)
                        iy0 = max(0, int(round(y0)) + inset)
                        ix1 = min(full_w, int(round(x1)) - inset)
                        iy1 = min(full_h, int(round(y1)) - inset)
                        if ix1 > ix0 and iy1 > iy0:
                            interior = full_img[iy0:iy1, ix0:ix1]
                            if float(np.mean(interior < 235)) < max(0.45, opts.column_min_fill_ratio):
                                continue
                        verified.append(
                            {
                                "cx": cx,
                                "cy": cy,
                                "w": w,
                                "h": h,
                                "x0": x0,
                                "y0": y0,
                                "x1": x1,
                                "y1": y1,
                                "source": "vector",
                                "fill_kind": "solid_black",
                                "base_conf": 0.84,
                            }
                        )
        finally:
            doc.close()

    # --- 2. Strict Mid-Gray Raster Path (no black pixels, no heavy closing that fuses text) ---
    rx0 = max(0, int(round(bx0)))
    ry0 = max(0, int(round(by0)))
    rx1 = min(full_w, int(round(bx1)))
    ry1 = min(full_h, int(round(by1)))
    crop = full_img[ry0:ry1, rx0:rx1]
    offset_x, offset_y = float(rx0), float(ry0)

    if crop.size > 0:
        if opts.column_fill_mode == "any_filled":
            mask_raw = (crop <= 215).astype(np.uint8) * 255
            k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
            mask = cv2.morphologyEx(mask_raw, cv2.MORPH_OPEN, k_open)
        else:
            # Strictly mid-gray pixels ONLY (60..215): physically excludes all black text, walls,
            # outlines, and grid lines without any morphological closing!
            mask_raw = ((crop >= 60) & (crop <= 215)).astype(np.uint8) * 255
            k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
            mask = cv2.morphologyEx(mask_raw, cv2.MORPH_OPEN, k_open)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            if area < min_px * min_px * 0.65:
                continue

            bx, by, bw_box, bh_box = cv2.boundingRect(cnt)
            bw_f, bh_f = float(bw_box), float(bh_box)

            (cx_l, cy_l), (rw, rh), _ = cv2.minAreaRect(cnt)
            rw, rh = float(rw), float(rh)
            if rw <= 0.0 or rh <= 0.0:
                continue
            # Use oriented minAreaRect dimensions so 45-deg rotated columns are not clipped by AABB
            if not (min_px <= rw <= max_px and min_px <= rh <= max_px):
                continue
            if bw_f > max_px * 1.45 or bh_f > max_px * 1.45:
                continue

            aspect = max(rw, rh) / max(min(rw, rh), 1e-6)
            if aspect > opts.column_max_aspect_ratio:
                continue

            rectangularity = area / max(bw_f * bh_f, 1.0)
            min_area_rect_ratio = area / max(rw * rh, 1.0)

            hull = cv2.convexHull(cnt)
            hull_area = float(cv2.contourArea(hull))
            solidity = area / max(hull_area, 1.0)
            if solidity < 0.88:
                continue

            peri = float(cv2.arcLength(cnt, True))
            if peri <= 0.0:
                continue
            approx = cv2.approxPolyDP(cnt, 0.03 * peri, True)
            circularity = (4.0 * np.pi * area) / max(peri * peri, 1e-6)
            is_circular_col = (
                opts.detect_circular_columns
                and circularity >= 0.84
                and solidity >= 0.90
                and 0.82 <= (rw / max(rh, 1e-6)) <= 1.22
                and min_area_rect_ratio >= 0.72
            )
            if not is_circular_col:
                if max(rectangularity, min_area_rect_ratio) < min_rect_ratio:
                    continue
                # Reject circles/hexagons/grid bubbles while tolerating tiny 1-2px corner notches on squares
                if len(approx) > 6 or (circularity > 0.855 and len(approx) > 4):
                    continue

            x0 = offset_x + float(bx)
            y0 = offset_y + float(by)
            x1 = x0 + bw_f
            y1 = y0 + bh_f
            cx = offset_x + float(cx_l)
            cy = offset_y + float(cy_l)
            if not (bx0 <= cx <= bx1 and by0 <= cy <= by1):
                continue
            if cy >= title_block_y:
                continue
            if margin_ratio > 0.0 and _in_outer_border_margin("x", cx, y0, y1, bounds, margin_ratio):
                continue
            if _overlaps_text_boxes(x0, y0, x1, y1, text_boxes):
                continue

            if opts.column_fill_mode == "any_filled":
                inset = 1
                ix0 = max(0, int(round(x0)) + inset)
                iy0 = max(0, int(round(y0)) + inset)
                ix1 = min(full_w, int(round(x1)) - inset)
                iy1 = min(full_h, int(round(y1)) - inset)
                if ix1 <= ix0 or iy1 <= iy0:
                    continue
                if float(np.mean(full_img[iy0:iy1, ix0:ix1] < 235)) < opts.column_min_fill_ratio:
                    continue
                fill_kind = "filled"
            else:
                is_oriented_non_aabb = is_circular_col or (
                    rectangularity < 0.75 and min_area_rect_ratio >= min_rect_ratio
                )
                if is_oriented_non_aabb:
                    # Check uniform mid-gray strictly inside the contour mask so white AABB corners
                    # around 45-deg rotated or circular columns do not falsely fail verification
                    cnt_mask = np.zeros((bh_box, bw_box), dtype=np.uint8)
                    cv2.drawContours(cnt_mask, [cnt - np.array([[[bx, by]]])], -1, 255, -1)
                    roi_gray = crop[by : by + bh_box, bx : bx + bw_box]
                    inside_vals = roi_gray[cnt_mask > 0]
                    if inside_vals.size == 0:
                        continue
                    mid_ratio = float(np.mean((inside_vals >= 60) & (inside_vals <= 215)))
                    blk_ratio = float(np.mean(inside_vals < 50))
                    std_val = float(np.std(inside_vals))
                    if mid_ratio < 0.70 or blk_ratio > 0.20 or std_val > 35.0:
                        continue
                elif not _verify_uniform_gray_interior(
                    full_img,
                    x0,
                    y0,
                    x1,
                    y1,
                    inset_px=1,
                    min_mid_gray_ratio=0.70,
                    max_black_ratio=0.20,
                    max_std_dev=35.0,
                ):
                    continue
                fill_kind = "gray_shaded"

            eff_w = round(0.5 * (rw + rh), 2) if is_circular_col else (rw if (rectangularity < 0.75 and min_area_rect_ratio >= min_rect_ratio) else bw_f)
            eff_h = eff_w if is_circular_col else (rh if (rectangularity < 0.75 and min_area_rect_ratio >= min_rect_ratio) else bh_f)
            verified.append(
                {
                    "cx": cx,
                    "cy": cy,
                    "w": eff_w,
                    "h": eff_h,
                    "x0": x0,
                    "y0": y0,
                    "x1": x1,
                    "y1": y1,
                    "source": "raster",
                    "fill_kind": fill_kind,
                    "base_conf": 0.78,
                }
            )

    # --- 2a-dark. Scanned/Raster Solid-Black Column Fallback ---
    if (
        len(verified) < 2
        and opts.column_fill_mode in ("shaded_or_hatched", "any_filled")
        and (not use_vector or pdf_path is None or not pdf_path.exists())
        and crop.size > 0
    ):
        dark_mask_raw = (crop <= 95).astype(np.uint8) * 255
        k_dark = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        dark_mask = cv2.morphologyEx(dark_mask_raw, cv2.MORPH_OPEN, k_dark)
        d_contours, _ = cv2.findContours(dark_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in d_contours:
            area = float(cv2.contourArea(cnt))
            if area < min_px * min_px * 0.65:
                continue
            bx, by, bw_box, bh_box = cv2.boundingRect(cnt)
            bw_f, bh_f = float(bw_box), float(bh_box)
            if not (min_px <= bw_f <= max_px and min_px <= bh_f <= max_px):
                continue
            aspect = max(bw_f, bh_f) / max(min(bw_f, bh_f), 1e-6)
            if aspect > opts.column_max_aspect_ratio:
                continue
            rectangularity = area / max(bw_f * bh_f, 1e-6)
            if rectangularity < 0.78:
                continue
            hull = cv2.convexHull(cnt)
            hull_area = float(cv2.contourArea(hull))
            if hull_area <= 0 or (area / hull_area) < 0.88:
                continue
            x0, y0 = offset_x + float(bx), offset_y + float(by)
            x1, y1 = x0 + bw_f, y0 + bh_f
            cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            if cy >= title_block_y:
                continue
            if margin_ratio > 0.0 and _in_outer_border_margin("x", cx, y0, y1, bounds, margin_ratio):
                continue
            if _overlaps_text_boxes(x0, y0, x1, y1, text_boxes):
                continue
            verified.append(
                {
                    "cx": cx,
                    "cy": cy,
                    "w": bw_f,
                    "h": bh_f,
                    "x0": x0,
                    "y0": y0,
                    "x1": x1,
                    "y1": y1,
                    "source": "raster",
                    "fill_kind": "solid_black",
                    "base_conf": 0.80,
                }
            )

    # --- 2b. 200 DPI PyMuPDF + NumPy Raster Fallback (zero cv2/scipy) when < 2 columns found ---
    if (
        len(verified) < 2
        and opts.column_fill_mode != "gray_shaded_only"
        and pdf_path is not None
        and pdf_path.exists()
    ):
        verified.extend(
            _detect_dark_columns_raster_200dpi_numpy(
                pdf_path=pdf_path,
                page_info=page_info,
                bounds=bounds,
                effective_ppm=effective_ppm,
                text_boxes=text_boxes,
                opts=opts,
                title_block_y=title_block_y,
                margin_ratio=margin_ratio,
            )
        )

    if not verified:
        return []

    # --- 3. Deduplicate overlapping vector + raster candidates ---
    verified.sort(
        key=lambda c: (
            0 if c["source"] == "vector" else 1,
            -c["base_conf"],
            -(c["w"] * c["h"]),
        )
    )
    merged: list[dict] = []
    for cand in verified:
        is_dup = False
        for existing in merged:
            iou = _box_iou(cand, existing)
            dist = hypot(cand["cx"] - existing["cx"], cand["cy"] - existing["cy"])
            min_side = min(min(cand["w"], cand["h"]), min(existing["w"], existing["h"]))
            if iou > 0.35 or dist < max(min_side * 0.6, 6.0):
                is_dup = True
                break
        if not is_dup:
            merged.append(cand)

    merged.sort(key=lambda b: (-round(b["cy"] / 10.0), b["cx"]))

    # --- 5. Grid Alignment, Confidence Boost, Optional Snapping & Filtering ---
    active_grids = [g for g in (grids or []) if g.status != ReviewStatus.REJECTED]
    x_grids = [g for g in active_grids if g.axis == "x"]
    y_grids = [g for g in active_grids if g.axis == "y"]
    pt_to_px_snap = float(page_info.dpi) / 72.0
    min_snap_r = (
        0.15 * effective_ppm
        if (effective_ppm is not None and effective_ppm > 0)
        else 5.0 * pt_to_px_snap
    )
    probe_r = max(float(opts.column_probe_radius_px), min_snap_r)

    columns: list[ColumnCandidate] = []
    for cand in merged:
        cx = cand["cx"]
        cy = cand["cy"]
        w = cand["w"]
        h = cand["h"]
        base_conf = cand["base_conf"]

        best_pair: tuple[GridCandidate, GridCandidate] | None = None
        best_inter_dist = float("inf")
        for gx in x_grids:
            for gy in y_grids:
                d = hypot(cx - gx.coord_px, cy - gy.coord_px)
                if d <= probe_r and d < best_inter_dist:
                    best_inter_dist = d
                    best_pair = (gx, gy)

        grid_ref = ""
        conf = base_conf
        near_grid = False

        if best_pair is not None:
            gx, gy = best_pair
            near_grid = True
            grid_ref = _format_grid_ref(gx.label, gy.label)
            conf = min(0.98, round(base_conf + 0.15, 2))
            if opts.snap_columns_to_grids:
                cx = gx.coord_px
                cy = gy.coord_px
        else:
            nearest_x = min(x_grids, key=lambda g: abs(g.coord_px - cx), default=None)
            nearest_y = min(y_grids, key=lambda g: abs(g.coord_px - cy), default=None)
            x_hit = nearest_x if (nearest_x is not None and abs(nearest_x.coord_px - cx) <= probe_r) else None
            y_hit = nearest_y if (nearest_y is not None and abs(nearest_y.coord_px - cy) <= probe_r) else None
            if x_hit is not None or y_hit is not None:
                near_grid = True
                if y_hit is not None:
                    grid_ref = y_hit.label
                elif x_hit is not None:
                    grid_ref = x_hit.label
                conf = min(0.92, round(base_conf + 0.05, 2))

        if opts.require_near_grid and not near_grid:
            continue
        if exclude_boxes and _point_in_any_box(cx, cy, exclude_boxes):
            continue

        x_m: float | None = None
        y_m: float | None = None
        if effective_ppm is not None and effective_ppm > 0 and effective_origin is not None:
            x_m = round((cx - effective_origin.x_px) / effective_ppm, 4)
            y_m = round((effective_origin.y_px - cy) / effective_ppm, 4)
        elif calibration is not None:
            x_m, y_m = px_to_plan_m(cx, cy, calibration)

        w_mm, d_mm = _estimate_column_dims_mm(w, h, calibration, pixels_per_meter=effective_ppm)
        columns.append(
            ColumnCandidate(
                id=_new_id("col"),
                page_number=page_info.page_number,
                region_id=region_id,
                column_id=f"C{len(columns) + 1}",
                grid=grid_ref,
                x_px=round(cx, 2),
                y_px=round(cy, 2),
                width_px=round(w, 2),
                height_px=round(h, 2),
                x_m=x_m,
                y_m=y_m,
                width_mm=w_mm,
                depth_mm=d_mm,
                source="vector" if cand["source"] == "vector" else "raster",
                confidence=round(conf, 2),
                status=ReviewStatus.PENDING,
                notes=f"Detected {cand['fill_kind']} column ({round(w)}x{round(h)} px)",
            )
        )

    return columns


def _point_in_polygon_px(px: float, py: float, poly: list[PointPx]) -> bool:
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i].x_px, poly[i].y_px
        xj, yj = poly[j].x_px, poly[j].y_px
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


_BUBBLE_GRID_LABEL_RE = re.compile(r"^(?:[A-Z]{1,2}|[0-9]{1,2})'?$")


def _detect_grid_bubbles_and_project(
    pdf_path: Path,
    page_info: PageInfo,
    existing_grids: list[GridCandidate],
    calibration: ScaleCalibration | None = None,
    region: PlanRegion | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> list[GridCandidate]:
    """
    Bubble-first gridline projection:
    Detects vector circular/polygonal grid bubbles (12..68 px diameter) near the plan
    perimeter containing valid short grid labels (e.g. A, B, 1, 1', 2) and projects any
    missing X (vertical) or Y (horizontal) gridlines inward across the plan bounds.
    """
    if not pdf_path.is_file():
        return []
    bx0, by0, bx1, by1 = _region_bounds(page_info, region)
    bw = max(bx1 - bx0, 1.0)
    bh = max(by1 - by0, 1.0)
    excl_boxes = _exclude_region_boxes(exclude_regions)
    region_id = region.region_id if region is not None else None

    existing_x = [g.coord_px for g in existing_grids if g.axis == "x"]
    existing_y = [g.coord_px for g in existing_grids if g.axis == "y"]

    doc = pymupdf.open(str(pdf_path))
    try:
        if page_info.page_number < 1 or page_info.page_number > len(doc):
            return []
        page = doc[page_info.page_number - 1]
        xform = PageCoordinateTransform(page, page_info)

        words = page.get_text("words") or []
        label_words: list[tuple[str, float, float]] = []
        for w in words:
            txt = str(w[4]).strip().upper()
            if not txt or len(txt) > 4 or not _BUBBLE_GRID_LABEL_RE.match(txt):
                continue
            wx0, wy0, wx1, wy1 = xform.bbox_to_px(w[0], w[1], w[2], w[3])
            cx, cy = 0.5 * (wx0 + wx1), 0.5 * (wy0 + wy1)
            if bx0 <= cx <= bx1 and by0 <= cy <= by1 and not _point_in_any_box(cx, cy, excl_boxes):
                label_words.append((txt, cx, cy))

        if not label_words:
            # SHX stroked-vector PDF fallback: detect aligned perimeter circular/polygonal grid bubbles
            dpi_scale = max(float(page_info.dpi or 150.0) / 150.0, 0.5)
            min_b = 12.0 * dpi_scale
            max_b = 68.0 * dpi_scale
            margin_x = bw * 0.28
            margin_y = bh * 0.24
            raw_bubs: list[tuple[float, float]] = []
            for drawing in page.get_drawings():
                drect = drawing.get("rect")
                if drect is None:
                    continue
                rx0, ry0, rx1, ry1 = xform.rect_to_px(drect)
                rw, rh = rx1 - rx0, ry1 - ry0
                if not (min_b <= rw <= max_b and min_b <= rh <= max_b):
                    continue
                if not (0.80 <= (rw / max(rh, 1e-3)) <= 1.25):
                    continue
                items = drawing.get("items", [])
                if not (any(it[0] == "c" for it in items) or len(items) >= 6):
                    continue
                cx, cy = 0.5 * (rx0 + rx1), 0.5 * (ry0 + ry1)
                if not (bx0 <= cx <= bx1 and by0 <= cy <= by1) or _point_in_any_box(cx, cy, excl_boxes):
                    continue
                if not any(abs(cx - ux) <= 10.0 * dpi_scale and abs(cy - uy) <= 10.0 * dpi_scale for ux, uy in raw_bubs):
                    raw_bubs.append((cx, cy))

            if not raw_bubs:
                return []

            align_tol = 12.0 * dpi_scale
            dedup_tol = max(16.0, 14.0 * dpi_scale)
            used_x_labels = {g.label.upper() for g in existing_grids if g.axis == "x"}
            used_y_labels = {g.label.upper() for g in existing_grids if g.axis == "y"}

            row_groups: list[tuple[float, list[tuple[float, float]]]] = []
            for cx, cy in sorted(raw_bubs, key=lambda t: t[1]):
                near_tb = (cy - by0) <= margin_y or (by1 - cy) <= margin_y
                if not near_tb or cy > by0 + bh * 0.88:
                    continue
                matched = next((rg for rg in row_groups if abs(rg[0] - cy) <= align_tol), None)
                if matched is None:
                    row_groups.append((cy, [(cx, cy)]))
                else:
                    matched[1].append((cx, cy))

            col_groups: list[tuple[float, list[tuple[float, float]]]] = []
            for cx, cy in sorted(raw_bubs, key=lambda t: t[0]):
                near_lr = (cx - bx0) <= margin_x or (bx1 - cx) <= margin_x
                if not near_lr or cy > by0 + bh * 0.88:
                    continue
                matched = next((cg for cg in col_groups if abs(cg[0] - cx) <= align_tol), None)
                if matched is None:
                    col_groups.append((cx, [(cx, cy)]))
                else:
                    matched[1].append((cx, cy))

            projected_shx: list[GridCandidate] = []
            x_bubs = sorted({cx for _, pts in row_groups if len(pts) >= 3 for cx, _ in pts})
            x_idx = 0
            for cx in x_bubs:
                if any(abs(cx - ex) <= dedup_tol for ex in existing_x):
                    continue
                existing_x.append(cx)
                lbl = _index_to_letters(x_idx)
                x_idx += 1
                while lbl in used_x_labels:
                    lbl = _index_to_letters(x_idx)
                    x_idx += 1
                used_x_labels.add(lbl)
                coord_m = px_to_plan_m(cx, by0, calibration)[0] if calibration is not None else None
                projected_shx.append(
                    GridCandidate(
                        id=_new_id("grid"),
                        page_number=page_info.page_number,
                        region_id=region_id,
                        axis="x",
                        label=lbl,
                        coord_px=round(cx, 2),
                        x1_px=round(cx, 2),
                        y1_px=round(by0 + bh * 0.08, 2),
                        x2_px=round(cx, 2),
                        y2_px=round(by1 - bh * 0.12, 2),
                        coord_m=coord_m,
                        confidence=0.76,
                        source="vector",
                        status=ReviewStatus.PENDING,
                        notes="Projected from SHX vector grid bubble (verify label)",
                    )
                )

            y_bubs = sorted({cy for _, pts in col_groups if len(pts) >= 3 for _, cy in pts}, reverse=True)
            y_idx = 0
            for cy in y_bubs:
                if any(abs(cy - ey) <= dedup_tol for ey in existing_y):
                    continue
                existing_y.append(cy)
                y_idx += 1
                lbl = str(y_idx)
                while lbl in used_y_labels:
                    y_idx += 1
                    lbl = str(y_idx)
                used_y_labels.add(lbl)
                coord_m = px_to_plan_m(bx0, cy, calibration)[1] if calibration is not None else None
                projected_shx.append(
                    GridCandidate(
                        id=_new_id("grid"),
                        page_number=page_info.page_number,
                        region_id=region_id,
                        axis="y",
                        label=lbl,
                        coord_px=round(cy, 2),
                        x1_px=round(bx0 + bw * 0.08, 2),
                        y1_px=round(cy, 2),
                        x2_px=round(bx1 - bw * 0.08, 2),
                        y2_px=round(cy, 2),
                        coord_m=coord_m,
                        confidence=0.76,
                        source="vector",
                        status=ReviewStatus.PENDING,
                        notes="Projected from SHX vector grid bubble (verify label)",
                    )
                )
            return projected_shx

        dpi_scale = max(float(page_info.dpi or 150.0) / 150.0, 0.5)
        min_b = 11.0 * dpi_scale
        max_b = 68.0 * dpi_scale
        margin_x = bw * 0.24
        margin_y = bh * 0.24

        bubble_x: list[tuple[float, str]] = []
        bubble_y: list[tuple[float, str]] = []
        for drawing in page.get_drawings():
            drect = drawing.get("rect")
            if drect is None:
                continue
            rx0, ry0, rx1, ry1 = xform.rect_to_px(drect)
            rw, rh = rx1 - rx0, ry1 - ry0
            if not (min_b <= rw <= max_b and min_b <= rh <= max_b):
                continue
            if not (0.68 <= (rw / max(rh, 1e-3)) <= 1.48):
                continue
            cx, cy = 0.5 * (rx0 + rx1), 0.5 * (ry0 + ry1)
            if not (bx0 <= cx <= bx1 and by0 <= cy <= by1) or _point_in_any_box(cx, cy, excl_boxes):
                continue

            # Match a short grid label centered inside this bubble
            matched_lbl = None
            for txt, lx, ly in label_words:
                if abs(lx - cx) <= rw * 0.55 and abs(ly - cy) <= rh * 0.55:
                    matched_lbl = txt
                    break
            if not matched_lbl:
                continue

            near_top_or_bot = (cy - by0) <= margin_y or (by1 - cy) <= margin_y
            near_left_or_right = (cx - bx0) <= margin_x or (bx1 - cx) <= margin_x
            if near_top_or_bot and not near_left_or_right:
                bubble_x.append((cx, matched_lbl))
            elif near_left_or_right and not near_top_or_bot:
                bubble_y.append((cy, matched_lbl))
            elif near_top_or_bot and near_left_or_right:
                # Corner bubble: letters -> X (vertical), digits -> Y (horizontal)
                if matched_lbl[0].isalpha():
                    bubble_x.append((cx, matched_lbl))
                else:
                    bubble_y.append((cy, matched_lbl))

        projected: list[GridCandidate] = []
        dedup_tol = 14.0 * dpi_scale

        # Deduplicate bubble projections against existing grids and each other
        for cx, lbl in sorted(bubble_x, key=lambda t: t[0]):
            if any(abs(cx - ex) <= dedup_tol for ex in existing_x):
                continue
            existing_x.append(cx)
            coord_m = px_to_plan_m(cx, by0, calibration)[0] if calibration is not None else None
            projected.append(
                GridCandidate(
                    id=_new_id("grid"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    axis="x",
                    label=lbl,
                    coord_px=round(cx, 2),
                    x1_px=round(cx, 2),
                    y1_px=round(by0 + bh * 0.08, 2),
                    x2_px=round(cx, 2),
                    y2_px=round(by1 - bh * 0.08, 2),
                    coord_m=coord_m,
                    confidence=0.80,
                    source="vector",
                    status=ReviewStatus.PENDING,
                    notes=f"Projected from grid bubble '{lbl}'",
                )
            )

        for cy, lbl in sorted(bubble_y, key=lambda t: t[0]):
            if any(abs(cy - ey) <= dedup_tol for ey in existing_y):
                continue
            existing_y.append(cy)
            coord_m = px_to_plan_m(bx0, cy, calibration)[1] if calibration is not None else None
            projected.append(
                GridCandidate(
                    id=_new_id("grid"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    axis="y",
                    label=lbl,
                    coord_px=round(cy, 2),
                    x1_px=round(bx0 + bw * 0.08, 2),
                    y1_px=round(cy, 2),
                    x2_px=round(bx1 - bw * 0.08, 2),
                    y2_px=round(cy, 2),
                    coord_m=coord_m,
                    confidence=0.80,
                    source="vector",
                    status=ReviewStatus.PENDING,
                    notes=f"Projected from grid bubble '{lbl}'",
                )
            )
        return projected
    finally:
        doc.close()


def _detect_hollow_columns_at_grid_intersections(
    pdf_path: Path,
    page_info: PageInfo,
    grids: list[GridCandidate],
    existing_columns: list[ColumnCandidate],
    calibration: ScaleCalibration | None = None,
    options: ExtractionOptions | None = None,
    region: PlanRegion | None = None,
    pixels_per_meter: float | None = None,
    origin_px: PointPx | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> list[ColumnCandidate]:
    """
    Detect hollow/outlined rectangular RC columns (0.18..1.05 m) centered near grid
    intersections (common on structural framing plans where columns are drawn as
    unfilled rectangles rather than solid/hatched blobs).
    """
    if not pdf_path.is_file() or not grids:
        return []
    x_grids = [g for g in grids if g.axis == "x" and g.status != ReviewStatus.REJECTED]
    y_grids = [g for g in grids if g.axis == "y" and g.status != ReviewStatus.REJECTED]
    if not x_grids or not y_grids:
        return []

    opts = options if options is not None else ExtractionOptions()
    bx0, by0, bx1, by1 = _region_bounds(page_info, region)
    excl_boxes = _exclude_region_boxes(exclude_regions)
    region_id = region.region_id if region is not None else None
    effective_ppm = (
        pixels_per_meter
        if (pixels_per_meter is not None and pixels_per_meter > 0)
        else (calibration.pixels_per_m if calibration is not None else None)
    )
    effective_origin = (
        origin_px
        if origin_px is not None
        else (
            region.origin_px
            if (region is not None and region.origin_px is not None)
            else (calibration.origin_px if calibration is not None else None)
        )
    )

    dpi_scale = max(float(page_info.dpi or 150.0) / 150.0, 0.5)
    min_px = max(effective_ppm * opts.min_column_size_m, 6.0) if effective_ppm else 7.0 * dpi_scale
    max_px = min(effective_ppm * opts.max_column_size_m, 64.0 * dpi_scale) if effective_ppm else 36.0 * dpi_scale
    probe_r = max(effective_ppm * 0.35, 14.0 * dpi_scale) if effective_ppm else 18.0 * dpi_scale

    intersections = [(xg.coord_px, yg.coord_px, _format_grid_ref(xg.label, yg.label)) for xg in x_grids for yg in y_grids]
    existing_pts = [(c.x_px, c.y_px) for c in existing_columns]

    doc = pymupdf.open(str(pdf_path))
    try:
        if page_info.page_number < 1 or page_info.page_number > len(doc):
            return []
        page = doc[page_info.page_number - 1]
        xform = PageCoordinateTransform(page, page_info)

        found_boxes: list[tuple[float, float, float, float, str]] = []
        for drawing in page.get_drawings():
            if drawing.get("fill") is not None:
                continue
            items = drawing.get("items") or []
            if any(it[0] == "c" for it in items):
                continue
            drect = drawing.get("rect")
            if drect is None:
                continue
            rx0, ry0, rx1, ry1 = xform.rect_to_px(drect)
            rw, rh = rx1 - rx0, ry1 - ry0
            if not (min_px <= rw <= max_px and min_px <= rh <= max_px):
                continue
            aspect = max(rw, rh) / max(min(rw, rh), 1e-3)
            if aspect > opts.column_max_aspect_ratio:
                continue
            cx, cy = 0.5 * (rx0 + rx1), 0.5 * (ry0 + ry1)
            if not (bx0 <= cx <= bx1 and by0 <= cy <= by1) or _point_in_any_box(cx, cy, excl_boxes):
                continue
            # Must sit right on a grid intersection
            best_int = min(intersections, key=lambda p: hypot(p[0] - cx, p[1] - cy))
            if hypot(best_int[0] - cx, best_int[1] - cy) > probe_r:
                continue
            # Skip if already detected by shaded/hatched scanner or prior hollow match
            if any(hypot(ex - cx, ey - cy) <= max(min_px, 12.0 * dpi_scale) for ex, ey in existing_pts):
                continue
            existing_pts.append((cx, cy))
            found_boxes.append((best_int[0], best_int[1], rw, rh, best_int[2]))

        out_cols: list[ColumnCandidate] = []
        base_idx = len(existing_columns)
        for i, (cx, cy, rw, rh, gref) in enumerate(found_boxes, start=1):
            w_mm, d_mm = _estimate_column_dims_mm(rw, rh, calibration, effective_ppm)
            x_m = y_m = None
            if effective_ppm is not None and effective_ppm > 0 and effective_origin is not None:
                x_m = round((cx - effective_origin.x_px) / effective_ppm, 4)
                y_m = round((effective_origin.y_px - cy) / effective_ppm, 4)
            elif calibration is not None:
                x_m, y_m = px_to_plan_m(cx, cy, calibration)
            out_cols.append(
                ColumnCandidate(
                    id=_new_id("col"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    column_id=f"C{base_idx + i}",
                    grid=gref,
                    x_px=round(cx, 2),
                    y_px=round(cy, 2),
                    width_px=round(rw, 2),
                    height_px=round(rh, 2),
                    x_m=x_m,
                    y_m=y_m,
                    width_mm=w_mm,
                    depth_mm=d_mm,
                    confidence=0.82,
                    source="vector",
                    status=ReviewStatus.PENDING,
                    notes="Hollow/outlined column detected at grid intersection",
                )
            )
        return out_cols
    finally:
        doc.close()


def detect_diagonal_beams(
    pdf_path: Path,
    page_info: PageInfo,
    calibration: ScaleCalibration | None = None,
    region: PlanRegion | None = None,
    grids: list[GridCandidate] | None = None,
    columns: list[ColumnCandidate] | None = None,
    openings: list[DetectedOpening] | None = None,
    pixels_per_meter: float | None = None,
    origin_px: PointPx | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> list[BeamCandidate]:
    """
    Detect non-orthogonal (diagonal/skewed) framing beams (10 deg <= angle <= 80 deg) whose
    endpoints snap cleanly to two distinct ColumnCandidate centers or X x Y grid intersections.
    Excludes elevation regions, segments inside DetectedOpening polygons (e.g. X-crosses),
    and short hatch/stair-tread strokes (< 0.8 m or < 24 px).
    """
    bounds = _region_bounds(page_info, region)
    bx0, by0, bx1, by1 = bounds
    exclude_boxes = _exclude_region_boxes(exclude_regions)
    region_id = region.region_id if region is not None else None

    effective_ppm: float | None = None
    if calibration is not None and calibration.confirmed:
        effective_ppm = calibration.pixels_per_m
    elif pixels_per_meter is not None and pixels_per_meter > 0:
        effective_ppm = pixels_per_meter
    elif calibration is not None:
        effective_ppm = calibration.pixels_per_m

    effective_origin: PointPx | None = origin_px
    if effective_origin is None:
        if region is not None and region.origin_px is not None:
            effective_origin = region.origin_px
        elif calibration is not None:
            effective_origin = calibration.origin_px

    min_len_px = max(24.0, 0.8 * effective_ppm) if (effective_ppm and effective_ppm > 0) else 24.0
    snap_tol_px = max(18.0, 0.15 * effective_ppm) if (effective_ppm and effective_ppm > 0) else 18.0

    # Build anchor points: column centers + X x Y grid intersections
    anchors: list[tuple[float, float, str]] = []
    for c in columns or []:
        if c.status == ReviewStatus.REJECTED:
            continue
        if bx0 - snap_tol_px <= c.x_px <= bx1 + snap_tol_px and by0 - snap_tol_px <= c.y_px <= by1 + snap_tol_px:
            if not _point_in_any_box(c.x_px, c.y_px, exclude_boxes):
                anchors.append((c.x_px, c.y_px, c.grid or c.column_id))

    active_grids = [g for g in (grids or []) if g.status != ReviewStatus.REJECTED]
    x_grids = [g for g in active_grids if g.axis == "x"]
    y_grids = [g for g in active_grids if g.axis == "y"]
    for gx in x_grids:
        for gy in y_grids:
            ix, iy = gx.coord_px, gy.coord_px
            if bx0 - snap_tol_px <= ix <= bx1 + snap_tol_px and by0 - snap_tol_px <= iy <= by1 + snap_tol_px:
                if not _point_in_any_box(ix, iy, exclude_boxes):
                    if not any(hypot(ix - ax, iy - ay) <= 6.0 for ax, ay, _ in anchors):
                        anchors.append((ix, iy, _format_grid_ref(gx.label, gy.label)))

    if len(anchors) < 2:
        return []

    def _nearest_anchor(px: float, py: float) -> tuple[int, float, float, str] | None:
        best_idx = -1
        best_d = snap_tol_px
        for idx, (ax, ay, lbl) in enumerate(anchors):
            d = hypot(px - ax, py - ay)
            if d <= best_d:
                best_d = d
                best_idx = idx
        if best_idx < 0:
            return None
        ax, ay, lbl = anchors[best_idx]
        return best_idx, ax, ay, lbl

    active_openings = [o for o in (openings or []) if len(o.polygon_px) >= 3]
    # Track single-line vs double-line detections separately so X-cross slab symbols
    # (two crossing diagonals in a rectangular bay) are rejected while true skewed beams survive.
    single_pairs: dict[tuple[int, int], tuple[float, tuple[float, float, float, float, str, float]]] = {}
    double_pairs: dict[tuple[int, int], tuple[float, tuple[float, float, float, float, str, float]]] = {}

    def _segments_cross_interior(
        ax1: float, ay1: float, ax2: float, ay2: float,
        bx1_: float, by1_: float, bx2_: float, by2_: float,
    ) -> bool:
        """Return True if two segments have opposite slopes and intersect in their middle 50%."""
        sa = (ay2 - ay1) * (ax2 - ax1)
        sb = (by2_ - by1_) * (bx2_ - bx1_)
        if sa * sb >= 0:
            return False
        dax, day = ax2 - ax1, ay2 - ay1
        dbx, dby = bx2_ - bx1_, by2_ - by1_
        denom = dax * dby - day * dbx
        if abs(denom) < 1e-6:
            return False
        t = ((bx1_ - ax1) * dby - (by1_ - ay1) * dbx) / denom
        u = ((bx1_ - ax1) * day - (by1_ - ay1) * dax) / denom
        return (0.20 <= t <= 0.80) and (0.20 <= u <= 0.80)

    doc = pymupdf.open(pdf_path)
    try:
        page = doc[page_info.page_number - 1]
        rot_mat = page.rotation_matrix
        ox = float(page.rect.x0)
        oy = float(page.rect.y0)
        sx = float(page_info.width_px) / max(float(page.rect.width), 1.0)
        sy = float(page_info.height_px) / max(float(page.rect.height), 1.0)

        # Collect slab-mark text positions (SOG, S1, S2, SLAB, etc.) to reject slab X-symbols
        slab_pts: list[tuple[float, float]] = []
        beam_pts: list[tuple[float, float]] = []
        for w in page.get_text("words") or []:
            wr = pymupdf.Rect(w[:4]) * rot_mat
            wcx = (0.5 * (float(wr.x0) + float(wr.x1)) - ox) * sx
            wcy = (0.5 * (float(wr.y0) + float(wr.y1)) - oy) * sy
            if not (bx0 <= wcx <= bx1 and by0 <= wcy <= by1):
                continue
            wtxt = str(w[4]).strip()
            if _SLAB_LABEL_RE.match(wtxt):
                slab_pts.append((wcx, wcy))
            elif _BEAM_TAG_RE.match(wtxt):
                beam_pts.append((wcx, wcy))

        raw_single_segs: list[tuple[float, float, float, float, float]] = []
        for drawing in page.get_drawings():
            _, line_segs = _extract_rect_from_drawing(drawing, rot_mat, ox, oy, sx, sy)
            for x1, y1, x2, y2 in line_segs:
                dx = abs(x2 - x1)
                dy = abs(y2 - y1)
                seg_len = hypot(dx, dy)
                if seg_len < min_len_px:
                    continue
                angle_deg = abs(math.degrees(math.atan2(dy, dx)))
                if not (10.0 <= angle_deg <= 80.0):
                    continue
                mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                if not (bx0 <= mx <= bx1 and by0 <= my <= by1):
                    continue
                if exclude_boxes and (
                    _point_in_any_box(mx, my, exclude_boxes)
                    or _point_in_any_box(x1, y1, exclude_boxes)
                    or _point_in_any_box(x2, y2, exclude_boxes)
                ):
                    continue
                if any(_point_in_polygon_px(mx, my, op.polygon_px) for op in active_openings):
                    continue
                raw_single_segs.append((x1, y1, x2, y2, seg_len))

        # Identify X-cross pairs among raw single-line diagonals (slab / opening X-symbols)
        x_cross_raw: set[int] = set()
        for i in range(len(raw_single_segs)):
            x1a, y1a, x2a, y2a, _ = raw_single_segs[i]
            for j in range(i + 1, len(raw_single_segs)):
                x1b, y1b, x2b, y2b, _ = raw_single_segs[j]
                if _segments_cross_interior(x1a, y1a, x2a, y2a, x1b, y1b, x2b, y2b):
                    x_cross_raw.add(i)
                    x_cross_raw.add(j)

        for idx_s, (x1, y1, x2, y2, seg_len) in enumerate(raw_single_segs):
            if idx_s in x_cross_raw:
                continue
            mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
            # Reject single-line diagonal sitting over a slab mark (SOG/S1/S2) without a beam tag
            near_slab = any(hypot(mx - spx, my - spy) <= max(24.0, 0.22 * seg_len) for spx, spy in slab_pts)
            near_beam = any(hypot(mx - bpx, my - bpy) <= max(24.0, 0.18 * seg_len) for bpx, bpy in beam_pts)
            if near_slab and not near_beam:
                continue

            a1 = _nearest_anchor(x1, y1)
            a2 = _nearest_anchor(x2, y2)
            if a1 is None or a2 is None or a1[0] == a2[0]:
                continue
            i1, sx1, sy1, lbl1 = a1
            i2, sx2, sy2, lbl2 = a2
            snapped_len = hypot(sx2 - sx1, sy2 - sy1)
            if snapped_len < min_len_px:
                continue
            pair_key = (min(i1, i2), max(i1, i2))
            if i1 > i2:
                sx1, sy1, lbl1, sx2, sy2, lbl2 = sx2, sy2, lbl2, sx1, sy1, lbl1
            gref = f"{lbl1}-{lbl2}".strip("-") if (lbl1 or lbl2) else ""
            snapped_angle = round(abs(math.degrees(math.atan2(abs(sy2 - sy1), abs(sx2 - sx1)))), 2)
            prev = single_pairs.get(pair_key)
            if prev is None or snapped_len > prev[0]:
                single_pairs[pair_key] = (snapped_len, (sx1, sy1, sx2, sy2, gref, snapped_angle))

        # Second-pass X-cross guard on snapped single-line pairs (catches slightly segmented X-lines)
        single_keys = list(single_pairs.keys())
        cross_keys: set[tuple[int, int]] = set()
        for i in range(len(single_keys)):
            k1 = single_keys[i]
            ax1, ay1, ax2, ay2, _, _ = single_pairs[k1][1]
            for j in range(i + 1, len(single_keys)):
                k2 = single_keys[j]
                bx1_, by1_, bx2_, by2_, _, _ = single_pairs[k2][1]
                if _segments_cross_interior(ax1, ay1, ax2, ay2, bx1_, by1_, bx2_, by2_):
                    cross_keys.add(k1)
                    cross_keys.add(k2)
        for ck in cross_keys:
            single_pairs.pop(ck, None)

        # Parallel double-line skewed beam pair detection (120..450 mm apart -> centerline)
        min_sep = max(effective_ppm * 0.12, 3.5) if effective_ppm else 4.0
        max_sep = min(effective_ppm * 0.48, 38.0) if effective_ppm else 26.0
        xform_diag = PageCoordinateTransform(page, page_info)
        raw_diags: list[tuple[float, float, float, float, float, float]] = []
        for drawing in page.get_drawings():
            for item in drawing.get("items", []):
                if item[0] != "l":
                    continue
                p1, p2 = item[1], item[2]
                x1, y1 = xform_diag.point_to_px(p1)
                x2, y2 = xform_diag.point_to_px(p2)
                if x2 < x1 or (abs(x2 - x1) < 1e-3 and y2 < y1):
                    x1, y1, x2, y2 = x2, y2, x1, y1
                dx, dy = x2 - x1, y2 - y1
                seg_len = hypot(dx, dy)
                if seg_len < min_len_px:
                    continue
                ang = abs(math.degrees(math.atan2(abs(dy), abs(dx))))
                if ang < 5.0 or ang > 85.0:
                    continue
                mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                if not (bx0 <= mx <= bx1 and by0 <= my <= by1):
                    continue
                if _point_in_any_box(mx, my, exclude_boxes):
                    continue
                if any(_point_in_polygon_px(mx, my, op.polygon_px) for op in active_openings):
                    continue
                raw_diags.append((x1, y1, x2, y2, seg_len, math.atan2(dy, dx)))

        for i in range(len(raw_diags)):
            x1a, y1a, x2a, y2a, la, theta_a = raw_diags[i]
            ux, uy = (x2a - x1a) / la, (y2a - y1a) / la
            for j in range(i + 1, len(raw_diags)):
                x1b, y1b, x2b, y2b, lb, theta_b = raw_diags[j]
                if abs(math.degrees(theta_a - theta_b)) > 4.0:
                    continue
                # Transverse distance from midpoint of B to line A
                mxb, myb = 0.5 * (x1b + x2b), 0.5 * (y1b + y2b)
                perp = abs((mxb - x1a) * (-uy) + (myb - y1a) * ux)
                if not (min_sep <= perp <= max_sep):
                    continue
                # Longitudinal overlap check
                t1 = (x1b - x1a) * ux + (y1b - y1a) * uy
                t2 = (x2b - x1a) * ux + (y2b - y1a) * uy
                ov = min(la, max(t1, t2)) - max(0.0, min(t1, t2))
                if ov < 0.65 * min(la, lb):
                    continue
                cx1, cy1 = 0.5 * (x1a + x1b), 0.5 * (y1a + y1b)
                cx2, cy2 = 0.5 * (x2a + x2b), 0.5 * (y2a + y2b)
                s1 = _nearest_anchor(cx1, cy1)
                s2 = _nearest_anchor(cx2, cy2)
                if s1 is None or s2 is None or s1[0] == s2[0]:
                    continue
                i1, sx1, sy1, lbl1 = s1
                i2, sx2, sy2, lbl2 = s2
                snapped_len = hypot(sx2 - sx1, sy2 - sy1)
                if snapped_len < min_len_px:
                    continue
                pair_key = (min(i1, i2), max(i1, i2))
                if i1 > i2:
                    sx1, sy1, lbl1, sx2, sy2, lbl2 = sx2, sy2, lbl2, sx1, sy1, lbl1
                gref = f"{lbl1}-{lbl2}".strip("-") if (lbl1 or lbl2) else ""
                snapped_angle = round(abs(math.degrees(math.atan2(abs(sy2 - sy1), abs(sx2 - sx1)))), 2)
                prev = double_pairs.get(pair_key)
                if prev is None or snapped_len > prev[0]:
                    double_pairs[pair_key] = (snapped_len, (sx1, sy1, sx2, sy2, gref, snapped_angle))

        seen_pairs: dict[tuple[int, int], tuple[float, tuple[float, float, float, float, str, float]]] = {}
        seen_pairs.update(single_pairs)
        seen_pairs.update(double_pairs)
    finally:
        doc.close()

    beams: list[BeamCandidate] = []
    for idx, (_, (_, (sx1, sy1, sx2, sy2, gref, ang))) in enumerate(sorted(seen_pairs.items()), start=1):
        x1_m = y1_m = x2_m = y2_m = length_m = None
        if effective_ppm is not None and effective_ppm > 0 and effective_origin is not None:
            x1_m = round((sx1 - effective_origin.x_px) / effective_ppm, 4)
            y1_m = round((effective_origin.y_px - sy1) / effective_ppm, 4)
            x2_m = round((sx2 - effective_origin.x_px) / effective_ppm, 4)
            y2_m = round((effective_origin.y_px - sy2) / effective_ppm, 4)
            length_m = round(hypot(x2_m - x1_m, y2_m - y1_m), 4)
        elif calibration is not None:
            x1_m, y1_m = px_to_plan_m(sx1, sy1, calibration)
            x2_m, y2_m = px_to_plan_m(sx2, sy2, calibration)
            length_m = round(hypot(x2_m - x1_m, y2_m - y1_m), 4)

        beams.append(
            BeamCandidate(
                id=_new_id("beam"),
                page_number=page_info.page_number,
                region_id=region_id,
                beam_id=f"DB{idx}",
                grid_ref=gref,
                member_type="primary_beam",
                x1_px=round(sx1, 2),
                y1_px=round(sy1, 2),
                x2_px=round(sx2, 2),
                y2_px=round(sy2, 2),
                x1_m=x1_m,
                y1_m=y1_m,
                x2_m=x2_m,
                y2_m=y2_m,
                angle_deg=ang,
                length_m=length_m,
                source="vector",
                confidence=0.88,
                status=ReviewStatus.PENDING,
                notes=f"Detected diagonal beam ({ang:.1f} deg)",
            )
        )
    return beams



def detect_chb_walls_vector(
    pdf_path: Path,
    page_info: PageInfo,
    region: PlanRegion | None = None,
    calibration: ScaleCalibration | None = None,
    pixels_per_meter: float | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> list[DetectedChbWall]:
    """
    Detect double-line CHB masonry walls (90 mm to 220 mm parallel line spacing)
    from calibrated vector floor plans. Emits PENDING candidates for engineer review.
    """
    ppm = pixels_per_meter
    if ppm is None and calibration is not None and calibration.pixels_per_meter > 1e-6:
        ppm = calibration.pixels_per_meter
    if ppm is None or ppm <= 1e-6:
        return []

    bounds = _region_bounds(page_info, region)
    bx0, by0, bx1, by1 = bounds
    min_gap_px = 0.090 * ppm
    max_gap_px = 0.220 * ppm
    min_len_px = max(0.60 * ppm, 30.0)
    region_id = region.region_id if region is not None else None
    floor_level = region.floor_level if region is not None else ""

    h_segs: list[tuple[float, float, float]] = []  # (y, x0, x1)
    v_segs: list[tuple[float, float, float]] = []  # (x, y0, y1)

    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[page_info.page_number - 1]
        xform = PageCoordinateTransform(page, page_info)
        for drawing in page.get_drawings():
            for item in drawing.get("items", []):
                if item[0] == "l":
                    p1 = xform.point_to_px(item[1])
                    p2 = xform.point_to_px(item[2])
                    seg_pairs = [(p1, p2)]
                elif item[0] == "re":
                    r = item[1]
                    c1 = xform.point_to_px(pymupdf.Point(r.x0, r.y0))
                    c2 = xform.point_to_px(pymupdf.Point(r.x1, r.y0))
                    c3 = xform.point_to_px(pymupdf.Point(r.x1, r.y1))
                    c4 = xform.point_to_px(pymupdf.Point(r.x0, r.y1))
                    seg_pairs = [(c1, c2), (c2, c3), (c3, c4), (c4, c1)]
                else:
                    continue
                for (x1, y1), (x2, y2) in seg_pairs:
                    mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                    if not (bx0 <= mx <= bx1 and by0 <= my <= by1):
                        continue
                    if exclude_regions and _point_in_any_region(mx, my, exclude_regions):
                        continue
                    dx, dy = abs(x2 - x1), abs(y2 - y1)
                    if dx >= min_len_px and dy <= 2.5:
                        h_segs.append((my, min(x1, x2), max(x1, x2)))
                    elif dy >= min_len_px and dx <= 2.5:
                        v_segs.append((mx, min(y1, y2), max(y1, y2)))
    finally:
        doc.close()

    def _snap_chb_mm(gap_px: float) -> int:
        mm = (gap_px / ppm) * 1000.0
        return min((100, 150, 200), key=lambda std: abs(std - mm))

    walls: list[DetectedChbWall] = []
    used_h: set[int] = set()
    h_segs.sort(key=lambda s: (s[0], s[1]))
    for i in range(len(h_segs)):
        if i in used_h:
            continue
        yi, xi0, xi1 = h_segs[i]
        best_j: int | None = None
        best_overlap = 0.0
        for j in range(i + 1, len(h_segs)):
            if j in used_h:
                continue
            yj, xj0, xj1 = h_segs[j]
            gap = yj - yi
            if gap < min_gap_px:
                continue
            if gap > max_gap_px:
                break
            ov0, ov1 = max(xi0, xj0), min(xi1, xj1)
            if ov1 - ov0 >= min_len_px and (ov1 - ov0) > best_overlap:
                best_overlap = ov1 - ov0
                best_j = j
        if best_j is not None:
            used_h.add(i)
            used_h.add(best_j)
            yj, xj0, xj1 = h_segs[best_j]
            ov0, ov1 = max(xi0, xj0), min(xi1, xj1)
            ymid = 0.5 * (yi + yj)
            walls.append(
                DetectedChbWall(
                    wall_id=_new_id("chb"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    floor_level=floor_level,
                    start_px=Point2D(x_px=round(ov0, 2), y_px=round(ymid, 2)),
                    end_px=Point2D(x_px=round(ov1, 2), y_px=round(ymid, 2)),
                    thickness_mm=_snap_chb_mm(yj - yi),
                    height_m=2.8,
                    plastered=True,
                    opening_deduction_ratio=0.0,
                    label=f"CHB {_snap_chb_mm(yj - yi)}mm (auto)",
                    review_status=ReviewStatus.PENDING,
                    engineer_approved=False,
                    transferred=False,
                )
            )

    used_v: set[int] = set()
    v_segs.sort(key=lambda s: (s[0], s[1]))
    for i in range(len(v_segs)):
        if i in used_v:
            continue
        xi, yi0, yi1 = v_segs[i]
        best_j = None
        best_overlap = 0.0
        for j in range(i + 1, len(v_segs)):
            if j in used_v:
                continue
            xj, yj0, yj1 = v_segs[j]
            gap = xj - xi
            if gap < min_gap_px:
                continue
            if gap > max_gap_px:
                break
            ov0, ov1 = max(yi0, yj0), min(yi1, yj1)
            if ov1 - ov0 >= min_len_px and (ov1 - ov0) > best_overlap:
                best_overlap = ov1 - ov0
                best_j = j
        if best_j is not None:
            used_v.add(i)
            used_v.add(best_j)
            xj, yj0, yj1 = v_segs[best_j]
            ov0, ov1 = max(yi0, yj0), min(yi1, yj1)
            xmid = 0.5 * (xi + xj)
            walls.append(
                DetectedChbWall(
                    wall_id=_new_id("chb"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    floor_level=floor_level,
                    start_px=Point2D(x_px=round(xmid, 2), y_px=round(ov0, 2)),
                    end_px=Point2D(x_px=round(xmid, 2), y_px=round(ov1, 2)),
                    thickness_mm=_snap_chb_mm(xj - xi),
                    height_m=2.8,
                    plastered=True,
                    opening_deduction_ratio=0.0,
                    label=f"CHB {_snap_chb_mm(xj - xi)}mm (auto)",
                    review_status=ReviewStatus.PENDING,
                    engineer_approved=False,
                    transferred=False,
                )
            )

    return walls


def detect_vector_elements(
    pdf_path: Path,
    page_info: PageInfo,
    calibration: ScaleCalibration | None = None,
    options: ExtractionOptions | None = None,
    region: PlanRegion | None = None,
    png_path: Path | None = None,
    existing_grids: list[GridCandidate] | None = None,
    existing_columns: list[ColumnCandidate] | None = None,
    openings: list[DetectedOpening] | None = None,
    pixels_per_meter: float | None = None,
    origin_px: PointPx | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> DetectionOutput:
    """Extract grid lines (including merged dashed segments + endpoint labels) and shaded/hatched columns."""
    opts = options if options is not None else ExtractionOptions()
    bounds = _region_bounds(page_info, region)
    exclude_boxes = _exclude_region_boxes(exclude_regions)
    bx0, by0, bx1, by1 = bounds
    bw = max(bx1 - bx0, 1.0)
    bh = max(by1 - by0, 1.0)
    region_id = region.region_id if region is not None else None

    grids: list[GridCandidate] = []
    if opts.detect_grids:
        doc = pymupdf.open(pdf_path)
        try:
            page = doc[page_info.page_number - 1]
            rot_mat = page.rotation_matrix
            ox = float(page.rect.x0)
            oy = float(page.rect.y0)
            sx = float(page_info.width_px) / max(float(page.rect.width), 1.0)
            sy = float(page_info.height_px) / max(float(page.rect.height), 1.0)

            min_v_span = bh * opts.min_span_ratio
            min_h_span = bw * opts.min_span_ratio
            min_seg_len = 2.5 if opts.merge_dashed_segments else 8.0

            vert_segs: list[tuple[float, float, float]] = []
            horiz_segs: list[tuple[float, float, float]] = []

            for drawing in page.get_drawings():
                rects, line_segs = _extract_rect_from_drawing(drawing, rot_mat, ox, oy, sx, sy)

                for x0, y0, x1, y1 in rects:
                    w = x1 - x0
                    h = y1 - y0
                    if w <= 3.5 and h >= min_seg_len:
                        xc = (x0 + x1) * 0.5
                        clipped = _clip_segment_to_bounds("x", xc, y0, y1, bounds)
                        if (
                            clipped
                            and not _segment_excluded_by_boxes("x", xc, clipped[0], clipped[1], exclude_boxes)
                            and not _in_outer_border_margin("x", xc, clipped[0], clipped[1], bounds, opts.border_margin_ratio)
                        ):
                            vert_segs.append((xc, clipped[0], clipped[1]))
                    elif h <= 3.5 and w >= min_seg_len:
                        yc = (y0 + y1) * 0.5
                        clipped = _clip_segment_to_bounds("y", yc, x0, x1, bounds)
                        if (
                            clipped
                            and not _segment_excluded_by_boxes("y", yc, clipped[0], clipped[1], exclude_boxes)
                            and not _in_outer_border_margin("y", yc, clipped[0], clipped[1], bounds, opts.border_margin_ratio)
                        ):
                            horiz_segs.append((yc, clipped[0], clipped[1]))

                for x1, y1, x2, y2 in line_segs:
                    dx = abs(x2 - x1)
                    dy = abs(y2 - y1)
                    length = hypot(dx, dy)
                    if length < min_seg_len:
                        continue
                    if dx <= max(2.0, length * 0.025):
                        xc = (x1 + x2) * 0.5
                        clipped = _clip_segment_to_bounds("x", xc, y1, y2, bounds)
                        if clipped and (clipped[1] - clipped[0]) >= min_seg_len:
                            if (
                                not _segment_excluded_by_boxes("x", xc, clipped[0], clipped[1], exclude_boxes)
                                and not _in_outer_border_margin("x", xc, clipped[0], clipped[1], bounds, opts.border_margin_ratio)
                            ):
                                vert_segs.append((xc, clipped[0], clipped[1]))
                    elif dy <= max(2.0, length * 0.025):
                        yc = (y1 + y2) * 0.5
                        clipped = _clip_segment_to_bounds("y", yc, x1, x2, bounds)
                        if clipped and (clipped[1] - clipped[0]) >= min_seg_len:
                            if (
                                not _segment_excluded_by_boxes("y", yc, clipped[0], clipped[1], exclude_boxes)
                                and not _in_outer_border_margin("y", yc, clipped[0], clipped[1], bounds, opts.border_margin_ratio)
                            ):
                                horiz_segs.append((yc, clipped[0], clipped[1]))

            words: list[tuple[int, float, float, str]] = []
            if opts.detect_grid_labels or opts.require_grid_label:
                pad = 70.0
                for idx_w, w_item in enumerate(page.get_text("words")):
                    wr = pymupdf.Rect(w_item[:4]) * rot_mat
                    text = w_item[4]
                    wx = ((float(wr.x0) + float(wr.x1)) * 0.5 - ox) * sx
                    wy = ((float(wr.y0) + float(wr.y1)) * 0.5 - oy) * sy
                    if bx0 - pad <= wx <= bx1 + pad and by0 - pad <= wy <= by1 + pad:
                        if not _point_in_any_box(wx, wy, exclude_boxes):
                            words.append((idx_w, wx, wy, str(text)))

            vert_clusters = _cluster_1d(vert_segs, tol=opts.cluster_tolerance_px)
            horiz_clusters = _cluster_1d(horiz_segs, tol=opts.cluster_tolerance_px)
            shx_no_text = len(words) == 0

            def _is_shx_dashed_grid_cluster(cl: dict, min_axis_span_px: float, axis_total_px: float) -> bool:
                span_val = cl["span"]
                if span_val < max(min_axis_span_px, axis_total_px * 0.42):
                    return False
                if cl["count"] < 8:
                    return False
                if cl["max_single"] >= span_val * 0.55:
                    return False
                cov_ratio = cl["covered"] / max(span_val, 1.0)
                return 0.12 <= cov_ratio <= 0.94

            shx_dedup_tol = max(18.0, opts.cluster_tolerance_px * 2.0)

            def _dedup_shx_clusters(cands: list[dict]) -> list[dict]:
                # Keep cluster with longest span when two dashed lines lie within shx_dedup_tol
                out_c: list[dict] = []
                for cand in sorted(cands, key=lambda c: -c["span"]):
                    if any(abs(cand["coord"] - ex["coord"]) <= shx_dedup_tol for ex in out_c):
                        continue
                    out_c.append(cand)
                return out_c

            raw_grids: list[tuple[float, float, GridCandidate]] = []
            used_word_indices: set[int] = set()
            used_x_labels: set[str] = set()
            x_idx = 0
            x_iter = sorted(vert_clusters, key=lambda c: c["coord"])
            if shx_no_text and opts.require_grid_label:
                x_iter = sorted(
                    _dedup_shx_clusters(
                        [
                            c
                            for c in vert_clusters
                            if _is_shx_dashed_grid_cluster(c, min_v_span, bh)
                            and not _in_outer_border_margin(
                                "x", c["coord"], c["min_span"], c["max_span"], bounds, opts.border_margin_ratio
                            )
                        ]
                    ),
                    key=lambda c: c["coord"],
                )

            for cl in x_iter:
                if not _cluster_qualifies_as_grid(cl, min_v_span, opts.merge_dashed_segments):
                    continue
                if _in_outer_border_margin("x", cl["coord"], cl["min_span"], cl["max_span"], bounds, opts.border_margin_ratio):
                    continue

                label = (
                    _find_grid_label("x", cl["coord"], cl["min_span"], cl["max_span"], words, used_word_indices)
                    if (not shx_no_text and (opts.detect_grid_labels or opts.require_grid_label))
                    else None
                )
                is_shx_fallback = False
                if not label:
                    if opts.require_grid_label and not shx_no_text:
                        continue
                    is_shx_fallback = shx_no_text and opts.require_grid_label
                    if is_shx_fallback:
                        label = _index_to_letters(x_idx)
                        x_idx += 1
                        while label in used_x_labels:
                            label = _index_to_letters(x_idx)
                            x_idx += 1
                    else:
                        x_idx += 1
                        label = str(x_idx)
                        while label in used_x_labels:
                            x_idx += 1
                            label = str(x_idx)
                used_x_labels.add(label)

                coord_m = None
                if calibration is not None:
                    coord_m, _ = px_to_plan_m(cl["coord"], cl["min_span"], calibration)

                is_solid = cl["max_single"] >= min_v_span * 0.75
                conf = 0.78 if is_shx_fallback else (0.92 if is_solid else 0.85)
                raw_grids.append(
                    (
                        conf,
                        cl["span"],
                        GridCandidate(
                            id=_new_id("grid"),
                            page_number=page_info.page_number,
                            region_id=region_id,
                            axis="x",
                            label=label,
                            x1_px=round(cl["coord"], 2),
                            y1_px=round(cl["min_span"], 2),
                            x2_px=round(cl["coord"], 2),
                            y2_px=round(cl["max_span"], 2),
                            coord_px=round(cl["coord"], 2),
                            coord_m=coord_m,
                            source="vector",
                            confidence=conf,
                            status=ReviewStatus.PENDING,
                            notes="SHX vector dashed-grid auto-detected (verify labels)" if is_shx_fallback else "",
                        ),
                    )
                )

            used_y_labels: set[str] = set()
            y_idx = 0
            y_iter = sorted(horiz_clusters, key=lambda c: -c["coord"])
            if shx_no_text and opts.require_grid_label:
                y_iter = sorted(
                    _dedup_shx_clusters(
                        [
                            c
                            for c in horiz_clusters
                            if c["coord"] <= by0 + bh * 0.88
                            and _is_shx_dashed_grid_cluster(c, min_h_span, bw)
                            and not _in_outer_border_margin(
                                "y", c["coord"], c["min_span"], c["max_span"], bounds, opts.border_margin_ratio
                            )
                        ]
                    ),
                    key=lambda c: -c["coord"],
                )

            for cl in y_iter:
                if not _cluster_qualifies_as_grid(cl, min_h_span, opts.merge_dashed_segments):
                    continue
                if _in_outer_border_margin("y", cl["coord"], cl["min_span"], cl["max_span"], bounds, opts.border_margin_ratio):
                    continue

                label = (
                    _find_grid_label("y", cl["coord"], cl["min_span"], cl["max_span"], words, used_word_indices)
                    if (not shx_no_text and (opts.detect_grid_labels or opts.require_grid_label))
                    else None
                )
                is_shx_fallback = False
                if not label:
                    if opts.require_grid_label and not shx_no_text:
                        continue
                    is_shx_fallback = shx_no_text and opts.require_grid_label
                    if is_shx_fallback:
                        y_idx += 1
                        label = str(y_idx)
                        while label in used_y_labels:
                            y_idx += 1
                            label = str(y_idx)
                    else:
                        label = _index_to_letters(y_idx)
                        y_idx += 1
                        while label in used_y_labels:
                            label = _index_to_letters(y_idx)
                            y_idx += 1
                used_y_labels.add(label)

                coord_m = None
                if calibration is not None:
                    _, coord_m = px_to_plan_m(cl["min_span"], cl["coord"], calibration)

                is_solid = cl["max_single"] >= min_h_span * 0.75
                conf = 0.78 if is_shx_fallback else (0.92 if is_solid else 0.85)
                raw_grids.append(
                    (
                        conf,
                        cl["span"],
                        GridCandidate(
                            id=_new_id("grid"),
                            page_number=page_info.page_number,
                            region_id=region_id,
                            axis="y",
                            label=label,
                            x1_px=round(cl["min_span"], 2),
                            y1_px=round(cl["coord"], 2),
                            x2_px=round(cl["max_span"], 2),
                            y2_px=round(cl["coord"], 2),
                            coord_px=round(cl["coord"], 2),
                            coord_m=coord_m,
                            source="vector",
                            confidence=conf,
                            status=ReviewStatus.PENDING,
                            notes="SHX vector dashed-grid auto-detected (verify labels)" if is_shx_fallback else "",
                        ),
                    )
                )

            # P1-2: Mixed-font SHX/TrueType fallback — if TrueType notes exist (len(words) > 0)
            # but grid bubbles are stroked SHX vectors so labeled grids yielded < 2 on an axis,
            # recover dashed SHX grid lines on the missing axis.
            if opts.require_grid_label and opts.merge_dashed_segments and not shx_no_text:
                x_found = sum(1 for _, _, g in raw_grids if g.axis == "x")
                y_found = sum(1 for _, _, g in raw_grids if g.axis == "y")
                if x_found < 2:
                    shx_xs = sorted(
                        _dedup_shx_clusters(
                            [
                                c
                                for c in vert_clusters
                                if _is_shx_dashed_grid_cluster(c, min_v_span, bh)
                                and not _in_outer_border_margin(
                                    "x", c["coord"], c["min_span"], c["max_span"], bounds, opts.border_margin_ratio
                                )
                            ]
                        ),
                        key=lambda c: c["coord"],
                    )
                    for cl in shx_xs:
                        if any(g.axis == "x" and abs(g.coord_px - cl["coord"]) <= shx_dedup_tol for _, _, g in raw_grids):
                            continue
                        lbl = _index_to_letters(x_idx)
                        x_idx += 1
                        while lbl in used_x_labels:
                            lbl = _index_to_letters(x_idx)
                            x_idx += 1
                        used_x_labels.add(lbl)
                        cm = px_to_plan_m(cl["coord"], cl["min_span"], calibration)[0] if calibration is not None else None
                        raw_grids.append(
                            (
                                0.76,
                                cl["span"],
                                GridCandidate(
                                    id=_new_id("grid"),
                                    page_number=page_info.page_number,
                                    region_id=region_id,
                                    axis="x",
                                    label=lbl,
                                    x1_px=round(cl["coord"], 2),
                                    y1_px=round(cl["min_span"], 2),
                                    x2_px=round(cl["coord"], 2),
                                    y2_px=round(cl["max_span"], 2),
                                    coord_px=round(cl["coord"], 2),
                                    coord_m=cm,
                                    source="vector",
                                    confidence=0.76,
                                    status=ReviewStatus.PENDING,
                                    notes="Mixed-font SHX dashed-grid auto-detected (verify labels)",
                                ),
                            )
                        )
                if y_found < 2:
                    shx_ys = sorted(
                        _dedup_shx_clusters(
                            [
                                c
                                for c in horiz_clusters
                                if _is_shx_dashed_grid_cluster(c, min_h_span, bw)
                                and not _in_outer_border_margin(
                                    "y", c["coord"], c["min_span"], c["max_span"], bounds, opts.border_margin_ratio
                                )
                            ]
                        ),
                        key=lambda c: c["coord"],
                    )
                    for cl in shx_ys:
                        if any(g.axis == "y" and abs(g.coord_px - cl["coord"]) <= shx_dedup_tol for _, _, g in raw_grids):
                            continue
                        y_idx += 1
                        lbl = str(y_idx)
                        while lbl in used_y_labels:
                            y_idx += 1
                            lbl = str(y_idx)
                        used_y_labels.add(lbl)
                        cm = px_to_plan_m(cl["min_span"], cl["coord"], calibration)[1] if calibration is not None else None
                        raw_grids.append(
                            (
                                0.76,
                                cl["span"],
                                GridCandidate(
                                    id=_new_id("grid"),
                                    page_number=page_info.page_number,
                                    region_id=region_id,
                                    axis="y",
                                    label=lbl,
                                    x1_px=round(cl["min_span"], 2),
                                    y1_px=round(cl["coord"], 2),
                                    x2_px=round(cl["max_span"], 2),
                                    y2_px=round(cl["coord"], 2),
                                    coord_px=round(cl["coord"], 2),
                                    coord_m=cm,
                                    source="vector",
                                    confidence=0.76,
                                    status=ReviewStatus.PENDING,
                                    notes="Mixed-font SHX dashed-grid auto-detected (verify labels)",
                                ),
                            )
                        )

            best_by_key: dict[tuple[str, str], tuple[float, float, GridCandidate]] = {}
            for conf, span, g in raw_grids:
                key = (g.axis, g.label.upper())
                existing = best_by_key.get(key)
                if existing is None or (conf, span) > (existing[0], existing[1]):
                    best_by_key[key] = (conf, span, g)
            grids = [item[2] for item in best_by_key.values()]
            grids.sort(key=lambda g: (0 if g.axis == "x" else 1, g.coord_px if g.axis == "x" else -g.coord_px))
        finally:
            doc.close()

        # Bubble-first fallback: project any missing gridlines from perimeter grid bubbles
        bubble_grids = _detect_grid_bubbles_and_project(
            pdf_path=pdf_path,
            page_info=page_info,
            existing_grids=grids,
            calibration=calibration,
            region=region,
            exclude_regions=exclude_regions,
        )
        if bubble_grids:
            grids.extend(bubble_grids)
            grids.sort(key=lambda g: (0 if g.axis == "x" else 1, g.coord_px if g.axis == "x" else -g.coord_px))

    snap_grids = grids if opts.detect_grids and grids else (existing_grids or [])
    columns: list[ColumnCandidate] = []
    if opts.detect_columns:
        columns = detect_shaded_hatched_columns(
            pdf_path=pdf_path,
            png_path=png_path,
            page_info=page_info,
            calibration=calibration,
            options=opts,
            region=region,
            grids=snap_grids,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            use_vector=True,
            exclude_regions=exclude_regions,
        )
        if snap_grids and (not columns or opts.column_fill_mode == "any_filled"):
            hollow_cols = _detect_hollow_columns_at_grid_intersections(
                pdf_path=pdf_path,
                page_info=page_info,
                grids=snap_grids,
                existing_columns=columns,
                calibration=calibration,
                options=opts,
                region=region,
                pixels_per_meter=pixels_per_meter,
                origin_px=origin_px,
                exclude_regions=exclude_regions,
            )
            if hollow_cols:
                columns.extend(hollow_cols)

    beams: list[BeamCandidate] = []
    if opts.detect_diagonal_beams and (region is None or region.region_type == "plan"):
        all_cols_for_beams = list(columns) + [
            c for c in (existing_columns or []) if c.status != ReviewStatus.REJECTED
        ]
        beams = detect_diagonal_beams(
            pdf_path=pdf_path,
            page_info=page_info,
            calibration=calibration,
            region=region,
            grids=snap_grids,
            columns=all_cols_for_beams,
            openings=openings,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )

    chb_walls: list[DetectedChbWall] = []
    if opts.detect_chb_walls and (region is None or region.region_type == "plan"):
        chb_walls = detect_chb_walls_vector(
            pdf_path=pdf_path,
            page_info=page_info,
            region=region,
            calibration=calibration,
            pixels_per_meter=pixels_per_meter,
            exclude_regions=exclude_regions,
        )

    scope_label = f" in region '{region.name}'" if region is not None else ""
    beam_suffix = f", {len(beams)} diagonal beam(s)" if beams else ""
    chb_suffix = f", {len(chb_walls)} CHB wall(s)" if chb_walls else ""
    if not opts.detect_grids and opts.detect_columns:
        notice = (
            f"Shaded/hatched column scan{scope_label} ({opts.column_fill_mode}) found "
            f"{len(columns)} column candidate(s){beam_suffix}{chb_suffix}; existing grids preserved."
        )
    else:
        notice = (
            f"Vector extraction{scope_label} found {len(grids)} grid line(s), {len(columns)} column candidate(s){beam_suffix}{chb_suffix}. "
            "Engineer review is required before transfer."
        )
    return DetectionOutput(
        method_used="vector",
        grids=grids,
        columns=columns,
        beams=beams,
        chb_walls=chb_walls,
        diagnostics={
            "method": "vector",
            "grids_detected": len(grids),
            "columns_detected": len(columns),
            "beams_detected": len(beams),
            "chb_walls_detected": len(chb_walls),
            "page_skew_deg": page_info.skew_deg,
            "calibration_ppm": pixels_per_meter or (calibration.pixels_per_meter if calibration else None),
        },
        notice=notice,
    )


def detect_raster_elements(
    png_path: Path,
    page_info: PageInfo,
    calibration: ScaleCalibration | None = None,
    options: ExtractionOptions | None = None,
    region: PlanRegion | None = None,
    existing_grids: list[GridCandidate] | None = None,
    pixels_per_meter: float | None = None,
    origin_px: PointPx | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> DetectionOutput:
    """OpenCV raster fallback detector with border margin exclusion, dashed-grid merging, and shaded/hatched column scanning."""
    opts = options if options is not None else ExtractionOptions()
    full_img = _load_deskewed_page_image(png_path, float(getattr(page_info, "skew_deg", 0.0) or 0.0), grayscale=True)
    if full_img is None:
        raise FileNotFoundError(f"Rendered page image not found: {png_path}")

    exclude_boxes = _exclude_region_boxes(exclude_regions)
    full_h, full_w = full_img.shape[:2]
    if region is not None:
        rx0 = max(0, int(round(region.x_px)))
        ry0 = max(0, int(round(region.y_px)))
        rx1 = min(full_w, int(round(region.x_px + region.width_px)))
        ry1 = min(full_h, int(round(region.y_px + region.height_px)))
        if rx1 <= rx0 or ry1 <= ry0:
            return DetectionOutput(
                method_used="raster",
                grids=[],
                columns=[],
                notice="Selected region is outside rendered page bounds; no raster elements extracted.",
            )
        img = full_img[ry0:ry1, rx0:rx1]
        offset_x, offset_y = float(rx0), float(ry0)
        region_id = region.region_id
    else:
        img = full_img
        offset_x, offset_y = 0.0, 0.0
        region_id = None

    if exclude_boxes:
        img = _mask_image_exclude_boxes(img, offset_x, offset_y, exclude_boxes)

    grids: list[GridCandidate] = []
    if opts.detect_grids:
        h_img, w_img = img.shape[:2]
        bounds = (offset_x, offset_y, offset_x + float(w_img), offset_y + float(h_img))
        min_dim = min(float(w_img), float(h_img))
        min_v_span = float(h_img) * opts.min_span_ratio
        min_h_span = float(w_img) * opts.min_span_ratio

        blurred = cv2.GaussianBlur(img, (3, 3), 0)
        edges = cv2.Canny(blurred, 50, 150, apertureSize=3)

        if opts.merge_dashed_segments:
            hough_min_len = max(12, int(min_dim * 0.018))
            hough_threshold = 22
            hough_max_gap = 22
        else:
            hough_min_len = max(int(min_dim * opts.min_span_ratio * 0.8), 60)
            hough_threshold = 60
            hough_max_gap = 18

        raw_lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180.0,
            threshold=hough_threshold,
            minLineLength=hough_min_len,
            maxLineGap=hough_max_gap,
        )

        vert_segs: list[tuple[float, float, float]] = []
        horiz_segs: list[tuple[float, float, float]] = []
        if raw_lines is not None:
            for line in np.asarray(raw_lines).reshape(-1, 4):
                x1, y1, x2, y2 = [float(v) for v in line]
                dx = abs(x2 - x1)
                dy = abs(y2 - y1)
                length = hypot(dx, dy)
                if length < hough_min_len:
                    continue
                gx1, gy1, gx2, gy2 = x1 + offset_x, y1 + offset_y, x2 + offset_x, y2 + offset_y
                if dx <= max(3.0, length * 0.025):
                    xc = (gx1 + gx2) * 0.5
                    ys, ye = min(gy1, gy2), max(gy1, gy2)
                    if not _in_outer_border_margin("x", xc, ys, ye, bounds, opts.border_margin_ratio):
                        vert_segs.append((xc, ys, ye))
                elif dy <= max(3.0, length * 0.025):
                    yc = (gy1 + gy2) * 0.5
                    xs, xe = min(gx1, gx2), max(gx1, gx2)
                    if not _in_outer_border_margin("y", yc, xs, xe, bounds, opts.border_margin_ratio):
                        horiz_segs.append((yc, xs, xe))

        vert_clusters = _cluster_1d(vert_segs, tol=opts.cluster_tolerance_px)
        horiz_clusters = _cluster_1d(horiz_segs, tol=opts.cluster_tolerance_px)

        x_idx = 0
        for cl in sorted(vert_clusters, key=lambda c: c["coord"]):
            if not _cluster_qualifies_as_grid(cl, min_v_span, opts.merge_dashed_segments):
                continue
            if _in_outer_border_margin("x", cl["coord"], cl["min_span"], cl["max_span"], bounds, opts.border_margin_ratio):
                continue
            x_idx += 1
            coord_m = None
            if pixels_per_meter is not None and pixels_per_meter > 1e-6 and origin_px is not None:
                coord_m = round((cl["coord"] - origin_px.x_px) / pixels_per_meter, 4)
            elif calibration is not None:
                coord_m, _ = px_to_plan_m(cl["coord"], cl["min_span"], calibration)
            grids.append(
                GridCandidate(
                    id=_new_id("grid"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    axis="x",
                    label=str(x_idx),
                    x1_px=round(cl["coord"], 2),
                    y1_px=round(cl["min_span"], 2),
                    x2_px=round(cl["coord"], 2),
                    y2_px=round(cl["max_span"], 2),
                    coord_px=round(cl["coord"], 2),
                    coord_m=coord_m,
                    source="raster",
                    confidence=0.72,
                    status=ReviewStatus.PENDING,
                )
            )

        y_idx = 0
        for cl in sorted(horiz_clusters, key=lambda c: -c["coord"]):
            if not _cluster_qualifies_as_grid(cl, min_h_span, opts.merge_dashed_segments):
                continue
            if _in_outer_border_margin("y", cl["coord"], cl["min_span"], cl["max_span"], bounds, opts.border_margin_ratio):
                continue
            label = _index_to_letters(y_idx)
            y_idx += 1
            coord_m = None
            if pixels_per_meter is not None and pixels_per_meter > 1e-6 and origin_px is not None:
                coord_m = round((origin_px.y_px - cl["coord"]) / pixels_per_meter, 4)
            elif calibration is not None:
                _, coord_m = px_to_plan_m(cl["min_span"], cl["coord"], calibration)
            grids.append(
                GridCandidate(
                    id=_new_id("grid"),
                    page_number=page_info.page_number,
                    region_id=region_id,
                    axis="y",
                    label=label,
                    x1_px=round(cl["min_span"], 2),
                    y1_px=round(cl["coord"], 2),
                    x2_px=round(cl["max_span"], 2),
                    y2_px=round(cl["coord"], 2),
                    coord_px=round(cl["coord"], 2),
                    coord_m=coord_m,
                    source="raster",
                    confidence=0.72,
                    status=ReviewStatus.PENDING,
                )
            )

    snap_grids = grids if opts.detect_grids and grids else (existing_grids or [])
    columns: list[ColumnCandidate] = []
    if opts.detect_columns:
        columns = detect_shaded_hatched_columns(
            pdf_path=None,
            png_path=png_path,
            page_info=page_info,
            calibration=calibration,
            options=opts,
            region=region,
            grids=snap_grids,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            use_vector=False,
            exclude_regions=exclude_regions,
        )

    if not opts.detect_grids and opts.detect_columns:
        notice = (
            f"Raster shaded/hatched column scan ({opts.column_fill_mode}) found "
            f"{len(columns)} column candidate(s); existing grids preserved."
        )
    else:
        notice = (
            f"OpenCV raster extraction found {len(grids)} grid line(s) and {len(columns)} column candidate(s). "
            "Raster detections are approximate and require engineer verification."
        )
    return DetectionOutput(
        method_used="raster",
        grids=grids,
        columns=columns,
        diagnostics={
            "method": "raster",
            "grids_detected": len(grids),
            "columns_detected": len(columns),
            "beams_detected": 0,
            "chb_walls_detected": 0,
            "page_skew_deg": page_info.skew_deg,
            "calibration_ppm": pixels_per_meter or (calibration.pixels_per_meter if calibration else None),
        },
        notice=notice,
    )


def probe_columns_at_grid_intersections(
    pdf_path: Path,
    png_path: Path,
    page_info: PageInfo,
    target_region: PlanRegion,
    target_grids: list[GridCandidate],
    calibration: ScaleCalibration | None = None,
) -> list[ColumnCandidate]:
    """
    Intersection-gated shaded/hatched column probing inside `target_region` using propagated master grid lines.
    Only keeps candidate columns near (x_grid, y_grid) intersections inside `target_region`.
    """
    x_grids = [g for g in target_grids if g.axis == "x"]
    y_grids = [g for g in target_grids if g.axis == "y"]
    if not x_grids or not y_grids:
        return []

    probe_opts = ExtractionOptions(
        detect_grids=False,
        detect_columns=True,
        require_near_grid=True,
        snap_columns_to_grids=False,
    )
    detected = detect_shaded_hatched_columns(
        pdf_path=pdf_path if page_info.classification in ("vector", "hybrid") else None,
        png_path=png_path,
        page_info=page_info,
        calibration=calibration,
        options=probe_opts,
        region=target_region,
        grids=target_grids,
        use_vector=page_info.classification in ("vector", "hybrid"),
    )

    bx0, by0, bx1, by1 = _region_bounds(page_info, target_region)
    probed: list[ColumnCandidate] = []
    matched_intersections: set[tuple[str, str]] = set()

    for col in detected:
        if not (bx0 <= col.x_px <= bx1 and by0 <= col.y_px <= by1):
            continue
        tol = max(max(col.width_px, col.height_px) * 1.15, probe_opts.column_probe_radius_px)
        best_pair = None
        best_dist = float("inf")
        for gx in x_grids:
            for gy in y_grids:
                d = hypot(col.x_px - gx.coord_px, col.y_px - gy.coord_px)
                if d <= tol and d < best_dist:
                    best_dist = d
                    best_pair = (gx, gy)
        if best_pair is None:
            continue

        gx, gy = best_pair
        key = (gy.label, gx.label)
        if key in matched_intersections:
            continue
        matched_intersections.add(key)

        x_m = gx.coord_m if gx.coord_m is not None else col.x_m
        y_m = gy.coord_m if gy.coord_m is not None else col.y_m
        probed.append(
            ColumnCandidate(
                id=_new_id("col"),
                page_number=page_info.page_number,
                region_id=target_region.region_id,
                column_id=f"C{len(probed) + 1}",
                grid=_format_grid_ref(gx.label, gy.label),
                x_px=col.x_px,
                y_px=col.y_px,
                width_px=col.width_px,
                height_px=col.height_px,
                x_m=x_m,
                y_m=y_m,
                width_mm=col.width_mm,
                depth_mm=col.depth_mm,
                source=col.source,
                confidence=max(col.confidence, 0.88),
                status=ReviewStatus.PENDING,
                notes=f"Intersection-probed in {target_region.name}",
            )
        )

    return probed


def _parse_signed_number(sign_raw: str | None, mag_raw: str) -> float | None:
    try:
        mag = float(mag_raw.replace(" ", ""))
    except ValueError:
        return None
    if sign_raw == "-":
        return -mag
    return mag


def _parse_elevation_m(text: str) -> float | None:
    norm_text = re.sub(r"([+\-\u00b1]\s*\d+),(\d{1,3})(?!\d)", r"\1.\2", text)
    upper = norm_text.upper()
    # Exclude architectural scale callouts like "SCALE: 1:100M" or "1:45M"
    if "SCALE" in upper or re.search(r"\b1\s*:\s*\d+", upper):
        return None
    m = ELEV_VALUE_RE.search(norm_text)
    if m:
        return _parse_signed_number(m.group(1), m.group(2))
    m2 = ELEV_PREFIX_ONLY_RE.search(norm_text)
    if m2:
        return _parse_signed_number(m2.group(1), m2.group(2))
    m3 = BARE_SIGNED_ELEV_RE.search(norm_text)
    if m3:
        val = _parse_signed_number(m3.group(1), m3.group(2))
        if val is not None and abs(val) <= 150.0:
            return val
    return None


def _is_excluded_non_floor_datum(upper_text: str) -> bool:
    return any(ex in upper_text for ex in NON_FLOOR_DATUM_EXCLUDE)


def _is_structural_floor_label(upper_text: str) -> bool:
    if _is_excluded_non_floor_datum(upper_text):
        return False
    if any(kw in upper_text for kw in STRUCTURAL_FLOOR_KEYWORDS):
        return True
    if _SHORT_FLOOR_ABBR_RE.search(upper_text):
        return True
    return bool(NTH_FLOOR_RE.search(upper_text))


def _normalize_level_tag(name: str) -> str:
    upper = re.sub(r"\s+", " ", name.upper()).strip()
    m = LEVEL_TAG_RE.search(upper)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return upper


def _canonical_floor_key(name: str) -> str:
    tag = _normalize_level_tag(name)
    tag = re.sub(r"\s+LINE$", "", tag).strip()
    aliases = {
        "GF": "GROUND FLOOR",
        "GFL": "GROUND FLOOR",
        "GROUND FLR": "GROUND FLOOR",
        "FIRST FLOOR": "1ST FLOOR",
        "1ST FLR": "1ST FLOOR",
        "1FL": "1ST FLOOR",
        "1F": "1ST FLOOR",
        "SECOND FLOOR": "2ND FLOOR",
        "2ND FLR": "2ND FLOOR",
        "2FL": "2ND FLOOR",
        "2F": "2ND FLOOR",
        "THIRD FLOOR": "3RD FLOOR",
        "3RD FLR": "3RD FLOOR",
        "3FL": "3RD FLOOR",
        "3F": "3RD FLOOR",
        "FOURTH FLOOR": "4TH FLOOR",
        "4TH FLR": "4TH FLOOR",
        "4FL": "4TH FLOOR",
        "4F": "4TH FLOOR",
        "FIFTH FLOOR": "5TH FLOOR",
        "5TH FLR": "5TH FLOOR",
        "5FL": "5TH FLOOR",
        "5F": "5TH FLOOR",
        "SIXTH FLOOR": "6TH FLOOR",
        "6TH FLR": "6TH FLOOR",
        "6FL": "6TH FLOOR",
        "6F": "6TH FLOOR",
        "RB": "ROOF BEAM",
        "RBL": "ROOF BEAM",
        "TOP OF ROOF BEAM": "ROOF BEAM",
        "TOP OF SLAB": "TOS",
    }
    return aliases.get(tag, tag)


def _normalize_glyph_patch(binary_patch: np.ndarray, out_h: int = 28, out_w: int = 22) -> tuple[np.ndarray, float]:
    """Center-pad a binary glyph crop preserving aspect ratio and L2-normalize after soft blur."""
    ys, xs = np.where(binary_patch > 0)
    if len(xs) == 0 or len(ys) == 0:
        return np.zeros((out_h * out_w,), dtype=np.float32), 1.0
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    tight = (binary_patch[y0:y1, x0:x1] > 0).astype(np.float32)
    h, w = tight.shape[:2]
    aspect = float(w) / max(float(h), 1.0)
    pad = 2
    avail_h = max(out_h - 2 * pad, 4)
    avail_w = max(out_w - 2 * pad, 4)
    scale = min(avail_h / max(float(h), 1.0), avail_w / max(float(w), 1.0))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    resized = cv2.resize(tight, (nw, nh), interpolation=interp)
    canvas = np.zeros((out_h, out_w), dtype=np.float32)
    oy = (out_h - nh) // 2
    ox = (out_w - nw) // 2
    canvas[oy : oy + nh, ox : ox + nw] = resized
    blurred = cv2.GaussianBlur(canvas, (3, 3), sigmaX=0.75, sigmaY=0.75)
    vec = blurred.reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-6:
        vec = vec / norm
    return vec.astype(np.float32), aspect


@lru_cache(maxsize=1)
def _hershey_template_bank() -> dict[str, list[tuple[np.ndarray, float]]]:
    """Render cached normalized glyph templates across OpenCV Hershey stroke fonts (matches SHX paths)."""
    alphabet = "0123456789.+ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    font_specs = [
        (cv2.FONT_HERSHEY_SIMPLEX, 1.4, 2),
        (cv2.FONT_HERSHEY_SIMPLEX, 1.4, 1),
        (cv2.FONT_HERSHEY_PLAIN, 2.2, 2),
        (cv2.FONT_HERSHEY_DUPLEX, 1.3, 1),
    ]
    bank: dict[str, list[tuple[np.ndarray, float]]] = {}
    for ch in alphabet:
        entries: list[tuple[np.ndarray, float]] = []
        for font, fscale, thick in font_specs:
            canvas = np.zeros((72, 72), dtype=np.uint8)
            cv2.putText(canvas, ch, (14, 54), font, fscale, 255, thick, cv2.LINE_AA)
            vec, ar = _normalize_glyph_patch((canvas > 90).astype(np.uint8) * 255)
            entries.append((vec, ar))
        bank[ch] = entries
    return bank


def _score_glyph_candidates(
    vec: np.ndarray,
    aspect: float,
    allowed_chars: str,
) -> list[tuple[float, str]]:
    bank = _hershey_template_bank()
    scored: list[tuple[float, str]] = []
    for ch in allowed_chars:
        templates = bank.get(ch)
        if not templates:
            continue
        best = max(
            float(np.dot(vec, tmpl_vec)) - 0.20 * abs(aspect - tmpl_ar)
            for tmpl_vec, tmpl_ar in templates
        )
        scored.append((best, ch))
    scored.sort(key=lambda item: -item[0])
    return scored


def _strip_datum_lines_from_binary(
    bin_mask: np.ndarray,
    strip_dy: float | None,
) -> np.ndarray:
    """Erase long horizontal/vertical extension lines and horizontal datum dashes while keeping glyph strokes."""
    cleaned = bin_mask.copy()
    sh, sw = cleaned.shape[:2]
    # Subtract very long solid horizontal lines (> 1/5 of strip width and >= 40 px)
    hk = max(40, sw // 5)
    h_lines = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((1, hk), dtype=np.uint8))
    cleaned = cv2.subtract(cleaned, h_lines)
    # Subtract full-height vertical grid/border lines
    vk = max(36, int(sh * 0.72))
    v_lines = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((vk, 1), dtype=np.uint8))
    cleaned = cv2.subtract(cleaned, v_lines)

    # Subtract shorter dashed datum segments lying directly along strip_dy
    if strip_dy is not None:
        num, labels, stats, _ = cv2.connectedComponentsWithStats((cleaned > 0).astype(np.uint8))
        for cid in range(1, num):
            x, y, w, h, _area = [int(v) for v in stats[cid]]
            cy = y + 0.5 * h
            if h <= 6 and w >= max(16, int(h * 3.5)) and abs(cy - strip_dy) <= 6.0:
                cleaned[labels == cid] = 0
    return cleaned


_PH_DATUM_LABEL_VOCAB = ("NGL", "GF", "GFL", "1F", "2F", "3F", "4F", "5F", "6F", "RB", "RBL", "APEX", "FFL", "TOS")


def _decode_glyph_strip_row(
    boxes: list[dict],
    bin_mask: np.ndarray,
) -> tuple[str, float]:
    """Decode one horizontal row of glyph connected components into a CAD datum/elevation string."""
    if not boxes:
        return "", 0.0
    heights = sorted(b["h"] for b in boxes if b["h"] >= 8)
    ref_h = float(heights[int(0.75 * (len(heights) - 1))]) if heights else max(float(max(b["h"] for b in boxes)), 14.0)
    top_row_y = min(b["y"] for b in boxes)
    bot_row_y = max(b["y"] + b["h"] for b in boxes)
    mid_row_y = 0.5 * (top_row_y + bot_row_y)

    # Merge vertically stacked '+' over '-' into '±'
    boxes_sorted = sorted(boxes, key=lambda b: (b["x"], b["y"]))
    merged: list[dict] = []
    used: set[int] = set()
    for i, a in enumerate(boxes_sorted):
        if i in used:
            continue
        best_j: int | None = None
        for j in range(i + 1, len(boxes_sorted)):
            if j in used:
                continue
            b = boxes_sorted[j]
            if b["x"] > a["x"] + a["w"] + 4:
                break
            ox = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
            min_w = max(min(a["w"], b["w"]), 1)
            if ox / min_w < 0.30 and abs((a["x"] + 0.5 * a["w"]) - (b["x"] + 0.5 * b["w"])) > ref_h * 0.25:
                continue
            upper, lower = (a, b) if a["y"] <= b["y"] else (b, a)
            vgap = lower["y"] - (upper["y"] + upper["h"])
            if (
                -3.0 <= vgap <= ref_h * 0.35
                and lower["h"] <= ref_h * 0.30
                and lower["w"] >= ref_h * 0.25
                and 0.30 * ref_h <= upper["h"] <= ref_h * 0.90
                and 0.35 <= (upper["w"] / max(upper["h"], 1.0)) <= 1.65
            ):
                best_j = j
                break
        if best_j is not None:
            b = boxes_sorted[best_j]
            used.add(i)
            used.add(best_j)
            x0 = min(a["x"], b["x"])
            y0 = min(a["y"], b["y"])
            x1 = max(a["x"] + a["w"], b["x"] + b["w"])
            y1 = max(a["y"] + a["h"], b["y"] + b["h"])
            merged.append({"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0, "forced": "±", "score": 0.90})
        else:
            used.add(i)
            merged.append(dict(a))

    merged.sort(key=lambda b: b["x"])
    normal_ws = sorted(
        b["w"]
        for b in merged
        if b["h"] >= ref_h * 0.50 and 0.35 <= (b["w"] / max(float(b["h"]), 1.0)) <= 1.15
    )
    norm_med_w = float(normal_ws[len(normal_ws) // 2]) if normal_ws else ref_h * 0.72
    split_thresh = max(ref_h * 1.25, norm_med_w * 1.48)

    def _split_wide_touching_box(box: dict, depth: int = 0) -> list[dict]:
        if depth >= 2 or "forced" in box or box["h"] < ref_h * 0.55 or box["w"] < split_thresh:
            return [box]
        bw_loc = int(box["w"])
        bh_loc = int(box["h"])
        patch = (bin_mask[box["y"] : box["y"] + bh_loc, box["x"] : box["x"] + bw_loc] > 0).astype(np.float32)
        c_lo = max(2, int(round(bw_loc * 0.25)))
        c_hi = min(bw_loc - 2, int(round(bw_loc * 0.75)))
        if c_hi <= c_lo:
            return [box]
        col_sum = patch.sum(axis=0)
        mid_c = 0.5 * bw_loc
        best_c = min(range(c_lo, c_hi + 1), key=lambda c: (float(col_sum[c]), abs(c - mid_c)))
        if best_c <= 2 or bw_loc - best_c <= 2:
            return [box]
        left_b = {"x": box["x"], "y": box["y"], "w": best_c, "h": bh_loc}
        right_b = {"x": box["x"] + best_c, "y": box["y"], "w": bw_loc - best_c, "h": bh_loc}
        out: list[dict] = []
        for sub in (left_b, right_b):
            if sub["w"] >= split_thresh and len(out) < 2:
                out.extend(_split_wide_touching_box(sub, depth + 1))
            else:
                out.append(sub)
        return out[:3]

    split_merged: list[dict] = []
    for mb in merged:
        split_merged.extend(_split_wide_touching_box(mb))
    merged = split_merged
    merged.sort(key=lambda b: b["x"])

    # Split words by horizontal spacing
    widths = sorted(b["w"] for b in merged if b["h"] >= ref_h * 0.45)
    med_w = float(widths[len(widths) // 2]) if widths else ref_h * 0.65
    gap_thresh = max(ref_h * 0.30, med_w * 0.48, 4.0)
    words_boxes: list[list[dict]] = [[merged[0]]]
    for b in merged[1:]:
        prev = words_boxes[-1][-1]
        if (b["x"] - (prev["x"] + prev["w"])) > gap_thresh:
            words_boxes.append([b])
        else:
            words_boxes[-1].append(b)

    def _classify_punct_or_glyph(b: dict, allow_chars: str) -> list[tuple[float, str]]:
        if "forced" in b:
            return [(float(b.get("score", 0.90)), str(b["forced"]))]
        w, h, cy = b["w"], b["h"], b["y"] + 0.5 * b["h"]
        # Tiny baseline dot '.'
        if "." in allow_chars and h <= ref_h * 0.34 and w <= ref_h * 0.36 and cy >= mid_row_y - ref_h * 0.08:
            return [(0.92, ".")]
        # Horizontal dash '-'
        if "-" in allow_chars and h <= ref_h * 0.28 and w >= max(4, int(h * 1.6)) and w <= ref_h * 1.05:
            return [(0.90, "-")]
        patch = bin_mask[b["y"] : b["y"] + h, b["x"] : b["x"] + w]
        vec, ar = _normalize_glyph_patch(patch)
        return _score_glyph_candidates(vec, ar, allow_chars)

    decoded_words: list[str] = []
    all_scores: list[float] = []
    for w_idx, wboxes in enumerate(words_boxes):
        # Determine whether word contains a sign/decimal -> elevation number, else prefix label or split at sign
        w_text_chars: list[str] = []
        numeric_mode = False
        # Peek if this word looks purely numeric (e.g. starts with '+'/'-'/'±' or contains a baseline dot)
        first_cands = _classify_punct_or_glyph(wboxes[0], "0123456789.+ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        has_dot = any(
            b["h"] <= ref_h * 0.34 and b["w"] <= ref_h * 0.36 and (b["y"] + 0.5 * b["h"]) >= mid_row_y - ref_h * 0.08
            for b in wboxes
        )
        if ("forced" in wboxes[0]) or (first_cands and first_cands[0][1] in ("+", "-")) or (has_dot and w_idx > 0):
            numeric_mode = True

        prefix_cand_lists: list[list[tuple[float, str]]] = []
        prefix_idx_end = 0
        for g_idx, b in enumerate(wboxes):
            if numeric_mode:
                allow_num = "0123456789.+M" if (g_idx == len(wboxes) - 1 and g_idx >= 2) else "0123456789.+"
                cands = _classify_punct_or_glyph(b, allow_num)
                if cands:
                    all_scores.append(cands[0][0])
                    w_text_chars.append(cands[0][1])
                continue
            # Not yet in numeric mode: check if this glyph is '+', '-', or '±'
            if "forced" in b:
                numeric_mode = True
                all_scores.append(0.90)
                w_text_chars.append("±")
                continue
            probe_sign = _classify_punct_or_glyph(b, "+-")
            probe_alnum = _classify_punct_or_glyph(b, "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            top_sign = probe_sign[0][0] if probe_sign else -1.0
            top_alnum = probe_alnum[0][0] if probe_alnum else -1.0
            if top_sign > 0.58 and top_sign >= top_alnum - 0.03:
                numeric_mode = True
                all_scores.append(top_sign)
                w_text_chars.append(probe_sign[0][1])
                continue
            cands = _classify_punct_or_glyph(b, "0123456789.ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            prefix_cand_lists.append(cands)
            prefix_idx_end = g_idx + 1
            if cands:
                all_scores.append(cands[0][0])
                w_text_chars.append(cands[0][1])

        word_str = "".join(w_text_chars)
        # Disambiguate short prefix tokens against standard PH floor/datum labels using per-glyph scores
        if prefix_cand_lists and 2 <= prefix_idx_end <= 4 and not has_dot:
            raw_prefix = word_str[:prefix_idx_end]
            suffix = word_str[prefix_idx_end:]
            matching_vocab = [v for v in _PH_DATUM_LABEL_VOCAB if len(v) == len(raw_prefix)]
            if matching_vocab:
                best_vocab = raw_prefix
                best_sum = sum(cl[0][0] for cl in prefix_cand_lists if cl)
                raw_sum = best_sum
                for cand_tok in matching_vocab:
                    score_map_sum = 0.0
                    valid = True
                    for c_i, target_ch in enumerate(cand_tok):
                        match_sc = next((sc for sc, ch in prefix_cand_lists[c_i] if ch == target_ch), None)
                        if match_sc is None:
                            valid = False
                            break
                        score_map_sum += match_sc
                    if valid and score_map_sum > best_sum - 0.08 * len(cand_tok):
                        # Prefer canonical PH floor vocab token when within tiny stroke-tie tolerance
                        if score_map_sum >= raw_sum - 0.06 * len(cand_tok) and cand_tok != raw_prefix:
                            best_vocab = cand_tok
                            best_sum = score_map_sum
                if raw_prefix in _PH_DATUM_LABEL_VOCAB:
                    best_vocab = raw_prefix
                word_str = best_vocab + suffix

        decoded_words.append(word_str)

    if not decoded_words or not all_scores:
        return "", 0.0
    mean_score = sum(all_scores) / max(len(all_scores), 1)
    return " ".join(decoded_words).strip(), float(mean_score)


_CLEAN_ELEV_ONLY_RE = re.compile(
    r"^\s*(?:(?:EL\.?|ELEV\.?|FFL\.?)\s*)?(?:\+-|[+\-\u00b1])\s*\d+(?:[.,]\d{1,3})?\s*(?:m|M|mts?\.?|meters?)?\s*$",
    re.IGNORECASE,
)


def _has_balustrade_ocr_noise(text: str) -> bool:
    tokens = text.split()
    if len(tokens) >= 4:
        noise_toks = sum(1 for tok in tokens if len(tok) == 1 and tok.upper() in ("I", "L", ".", "-", "|", "1"))
        if noise_toks >= max(3, len(tokens) // 2):
            return True
    return False


def _is_valid_datum_label_text(text: str) -> bool:
    """Return True only when OCR text carries a recognized structural or excluded datum label."""
    txt = str(text or "").strip()
    if not txt or _has_balustrade_ocr_noise(txt):
        return False
    upper_txt = txt.upper()
    return bool(
        _is_structural_floor_label(upper_txt)
        or _is_excluded_non_floor_datum(upper_txt)
    )


def _is_clean_numeric_elevation_token(text: str) -> bool:
    """Return True only for clean elevation-only strings (e.g. '+6.85', 'EL. +6.85m'), never mangled 'SF +6.85 ~ oe'."""
    txt = str(text or "").strip()
    if not txt or _has_balustrade_ocr_noise(txt):
        return False
    return bool(_CLEAN_ELEV_ONLY_RE.match(txt) and _parse_elevation_m(txt) is not None)


def _is_relevant_datum_ocr_text(text: str) -> bool:
    txt = str(text or "").strip()
    if not txt or _has_balustrade_ocr_noise(txt):
        return False
    return bool(_is_valid_datum_label_text(txt) or _is_clean_numeric_elevation_token(txt))


_MAX_PARTIAL_OCR_UNMATCHED_DATUMS = 12
_SHX_Z_FLOOR_CONFUSION_RE = re.compile(r"\bZ\s*F(?:L|LR)?\b", re.IGNORECASE)
_NUMBERED_FLOOR_ORDINAL_RE = re.compile(
    r"\b(\d{1,2})\s*(?:F\b|FL\b|FLR\b|(?:ST|ND|RD|TH)\b(?:\s*(?:F|FL|FLR|FLOOR)\b)?)"
    r"|\b(?:FLOOR|LEVEL|LVL)\s*(\d{1,2})\b",
    re.IGNORECASE,
)
_WORD_FLOOR_ORDINALS: dict[str, int] = {
    "GROUND": 1,
    "FIRST": 1,
    "SECOND": 2,
    "THIRD": 3,
    "FOURTH": 4,
    "FIFTH": 5,
    "SIXTH": 6,
    "SEVENTH": 7,
    "EIGHTH": 8,
    "NINTH": 9,
    "TENTH": 10,
}


def _extract_floor_ordinal(text: str) -> int | None:
    """Extract 1-based vertical floor ordinal (GF/1F=1, 2F=2, 3F=3, ...) or None for non-numbered levels."""
    upper = re.sub(r"\s+", " ", str(text or "")).strip().upper()
    if not upper or _is_excluded_non_floor_datum(upper):
        return None
    if re.search(r"\b(?:BASEMENT|SUB-?BASEMENT|MEZZANINE|MEZZ|MZ)\b", upper):
        return None
    if re.search(r"\b(?:GF|GFL|GROUND\s*(?:FLOOR|FLR|FL|LEVEL)?)\b", upper):
        return 1
    m = _NUMBERED_FLOOR_ORDINAL_RE.search(upper)
    if m:
        raw = m.group(1) or m.group(2)
        if raw is not None:
            val = int(raw)
            if 1 <= val <= 99:
                return val
    for word, val in _WORD_FLOOR_ORDINALS.items():
        if re.search(rf"\b{word}\s+(?:FLOOR|FLR|FL|LEVEL)\b", upper):
            return val
    return None


def _floor_monotonicity_score(ordinal: int | None, prev_ord: int | None, next_ord: int | None) -> int:
    """Score how well a floor ordinal fits its adjacent lower (prev_ord) and upper (next_ord) floors."""
    if ordinal is None:
        return -3
    score = 0
    if prev_ord is not None:
        if ordinal == prev_ord + 1:
            score += 2
        elif ordinal > prev_ord:
            score += 1
        else:
            score -= 2
    if next_ord is not None:
        if next_ord == ordinal + 1:
            score += 2
        elif next_ord > ordinal:
            score += 1
        else:
            score -= 2
    return score


def _datum_match_tolerance(
    coord: float,
    sorted_datum_coords: list[float],
    y_match_tol: float | None = None,
    *,
    max_tol: float | None = 30.0,
) -> float:
    """
    Compute sheet-scaled vertical matching tolerance for a datum line, clamped by
    0.45 * min_adj_spacing so tightly spaced datums never mask adjacent unmatched datums.
    """
    base_tol = float(y_match_tol) if y_match_tol is not None else (float(max_tol) if max_tol is not None else 30.0)
    if max_tol is not None:
        base_tol = min(base_tol, float(max_tol))
    adj_spacings = [abs(c - coord) for c in sorted_datum_coords if abs(c - coord) > 1.0]
    if adj_spacings:
        base_tol = min(base_tol, 0.45 * min(adj_spacings))
    return max(4.0, base_tol)


def _build_datum_strip_specs(
    page_info: PageInfo,
    bounds: tuple[float, float, float, float],
    datum_clusters: list[dict],
    target_coords: set[float] | None = None,
) -> list[tuple[float, float, float, float, float]]:
    """
    Build tight horizontal datum strip boxes anchored around each detected datum line Y coordinate.
    Uses overlapping left/center/right bands on wide/dual-elevation sheets so neither outer-margin
    nor center-gutter elevation labels are missed.
    """
    bx0, by0, bx1, by1 = bounds
    bw = max(bx1 - bx0, 1.0)
    bh = max(by1 - by0, 1.0)
    pad_x = max(bw * 0.08, 36.0)
    x_lo_page = max(0.0, bx0 - pad_x)
    x_hi_page = min(float(page_info.width_px), bx1 + pad_x)

    clusters_top = sorted(datum_clusters, key=lambda c: float(c["coord"]))
    band_up_def = max(24.0, bh * 0.045)
    band_down_def = max(14.0, bh * 0.025)

    if bw >= 480.0:
        x_ranges = [
            (x_lo_page, bx0 + bw * 0.36),
            (bx0 + bw * 0.32, bx0 + bw * 0.68),
            (bx0 + bw * 0.64, x_hi_page),
        ]
    elif bw >= 300.0:
        x_ranges = [
            (x_lo_page, bx0 + bw * 0.54),
            (bx0 + bw * 0.46, x_hi_page),
        ]
    else:
        x_ranges = [(x_lo_page, x_hi_page)]

    specs: list[tuple[float, float, float, float, float]] = []
    for idx, cl in enumerate(clusters_top):
        dy = float(cl["coord"])
        if target_coords is not None and not any(abs(dy - tc) <= 1.0 for tc in target_coords):
            continue
        d_above = (dy - float(clusters_top[idx - 1]["coord"])) if idx > 0 else None
        d_below = (float(clusters_top[idx + 1]["coord"]) - dy) if idx + 1 < len(clusters_top) else None
        # When an adjacent datum line sits close (< 75 px), keep the strip tightly anchored above dy
        # so labels sitting just above the lower datum line never bleed into the upper datum's strip.
        if d_above is not None and d_above < 75.0:
            y0 = max(by0 - 12.0, float(clusters_top[idx - 1]["coord"]) + max(2.0, 0.12 * d_above))
        else:
            y0 = max(by0 - 12.0, dy - band_up_def)
        if d_below is not None and d_below < 75.0:
            y1 = min(by1 + 12.0, dy + min(band_down_def, max(4.0, 0.16 * d_below)))
        else:
            y1 = min(by1 + 12.0, dy + band_down_def)
        if (y1 - y0) < 12.0:
            y0 = max(0.0, dy - 10.0)
            y1 = min(float(page_info.height_px), dy + 6.0)
        if (y1 - y0) < 10.0:
            continue
        for sx0, sx1 in x_ranges:
            if (sx1 - sx0) >= 20.0:
                specs.append((sx0, y0, sx1, y1, dy))
    return specs


def _extract_isolated_text_clusters_from_strip(
    strip_gray: np.ndarray,
    strip_dy: float | None,
) -> tuple[np.ndarray, list[list[dict]]]:
    """
    Binarize a high-DPI datum strip, strip horizontal/vertical drawing & datum lines,
    and isolate compact horizontal text clusters separated from adjacent building geometry.
    """
    bin_raw = (strip_gray < 195).astype(np.uint8) * 255
    if int(np.count_nonzero(bin_raw)) < 20:
        bin_raw = (strip_gray < 220).astype(np.uint8) * 255
    clean_bin = _strip_datum_lines_from_binary(bin_raw, strip_dy)
    num, _labels, stats, _ = cv2.connectedComponentsWithStats((clean_bin > 0).astype(np.uint8))
    if num <= 1:
        return clean_bin, []

    sh, sw = clean_bin.shape[:2]
    comp_boxes: list[dict] = []
    for cid in range(1, num):
        cx_b, cy_b, cw_b, ch_b, carea = [int(v) for v in stats[cid]]
        if carea < 4:
            continue
        # Reject full-height wall/window geometry and long thin horizontal line fragments
        if ch_b > sh * 0.88 and cw_b > ch_b * 2.0:
            continue
        if cw_b > max(48, int(sh * 0.85)) and ch_b <= 6:
            continue
        if cw_b > max(120, int(sh * 2.5)) and ch_b > max(40, int(sh * 0.65)):
            continue
        comp_boxes.append({"x": cx_b, "y": cy_b, "w": cw_b, "h": ch_b})
    if len(comp_boxes) < 2:
        return clean_bin, []

    # Estimate typical glyph height from character-sized components (avoiding tall facade mullions)
    char_hs = sorted(b["h"] for b in comp_boxes if 6 <= b["h"] <= min(72, int(sh * 0.78)))
    if not char_hs:
        char_hs = sorted(b["h"] for b in comp_boxes if b["h"] >= 6)
    med_h = float(char_hs[len(char_hs) // 2]) if char_hs else 16.0
    row_y_tol = max(8.0, 0.58 * med_h)

    comp_boxes.sort(key=lambda b: b["y"] + 0.5 * b["h"])
    rows: list[list[dict]] = []
    for b in comp_boxes:
        bcy = b["y"] + 0.5 * b["h"]
        placed = False
        for row in rows:
            rcy = sum(r["y"] + 0.5 * r["h"] for r in row) / len(row)
            if abs(bcy - rcy) <= row_y_tol:
                row.append(b)
                placed = True
                break
        if not placed:
            rows.append([b])

    # Split each horizontal row into compact X-clusters so margin labels are never merged
    # with building windows, mullions, or railings lying on the same horizontal band.
    clusters: list[list[dict]] = []
    for row in rows:
        if len(row) < 2:
            continue
        row_hs = sorted(b["h"] for b in row if 6 <= b["h"] <= min(72, int(sh * 0.78)))
        row_h = float(row_hs[len(row_hs) // 2]) if row_hs else med_h
        x_gap_limit = max(row_h * 3.2, 36.0)
        row_sorted = sorted(row, key=lambda b: b["x"])
        cur_cluster: list[dict] = [row_sorted[0]]
        cur_right = row_sorted[0]["x"] + row_sorted[0]["w"]
        for b in row_sorted[1:]:
            if (b["x"] - cur_right) > x_gap_limit:
                if len(cur_cluster) >= 2:
                    clusters.append(cur_cluster)
                cur_cluster = [b]
                cur_right = b["x"] + b["w"]
            else:
                cur_cluster.append(b)
                cur_right = max(cur_right, b["x"] + b["w"])
        if len(cur_cluster) >= 2:
            clusters.append(cur_cluster)

    return clean_bin, clusters


def _prepare_tesseract_cluster_image(
    clean_bin: np.ndarray,
    cluster_boxes: list[dict],
    dilate_px: int = 0,
) -> np.ndarray | None:
    """
    Tight-crop a cleaned text cluster, upscale to Tesseract's optimal glyph height (~48-64 px),
    binarize cleanly to black-on-white, and add white quiet-zone padding.
    """
    if not cluster_boxes:
        return None
    sh, sw = clean_bin.shape[:2]
    x0 = max(0, min(b["x"] for b in cluster_boxes) - 2)
    y0 = max(0, min(b["y"] for b in cluster_boxes) - 2)
    x1 = min(sw, max(b["x"] + b["w"] for b in cluster_boxes) + 2)
    y1 = min(sh, max(b["y"] + b["h"] for b in cluster_boxes) + 2)
    if (x1 - x0) < 4 or (y1 - y0) < 4:
        return None
    crop = clean_bin[y0:y1, x0:x1]
    ch = max(y1 - y0, 1)
    # Upscale small 6-8 pt CAD text (~14-24 px at 300 DPI) by 2.5x-4x so Tesseract reads crisp glyphs
    scale = min(4.0, max(2.0, 56.0 / float(ch))) if ch < 44 else 1.5
    up = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    _, up_bin = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if dilate_px > 0:
        kernel = np.ones((dilate_px + 1, dilate_px + 1), dtype=np.uint8)
        up_bin = cv2.dilate(up_bin, kernel, iterations=1)
    # Tesseract expects dark text on white background with generous quiet-zone margin
    black_on_white = cv2.bitwise_not(up_bin)
    pad = 20
    return cv2.copyMakeBorder(
        black_on_white,
        pad,
        pad,
        pad,
        pad,
        cv2.BORDER_CONSTANT,
        value=255,
    )


def _safe_float(mapping: dict, key: str, default: float) -> float:
    val = mapping.get(key)
    return float(val) if val is not None else default


def _ocr_box_iou(a: dict, b: dict) -> float:
    ax0 = _safe_float(a, "x0", 0.0)
    ay0 = _safe_float(a, "y0", 0.0)
    ax1 = _safe_float(a, "x1", 0.0)
    ay1 = _safe_float(a, "y1", 0.0)
    bx0 = _safe_float(b, "x0", 0.0)
    by0 = _safe_float(b, "y0", 0.0)
    bx1 = _safe_float(b, "x1", 0.0)
    by1 = _safe_float(b, "y1", 0.0)
    if ax1 <= ax0 or ay1 <= ay0 or bx1 <= bx0 or by1 <= by0:
        return 0.0
    ix0 = max(ax0, bx0)
    iy0 = max(ay0, by0)
    ix1 = min(ax1, bx1)
    iy1 = min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return (inter / union) if union > 0.0 else 0.0


def _dedupe_ocr_lines(lines: list[dict]) -> list[dict]:
    """
    Deduplicate overlapping OCR detections from adjacent horizontal bands,
    spatially suppressing lower-confidence conflicting reads by IoU or center proximity.
    """
    if len(lines) <= 1:
        return list(lines)

    ranked = sorted(
        enumerate(lines),
        key=lambda pair: (
            0 if _is_valid_datum_label_text(str(pair[1].get("upper", pair[1].get("text", "")))) else 1,
            -_safe_float(pair[1], "confidence", 0.5),
            pair[0],
        ),
    )
    kept: list[tuple[int, dict]] = []
    for orig_idx, item in ranked:
        txt_key = re.sub(r"\s+", " ", str(item.get("upper", item.get("text", "")))).strip().upper()
        cx = _safe_float(item, "cx", 0.0)
        cy = _safe_float(item, "cy", 0.0)
        suppressed = False
        for _ex_idx, existing in kept:
            ex_key = re.sub(r"\s+", " ", str(existing.get("upper", existing.get("text", "")))).strip().upper()
            dx = abs(_safe_float(existing, "cx", 0.0) - cx)
            dy = abs(_safe_float(existing, "cy", 0.0) - cy)
            if ex_key == txt_key and dx <= 28.0 and dy <= 16.0:
                suppressed = True
                break
            if _ocr_box_iou(existing, item) >= 0.35 or (dx <= 18.0 and dy <= 12.0):
                suppressed = True
                break
        if not suppressed:
            kept.append((orig_idx, item))
    kept.sort(key=lambda pair: pair[0])
    return [item for _idx, item in kept]


def _recognize_datum_strips_zero_dep(
    pdf_path: Path,
    png_path: Path,
    page_info: PageInfo,
    bounds: tuple[float, float, float, float],
    datum_clusters: list[dict],
    target_coords: set[float] | None = None,
) -> list[dict]:
    """
    Zero-dependency stroked SHX / vector-path recognizer over tight horizontal strips
    anchored to each detected datum line Y coordinate.
    """
    if not datum_clusters:
        return []
    strip_specs = _build_datum_strip_specs(
        page_info,
        bounds,
        datum_clusters,
        target_coords=target_coords,
    )
    if not strip_specs:
        return []

    page_gray: np.ndarray | None = None
    doc: pymupdf.Document | None = None
    page: pymupdf.Page | None = None
    page_skew = float(getattr(page_info, "skew_deg", 0.0) or 0.0)
    use_deskewed_raster = abs(page_skew) > 0.2 and png_path.exists()
    if use_deskewed_raster:
        page_gray = _load_deskewed_page_image(png_path, page_skew, grayscale=True)
    elif pdf_path.is_file():
        doc = pymupdf.open(str(pdf_path))
        if 1 <= page_info.page_number <= len(doc):
            page = doc[page_info.page_number - 1]
    elif png_path.exists():
        page_gray = cv2.imread(str(png_path), cv2.IMREAD_GRAYSCALE)

    results: list[dict] = []
    try:
        for sx0, y0, sx1, y1, dy in strip_specs:
            strip_gray: np.ndarray | None = None
            scale_x = 1.0
            scale_y = 1.0
            if page is not None:
                pt_sx = float(page.rect.width) / max(float(page_info.width_px), 1.0)
                pt_sy = float(page.rect.height) / max(float(page_info.height_px), 1.0)
                clip = pymupdf.Rect(
                    float(page.rect.x0) + sx0 * pt_sx,
                    float(page.rect.y0) + y0 * pt_sy,
                    float(page.rect.x0) + sx1 * pt_sx,
                    float(page.rect.y0) + y1 * pt_sy,
                )
                ocr_dpi = max(300, int(page_info.dpi or 150) * 2)
                ocr_dpi = clamp_render_dpi(clip, ocr_dpi, max_mediabox_pt=None)
                pix = page.get_pixmap(clip=clip, dpi=ocr_dpi, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                strip_gray = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2GRAY) if pix.n >= 3 else arr[:, :, 0].copy()
                scale_x = float(pix.width) / max(sx1 - sx0, 1.0)
                scale_y = float(pix.height) / max(y1 - y0, 1.0)
            elif page_gray is not None:
                fh, fw = page_gray.shape[:2]
                rx0, ry0 = max(0, int(round(sx0))), max(0, int(round(y0)))
                rx1, ry1 = min(fw, int(round(sx1))), min(fh, int(round(y1)))
                if rx1 > rx0 and ry1 > ry0:
                    strip_gray = cv2.resize(page_gray[ry0:ry1, rx0:rx1], None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
                    scale_x = 2.0
                    scale_y = 2.0

            if strip_gray is None or strip_gray.size == 0 or scale_x <= 0.0 or scale_y <= 0.0:
                continue

            strip_dy = (dy - y0) * scale_y
            clean_bin, text_clusters = _extract_isolated_text_clusters_from_strip(strip_gray, strip_dy)
            for cluster_boxes in text_clusters:
                decoded_txt, mean_score = _decode_glyph_strip_row(cluster_boxes, clean_bin)
                if not decoded_txt or mean_score < 0.48 or not _is_relevant_datum_ocr_text(decoded_txt):
                    continue
                upper_txt = decoded_txt.upper()
                rx_min = sx0 + min(b["x"] for b in cluster_boxes) / scale_x
                ry_min = y0 + min(b["y"] for b in cluster_boxes) / scale_y
                rx_max = sx0 + max(b["x"] + b["w"] for b in cluster_boxes) / scale_x
                ry_max = y0 + max(b["y"] + b["h"] for b in cluster_boxes) / scale_y
                results.append(
                    {
                        "text": decoded_txt,
                        "upper": upper_txt,
                        "block_upper": upper_txt,
                        "x0": rx_min,
                        "y0": ry_min,
                        "x1": rx_max,
                        "y1": ry_max,
                        "cx": 0.5 * (rx_min + rx_max),
                        "cy": 0.5 * (ry_min + ry_max),
                        "confidence": float(mean_score),
                        "source": "ocr",
                    }
                )
    finally:
        if doc is not None:
            doc.close()
    return _dedupe_ocr_lines(results)


def _cross_verify_ocr_floor_sequence(
    ocr_lines: list[dict],
    *,
    pdf_path: Path,
    png_path: Path,
    page_info: PageInfo,
    bounds: tuple[float, float, float, float],
    datum_clusters: list[dict],
    y_match_tol: float | None = None,
    context_lines: list[dict] | None = None,
) -> list[dict]:
    """
    Vertical-sequence monotonicity check on OCR-decoded floor labels.
    Whenever a numbered floor label skips an index relative to adjacent datums
    (e.g. 2F -> 5F -> RB) or hits known SHX digit confusions (3<->5, 3<->8, 2<->Z),
    cross-verify that datum strip with _recognize_datum_strips_zero_dep() and prefer
    the monotonic label.
    """
    if not ocr_lines or not datum_clusters:
        return ocr_lines

    entries: list[dict] = []
    for idx, ln in enumerate(ocr_lines):
        upper = str(ln.get("upper", ln.get("text", ""))).upper()
        if _is_structural_floor_label(upper) or _SHX_Z_FLOOR_CONFUSION_RE.search(upper):
            entries.append({"line": ln, "is_ocr": True, "ocr_idx": idx})

    if context_lines:
        for cln in context_lines:
            upper = str(cln.get("upper", cln.get("text", ""))).upper()
            if not _is_structural_floor_label(upper):
                continue
            cx = float(cln.get("cx", 0.0))
            cy = float(cln.get("cy", 0.0))
            if any(
                abs(float(e["line"].get("cx", 0.0)) - cx) <= 28.0
                and abs(float(e["line"].get("cy", 0.0)) - cy) <= 16.0
                for e in entries
            ):
                continue
            entries.append({"line": cln, "is_ocr": False, "ocr_idx": -1})

    if not entries:
        return ocr_lines

    bw = max(float(bounds[2]) - float(bounds[0]), 1.0)
    col_gap = max(80.0, bw * 0.15)
    entries.sort(key=lambda e: float(e["line"].get("cx", 0.0)))
    columns: list[list[dict]] = [[entries[0]]]
    for e in entries[1:]:
        if float(e["line"].get("cx", 0.0)) - float(columns[-1][-1]["line"].get("cx", 0.0)) > col_gap:
            columns.append([e])
        else:
            columns[-1].append(e)

    datum_coords = [float(cl["coord"]) for cl in datum_clusters]
    near_datum_tol = max(35.0, float(y_match_tol) if y_match_tol is not None else 35.0)
    suspects: list[tuple[int, dict, int | None, int | None, int | None, bool]] = []
    suspect_coords: set[float] = set()

    for col in columns:
        col.sort(key=lambda e: -float(e["line"].get("cy", 0.0)))
        ordinals = [_extract_floor_ordinal(str(e["line"].get("upper", e["line"].get("text", "")))) for e in col]
        for i, e in enumerate(col):
            if not e["is_ocr"]:
                continue
            ln = e["line"]
            upper = str(ln.get("upper", ln.get("text", ""))).upper()
            ord_i = ordinals[i]
            prev_ord = next((ordinals[j] for j in range(i - 1, -1, -1) if ordinals[j] is not None), None)
            next_ord = next((ordinals[j] for j in range(i + 1, len(col)) if ordinals[j] is not None), None)
            has_z_confusion = bool(_SHX_Z_FLOOR_CONFUSION_RE.search(upper))
            has_skip_or_inv = (ord_i is not None) and (
                (prev_ord is not None and ord_i != prev_ord + 1)
                or (next_ord is not None and next_ord != ord_i + 1)
            )
            if not (has_z_confusion or has_skip_or_inv):
                continue
            cy = float(ln.get("cy", 0.0))
            nearest_dy = min(datum_coords, key=lambda dy: abs(dy - cy))
            if abs(nearest_dy - cy) <= near_datum_tol:
                suspect_coords.add(nearest_dy)
                suspects.append((e["ocr_idx"], ln, ord_i, prev_ord, next_ord, has_z_confusion))

    if not suspect_coords:
        return ocr_lines

    zero_dep_lines = _recognize_datum_strips_zero_dep(
        pdf_path,
        png_path,
        page_info,
        bounds,
        datum_clusters,
        target_coords=suspect_coords,
    )
    if not zero_dep_lines:
        return ocr_lines

    updated = list(ocr_lines)
    changed = False
    for ocr_idx, ln, ord_i, prev_ord, next_ord, has_z_confusion in suspects:
        cx = float(ln.get("cx", 0.0))
        cy = float(ln.get("cy", 0.0))
        zd_matches = [
            zd
            for zd in zero_dep_lines
            if _is_structural_floor_label(str(zd.get("upper", zd.get("text", ""))).upper())
            and abs(float(zd.get("cy", 0.0)) - cy) <= 24.0
            and abs(float(zd.get("cx", 0.0)) - cx) <= 60.0
        ]
        if not zd_matches:
            continue
        zd_matches.sort(key=lambda zd: (abs(float(zd.get("cx", 0.0)) - cx) + abs(float(zd.get("cy", 0.0)) - cy)))
        zd = zd_matches[0]
        zd_ord = _extract_floor_ordinal(str(zd.get("upper", zd.get("text", ""))))
        prefer_zd = False
        if has_z_confusion and zd_ord == 2:
            prefer_zd = True
        elif zd_ord is not None and zd_ord != ord_i:
            cur_score = _floor_monotonicity_score(ord_i, prev_ord, next_ord)
            zd_score = _floor_monotonicity_score(zd_ord, prev_ord, next_ord)
            if zd_score > cur_score:
                prefer_zd = True
        if prefer_zd:
            replacement = dict(zd)
            replacement["confidence"] = max(
                _safe_float(zd, "confidence", 0.5),
                _safe_float(ln, "confidence", 0.5) + 0.05,
            )
            updated[ocr_idx] = replacement
            changed = True

    return _dedupe_ocr_lines(updated) if changed else ocr_lines


def _run_optional_ocr_on_crop(
    pdf_path: Path,
    png_path: Path,
    page_info: PageInfo,
    bounds: tuple[float, float, float, float],
    datum_clusters: list[dict] | None = None,
    target_coords: set[float] | None = None,
    y_match_tol: float | None = None,
    context_lines: list[dict] | None = None,
) -> list[dict]:
    """
    Tiered high-DPI OCR fallback for stroked AutoCAD SHX / raster elevation text.
    Uses rapidocr_onnxruntime or pytesseract on line-stripped, isolated, upscaled
    datum text clusters when installed, and falls back per-cluster/per-datum to the
    zero-dependency Hershey stroke recognizer whenever OCR misses a datum line.
    """
    bx0, by0, bx1, by1 = bounds
    if (bx1 - bx0) < 20.0 or (by1 - by0) < 20.0:
        return []

    crop_specs: list[tuple[float, float, float, float, float | None]] = (
        [
            (sx0, sy0, sx1, sy1, dy)
            for sx0, sy0, sx1, sy1, dy in _build_datum_strip_specs(
                page_info,
                bounds,
                datum_clusters,
                target_coords=target_coords,
            )
        ]
        if datum_clusters
        else [(bx0, by0, bx1, by1, None)]
    )

    page_skew = float(getattr(page_info, "skew_deg", 0.0) or 0.0)
    use_deskewed_raster = abs(page_skew) > 0.2 and png_path.exists()
    deskewed_color = (
        _load_deskewed_page_image(png_path, page_skew, grayscale=False)
        if use_deskewed_raster
        else None
    )

    doc_handle: pymupdf.Document | None = None
    pdf_page_handle: pymupdf.Page | None = None
    if not use_deskewed_raster and pdf_path.is_file():
        doc_handle = pymupdf.open(str(pdf_path))
        if 1 <= page_info.page_number <= len(doc_handle):
            pdf_page_handle = doc_handle[page_info.page_number - 1]

    def _render_box(sx0: float, sy0: float, sx1: float, sy1: float) -> tuple[np.ndarray | None, float, float]:
        if deskewed_color is not None and deskewed_color.size > 0:
            fh, fw = deskewed_color.shape[:2]
            rx0, ry0 = max(0, int(round(sx0))), max(0, int(round(sy0)))
            rx1, ry1 = min(fw, int(round(sx1))), min(fh, int(round(sy1)))
            if rx1 > rx0 and ry1 > ry0:
                up = cv2.resize(
                    deskewed_color[ry0:ry1, rx0:rx1],
                    None,
                    fx=2.0,
                    fy=2.0,
                    interpolation=cv2.INTER_CUBIC,
                )
                return up, 2.0, 2.0
        if pdf_page_handle is not None:
            sx = float(pdf_page_handle.rect.width) / max(float(page_info.width_px), 1.0)
            sy = float(pdf_page_handle.rect.height) / max(float(page_info.height_px), 1.0)
            clip = pymupdf.Rect(
                float(pdf_page_handle.rect.x0) + sx0 * sx,
                float(pdf_page_handle.rect.y0) + sy0 * sy,
                float(pdf_page_handle.rect.x0) + sx1 * sx,
                float(pdf_page_handle.rect.y0) + sy1 * sy,
            )
            ocr_dpi = max(300, int(page_info.dpi or 150) * 2)
            ocr_dpi = clamp_render_dpi(clip, ocr_dpi, max_mediabox_pt=None)
            pix = pdf_page_handle.get_pixmap(clip=clip, dpi=ocr_dpi, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            return arr[:, :, :3].copy(), float(pix.width) / max(sx1 - sx0, 1.0), float(pix.height) / max(sy1 - sy0, 1.0)
        if png_path.exists():
            raw = _load_deskewed_page_image(png_path, page_skew, grayscale=False)
            if raw is not None and raw.size > 0:
                fh, fw = raw.shape[:2]
                rx0, ry0 = max(0, int(round(sx0))), max(0, int(round(sy0)))
                rx1, ry1 = min(fw, int(round(sx1))), min(fh, int(round(sy1)))
                if rx1 > rx0 and ry1 > ry0:
                    up = cv2.resize(raw[ry0:ry1, rx0:rx1], None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
                    return up, 2.0, 2.0
        return None, 1.0, 1.0

    ocr_lines: list[dict] = []
    used_external_ocr = False

    try:
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            engine = RapidOCR()
            used_external_ocr = True
            for sx0, sy0, sx1, sy1, _dy in crop_specs:
                crop_img, ox_s, oy_s = _render_box(sx0, sy0, sx1, sy1)
                if crop_img is None or crop_img.size == 0:
                    continue
                result, _ = engine(crop_img)
                if result:
                    for item in result:
                        box, txt, _score = item[0], str(item[1]).strip(), float(item[2])
                        if not txt:
                            continue
                        xs = [float(pt[0]) for pt in box]
                        ys = [float(pt[1]) for pt in box]
                        x0 = sx0 + min(xs) / ox_s
                        y0 = sy0 + min(ys) / oy_s
                        x1 = sx0 + max(xs) / ox_s
                        y1 = sy0 + max(ys) / oy_s
                        ocr_lines.append(
                            {
                                "text": txt,
                                "upper": txt.upper(),
                                "block_upper": txt.upper(),
                                "x0": x0,
                                "y0": y0,
                                "x1": x1,
                                "y1": y1,
                                "cx": 0.5 * (x0 + x1),
                                "cy": 0.5 * (y0 + y1),
                                "confidence": float(_score),
                                "source": "ocr",
                            }
                        )
        except Exception:
            used_external_ocr = False

        if not used_external_ocr:
            try:
                import pytesseract  # type: ignore

                # Quick check that the tesseract binary is reachable before looping strips
                pytesseract.get_tesseract_version()
                used_external_ocr = True

                def _tesseract_read_cluster(clean_bin_img: np.ndarray, cluster_boxes: list[dict]) -> tuple[str, float]:
                    for dilate_px, cfg in (
                        (0, "--oem 3 --psm 7"),
                        (0, "--oem 3 --psm 6"),
                        (1, "--oem 3 --psm 7"),
                    ):
                        prep = _prepare_tesseract_cluster_image(clean_bin_img, cluster_boxes, dilate_px=dilate_px)
                        if prep is None:
                            continue
                        data = pytesseract.image_to_data(prep, config=cfg, output_type=pytesseract.Output.DICT)
                        raw_texts = data.get("text", [])
                        raw_confs = data.get("conf", [])
                        words: list[str] = []
                        confs: list[float] = []
                        for idx_w, t in enumerate(raw_texts):
                            tok = str(t).strip()
                            if not tok:
                                continue
                            words.append(tok)
                            if idx_w < len(raw_confs):
                                try:
                                    c_val = float(raw_confs[idx_w])
                                    if c_val >= 0.0:
                                        confs.append(min(1.0, c_val / 100.0))
                                except (TypeError, ValueError):
                                    pass
                        candidate_txt = re.sub(r"\s+", " ", " ".join(words)).strip()
                        if _is_valid_datum_label_text(candidate_txt) or _is_clean_numeric_elevation_token(candidate_txt):
                            mean_conf = (sum(confs) / len(confs)) if confs else 0.85
                            return candidate_txt, float(mean_conf)
                    return "", 0.0

                for sx0, sy0, sx1, sy1, dy in crop_specs:
                    crop_img, ox_s, oy_s = _render_box(sx0, sy0, sx1, sy1)
                    if crop_img is None or crop_img.size == 0 or ox_s <= 0.0 or oy_s <= 0.0:
                        continue
                    if dy is not None:
                        strip_gray = (
                            cv2.cvtColor(crop_img, cv2.COLOR_RGB2GRAY)
                            if crop_img.ndim == 3
                            else crop_img
                        )
                        strip_dy = (dy - sy0) * oy_s
                        clean_bin, text_clusters = _extract_isolated_text_clusters_from_strip(strip_gray, strip_dy)
                        for cluster_boxes in text_clusters:
                            decoded_txt, decoded_conf = _tesseract_read_cluster(clean_bin, cluster_boxes)
                            if not decoded_txt:
                                fallback_txt, mean_sc = _decode_glyph_strip_row(cluster_boxes, clean_bin)
                                if fallback_txt and mean_sc >= 0.48 and _is_relevant_datum_ocr_text(fallback_txt):
                                    decoded_txt = fallback_txt
                                    decoded_conf = float(mean_sc)
                            if not decoded_txt:
                                continue
                            rx_min = sx0 + min(b["x"] for b in cluster_boxes) / ox_s
                            ry_min = sy0 + min(b["y"] for b in cluster_boxes) / oy_s
                            rx_max = sx0 + max(b["x"] + b["w"] for b in cluster_boxes) / ox_s
                            ry_max = sy0 + max(b["y"] + b["h"] for b in cluster_boxes) / oy_s
                            ocr_lines.append(
                                {
                                    "text": decoded_txt,
                                    "upper": decoded_txt.upper(),
                                    "block_upper": decoded_txt.upper(),
                                    "x0": rx_min,
                                    "y0": ry_min,
                                    "x1": rx_max,
                                    "y1": ry_max,
                                    "cx": 0.5 * (rx_min + rx_max),
                                    "cy": 0.5 * (ry_min + ry_max),
                                    "confidence": float(decoded_conf),
                                    "source": "ocr",
                                }
                            )
                    else:
                        data = pytesseract.image_to_data(
                            crop_img,
                            config="--oem 3 --psm 6",
                            output_type=pytesseract.Output.DICT,
                        )
                        by_line: dict[tuple[int, int, int], list[tuple[float, float, float, float, str]]] = {}
                        n_items = len(data.get("text", []))
                        for idx in range(n_items):
                            txt = str(data["text"][idx]).strip()
                            if not txt:
                                continue
                            key = (int(data["block_num"][idx]), int(data["par_num"][idx]), int(data["line_num"][idx]))
                            wx = sx0 + float(data["left"][idx]) / ox_s
                            wy = sy0 + float(data["top"][idx]) / oy_s
                            ww = float(data["width"][idx]) / ox_s
                            wh = float(data["height"][idx]) / oy_s
                            by_line.setdefault(key, []).append((wx, wy, wx + ww, wy + wh, txt))
                        for words_in_line in by_line.values():
                            words_in_line.sort(key=lambda w: w[0])
                            line_txt = " ".join(w[4] for w in words_in_line).strip()
                            if not line_txt:
                                continue
                            x0 = min(w[0] for w in words_in_line)
                            y0 = min(w[1] for w in words_in_line)
                            x1 = max(w[2] for w in words_in_line)
                            y1 = max(w[3] for w in words_in_line)
                            ocr_lines.append(
                                {
                                    "text": line_txt,
                                    "upper": line_txt.upper(),
                                    "block_upper": line_txt.upper(),
                                    "x0": x0,
                                    "y0": y0,
                                    "x1": x1,
                                    "y1": y1,
                                    "cx": 0.5 * (x0 + x1),
                                    "cy": 0.5 * (y0 + y1),
                                    "source": "ocr",
                                }
                            )
            except Exception:
                used_external_ocr = False
    finally:
        if doc_handle is not None:
            doc_handle.close()

    ocr_lines = _dedupe_ocr_lines(ocr_lines)

    # Per-datum fallback: if external OCR ran (e.g. pytesseract on Railway) but missed any datum
    # lines, fill those specific unmatched datum lines with the zero-dependency Hershey recognizer.
    if datum_clusters:
        if not used_external_ocr or not ocr_lines:
            zero_dep_lines = _recognize_datum_strips_zero_dep(
                pdf_path,
                png_path,
                page_info,
                bounds,
                datum_clusters,
                target_coords=target_coords,
            )
            return _dedupe_ocr_lines([*ocr_lines, *zero_dep_lines])
        sorted_datum_coords = sorted({float(cl["coord"]) for cl in datum_clusters})
        unmatched_coords = {
            float(cl["coord"])
            for cl in datum_clusters
            if (target_coords is None or any(abs(float(cl["coord"]) - tc) <= 1.0 for tc in target_coords))
            and not any(
                abs(float(ln["cy"]) - float(cl["coord"]))
                <= _datum_match_tolerance(float(cl["coord"]), sorted_datum_coords, y_match_tol, max_tol=30.0)
                and _is_valid_datum_label_text(ln["text"])
                for ln in ocr_lines
            )
        }
        if unmatched_coords:
            extra_lines = _recognize_datum_strips_zero_dep(
                pdf_path,
                png_path,
                page_info,
                bounds,
                datum_clusters,
                target_coords=unmatched_coords,
            )
            if extra_lines:
                ocr_lines = _dedupe_ocr_lines([*ocr_lines, *extra_lines])

        # Vertical-sequence monotonicity check (NEW-ENG-01): cross-verify suspicious OCR floor labels
        # against the zero-dep Hershey recognizer when a floor skips an index or hits SHX digit confusions.
        ocr_lines = _cross_verify_ocr_floor_sequence(
            ocr_lines,
            pdf_path=pdf_path,
            png_path=png_path,
            page_info=page_info,
            bounds=bounds,
            datum_clusters=datum_clusters,
            y_match_tol=y_match_tol,
            context_lines=context_lines,
        )

    return ocr_lines


def _verify_and_correct_elevation_collinearity(
    candidates: list[DetectedLevel],
    ocr_level_ids: set[str],
    global_warnings: list[str],
    tol_m: float = 0.08,
) -> None:
    """
    Cross-check OCR/stroke-decoded elevation values against datum line pixel coordinates (y_px).
    Since every elevation drawing has one constant vertical scale (z = a - m * y_px with m > 0),
    isolated digit misreads exceeding ±0.08 m are corrected from the RANSAC/OLS consensus fit.
    """
    ocr_conf = [
        c for c in candidates
        if c.level_id in ocr_level_ids and c.confidence >= 0.80
    ]
    if len(ocr_conf) < 3:
        return
    ys_all = [float(c.y_px) for c in ocr_conf]
    if (max(ys_all) - min(ys_all)) < 20.0:
        return

    best_inliers: list[DetectedLevel] = []
    best_model: tuple[float, float] | None = None
    for i in range(len(ocr_conf)):
        for j in range(i + 1, len(ocr_conf)):
            dy_ij = float(ocr_conf[i].y_px) - float(ocr_conf[j].y_px)
            if abs(dy_ij) < 10.0:
                continue
            m_ij = (float(ocr_conf[j].elevation_m) - float(ocr_conf[i].elevation_m)) / dy_ij
            if m_ij <= 0.0:
                continue
            a_vals = [float(c.elevation_m) + m_ij * float(c.y_px) for c in ocr_conf]
            a_med = float(np.median(a_vals))
            inliers = [
                c for c in ocr_conf
                if abs(float(c.elevation_m) - (a_med - m_ij * float(c.y_px))) <= tol_m
            ]
            if len(inliers) > len(best_inliers):
                best_inliers = inliers
                best_model = (a_med, m_ij)

    if len(best_inliers) < 2 or best_model is None:
        msg = "Collinearity check could not establish consistent vertical px/m scale across OCR elevations — verify levels."
        if msg not in global_warnings:
            global_warnings.append(msg)
        return

    # OLS refinement over consensus inliers: z = a - m * y
    in_y = np.array([float(c.y_px) for c in best_inliers], dtype=np.float64)
    in_z = np.array([float(c.elevation_m) for c in best_inliers], dtype=np.float64)
    y_mean = float(in_y.mean())
    z_mean = float(in_z.mean())
    denom = float(np.sum((in_y - y_mean) ** 2))
    if denom > 1e-6:
        m_fit = -float(np.sum((in_y - y_mean) * (in_z - z_mean))) / denom
        a_fit = z_mean + m_fit * y_mean
    else:
        a_fit, m_fit = best_model
    if m_fit <= 0.0:
        return

    has_strong_consensus = len(best_inliers) >= max(2, len(ocr_conf) - 1)
    for c in ocr_conf:
        z_pred = a_fit - m_fit * float(c.y_px)
        err = abs(float(c.elevation_m) - z_pred)
        if err > tol_m:
            old_z = float(c.elevation_m)
            if has_strong_consensus:
                new_z = round(z_pred, 2)
                c.elevation_m = new_z
                c.confidence = min(c.confidence, 0.78)
                msg = (
                    f"Collinearity check adjusted '{c.name}' from {old_z:+.2f} m to {new_z:+.2f} m "
                    f"(residual {err:.2f} m > {tol_m:.2f} m) — verify datum."
                )
            else:
                msg = (
                    f"Collinearity residual {err:.2f} m (> {tol_m:.2f} m) detected on '{c.name}' "
                    "— verify datum elevation."
                )
            if msg not in c.warnings:
                c.warnings.append(msg)
            if msg not in global_warnings:
                global_warnings.append(msg)


def _normalize_gf_base_offset(
    levels: list[DetectedLevel],
    global_warnings: list[str],
) -> None:
    """
    If the lowest kept structural floor is Ground/1st Floor (never Basement) with a small
    architectural plinth offset above NGL (0.0 < elevation_m < 1.50 m), normalize all
    structural levels so GF = 0.00 m.
    """
    if not levels:
        return
    base_key = _canonical_floor_key(levels[0].name)
    if base_key not in ("GROUND FLOOR", "1ST FLOOR"):
        return
    z_gf = float(levels[0].elevation_m)
    if not (0.005 < z_gf < MIN_STORY_STEP_M):
        return
    for lvl in levels:
        lvl.elevation_m = round(float(lvl.elevation_m) - z_gf, 4)
    offset_msg = (
        f"Normalized structural elevations to GF = 0.00 m "
        f"(subtracted {z_gf:.2f} m architectural NGL-to-GF offset)."
    )
    if offset_msg not in global_warnings:
        global_warnings.append(offset_msg)


def _collect_story_dim_lines(text_lines: list[dict]) -> list[tuple[dict, float]]:
    dims: list[tuple[dict, float]] = []
    for t in text_lines:
        txt = t["text"]
        if re.search(r"SCALE|\b1\s*:\s*\d+|\bEL\.?|\bELEV\.?|\bFFL\.?", txt, re.IGNORECASE):
            continue
        if re.match(r"^\s*(?:[+\-\u00b1]|\+-)", txt):
            continue
        m_mm = MM_STORY_DIM_RE.match(txt)
        if m_mm:
            mm_val = float(m_mm.group(1))
            if 1500.0 <= mm_val <= 9500.0:
                dims.append((t, round(mm_val / 1000.0, 4)))
            continue
        m_m = METER_STORY_DIM_RE.match(txt)
        if m_m:
            m_val = float(m_m.group(1))
            if MIN_STORY_STEP_M <= m_val <= 9.50:
                dims.append((t, round(m_val, 4)))
    return dims


def _detect_side_by_side_label_columns(
    structural_lines: list[dict],
    bx0: float,
    bw: float,
) -> float | None:
    """Detect if structural floor labels form two horizontally separated elevation columns."""
    if len(structural_lines) < 4:
        return None
    xs = sorted(float(t["cx"]) for t in structural_lines)
    if (xs[-1] - xs[0]) < max(bw * 0.28, 120.0):
        return None
    best_gap = 0.0
    mid_gap: float | None = None
    for i in range(len(xs) - 1):
        gap = xs[i + 1] - xs[i]
        if gap > best_gap:
            best_gap = gap
            mid_gap = 0.5 * (xs[i] + xs[i + 1])
    if mid_gap is None or best_gap < max(bw * 0.16, 80.0):
        return None
    left_lines = [t for t in structural_lines if float(t["cx"]) <= mid_gap]
    right_lines = [t for t in structural_lines if float(t["cx"]) > mid_gap]
    if len(left_lines) < 2 or len(right_lines) < 2:
        return None
    left_tags = {_canonical_floor_key(t["text"]) for t in left_lines}
    right_tags = {_canonical_floor_key(t["text"]) for t in right_lines}
    if not (left_tags & right_tags):
        return None
    left_bound = max(float(t["x1"]) for t in left_lines) + 8.0
    right_bound = min(float(t["x0"]) for t in right_lines) - 8.0
    center_x = bx0 + bw * 0.5
    if left_bound < right_bound:
        return max(left_bound, min(right_bound, center_x))
    return mid_gap


def _extract_candidates_for_view(
    *,
    datum_clusters: list[dict],
    text_lines: list[dict],
    all_structural_lines: list[dict],
    right_elev_lines: list[tuple[dict, float]],
    story_dim_lines: list[tuple[dict, float]],
    bw: float,
    bx0: float,
    right_elev_x: float,
    page_number: int,
    region_id: str | None,
    y_match_tol: float,
    calibration: ScaleCalibration | None,
    auto_scale_note: str | None,
    ocr_level_ids: set[str] | None = None,
) -> tuple[list[DetectedLevel], list[str]]:
    candidates: list[DetectedLevel] = []
    view_warnings: list[str] = []

    clusters_sorted = sorted(datum_clusters, key=lambda c: -float(c["coord"]))
    for c_idx, cl in enumerate(clusters_sorted):
        dy_coord = float(cl["coord"])
        d_below = (float(clusters_sorted[c_idx - 1]["coord"]) - dy_coord) if c_idx > 0 else None
        d_above = (dy_coord - float(clusters_sorted[c_idx + 1]["coord"])) if c_idx + 1 < len(clusters_sorted) else None
        local_y_lo = dy_coord - (
            min(y_match_tol, max(12.0, 0.85 * d_above))
            if d_above is not None and d_above < y_match_tol * 1.4
            else y_match_tol
        )
        local_y_hi = dy_coord + (
            min(y_match_tol, max(8.0, 0.30 * d_below))
            if d_below is not None and d_below < y_match_tol * 1.8
            else y_match_tol
        )

        nearby_all = [t for t in text_lines if local_y_lo <= t["cy"] <= local_y_hi]
        nearby_struct = [t for t in all_structural_lines if local_y_lo <= t["cy"] <= local_y_hi]

        # Must match a structural floor/roof framing label (never keep unlabeled or excluded datums)
        if not nearby_struct:
            continue

        closest_struct_dist = min(abs(t["cy"] - dy_coord) for t in nearby_struct)
        excluded_closer = [
            t
            for t in nearby_all
            if (not t["is_ceiling_part"])
            and _is_excluded_non_floor_datum(t["upper"])
            and closest_struct_dist > 20.0
            and abs(t["cy"] - dy_coord) + 2.0 < closest_struct_dist
        ]
        if excluded_closer:
            continue

        nearby_struct.sort(key=lambda t: (abs(t["cy"] - dy_coord), t["y0"]))
        chosen_kw: list[dict] = []
        for t in nearby_struct:
            if not chosen_kw:
                chosen_kw.append(t)
            elif abs(t["cy"] - chosen_kw[0]["cy"]) <= 20.0 and abs(t["x0"] - chosen_kw[0]["x0"]) <= bw * 0.22:
                chosen_kw.append(t)
        chosen_kw.sort(key=lambda t: (t["y0"], t["x0"]))
        name = " ".join(t["text"] for t in chosen_kw).strip()
        name_clean = (
            re.sub(
                r"\s+(?:\b(?:EL\.?|ELEV\.?|FFL\.?)\s*(?:\+-|[+\-\u00b1]?)|[+\-\u00b1]|\+-)\s*\d+(?:\.\d+)?\s*(?:m|M|mts?\.?|meters?)?.*$"
                r"|\s*(?:\+-|[+\-\u00b1])\s*\d+\.\d+.*$"
                r"|\s+\d+(?:\.\d+)?\s*(?:m|M|mts?\.?|meters?)\b.*$",
                "",
                name,
                flags=re.IGNORECASE,
            ).strip(" -:|")
            or name
        )
        if _is_excluded_non_floor_datum(name_clean.upper()):
            continue

        nearby_elev_right = [
            (t, v)
            for t, v in right_elev_lines
            if local_y_lo <= t["cy"] <= local_y_hi and t["cx"] >= right_elev_x
        ]
        nearby_elev_any = [
            (t, v) for t, v in right_elev_lines if local_y_lo <= t["cy"] <= local_y_hi
        ]
        elev_candidates = nearby_elev_right if nearby_elev_right else nearby_elev_any
        elev_candidates.sort(key=lambda item: abs(item[0]["cy"] - dy_coord))

        item_warnings: list[str] = []
        from_ocr = any(t.get("source") == "ocr" for t in chosen_kw)
        if elev_candidates:
            elevation_m = round(elev_candidates[0][1], 4)
            conf = 0.92
            if elev_candidates[0][0].get("source") == "ocr":
                from_ocr = True
        else:
            elevation_m = 0.0
            conf = 0.55
            item_warnings.append("No elevation value matched near datum line; verify elevation_m.")

        lvl_id = _new_id("lvl")
        if from_ocr and ocr_level_ids is not None:
            ocr_level_ids.add(lvl_id)

        candidates.append(
            DetectedLevel(
                level_id=lvl_id,
                name=name_clean,
                elevation_m=elevation_m,
                story_height_m=None,
                page_number=page_number,
                region_id=region_id,
                y_px=round(dy_coord, 2),
                confidence=conf,
                review_status=ReviewStatus.PENDING,
                engineer_approved=False,
                warnings=item_warnings,
            )
        )

    # Fallback: pair adjacent datum lines with nearby vertical/rotated mm or meter dimensions (e.g. 3000, 2.80)
    # when datum labels have no inline EL. +X.XXm values
    if len(candidates) >= 2 and story_dim_lines and any(c.confidence < 0.80 for c in candidates):
        candidates.sort(key=lambda l: -l.y_px)  # bottom-to-top (Ground Floor first)
        used_dim_ids: set[int] = set()
        if candidates[0].confidence < 0.80:
            candidates[0].elevation_m = 0.0
            candidates[0].confidence = 0.85
            candidates[0].warnings = []
        cum_elev = candidates[0].elevation_m
        for idx in range(1, len(candidates)):
            if candidates[idx].confidence >= 0.80:
                cum_elev = candidates[idx].elevation_m
                continue
            low_y = candidates[idx - 1].y_px
            high_y = candidates[idx].y_px
            mid_y = 0.5 * (low_y + high_y)
            between = [
                (di, t, m_val)
                for di, (t, m_val) in enumerate(story_dim_lines)
                if di not in used_dim_ids and (high_y - 12.0) <= t["cy"] <= (low_y + 12.0)
            ]
            if between:
                between.sort(key=lambda item: abs(item[1]["cy"] - mid_y))
                di_best, _, story_m = between[0]
                used_dim_ids.add(di_best)
                cum_elev = round(cum_elev + story_m, 4)
                candidates[idx].elevation_m = cum_elev
                candidates[idx].confidence = 0.85
                candidates[idx].warnings = []
            else:
                cum_elev = round(cum_elev + 3.0, 4)
                candidates[idx].elevation_m = cum_elev
                candidates[idx].confidence = 0.60
                candidates[idx].warnings = [
                    "No story dimension matched between datums; defaulted +3.00 m — verify."
                ]
    elif (
        len(candidates) >= 2
        and any(c.confidence < 0.80 for c in candidates)
        and calibration is not None
        and (calibration.confirmed or auto_scale_note)
        and calibration.pixels_per_m > 0
    ):
        candidates.sort(key=lambda l: -l.y_px)
        anchor = next((c for c in candidates if c.confidence >= 0.80), candidates[0])
        anchor_y = anchor.y_px
        anchor_elev = anchor.elevation_m if anchor.confidence >= 0.80 else 0.0
        for cand in candidates:
            if cand.confidence >= 0.80:
                continue
            cand.elevation_m = round(anchor_elev + (anchor_y - cand.y_px) / calibration.pixels_per_m, 3)
            if calibration.confirmed:
                cand.confidence = 0.82
                cand.warnings = []
            else:
                cand.confidence = 0.68
                cand.warnings = [auto_scale_note] if auto_scale_note else []
        if not calibration.confirmed and auto_scale_note and auto_scale_note not in view_warnings:
            view_warnings.append(auto_scale_note)

    return candidates, view_warnings


def _derive_levels_from_dim_chain_and_datums(
    *,
    datum_clusters: list[dict],
    text_lines: list[dict],
    story_dim_lines: list[tuple[dict, float]],
    page_number: int,
    region_id: str | None,
    bw: float,
    y_match_tol: float,
) -> tuple[list[DetectedLevel], list[str]]:
    """
    Zero-dependency fallback when floor labels are stroked AutoCAD SHX outlines
    but vertical story-to-story dimension numbers (e.g. '3.00', '2.80', '3000')
    exist between horizontal datum lines.
    """
    if len(datum_clusters) < 2 or not story_dim_lines:
        return [], []

    # Exclude datum clusters explicitly tagged with an excluded label (NGL, CEILING, etc.)
    clean_clusters: list[dict] = []
    for cl in datum_clusters:
        dy = cl["coord"]
        near_excl = any(
            _is_excluded_non_floor_datum(t["upper"]) and abs(t["cy"] - dy) <= max(18.0, y_match_tol * 0.6)
            for t in text_lines
        )
        if not near_excl:
            clean_clusters.append(cl)
    if len(clean_clusters) < 2:
        clean_clusters = list(datum_clusters)

    clean_clusters.sort(key=lambda cl: -cl["coord"])  # bottom-to-top (descending y_px)

    # Pick the dominant vertical X-column of story dimensions so facade width dims don't interfere
    x_tol = max(bw * 0.08, 32.0)
    clusters_by_x: list[list[tuple[dict, float]]] = []
    for item in sorted(story_dim_lines, key=lambda pair: pair[0]["cx"]):
        placed = False
        for grp in clusters_by_x:
            if abs(item[0]["cx"] - grp[0][0]["cx"]) <= x_tol:
                grp.append(item)
                placed = True
                break
        if not placed:
            clusters_by_x.append([item])

    # Score X-columns by distinct vertical count (and prefer left/right margin over middle facade)
    def _col_score(grp: list[tuple[dict, float]]) -> tuple[int, float]:
        ys_sorted = sorted(it[0]["cy"] for it in grp)
        distinct_y = 1
        last_y = ys_sorted[0]
        for yv in ys_sorted[1:]:
            if abs(yv - last_y) >= 18.0:
                distinct_y += 1
                last_y = yv
        return (distinct_y, len(grp))

    best_dim_col = max(clusters_by_x, key=_col_score)
    dim_sorted = sorted(best_dim_col, key=lambda pair: -pair[0]["cy"])  # bottom-to-top

    # Link each dimension in the chain to its straddling lower & upper datum lines
    edges: list[tuple[int, int, float]] = []
    for dim_t, story_m in dim_sorted:
        cy = float(dim_t["cy"])
        lower_idx = max(
            (i for i, cl in enumerate(clean_clusters) if cl["coord"] >= cy - 8.0),
            default=None,
            key=lambda i: -clean_clusters[i]["coord"],
        )
        upper_idx = max(
            (i for i, cl in enumerate(clean_clusters) if cl["coord"] <= cy + 8.0),
            default=None,
            key=lambda i: clean_clusters[i]["coord"],
        )
        # Recompute accurately: closest cluster below (smallest coord >= cy-8) & closest above (largest coord <= cy+8)
        below = [(i, clean_clusters[i]["coord"]) for i in range(len(clean_clusters)) if clean_clusters[i]["coord"] >= cy - 8.0]
        above = [(i, clean_clusters[i]["coord"]) for i in range(len(clean_clusters)) if clean_clusters[i]["coord"] <= cy + 8.0]
        if not below or not above:
            continue
        lower_idx = min(below, key=lambda p: p[1])[0]
        upper_idx = max(above, key=lambda p: p[1])[0]
        if lower_idx >= upper_idx:
            continue
        if not any(e[0] == lower_idx and e[1] == upper_idx for e in edges):
            edges.append((lower_idx, upper_idx, story_m))

    if not edges:
        return [], []

    # Build contiguous chain bottom-to-top from the lowest linked datum
    edges.sort(key=lambda e: (e[0], e[1]))
    chain_indices: list[int] = [edges[0][0]]
    chain_steps: list[float] = []
    cur = edges[0][0]
    for lo_i, hi_i, step_m in edges:
        if lo_i == cur:
            chain_indices.append(hi_i)
            chain_steps.append(step_m)
            cur = hi_i
        elif hi_i > cur and lo_i > cur:
            # Allow connecting if next step starts cleanly from next cluster
            chain_indices.append(hi_i)
            chain_steps.append(step_m)
            cur = hi_i

    if len(chain_indices) < 2:
        return [], []

    levels: list[DetectedLevel] = []
    cum = 0.0
    total_nodes = len(chain_indices)
    for idx, cl_i in enumerate(chain_indices):
        y_coord = round(clean_clusters[cl_i]["coord"], 2)
        if idx == 0:
            name = "GF"
            elev = 0.0
            step = None
        else:
            step = round(chain_steps[idx - 1], 4)
            cum = round(cum + step, 4)
            elev = cum
            name = "ROOF" if idx == total_nodes - 1 else f"{idx + 1}F"
        levels.append(
            DetectedLevel(
                level_id=_new_id("lvl"),
                page_number=page_number,
                region_id=region_id,
                name=name,
                elevation_m=elev,
                story_height_m=step,
                y_px=y_coord,
                confidence=0.78,
                review_status=ReviewStatus.PENDING,
                engineer_approved=False,
            )
        )
    return levels, [
        "Stroked AutoCAD SHX floor labels: auto-derived elevations from vertical story-dimension chain — verify floor names."
    ]


def extract_levels_from_elevation_or_section(
    pdf_path: Path,
    png_path: Path,
    page_info: PageInfo,
    region: PlanRegion | None = None,
    calibration: ScaleCalibration | None = None,
    auto_scale_note: str | None = None,
) -> tuple[list[DetectedLevel], list[str]]:
    """
    Extract ONLY structural floor-to-floor & roof framing levels from elevation/section sheets
    or a region-scoped elevation box:
      - Ignores ceiling, firewall, parapet, natural grade/NGL, road, sidewalk, sill, lintel,
        coping, ridge, eave, building height, and scale text.
      - Supports optional OCR fallback + vertical mm/meter story-dimension chain + calibrated/scale
        datum-line fallback when labels are outlined/stroked AutoCAD SHX text.
      - Resolves or flags discrepancies when a wide region spans side-by-side elevation views.
      - Filters micro-step non-story slivers (< 1.50 m gap from an adjacent structural floor).
      - Sorts kept levels ascending by elevation_m and computes floor-to-floor story_height_m.
    """
    page_w = float(page_info.width_px)
    page_h = float(page_info.height_px)
    bounds = _region_bounds(page_info, region)
    bx0, by0, bx1, by1 = bounds
    bw = max(bx1 - bx0, 1.0)
    bh = max(by1 - by0, 1.0)
    region_id = region.region_id if region is not None else None

    if region is not None:
        top_limit = by0
        bottom_limit = by1
        min_datum_span = bw * 0.35
        pad_x = max(bw * 0.08, 36.0)
        pad_y = max(bh * 0.05, 18.0)
        text_x_lo, text_x_hi = bx0 - pad_x, bx1 + pad_x
        text_y_lo, text_y_hi = by0 - pad_y, by1 + pad_y
        right_elev_x = bx0 + bw * 0.45
    else:
        top_limit = page_h * 0.03
        bottom_limit = page_h * 0.88
        min_datum_span = page_w * 0.45
        text_x_lo, text_x_hi = 0.0, page_w
        text_y_lo, text_y_hi = 0.0, bottom_limit + page_h * 0.02
        right_elev_x = page_w * 0.45

    horiz_segs: list[tuple[float, float, float]] = []
    text_lines: list[dict] = []

    doc = pymupdf.open(pdf_path)
    try:
        page = doc[page_info.page_number - 1]
        rot_mat = page.rotation_matrix
        ox = float(page.rect.x0)
        oy = float(page.rect.y0)
        sx = page_w / max(float(page.rect.width), 1.0)
        sy = page_h / max(float(page.rect.height), 1.0)

        for drawing in page.get_drawings():
            rects, line_segs = _extract_rect_from_drawing(drawing, rot_mat, ox, oy, sx, sy)
            for x0, y0, x1, y1 in rects:
                if (y1 - y0) <= 3.5 and (x1 - x0) >= 6.0:
                    yc = (y0 + y1) * 0.5
                    if top_limit <= yc <= bottom_limit:
                        clipped = _clip_segment_to_bounds("y", yc, x0, x1, bounds) if region is not None else (x0, x1)
                        if clipped:
                            horiz_segs.append((yc, clipped[0], clipped[1]))
            for x1, y1, x2, y2 in line_segs:
                dx = abs(x2 - x1)
                dy = abs(y2 - y1)
                length = hypot(dx, dy)
                if length >= 4.0 and dy <= max(2.5, length * 0.02):
                    yc = (y1 + y2) * 0.5
                    if top_limit <= yc <= bottom_limit:
                        seg_lo, seg_hi = min(x1, x2), max(x1, x2)
                        clipped = _clip_segment_to_bounds("y", yc, seg_lo, seg_hi, bounds) if region is not None else (seg_lo, seg_hi)
                        if clipped:
                            horiz_segs.append((yc, clipped[0], clipped[1]))

        text_dict = page.get_text("dict")
        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            block_full_upper = " ".join(
                str(s.get("text", "")).strip()
                for ln in block.get("lines", [])
                for s in ln.get("spans", [])
            ).upper()
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                raw = " ".join(str(s.get("text", "")).strip() for s in spans if str(s.get("text", "")).strip())
                text = re.sub(r"\s+", " ", raw).strip()
                if not text:
                    continue
                lr = pymupdf.Rect(line.get("bbox", (0, 0, 0, 0))) * rot_mat
                x0 = (float(lr.x0) - ox) * sx
                y0 = (float(lr.y0) - oy) * sy
                x1 = (float(lr.x1) - ox) * sx
                y1 = (float(lr.y1) - oy) * sy
                x0, x1 = min(x0, x1), max(x0, x1)
                y0, y1 = min(y0, y1), max(y0, y1)
                cx = (x0 + x1) * 0.5
                cy = (y0 + y1) * 0.5
                if not (text_x_lo <= cx <= text_x_hi and text_y_lo <= cy <= text_y_hi):
                    continue
                text_lines.append(
                    {
                        "text": text,
                        "upper": text.upper(),
                        "block_upper": block_full_upper,
                        "x0": x0,
                        "y0": y0,
                        "x1": x1,
                        "y1": y1,
                        "cx": cx,
                        "cy": cy,
                        "source": "pdf_text",
                    }
                )
    finally:
        doc.close()

    def _tag_ceilings_and_structural(lines: list[dict]) -> list[dict]:
        ceiling_lines = [t for t in lines if "CEILING" in t["upper"]]
        for t in lines:
            t["is_ceiling_part"] = ("CEILING" in t["upper"]) or ("CEILING" in t["block_upper"])
            if not t["is_ceiling_part"]:
                for cln in ceiling_lines:
                    if abs(t["cy"] - cln["cy"]) <= 24.0 and abs(t["cx"] - cln["cx"]) <= bw * 0.14:
                        t["is_ceiling_part"] = True
                        break
        return [
            t
            for t in lines
            if not t["is_ceiling_part"] and _is_structural_floor_label(t["upper"])
        ]

    min_datum_covered = max(min_datum_span * 0.22, 100.0)
    datum_clusters = [
        cl
        for cl in _cluster_1d(horiz_segs, tol=6.0)
        if cl["span"] >= min_datum_span and cl["covered"] >= min_datum_covered
    ]
    if not datum_clusters and png_path.exists():
        img = _load_deskewed_page_image(png_path, float(getattr(page_info, "skew_deg", 0.0) or 0.0), grayscale=True)
        if img is not None:
            if region is not None:
                fh, fw = img.shape[:2]
                rx0 = max(0, int(round(bx0)))
                ry0 = max(0, int(round(by0)))
                rx1 = min(fw, int(round(bx1)))
                ry1 = min(fh, int(round(by1)))
                crop_img = img[ry0:ry1, rx0:rx1]
                off_x, off_y = float(rx0), float(ry0)
            else:
                crop_img = img
                off_x, off_y = 0.0, 0.0
            if crop_img.size > 0:
                edges = cv2.Canny(cv2.GaussianBlur(crop_img, (3, 3), 0), 50, 150)
                raw_lines = cv2.HoughLinesP(
                    edges,
                    rho=1,
                    theta=np.pi / 180.0,
                    threshold=30,
                    minLineLength=max(20, int(bw * 0.04)),
                    maxLineGap=25,
                )
                r_segs: list[tuple[float, float, float]] = []
                if raw_lines is not None:
                    for ln in np.asarray(raw_lines).reshape(-1, 4):
                        lx1, ly1, lx2, ly2 = [float(v) for v in ln]
                        y_mid = (ly1 + ly2) * 0.5 + off_y
                        if abs(ly2 - ly1) <= 3.5 and top_limit <= y_mid <= bottom_limit:
                            r_segs.append((y_mid, min(lx1, lx2) + off_x, max(lx1, lx2) + off_x))
                datum_clusters = [
                    cl
                    for cl in _cluster_1d(r_segs, tol=7.0)
                    if cl["span"] >= min_datum_span * 0.7 and cl["covered"] >= max(min_datum_span * 0.18, 80.0)
                ]

    all_structural_lines = _tag_ceilings_and_structural(text_lines)
    y_match_tol = max(bh * (0.045 if region is not None else 0.032), 24.0 if region is not None else 28.0)

    # Trigger high-DPI datum-strip OCR / Hershey stroke fallback whenever selectable text yields
    # 0 structural floor labels OR any detected datum cluster lacks a matched structural/excluded label.
    if not all_structural_lines:
        ocr_lines = _run_optional_ocr_on_crop(
            pdf_path,
            png_path,
            page_info,
            bounds,
            datum_clusters=datum_clusters,
            y_match_tol=y_match_tol,
        )
        if ocr_lines:
            for ol in ocr_lines:
                ol.setdefault("source", "ocr")
            text_lines.extend(ocr_lines)
            all_structural_lines = _tag_ceilings_and_structural(text_lines)
    elif datum_clusters:
        sorted_datum_coords = sorted({float(cl["coord"]) for cl in datum_clusters})
        unmatched_clusters = [
            cl
            for cl in datum_clusters
            if not any(
                abs(float(t["cy"]) - float(cl["coord"]))
                <= _datum_match_tolerance(float(cl["coord"]), sorted_datum_coords, y_match_tol, max_tol=None)
                and (
                    _is_structural_floor_label(t["upper"])
                    or _is_excluded_non_floor_datum(t["upper"])
                )
                for t in text_lines
            )
        ]
        if unmatched_clusters:
            if len(unmatched_clusters) > _MAX_PARTIAL_OCR_UNMATCHED_DATUMS:
                unmatched_clusters.sort(
                    key=lambda c: (-float(c.get("covered", c.get("span", 0.0))), -float(c.get("span", 0.0)))
                )
                unmatched_clusters = unmatched_clusters[:_MAX_PARTIAL_OCR_UNMATCHED_DATUMS]
            unmatched_coords = {float(cl["coord"]) for cl in unmatched_clusters}
            ocr_lines = _run_optional_ocr_on_crop(
                pdf_path,
                png_path,
                page_info,
                bounds,
                datum_clusters=datum_clusters,
                target_coords=unmatched_coords,
                y_match_tol=y_match_tol,
                context_lines=text_lines,
            )
            if ocr_lines:
                for ol in ocr_lines:
                    ol.setdefault("source", "ocr")
                text_lines.extend(ocr_lines)
                all_structural_lines = _tag_ceilings_and_structural(text_lines)

    # If AutoCAD elevation uses short datum ticks instead of full-width lines, synthesize clusters from labels
    if not datum_clusters and all_structural_lines:
        seen_ys: list[float] = []
        for t in sorted(all_structural_lines, key=lambda item: -item["cy"]):
            if not any(abs(t["cy"] - sy) <= 22.0 for sy in seen_ys):
                seen_ys.append(t["cy"])
                datum_clusters.append({"coord": t["cy"], "span": min_datum_span})

    datum_clusters.sort(key=lambda c: -c["coord"])

    right_elev_lines = [
        (t, val)
        for t in text_lines
        if (val := _parse_elevation_m(t["text"])) is not None
    ]
    story_dim_lines = _collect_story_dim_lines(text_lines)

    candidates: list[DetectedLevel] = []
    global_warnings: list[str] = []
    conflict_keys: set[str] = set()
    ocr_level_ids: set[str] = set()

    split_col_x = _detect_side_by_side_label_columns(all_structural_lines, bx0, bw)
    if split_col_x is not None:
        left_cands, left_warns = _extract_candidates_for_view(
            datum_clusters=datum_clusters,
            text_lines=[t for t in text_lines if float(t["cx"]) <= split_col_x],
            all_structural_lines=[t for t in all_structural_lines if float(t["cx"]) <= split_col_x],
            right_elev_lines=[(t, v) for t, v in right_elev_lines if float(t["cx"]) <= split_col_x],
            story_dim_lines=[(t, v) for t, v in story_dim_lines if float(t["cx"]) <= split_col_x],
            bw=max(split_col_x - bx0, 1.0),
            bx0=bx0,
            right_elev_x=bx0 + max(split_col_x - bx0, 1.0) * 0.45,
            page_number=page_info.page_number,
            region_id=region_id,
            y_match_tol=y_match_tol,
            calibration=calibration,
            auto_scale_note=auto_scale_note,
            ocr_level_ids=ocr_level_ids,
        )
        right_cands, right_warns = _extract_candidates_for_view(
            datum_clusters=datum_clusters,
            text_lines=[t for t in text_lines if float(t["cx"]) > split_col_x],
            all_structural_lines=[t for t in all_structural_lines if float(t["cx"]) > split_col_x],
            right_elev_lines=[(t, v) for t, v in right_elev_lines if float(t["cx"]) > split_col_x],
            story_dim_lines=[(t, v) for t, v in story_dim_lines if float(t["cx"]) > split_col_x],
            bw=max(bx1 - split_col_x, 1.0),
            bx0=split_col_x,
            right_elev_x=split_col_x + max(bx1 - split_col_x, 1.0) * 0.45,
            page_number=page_info.page_number,
            region_id=region_id,
            y_match_tol=y_match_tol,
            calibration=calibration,
            auto_scale_note=auto_scale_note,
            ocr_level_ids=ocr_level_ids,
        )
        for w in left_warns + right_warns:
            if w not in global_warnings:
                global_warnings.append(w)

        _verify_and_correct_elevation_collinearity(left_cands, ocr_level_ids, global_warnings)
        _verify_and_correct_elevation_collinearity(right_cands, ocr_level_ids, global_warnings)

        left_by_key: dict[str, list[DetectedLevel]] = {}
        for lc in left_cands:
            left_by_key.setdefault(_canonical_floor_key(lc.name), []).append(lc)
        right_by_key: dict[str, list[DetectedLevel]] = {}
        for rc in right_cands:
            right_by_key.setdefault(_canonical_floor_key(rc.name), []).append(rc)

        ordered_keys = list(dict.fromkeys([*(left_by_key.keys()), *(right_by_key.keys())]))
        for ckey in ordered_keys:
            l_list = left_by_key.get(ckey, [])
            r_list = right_by_key.get(ckey, [])
            if l_list and r_list:
                for idx_pair in range(max(len(l_list), len(r_list))):
                    if idx_pair < len(l_list) and idx_pair < len(r_list):
                        lc = l_list[idx_pair]
                        rc = r_list[idx_pair]
                        diff_m = abs(lc.elevation_m - rc.elevation_m)
                        if diff_m <= 0.05:
                            chosen = lc if lc.confidence >= rc.confidence else rc
                            candidates.append(chosen)
                        else:
                            msg = (
                                f"Elevation conflict across side-by-side views for "
                                f"'{_normalize_level_tag(lc.name)}' ({lc.elevation_m:+.2f} m vs "
                                f"{rc.elevation_m:+.2f} m) — split regions or verify datum."
                            )
                            if msg not in lc.warnings:
                                lc.warnings.append(msg)
                            if msg not in rc.warnings:
                                rc.warnings.append(msg)
                            if msg not in global_warnings:
                                global_warnings.append(msg)
                            conflict_keys.add(ckey)
                            candidates.append(lc)
                            candidates.append(rc)
                    elif idx_pair < len(l_list):
                        candidates.append(l_list[idx_pair])
                    else:
                        candidates.append(r_list[idx_pair])
            else:
                candidates.extend(l_list or r_list)
    else:
        candidates, view_warns = _extract_candidates_for_view(
            datum_clusters=datum_clusters,
            text_lines=text_lines,
            all_structural_lines=all_structural_lines,
            right_elev_lines=right_elev_lines,
            story_dim_lines=story_dim_lines,
            bw=bw,
            bx0=bx0,
            right_elev_x=right_elev_x,
            page_number=page_info.page_number,
            region_id=region_id,
            y_match_tol=y_match_tol,
            calibration=calibration,
            auto_scale_note=auto_scale_note,
            ocr_level_ids=ocr_level_ids,
        )
        for w in view_warns:
            if w not in global_warnings:
                global_warnings.append(w)
        _verify_and_correct_elevation_collinearity(candidates, ocr_level_ids, global_warnings)

    # Zero-dependency fallback when floor labels are stroked AutoCAD SHX outlines
    if not candidates and not all_structural_lines:
        if story_dim_lines and len(datum_clusters) >= 2:
            dim_levels, dim_warnings = _derive_levels_from_dim_chain_and_datums(
                datum_clusters=datum_clusters,
                text_lines=text_lines,
                story_dim_lines=story_dim_lines,
                page_number=page_info.page_number,
                region_id=region_id,
                bw=bw,
                y_match_tol=y_match_tol,
            )
            if len(dim_levels) >= 2:
                return dim_levels, dim_warnings

        if calibration is not None and calibration.pixels_per_m > 1.0:
            # Filter out datum lines tied to explicitly excluded non-floor text (NGL, CEILING, PARAPET)
            clean_shx_clusters: list[dict] = []
            for cl in datum_clusters:
                dy = cl["coord"]
                near_excl = any(
                    _is_excluded_non_floor_datum(t["upper"]) and abs(t["cy"] - dy) <= max(18.0, y_match_tol * 0.6)
                    for t in text_lines
                )
                if not near_excl:
                    clean_shx_clusters.append(cl)
            clean_shx_clusters.sort(key=lambda cl: -cl["coord"])
            kept_shx: list[dict] = []
            for cl in clean_shx_clusters:
                if not kept_shx:
                    kept_shx.append(cl)
                else:
                    gap_m = (kept_shx[-1]["coord"] - cl["coord"]) / calibration.pixels_per_m
                    if 1.8 <= gap_m <= 6.5:
                        kept_shx.append(cl)
            if len(kept_shx) >= 2:
                base_y = kept_shx[0]["coord"]
                shx_levels: list[DetectedLevel] = []
                for idx, cl in enumerate(kept_shx):
                    elev = round((base_y - cl["coord"]) / calibration.pixels_per_m, 2) if idx > 0 else 0.0
                    prev_e = shx_levels[-1].elevation_m if shx_levels else 0.0
                    sh_m = round(elev - prev_e, 2) if idx > 0 else None
                    if idx == 0:
                        nm = "GF"
                    elif idx == len(kept_shx) - 1:
                        nm = "ROOF"
                    else:
                        nm = f"{idx + 1}F"
                    shx_levels.append(
                        DetectedLevel(
                            level_id=_new_id("lvl"),
                            page_number=page_info.page_number,
                            region_id=region_id,
                            name=nm,
                            elevation_m=elev,
                            story_height_m=sh_m,
                            y_px=round(cl["coord"], 2),
                            confidence=0.65 if calibration.confirmed else 0.58,
                            review_status=ReviewStatus.PENDING,
                            engineer_approved=False,
                        )
                    )
                shx_warn = (
                    "Stroked AutoCAD SHX / raster elevation: auto-derived levels from calibrated datum line spacing — verify labels & elevations."
                    if calibration.confirmed
                    else (
                        auto_scale_note
                        or "Stroked AutoCAD SHX / raster elevation: auto-derived approximate levels from sheet scale callout — verify scale, labels & elevations."
                    )
                )
                return shx_levels, [shx_warn]

        return [], [
            "No selectable PDF text found (stroked AutoCAD SHX font) — add levels manually below or upload the .dxf file."
        ]

    # Sort ascending by elevation_m (tie-break bottom-to-top by descending y_px)
    candidates.sort(key=lambda l: (l.elevation_m, -l.y_px))

    # Filter out micro-step non-story slivers (gap < 1.50 m from adjacent kept structural floor),
    # preserving any flagged conflicting levels from side-by-side views so neither is silently lost.
    levels: list[DetectedLevel] = []
    for cand in candidates:
        if not levels:
            levels.append(cand)
            continue
        if _canonical_floor_key(cand.name) in conflict_keys:
            levels.append(cand)
            continue
        gap = cand.elevation_m - levels[-1].elevation_m
        if gap < MIN_STORY_STEP_M:
            prev = levels[-1]
            cand_prio = (cand.confidence, 1 if ("FLOOR" in cand.name.upper() or "ROOF DECK" in cand.name.upper()) else 0)
            prev_prio = (prev.confidence, 1 if ("FLOOR" in prev.name.upper() or "ROOF DECK" in prev.name.upper()) else 0)
            if cand_prio > prev_prio:
                levels[-1] = cand
            continue
        levels.append(cand)

    # Check duplicate level tags across kept structural floor levels (excluding already-explained view conflicts)
    tag_counts: dict[str, int] = {}
    for lvl in levels:
        if _canonical_floor_key(lvl.name) in conflict_keys:
            continue
        tag = _normalize_level_tag(lvl.name)
        tag_counts[tag] = tag_counts.get(tag, 0) + 1
    for lvl in levels:
        if _canonical_floor_key(lvl.name) in conflict_keys:
            continue
        tag = _normalize_level_tag(lvl.name)
        if tag_counts.get(tag, 0) > 1:
            msg = f"Duplicate level label detected: '{tag}'."
            if msg not in lvl.warnings:
                lvl.warnings.append(msg)
            if msg not in global_warnings:
                global_warnings.append(msg)

    # Guarded GF base-offset normalization (e.g. GF +0.45 above NGL +0.00 -> GF 0.00)
    _normalize_gf_base_offset(levels, global_warnings)

    # Strictly compute floor-to-floor story_height_m between consecutive kept structural levels
    for idx, lvl in enumerate(levels):
        if idx == 0:
            lvl.story_height_m = None
        else:
            diff = round(lvl.elevation_m - levels[idx - 1].elevation_m, 4)
            lvl.story_height_m = diff
            if diff > 10.0:
                msg = f"Unusually large story height ({diff:.2f} m) above '{levels[idx - 1].name}' — verify elevations."
                if msg not in lvl.warnings:
                    lvl.warnings.append(msg)
                if msg not in global_warnings:
                    global_warnings.append(msg)

    return levels, global_warnings


# Backward-compatible aliases
extract_vector = detect_vector_elements
extract_raster = detect_raster_elements


class ExperimentalVLMDetector:
    """
    Experimental Vision-Language Model (VLM) detector placeholder interface.

    Intentionally does not invoke external APIs or fabricate structural geometry.
    """

    provider_name: str = "unconfigured"
    model_name: str = "placeholder"
    is_configured: bool = False

    def detect(
        self,
        png_path: Path,
        page_info: PageInfo,
        calibration: ScaleCalibration | None = None,
    ) -> DetectionOutput:
        _ = (png_path, page_info, calibration)
        return DetectionOutput(
            method_used="vlm_placeholder",
            grids=[],
            columns=[],
            notice=(
                "Experimental VLM detection is a placeholder interface only "
                "(NOT_CONFIGURED). No vision model was invoked and no structural "
                "elements were fabricated. Use Vector or Raster extraction, or place columns manually."
            ),
        )


_OPENING_STAIR_RE = re.compile(r"\b(STAIR(?:S|WELL|WAY)?|UP|DN|DOWN)\b", re.IGNORECASE)
_OPENING_AIRWELL_RE = re.compile(r"\b(AIR\s*WELL|AIRWELL|LIGHT\s*WELL)\b", re.IGNORECASE)
_OPENING_SHAFT_RE = re.compile(r"\b(OPEN(?:ING)?(?:\s+(?:TO\s+)?BELOW)?|VOID|SHAFT|ATRIUM|ELEVATOR|LIFT)\b", re.IGNORECASE)
_SLAB_LABEL_RE = re.compile(
    r"^(?:SOG|S\s*-?\s*\d+[A-Z]?|SLAB(?:\s*ON\s*GRADE)?|FS\s*-?\s*\d*|2WS|1WS|CS\s*-?\s*\d*|RS\s*-?\s*\d*)$",
    re.IGNORECASE,
)
_BEAM_TAG_RE = re.compile(r"^(?:B|DB|GB|TB|CB|RB|FB|IB|SB)\s*-?\s*\d+[A-Z]?$", re.IGNORECASE)


def detect_openings_and_stairs(
    pdf_path: Path,
    page_info: PageInfo,
    calibration: ScaleCalibration | None = None,
    region: PlanRegion | None = None,
    pixels_per_meter: float | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> list[DetectedOpening]:
    """
    Automatically detect floor openings (stairwells, airwells, shafts/voids) on vector PDF plans:
      1. Text-anchored openings ('STAIR', 'UP'/'DN', 'AIRWELL', 'OPEN BELOW', 'VOID', 'SHAFT')
         matched to enclosing rectangular/polygonal boundaries or synthesized around the label.
      2. Diagonal X-cross pairs (classic architectural void/airwell symbol) even without text.
      3. Parallel evenly-spaced stair-tread line clusters (4+ parallel strokes = stairwell).
    Proposed openings default to PENDING (engineer_approved=False) for quick 1-click review.
    """
    if not pdf_path.is_file():
        return []
    bx0, by0, bx1, by1 = _region_bounds(page_info, region)
    bw = max(bx1 - bx0, 1.0)
    bh = max(by1 - by0, 1.0)
    excl_boxes = _exclude_region_boxes(exclude_regions)

    ppm = (
        pixels_per_meter
        if (pixels_per_meter is not None and pixels_per_meter > 1.0)
        else (calibration.pixels_per_m if calibration is not None else None)
    )
    min_dim_px = max(ppm * 0.75, 16.0) if ppm else max(min(bw, bh) * 0.03, 18.0)
    max_dim_px = min(ppm * 9.0, max(bw, bh) * 0.45) if ppm else max(bw, bh) * 0.35

    doc = pymupdf.open(str(pdf_path))
    try:
        if page_info.page_number < 1 or page_info.page_number > len(doc):
            return []
        page = doc[page_info.page_number - 1]
        xform = PageCoordinateTransform(page, page_info)

        # Collect vector rectangles, diagonal segments, and short orthogonal segments
        rect_boxes: list[tuple[float, float, float, float]] = []
        diag_segs: list[tuple[float, float, float, float]] = []
        h_treads: list[tuple[float, float, float]] = []  # (y, x0, x1)
        v_treads: list[tuple[float, float, float]] = []  # (x, y0, y1)

        for drawing in page.get_drawings():
            drect = drawing.get("rect")
            if drect is not None:
                rx0, ry0, rx1, ry1 = xform.rect_to_px(drect)
                rw, rh = rx1 - rx0, ry1 - ry0
                if (
                    rx0 >= bx0 - 4 and rx1 <= bx1 + 4 and ry0 >= by0 - 4 and ry1 <= by1 + 4
                    and min_dim_px <= rw <= max_dim_px and min_dim_px <= rh <= max_dim_px
                    and not _point_in_any_box(0.5 * (rx0 + rx1), 0.5 * (ry0 + ry1), excl_boxes)
                ):
                    rect_boxes.append((rx0, ry0, rx1, ry1))

            for item in drawing.get("items", []):
                op = item[0]
                if op == "l":
                    p1, p2 = item[1], item[2]
                    x1, y1 = xform.point_to_px(p1)
                    x2, y2 = xform.point_to_px(p2)
                    mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                    if not (bx0 <= mx <= bx1 and by0 <= my <= by1):
                        continue
                    if _point_in_any_box(mx, my, excl_boxes):
                        continue
                    dx, dy = abs(x2 - x1), abs(y2 - y1)
                    seg_l = hypot(dx, dy)
                    if seg_l < min_dim_px * 0.65 or seg_l > max_dim_px * 1.4:
                        continue
                    if dx > 6.0 and dy > 6.0 and 0.25 <= (dy / dx) <= 4.0:
                        diag_segs.append((x1, y1, x2, y2))
                    elif dy <= 2.0 and min_dim_px * 0.7 <= dx <= (ppm * 2.5 if ppm else bw * 0.18):
                        h_treads.append((my, min(x1, x2), max(x1, x2)))
                    elif dx <= 2.0 and min_dim_px * 0.7 <= dy <= (ppm * 2.5 if ppm else bh * 0.18):
                        v_treads.append((mx, min(y1, y2), max(y1, y2)))

        # Collect text inside region (words + dict lines so rotated/spaced 'AIRWELL' is caught)
        label_hits: list[tuple[str, str, float, float]] = []  # (category, label, cx, cy)
        slab_hits: list[tuple[float, float]] = []
        seen_label_pts: set[tuple[str, int, int]] = set()

        def _classify_text_hit(raw_txt: str, cx: float, cy: float) -> None:
            txt = raw_txt.strip()
            if not txt:
                return
            collapsed = re.sub(r"\s+", "", txt)
            if _SLAB_LABEL_RE.match(txt) or _SLAB_LABEL_RE.match(collapsed):
                slab_hits.append((cx, cy))
                return
            hit: tuple[str, str] | None = None
            if _OPENING_AIRWELL_RE.search(txt) or _OPENING_AIRWELL_RE.search(collapsed):
                hit = ("airwell", "AIRWELL")
            elif _OPENING_STAIR_RE.search(txt) or _OPENING_STAIR_RE.search(collapsed):
                hit = ("stairwell", "STAIR")
            elif _OPENING_SHAFT_RE.search(txt) or _OPENING_SHAFT_RE.search(collapsed):
                hit = ("shaft_other", collapsed.upper()[:14])
            if hit is not None:
                key = (hit[0], round(cx / 12.0), round(cy / 12.0))
                if key not in seen_label_pts:
                    seen_label_pts.add(key)
                    label_hits.append((hit[0], hit[1], cx, cy))

        for w in page.get_text("words") or []:
            wx0, wy0, wx1, wy1 = xform.bbox_to_px(w[0], w[1], w[2], w[3])
            wtxt = str(w[4])
            cx, cy = 0.5 * (wx0 + wx1), 0.5 * (wy0 + wy1)
            if not (bx0 <= cx <= bx1 and by0 <= cy <= by1):
                continue
            if _point_in_any_box(cx, cy, excl_boxes):
                continue
            _classify_text_hit(wtxt, cx, cy)

        # Also inspect text dict lines (captures rotated 90/270 deg and letter-spaced CAD labels like 'A I R W E L L')
        tdict = page.get_text("dict") or {}
        for blk in tdict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                bbox = ln.get("bbox")
                if not bbox or len(bbox) != 4:
                    continue
                lx0, ly0, lx1, ly1 = xform.bbox_to_px(bbox[0], bbox[1], bbox[2], bbox[3])
                cx, cy = 0.5 * (lx0 + lx1), 0.5 * (ly0 + ly1)
                if not (bx0 <= cx <= bx1 and by0 <= cy <= by1):
                    continue
                if _point_in_any_box(cx, cy, excl_boxes):
                    continue
                ltxt = "".join(str(sp.get("text", "")) for sp in ln.get("spans", []))
                _classify_text_hit(ltxt, cx, cy)

        raw_proposals: list[tuple[str, str, tuple[float, float, float, float]]] = []

        # Collect orthogonal wall segments for open-line stairwell/airwell ray-casting
        h_walls: list[tuple[float, float, float]] = []  # (y, x_min, x_max)
        v_walls: list[tuple[float, float, float]] = []  # (x, y_min, y_max)
        for d in page.get_drawings():
            for item in d.get("items", []):
                if item[0] == "l":
                    x1, y1 = xform.point_to_px(item[1])
                    x2, y2 = xform.point_to_px(item[2])
                    dx, dy = abs(x2 - x1), abs(y2 - y1)
                    if dx >= min_dim_px * 0.5 and dy <= 3.0:
                        h_walls.append((0.5 * (y1 + y2), min(x1, x2), max(x1, x2)))
                    elif dy >= min_dim_px * 0.5 and dx <= 3.0:
                        v_walls.append((0.5 * (x1 + x2), min(y1, y2), max(y1, y2)))

        # Signal 1: Enclosing vector rectangle (or ray-cast to 4 surrounding orthogonal wall lines)
        for cat, lbl, cx, cy in label_hits:
            enclosing = [
                rb for rb in rect_boxes
                if rb[0] <= cx <= rb[2] and rb[1] <= cy <= rb[3]
            ]
            if enclosing:
                best = min(enclosing, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
                raw_proposals.append((cat, lbl, best))
            else:
                left_cands = [x for (x, y0, y1) in v_walls if x < cx - 4 and y0 - 8 <= cy <= y1 + 8]
                right_cands = [x for (x, y0, y1) in v_walls if x > cx + 4 and y0 - 8 <= cy <= y1 + 8]
                top_cands = [y for (y, x0, x1) in h_walls if y < cy - 4 and x0 - 8 <= cx <= x1 + 8]
                bot_cands = [y for (y, x0, x1) in h_walls if y > cy + 4 and x0 - 8 <= cx <= x1 + 8]
                if left_cands and right_cands and top_cands and bot_cands:
                    rx0, rx1 = max(left_cands), min(right_cands)
                    ry0, ry1 = max(top_cands), min(bot_cands)
                    rw, rh = rx1 - rx0, ry1 - ry0
                    if min_dim_px <= rw <= max_dim_px and min_dim_px <= rh <= max_dim_px:
                        raw_proposals.append((cat, lbl, (rx0, ry0, rx1, ry1)))

        # Signal 2: Labeled Diagonal X-cross pairs ONLY (never tag unlabeled SOG/two-way slab X-symbols)
        used_diag: set[int] = set()
        for i in range(len(diag_segs)):
            if i in used_diag:
                continue
            x1a, y1a, x2a, y2a = diag_segs[i]
            sa = (y2a - y1a) * (x2a - x1a)
            mxa, mya = 0.5 * (x1a + x2a), 0.5 * (y1a + y2a)
            ba = (min(x1a, x2a), min(y1a, y2a), max(x1a, x2a), max(y1a, y2a))
            if (ba[2] - ba[0]) < min_dim_px or (ba[3] - ba[1]) < min_dim_px:
                continue
            for j in range(i + 1, len(diag_segs)):
                if j in used_diag:
                    continue
                x1b, y1b, x2b, y2b = diag_segs[j]
                sb = (y2b - y1b) * (x2b - x1b)
                if sa * sb >= 0:
                    continue
                mxb, myb = 0.5 * (x1b + x2b), 0.5 * (y1b + y2b)
                if hypot(mxa - mxb, mya - myb) <= max(10.0, 0.12 * (ba[2] - ba[0])):
                    bb = (min(x1b, x2b), min(y1b, y2b), max(x1b, x2b), max(y1b, y2b))
                    u_box = (min(ba[0], bb[0]), min(ba[1], bb[1]), max(ba[2], bb[2]), max(ba[3], bb[3]))
                    if (u_box[2] - u_box[0]) <= max_dim_px and (u_box[3] - u_box[1]) <= max_dim_px:
                        matched_hit: tuple[str, str] | None = None
                        for lcat, llbl, lcx, lcy in label_hits:
                            if u_box[0] - 12 <= lcx <= u_box[2] + 12 and u_box[1] - 12 <= lcy <= u_box[3] + 12:
                                matched_hit = (lcat, llbl)
                                break
                        if matched_hit is not None:
                            raw_proposals.append((matched_hit[0], matched_hit[1], u_box))
                        used_diag.add(i)
                        used_diag.add(j)
                        break

        # Signal 3: Parallel evenly-spaced stair-tread clusters (4+ parallel strokes)
        def _find_tread_boxes(treads: list[tuple[float, float, float]], horizontal: bool) -> list[tuple[float, float, float, float]]:
            out_boxes: list[tuple[float, float, float, float]] = []
            # Group treads with similar span [s0, s1]
            treads_sorted = sorted(treads, key=lambda t: (round(t[1] / 12.0), t[0]))
            used_t: set[int] = set()
            for i in range(len(treads_sorted)):
                if i in used_t:
                    continue
                c0, s0, s1 = treads_sorted[i]
                span_w = s1 - s0
                grp = [i]
                for j in range(i + 1, len(treads_sorted)):
                    if j in used_t:
                        continue
                    cj, sj0, sj1 = treads_sorted[j]
                    if abs(sj0 - s0) <= max(8.0, span_w * 0.18) and abs(sj1 - s1) <= max(8.0, span_w * 0.18):
                        gap = cj - treads_sorted[grp[-1]][0]
                        min_gap = (ppm * 0.16) if ppm else 4.0
                        max_gap = (ppm * 0.45) if ppm else 28.0
                        if min_gap <= gap <= max_gap:
                            grp.append(j)
                if len(grp) >= 4:
                    for idx_g in grp:
                        used_t.add(idx_g)
                    cs = [treads_sorted[k][0] for k in grp]
                    ss0 = min(treads_sorted[k][1] for k in grp)
                    ss1 = max(treads_sorted[k][2] for k in grp)
                    box = (ss0, min(cs), ss1, max(cs)) if horizontal else (min(cs), ss0, max(cs), ss1)
                    if (box[2] - box[0]) >= min_dim_px and (box[3] - box[1]) >= min_dim_px:
                        out_boxes.append(box)
            return out_boxes

        for tb in _find_tread_boxes(h_treads, True) + _find_tread_boxes(v_treads, False):
            raw_proposals.append(("stairwell", "STAIR", tb))

        # Reject any proposal box that contains a slab label (SOG, S1, S2, SLAB) unless an
        # explicit opening keyword is also strictly inside that box.
        filtered_proposals: list[tuple[str, str, tuple[float, float, float, float]]] = []
        for cat, lbl, box in raw_proposals:
            has_slab = any(box[0] <= scx <= box[2] and box[1] <= scy <= box[3] for scx, scy in slab_hits)
            has_opening_lbl = any(
                box[0] <= lcx <= box[2] and box[1] <= lcy <= box[3]
                for _, _, lcx, lcy in label_hits
            )
            if has_slab and not has_opening_lbl:
                continue
            filtered_proposals.append((cat, lbl, box))

        # Deduplicate overlapping opening boxes via IoU
        kept: list[tuple[str, str, tuple[float, float, float, float]]] = []
        for cat, lbl, box in filtered_proposals:
            dup = False
            b_dict = {"x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3]}
            for _, _, kbox in kept:
                k_dict = {"x0": kbox[0], "y0": kbox[1], "x1": kbox[2], "y1": kbox[3]}
                if _box_iou(b_dict, k_dict) >= 0.40:
                    dup = True
                    break
            if not dup:
                kept.append((cat, lbl, box))

        floor_lbl = region.floor_level if region is not None else ""
        results: list[DetectedOpening] = []
        for idx, (cat, lbl, (x0, y0, x1, y1)) in enumerate(kept, start=1):
            results.append(
                DetectedOpening(
                    opening_id=_new_id("opn"),
                    page_number=page_info.page_number,
                    region_id=region.region_id if region is not None else None,
                    floor_level=floor_lbl,
                    category=cat,
                    label=f"{lbl}-{idx}",
                    polygon_px=[
                        PointPx(x_px=round(x0, 2), y_px=round(y0, 2)),
                        PointPx(x_px=round(x1, 2), y_px=round(y0, 2)),
                        PointPx(x_px=round(x1, 2), y_px=round(y1, 2)),
                        PointPx(x_px=round(x0, 2), y_px=round(y1, 2)),
                    ],
                    review_status=ReviewStatus.PENDING,
                    engineer_approved=False,
                )
            )
        return results
    finally:
        doc.close()


def run_detection(
    pdf_path: Path,
    png_path: Path,
    page_info: PageInfo,
    calibration: ScaleCalibration | None = None,
    method: DetectionMethod = "auto",
    options: ExtractionOptions | None = None,
    region: PlanRegion | None = None,
    existing_grids: list[GridCandidate] | None = None,
    existing_columns: list[ColumnCandidate] | None = None,
    openings: list[DetectedOpening] | None = None,
    pixels_per_meter: float | None = None,
    origin_px: PointPx | None = None,
    exclude_regions: list[PlanRegion] | None = None,
) -> DetectionOutput:
    """Dispatch page detection across vector (PyMuPDF), raster (OpenCV), and VLM placeholder."""
    opts = options if options is not None else ExtractionOptions()
    if method == "vlm":
        return ExperimentalVLMDetector().detect(png_path, page_info, calibration)
    if method == "vector":
        res = detect_vector_elements(
            pdf_path,
            page_info,
            calibration,
            options=opts,
            region=region,
            png_path=png_path,
            existing_grids=existing_grids,
            existing_columns=existing_columns,
            openings=openings,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )
        if opts.detect_openings:
            res.openings = detect_openings_and_stairs(
                pdf_path, page_info, calibration=calibration, region=region,
                pixels_per_meter=pixels_per_meter, exclude_regions=exclude_regions,
            )
        return res
    if method == "raster":
        return detect_raster_elements(
            png_path,
            page_info,
            calibration,
            options=opts,
            region=region,
            existing_grids=existing_grids,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )

    if page_info.classification == "vector":
        result = detect_vector_elements(
            pdf_path,
            page_info,
            calibration,
            options=opts,
            region=region,
            png_path=png_path,
            existing_grids=existing_grids,
            existing_columns=existing_columns,
            openings=openings,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )
        if result.grids or result.columns or result.beams:
            if opts.detect_openings:
                result.openings = detect_openings_and_stairs(
                    pdf_path, page_info, calibration=calibration, region=region,
                    pixels_per_meter=pixels_per_meter, exclude_regions=exclude_regions,
                )
            return result
        fallback = detect_raster_elements(
            png_path,
            page_info,
            calibration,
            options=opts,
            region=region,
            existing_grids=existing_grids,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )
        fallback.method_used = "raster_fallback"
        return fallback

    if page_info.classification == "hybrid":
        vec = detect_vector_elements(
            pdf_path,
            page_info,
            calibration,
            options=opts,
            region=region,
            png_path=png_path,
            existing_grids=existing_grids,
            existing_columns=existing_columns,
            openings=openings,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )
        if vec.grids or vec.columns or vec.beams:
            if opts.detect_openings:
                vec.openings = detect_openings_and_stairs(
                    pdf_path, page_info, calibration=calibration, region=region,
                    pixels_per_meter=pixels_per_meter, exclude_regions=exclude_regions,
                )
            return vec
        ras = detect_raster_elements(
            png_path,
            page_info,
            calibration,
            options=opts,
            region=region,
            existing_grids=existing_grids,
            pixels_per_meter=pixels_per_meter,
            origin_px=origin_px,
            exclude_regions=exclude_regions,
        )
        ras.method_used = "raster_fallback"
        return ras

    return detect_raster_elements(
        png_path,
        page_info,
        calibration,
        options=opts,
        region=region,
        existing_grids=existing_grids,
        pixels_per_meter=pixels_per_meter,
        origin_px=origin_px,
        exclude_regions=exclude_regions,
    )
