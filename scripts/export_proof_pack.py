"""
Anonymized Proof Pack Exporter (02_rc_frame_3f)
=============================================
Generates a complete, reproducible, PII-free OBO structural submittal & verification
Proof Pack for benchmarks/02_rc_frame_3f into exports/proof_pack_02_rc_frame_3f/:
  1. OBO_Calculation_Report.pdf
  2. OBO_Calculation_Report.docx
  3. Structural_Plans.dxf
  4. Structural_Sheets.zip
  5. Model.std
  6. STAAD_Comparison.json
  7. VV_Certificate.json
  8. MANIFEST.md

Usage:
  python scripts/export_proof_pack.py
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.cad.dxf_builder import build_default_sheet_configs, build_dxf_bytes, build_sheets_zip
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.models import CadDrawingOptions, ProjectState
from backend.app.profile import EngineerProfile
from backend.app.reports.docx_builder import build_calculation_report_docx
from backend.app.reports.pdf_builder import build_calculation_report_pdf
from backend.app.staad import build_staad_text
from backend.app.storage import _migrate_project_dict
from backend.app.verification.engine import get_git_commit_sha, run_verification_suite

MODEL_JSON = ROOT / "benchmarks" / "02_rc_frame_3f" / "aseo_model.json"
COMPARISON_JSON = ROOT / "benchmarks" / "02_rc_frame_3f" / "comparison_report.json"
OUT_DIR = ROOT / "exports" / "proof_pack_02_rc_frame_3f"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _anonymized_profile() -> EngineerProfile:
    return EngineerProfile(
        full_name="Engr. [ANONYMIZED EOR], CE, M.ASEP",
        prc_license_no="PRC-0000000 (ANONYMIZED)",
        prc_validity="2028-12-31",
        ptr_no="PTR-0000000 (ANONYMIZED)",
        ptr_date_issued="2026-01-01",
        ptr_place_issued="Baguio City, Philippines",
        tin="000-000-000-000",
        firm_name="ASEO Independent Structural Research Practice (Anonymized)",
        office_address="Baguio City, Benguet, Philippines",
        contact_info="research@example.invalid",
        initials="EOR",
    )


def export_proof_pack(out_dir: Path = OUT_DIR) -> dict[str, Path]:
    if not MODEL_JSON.is_file():
        raise FileNotFoundError(f"Benchmark model not found: {MODEL_JSON}")
    if not COMPARISON_JSON.is_file():
        raise FileNotFoundError(f"Comparison report not found: {COMPARISON_JSON}")

    raw = json.loads(MODEL_JSON.read_text(encoding="utf-8"))
    project = ProjectState.model_validate(_migrate_project_dict(raw))

    # Strip / override identifying project metadata with anonymized proof-pack identifiers
    project.project_info.project_id = "ASEO-PROOF-3F"
    project.project_info.project_name = "Anonymized 3-Storey RC Building (ASEO Proof Pack)"
    project.project_info.location = "Baguio City, Philippines (Seismic Zone 4)"

    anon_profile = _anonymized_profile()

    # Re-run deterministic 3D DSM + NSCP 2015 / ACI 318 design and live V&V suite (non-persistent)
    ad_state, _ = run_analysis_and_design(project)
    project.analysis_design = ad_state
    vv_cert = run_verification_suite(persist=False)

    cad_opts = CadDrawingOptions(sheet_size="A1", preset="a1_permit_set")
    cad_opts.sheets = build_default_sheet_configs(project, cad_opts)

    out_dir.mkdir(parents=True, exist_ok=True)

    pdf_path = out_dir / "OBO_Calculation_Report.pdf"
    docx_path = out_dir / "OBO_Calculation_Report.docx"
    dxf_path = out_dir / "Structural_Plans.dxf"
    zip_path = out_dir / "Structural_Sheets.zip"
    std_path = out_dir / "Model.std"
    staad_cmp_path = out_dir / "STAAD_Comparison.json"
    vv_path = out_dir / "VV_Certificate.json"
    manifest_path = out_dir / "MANIFEST.md"

    pdf_path.write_bytes(build_calculation_report_pdf(project, profile=anon_profile, include_bom=True))
    docx_path.write_bytes(build_calculation_report_docx(project, profile=anon_profile, include_bom=True))
    dxf_bytes, _cad_state = build_dxf_bytes(project, options=cad_opts, profile=anon_profile)
    dxf_path.write_bytes(dxf_bytes)
    zip_path.write_bytes(build_sheets_zip(project, options=cad_opts, profile=anon_profile))
    std_path.write_text(build_staad_text(project), encoding="utf-8")
    staad_cmp_bytes = COMPARISON_JSON.read_bytes()
    staad_cmp_path.write_bytes(staad_cmp_bytes)
    vv_path.write_text(json.dumps(vv_cert, indent=2), encoding="utf-8")

    cmp_data = json.loads(staad_cmp_bytes.decode("utf-8"))
    mp = cmp_data.get("member_parity", {})
    sup_m = mp.get("supports", {}).get("metrics", {}).get("ry_asd_kn", {})
    bm_m = mp.get("beams", {}).get("metrics", {})
    col_m = mp.get("columns", {}).get("metrics", {})

    beam_max_dcr = max((b.governing_dcr for b in ad_state.beam_designs), default=0.0)
    col_max_dcr = max((c.governing_dcr for c in ad_state.column_designs), default=0.0)
    ftg_max_dcr = max((f.governing_dcr for f in ad_state.footing_designs), default=0.0)

    artifact_specs = [
        ("OBO_Calculation_Report.pdf", "OBO Permit Calculation Report (A4 PDF, anonymized EOR)", pdf_path),
        ("OBO_Calculation_Report.docx", "OBO Permit Calculation Report (Editable Word DOCX, anonymized EOR)", docx_path),
        ("Structural_Plans.dxf", "Complete Multi-Sheet CAD Plan Set (AutoCAD R2013 DXF)", dxf_path),
        ("Structural_Sheets.zip", "Per-Sheet Print & DXF Package (A1 permit sheets ZIP)", zip_path),
        ("Model.std", "Generated STAAD.Pro Analytical Input Deck (.std)", std_path),
        ("STAAD_Comparison.json", "External Solver Parity Report vs. Bentley STAAD.Pro V8i SS6", staad_cmp_path),
        ("VV_Certificate.json", "Automated Software V&V Benchmark Certificate", vv_path),
    ]

    now_utc = datetime.now(timezone.utc).isoformat()
    commit_sha = get_git_commit_sha()
    levels_summary = ", ".join(f"{lv.id} ({lv.elevation_m:.1f} m)" for lv in project.levels)
    mats = project.project_info.materials

    manifest_lines = [
        "# ASEO Anonymized Proof Pack — `02_rc_frame_3f`",
        "",
        f"- **Generated (UTC):** `{now_utc}`",
        f"- **Git Commit:** `{commit_sha}`",
        f"- **Project ID / Title:** `{project.project_info.project_id}` — {project.project_info.project_name}",
        f"- **Location / Code:** {project.project_info.location} | {project.project_info.design_code}",
        "- **Privacy Notice:** All Engineer-of-Record (EOR) identifiers, PRC/PTR/TIN numbers, and firm contact fields in this Proof Pack are anonymized placeholders for peer/academic review.",
        "",
        "## Exported Files & Integrity Digests",
        "",
        "| File | Description | Size (KB) | SHA-256 |",
        "|---|---|---:|---|",
    ]
    for fname, desc, fpath in artifact_specs:
        size_kb = fpath.stat().st_size / 1024.0
        digest = _sha256_file(fpath)
        manifest_lines.append(f"| `{fname}` | {desc} | `{size_kb:,.1f}` | `{digest}` |")

    manifest_lines.extend(
        [
            "",
            "## Key Design Summary (`02_rc_frame_3f`)",
            "",
            f"- **Stories:** {levels_summary}",
            f"- **Materials:** $f'_c = {mats.fc_mpa:.1f}$ MPa, $f_y = {mats.fy_mpa:.1f}$ MPa, $\\gamma_c = {mats.concrete_density_kn_m3:.1f}$ kN/m³",
            f"- **Analytical Mesh:** `{len(project.structural_model.nodes)}` nodes, `{len(project.structural_model.members)}` frame members, `{len(project.structural_model.slab_panels)}` slab panels",
            f"- **Designed Elements:** `{len(ad_state.beam_designs)}` beams (max DCR `{beam_max_dcr:.3f}`), `{len(ad_state.column_designs)}` columns (max DCR `{col_max_dcr:.3f}`), `{len(ad_state.footing_designs)}` footings (max DCR `{ftg_max_dcr:.3f}`)",
            "",
            "## External STAAD Benchmark Summary",
            "",
            f"- **Reference Engine:** {cmp_data.get('staad_engine', 'Bentley STAAD.Pro V8i SELECTseries 6')}",
            f"- **Completeness:** `{cmp_data.get('completeness_status')}` (`{cmp_data.get('completeness_pct')}%`)",
            f"- **Building-Level Envelope:** `{cmp_data.get('match_count')}/{cmp_data.get('total_metrics')}` strict `MATCH`, `{cmp_data.get('allowed_close_count')}` documented drift formulation `CLOSE` exception (`unallowed_close_count = {cmp_data.get('unallowed_close_count')}`)",
            (
                f"- **Per-Member Median |Δ|%:** Supports `{mp.get('supports', {}).get('total_matched')}` ($R_y$ `{sup_m.get('median_abs_diff_pct')}%`), "
                f"Beams `{mp.get('beams', {}).get('total_matched')}` ($M_u^-$ `{bm_m.get('mu_neg', {}).get('median_abs_diff_pct')}%`, $M_u^+$ `{bm_m.get('mu_pos_mid_knm', {}).get('median_abs_diff_pct')}%`, $V_u$ `{bm_m.get('vu_max_kn', {}).get('median_abs_diff_pct')}%`), "
                f"Columns `{mp.get('columns', {}).get('total_matched')}` ($P_u$ `{col_m.get('pu_max_kn', {}).get('median_abs_diff_pct')}%`, $M_u$ `{col_m.get('mu_biaxial', {}).get('median_abs_diff_pct')}%`)"
            ),
            "",
            "## Software V&V Certificate Summary",
            "",
            f"- **Run ID:** `{vv_cert.get('run_id')}` | **Release Gate:** `{vv_cert.get('release_gate')}`",
            f"- **Automated V&V Benchmarks:** `{vv_cert.get('passed_count')}/{vv_cert.get('total_count')}` passed (max exact-target error `{vv_cert.get('max_numeric_error_pct')}%`)",
            "",
        ]
    )
    manifest_path.write_text("\n".join(manifest_lines), encoding="utf-8")

    outputs = {
        "OBO_Calculation_Report.pdf": pdf_path,
        "OBO_Calculation_Report.docx": docx_path,
        "Structural_Plans.dxf": dxf_path,
        "Structural_Sheets.zip": zip_path,
        "Model.std": std_path,
        "STAAD_Comparison.json": staad_cmp_path,
        "VV_Certificate.json": vv_path,
        "MANIFEST.md": manifest_path,
    }
    for name, path in outputs.items():
        if not path.is_file() or path.stat().st_size <= 0:
            raise AssertionError(f"Expected non-empty Proof Pack file {name} at {path}")
    return outputs


if __name__ == "__main__":
    exported = export_proof_pack()
    print(f"Exported Anonymized Proof Pack ({len(exported)} files) to: {OUT_DIR}")
    for fname, fpath in exported.items():
        size_kb = fpath.stat().st_size / 1024.0
        print(f"  - {fname:30s} {size_kb:8.1f} KB  sha256={_sha256_file(fpath)[:16]}...")
