from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from uuid import uuid4

import pymupdf

from .. import storage
from ..geometry.generator import (
    _cluster_coords,
    _is_roof_framing_level_id,
    _side_is_connected,
)
from ..geometry.validator import validate_structural_model
from ..models import (
    AnalyticalMember,
    AnalyticalNode,
    Column,
    GeometryGenerationOptions,
    GridLine,
    Grids,
    Level,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    SectionDefinition,
    SlabPanel,
    SlabPropertyAssignment,
    StructuralModelState,
)
from .inspector import DEFAULT_RENDER_DPI
from .schemas import (
    BeamCandidate,
    ColumnCandidate,
    DetectedLevel,
    GridCandidate,
    ImportDocumentState,
    LengthUnit,
    PageInfo,
    PlanRegion,
    PointPx,
    ReviewStatus,
    ScaleCalibration,
)
from . import service as pdf_service

_LENGTH_UNIT_TO_M: dict[str, tuple[LengthUnit, float]] = {
    "METER": ("m", 1.0),
    "METERS": ("m", 1.0),
    "METRE": ("m", 1.0),
    "METRES": ("m", 1.0),
    "M": ("m", 1.0),
    "MM": ("mm", 0.001),
    "MMS": ("mm", 0.001),
    "MILLIMETER": ("mm", 0.001),
    "MILLIMETERS": ("mm", 0.001),
    "CM": ("cm", 0.01),
    "CMS": ("cm", 0.01),
    "CENTIMETER": ("cm", 0.01),
    "CENTIMETERS": ("cm", 0.01),
    "FEET": ("ft", 0.3048),
    "FOOT": ("ft", 0.3048),
    "FT": ("ft", 0.3048),
    "INCH": ("in", 0.0254),
    "INCHES": ("in", 0.0254),
    "IN": ("in", 0.0254),
}

_FORCE_UNIT_TO_KN: dict[str, float] = {
    "KN": 1.0,
    "KNS": 1.0,
    "NEWTON": 0.001,
    "NEWTONS": 0.001,
    "N": 0.001,
    "KIP": 4.4482216,
    "KIPS": 4.4482216,
    "POUND": 0.0044482216,
    "POUNDS": 0.0044482216,
    "LB": 0.0044482216,
    "LBS": 0.0044482216,
    "KG": 0.00980665,
    "KGS": 0.00980665,
    "MTON": 9.80665,
    "MTONS": 9.80665,
    "TON": 9.80665,
    "TONS": 9.80665,
}

_SECTION_HEADERS = (
    "JOINT COORDINATES",
    "MEMBER INCIDENCES",
    "ELEMENT INCIDENCES",
    "DEFINE GROUP",
    "START GROUP DEFINITION",
    "END GROUP DEFINITION",
    "DEFINE MATERIAL",
    "END DEFINE MATERIAL",
    "MEMBER PROPERTY",
    "ELEMENT PROPERTY",
    "CONSTANTS",
    "SUPPORTS",
    "MEMBER RELEASE",
    "MEMBER OFFSET",
    "MEMBER TENSION",
    "MEMBER COMPRESSION",
    "MEMBER TRUSS",
    "DEFINE UBC",
    "DEFINE WIND",
    "LOAD ",
    "LOAD COMB",
    "PERFORM ANALYSIS",
    "PARAMETER",
    "START CONCRETE DESIGN",
    "FINISH",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _index_to_letters(idx: int) -> str:
    """0 -> A, 1 -> B, ..., 25 -> Z, 26 -> AA."""
    out = ""
    n = idx
    while True:
        out = chr(ord("A") + (n % 26)) + out
        n = n // 26 - 1
        if n < 0:
            break
    return out


@dataclass
class ParsedStaadModel:
    nodes: dict[int, tuple[float, float, float]] = field(default_factory=dict)  # nid -> (x_m, y_m_vert, z_m_planY)
    members: dict[int, tuple[int, int]] = field(default_factory=dict)  # mid -> (start_nid, end_nid)
    supports: dict[int, str] = field(default_factory=dict)  # nid -> "FIXED" | "PINNED"
    member_sections_mm: dict[int, tuple[float, float, str]] = field(default_factory=dict)  # mid -> (width_mm, depth_mm, raw_label)
    member_beta_deg: dict[int, float] = field(default_factory=dict)
    member_releases: dict[int, tuple[bool, bool]] = field(default_factory=dict)  # mid -> (rel_start, rel_end)
    groups: dict[str, list[int]] = field(default_factory=dict)
    z_up: bool = False
    detected_unit: LengthUnit = "m"
    ec_kn_m2: float | None = None
    poisson: float | None = None
    density_kn_m3: float | None = None
    warnings: list[str] = field(default_factory=list)


def _preprocess_staad_lines(raw_text: str) -> list[str]:
    """Strip STAAD comments (* ... and /* ... */) and join '-' continuation lines."""
    # Remove C-style block comments if any
    cleaned = re.sub(r"/\*.*?\*/", "", raw_text, flags=re.DOTALL)
    raw_lines = cleaned.splitlines()
    joined: list[str] = []
    buf = ""
    for line in raw_lines:
        s = line.strip()
        if not s or s.startswith("*"):
            continue
        # Strip inline '*' comment (not inside quotes)
        if "*" in s:
            s = s.split("*", 1)[0].strip()
            if not s:
                continue
        if buf:
            buf = f"{buf} {s}"
        else:
            buf = s
        if buf.endswith("-"):
            buf = buf[:-1].rstrip()
            continue
        joined.append(buf)
        buf = ""
    if buf:
        joined.append(buf)
    return joined


def _expand_staad_id_list(
    tokens: list[str],
    all_ids: list[int],
    groups: dict[str, list[int]],
) -> list[int]:
    """Expand STAAD ID list tokens: '1 2 5 TO 10 BY 2 ALL _COL' -> list[int]."""
    out: list[int] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i].upper()
        if tok == "ALL":
            out.extend(all_ids)
            i += 1
            continue
        if tok.startswith("_") and tok in groups:
            out.extend(groups[tok])
            i += 1
            continue
        if re.fullmatch(r"\d+", tok):
            start_v = int(tok)
            if i + 2 < n and tokens[i + 1].upper() == "TO" and re.fullmatch(r"\d+", tokens[i + 2]):
                end_v = int(tokens[i + 2])
                step = 1
                i += 3
                if i + 1 < n and tokens[i].upper() == "BY" and re.fullmatch(r"\d+", tokens[i + 1]):
                    step = max(1, int(tokens[i + 1]))
                    i += 2
                span_count = abs(end_v - start_v) // step + 1
                if span_count > 100_000:
                    raise ValueError(
                        f"STAAD ID range {start_v} TO {end_v} BY {step} expands to {span_count:,} IDs "
                        "(maximum allowed is 100,000)."
                    )
                if start_v <= end_v:
                    out.extend(range(start_v, end_v + 1, step))
                else:
                    out.extend(range(start_v, end_v - 1, -step))
            else:
                out.append(start_v)
                i += 1
            continue
        # Stop on non-list keyword
        i += 1
    # Deduplicate preserving order
    seen: set[int] = set()
    uniq: list[int] = []
    for v in out:
        if v not in seen:
            seen.add(v)
            uniq.append(v)
    return uniq


def parse_staad_std(raw_text: str) -> ParsedStaadModel:
    """
    Deterministically parse a STAAD.Pro .std text file into normalized SI coordinates
    (meters, Y-vertical up, X/Z horizontal plan), member connectivity, supports, and
    prismatic section properties (YD/ZD in mm).
    """
    lines = _preprocess_staad_lines(raw_text)
    if not lines:
        raise ValueError("STAAD .std file is empty or contains only comments.")

    parsed = ParsedStaadModel()
    len_unit: LengthUnit = "m"
    len_to_m: float = 1.0
    force_to_kn: float = 1.0
    section = ""
    current_group: str | None = None
    current_group_kind: str = "MEMBER"
    in_material_concrete = False
    ignored_counts: dict[str, int] = {}
    coerced_table_sections: set[str] = set()
    simplified_supports_count = 0
    truss_members_count = 0

    for line in lines:
        up = line.upper().strip()
        toks = up.split()
        if not toks:
            continue

        # Global directives
        if up.startswith("SET Z UP"):
            parsed.z_up = True
            continue

        if toks[0] == "UNIT":
            for t in toks[1:]:
                if t in _LENGTH_UNIT_TO_M:
                    len_unit, len_to_m = _LENGTH_UNIT_TO_M[t]
                    parsed.detected_unit = len_unit
                elif t in _FORCE_UNIT_TO_KN:
                    force_to_kn = _FORCE_UNIT_TO_KN[t]
            continue

        # Section switches
        if up.startswith("JOINT COORDINATES"):
            section = "JOINT_COORDINATES"
            continue
        if up.startswith("MEMBER INCIDENCES"):
            section = "MEMBER_INCIDENCES"
            continue
        if up.startswith("ELEMENT INCIDENCES"):
            section = "OTHER"
            ignored_counts["ELEMENT INCIDENCES (plates/solids)"] = ignored_counts.get("ELEMENT INCIDENCES (plates/solids)", 0) + 1
            continue
        if up.startswith("START GROUP DEFINITION") or up.startswith("DEFINE GROUP"):
            section = "GROUP"
            current_group = None
            continue
        if up.startswith("END GROUP DEFINITION"):
            section = ""
            current_group = None
            continue
        if up.startswith("DEFINE MATERIAL"):
            section = "MATERIAL"
            in_material_concrete = False
            continue
        if up.startswith("END DEFINE MATERIAL"):
            section = ""
            in_material_concrete = False
            continue
        if up.startswith("MEMBER PROPERTY"):
            section = "MEMBER_PROPERTY"
            continue
        if up.startswith("CONSTANTS"):
            section = "CONSTANTS"
            continue
        if up.startswith("SUPPORTS"):
            section = "SUPPORTS"
            continue
        if up.startswith("MEMBER RELEASE"):
            section = "MEMBER_RELEASE"
            continue
        if up.startswith("MEMBER TRUSS"):
            section = "MEMBER_TRUSS"
            continue
        _ignored_headers = (
            ("LOAD COMB", "LOAD COMB"),
            ("LOAD ", "LOAD cases"),
            ("DEFINE UBC", "DEFINE UBC"),
            ("DEFINE WIND", "DEFINE WIND"),
            ("MEMBER OFFSET", "MEMBER OFFSET"),
            ("ELEMENT PROPERTY", "ELEMENT PROPERTY"),
            ("MEMBER TENSION", "MEMBER TENSION"),
            ("MEMBER COMPRESSION", "MEMBER COMPRESSION"),
        )
        _matched_ignored = next((lbl for h, lbl in _ignored_headers if up.startswith(h)), None)
        if _matched_ignored is not None:
            section = "OTHER"
            ignored_counts[_matched_ignored] = ignored_counts.get(_matched_ignored, 0) + 1
            continue
        if any(up.startswith(h) for h in ("PERFORM ANALYSIS", "PARAMETER", "START CONCRETE DESIGN", "FINISH")):
            section = "OTHER"
            continue

        # Parse active section contents
        if section == "JOINT_COORDINATES":
            for entry in line.split(";"):
                parts = entry.strip().split()
                if len(parts) < 3:
                    continue
                try:
                    nid = int(parts[0])
                    c1 = float(parts[1]) * len_to_m
                    c2 = float(parts[2]) * len_to_m
                    c3 = (float(parts[3]) * len_to_m) if len(parts) >= 4 else 0.0
                except ValueError:
                    continue
                if parsed.z_up:
                    # STAAD Z-up: (X, planY, vertZ) -> internal (x_m=X, y_m=vertZ, z_m=planY)
                    parsed.nodes[nid] = (round(c1, 4), round(c3, 4), round(c2, 4))
                else:
                    # STAAD standard Y-up: (X, vertY, planZ) -> internal (x_m=X, y_m=vertY, z_m=planZ)
                    parsed.nodes[nid] = (round(c1, 4), round(c2, 4), round(c3, 4))
            continue

        if section == "MEMBER_INCIDENCES":
            for entry in line.split(";"):
                parts = entry.strip().split()
                if len(parts) < 3:
                    continue
                try:
                    mid = int(parts[0])
                    n1 = int(parts[1])
                    n2 = int(parts[2])
                except ValueError:
                    continue
                if n1 != n2:
                    parsed.members[mid] = (n1, n2)
            continue

        if section == "GROUP":
            if toks[0] in ("FLOOR", "MEMBER", "JOINT", "BEAM", "COLUMN"):
                current_group_kind = "JOINT" if toks[0] == "JOINT" else "MEMBER"
                continue
            group_universe = list(parsed.nodes.keys()) if current_group_kind == "JOINT" else list(parsed.members.keys())
            if toks[0].startswith("_"):
                current_group = toks[0]
                parsed.groups.setdefault(current_group, [])
                rest = toks[1:]
                if rest:
                    parsed.groups[current_group].extend(
                        _expand_staad_id_list(rest, group_universe, parsed.groups)
                    )
            elif current_group is not None:
                parsed.groups[current_group].extend(
                    _expand_staad_id_list(toks, group_universe, parsed.groups)
                )
            continue

        if section == "MATERIAL":
            if "ISOTROPIC" in up:
                in_material_concrete = "CONCRETE" in up
            elif in_material_concrete:
                if toks[0] == "E" and len(toks) >= 2:
                    try:
                        val = float(toks[1])
                        parsed.ec_kn_m2 = round(val * force_to_kn / (len_to_m ** 2), 2)
                    except ValueError:
                        pass
                elif toks[0] == "POISSON" and len(toks) >= 2:
                    try:
                        val = float(toks[1])
                        if 0.05 < val < 0.49:
                            parsed.poisson = round(val, 4)
                    except ValueError:
                        pass
                elif toks[0] == "DENSITY" and len(toks) >= 2:
                    try:
                        val = float(toks[1])
                        parsed.density_kn_m3 = round(val * force_to_kn / (len_to_m ** 3), 4)
                    except ValueError:
                        pass
            continue

        if section == "MEMBER_PROPERTY":
            # Look for PRIS / PRISMATIC or TABLE ST
            pris_idx = next((i for i, t in enumerate(toks) if t.startswith("PRIS")), None)
            table_idx = next((i for i, t in enumerate(toks) if t == "TABLE"), None)
            if pris_idx is not None:
                id_toks = toks[:pris_idx]
                prop_toks = toks[pris_idx + 1 :]
                yd_m: float | None = None
                zd_m: float | None = None
                for k in range(len(prop_toks) - 1):
                    if prop_toks[k] == "YD":
                        try:
                            yd_m = float(prop_toks[k + 1]) * len_to_m
                        except ValueError:
                            pass
                    elif prop_toks[k] == "ZD":
                        try:
                            zd_m = float(prop_toks[k + 1]) * len_to_m
                        except ValueError:
                            pass
                if yd_m is not None and yd_m > 0:
                    if zd_m is None or zd_m <= 0:
                        zd_m = yd_m  # Circular / square column
                    w_mm = round(zd_m * 1000.0, 1)
                    d_mm = round(yd_m * 1000.0, 1)
                    lbl = f"{int(round(w_mm))}x{int(round(d_mm))}"
                    mids = _expand_staad_id_list(id_toks, list(parsed.members.keys()), parsed.groups)
                    for mid in mids:
                        parsed.member_sections_mm[mid] = (w_mm, d_mm, lbl)
            elif table_idx is not None and table_idx + 2 < len(toks):
                id_toks = toks[:table_idx]
                sec_name = toks[table_idx + 2]
                mids = _expand_staad_id_list(id_toks, list(parsed.members.keys()), parsed.groups)
                if mids:
                    coerced_table_sections.add(sec_name)
                for mid in mids:
                    parsed.member_sections_mm[mid] = (200.0, 300.0, sec_name)
            continue

        if section == "CONSTANTS":
            if toks[0] == "BETA" and len(toks) >= 4:
                try:
                    beta = float(toks[1])
                except ValueError:
                    beta = 0.0
                memb_idx = next((i for i, t in enumerate(toks) if t.startswith("MEMB")), None)
                if memb_idx is not None:
                    mids = _expand_staad_id_list(toks[memb_idx + 1 :], list(parsed.members.keys()), parsed.groups)
                    for mid in mids:
                        parsed.member_beta_deg[mid] = beta
            elif toks[0] == "E" and len(toks) >= 2 and parsed.ec_kn_m2 is None:
                try:
                    val = float(toks[1])
                    parsed.ec_kn_m2 = round(val * force_to_kn / (len_to_m ** 2), 2)
                except ValueError:
                    pass
            elif toks[0] == "POISSON" and len(toks) >= 2 and parsed.poisson is None:
                try:
                    val = float(toks[1])
                    if 0.05 < val < 0.49:
                        parsed.poisson = round(val, 4)
                except ValueError:
                    pass
            elif toks[0] == "DENSITY" and len(toks) >= 2 and parsed.density_kn_m3 is None:
                try:
                    val = float(toks[1])
                    parsed.density_kn_m3 = round(val * force_to_kn / (len_to_m ** 3), 4)
                except ValueError:
                    pass
            continue

        if section == "SUPPORTS":
            for entry in line.split(";"):
                etoks = entry.upper().strip().split()
                if not etoks:
                    continue
                sup_idx = next((i for i, t in enumerate(etoks) if t in ("FIXED", "PINNED", "ENFORCED")), None)
                if sup_idx is None:
                    continue
                sup_kw = etoks[sup_idx]
                sup_tail = " ".join(etoks[sup_idx:])
                if sup_kw == "PINNED":
                    sup_type = "PINNED"
                elif "BUT" in sup_tail and ("MX" in sup_tail or "MY" in sup_tail or "MZ" in sup_tail):
                    sup_type = "PINNED"
                    is_exact_pin = all(k in sup_tail for k in ("MX", "MY", "MZ")) and not any(
                        k in sup_tail for k in ("FX", "FY", "FZ", "KFX", "KFY", "KFZ", "KMX", "KMY", "KMZ")
                    )
                    if not is_exact_pin:
                        simplified_supports_count += 1
                else:
                    sup_type = "FIXED"
                    if "BUT" in sup_tail:
                        simplified_supports_count += 1
                nids = _expand_staad_id_list(etoks[:sup_idx], list(parsed.nodes.keys()), parsed.groups)
                for nid in nids:
                    parsed.supports[nid] = sup_type
            continue

        if section == "MEMBER_RELEASE":
            for entry in line.split(";"):
                etoks = entry.upper().strip().split()
                if not etoks:
                    continue
                kw_idx = next((i for i, t in enumerate(etoks) if t in ("START", "END")), None)
                if kw_idx is None:
                    continue
                tail = set(etoks[kw_idx:])
                has_moment_rel = bool(tail & {"MY", "MZ", "MP", "MX", "KFX", "KFY", "KFZ"}) or not (
                    tail & {"FX", "FY", "FZ"}
                )
                if not has_moment_rel:
                    continue
                is_s = "START" in tail
                is_e = "END" in tail
                mids = _expand_staad_id_list(etoks[:kw_idx], list(parsed.members.keys()), parsed.groups)
                for mid in mids:
                    prev_s, prev_e = parsed.member_releases.get(mid, (False, False))
                    parsed.member_releases[mid] = (prev_s or is_s, prev_e or is_e)
            continue

        if section == "MEMBER_TRUSS":
            mids = _expand_staad_id_list(toks, list(parsed.members.keys()), parsed.groups)
            for mid in mids:
                parsed.member_releases[mid] = (True, True)
                truss_members_count += 1
            continue

    for cat, cnt in sorted(ignored_counts.items()):
        parsed.warnings.append(f"Ignored {cnt} {cat} block(s) (not modeled by Module 02 STAAD geometry importer).")
    if coerced_table_sections:
        sample = ", ".join(sorted(coerced_table_sections)[:5])
        parsed.warnings.append(
            f"Coerced {len(coerced_table_sections)} TABLE steel section(s) ({sample}) to placeholder 200x300 mm RC."
        )
    if simplified_supports_count > 0:
        parsed.warnings.append(
            f"Simplified {simplified_supports_count} partial/spring FIXED BUT support definition(s) to binary FIXED/PINNED."
        )
    if truss_members_count > 0:
        parsed.warnings.append(
            f"Mapped {truss_members_count} MEMBER TRUSS assignment(s) to start/end moment releases."
        )

    if not parsed.nodes:
        raise ValueError("No JOINT COORDINATES found in STAAD .std file.")
    if not parsed.members:
        raise ValueError("No MEMBER INCIDENCES found in STAAD .std file.")

    return parsed


def _assign_floor_level_labels(elevs: list[float]) -> list[Level]:
    """Convert sorted distinct STAAD Y elevations (m) into labeled Level entries."""
    if not elevs:
        return [Level(id="GF", elevation_m=0.0)]

    has_subgrade = elevs[0] < -0.15 and any(abs(e) <= 0.15 for e in elevs)
    levels: list[Level] = []
    above_idx = 0
    total_above = sum(1 for e in elevs if not (has_subgrade and e < -0.15))

    for idx, ev in enumerate(elevs):
        ev_r = round(ev, 4)
        if has_subgrade and ev < -0.15:
            lid = "FTG" if idx == 0 else f"B{idx}"
        else:
            above_idx += 1
            if above_idx == 1:
                lid = "GF"
            elif above_idx == total_above and total_above >= 3:
                lid = "ROOF"
            else:
                lid = f"{above_idx}F"
        levels.append(Level(id=lid, elevation_m=ev_r))
    return levels


def build_exact_staad_bundle(
    parsed: ParsedStaadModel,
    filename: str = "model.std",
    include_base_tie_beams: bool | None = None,
    explicit_strap_pairs: set[tuple[int, int]] | None = None,
) -> dict:
    """
    Build exact 1:1 Project geometry + Module 03 StructuralModelState + Module 04 MemberSizingState
    from a parsed STAAD .std file without losing any node, member, support, or section size.
    """
    tol = 0.08

    # 1. Cluster distinct Y elevations -> FloorLevel list
    all_ys = [pt[1] for pt in parsed.nodes.values()]
    elevs = _cluster_coords(all_ys, tol)
    floor_levels = _assign_floor_level_labels(elevs)

    def _level_for_y(y_m: float) -> Level:
        return min(floor_levels, key=lambda lv: abs(lv.elevation_m - y_m))

    # 2. Classify members: vertical columns vs horizontal/inclined beams
    col_mids: set[int] = set()
    col_node_ids: set[int] = set()
    node_degree: dict[int, int] = {nid: 0 for nid in parsed.nodes}
    horiz_degree: dict[int, int] = {nid: 0 for nid in parsed.nodes}

    for mid, (n1, n2) in parsed.members.items():
        if n1 not in parsed.nodes or n2 not in parsed.nodes:
            continue
        p1, p2 = parsed.nodes[n1], parsed.nodes[n2]
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        dz = p2[2] - p1[2]
        horiz = math.hypot(dx, dz)
        node_degree[n1] = node_degree.get(n1, 0) + 1
        node_degree[n2] = node_degree.get(n2, 0) + 1
        if horiz <= 0.12 and abs(dy) > 0.20:
            col_mids.add(mid)
            col_node_ids.add(n1)
            col_node_ids.add(n2)
        elif abs(dy) <= 0.20 and horiz > 0.05:
            horiz_degree[n1] = horiz_degree.get(n1, 0) + 1
            horiz_degree[n2] = horiz_degree.get(n2, 0) + 1

    # 3. Cluster X & Z grid lines from column footprints (fallback to all nodes)
    grid_source_nodes = [parsed.nodes[nid] for nid in col_node_ids] if col_node_ids else list(parsed.nodes.values())
    x_coords = _cluster_coords([p[0] for p in grid_source_nodes], tol)
    z_coords = _cluster_coords([p[2] for p in grid_source_nodes], tol)

    x_grids = [
        GridLine(label=_index_to_letters(i), coord_m=round(xv, 4))
        for i, xv in enumerate(x_coords)
    ]
    y_grids = [
        GridLine(label=str(i + 1), coord_m=round(zv, 4))
        for i, zv in enumerate(z_coords)
    ]
    grids = Grids(x_grids=x_grids, y_grids=y_grids)

    def _grid_ref_for_xz(xm: float, zm: float) -> str:
        gx = min(x_grids, key=lambda g: abs(g.coord_m - xm), default=None)
        gy = min(y_grids, key=lambda g: abs(g.coord_m - zm), default=None)
        if gx and gy and abs(gx.coord_m - xm) <= 0.15 and abs(gy.coord_m - zm) <= 0.15:
            return f"{gx.label}-{gy.label}"
        return ""

    # 4. Build AnalyticalNodes preserving exact STAAD node_id
    analytical_nodes: list[AnalyticalNode] = []
    node_map: dict[int, AnalyticalNode] = {}
    for nid in sorted(parsed.nodes.keys()):
        xm, ym, zm = parsed.nodes[nid]
        lv = _level_for_y(ym)
        sup = parsed.supports.get(nid, "NONE")
        an = AnalyticalNode(
            node_id=nid,
            x_m=round(xm, 4),
            y_m=round(ym, 4),
            z_m=round(zm, 4),
            floor_level=lv.id,
            grid_ref=_grid_ref_for_xz(xm, zm),
            is_support=(sup != "NONE"),
            support_type=sup if sup in ("FIXED", "PINNED") else "NONE",
        )
        analytical_nodes.append(an)
        node_map[nid] = an

    # 5. Build AnalyticalMembers preserving exact STAAD member_id
    base_elev = floor_levels[0].elevation_m
    gf_elev = next((lv.elevation_m for lv in floor_levels if lv.id == "GF"), base_elev)
    analytical_members: list[AnalyticalMember] = []
    level_beam_edges: dict[str, set[tuple[int, int]]] = {lv.id: set() for lv in floor_levels}
    strap_group_mids: set[int] = {
        mid
        for gname, mids in parsed.groups.items()
        if gname.upper() == "_STRAP_BEAMS" or "STRAP" in gname.upper()
        for mid in mids
    }
    strap_pairs: set[tuple[int, int]] = {
        (min(int(a), int(b)), max(int(a), int(b)))
        for a, b in (explicit_strap_pairs or set())
    }

    for mid in sorted(parsed.members.keys()):
        n1_id, n2_id = parsed.members[mid]
        na = node_map.get(n1_id)
        nb = node_map.get(n2_id)
        if na is None or nb is None:
            continue
        dx = nb.x_m - na.x_m
        dy = nb.y_m - na.y_m
        dz = nb.z_m - na.z_m
        length_m = round(math.sqrt(dx * dx + dy * dy + dz * dz), 4)
        if length_m < 0.01:
            continue

        if mid in col_mids:
            # Ensure bottom -> top orientation for columns
            bot_n, top_n = (na, nb) if na.y_m <= nb.y_m else (nb, na)
            is_ped = bot_n.y_m < -0.15 and top_n.y_m <= 0.15
            mtype = "column"
            fl_id = bot_n.floor_level
            gref = bot_n.grid_ref or top_n.grid_ref or f"C{mid}"
            analytical_members.append(
                AnalyticalMember(
                    member_id=mid,
                    start_node=bot_n.node_id,
                    end_node=top_n.node_id,
                    member_type=mtype,
                    floor_level=fl_id,
                    grid_ref=gref,
                    length_m=length_m,
                    manual_override=False,
                    is_pedestal=is_ped,
                )
            )
        else:
            avg_y = 0.5 * (na.y_m + nb.y_m)
            lv = _level_for_y(avg_y)
            fl_id = lv.id
            gref = f"{na.grid_ref}-{nb.grid_ref}".strip("-") if (na.grid_ref or nb.grid_ref) else f"M{mid}"
            pair = (min(na.node_id, nb.node_id), max(na.node_id, nb.node_id))
            is_support_beam = bool(na.is_support and nb.is_support and abs(na.y_m - nb.y_m) <= 0.15)
            is_explicit_strap = (mid in strap_group_mids) or (pair in strap_pairs)
            if is_support_beam and not is_explicit_strap and include_base_tie_beams is False:
                continue

            # Classify beam type
            a_is_free = (na.node_id not in col_node_ids) and (horiz_degree.get(na.node_id, 0) <= 1)
            b_is_free = (nb.node_id not in col_node_ids) and (horiz_degree.get(nb.node_id, 0) <= 1)
            if is_support_beam or (
                abs(avg_y - gf_elev) <= 0.15
                and (
                    len(floor_levels) > 1 and abs(gf_elev - base_elev) <= 0.15
                    or any(lv2.elevation_m < -0.15 for lv2 in floor_levels)
                )
            ):
                mtype = "tie_beam"
            elif a_is_free or b_is_free:
                mtype = "cantilever_beam"
            elif na.node_id in col_node_ids and nb.node_id in col_node_ids:
                mtype = "primary_beam"
            else:
                mtype = "secondary_beam"

            if na.floor_level == nb.floor_level and fl_id in level_beam_edges:
                level_beam_edges[fl_id].add(pair)

            analytical_members.append(
                AnalyticalMember(
                    member_id=mid,
                    start_node=na.node_id,
                    end_node=nb.node_id,
                    member_type=mtype,
                    floor_level=fl_id,
                    grid_ref=gref,
                    length_m=length_m,
                    manual_override=is_explicit_strap,
                    is_pedestal=False,
                )
            )

    # 6. Auto-detect SlabPanels on suspended framing floors from exact STAAD beam loops
    slab_panels: list[SlabPanel] = []
    for lv_idx, lv in enumerate(floor_levels):
        if lv_idx == 0 or (lv.elevation_m <= 0.15 and any(l2.elevation_m < -0.15 for l2 in floor_levels)):
            continue
        if _is_roof_framing_level_id(lv.id):
            continue
        lv_nodes = [n for n in analytical_nodes if n.floor_level == lv.id]
        beam_edges = level_beam_edges.get(lv.id, set())
        if len(lv_nodes) < 4 or len(beam_edges) < 4:
            continue
        xs = _cluster_coords([n.x_m for n in lv_nodes], tol)
        zs = _cluster_coords([n.z_m for n in lv_nodes], tol)

        def _find_lv_node(xv: float, zv: float) -> AnalyticalNode | None:
            for n in lv_nodes:
                if abs(n.x_m - xv) <= tol and abs(n.z_m - zv) <= tol:
                    return n
            return None

        p_idx = 0
        for xi in range(len(xs) - 1):
            x0, x1 = xs[xi], xs[xi + 1]
            for zi in range(len(zs) - 1):
                z0, z1 = zs[zi], zs[zi + 1]
                n00 = _find_lv_node(x0, z0)
                n10 = _find_lv_node(x1, z0)
                n11 = _find_lv_node(x1, z1)
                n01 = _find_lv_node(x0, z1)
                if not (n00 and n10 and n11 and n01):
                    continue
                if not (
                    _side_is_connected(n00.node_id, n10.node_id, "z", z0, x0, x1, lv_nodes, beam_edges, tol)
                    and _side_is_connected(n01.node_id, n11.node_id, "z", z1, x0, x1, lv_nodes, beam_edges, tol)
                    and _side_is_connected(n00.node_id, n01.node_id, "x", x0, z0, z1, lv_nodes, beam_edges, tol)
                    and _side_is_connected(n10.node_id, n11.node_id, "x", x1, z0, z1, lv_nodes, beam_edges, tol)
                ):
                    continue
                lx_m = round(x1 - x0, 4)
                ly_m = round(z1 - z0, 4)
                if lx_m <= 0.1 or ly_m <= 0.1:
                    continue
                gross = round(lx_m * ly_m, 4)
                action = "one_way" if (max(lx_m, ly_m) / max(min(lx_m, ly_m), 1e-6) >= 2.0) else "two_way"
                p_idx += 1
                slab_panels.append(
                    SlabPanel(
                        panel_id=f"S-{lv.id}-{p_idx}",
                        floor_level=lv.id,
                        polygon_m=[[x0, z0], [x1, z0], [x1, z1], [x0, z1]],
                        lx_m=lx_m,
                        ly_m=ly_m,
                        gross_area_sqm=gross,
                        opening_deduction_sqm=0.0,
                        net_area_sqm=gross,
                        slab_action=action,
                    )
                )

    has_non_strap_tie = any(
        m.member_type == "tie_beam"
        and m.member_id not in strap_group_mids
        and (min(m.start_node, m.end_node), max(m.start_node, m.end_node)) not in strap_pairs
        for m in analytical_members
    )
    opt_include_base_ties = (
        bool(include_base_tie_beams) if include_base_tie_beams is not None else has_non_strap_tie
    )

    structural_model = StructuralModelState(
        generated_at=_utc_now(),
        options=GeometryGenerationOptions(
            snap_tolerance_m=0.05,
            default_support_type="FIXED",
            include_base_tie_beams=opt_include_base_ties,
            auto_detect_slab_panels=True,
        ),
        nodes=analytical_nodes,
        members=analytical_members,
        manual_beams=[],
        slab_panels=slab_panels,
        validation_issues=[],
        engineer_approved=False,
    )
    structural_model.validation_issues = validate_structural_model(structural_model)

    # 7. Deduplicated Project Columns (1 per column footprint)
    seen_col_fp: list[tuple[float, float]] = []
    project_columns: list[Column] = []
    for m in analytical_members:
        if m.member_type != "column":
            continue
        na = node_map[m.start_node]
        if any(math.hypot(na.x_m - fx, na.z_m - fz) <= tol for fx, fz in seen_col_fp):
            continue
        seen_col_fp.append((na.x_m, na.z_m))
        w_mm, d_mm, _ = parsed.member_sections_mm.get(m.member_id, (350.0, 350.0, "350x350"))
        gref = na.grid_ref
        cid = f"C-{gref}" if gref else f"C{len(project_columns) + 1}"
        # Guarantee unique column ID
        existing_cids = {c.id for c in project_columns}
        if cid in existing_cids:
            cid = f"C{len(project_columns) + 1}"
        project_columns.append(
            Column(
                id=cid,
                grid=gref,
                x_m=na.x_m,
                y_m=na.z_m,
                width_mm=w_mm,
                depth_mm=d_mm,
                floor_level="ALL",
            )
        )

    # 8. Build MemberSizingState from parsed STAAD PRIS YD/ZD sections
    mat_kwargs: dict = {}
    if parsed.ec_kn_m2 is not None and parsed.ec_kn_m2 > 1e5:
        mat_kwargs["ec_kn_m2"] = parsed.ec_kn_m2
        # Infer fc' from Ec = 4700 * sqrt(fc') * 1000 kN/m^2 when within realistic RC range (17..65 MPa)
        est_fc = round((parsed.ec_kn_m2 / 4700000.0) ** 2, 1)
        if 17.0 <= est_fc <= 65.0:
            mat_kwargs["fc_mpa"] = est_fc
    if parsed.poisson is not None:
        mat_kwargs["poisson"] = parsed.poisson
    if parsed.density_kn_m3 is not None and 10.0 <= parsed.density_kn_m3 <= 30.0:
        mat_kwargs["density_kn_m3"] = parsed.density_kn_m3
    material = MaterialProperties(**mat_kwargs)

    sections_map: dict[tuple[str, float, float], SectionDefinition] = {}
    member_assignments: list[MemberPropertyAssignment] = []
    cat_counters: dict[str, int] = {}
    cat_colors = {
        "column": "#f59e0b",
        "primary_beam": "#38bdf8",
        "secondary_beam": "#a855f7",
        "tie_beam": "#10b981",
        "trimmer_beam": "#fb7185",
    }
    cat_prefix = {
        "column": "C",
        "primary_beam": "B",
        "secondary_beam": "SB",
        "tie_beam": "GB",
        "trimmer_beam": "TB",
    }

    for m in analytical_members:
        if m.member_type == "column":
            cat = "column"
            default_w, default_d = 350.0, 350.0
        elif m.member_type == "tie_beam":
            cat = "tie_beam"
            default_w, default_d = 250.0, 400.0
        elif m.member_type == "secondary_beam":
            cat = "secondary_beam"
            default_w, default_d = 200.0, 350.0
        elif m.member_type == "trimmer_beam":
            cat = "trimmer_beam"
            default_w, default_d = 200.0, 350.0
        else:
            cat = "primary_beam"
            default_w, default_d = 250.0, 450.0

        w_mm, d_mm, _ = parsed.member_sections_mm.get(m.member_id, (default_w, default_d, ""))
        key = (cat, round(w_mm, 1), round(d_mm, 1))
        sec = sections_map.get(key)
        if sec is None:
            cat_counters[cat] = cat_counters.get(cat, 0) + 1
            sid = f"{cat_prefix[cat]}{cat_counters[cat]}"
            cr = 0.70 if cat == "column" else 0.35
            sec = SectionDefinition(
                section_id=sid,
                label=f"{sid} ({int(round(w_mm))}x{int(round(d_mm))} mm)",
                category=cat,  # type: ignore[arg-type]
                width_mm=round(w_mm, 1),
                depth_mm=round(d_mm, 1),
                material_name=material.name,
                color_hex=cat_colors[cat],
                cracked_ix=cr,
                cracked_iy=cr,
                cracked_iz=cr,
            )
            sections_map[key] = sec
        rel_s, rel_e = parsed.member_releases.get(m.member_id, (False, False))
        member_assignments.append(
            MemberPropertyAssignment(
                member_id=m.member_id,
                section_id=sec.section_id,
                beta_angle_deg=parsed.member_beta_deg.get(m.member_id, 0.0),
                release_start_moment=rel_s,
                release_end_moment=rel_e,
                manual_override=True,
            )
        )

    slab_assignments: list[SlabPropertyAssignment] = []
    for sp in slab_panels:
        t_mm = 125.0 if sp.slab_action == "two_way" else 110.0
        slab_assignments.append(
            SlabPropertyAssignment(
                panel_id=sp.panel_id,
                floor_level=sp.floor_level,
                slab_tag="S1" if sp.slab_action == "two_way" else "S2",
                thickness_mm=t_mm,
                min_code_thickness_mm=100.0,
                manual_override=False,
            )
        )

    member_sizing = MemberSizingState(
        generated_at=_utc_now(),
        material=material,
        sections=list(sections_map.values()),
        member_assignments=member_assignments,
        slab_assignments=slab_assignments,
        validation_issues=[],
        engineer_approved=False,
    )

    return {
        "filename": filename,
        "floor_levels": floor_levels,
        "grids": grids,
        "columns": project_columns,
        "structural_model": structural_model,
        "member_sizing": member_sizing,
    }


def upload_staad_model(
    project_id: str,
    filename: str,
    raw_bytes: bytes,
) -> ImportDocumentState:
    """
    Ingest a STAAD.Pro .std text file into Module 02:
      1. Parses exact STAAD joints, member incidences, supports, and PRIS sections.
      2. Renders crisp floor-by-floor plan sheets + 1 elevation sheet into PDF + PNGs.
      3. Pre-populates calibrated Grids, Columns, Diagonal Beams, and Floor Levels.
      4. Persists staad_model.json alongside state.json so Module 02 Transfer applies
         the exact 1:1 STAAD 3D StructuralModelState + MemberSizingState to Module 03/04.
    """
    storage.load_project(project_id)
    if not raw_bytes:
        raise ValueError("Uploaded STAAD .std file is empty.")
    try:
        raw_text = raw_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        raise ValueError(f"Could not decode STAAD .std file as text: {exc}") from exc

    parsed = parse_staad_std(raw_text)
    bundle = build_exact_staad_bundle(parsed, filename=filename)

    floor_levels: list[Level] = bundle["floor_levels"]
    grids: Grids = bundle["grids"]
    structural_model: StructuralModelState = bundle["structural_model"]
    node_map = {n.node_id: n for n in structural_model.nodes}

    doc_id = f"staad-{uuid4().hex[:10]}"
    now = _utc_now()
    imp_dir = pdf_service._doc_dir(project_id, doc_id)
    imp_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = imp_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    # Save original .std file & exact 1:1 staad_model.json bundle for Transfer
    (imp_dir / "source.std").write_bytes(raw_bytes)
    staad_bundle_payload = {
        "filename": filename,
        "floor_levels": [lv.model_dump() for lv in floor_levels],
        "grids": grids.model_dump(),
        "columns": [c.model_dump() for c in bundle["columns"]],
        "structural_model": structural_model.model_dump(),
        "member_sizing": bundle["member_sizing"].model_dump(),
    }
    (imp_dir / "staad_model.json").write_text(json.dumps(staad_bundle_payload, indent=2), encoding="utf-8")

    # Compute plan extents across all nodes
    all_xs = [n.x_m for n in structural_model.nodes]
    all_zs = [n.z_m for n in structural_model.nodes]
    all_ys = [n.y_m for n in structural_model.nodes]
    min_x, max_x = min(all_xs), max(all_xs)
    min_z, max_z = min(all_zs), max(all_zs)
    min_y, max_y = min(all_ys), max(all_ys)

    span_x = max(max_x - min_x, 1.0)
    span_z = max(max_z - min_z, 1.0)
    span_y = max(max_y - min_y, 1.0)

    # Render sheets at 1000 x 720 pt (landscape), DEFAULT_RENDER_DPI
    page_w_pt = 1000.0
    page_h_pt = 720.0
    margin_pt = 90.0
    draw_w = page_w_pt - 2.0 * margin_pt
    draw_h = page_h_pt - 2.0 * margin_pt
    pt_per_m = min(draw_w / span_x, draw_h / span_z)
    scale_dpi = DEFAULT_RENDER_DPI / 72.0
    px_per_m = round(pt_per_m * scale_dpi, 4)

    # Center plan inside drawable box; map STAAD (0,0) -> (origin_x_pt, origin_y_pt)
    used_w = span_x * pt_per_m
    used_h = span_z * pt_per_m
    left_pt = margin_pt + 0.5 * (draw_w - used_w)
    bottom_pt = page_h_pt - margin_pt - 0.5 * (draw_h - used_h)

    def m_to_pt(xm: float, zm: float) -> tuple[float, float]:
        return (left_pt + (xm - min_x) * pt_per_m, bottom_pt - (zm - min_z) * pt_per_m)

    def m_to_px(xm: float, zm: float) -> tuple[float, float]:
        px, py = m_to_pt(xm, zm)
        return (round(px * scale_dpi, 2), round(py * scale_dpi, 2))

    # STAAD (0, 0) in pixel coordinates so px_to_m reproduces exact STAAD (x_m, z_m)
    orig_px_x, orig_px_y = m_to_px(0.0, 0.0)

    # Choose floor plan pages: every floor level that has beams OR columns (skip FTG if pure pedestal base)
    plan_levels = [
        lv for lv in floor_levels
        if any(m.floor_level == lv.id for m in structural_model.members)
    ]
    if not plan_levels:
        plan_levels = list(floor_levels)

    pdf_doc = pymupdf.open()
    pages_info: list[PageInfo] = []
    regions: list[PlanRegion] = []
    calibrations: dict[str, ScaleCalibration] = {}
    grid_cands: list[GridCandidate] = []
    col_cands: list[ColumnCandidate] = []
    beam_cands: list[BeamCandidate] = []
    level_cands: list[DetectedLevel] = []

    p1_cal_px = m_to_px(min_x, min_z)
    p2_cal_px = m_to_px(max_x, min_z)
    cal_dist_m = round(max(max_x - min_x, 1.0), 4)

    # --- Render 1 Plan Page per Floor Level ---
    for p_idx, lv in enumerate(plan_levels, start=1):
        pg = pdf_doc.new_page(width=page_w_pt, height=page_h_pt)
        # White architectural background + border
        pg.draw_rect(pymupdf.Rect(0, 0, page_w_pt, page_h_pt), fill=(1, 1, 1), color=(0.82, 0.85, 0.88), width=1.0)
        pg.insert_text(
            (margin_pt, 34),
            f"STAAD MODEL: {filename}  |  {lv.id} FRAMING PLAN (EL. {lv.elevation_m:+.2f} m)",
            fontsize=13,
            color=(0.08, 0.14, 0.22),
        )
        pg.insert_text(
            (page_w_pt - margin_pt - 180, 34),
            f"NODES: {len(structural_model.nodes)}  MEMBERS: {len(structural_model.members)}",
            fontsize=9.5,
            color=(0.35, 0.42, 0.50),
        )

        # Draw grid lines
        for gx in grids.x_grids:
            xpt, y_bot = m_to_pt(gx.coord_m, min_z)
            _, y_top = m_to_pt(gx.coord_m, max_z)
            pg.draw_line((xpt, y_top - 24), (xpt, y_bot + 24), color=(0.75, 0.80, 0.86), width=0.7, dashes="[5 3] 0")
            pg.draw_circle((xpt, y_top - 36), 10, color=(0.25, 0.35, 0.48), width=0.9)
            pg.insert_text((xpt - 3.5, y_top - 32.5), gx.label, fontsize=9, color=(0.1, 0.18, 0.28))
        for gy in grids.y_grids:
            x_left, ypt = m_to_pt(min_x, gy.coord_m)
            x_right, _ = m_to_pt(max_x, gy.coord_m)
            pg.draw_line((x_left - 24, ypt), (x_right + 24, ypt), color=(0.75, 0.80, 0.86), width=0.7, dashes="[5 3] 0")
            pg.draw_circle((x_left - 36, ypt), 10, color=(0.25, 0.35, 0.48), width=0.9)
            pg.insert_text((x_left - 39.5, ypt + 3.5), gy.label, fontsize=9, color=(0.1, 0.18, 0.28))

        # Draw beams on this floor level
        lv_beams = [m for m in structural_model.members if m.member_type != "column" and m.floor_level == lv.id]
        for bm in lv_beams:
            na, nb = node_map[bm.start_node], node_map[bm.end_node]
            pa = m_to_pt(na.x_m, na.z_m)
            pb = m_to_pt(nb.x_m, nb.z_m)
            bcol = (0.12, 0.45, 0.72) if bm.member_type in ("primary_beam", "tie_beam") else (0.55, 0.25, 0.75)
            pg.draw_line(pa, pb, color=bcol, width=2.2)

        # Draw columns touching this floor level
        lv_col_nodes: dict[tuple[int, int], tuple[AnalyticalNode, float, float]] = {}
        for m in structural_model.members:
            if m.member_type != "column":
                continue
            na, nb = node_map[m.start_node], node_map[m.end_node]
            for cn in (na, nb):
                if cn.floor_level == lv.id:
                    key = (round(cn.x_m * 100), round(cn.z_m * 100))
                    w_mm, d_mm, _ = parsed.member_sections_mm.get(m.member_id, (350.0, 350.0, ""))
                    lv_col_nodes[key] = (cn, w_mm, d_mm)

        for cn, w_mm, d_mm in lv_col_nodes.values():
            cx_pt, cy_pt = m_to_pt(cn.x_m, cn.z_m)
            rw_pt = max((w_mm / 1000.0) * pt_per_m, 7.0)
            rh_pt = max((d_mm / 1000.0) * pt_per_m, 7.0)
            pg.draw_rect(
                pymupdf.Rect(cx_pt - rw_pt * 0.5, cy_pt - rh_pt * 0.5, cx_pt + rw_pt * 0.5, cy_pt + rh_pt * 0.5),
                color=(0.1, 0.1, 0.12),
                fill=(0.25, 0.32, 0.40),
                width=0.9,
            )

        pix = pg.get_pixmap(dpi=DEFAULT_RENDER_DPI)
        img_name = f"page_{p_idx:03d}.png"
        pix.save(str(pages_dir / img_name))
        width_px = int(pix.width)
        height_px = int(pix.height)

        reg_id = f"reg-{uuid4().hex[:8]}"
        regions.append(
            PlanRegion(
                region_id=reg_id,
                page_number=p_idx,
                name=f"{lv.id} Framing Plan",
                region_type="plan",
                floor_level=lv.id,
                x_px=0.0,
                y_px=0.0,
                width_px=float(width_px),
                height_px=float(height_px),
                origin_px=PointPx(x_px=orig_px_x, y_px=orig_px_y),
            )
        )
        calibrations[str(p_idx)] = ScaleCalibration(
            page_number=p_idx,
            p1=PointPx(x_px=p1_cal_px[0], y_px=p1_cal_px[1]),
            p2=PointPx(x_px=p2_cal_px[0], y_px=p2_cal_px[1]),
            known_distance=cal_dist_m,
            unit="m",
            real_distance_m=cal_dist_m,
            pixel_distance=round(max(abs(p2_cal_px[0] - p1_cal_px[0]), 1.0), 2),
            pixels_per_m=px_per_m,
            meters_per_px=round(1.0 / max(px_per_m, 1e-6), 8),
            origin_px=PointPx(x_px=orig_px_x, y_px=orig_px_y),
            confirmed=True,
            calibrated_at=now,
        )
        pages_info.append(
            PageInfo(
                page_number=p_idx,
                width_pt=page_w_pt,
                height_pt=page_h_pt,
                width_px=width_px,
                height_px=height_px,
                dpi=DEFAULT_RENDER_DPI,
                classification="vector",
                drawing_count=len(lv_beams) + len(lv_col_nodes) + len(grids.x_grids) + len(grids.y_grids),
                image_count=0,
                text_word_count=len(grids.x_grids) + len(grids.y_grids) + 6,
                image_coverage=0.0,
                image_filename=img_name,
                sheet_number=f"STD-{p_idx}",
                sheet_title=f"{lv.id} Framing Plan (EL. {lv.elevation_m:+.2f}m)",
                sheet_type="floor_plan",
                viewport_count=1,
            )
        )

        # Populate pre-approved GridCandidates on this page
        for gx in grids.x_grids:
            x1, y1 = m_to_px(gx.coord_m, max_z)
            _, y2 = m_to_px(gx.coord_m, min_z)
            grid_cands.append(
                GridCandidate(
                    id=f"grid-{uuid4().hex[:8]}",
                    page_number=p_idx,
                    region_id=reg_id,
                    axis="x",
                    label=gx.label,
                    x1_px=x1,
                    y1_px=y1,
                    x2_px=x1,
                    y2_px=y2,
                    coord_px=x1,
                    coord_m=gx.coord_m,
                    source="staad",
                    confidence=1.0,
                    status=ReviewStatus.APPROVED,
                    engineer_approved=True,
                )
            )
        for gy in grids.y_grids:
            x1, y1 = m_to_px(min_x, gy.coord_m)
            x2, _ = m_to_px(max_x, gy.coord_m)
            grid_cands.append(
                GridCandidate(
                    id=f"grid-{uuid4().hex[:8]}",
                    page_number=p_idx,
                    region_id=reg_id,
                    axis="y",
                    label=gy.label,
                    x1_px=x1,
                    y1_px=y1,
                    x2_px=x2,
                    y2_px=y1,
                    coord_px=y1,
                    coord_m=gy.coord_m,
                    source="staad",
                    confidence=1.0,
                    status=ReviewStatus.APPROVED,
                    engineer_approved=True,
                )
            )

        # Populate pre-approved ColumnCandidates on Page 1 (master footprint) or every page
        if p_idx == 1:
            for c_idx, col in enumerate(bundle["columns"], start=1):
                cx_px, cy_px = m_to_px(col.x_m, col.y_m)
                col_cands.append(
                    ColumnCandidate(
                        id=f"col-{uuid4().hex[:8]}",
                        page_number=p_idx,
                        region_id=reg_id,
                        column_id=col.id,
                        grid=col.grid,
                        x_px=cx_px,
                        y_px=cy_px,
                        width_px=max(round((col.width_mm / 1000.0) * px_per_m, 2), 8.0),
                        height_px=max(round((col.depth_mm / 1000.0) * px_per_m, 2), 8.0),
                        x_m=col.x_m,
                        y_m=col.y_m,
                        width_mm=col.width_mm,
                        depth_mm=col.depth_mm,
                        source="staad",
                        confidence=1.0,
                        status=ReviewStatus.APPROVED,
                        engineer_approved=True,
                    )
                )

        # Surface skewed / diagonal beams as BeamCandidates for visual review
        for bm in lv_beams:
            na, nb = node_map[bm.start_node], node_map[bm.end_node]
            dx_m = abs(nb.x_m - na.x_m)
            dz_m = abs(nb.z_m - na.z_m)
            if dx_m > 0.05 and dz_m > 0.05:
                ang = round(math.degrees(math.atan2(dz_m, dx_m)), 2)
                if 5.0 <= ang <= 85.0:
                    x1_px, y1_px = m_to_px(na.x_m, na.z_m)
                    x2_px, y2_px = m_to_px(nb.x_m, nb.z_m)
                    beam_cands.append(
                        BeamCandidate(
                            id=f"beam-{uuid4().hex[:8]}",
                            page_number=p_idx,
                            region_id=reg_id,
                            beam_id=f"M{bm.member_id}",
                            grid_ref=bm.grid_ref,
                            member_type=bm.member_type if bm.member_type != "column" else "primary_beam",  # type: ignore[arg-type]
                            x1_px=x1_px,
                            y1_px=y1_px,
                            x2_px=x2_px,
                            y2_px=y2_px,
                            x1_m=na.x_m,
                            y1_m=na.z_m,
                            x2_m=nb.x_m,
                            y2_m=nb.z_m,
                            angle_deg=ang,
                            length_m=bm.length_m,
                            source="staad",
                            confidence=1.0,
                            status=ReviewStatus.APPROVED,
                            engineer_approved=True,
                        )
                    )

    # --- Render Final Elevation Page (X-Y Frame Projection) ---
    elev_page_num = len(plan_levels) + 1
    epg = pdf_doc.new_page(width=page_w_pt, height=page_h_pt)
    epg.draw_rect(pymupdf.Rect(0, 0, page_w_pt, page_h_pt), fill=(1, 1, 1), color=(0.82, 0.85, 0.88), width=1.0)
    epg.insert_text(
        (margin_pt, 34),
        f"STAAD MODEL: {filename}  |  FRONT ELEVATION ({len(floor_levels)} FLOOR LEVELS)",
        fontsize=13,
        color=(0.08, 0.14, 0.22),
    )

    elev_pt_per_m = min(draw_w / span_x, draw_h / span_y)
    elev_used_w = span_x * elev_pt_per_m
    elev_used_h = span_y * elev_pt_per_m
    elev_left_pt = margin_pt + 0.5 * (draw_w - elev_used_w)
    elev_bot_pt = page_h_pt - margin_pt - 0.5 * (draw_h - elev_used_h)

    def elev_to_pt(xm: float, ym: float) -> tuple[float, float]:
        return (elev_left_pt + (xm - min_x) * elev_pt_per_m, elev_bot_pt - (ym - min_y) * elev_pt_per_m)

    # Draw all members projected onto X-Y
    for m in structural_model.members:
        na, nb = node_map[m.start_node], node_map[m.end_node]
        pa = elev_to_pt(na.x_m, na.y_m)
        pb = elev_to_pt(nb.x_m, nb.y_m)
        col_c = (0.18, 0.24, 0.34) if m.member_type == "column" else (0.12, 0.45, 0.72)
        epg.draw_line(pa, pb, color=col_c, width=1.6)

    # Draw floor level datum lines
    for lv in floor_levels:
        _, y_pt = elev_to_pt(min_x, lv.elevation_m)
        epg.draw_line((margin_pt - 20, y_pt), (page_w_pt - margin_pt + 20, y_pt), color=(0.15, 0.65, 0.55), width=0.8, dashes="[6 3] 0")
        epg.insert_text((margin_pt - 15, y_pt - 4), f"{lv.id} ({lv.elevation_m:+.2f}m)", fontsize=9.5, color=(0.08, 0.38, 0.32))

    epix = epg.get_pixmap(dpi=DEFAULT_RENDER_DPI)
    eimg_name = f"page_{elev_page_num:03d}.png"
    epix.save(str(pages_dir / eimg_name))
    ew_px, eh_px = int(epix.width), int(epix.height)

    elev_reg_id = f"reg-{uuid4().hex[:8]}"
    regions.append(
        PlanRegion(
            region_id=elev_reg_id,
            page_number=elev_page_num,
            name="STAAD Front Elevation",
            region_type="elevation",
            floor_level="",
            x_px=0.0,
            y_px=0.0,
            width_px=float(ew_px),
            height_px=float(eh_px),
        )
    )
    pages_info.append(
        PageInfo(
            page_number=elev_page_num,
            width_pt=page_w_pt,
            height_pt=page_h_pt,
            width_px=ew_px,
            height_px=eh_px,
            dpi=DEFAULT_RENDER_DPI,
            classification="vector",
            drawing_count=len(structural_model.members) + len(floor_levels),
            image_count=0,
            text_word_count=len(floor_levels) + 6,
            image_coverage=0.0,
            image_filename=eimg_name,
            sheet_number=f"STD-{elev_page_num}",
            sheet_title="STAAD Front Elevation (Floor Levels)",
            sheet_type="elevation",
            viewport_count=1,
        )
    )

    for idx_l, lv in enumerate(floor_levels):
        _, y_pt = elev_to_pt(min_x, lv.elevation_m)
        story_h = round(lv.elevation_m - floor_levels[idx_l - 1].elevation_m, 4) if idx_l > 0 else None
        level_cands.append(
            DetectedLevel(
                level_id=f"lvl-{uuid4().hex[:8]}",
                page_number=elev_page_num,
                region_id=elev_reg_id,
                name=lv.id,
                elevation_m=lv.elevation_m,
                story_height_m=story_h,
                y_px=round(y_pt * scale_dpi, 2),
                confidence=1.0,
                review_status=ReviewStatus.APPROVED,
                engineer_approved=True,
            )
        )

    pdf_doc.save(str(imp_dir / "original.pdf"))
    pdf_doc.close()

    state = ImportDocumentState(
        doc_id=doc_id,
        project_id=project_id,
        filename=filename,
        source_format="STAAD",
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        file_size_bytes=len(raw_bytes),
        created_at=now,
        updated_at=now,
        page_count=len(pages_info),
        pages=pages_info,
        regions=regions,
        calibrations=calibrations,
        grid_candidates=grid_cands,
        column_candidates=col_cands,
        beam_candidates=beam_cands,
        detected_levels=level_cands,
        detected_cad_unit=parsed.detected_unit,
        import_warnings=list(parsed.warnings),
    )

    pdf_service._save_state(state)
    pdf_service._append_audit(
        project_id,
        doc_id,
        "upload_staad",
        {
            "filename": filename,
            "detected_unit": parsed.detected_unit,
            "z_up": parsed.z_up,
            "nodes": len(structural_model.nodes),
            "members": len(structural_model.members),
            "slab_panels": len(structural_model.slab_panels),
            "floor_levels": [lv.id for lv in floor_levels],
            "sections": len(bundle["member_sizing"].sections),
        },
    )
    return state
