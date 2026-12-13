from __future__ import annotations

import math
from typing import Any

from backend.app.design.solver import AnalysisResults, _torsional_j, solve_frame_dsm
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    DesignParameters,
    Level,
    LoadCombinationDef,
    LoadGenerationOptions,
    LoadGenerationState,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectState,
    SectionDefinition,
    SeismicParameters,
    SizingOptions,
    SlabPanel,
    SlabPropertyAssignment,
    StoryWindResult,
    StructuralModelState,
    WindSummary,
)

from .common import BenchmarkResult, MetricResult, compare_metric, summarize_benchmark_status


def _has_pynite() -> bool:
    try:
        from Pynite import FEModel3D  # noqa: F401
        return True
    except ImportError:
        return False


def verify_rotated_column_axis_parity(angles: tuple[float, ...] = (0.0, 30.0, 45.0, 90.0)) -> list[MetricResult]:
    """
    Verify exact < 0.01% parity between ASEO `solve_frame_dsm()` and PyNite `FEModel3D`
    for a rotated rectangular column (300 x 600 mm) under biaxial tip loads.
    """
    from Pynite import FEModel3D

    h_m = 4.0
    b_mm, d_mm = 300.0, 600.0
    fx_val, fz_val = 25.0, 15.0
    out_metrics: list[MetricResult] = []

    for beta in angles:
        n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
        n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=h_m, z_m=0.0, floor_level="2F")
        c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=h_m)
        p = ProjectState(
            project_info=ProjectInfo(
                project_id=f"ROT-{beta:.0f}",
                project_name="Rotated Column Parity",
                materials={"fc_mpa": 28.0, "fy_mpa": 415.0, "concrete_density_kn_m3": 24.0},
            ),
            levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=h_m)],
            columns=[],
            structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
            member_sizing=MemberSizingState(
                material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
                sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=b_mm, depth_mm=d_mm)],
                member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1", beta_angle_deg=beta)],
                options=SizingOptions(include_cracked_modifiers=False),
            ),
            load_generation=LoadGenerationState(
                generated_at="2026-01-01T00:00:00Z",
                wind_summary=WindSummary(
                    base_shear_x_kn=fx_val,
                    base_shear_z_kn=fz_val,
                    stories=[StoryWindResult(floor_level="2F", elevation_m=h_m, kz=1.0, qz_kpa=1.0, fx_kn=fx_val, fz_kn=fz_val)],
                ),
                combinations=[LoadCombinationDef(combo_id=1, name="1.0 WX+ + 1.0 WZ+", design_basis="LRFD", factors={"WX+": 1.0, "WZ+": 1.0})],
            ),
        )
        # PyNiteFEA Member3D is strictly Euler-Bernoulli (no shear area); match physics for Tier 2 parity
        res_aseo = solve_frame_dsm(p, include_shear_deformation=False)
        wx_d = res_aseo.case_displacements_mm["WX+"][2]
        wz_d = res_aseo.case_displacements_mm["WZ+"][2]
        dx_aseo = wx_d[0] + wz_d[0]
        dz_aseo = wx_d[2] + wz_d[2]
        col_a = res_aseo.column_envelopes[1]

        # Build matching PyNite model
        mat = p.member_sizing.material
        e_mod = mat.ec_kn_m2
        g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
        bm, hm = b_mm / 1000.0, d_mm / 1000.0
        area = bm * hm
        iz = bm * (hm ** 3) / 12.0
        iy = hm * (bm ** 3) / 12.0
        j_val = _torsional_j(bm, hm)

        pyn = FEModel3D()
        pyn.add_node("N1", 0.0, 0.0, 0.0)
        pyn.add_node("N2", 0.0, h_m, 0.0)
        pyn.def_support("N1", True, True, True, True, True, True)
        pyn.add_material("CONC", e_mod, g_mod, mat.poisson, 0.0)
        pyn.add_section("C1", area, iy, iz, j_val)
        pyn.add_member("M1", "N1", "N2", "CONC", "C1", rotation=beta)
        pyn.add_node_load("N2", "FX", fx_val, "WX+")
        pyn.add_node_load("N2", "FZ", fz_val, "WZ+")
        pyn.add_load_combo("C1", {"WX+": 1.0, "WZ+": 1.0})
        pyn.analyze_linear()

        dx_pyn = pyn.nodes["N2"].DX["C1"] * 1000.0
        dz_pyn = pyn.nodes["N2"].DZ["C1"] * 1000.0
        mem_p = pyn.members["M1"]
        mux_pyn = max(abs(mem_p.max_moment("Mz", "C1")), abs(mem_p.min_moment("Mz", "C1")))
        muy_pyn = max(abs(mem_p.max_moment("My", "C1")), abs(mem_p.min_moment("My", "C1")))

        out_metrics.extend([
            compare_metric(f"beta={beta:.0f} deg dx", dx_pyn, dx_aseo, "mm", 0.01, abs_floor=0.05, abs_tol=0.005),
            compare_metric(f"beta={beta:.0f} deg dz", dz_pyn, dz_aseo, "mm", 0.01, abs_floor=0.05, abs_tol=0.005),
            compare_metric(f"beta={beta:.0f} deg Mux", mux_pyn, col_a.mux_max_knm, "kN·m", 0.01, abs_floor=0.5, abs_tol=0.01),
            compare_metric(f"beta={beta:.0f} deg Muy", muy_pyn, col_a.muy_max_knm, "kN·m", 0.01, abs_floor=0.5, abs_tol=0.01),
        ])

    return out_metrics


def _solve_with_pynite(project: ProjectState) -> dict[str, Any]:
    """
    Independent reference solve of an ASEO ProjectState using PyNite FEModel3D.
    Matches geometry, supports, sections, cracked modifiers, beta angles, end releases,
    self-weight, distributed member loads, story windward nodal loads, and X-Z slab struts.
    """
    from Pynite import FEModel3D

    model = project.structural_model
    sizing = project.member_sizing
    lg = project.load_generation
    mat = sizing.material
    e_mod = mat.ec_kn_m2
    g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
    density = mat.density_kn_m3
    use_cracked = sizing.options.include_cracked_modifiers

    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}
    nodes = sorted(model.nodes, key=lambda n: n.node_id)
    members = sorted(model.members, key=lambda m: m.member_id)
    node_by_id = {n.node_id: n for n in nodes}

    pyn = FEModel3D()
    pyn.add_material("CONC", e_mod, g_mod, mat.poisson, 0.0)

    for n in nodes:
        nname = f"N{n.node_id}"
        pyn.add_node(nname, float(n.x_m), float(n.y_m), float(n.z_m))
        if n.is_support and n.support_type == "FIXED":
            pyn.def_support(nname, True, True, True, True, True, True)
        elif n.is_support and n.support_type == "PINNED":
            pyn.def_support(nname, True, True, True, False, False, False)

    # Register unique per-assignment sections + cracked modifiers so each member has exact properties
    loads_by_mid: dict[int, list[BeamDistributedLoad]] = {}
    for bld in lg.beam_loads:
        loads_by_mid.setdefault(bld.member_id, []).append(bld)

    for m in members:
        asgn = asgn_by_mid[m.member_id]
        sec = sec_by_id[asgn.section_id]
        bm = sec.width_mm / 1000.0
        hm = sec.depth_mm / 1000.0
        area = bm * hm
        iz = (bm * (hm ** 3) / 12.0) * (sec.cracked_iz if use_cracked else 1.0)
        iy = (hm * (bm ** 3) / 12.0) * (sec.cracked_iy if use_cracked else 1.0)
        j_val = _torsional_j(bm, hm) * (sec.cracked_ix if use_cracked else 1.0)
        sname = f"SEC_{m.member_id}"
        pyn.add_section(sname, area, iy, iz, j_val)
        mname = f"M{m.member_id}"
        pyn.add_member(mname, f"N{m.start_node}", f"N{m.end_node}", "CONC", sname, rotation=float(asgn.beta_angle_deg))

        if asgn.release_start_moment or asgn.release_end_moment:
            pyn.def_releases(
                mname,
                Ryi=bool(asgn.release_start_moment),
                Rzi=bool(asgn.release_start_moment),
                Ryj=bool(asgn.release_end_moment),
                Rzj=bool(asgn.release_end_moment),
            )

        na = node_by_id[m.start_node]
        nb = node_by_id[m.end_node]
        length_m = math.sqrt((nb.x_m - na.x_m) ** 2 + (nb.y_m - na.y_m) ** 2 + (nb.z_m - na.z_m) ** 2)

        # Self-weight in DL
        w_sw = -area * density
        if abs(w_sw) > 1e-12:
            pyn.add_member_dist_load(mname, "FY", w_sw, w_sw, 0.0, length_m, case="DL")

        for bld in loads_by_mid.get(m.member_id, []):
            if bld.load_shape == "UNI":
                if abs(bld.d1_m) <= 1e-4 and abs(bld.d2_m) <= 1e-4:
                    d1, d2 = 0.0, length_m
                else:
                    d1, d2 = max(0.0, bld.d1_m), min(length_m, bld.d2_m)
                w1, w2 = float(bld.w1_kn_m), float(bld.w1_kn_m)
            else:
                d1 = max(0.0, min(length_m, float(bld.d1_m)))
                d2 = max(d1, min(length_m, float(bld.d2_m)))
                w1, w2 = float(bld.w1_kn_m), float(bld.w2_kn_m)
            if d2 > d1 + 1e-6:
                pyn.add_member_dist_load(mname, "FY", w1, w2, d1, d2, case=bld.load_case)

    # Matching X-Z slab membrane diagonal struts when slab_panels are active
    if model.slab_panels:
        slab_t_by_key = {
            (sa.floor_level, sa.panel_id): sa.thickness_mm / 1000.0
            for sa in sizing.slab_assignments
        }
        node_pos_idx: dict[tuple[str, int, int], AnalyticalNode] = {
            (n.floor_level, int(round(n.x_m * 100)), int(round(n.z_m * 100))): n
            for n in nodes
            if not n.is_support
        }
        strut_idx = 0
        for sp in model.slab_panels:
            if sp.slab_action == "void" or len(sp.polygon_m) < 4:
                continue
            t_m = max(0.10, slab_t_by_key.get((sp.floor_level, sp.panel_id), 0.125))
            corners: list[AnalyticalNode] = []
            for px, pz in sp.polygon_m[:4]:
                nc = node_pos_idx.get((sp.floor_level, int(round(px * 100)), int(round(pz * 100))))
                if nc is not None:
                    corners.append(nc)
            if len(corners) < 4:
                continue
            for a_i, b_i in ((0, 2), (1, 3)):
                na_c, nb_c = corners[a_i], corners[b_i]
                if na_c.node_id == nb_c.node_id:
                    continue
                L_d = math.hypot(nb_c.x_m - na_c.x_m, nb_c.z_m - na_c.z_m)
                if L_d <= 0.25:
                    continue
                strut_idx += 1
                area_d = 0.25 * t_m * L_d
                sname = f"STRUT_S_{strut_idx}"
                mname = f"STRUT_M_{strut_idx}"
                pyn.add_section(sname, area_d, 1e-12, 1e-12, 1e-12)
                pyn.add_member(mname, f"N{na_c.node_id}", f"N{nb_c.node_id}", "CONC", sname)
                pyn.def_releases(mname, Ryi=True, Rzi=True, Ryj=True, Rzj=True)

    # Story windward lateral loads matching solver.py lines 1146-1165
    if lg.wind_summary and lg.wind_summary.stories:
        for st in lg.wind_summary.stories:
            lvl_nodes = [n for n in nodes if abs(n.y_m - st.elevation_m) <= 0.15 and not n.is_support]
            if not lvl_nodes:
                lvl_nodes = [n for n in nodes if n.floor_level == st.floor_level and not n.is_support]
            if not lvl_nodes:
                continue
            min_x = min(n.x_m for n in lvl_nodes)
            max_x = max(n.x_m for n in lvl_nodes)
            min_z = min(n.z_m for n in lvl_nodes)
            max_z = max(n.z_m for n in lvl_nodes)
            for key, axis, total_raw, face in (
                ("WX+", "FX", st.fx_kn, [n for n in lvl_nodes if abs(n.x_m - min_x) <= 0.25]),
                ("WX-", "FX", -st.fx_kn, [n for n in lvl_nodes if abs(n.x_m - max_x) <= 0.25]),
                ("WZ+", "FZ", st.fz_kn, [n for n in lvl_nodes if abs(n.z_m - min_z) <= 0.25]),
                ("WZ-", "FZ", -st.fz_kn, [n for n in lvl_nodes if abs(n.z_m - max_z) <= 0.25]),
            ):
                targets = face if face else lvl_nodes
                if targets and abs(total_raw) > 1e-9:
                    f_per = total_raw / len(targets)
                    for n in targets:
                        pyn.add_node_load(f"N{n.node_id}", axis, f_per, key)

    # Primary inspection combos + all design combos
    pyn.add_load_combo("PRIM_DL", {"DL": 1.0})
    pyn.add_load_combo("PRIM_WX+", {"WX+": 1.0})
    pyn.add_load_combo("PRIM_WZ+", {"WZ+": 1.0})
    design_combo_names: list[str] = []
    for c in lg.combinations:
        clean_factors = {k: float(v) for k, v in c.factors.items() if abs(float(v)) > 1e-6}
        if clean_factors:
            pyn.add_load_combo(c.name, clean_factors)
            if c.design_basis == "LRFD":
                design_combo_names.append(c.name)

    pyn.analyze_linear(check_statics=False)

    support_nodes = [n for n in nodes if n.is_support and n.support_type != "NONE"]
    sum_ry_dl = sum(float(pyn.nodes[f"N{n.node_id}"].RxnFY.get("PRIM_DL", 0.0)) for n in support_nodes)
    max_ry_pu = max(
        (float(pyn.nodes[f"N{n.node_id}"].RxnFY.get(cn, 0.0)) for n in support_nodes for cn in design_combo_names),
        default=0.0,
    )
    max_rxn_v = max(
        (
            math.hypot(
                float(pyn.nodes[f"N{n.node_id}"].RxnFX.get(cn, 0.0)),
                float(pyn.nodes[f"N{n.node_id}"].RxnFZ.get(cn, 0.0)),
            )
            for n in support_nodes
            for cn in design_combo_names
        ),
        default=0.0,
    )

    max_disp_wx = max(
        (
            math.hypot(float(pyn.nodes[f"N{n.node_id}"].DX.get("PRIM_WX+", 0.0)), float(pyn.nodes[f"N{n.node_id}"].DZ.get("PRIM_WX+", 0.0))) * 1000.0
            for n in nodes
        ),
        default=0.0,
    )
    max_disp_wz = max(
        (
            math.hypot(float(pyn.nodes[f"N{n.node_id}"].DX.get("PRIM_WZ+", 0.0)), float(pyn.nodes[f"N{n.node_id}"].DZ.get("PRIM_WZ+", 0.0))) * 1000.0
            for n in nodes
        ),
        default=0.0,
    )
    max_disp_dl_y = max(
        (abs(float(pyn.nodes[f"N{n.node_id}"].DY.get("PRIM_DL", 0.0))) * 1000.0 for n in nodes),
        default=0.0,
    )

    beam_max_m_neg = 0.0
    beam_max_m_pos = 0.0
    beam_max_vu = 0.0
    col_max_pu = 0.0
    col_max_mux = 0.0
    col_max_muy = 0.0

    for m in members:
        mem = pyn.members[f"M{m.member_id}"]
        length_m = mem.L()
        if m.member_type == "column":
            for cn in design_combo_names:
                pu_c = float(mem.axial(0.5 * length_m, cn))
                mux_c = max(abs(float(mem.max_moment("Mz", cn))), abs(float(mem.min_moment("Mz", cn))))
                muy_c = max(abs(float(mem.max_moment("My", cn))), abs(float(mem.min_moment("My", cn))))
                col_max_pu = max(col_max_pu, pu_c)
                col_max_mux = max(col_max_mux, mux_c)
                col_max_muy = max(col_max_muy, muy_c)
        else:
            for cn in design_combo_names:
                m_i = abs(float(mem.moment("Mz", 0.0, cn)))
                m_j = abs(float(mem.moment("Mz", length_m, cn)))
                m_pos = max(0.0, -float(mem.min_moment("Mz", cn)))
                vu_c = max(abs(float(mem.max_shear("Fy", cn))), abs(float(mem.min_shear("Fy", cn))))
                beam_max_m_neg = max(beam_max_m_neg, m_i, m_j)
                beam_max_m_pos = max(beam_max_m_pos, m_pos)
                beam_max_vu = max(beam_max_vu, vu_c)

    return {
        "sum_ry_dl": sum_ry_dl,
        "max_ry_pu": max_ry_pu,
        "max_rxn_v": max_rxn_v,
        "max_disp_wx_mm": max_disp_wx,
        "max_disp_wz_mm": max_disp_wz,
        "max_disp_dl_y_mm": max_disp_dl_y,
        "beam_max_mu_neg": beam_max_m_neg,
        "beam_max_mu_pos": beam_max_m_pos,
        "beam_max_vu": beam_max_vu,
        "col_max_pu": col_max_pu,
        "col_max_mux": col_max_mux,
        "col_max_muy": col_max_muy,
    }


def _build_3d_frame_project(spec: dict[str, Any]) -> ProjectState:
    """
    Build diverse 1–6 storey 3D RC buildings (regular, L/U/T irregular, setback,
    transfer girders, cantilevers, pinned beams, rotated columns, and optional slab struts)
    ready for deterministic dual-solver (ASEO DSM vs PyNite FEA) execution.
    """
    pid = spec["id"]
    x_coords: list[float] = spec["x_coords"]
    z_coords: list[float] = spec["z_coords"]
    storey_heights: list[float] = spec["storey_heights"]
    fc_mpa: float = float(spec.get("fc_mpa", 28.0))
    include_cracked: bool = bool(spec.get("cracked", True))
    base_support: str = spec.get("base_support", "FIXED")
    active_foot_cells: set[tuple[int, int]] = spec.get(
        "active_cells",
        {(ix, iz) for ix in range(len(x_coords) - 1) for iz in range(len(z_coords) - 1)},
    )
    upper_cells_fn = spec.get("upper_cells_fn")
    release_sec_beams: bool = bool(spec.get("release_beams", False))
    cantilever_m: float = float(spec.get("cantilever_m", 0.0))
    transfer_col: bool = bool(spec.get("transfer_col", False))
    col_beta: float = float(spec.get("col_beta", 0.0))
    asymmetric_stiffness: bool = bool(spec.get("asymmetric_stiffness", False))
    include_slabs: bool = bool(spec.get("include_slabs", False))
    udl_dl_kn_m: float = float(spec.get("udl_dl", 16.0))
    udl_ll_kn_m: float = float(spec.get("udl_ll", 8.0))
    wind_base_kn: float = float(spec.get("wind_kn", 24.0))

    elevs = [0.0]
    for h in storey_heights:
        elevs.append(round(elevs[-1] + h, 3))
    n_storeys = len(storey_heights)
    lvl_names = ["GF"] + [f"{s + 1}F" if s < n_storeys else "ROOF" for s in range(1, n_storeys + 1)]
    levels = [Level(id=ln, elevation_m=ev) for ln, ev in zip(lvl_names, elevs)]

    nodes: list[AnalyticalNode] = []
    node_map: dict[tuple[int, float, float], int] = {}
    next_nid = 1

    def _get_or_add_node(lvl_i: int, x_v: float, z_v: float, is_sup: bool = False, sup_type: str = "NONE") -> int:
        nonlocal next_nid
        key = (lvl_i, round(x_v, 3), round(z_v, 3))
        if key in node_map:
            return node_map[key]
        nid = next_nid
        next_nid += 1
        nodes.append(
            AnalyticalNode(
                node_id=nid,
                x_m=round(x_v, 3),
                y_m=elevs[lvl_i],
                z_m=round(z_v, 3),
                floor_level=lvl_names[lvl_i],
                is_support=is_sup,
                support_type=sup_type,  # type: ignore[arg-type]
            )
        )
        node_map[key] = nid
        return nid

    def _cells_at_storey(s_idx: int) -> set[tuple[int, int]]:
        if upper_cells_fn is not None:
            return upper_cells_fn(s_idx, active_foot_cells)
        return active_foot_cells

    # Grid points active at storey s (Union of active cell corners)
    def _grid_pts_for_cells(cells: set[tuple[int, int]]) -> set[tuple[int, int]]:
        pts: set[tuple[int, int]] = set()
        for ix, iz in cells:
            pts.update([(ix, iz), (ix + 1, iz), (ix, iz + 1), (ix + 1, iz + 1)])
        return pts

    members: list[AnalyticalMember] = []
    assigns: list[MemberPropertyAssignment] = []
    beam_loads: list[BeamDistributedLoad] = []
    slab_panels: list[SlabPanel] = []
    slab_asgns: list[SlabAssignment] = []
    next_mid = 1

    # Columns & Beams per storey
    # Discontinuous transfer column option skips 1F column at midpoint of first X-beam (0,0)-(1,0)
    mid_trans_x = 0.5 * (x_coords[0] + x_coords[1]) if len(x_coords) >= 2 else 0.0
    for s_idx in range(1, n_storeys + 1):
        cells_s = _cells_at_storey(s_idx)
        pts_s = sorted(_grid_pts_for_cells(cells_s))
        for ix, iz in pts_s:
            sup_t = base_support
            if base_support == "HYBRID":
                sup_t = "FIXED" if (ix + iz) % 2 == 0 else "PINNED"
            n_bot = _get_or_add_node(s_idx - 1, x_coords[ix], z_coords[iz], is_sup=(s_idx == 1), sup_type=(sup_t if s_idx == 1 else "NONE"))
            n_top = _get_or_add_node(s_idx, x_coords[ix], z_coords[iz])
            sec_c = "C2" if (asymmetric_stiffness and ix == len(x_coords) - 1) else "C1"
            beta_here = col_beta if (ix + iz) % 2 == 1 else 0.0
            mid = next_mid
            next_mid += 1
            members.append(
                AnalyticalMember(
                    member_id=mid,
                    member_type="column",
                    start_node=n_bot,
                    end_node=n_top,
                    floor_level=lvl_names[s_idx - 1],
                    length_m=storey_heights[s_idx - 1],
                )
            )
            assigns.append(MemberPropertyAssignment(member_id=mid, section_id=sec_c, beta_angle_deg=beta_here))

        # Horizontal beam edges of active cells
        x_edges: set[tuple[int, int, int]] = set()
        z_edges: set[tuple[int, int, int]] = set()
        for ix, iz in cells_s:
            x_edges.add((ix, ix + 1, iz))
            x_edges.add((ix, ix + 1, iz + 1))
            z_edges.add((ix, iz, iz + 1))
            z_edges.add((ix + 1, iz, iz + 1))

        for ix0, ix1, iz in sorted(x_edges):
            is_transfer_span = transfer_col and s_idx in (1, 2) and ix0 == 0 and iz == 0
            if is_transfer_span:
                tr_sec = "B_TR" if s_idx == 1 else "B1"
                n_a = _get_or_add_node(s_idx, x_coords[ix0], z_coords[iz])
                n_m = _get_or_add_node(s_idx, mid_trans_x, z_coords[iz])
                n_b = _get_or_add_node(s_idx, x_coords[ix1], z_coords[iz])
                for p0, p1, xa, xb in ((n_a, n_m, x_coords[ix0], mid_trans_x), (n_m, n_b, mid_trans_x, x_coords[ix1])):
                    mid = next_mid
                    next_mid += 1
                    members.append(
                        AnalyticalMember(
                            member_id=mid, member_type="primary_beam", start_node=p0, end_node=p1,
                            floor_level=lvl_names[s_idx], length_m=abs(xb - xa),
                        )
                    )
                    assigns.append(MemberPropertyAssignment(member_id=mid, section_id=tr_sec))
                    beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="DL", load_shape="UNI", w1_kn_m=-udl_dl_kn_m, w2_kn_m=-udl_dl_kn_m, source="t2"))
                    beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="LL", load_shape="UNI", w1_kn_m=-udl_ll_kn_m, w2_kn_m=-udl_ll_kn_m, source="t2"))
            else:
                n_a = _get_or_add_node(s_idx, x_coords[ix0], z_coords[iz])
                n_b = _get_or_add_node(s_idx, x_coords[ix1], z_coords[iz])
                span_l = abs(x_coords[ix1] - x_coords[ix0])
                mid = next_mid
                next_mid += 1
                is_rel = release_sec_beams and (0 < iz < len(z_coords) - 1)
                members.append(
                    AnalyticalMember(
                        member_id=mid, member_type="primary_beam", start_node=n_a, end_node=n_b,
                        floor_level=lvl_names[s_idx], length_m=span_l,
                    )
                )
                assigns.append(MemberPropertyAssignment(member_id=mid, section_id="B1", release_start_moment=is_rel, release_end_moment=is_rel))
                beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="DL", load_shape="UNI", w1_kn_m=-udl_dl_kn_m, w2_kn_m=-udl_dl_kn_m, source="t2"))
                beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="LL", load_shape="UNI", w1_kn_m=-udl_ll_kn_m, w2_kn_m=-udl_ll_kn_m, source="t2"))

        for ix, iz0, iz1 in sorted(z_edges):
            n_a = _get_or_add_node(s_idx, x_coords[ix], z_coords[iz0])
            n_b = _get_or_add_node(s_idx, x_coords[ix], z_coords[iz1])
            span_l = abs(z_coords[iz1] - z_coords[iz0])
            mid = next_mid
            next_mid += 1
            members.append(
                AnalyticalMember(
                    member_id=mid, member_type="primary_beam", start_node=n_a, end_node=n_b,
                    floor_level=lvl_names[s_idx], length_m=span_l,
                )
            )
            assigns.append(MemberPropertyAssignment(member_id=mid, section_id="B1"))
            beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="DL", load_shape="UNI", w1_kn_m=-udl_dl_kn_m, w2_kn_m=-udl_dl_kn_m, source="t2"))
            beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="LL", load_shape="UNI", w1_kn_m=-udl_ll_kn_m, w2_kn_m=-udl_ll_kn_m, source="t2"))

        # Optional discontinuous upper column sitting on the transfer beam midpoint at s_idx == 2
        if transfer_col and s_idx == 2:
            n_tbot = _get_or_add_node(1, mid_trans_x, z_coords[0])
            n_ttop = _get_or_add_node(2, mid_trans_x, z_coords[0])
            mid = next_mid
            next_mid += 1
            members.append(
                AnalyticalMember(
                    member_id=mid, member_type="column", start_node=n_tbot, end_node=n_ttop,
                    floor_level=lvl_names[1], length_m=storey_heights[1],
                )
            )
            assigns.append(MemberPropertyAssignment(member_id=mid, section_id="C1"))

        # Optional cantilever overhang off right-hand perimeter nodes
        if cantilever_m > 0.1 and s_idx == 1:
            max_ix_s = max(ix + 1 for ix, _ in cells_s)
            z_pts_s = sorted({iz for _, iz in cells_s} | {iz + 1 for _, iz in cells_s})
            for iz in z_pts_s[:2]:
                n_root = _get_or_add_node(s_idx, x_coords[max_ix_s], z_coords[iz])
                n_tip = _get_or_add_node(s_idx, x_coords[max_ix_s] + cantilever_m, z_coords[iz])
                mid = next_mid
                next_mid += 1
                members.append(
                    AnalyticalMember(
                        member_id=mid, member_type="cantilever_beam", start_node=n_root, end_node=n_tip,
                        floor_level=lvl_names[s_idx], length_m=cantilever_m,
                    )
                )
                assigns.append(MemberPropertyAssignment(member_id=mid, section_id="B1"))
                beam_loads.append(BeamDistributedLoad(member_id=mid, load_case="DL", load_shape="UNI", w1_kn_m=-udl_dl_kn_m, w2_kn_m=-udl_dl_kn_m, source="t2"))

        # Optional matching X-Z diagonal slab membrane struts
        if include_slabs:
            for ix, iz in sorted(cells_s):
                x0, x1 = x_coords[ix], x_coords[ix + 1]
                z0, z1 = z_coords[iz], z_coords[iz + 1]
                pid_s = f"S-{lvl_names[s_idx]}-{ix}{iz}"
                area_p = abs(x1 - x0) * abs(z1 - z0)
                slab_panels.append(
                    SlabPanel(
                        panel_id=pid_s,
                        floor_level=lvl_names[s_idx],
                        lx_m=min(abs(x1 - x0), abs(z1 - z0)),
                        ly_m=max(abs(x1 - x0), abs(z1 - z0)),
                        slab_action="two_way",
                        gross_area_sqm=area_p,
                        opening_deduction_sqm=0.0,
                        net_area_sqm=area_p,
                        polygon_m=[(x0, z0), (x1, z0), (x1, z1), (x0, z1)],
                    )
                )
                slab_asgns.append(SlabPropertyAssignment(panel_id=pid_s, floor_level=lvl_names[s_idx], thickness_mm=150.0))

    sections = [
        SectionDefinition(section_id="C1", label="C1", category="column", width_mm=float(spec.get("col_b", 400.0)), depth_mm=float(spec.get("col_h", 400.0))),
        SectionDefinition(section_id="C2", label="C2", category="column", width_mm=550.0, depth_mm=650.0),
        SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=float(spec.get("beam_b", 300.0)), depth_mm=float(spec.get("beam_h", 500.0))),
        SectionDefinition(section_id="B_TR", label="B_TR", category="primary_beam", width_mm=400.0, depth_mm=750.0),
    ]
    wind_stories = [
        StoryWindResult(
            floor_level=lvl_names[s_idx],
            elevation_m=elevs[s_idx],
            kz=1.0,
            qz_kpa=1.0,
            fx_kn=round(wind_base_kn * (elevs[s_idx] / elevs[-1]), 3),
            fz_kn=round(wind_base_kn * 0.85 * (elevs[s_idx] / elevs[-1]), 3),
        )
        for s_idx in range(1, n_storeys + 1)
    ]

    return ProjectState(
        project_info=ProjectInfo(
            project_id=pid,
            project_name=spec["name"],
            materials={"fc_mpa": fc_mpa, "fy_mpa": 415.0, "concrete_density_kn_m3": 24.0},
        ),
        levels=levels,
        columns=[],
        structural_model=StructuralModelState(nodes=nodes, members=members, slab_panels=slab_panels),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=fc_mpa, fy_main_mpa=415.0, density_kn_m3=24.0),
            sections=sections,
            member_assignments=assigns,
            slab_assignments=slab_asgns,
            options=SizingOptions(include_cracked_modifiers=include_cracked),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=beam_loads,
            wind_summary=WindSummary(
                base_shear_x_kn=sum(s.fx_kn for s in wind_stories),
                base_shear_z_kn=sum(s.fz_kn for s in wind_stories),
                stories=wind_stories,
            ),
            seismic=SeismicParameters(use_response_spectrum=False, use_pdelta=False),
            options=LoadGenerationOptions(include_rigid_diaphragm=False, include_lrfd_combos=True, include_asd_combos=False),
            combinations=[
                LoadCombinationDef(combo_id=1, name="1.4 DL", design_basis="LRFD", factors={"DL": 1.4}),
                LoadCombinationDef(combo_id=2, name="1.2 DL + 1.6 LL", design_basis="LRFD", factors={"DL": 1.2, "LL": 1.6}),
                LoadCombinationDef(combo_id=3, name="1.2 DL + 1.0 WX+ + 0.5 LL", design_basis="LRFD", factors={"DL": 1.2, "WX+": 1.0, "LL": 0.5}),
                LoadCombinationDef(combo_id=4, name="1.2 DL + 1.0 WZ+ + 0.5 LL", design_basis="LRFD", factors={"DL": 1.2, "WZ+": 1.0, "LL": 0.5}),
            ],
        ),
    )


def _l_cells(nx: int, nz: int) -> set[tuple[int, int]]:
    return {(ix, iz) for ix in range(nx) for iz in range(nz) if not (ix == nx - 1 and iz == nz - 1)}


def _u_cells(nx: int, nz: int) -> set[tuple[int, int]]:
    return {(ix, iz) for ix in range(nx) for iz in range(nz) if not (ix == 1 and iz == nz - 1)}


def _t_cells(nx: int, nz: int) -> set[tuple[int, int]]:
    return {(ix, iz) for ix in range(nx) for iz in range(nz) if not (iz == 0 and ix in (0, nx - 1))}


def _setback_upper(s_idx: int, base_cells: set[tuple[int, int]]) -> set[tuple[int, int]]:
    if s_idx <= 2:
        return base_cells
    return {(ix, iz) for ix, iz in base_cells if ix < max(1, max(c[0] for c in base_cells)) and iz <= max(c[1] for c in base_cells)}


def build_tier2_specs() -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []

    # 1..20: Bare Regular 1-6 Storey Frames
    reg_configs = [
        ("T2-01", "1F 1x1 Portal Regular", [0, 5.0], [0, 4.5], [3.5], 28.0, False, "FIXED", 350, 350, 0.0),
        ("T2-02", "1F 2x1 Frame Pinned Base", [0, 4.5, 9.5], [0, 5.0], [3.8], 28.0, True, "PINNED", 400, 400, 0.0),
        ("T2-03", "2F 2x2 Symmetric Regular", [0, 5.0, 10.0], [0, 4.5, 9.0], [3.6, 3.2], 28.0, True, "FIXED", 400, 400, 0.0),
        ("T2-04", "2F 2x2 Rotated Columns 90d", [0, 6.0, 12.0], [0, 4.0, 8.0], [3.5, 3.2], 28.0, True, "FIXED", 350, 550, 90.0),
        ("T2-05", "2F 3x2 Unequal Bays", [0, 4.0, 9.5, 14.0], [0, 4.2, 8.8], [3.8, 3.2], 35.0, True, "FIXED", 400, 500, 0.0),
        ("T2-06", "3F 2x2 Uncracked Stiffness", [0, 5.0, 10.0], [0, 5.0, 10.0], [3.8, 3.2, 3.2], 21.0, False, "FIXED", 450, 450, 0.0),
        ("T2-07", "3F 2x3 Rotated Columns 30d", [0, 4.5, 9.5], [0, 4.0, 8.0, 12.0], [3.6, 3.2, 3.2], 28.0, True, "FIXED", 350, 550, 30.0),
        ("T2-08", "3F 3x3 Commercial Grid", [0, 5.5, 11.0, 16.5], [0, 5.0, 10.0, 15.0], [4.0, 3.4, 3.4], 35.0, True, "FIXED", 450, 450, 0.0),
        ("T2-09", "3F 1x3 Long Corridor", [0, 7.5], [0, 4.0, 8.0, 12.0], [3.5, 3.2, 3.2], 28.0, True, "FIXED", 400, 550, 0.0),
        ("T2-10", "4F 2x2 High Strength fc=42", [0, 5.0, 10.0], [0, 5.0, 10.0], [4.0, 3.2, 3.2, 3.2], 42.0, True, "FIXED", 450, 450, 0.0),
        ("T2-11", "4F 3x2 Hybrid Pinned/Fixed Base", [0, 4.5, 9.0, 13.5], [0, 4.5, 9.0], [3.8, 3.2, 3.2, 3.2], 28.0, True, "HYBRID", 450, 450, 0.0),
        ("T2-12", "4F 2x2 Tall Soft First Storey", [0, 5.5, 11.0], [0, 5.0, 10.0], [5.2, 3.2, 3.2, 3.2], 28.0, True, "FIXED", 500, 500, 0.0),
        ("T2-13", "4F 3x3 Rotated Cols 45d", [0, 4.0, 8.5, 13.0], [0, 4.5, 9.0, 13.5], [3.6, 3.2, 3.2, 3.2], 35.0, True, "FIXED", 350, 550, 45.0),
        ("T2-14", "5F 2x2 Slender Office", [0, 5.0, 10.0], [0, 5.0, 10.0], [4.0, 3.3, 3.3, 3.3, 3.0], 35.0, True, "FIXED", 500, 500, 0.0),
        ("T2-15", "5F 3x2 Unequal Storey Heights", [0, 5.0, 11.0, 16.0], [0, 5.0, 10.0], [4.5, 3.8, 3.2, 3.2, 3.0], 35.0, True, "FIXED", 500, 550, 90.0),
        ("T2-16", "5F 2x3 Deep Spans 7.5m", [0, 7.5, 15.0], [0, 4.5, 9.0, 13.5], [4.0, 3.4, 3.4, 3.4, 3.4], 42.0, True, "FIXED", 500, 500, 0.0),
        ("T2-17", "6F 2x2 High-Rise Frame", [0, 5.5, 11.0], [0, 5.5, 11.0], [4.2, 3.4, 3.4, 3.2, 3.2, 3.2], 42.0, True, "FIXED", 550, 550, 0.0),
        ("T2-18", "6F 3x2 Rectangular Cols", [0, 5.0, 10.0, 15.0], [0, 5.0, 10.0], [4.0, 3.2, 3.2, 3.2, 3.2, 3.2], 35.0, True, "FIXED", 450, 650, 0.0),
        ("T2-19", "6F 2x3 Low Grade fc=21 Uncracked", [0, 4.5, 9.0], [0, 4.0, 8.0, 12.0], [3.6, 3.0, 3.0, 3.0, 3.0, 3.0], 21.0, False, "FIXED", 500, 500, 0.0),
        ("T2-20", "2F 2x2 Heavy Gravity", [0, 6.5, 13.0], [0, 6.0, 12.0], [4.0, 3.6], 28.0, True, "FIXED", 450, 450, 0.0),
    ]
    for pid, name, xc, zc, sh, fc, cr, bs, cb, ch, beta in reg_configs:
        specs.append({
            "id": pid, "name": name, "category": "PyNite Bare Regular",
            "x_coords": xc, "z_coords": zc, "storey_heights": sh,
            "fc_mpa": fc, "cracked": cr, "base_support": bs, "col_b": cb, "col_h": ch, "col_beta": beta,
            "udl_dl": 24.0 if pid == "T2-20" else 16.0,
        })

    # 21..30: Bare Irregular Plans (L / U / T / Setbacks)
    irreg_configs = [
        ("T2-21", "2F L-Shaped Plan", [0, 4.5, 9.0], [0, 4.5, 9.0], [3.5, 3.2], _l_cells(2, 2), None),
        ("T2-22", "3F L-Shaped Re-entrant", [0, 5.0, 10.0, 14.5], [0, 4.5, 9.0], [3.8, 3.2, 3.2], _l_cells(3, 2), None),
        ("T2-23", "3F U-Shaped Courtyard", [0, 4.0, 8.5, 12.5], [0, 4.5, 9.0], [3.6, 3.2, 3.2], _u_cells(3, 2), None),
        ("T2-24", "4F U-Shaped Deep Wing", [0, 4.5, 9.5, 14.0], [0, 4.0, 8.0, 12.0], [3.8, 3.2, 3.2, 3.2], _u_cells(3, 3), None),
        ("T2-25", "3F T-Shaped Wing", [0, 4.0, 8.0, 12.0], [0, 4.5, 9.0], [3.6, 3.2, 3.2], _t_cells(3, 2), None),
        ("T2-26", "4F Vertical Setback Podium", [0, 4.5, 9.0, 13.5], [0, 4.5, 9.0], [4.0, 3.2, 3.2, 3.0], {(ix, iz) for ix in range(3) for iz in range(2)}, _setback_upper),
        ("T2-27", "5F Setback Tower", [0, 5.0, 10.0, 15.0], [0, 5.0, 10.0], [4.2, 3.4, 3.2, 3.2, 3.0], {(ix, iz) for ix in range(3) for iz in range(2)}, _setback_upper),
        ("T2-28", "4F L-Plan + Setback Roof", [0, 4.5, 9.0, 13.5], [0, 4.5, 9.0], [3.8, 3.2, 3.2, 3.0], _l_cells(3, 2), _setback_upper),
        ("T2-29", "2F Stepped Bay Sizes", [0, 3.5, 9.0, 13.0], [0, 3.8, 9.5], [3.6, 3.4], {(ix, iz) for ix in range(3) for iz in range(2)}, None),
        ("T2-30", "3F L-Plan Pinned Base", [0, 5.0, 10.0], [0, 5.0, 10.0], [3.8, 3.2, 3.2], _l_cells(2, 2), None),
    ]
    for pid, name, xc, zc, sh, cells, ufn in irreg_configs:
        specs.append({
            "id": pid, "name": name, "category": "PyNite Bare Irregular",
            "x_coords": xc, "z_coords": zc, "storey_heights": sh,
            "active_cells": cells, "upper_cells_fn": ufn,
            "base_support": "PINNED" if pid == "T2-30" else "FIXED",
        })

    # 31..40: Bare Structural Complexity (Transfer, Cantilevers, Releases, Eccentric)
    comp_configs = [
        ("T2-31", "3F Transfer Girder & Discont Col", [0, 6.0, 11.0], [0, 4.5, 9.0], [4.0, 3.2, 3.2], {"transfer_col": True}),
        ("T2-32", "4F Transfer + Pinned Sec Beams", [0, 6.5, 11.5], [0, 4.0, 8.0, 12.0], [4.2, 3.2, 3.2, 3.2], {"transfer_col": True, "release_beams": True}),
        ("T2-33", "2F 2.0m Balcony Cantilevers", [0, 5.0, 10.0], [0, 4.5, 9.0], [3.6, 3.2], {"cantilever_m": 2.0}),
        ("T2-34", "3F 2.5m Cantilever + Releases", [0, 5.5, 11.0], [0, 4.0, 8.0, 12.0], [3.8, 3.2, 3.2], {"cantilever_m": 2.5, "release_beams": True}),
        ("T2-35", "3F Pinned Interior Beams", [0, 5.0, 10.0], [0, 4.0, 8.0, 12.0], [3.6, 3.2, 3.2], {"release_beams": True}),
        ("T2-36", "4F Torsional Stiffness Eccentricity", [0, 5.0, 10.0], [0, 5.0, 10.0], [4.0, 3.2, 3.2, 3.2], {"asymmetric_stiffness": True}),
        ("T2-37", "3F Eccentric + Rotated Columns", [0, 4.5, 9.5, 14.5], [0, 4.5, 9.0], [3.8, 3.2, 3.2], {"asymmetric_stiffness": True, "col_beta": 90.0, "col_b": 350.0, "col_h": 550.0}),
        ("T2-38", "4F Transfer + Cantilever Combo", [0, 6.0, 11.0], [0, 5.0, 10.0], [4.0, 3.2, 3.2, 3.2], {"transfer_col": True, "cantilever_m": 1.8}),
        ("T2-39", "5F Hybrid Base + Eccentric", [0, 5.0, 10.0], [0, 5.0, 10.0], [4.2, 3.2, 3.2, 3.2, 3.2], {"base_support": "HYBRID", "asymmetric_stiffness": True}),
        ("T2-40", "2F Transfer + L-Shape Plan", [0, 6.0, 11.0], [0, 4.5, 9.0], [3.8, 3.2], {"transfer_col": True, "active_cells": _l_cells(2, 2)}),
    ]
    for pid, name, xc, zc, sh, extra in comp_configs:
        specs.append({
            "id": pid, "name": name, "category": "PyNite Bare Complex",
            "x_coords": xc, "z_coords": zc, "storey_heights": sh,
            **extra,
        })

    # 41..55: 15 Diaphragm-Coupled Frames (matching X-Z Slab Diagonal Struts in both solvers)
    diaph_configs = [
        ("T2-41", "2F Regular + Diaphragm Struts", [0, 5.0, 10.0], [0, 5.0, 10.0], [3.6, 3.2], {}),
        ("T2-42", "3F Regular + Diaphragm Struts", [0, 5.5, 11.0], [0, 4.5, 9.0], [3.8, 3.2, 3.2], {}),
        ("T2-43", "4F 3x2 + Diaphragm Struts", [0, 4.5, 9.0, 13.5], [0, 4.5, 9.0], [4.0, 3.2, 3.2, 3.2], {}),
        ("T2-44", "5F Tower + Diaphragm Struts", [0, 5.0, 10.0], [0, 5.0, 10.0], [4.2, 3.4, 3.2, 3.2, 3.0], {"col_b": 450.0, "col_h": 450.0}),
        ("T2-45", "6F High-Rise + Diaphragm Struts", [0, 5.0, 10.0], [0, 4.5, 9.0], [4.2, 3.4, 3.4, 3.2, 3.2, 3.2], {"fc_mpa": 35.0, "col_b": 500.0, "col_h": 500.0}),
        ("T2-46", "3F L-Plan + Diaphragm Struts", [0, 5.0, 10.0], [0, 5.0, 10.0], [3.6, 3.2, 3.2], {"active_cells": _l_cells(2, 2)}),
        ("T2-47", "4F U-Plan + Diaphragm Struts", [0, 4.5, 9.0, 13.5], [0, 4.5, 9.0], [3.8, 3.2, 3.2, 3.2], {"active_cells": _u_cells(3, 2)}),
        ("T2-48", "3F T-Plan + Diaphragm Struts", [0, 4.0, 8.0, 12.0], [0, 4.5, 9.0], [3.6, 3.2, 3.2], {"active_cells": _t_cells(3, 2)}),
        ("T2-49", "4F Setback + Diaphragm Struts", [0, 5.0, 10.0, 15.0], [0, 5.0, 10.0], [4.0, 3.2, 3.2, 3.0], {"upper_cells_fn": _setback_upper}),
        ("T2-50", "4F Soft Storey + Diaphragm Struts", [0, 5.0, 10.0], [0, 5.0, 10.0], [5.4, 3.2, 3.2, 3.2], {"col_b": 450.0, "col_h": 450.0}),
        ("T2-51", "3F Torsional Eccentric + Diaphragm", [0, 5.0, 10.0], [0, 5.0, 10.0], [3.8, 3.2, 3.2], {"asymmetric_stiffness": True}),
        ("T2-52", "3F Transfer Girder + Diaphragm", [0, 6.0, 11.0], [0, 4.5, 9.0], [4.0, 3.2, 3.2], {"transfer_col": True}),
        ("T2-53", "3F Pinned Sec Beams + Diaphragm", [0, 5.0, 10.0], [0, 4.0, 8.0, 12.0], [3.6, 3.2, 3.2], {"release_beams": True}),
        ("T2-54", "3F Cantilever + Diaphragm Struts", [0, 5.0, 10.0], [0, 4.5, 9.0], [3.8, 3.2, 3.2], {"cantilever_m": 2.0}),
        ("T2-55", "4F Rotated 45d Cols + Diaphragm", [0, 4.5, 9.0], [0, 4.5, 9.0], [3.8, 3.2, 3.2, 3.2], {"col_beta": 45.0, "col_b": 350.0, "col_h": 550.0}),
    ]
    for pid, name, xc, zc, sh, extra in diaph_configs:
        specs.append({
            "id": pid, "name": name, "category": "PyNite Diaphragm Struts",
            "x_coords": xc, "z_coords": zc, "storey_heights": sh,
            "include_slabs": True,
            **extra,
        })

    assert len(specs) == 55
    return specs


def evaluate_tier2_model(spec: dict[str, Any]) -> BenchmarkResult:
    p = _build_3d_frame_project(spec)
    # PyNiteFEA Member3D is strictly Euler-Bernoulli (no shear area); match physics for Tier 2 parity
    res_aseo: AnalysisResults = solve_frame_dsm(p, include_shear_deformation=False)
    pyn_out = _solve_with_pynite(p)

    # Extract identical aggregate quantities from ASEO AnalysisResults
    sum_ry_dl_aseo = float(res_aseo.primary_vertical_reactions_kn["DL"])
    max_ry_pu_aseo = max((r.max_lrfd_pu_kn for r in res_aseo.support_reactions), default=0.0)
    max_rxn_v_aseo = max((r.max_lrfd_v_kn for r in res_aseo.support_reactions), default=0.0)
    max_disp_wx_aseo = max(
        (math.hypot(v[0], v[2]) for v in res_aseo.case_displacements_mm["WX+"].values()),
        default=0.0,
    )
    max_disp_wz_aseo = max(
        (math.hypot(v[0], v[2]) for v in res_aseo.case_displacements_mm["WZ+"].values()),
        default=0.0,
    )
    max_disp_dl_y_aseo = max(
        (abs(v[1]) for v in res_aseo.case_displacements_mm["DL"].values()),
        default=0.0,
    )
    bm_neg_aseo = max((max(b.mu_neg_start_knm, b.mu_neg_end_knm) for b in res_aseo.beam_envelopes.values()), default=0.0)
    bm_pos_aseo = max((b.mu_pos_mid_knm for b in res_aseo.beam_envelopes.values()), default=0.0)
    bm_vu_aseo = max((b.vu_max_kn for b in res_aseo.beam_envelopes.values()), default=0.0)
    col_pu_aseo = max((c.pu_max_kn for c in res_aseo.column_envelopes.values()), default=0.0)
    col_mux_aseo = max((c.mux_max_knm for c in res_aseo.column_envelopes.values()), default=0.0)
    col_muy_aseo = max((c.muy_max_knm for c in res_aseo.column_envelopes.values()), default=0.0)

    metrics = [
        compare_metric("DL Sum Reaction Ry", pyn_out["sum_ry_dl"], sum_ry_dl_aseo, "kN", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Max LRFD Support Pu", pyn_out["max_ry_pu"], max_ry_pu_aseo, "kN", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Max LRFD Support V", pyn_out["max_rxn_v"], max_rxn_v_aseo, "kN", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Max WX+ Horiz Disp", pyn_out["max_disp_wx_mm"], max_disp_wx_aseo, "mm", 0.5, abs_floor=0.05, abs_tol=0.01),
        compare_metric("Max WZ+ Horiz Disp", pyn_out["max_disp_wz_mm"], max_disp_wz_aseo, "mm", 0.5, abs_floor=0.05, abs_tol=0.01),
        compare_metric("Max DL Vert Disp |dy|", pyn_out["max_disp_dl_y_mm"], max_disp_dl_y_aseo, "mm", 0.5, abs_floor=0.05, abs_tol=0.01),
        compare_metric("Beam Max Mu-", pyn_out["beam_max_mu_neg"], bm_neg_aseo, "kN·m", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Beam Max Mu+", pyn_out["beam_max_mu_pos"], bm_pos_aseo, "kN·m", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Beam Max Vu", pyn_out["beam_max_vu"], bm_vu_aseo, "kN", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Col Max Pu", pyn_out["col_max_pu"], col_pu_aseo, "kN", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Col Max Mux", pyn_out["col_max_mux"], col_mux_aseo, "kN·m", 0.5, abs_floor=1.0, abs_tol=0.05),
        compare_metric("Col Max Muy", pyn_out["col_max_muy"], col_muy_aseo, "kN·m", 0.5, abs_floor=1.0, abs_tol=0.05),
    ]
    status, max_abs = summarize_benchmark_status(metrics)
    return BenchmarkResult(
        model_id=spec["id"],
        tier=2,
        name=spec["name"],
        category=spec["category"],
        status=status,
        max_abs_diff_pct=max_abs,
        metrics=metrics,
        notes=[f"nodes={len(p.structural_model.nodes)}, members={len(p.structural_model.members)}, slabs={len(p.structural_model.slab_panels)}"],
    )


def run_tier2_suite(limit: int | None = None) -> list[BenchmarkResult]:
    if not _has_pynite():
        raise RuntimeError("PyNiteFEA is not installed; install backend/requirements-dev.txt to run Tier 2 benchmarks.")
    specs = build_tier2_specs()
    if limit is not None:
        specs = specs[:limit]
    return [evaluate_tier2_model(spec) for spec in specs]
