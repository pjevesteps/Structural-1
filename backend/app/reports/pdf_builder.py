from __future__ import annotations

import base64
from datetime import datetime, timezone
import io
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    HRFlowable,
    Image as RLImage,
    LongTable,
    PageBreak,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents

from ..models import ProjectState
from ..profile import EngineerProfile, decode_signature_image_bytes, resolve_signatory
from ..staad import build_staad_text
from ..verification.engine import APP_VERSION, get_git_commit_sha, get_verification_status


def _software_vv_stamp() -> str:
    try:
        st = get_verification_status()
        gate = st.get("release_gate", "UNVERIFIED_BUILD")
        latest = st.get("latest_run") or {}
        run_id = latest.get("run_id") or "NOT_RUN"
        sha = st.get("current_git_commit") or get_git_commit_sha()
        return f"StructFlow v{APP_VERSION} (Commit {sha}) | Release Gate: {gate} | Run ID: {run_id}"
    except Exception:
        return f"StructFlow v{APP_VERSION} | Release Gate: UNVERIFIED_BUILD"
from .bom_engine import compute_bom_summary
from .obo_visuals import (
    build_section_highlight_figures,
    render_3d_bending_moment_png,
    render_3d_line_model_png,
    render_3d_solid_rendered_png,
    render_detailing_plates_pngs,
    render_footing_schematic_png,
)
from .render_3d_views import render_3d_displaced_shape_png, render_3d_model_and_loads_png
from .report_charts import (
    render_2d_foundation_plan_png,
    render_2d_key_framing_plan_png,
    render_beam_section_thumbnail_png,
    render_column_pm_curve_png,
    render_seismic_drift_and_shear_charts_png,
)
from .calc_sheets import (
    ENGINEERING_DISCLAIMER,
    build_compliance_scorecard_rows,
    build_diaphragm_cm_rows,
    build_governing_demand_rows,
    build_member_calculation_sheets,
    build_obo_design_summary_rows,
    build_obo_disclaimer_text,
    framing_system_summary,
    nscp_code_reference_rows,
    rcdc_symbol_legend_rows,
    resolve_effective_soil_params,
)

NAVY = colors.HexColor("#1B365D")
SLATE = colors.HexColor("#334155")
MUTED = colors.HexColor("#64748B")
ZEBRA = colors.HexColor("#F1F5F9")
TOTAL_BG = colors.HexColor("#E2E8F0")
BORDER = colors.HexColor("#CBD5E1")
PASS_BG = colors.HexColor("#DCFCE7")
PASS_FG = colors.HexColor("#047857")
FAIL_BG = colors.HexColor("#FEE2E2")
FAIL_FG = colors.HexColor("#B91C1C")
INK = colors.HexColor("#0F172A")


def _safe_pdf_text(text: str, escape_xml: bool = True) -> str:
    """Keep text strictly Latin-1 safe (preserving Ñ/ñ) and optionally XML-escaped for ReportLab Paragraph."""
    cleaned = (
        str(text)
        .replace("\u20b1", "PHP ")
        .replace("\u2014", " - ")
        .replace("\u2013", "-")
        .replace("\u2022", "-")
        .replace("\u2192", "->")
        .replace("\u221a", "sqrt")
        .replace("\u0394", "Delta ")
        .replace("\u03c1", "rho")
        .replace("\u03b3", "gamma")
        .replace("\u00d8", "D")
        .replace("\u00f8", "d")
    )
    latin1 = cleaned.encode("latin-1", "replace").decode("latin-1")
    return _xml_escape(latin1) if escape_xml else latin1


DCR_LOW_BG = colors.HexColor("#ECFDF5")
DCR_MID_BG = colors.HexColor("#FEF3C7")
DCR_HIGH_BG = colors.HexColor("#FEE2E2")


class _OBODocTemplate(SimpleDocTemplate):
    """SimpleDocTemplate subclass that populates ReportLab TOC entries and clickable PDF bookmarks."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bk_seq = 0
        self._has_h1 = False

    def handle_documentBegin(self):
        super().handle_documentBegin()
        self._bk_seq = 0
        self._has_h1 = False

    def afterFlowable(self, flowable):
        if isinstance(flowable, Paragraph):
            sname = getattr(flowable.style, "name", "")
            if sname in ("h1", "h2"):
                level = 0 if sname == "h1" else 1
                text = flowable.getPlainText().strip()
                if not text or text.upper() == "TABLE OF CONTENTS":
                    return
                if level == 1 and not self._has_h1:
                    return
                if level == 0:
                    self._has_h1 = True
                self._bk_seq += 1
                key = f"bk_{self._bk_seq}"
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(text, key, level=level, closed=False)
                self.notify("TOCEntry", (level, text, self.page, key))


def _make_numbered_canvas_class(
    header_left: str,
    footer_left: str,
    initials: str = "",
    sig_img_bytes: bytes | None = None,
    logo_img_bytes: bytes | None = None,
):
    from reportlab.lib.utils import ImageReader

    sig_reader = None
    if sig_img_bytes:
        try:
            sig_reader = ImageReader(io.BytesIO(sig_img_bytes))
        except Exception:
            sig_reader = None

    logo_reader = None
    if logo_img_bytes:
        try:
            logo_reader = ImageReader(io.BytesIO(logo_img_bytes))
        except Exception:
            logo_reader = None

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            num_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_chrome(num_pages)
                super().showPage()
            super().save()

        def _draw_chrome(self, total_pages: int):
            page_num = self._pageNumber
            w, h = A4
            self.saveState()
            if page_num > 1:
                # Top running header (with optional firm logo)
                text_x = 16 * mm
                if logo_reader is not None:
                    try:
                        self.drawImage(
                            logo_reader,
                            16 * mm,
                            h - 13.5 * mm,
                            width=10 * mm,
                            height=6 * mm,
                            preserveAspectRatio=True,
                            mask="auto",
                        )
                        text_x = 28 * mm
                    except Exception:
                        pass
                self.setFont("Helvetica", 7.5)
                self.setFillColor(MUTED)
                self.drawString(text_x, h - 12 * mm, _safe_pdf_text(header_left, escape_xml=False))
                self.drawRightString(w - 16 * mm, h - 12 * mm, "Structural Analysis & Design Report")
                self.setStrokeColor(BORDER)
                self.setLineWidth(0.5)
                self.line(16 * mm, h - 14 * mm, w - 16 * mm, h - 14 * mm)
            # Bottom running footer
            self.setStrokeColor(BORDER)
            self.setLineWidth(0.5)
            self.line(16 * mm, 13 * mm, w - 16 * mm, 13 * mm)
            self.setFont("Helvetica", 7.5)
            self.setFillColor(MUTED)
            self.drawString(16 * mm, 9 * mm, _safe_pdf_text(footer_left, escape_xml=False))
            # Running signature / initials stamp (centered-right before page number)
            if sig_reader is not None:
                try:
                    self.drawImage(
                        sig_reader,
                        w - 56 * mm,
                        4.5 * mm,
                        width=16 * mm,
                        height=7.5 * mm,
                        preserveAspectRatio=True,
                        mask="auto",
                    )
                except Exception:
                    pass
            elif initials:
                self.setFont("Helvetica-BoldOblique", 7.5)
                self.setFillColor(NAVY)
                self.drawRightString(w - 40 * mm, 9 * mm, _safe_pdf_text(f"[{initials}]", escape_xml=False))
                self.setFont("Helvetica", 7.5)
                self.setFillColor(MUTED)
            self.drawRightString(w - 16 * mm, 9 * mm, f"Page {page_num} of {total_pages}")
            self.restoreState()

    return NumberedCanvas


def build_calculation_report_pdf(
    project: ProjectState,
    profile: EngineerProfile | None = None,
    include_bom: bool | None = None,
    figure_cache: dict[str, object] | None = None,
) -> bytes:
    """Build permit-ready Structural Calculation Report & BOM as A4 PDF bytes."""
    rep = project.reporting
    opts = rep.options
    fig_cache = figure_cache if figure_cache is not None else {}

    def _cached(key: str, fn):
        if key not in fig_cache:
            fig_cache[key] = fn()
        return fig_cache[key]
    should_include_bom = opts.include_bom_cost_estimate if include_bom is None else bool(include_bom)
    bom = None
    if should_include_bom:
        bom = rep.bom if rep.bom is not None else compute_bom_summary(project, rep.bom_params)
    sig = resolve_signatory(rep.signatory, profile)
    pi = project.project_info
    sm = project.structural_model
    ms = project.member_sizing
    lg = project.load_generation
    ad = project.analysis_design
    mat = ms.material
    dp = ad.params

    buf = io.BytesIO()
    doc = _OBODocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=20 * mm,
        bottomMargin=18 * mm,
        title=f"{pi.project_name} - Structural Calculation Report",
        author=_safe_pdf_text(sig["engineer_name"] or "Structural AI Office", escape_xml=False),
    )
    avail_w = A4[0] - 32 * mm

    base = getSampleStyleSheet()
    st_kicker = ParagraphStyle(
        "kicker", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=9, textColor=MUTED, spaceAfter=4
    )
    st_title = ParagraphStyle(
        "coverTitle", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=NAVY, spaceAfter=6
    )
    st_sub = ParagraphStyle(
        "coverSub", parent=base["Normal"], fontName="Helvetica", fontSize=10, textColor=SLATE, spaceAfter=14
    )
    st_h1 = ParagraphStyle(
        "h1", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=11.5, leading=14, textColor=NAVY, spaceBefore=12, spaceAfter=4, keepWithNext=True
    )
    st_h2 = ParagraphStyle(
        "h2", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=SLATE, spaceBefore=8, spaceAfter=3, keepWithNext=True
    )
    st_body = ParagraphStyle(
        "body", parent=base["Normal"], fontName="Helvetica", fontSize=8.5, leading=11.5, textColor=INK, spaceAfter=5
    )
    st_note = ParagraphStyle(
        "note", parent=base["Normal"], fontName="Helvetica-Oblique", fontSize=8, leading=10.5, textColor=MUTED, spaceAfter=5
    )
    st_cell = ParagraphStyle(
        "cell", parent=base["Normal"], fontName="Helvetica", fontSize=7.4, leading=9.2, textColor=INK
    )
    st_cell_r = ParagraphStyle("cellR", parent=st_cell, alignment=TA_RIGHT)
    st_cell_b = ParagraphStyle("cellB", parent=st_cell, fontName="Helvetica-Bold")
    st_cell_br = ParagraphStyle("cellBR", parent=st_cell_b, alignment=TA_RIGHT)
    st_hdr = ParagraphStyle(
        "hdr", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=9.2, textColor=colors.white
    )
    st_hdr_r = ParagraphStyle("hdrR", parent=st_hdr, alignment=TA_RIGHT)
    st_pass = ParagraphStyle(
        "pass", parent=st_cell_b, alignment=TA_CENTER, textColor=PASS_FG
    )
    st_fail = ParagraphStyle(
        "fail", parent=st_cell_b, alignment=TA_CENTER, textColor=FAIL_FG
    )
    st_code = ParagraphStyle(
        "code", parent=base["Code"], fontName="Courier", fontSize=6.8, leading=8.5, textColor=INK
    )

    story: list = []

    def add_section(title: str) -> None:
        story.append(Paragraph(_safe_pdf_text(title), st_h1))
        story.append(HRFlowable(width="100%", thickness=1.0, color=NAVY, spaceBefore=0, spaceAfter=6))

    def add_sub(title: str) -> None:
        story.append(Paragraph(_safe_pdf_text(title), st_h2))

    def add_table(
        headers: list[str],
        rows: list[list[str]],
        col_weights: list[float] | None = None,
        right_cols: set[int] | None = None,
        status_col: int | None = None,
        bold_last: bool = False,
    ) -> None:
        rc = right_cols or set()
        n_cols = len(headers)
        if col_weights and len(col_weights) == n_cols:
            tot_w = sum(col_weights)
            col_widths = [avail_w * (w / tot_w) for w in col_weights]
        else:
            col_widths = [avail_w / n_cols] * n_cols

        data = [
            [
                Paragraph(_safe_pdf_text(h), st_hdr_r if j in rc else st_hdr)
                for j, h in enumerate(headers)
            ]
        ]
        style_cmds: list = [
            ("BACKGROUND", (0, 0), (-1, 0), NAVY),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, NAVY),
            ("LINEBELOW", (0, 1), (-1, -1), 0.35, BORDER),
            ("LINEBELOW", (0, -1), (-1, -1), 0.9, NAVY),
        ]

        dcr_col_indices = {j for j, h in enumerate(headers) if "dcr" in str(h).lower()}
        last_idx = len(rows) - 1
        for i, row_vals in enumerate(rows):
            r_idx = i + 1
            is_tot = bold_last and i == last_idx
            if is_tot:
                style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), TOTAL_BG))
            elif i % 2 == 1:
                style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), ZEBRA))

            rendered_row = []
            for j, val in enumerate(row_vals):
                txt = _safe_pdf_text(val)
                if status_col is not None and j == status_col:
                    up = txt.strip().upper()
                    if up == "PASS":
                        style_cmds.append(("BACKGROUND", (j, r_idx), (j, r_idx), PASS_BG))
                        rendered_row.append(Paragraph("PASS", st_pass))
                        continue
                    if up == "FAIL":
                        style_cmds.append(("BACKGROUND", (j, r_idx), (j, r_idx), FAIL_BG))
                        rendered_row.append(Paragraph("FAIL", st_fail))
                        continue
                if j in dcr_col_indices and not is_tot:
                    try:
                        dcr_v = float(txt.strip().split("/")[0])
                        if dcr_v > 0.95:
                            style_cmds.append(("BACKGROUND", (j, r_idx), (j, r_idx), DCR_HIGH_BG))
                        elif dcr_v > 0.75:
                            style_cmds.append(("BACKGROUND", (j, r_idx), (j, r_idx), DCR_MID_BG))
                        elif dcr_v > 0.0:
                            style_cmds.append(("BACKGROUND", (j, r_idx), (j, r_idx), DCR_LOW_BG))
                    except ValueError:
                        pass
                if is_tot:
                    rendered_row.append(Paragraph(txt, st_cell_br if j in rc else st_cell_b))
                else:
                    rendered_row.append(Paragraph(txt, st_cell_r if j in rc else st_cell))
            data.append(rendered_row)

        tbl = LongTable(data, colWidths=col_widths, repeatRows=1)
        tbl.setStyle(TableStyle(style_cmds))
        story.append(tbl)
        story.append(Spacer(1, 5))

    # =========================================================================
    # COVER PAGE
    # =========================================================================
    date_str = datetime.now(timezone.utc).strftime("%B %d, %Y")
    sig_img_bytes = decode_signature_image_bytes(sig.get("signature_image_b64", ""))
    logo_img_bytes = decode_signature_image_bytes(sig.get("firm_logo_b64", ""))
    prc_id_bytes = decode_signature_image_bytes(sig.get("prc_id_image_b64", ""))
    ptr_img_bytes = decode_signature_image_bytes(sig.get("ptr_receipt_image_b64", ""))
    is_obo = opts.template_preset == "obo_executive"

    if is_obo:
        story.append(Spacer(1, 4 * mm))
        if logo_img_bytes:
            try:
                story.append(RLImage(io.BytesIO(logo_img_bytes), width=28 * mm, height=14 * mm))
                story.append(Spacer(1, 3))
            except Exception:
                pass
        story.append(Paragraph("STRUCTURAL ANALYSIS &amp; DESIGN REPORT", st_kicker))
        story.append(Paragraph(_safe_pdf_text(pi.project_name.upper()), st_title))
        story.append(
            Paragraph(
                _safe_pdf_text(
                    f"OWNER: {sig['project_owner'] or 'To be filled by engineer'}  |  "
                    f"LOCATION: {sig['project_address'] or pi.location or 'Philippines'}"
                ),
                st_sub,
            )
        )
        story.append(HRFlowable(width="100%", thickness=1.5, color=NAVY, spaceAfter=8))
        # Centered 3D Rendered Structural Model on Cover Page
        if sm.nodes:
            try:
                cover_3d = _cached("cover_3d", lambda: render_3d_solid_rendered_png(project, cover_mode=True))
                story.append(RLImage(io.BytesIO(cover_3d), width=avail_w * 0.94, height=avail_w * 0.56))
                story.append(Spacer(1, 6))
            except Exception:
                pass
        else:
            story.append(Spacer(1, 24 * mm))

        # Bottom Prepared By & Project Metadata Block
        add_sub("Prepared, Signed & Sealed By")
        if sig_img_bytes:
            try:
                story.append(RLImage(io.BytesIO(sig_img_bytes), width=36 * mm, height=14 * mm))
                story.append(Spacer(1, 2))
            except Exception:
                pass
        sign_rows = [
            ["Engineer Name", f"{sig['engineer_name'] or '______________________________'} ({sig['title']})"],
            ["PRC License No. / Validity", f"{sig['prc_license_no'] or 'TBD'} (Valid: {sig['prc_validity'] or 'TBD'})"],
            ["PTR No. / Date / Place", f"{sig['ptr_no'] or 'TBD'} / {sig['ptr_date'] or 'TBD'} / {sig['ptr_place'] or 'TBD'}"],
            ["Tax Identification No. (TIN)", sig["tin"] or "TBD"],
            ["Project Code / Revision / Date", f"{pi.project_id}  |  {opts.report_revision}  |  {date_str}"],
        ]
        if sig["firm_name"]:
            sign_rows.append(["Firm / Practice", sig["firm_name"]])
        if sig["office_address"]:
            sign_rows.append(["Office Address", sig["office_address"]])
        if sig["contact_info"]:
            sign_rows.append(["Contact Information", sig["contact_info"]])
        add_table(["Credential", "Engineer & Submittal Details"], sign_rows, col_weights=[32, 68])

        if rep.readiness_warnings:
            add_sub("OBO Permit Readiness Notices")
            for w_msg in rep.readiness_warnings:
                story.append(Paragraph(_safe_pdf_text(f"- {w_msg}"), st_note))

        story.append(PageBreak())

        # =====================================================================
        # TABLE OF CONTENTS (2-PASS AUTO PAGE NUMBERS & CLICKABLE BOOKMARKS)
        # =====================================================================
        if opts.include_toc:
            story.append(Paragraph("TABLE OF CONTENTS", st_h1))
            story.append(HRFlowable(width="100%", thickness=1.0, color=NAVY, spaceBefore=0, spaceAfter=8))
            toc = TableOfContents()
            toc.dotsMinLevel = 0
            toc.levelStyles = [
                ParagraphStyle(
                    "toc0",
                    parent=base["Normal"],
                    fontName="Helvetica-Bold",
                    fontSize=8.6,
                    leading=12,
                    leftIndent=0,
                    firstLineIndent=0,
                    spaceBefore=3,
                    textColor=NAVY,
                ),
                ParagraphStyle(
                    "toc1",
                    parent=base["Normal"],
                    fontName="Helvetica",
                    fontSize=7.8,
                    leading=10.5,
                    leftIndent=14,
                    firstLineIndent=0,
                    spaceBefore=1,
                    textColor=SLATE,
                ),
            ]
            story.append(toc)
            story.append(Spacer(1, 10))
            rev_rows = [
                [
                    r.get("rev", "Rev. 0"),
                    r.get("date", date_str),
                    r.get("description", opts.report_revision),
                    r.get("by", sig["initials"] or sig["engineer_name"] or "SEOR"),
                ]
                for r in (opts.revision_history or [{"rev": "Rev. 0", "date": date_str, "description": opts.report_revision, "by": sig["initials"] or "SEOR"}])
            ]
            add_sub("Document Revision & OBO Submittal History")
            add_table(["Rev.", "Date", "Description / OBO Comment Response", "Prepared By"], rev_rows, col_weights=[12, 18, 54, 16])
            story.append(PageBreak())

        # =====================================================================
        # OBO PAGE 2: EXECUTIVE BRIEF — A. LOADS AND MATERIALS
        # =====================================================================
        add_section("A. LOADS AND MATERIALS — EXECUTIVE DESIGN CRITERIA")
        story.append(
            Paragraph(
                _safe_pdf_text(
                    f"Issued on: {date_str}   |   SUBJECT: Structural Analysis & Design Report   |   "
                    f"PROJECT: {pi.project_name} ({pi.project_id})"
                ),
                st_cell_b,
            )
        )
        story.append(Spacer(1, 4))
        v_base = max(lg.seismic_summary.v_design_x_kn, lg.seismic_summary.v_design_z_kn) if lg.seismic_summary else 0.0
        z_fac = lg.seismic_summary.z_factor if lg.seismic_summary else (0.40 if lg.seismic.zone == 4 else 0.20)
        typ_fl = lg.floor_loads[0] if lg.floor_loads else None
        typ_dl = (typ_fl.sdl_finish_kpa + typ_fl.sdl_ceiling_mep_kpa + typ_fl.sdl_partitions_kpa) if typ_fl else 2.70
        typ_ll = typ_fl.live_load_kpa if typ_fl else 1.90
        roof_ll = lg.floor_loads[-1].live_load_kpa if lg.floor_loads else 1.00
        eff_qa, eff_df, _ = resolve_effective_soil_params(project)
        framing_lbl, _ = framing_system_summary(project)
        add_table(
            ["Design Category", "Specified Criteria (Auto-Populated from Project Model)"],
            [
                ["I.A Dead Loads (DL)", f"Reinforced Concrete = {pi.materials.concrete_density_kn_m3:.1f} kN/m³ | 150mm CHB plastered = 2.98 kPa | 100mm CHB plastered = 2.38 kPa | Superimposed Floor DL = {typ_dl:.2f} kPa"],
                ["I.B Live Loads (LL)", f"Typical Floor Live Load = {typ_ll:.2f} kPa | Roof / Deck Live Load = {roof_ll:.2f} kPa (NSCP 2015 Table 205-1)"],
                ["I.C Seismic Load (NSCP 208)", f"Design Base Shear V = {v_base:,.1f} kN | Zone {lg.seismic.zone} (Z={z_fac:.2f}) | Soil {lg.seismic.soil_profile} | {framing_lbl}"],
                ["II. Structural Materials", f"Concrete f'c = {mat.fc_mpa:.1f} MPa ({mat.fc_mpa * 145.038:.0f} psi @ 28 days) | Main Rebar fy = {mat.fy_main_mpa:.0f} MPa (PNS 49) | Ties fyt = {mat.fy_tie_mpa:.0f} MPa | CHB ASTM C-145"],
                ["III. Soil Bearing Capacity", f"Allowable Bearing qa = {eff_qa:.0f} kPa at Footing Depth Df = {eff_df:.2f} m below NGL"],
                ["IV. Governing Code", "National Structural Code of the Philippines (NSCP 2015, Vol. 1, 7th Ed.) & ACI 318-14 / NBCP (PD 1096)"],
                ["V. Engineering References", "NSCP 2015 Vol. 1; Nilson, Darwin & Dolan — Design of Concrete Structures; Besavilla — Reinforced Concrete & Steel Design"],
                ["VI. Software Verification", _software_vv_stamp()],
            ],
            col_weights=[28, 72],
        )

        # 1-PAGE NSCP 2015 COMPLIANCE SCORECARD
        if opts.include_compliance_scorecard:
            score_rows = build_compliance_scorecard_rows(project)
            if score_rows:
                add_sub("NSCP 2015 OBO Permit Compliance Scorecard")
                add_table(
                    ["Verification Category", "Computed Metric & Governing Result", "Code Criterion", "Status"],
                    score_rows,
                    col_weights=[24, 44, 22, 10],
                    status_col=3,
                )

        # DISCLAIMER & OWNER CONFORME
        if opts.include_owner_conforme:
            add_sub("ENGINEERING DISCLAIMER & LIMITATIONS OF LIABILITY")
            for para_line in build_obo_disclaimer_text(project).splitlines():
                if para_line.strip():
                    story.append(Paragraph(_safe_pdf_text(para_line.strip()), st_body))
            story.append(Spacer(1, 4))
            add_table(
                ["STRUCTURAL ENGINEER SIGN-OFF", "OWNER CONFORME"],
                [
                    [
                        f"{sig['engineer_name'] or '____________________________'}\n"
                        f"{sig['title']}\n"
                        f"PRC Reg. No.: {sig['prc_license_no'] or 'TBD'}  |  Valid: {sig['prc_validity'] or 'TBD'}\n"
                        f"PTR No.: {sig['ptr_no'] or 'TBD'}  |  Date/Place: {sig['ptr_date'] or 'TBD'} / {sig['ptr_place'] or 'TBD'}\n"
                        f"TIN: {sig['tin'] or 'TBD'}",
                        "I understand and accept the stated structural disclaimer, design load limits, and construction recommendations.\n\n"
                        f"Owner / Representative: {sig['project_owner'] or '____________________________'}\n"
                        "Signature: ____________________________   Date: _______________",
                    ]
                ],
                col_weights=[50, 50],
            )

        # STANDARD RC DETAILING REFERENCE PLATES ("INCORRECT vs. CORRECT")
        if opts.include_detailing_plates:
            story.append(PageBreak())
            add_section("B. STANDARD RC DETAILING BEST-PRACTICE PLATES (INCORRECT vs. CORRECT)")
            for plate_caption, plate_png in _cached("detailing_plates", render_detailing_plates_pngs):
                story.append(RLImage(io.BytesIO(plate_png), width=avail_w, height=avail_w * 0.71))
                story.append(Paragraph(_safe_pdf_text(plate_caption), st_note))
                story.append(Spacer(1, 6))

        # 1-PAGE EXECUTIVE DESIGN SUMMARY TABLE
        exec_summary_rows = build_obo_design_summary_rows(project)
        if exec_summary_rows:
            story.append(PageBreak())
            add_section("C. EXECUTIVE DESIGN SUMMARY (COLUMNS, BEAMS & FOUNDATIONS)")
            story.append(
                Paragraph(
                    _safe_pdf_text(
                        "Consolidated member schedule grouped by structural mark for rapid OBO plan-check "
                        "cross-referencing against the structural framing plans and foundation plan."
                    ),
                    st_body,
                )
            )
            add_table(
                ["STRUCTURAL MEMBER", "SECTIONS / DIMENSIONS", "REINFORCEMENTS & STIRRUP ZONES"],
                exec_summary_rows,
                col_weights=[24, 24, 52],
            )

        # VISUAL 3D MODEL, BENDING MOMENT DIAGRAMS & PER-SECTION HIGHLIGHTED GROUP VIEWS
        if opts.include_highlighted_3d_views and sm.nodes:
            story.append(PageBreak())
            add_section("D. 3D ANALYTICAL MODEL, BENDING DIAGRAMS & SECTION LOCATION MAPS")
            try:
                line_png = _cached("3d_line", lambda: render_3d_line_model_png(project))
                solid_png = _cached("3d_solid", lambda: render_3d_solid_rendered_png(project, cover_mode=False))
                story.append(RLImage(io.BytesIO(line_png), width=avail_w, height=avail_w * 0.56))
                story.append(Paragraph("Figure D.1 — 3D Line Model of the Building", st_note))
                story.append(Spacer(1, 4))
                story.append(RLImage(io.BytesIO(solid_png), width=avail_w, height=avail_w * 0.56))
                story.append(Paragraph("Figure D.2 — 3D Rendered Solid Model of the Building", st_note))
            except Exception:
                pass

            if ad.beam_designs or ad.column_designs:
                story.append(PageBreak())
                for bmd_idx, (combo_lbl, bmd_mode) in enumerate(
                    [
                        ("DL + LL (GRAVITY ENVELOPE)", "gravity"),
                        ("DL + LL + EQX (SEISMIC X)", "eqx"),
                        ("DL + LL + EQZ (SEISMIC Z)", "eqz"),
                    ],
                    start=3,
                ):
                    try:
                        bmd_png = _cached(f"bmd:{bmd_mode}:{combo_lbl}", lambda lbl=combo_lbl, md=bmd_mode: render_3d_bending_moment_png(project, lbl, mode=md))
                        story.append(RLImage(io.BytesIO(bmd_png), width=avail_w, height=avail_w * 0.54))
                        story.append(Paragraph(_safe_pdf_text(f"Figure D.{bmd_idx} — 3D Bending Moment Diagram: {combo_lbl}"), st_note))
                        story.append(Spacer(1, 4))
                    except Exception:
                        pass

                max_hi = 16 if opts.appendix_depth == "full_obo" else 8
                hi_figs = _cached(f"section_highlights:{max_hi}", lambda mh=max_hi: build_section_highlight_figures(project, max_groups=mh))
                if hi_figs:
                    story.append(PageBreak())
                    add_sub("Per-Section Highlighted 3D Member Location Maps (2-Up Compact Grid)")
                    half_w = (avail_w - 8) * 0.5
                    grid_rows = []
                    for i in range(0, len(hi_figs), 2):
                        row_cells = []
                        for j in (i, i + 1):
                            if j < len(hi_figs):
                                cap, hi_png = hi_figs[j]
                                cell_tbl = Table(
                                    [
                                        [RLImage(io.BytesIO(hi_png), width=half_w - 4, height=(half_w - 4) * 0.55)],
                                        [Paragraph(_safe_pdf_text(f"Map {j + 1} - {cap}"), st_note)],
                                    ],
                                    colWidths=[half_w],
                                )
                                cell_tbl.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
                                row_cells.append(cell_tbl)
                            else:
                                row_cells.append("")
                        grid_rows.append(row_cells)
                    hi_grid = Table(grid_rows, colWidths=[half_w + 4, half_w + 4])
                    hi_grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
                    story.append(hi_grid)

            # 2D Key Framing Plans & 2D Foundation Key Plan
            if opts.include_engineering_charts and sm.nodes:
                story.append(PageBreak())
                add_sub("2D Key Framing Plans & Foundation Key Plan")
                beam_floors = sorted({m.floor_level for m in sm.members if m.member_type != "column" and m.floor_level})
                max_plans = len(beam_floors) if opts.appendix_depth == "full_obo" else min(2, len(beam_floors))
                for fl_lvl in beam_floors[:max_plans]:
                    try:
                        fp_png = _cached(f"2d_framing:{fl_lvl}", lambda fl=fl_lvl: render_2d_key_framing_plan_png(project, fl))
                        story.append(RLImage(io.BytesIO(fp_png), width=avail_w, height=avail_w * 0.54))
                        story.append(Paragraph(_safe_pdf_text(f"2D Key Framing Plan - {fl_lvl}"), st_note))
                        story.append(Spacer(1, 4))
                    except Exception:
                        pass
                if ad.footing_designs or ad.combined_footing_designs or ad.retaining_wall_designs or ad.mat_foundation_design:
                    try:
                        ftg_plan_png = _cached("2d_foundation", lambda: render_2d_foundation_plan_png(project))
                        story.append(RLImage(io.BytesIO(ftg_plan_png), width=avail_w, height=avail_w * 0.54))
                        story.append(Paragraph("2D Foundation Key Plan (Isolated, Combined & Retaining Wall Strip Footings)", st_note))
                    except Exception:
                        pass

        story.append(PageBreak())
    else:
        story.append(Spacer(1, 18 * mm))
        story.append(Paragraph("STRUCTURAL DESIGN CALCULATIONS &amp; BILL OF MATERIALS", st_kicker))
        story.append(Paragraph(_safe_pdf_text(pi.project_name), st_title))
        story.append(
            Paragraph(
                _safe_pdf_text(f"Project Code: {pi.project_id}  |  {opts.report_revision}"),
                st_sub,
            )
        )
        story.append(HRFlowable(width="100%", thickness=1.5, color=NAVY, spaceAfter=12))

        add_table(
            ["Project Attribute", "Specification"],
            [
                ["Project Name", pi.project_name],
                ["Project Code", pi.project_id],
                ["Project Owner / Client", sig["project_owner"] or "To be filled by engineer"],
                ["Project Location / Address", sig["project_address"] or pi.location or "Philippines"],
                ["Applicable Design Codes", "NSCP 2015 Vol. 1 (7th Ed.), ACI 318, NBCP (PD 1096), PNS 49:2020"],
                ["Document Revision", opts.report_revision],
                ["Date Issued", date_str],
            ],
            col_weights=[32, 68],
        )

        add_sub("Prepared, Signed & Sealed By")
        sign_rows = [
            ["Engineer Name", sig["engineer_name"] or "______________________________"],
            ["Title / Designation", sig["title"]],
            ["PRC License No. / Validity", f"{sig['prc_license_no'] or 'TBD'} (Valid: {sig['prc_validity'] or 'TBD'})"],
            ["PTR No. / Date / Place", f"{sig['ptr_no'] or 'TBD'} / {sig['ptr_date'] or 'TBD'} / {sig['ptr_place'] or 'TBD'}"],
            ["Tax Identification No. (TIN)", sig["tin"] or "TBD"],
        ]
        if sig["firm_name"]:
            sign_rows.append(["Firm / Practice", sig["firm_name"]])
        if sig["office_address"]:
            sign_rows.append(["Office Address", sig["office_address"]])
        if sig["contact_info"]:
            sign_rows.append(["Contact Information", sig["contact_info"]])
        add_table(
            ["Credential", "Engineer Details"],
            sign_rows,
            col_weights=[32, 68],
        )

        if rep.readiness_warnings:
            add_sub("OBO Permit Readiness Notices")
            for w_msg in rep.readiness_warnings:
                story.append(Paragraph(_safe_pdf_text(f"- {w_msg}"), st_note))

        story.append(PageBreak())

    # =========================================================================
    # SECTION 1: DESIGN CRITERIA & MATERIALS
    # =========================================================================
    add_section("Section 1 - Design Criteria & Material Specifications")
    story.append(
        Paragraph(
            "Structural analysis and reinforced concrete member design conform to the National Structural "
            "Code of the Philippines (NSCP 2015, Volume 1, 7th Edition), ACI 318 strength design provisions, "
            "and the National Building Code of the Philippines (PD 1096, Section 302-5).",
            st_body,
        )
    )
    soil = project.soil_investigation
    dw_str = f"{soil.water_table_depth_m:.2f} m below grade" if soil.water_table_depth_m is not None else "Not encountered"
    framing_lbl, ductility_clause = framing_system_summary(project)
    add_table(
        ["Design Parameter", "Specified Value"],
        [
            ["Framing System & Ductility (R)", f"{framing_lbl} ({ductility_clause})"],
            ["Concrete Compressive Strength (f'c)", f"{mat.fc_mpa:.1f} MPa"],
            ["Concrete Elastic Modulus (Ec = 4700*sqrt(f'c))", f"{mat.ec_kn_m2:,.1f} kN/m² ({mat.ec_kn_m2 / 1000.0:,.1f} MPa)"],
            ["Reinforced Concrete Density", f"{mat.density_kn_m3:.2f} kN/m³"],
            ["Main Rebar Yield Strength (PNS 49 Grade 60, fy)", f"{mat.fy_main_mpa:.1f} MPa (D16mm and larger)"],
            ["Ties / Stirrups Yield Strength (PNS 49 Grade 40, fyt)", f"{mat.fy_tie_mpa:.1f} MPa (D10-D12mm)"],
            ["Clear Covers (Beam / Column / Footing)", f"{dp.clear_cover_beam_mm:.0f} mm / {dp.clear_cover_column_mm:.0f} mm / {dp.clear_cover_footing_mm:.0f} mm"],
            ["Foundation System", "Mat / Raft Foundation (Winkler Springs)" if project.foundation_system == "mat_raft" else "Isolated & Combined Spread Footings"],
            ["Soil Bearing & Unit Weight (qa / gamma_s)", f"qa = {resolve_effective_soil_params(project)[0]:.1f} kPa | gamma_s = {resolve_effective_soil_params(project)[2]:.1f} kN/m³ | phi = {soil.friction_angle_deg:.1f} deg"],
            ["Embedment / Water Table / Subgrade ks", f"Df = {resolve_effective_soil_params(project)[1]:.2f} m | Dw = {dw_str} | ks = {soil.subgrade_modulus_ks_kn_m3:,.0f} kN/m³"],
            ["Geotechnical Report Reference (NBCP 302-5)", soil.report_ref or sig["geotech_report_ref"]],
        ],
        col_weights=[40, 60],
    )

    add_sub("1.2 Governing NSCP 2015 & NBCP Code References")
    add_table(
        ["Code Clause", "Scope of Application"],
        nscp_code_reference_rows(),
        col_weights=[28, 72],
    )

    # =========================================================================
    # SECTION 2: GEOMETRY & SECTION CATALOG
    # =========================================================================
    add_section("Section 2 - Structural Geometry & Member Section Catalog")
    n_cols = sum(1 for m in sm.members if m.member_type == "column" and not m.is_pedestal)
    n_peds = sum(1 for m in sm.members if m.member_type == "column" and m.is_pedestal)
    n_beams = sum(1 for m in sm.members if m.member_type != "column")
    n_slabs = sum(1 for s in sm.slab_panels if s.slab_action != "void")
    n_supports = sum(1 for n in sm.nodes if n.is_support)

    add_table(
        ["Analytical Model Metric", "Summary"],
        [
            ["Analytical Nodes / Supports", f"{len(sm.nodes)} nodes ({n_supports} {sm.options.default_support_type} supports)"],
            ["Columns / Pedestals", f"{n_cols} columns, {n_peds} pedestals"],
            ["Beams & Tie Beams", f"{n_beams} frame beam members"],
            ["RC Slab Panels", f"{n_slabs} active panels ({sum(s.net_area_sqm for s in sm.slab_panels if s.slab_action != 'void'):.2f} m² net)"],
        ],
        col_weights=[36, 64],
    )

    add_sub("2.1 Story Elevations")
    sorted_lvls = sorted(project.levels, key=lambda lv: lv.elevation_m)
    lvl_rows = [
        [
            lv.id,
            f"{lv.elevation_m:.2f}",
            f"{(lv.elevation_m - sorted_lvls[idx - 1].elevation_m):.2f}" if idx > 0 else "Base",
        ]
        for idx, lv in enumerate(sorted_lvls)
    ]
    add_table(["Floor Level", "Elevation (m)", "Story Height (m)"], lvl_rows, col_weights=[50, 25, 25], right_cols={1, 2})

    add_sub("2.2 Preliminary Section Catalog & Cracked Modifiers")
    sec_rows = [
        [
            s.section_id,
            s.label,
            s.category.replace("_", " ").title(),
            f"{s.width_mm:.0f} x {s.depth_mm:.0f}",
            f"{s.cracked_ix:.2f} / {s.cracked_iy:.2f} / {s.cracked_iz:.2f}",
        ]
        for s in ms.sections
    ]
    add_table(
        ["Tag", "Label", "Category", "b x h (mm)", "Cracked Ix / Iy / Iz"],
        sec_rows,
        col_weights=[10, 32, 22, 16, 20],
        right_cols={3, 4},
    )

    # =========================================================================
    # SECTION 3: NSCP 2015 LOADS
    # =========================================================================
    story.append(PageBreak())
    add_section("Section 3 - NSCP 2015 Gravity, Seismic (Sec. 208) & Wind (Sec. 207) Loads")

    if lg.floor_loads:
        add_sub("3.1 Floor Gravity Loads (kPa / kN/m)")
        fl_rows = [
            [
                fl.floor_level,
                fl.occupancy_preset.replace("_", " ").title(),
                f"{fl.sdl_finish_kpa:.2f}",
                f"{fl.sdl_ceiling_mep_kpa:.2f}",
                f"{fl.sdl_partitions_kpa:.2f}",
                f"{fl.sdl_finish_kpa + fl.sdl_ceiling_mep_kpa + fl.sdl_partitions_kpa:.2f}",
                f"{fl.live_load_kpa:.2f}",
                f"{fl.exterior_wall_line_kn_m:.2f}" if fl.apply_exterior_wall_perimeter else "0.00",
            ]
            for fl in lg.floor_loads
        ]
        add_table(
            ["Floor", "Occupancy", "Finish", "MEP", "Part.", "Total SDL", "LL", "Ext. Wall"],
            fl_rows,
            col_weights=[20, 18, 9, 9, 9, 12, 10, 13],
            right_cols={2, 3, 4, 5, 6, 7},
        )

    ss = lg.seismic_summary
    if ss is not None:
        add_sub("3.2 Seismic Base Shear & Story Distribution (NSCP Sec. 208.5)")
        sp = lg.seismic
        add_table(
            ["Seismic Parameter", "Computed Value"],
            [
                ["Zone / Soil Profile", f"Zone {sp.zone} (Z = {ss.z_factor:.2f}) / Soil {sp.soil_profile}"],
                ["Near-Source Factors (Na, Nv)", f"Source {sp.seismic_source_type} @ {sp.fault_distance_km:.1f} km -> Na = {ss.na:.2f}, Nv = {ss.nv:.2f}"],
                ["Seismic Coefficients (Ca, Cv)", f"Ca = {ss.ca:.3f}, Cv = {ss.cv:.3f}"],
                ["R / I / rho", f"Rx = {sp.r_factor_x:.1f}, Rz = {sp.r_factor_z:.1f}, I = {sp.importance_factor_i:.2f}, rho = {sp.redundancy_rho:.2f}"],
                ["Height hn / Period T", f"hn = {ss.building_height_m:.2f} m, T = {ss.period_t_sec:.3f} s ({'Method B Rayleigh' if sp.use_method_b_period else 'Method A Approx.'})"],
                ["P-Delta Second-Order Analysis", f"ENABLED ({sp.pdelta_iterations} iterations, NSCP Sec. 208.10.3)" if sp.use_pdelta else "Standard First-Order Elastic"],
                ["Total Seismic Weight (W)", f"{ss.total_seismic_weight_kn:,.2f} kN"],
                ["Design Base Shear (Vx / Vz)", f"Vx = {ss.v_design_x_kn:,.2f} kN ({ss.base_shear_ratio_x * 100:.2f}% W) | Vz = {ss.v_design_z_kn:,.2f} kN ({ss.base_shear_ratio_z * 100:.2f}% W)"],
            ],
            col_weights=[36, 64],
        )
        if ss.stories:
            st_rows = [
                [
                    st.floor_level,
                    f"{st.elevation_m:.2f}",
                    f"{st.weight_kn:,.1f}",
                    f"{st.fx_kn:,.2f}",
                    f"{st.fz_kn:,.2f}",
                    f"{st.cumulative_shear_x_kn:,.2f}",
                    f"{st.cumulative_shear_z_kn:,.2f}",
                ]
                for st in ss.stories
            ]
            add_table(
                ["Story", "Elev (m)", "Wi (kN)", "Fx (kN)", "Fz (kN)", "Cum Vx (kN)", "Cum Vz (kN)"],
                st_rows,
                col_weights=[22, 11, 14, 13, 13, 13.5, 13.5],
                right_cols={1, 2, 3, 4, 5, 6},
            )

    ws = lg.wind_summary
    if ws is not None:
        add_sub("3.3 Wind Load Distribution (NSCP Sec. 207)")
        wp = lg.wind
        story.append(
            Paragraph(
                _safe_pdf_text(
                    f"V = {wp.basic_wind_speed_kph:.0f} kph | Exposure {wp.exposure_category} | "
                    f"Kzt = {wp.topographic_kzt:.2f} | Kd = {wp.directionality_kd:.2f} | G = {wp.gust_factor_g:.2f} | "
                    f"Wind Base Shear: Wx = {ws.base_shear_x_kn:.2f} kN, Wz = {ws.base_shear_z_kn:.2f} kN."
                ),
                st_body,
            )
        )
        if ws.stories:
            w_rows = [
                [st.floor_level, f"{st.elevation_m:.2f}", f"{st.kz:.3f}", f"{st.qz_kpa:.3f}", f"{st.fx_kn:.2f}", f"{st.fz_kn:.2f}"]
                for st in ws.stories
            ]
            add_table(
                ["Story", "Elev (m)", "Kz", "qz (kPa)", "Wind Fx (kN)", "Wind Fz (kN)"],
                w_rows,
                col_weights=[26, 14, 12, 14, 17, 17],
                right_cols={1, 2, 3, 4, 5},
            )

    if opts.include_load_combinations and lg.combinations:
        add_sub("3.4 LRFD & ASD Load Combinations (NSCP Sec. 203)")
        c_rows = [
            [str(c.combo_id), c.design_basis, c.name, ", ".join(f"{k}:{v:+.2f}" for k, v in c.factors.items())]
            for c in lg.combinations
        ]
        add_table(["ID", "Basis", "Combination Name", "Factors"], c_rows, col_weights=[8, 10, 38, 44])

    # =========================================================================
    # SECTION 4: ANALYSIS, DRIFT, GOVERNING DEMANDS & REACTIONS
    # =========================================================================
    story.append(PageBreak())
    add_section("Section 4 - Structural Response, Governing Demands, Drift & Support Reactions")
    src_label = (
        f"STAAD.Pro .anl Output ({ad.source_filename})"
        if ad.source == "staad_anl"
        else "Built-in 3D Direct Stiffness Method (DSM) Elastic Solver"
    )
    story.append(Paragraph(_safe_pdf_text(f"Analysis Source: {src_label}"), st_body))

    if opts.include_engineering_charts and (ad.story_drifts or (lg.seismic_summary and lg.seismic_summary.stories)):
        try:
            chart_png = _cached("seismic_charts", lambda: render_seismic_drift_and_shear_charts_png(project))
            story.append(RLImage(io.BytesIO(chart_png), width=avail_w, height=avail_w * 0.40))
            story.append(Paragraph("Figure 4.1 - Seismic Story Shear Distribution & Inelastic Story Drift vs. NSCP 2015 Limit", st_note))
            story.append(Spacer(1, 4))
        except Exception:
            pass

    if opts.appendix_depth == "full_obo":
        cm_rows = build_diaphragm_cm_rows(project)
        if cm_rows:
            add_sub("4.0 Floor Diaphragm Mass, Center of Mass (CM) & Center of Rigidity (CR)")
            add_table(
                ["Floor", "Elev (m)", "Weight W (kN)", "CM (X, Z) m", "CR (X, Z) m", "ex / ez (m)", "5% Acc. (m)"],
                cm_rows,
                col_weights=[12, 11, 16, 17, 17, 14, 13],
                right_cols={1, 2},
            )

    if ad.story_drifts:
        add_sub("4.1 Story Drift & Soft-Story Verification (NSCP Sec. 208.6.4)")
        dr_rows = [
            [
                d.floor_level,
                f"{d.story_height_m:.2f}",
                f"{d.delta_s_x_mm:.2f} / {d.delta_s_z_mm:.2f}",
                f"{d.delta_m_x_mm:.2f} / {d.delta_m_z_mm:.2f}",
                f"{d.allowable_drift_mm:.1f}",
                f"{max(d.drift_ratio_x, d.drift_ratio_z):.3f}",
                "YES" if d.soft_story_flag else "No",
                d.status,
            ]
            for d in ad.story_drifts
        ]
        add_table(
            ["Story", "h (m)", "dS X/Z (mm)", "dM X/Z (mm)", "Allow (mm)", "Ratio", "Soft", "Status"],
            dr_rows,
            col_weights=[18, 9, 16, 16, 12, 10, 8, 11],
            right_cols={1, 2, 3, 4, 5},
            status_col=7,
        )

    rsa = ad.response_spectrum_summary
    if rsa is not None and (rsa.modes_x or rsa.modes_z):
        add_sub("4.1b Dynamic Modal & Response Spectrum Analysis (NSCP 2015 Sec. 208.5.3 CQC)")
        story.append(
            Paragraph(
                _safe_pdf_text(
                    f"Method: {rsa.combination_method} (5% damping, T0={rsa.t0_sec:.3f}s, Ts={rsa.ts_sec:.3f}s) | "
                    f"Status: {'ACTIVE' if rsa.active else 'Modal Verification'} | "
                    f"X-Dir: V_RSA={rsa.v_rsa_unscaled_x_kn:,.1f} kN x SF {rsa.scale_factor_x:.2f} = {rsa.v_rsa_scaled_x_kn:,.1f} kN (V_static={rsa.v_static_x_kn:,.1f} kN) | "
                    f"Z-Dir: V_RSA={rsa.v_rsa_unscaled_z_kn:,.1f} kN x SF {rsa.scale_factor_z:.2f} = {rsa.v_rsa_scaled_z_kn:,.1f} kN."
                ),
                st_body,
            )
        )
        rsa_rows = [
            [
                f"{m.direction} - Mode {m.mode_no}",
                f"{m.period_sec:.4f}",
                f"{m.frequency_hz:.3f}",
                f"{m.sa_g:.4f}",
                f"{m.mass_participation_pct:.1f}%",
                f"{m.cumulative_mass_pct:.1f}%",
                f"{m.modal_base_shear_kn:,.1f}",
            ]
            for m in (rsa.modes_x[:6] + rsa.modes_z[:6])
        ]
        add_table(
            ["Direction / Mode", "T (s)", "f (Hz)", "Sa (g)", "Mass %", "Cumul. %", "Modal V (kN)"],
            rsa_rows,
            col_weights=[20, 12, 12, 13, 13, 14, 16],
            right_cols={1, 2, 3, 4, 5, 6},
        )

    gov_demands = build_governing_demand_rows(project)
    if gov_demands:
        add_sub("4.2 Governing Member & Support Demand Envelopes")
        add_table(
            ["Response Quantity", "Governing Element", "Peak Demand", "Governing Combo", "Summary"],
            gov_demands,
            col_weights=[24, 21, 15, 22, 18],
            right_cols={2},
        )

    if ad.support_reactions:
        add_sub("4.3 Support Reaction Envelopes (ASD & LRFD)")
        rx_list = ad.support_reactions[:40]
        rx_rows = [
            [
                f"N{r.node_id}",
                r.grid_ref or "-",
                r.floor_level,
                f"{r.max_asd_fy_kn:.1f}",
                f"{r.min_asd_fy_kn:.1f}",
                f"{r.max_lrfd_pu_kn:.1f}",
                f"{max(r.max_lrfd_mux_knm, r.max_lrfd_muz_knm):.1f}",
                f"{r.max_lrfd_v_kn:.1f}",
            ]
            for r in rx_list
        ]
        add_table(
            ["Node", "Grid", "Level", "ASD Max (kN)", "ASD Min (kN)", "LRFD Pu", "LRFD Mu", "LRFD V"],
            rx_rows,
            col_weights=[9, 10, 18, 13, 13, 13, 12, 12],
            right_cols={3, 4, 5, 6, 7},
        )
        if len(ad.support_reactions) > 40:
            story.append(
                Paragraph(
                    _safe_pdf_text(
                        f"Showing first 40 of {len(ad.support_reactions)} foundation supports; full envelopes are stored in the project file."
                    ),
                    st_note,
                )
            )

    add_sub("4.3 3D Structural Model, Applied Loads & Displaced Shape")
    for fig_key, fig_title, fig_caption, fig_fn in (
        (
            "3d_model_loads",
            "Figure 4.1 - 3D Structural Model & Applied Loads (Isometric View)",
            "Isometric analytical wireframe showing columns, beams, slab panels, foundations, retaining walls, and representative NSCP 2015 gravity/lateral load vectors.",
            render_3d_model_and_loads_png,
        ),
        (
            "3d_displaced",
            "Figure 4.2 - 3D Displaced Shape & Story Drift Envelope (Isometric View)",
            "Scaled lateral displaced shape overlaid on dashed undeformed reference geometry using NSCP 2015 Sec. 208.6.4 story drift envelopes.",
            render_3d_displaced_shape_png,
        ),
    ):
        try:
            png_bytes = _cached(fig_key, lambda fn=fig_fn: fn(project))
            if png_bytes:
                story.append(Paragraph(f"<b>{_safe_pdf_text(fig_title)}</b>", st_body))
                img = RLImage(io.BytesIO(png_bytes))
                max_w = avail_w * 0.94
                max_h = 102 * mm
                iw, ih = float(img.imageWidth or 1.0), float(img.imageHeight or 1.0)
                scale_img = min(max_w / max(iw, 1.0), max_h / max(ih, 1.0))
                img.drawWidth = iw * scale_img
                img.drawHeight = ih * scale_img
                story.append(img)
                story.append(Paragraph(_safe_pdf_text(fig_caption), st_note))
                story.append(Spacer(1, 5))
        except Exception:
            pass

    if ad.pinned_design_views:
        add_sub("4.4 Visual Design Verification & Utilization Maps")
        for snap in ad.pinned_design_views:
            title_txt = snap.get("title") or "Pinned Design View"
            caption_txt = snap.get("caption") or ""
            data_url = snap.get("image_data_url") or ""
            story.append(Paragraph(f"<b>{_safe_pdf_text(title_txt)}</b>", st_body))
            if "," in data_url:
                try:
                    raw_img = base64.b64decode(data_url.split(",", 1)[1])
                    if raw_img:
                        img = RLImage(io.BytesIO(raw_img))
                        max_w = avail_w * 0.92
                        max_h = 95 * mm
                        iw, ih = float(img.imageWidth or 1.0), float(img.imageHeight or 1.0)
                        scale = min(max_w / max(iw, 1.0), max_h / max(ih, 1.0))
                        img.drawWidth = iw * scale
                        img.drawHeight = ih * scale
                        story.append(img)
                except Exception:
                    pass
            if caption_txt:
                story.append(Paragraph(_safe_pdf_text(caption_txt), st_note))
            story.append(Spacer(1, 4))

    # =========================================================================
    # SECTION 5: RC MEMBER DESIGN SCHEDULES
    # =========================================================================
    story.append(PageBreak())
    add_section("Section 5 - Reinforced Concrete Member Design Schedules")
    beam_pass = sum(1 for b in ad.beam_designs if b.status == "PASS")
    col_pass = sum(1 for c in ad.column_designs if c.status == "PASS")
    ftg_pass = sum(1 for f in ad.footing_designs if f.status == "PASS")
    add_table(
        ["Element Group", "Pass / Total", "Max Governing DCR", "Status"],
        [
            ["Beams & Tie Beams", f"{beam_pass} / {len(ad.beam_designs)}", f"{max((b.governing_dcr for b in ad.beam_designs), default=0.0):.3f}", "PASS" if beam_pass == len(ad.beam_designs) else "FAIL"],
            ["Columns & Pedestals", f"{col_pass} / {len(ad.column_designs)}", f"{max((c.governing_dcr for c in ad.column_designs), default=0.0):.3f}", "PASS" if col_pass == len(ad.column_designs) else "FAIL"],
            ["Isolated Footings", f"{ftg_pass} / {len(ad.footing_designs)}", f"{max((f.governing_dcr for f in ad.footing_designs), default=0.0):.3f}", "PASS" if ftg_pass == len(ad.footing_designs) else "FAIL"],
        ],
        col_weights=[38, 22, 24, 16],
        right_cols={1, 2},
        status_col=3,
    )

    if opts.include_full_member_schedules:
        if ad.beam_designs:
            add_sub("5.1 Beam Reinforcement Schedule")
            b_rows = [
                [
                    f"M{b.member_id}",
                    b.section_id,
                    b.floor_level,
                    f"{b.width_mm:.0f}x{b.depth_mm:.0f}",
                    f"{b.mu_neg_start_knm:.1f}/{b.mu_pos_mid_knm:.1f}",
                    b.bars_top_start if b.bars_top_start == b.bars_top_end else f"{b.bars_top_start} / {b.bars_top_end}",
                    b.bars_bot_mid,
                    b.stirrups_support,
                    f"{b.governing_dcr:.2f}",
                    b.status,
                ]
                for b in ad.beam_designs
            ]
            add_table(
                ["ID", "Sec", "Floor", "bxh", "Mu-/+", "Top", "Bot", "Stirrups", "DCR", "Status"],
                b_rows,
                col_weights=[6, 6, 10, 9, 10, 14, 14, 15, 7, 9],
                right_cols={4, 8},
                status_col=9,
            )

        if ad.column_designs:
            add_sub("5.2 Column & Pedestal Reinforcement Schedule")
            c_rows = [
                [
                    f"M{c.member_id}",
                    c.section_id,
                    c.floor_level,
                    f"{c.width_mm:.0f}x{c.depth_mm:.0f}",
                    f"{c.pu_max_kn:.1f}",
                    f"{max(c.mux_max_knm, c.muy_max_knm):.1f}",
                    c.main_bars,
                    f"{c.rho_provided * 100:.2f}%",
                    c.ties_confined,
                    f"{c.governing_dcr:.2f}",
                    c.status,
                ]
                for c in ad.column_designs
            ]
            add_table(
                ["ID", "Sec", "Floor", "bxh", "Pu", "Mu", "Main Bars", "rho", "Ties", "DCR", "Status"],
                c_rows,
                col_weights=[6, 5, 10, 8, 8, 8, 16, 7, 16, 7, 9],
                right_cols={4, 5, 7, 9},
                status_col=10,
            )

        if ad.footing_designs:
            add_sub("5.3 Isolated Footing Schedule")
            f_rows = [
                [
                    f.footing_tag,
                    f"N{f.node_id} ({f.grid_ref or '-'})",
                    f"{f.b_m:.2f}x{f.l_m:.2f}x{f.thickness_mm:.0f}",
                    f"{f.p_service_kn:.1f}",
                    f"{f.q_actual_kpa:.1f}/{f.q_allow_kpa:.0f}",
                    f"{f.punching_shear_dcr:.2f}",
                    f.bottom_bars_x,
                    f"{f.governing_dcr:.2f}",
                    f.status,
                ]
                for f in ad.footing_designs
            ]
            add_table(
                ["Tag", "Node", "BxLxt", "Pserv", "q/qa", "Punch", "Bottom Bars", "DCR", "Status"],
                f_rows,
                col_weights=[6, 13, 15, 10, 12, 8, 20, 7, 9],
                right_cols={3, 4, 5, 7},
                status_col=8,
            )

        if ad.combined_footing_designs:
            add_sub("5.3b Combined Footing Schedule")
            cf_rows = [
                [
                    c.combined_id,
                    ", ".join(c.merged_footing_marks or [f"N{n}" for n in c.merged_node_ids]),
                    f"{c.length_l_m:.2f}x{c.width_b_m:.2f}x{c.thickness_mm:.0f}",
                    f"{c.total_ps_kn:.1f}",
                    f"{c.q_max_kpa:.1f}/{c.q_net_allow_kpa:.0f}",
                    c.top_long_bars,
                    c.bot_long_bars,
                    f"{max(c.bearing_dcr, c.one_way_shear_dcr, c.punching_shear_dcr):.2f}",
                    c.status,
                ]
                for c in ad.combined_footing_designs
            ]
            add_table(
                ["ID", "Merged Cols", "LxBxt", "Ps", "q/qnet", "Top Long", "Bot Long", "DCR", "Status"],
                cf_rows,
                col_weights=[8, 13, 14, 9, 12, 14, 14, 7, 9],
                right_cols={3, 4, 7},
                status_col=8,
            )

        if ad.mat_foundation_design is not None:
            m = ad.mat_foundation_design
            add_sub("5.3c Mat / Raft Foundation Schedule (NSCP 2015 Rigid Mat)")
            add_table(
                ["Mat ID", "Dimensions (BxLxt)", "ex / ez (m)", "qmax / qmin (kPa)", "Punch DCR", "Top Bars X / Z", "Bot Bars X / Z", "Status"],
                [
                    [
                        m.mat_id,
                        f"{m.width_bx_m:.2f}x{m.length_lz_m:.2f}m x {m.thickness_mm:.0f}mm",
                        f"{m.eccentricity_ex_m:+.2f} / {m.eccentricity_ez_m:+.2f}",
                        f"{m.q_max_kpa:.1f} / {m.q_min_kpa:.1f}",
                        f"{m.max_punching_dcr:.2f}",
                        f"{m.top_bars_x} / {m.top_bars_z}",
                        f"{m.bot_bars_x} / {m.bot_bars_z}",
                        m.status,
                    ]
                ],
                col_weights=[9, 17, 11, 13, 9, 16, 16, 9],
                right_cols={2, 3, 4},
                status_col=7,
            )

        if ad.smrf_joint_checks:
            add_sub("5.4 NSCP Sec. 418 SMRF Joint & SCWB Summary")
            scwb_pass = sum(1 for j in ad.smrf_joint_checks if j.scwb_status == "PASS")
            js_pass = sum(1 for j in ad.smrf_joint_checks if j.joint_shear_status == "PASS")
            story.append(
                Paragraph(
                    _safe_pdf_text(
                        f"Evaluated {len(ad.smrf_joint_checks)} beam-column joint(s): "
                        f"{scwb_pass}/{len(ad.smrf_joint_checks)} PASS SCWB (>= 1.20, NSCP Sec. 418.7.3) | "
                        f"{js_pass}/{len(ad.smrf_joint_checks)} PASS Joint Shear (NSCP Sec. 418.8.4)."
                    ),
                    st_note,
                )
            )
            j_rows = [
                [
                    f"N{j.joint_node_id}",
                    j.floor_level,
                    j.grid_ref or "-",
                    f"{j.sum_mnc_knm:.1f}",
                    f"{j.sum_mnb_knm:.1f}",
                    f"{j.scwb_ratio:.2f}",
                    f"{j.joint_shear_dcr:.2f}",
                    "PASS" if (j.scwb_status == "PASS" and j.joint_shear_status == "PASS") else "FAIL",
                ]
                for j in ad.smrf_joint_checks
            ]
            add_table(
                ["Node", "Level", "Grid", "Sum Mnc", "Sum Mnb", "SCWB", "Shear DCR", "Status"],
                j_rows,
                col_weights=[9, 14, 13, 13, 13, 12, 14, 12],
                right_cols={3, 4, 5, 6},
                status_col=7,
            )

        if (
            ad.retaining_wall_designs
            or ad.slab_designs
            or ad.stair_designs
            or ad.strap_footing_designs
            or ad.roof_truss_designs
        ):
            add_sub("5.5 Secondary Elements & Retaining Walls")
            if ad.retaining_wall_designs:
                rw_rows = [
                    [
                        r.wall_id,
                        f"{r.retained_height_m:.2f}x{r.total_length_m:.1f}m",
                        f"{r.ka:.2f}/{r.k_ae_seismic:.2f}",
                        f"{r.fs_overturning:.2f}/{r.fs_sliding:.2f}",
                        f"{r.max_toe_bearing_kpa:.0f}",
                        r.stem_vertical_bars,
                        r.base_heel_toe_bars,
                        r.status,
                    ]
                    for r in ad.retaining_wall_designs
                ]
                add_table(
                    ["Wall", "H x L", "Ka/Kae", "FS OT/Sl", "q_toe", "Stem Vert", "Base Bars", "Status"],
                    rw_rows,
                    col_weights=[9, 13, 11, 12, 9, 18, 18, 10],
                    right_cols={2, 3, 4},
                    status_col=7,
                )
            if ad.slab_designs:
                sl_rows = [
                    [
                        s.panel_id,
                        s.floor_level,
                        f"{s.lx_m:.2f}x{s.ly_m:.2f}",
                        f"{s.thickness_mm:.0f}",
                        s.short_span_cont_neg,
                        s.short_span_pos,
                        s.long_span_pos,
                        s.status,
                    ]
                    for s in ad.slab_designs
                ]
                add_table(
                    ["Panel", "Floor", "Lx x Ly", "t", "Short (-)", "Short (+)", "Long (+)", "Status"],
                    sl_rows,
                    col_weights=[11, 10, 12, 7, 17, 17, 16, 10],
                    right_cols={3},
                    status_col=7,
                )
            if ad.stair_designs:
                st_rows = [
                    [
                        s.stair_id,
                        f"{s.flight_span_m:.2f}m",
                        f"{s.riser_mm:.0f}/{s.tread_mm:.0f}",
                        f"{s.waist_thickness_mm:.0f}mm",
                        f"{s.mu_knm_per_m:.1f}",
                        s.main_bars,
                        s.dist_bars,
                        s.deflection_status,
                    ]
                    for s in ad.stair_designs
                ]
                add_table(
                    ["Stair", "Span", "R/T", "Waist", "Mu", "Main Bars", "Dist Bars", "Defl"],
                    st_rows,
                    col_weights=[9, 10, 11, 10, 10, 20, 20, 10],
                    right_cols={4},
                    status_col=7,
                )
            if ad.roof_truss_designs:
                tr_rows = [
                    [
                        t.truss_id,
                        f"{t.truss_type} {t.span_m:.1f}m",
                        t.top_chord_section,
                        t.bottom_chord_section,
                        t.web_section,
                        f"{t.max_chord_dcr:.2f}/{t.max_web_dcr:.2f}",
                        f"{t.estimated_steel_kg:.0f}kg",
                        t.status,
                    ]
                    for t in ad.roof_truss_designs
                ]
                add_table(
                    ["Truss", "Type/Span", "Top", "Bot", "Web", "DCR C/W", "Steel", "Status"],
                    tr_rows,
                    col_weights=[9, 14, 14, 14, 14, 13, 12, 10],
                    right_cols={5, 6},
                    status_col=7,
                )
            if ad.strap_footing_designs:
                sf_rows = [
                    [
                        s.strap_id,
                        f"N{s.exterior_node_id}->N{s.interior_node_id}",
                        f"{s.ext_pad_b_m:.2f}x{s.ext_pad_l_m:.2f}",
                        f"{s.int_pad_b_m:.2f}x{s.int_pad_l_m:.2f}",
                        f"{s.strap_b_mm:.0f}x{s.strap_h_mm:.0f}",
                        s.strap_top_bars,
                        s.strap_stirrups,
                        s.status,
                    ]
                    for s in ad.strap_footing_designs
                ]
                add_table(
                    ["Strap", "Nodes", "Ext Pad", "Int Pad", "Beam", "Top Bars", "Stirrups", "Status"],
                    sf_rows,
                    col_weights=[9, 13, 13, 13, 13, 13, 16, 10],
                    status_col=7,
                )

    # =========================================================================
    # SECTION 5.6: PER-MEMBER DESIGN CALCULATION SHEETS (RCDC / NSCP 2015)
    # =========================================================================
    max_calc_groups = 40 if opts.appendix_depth == "full_obo" else 12
    calc_sheets = build_member_calculation_sheets(project, max_groups_per_type=max_calc_groups)
    has_any_calc = bool(
        calc_sheets["beam_sheets"]
        or calc_sheets["col_sheets"]
        or calc_sheets["slab_sheets"]
        or calc_sheets["ftg_sheets"]
    )
    if has_any_calc:
        story.append(PageBreak())
        add_section("Section 5B - Per-Member Design Calculation Sheets (NSCP 2015)")
        story.append(
            Paragraph(
                _safe_pdf_text(
                    "Identical member section tags are grouped below, presenting the governing (maximum DCR) "
                    "member verification per section group with Stability Index Q, slenderness, biaxial P-M-M, "
                    "multi-layer beam bar splits, torsion/skin checks, 4-corner footing bearing, stability FS, "
                    "development length Ld, and governing NSCP 2015 clauses."
                ),
                st_body,
            )
        )
        for chap_title, kind_key, sheets_list in [
            ("5B.1 Column Design Calculation Sheets", "column", calc_sheets["col_sheets"]),
            ("5B.2 Beam Design Calculation Sheets", "beam", calc_sheets["beam_sheets"]),
            ("5B.3 Slab Design Calculation Sheets", "slab", calc_sheets["slab_sheets"]),
            ("5B.4 Footing Design Calculation Sheets", "footing", calc_sheets["ftg_sheets"]),
        ]:
            if not sheets_list:
                continue
            add_sub(chap_title)
            add_table(
                ["Symbol / Check", "NSCP 2015 Clause", "Definition & Acceptance Criterion"],
                rcdc_symbol_legend_rows(kind_key),
                col_weights=[24, 22, 54],
            )
            for sheet_group in sheets_list:
                add_sub(sheet_group["title"])
                if opts.include_engineering_charts:
                    if kind_key == "column" and sheet_group.get("col_obj") is not None:
                        try:
                            pm_png = _cached(
                                f"pm_curve:{sheet_group['title']}",
                                lambda sg=sheet_group: render_column_pm_curve_png(sg["col_obj"], mat.fc_mpa, mat.fy_main_mpa, dp.clear_cover_column_mm),
                            )
                            story.append(RLImage(io.BytesIO(pm_png), width=avail_w * 0.88, height=avail_w * 0.44))
                            story.append(Spacer(1, 3))
                        except Exception:
                            pass
                    elif kind_key == "beam" and sheet_group.get("beam_obj") is not None:
                        try:
                            bs_png = _cached(
                                f"beam_thumb:{sheet_group['title']}",
                                lambda sg=sheet_group: render_beam_section_thumbnail_png(sg["beam_obj"], dp.clear_cover_beam_mm, dp.stirrup_tie_dia_mm),
                            )
                            story.append(RLImage(io.BytesIO(bs_png), width=avail_w * 0.88, height=avail_w * 0.30))
                            story.append(Spacer(1, 3))
                        except Exception:
                            pass
                    elif kind_key == "footing" and sheet_group.get("footing_obj") is not None:
                        try:
                            ftg_png = _cached(
                                f"ftg_schem:{sheet_group['title']}",
                                lambda sg=sheet_group: render_footing_schematic_png(sg["footing_obj"]),
                            )
                            story.append(RLImage(io.BytesIO(ftg_png), width=avail_w * 0.92, height=avail_w * 0.34))
                            story.append(Spacer(1, 3))
                        except Exception:
                            pass
                add_table(
                    ["Design Check", "Demand, Capacity & Reinforcement Verification", "Code Ref."],
                    sheet_group["rows"],
                    col_weights=[24, 58, 18],
                )
        story.append(Paragraph(_safe_pdf_text(ENGINEERING_DISCLAIMER), st_note))

    # =========================================================================
    # SECTION 6: BOM & COST ESTIMATE
    # =========================================================================
    if should_include_bom and bom is not None:
        story.append(PageBreak())
        add_section("Section 6 - Structural Bill of Materials & Cost Estimate (NBCP Sec. 302-5f)")
        story.append(
            Paragraph(
                _safe_pdf_text(
                    "Rebar mass follows PNS 49:2020 (d²/162 kg/m). Commercial bar pieces rounded up to "
                    f"{rep.bom_params.commercial_bar_length_m:g} m standard stock lengths."
                ),
                st_note,
            )
        )

        add_sub("6.1 Concrete & Formwork Takeoff")
        conc_rows = [
            [
                r.element_group,
                str(r.member_count),
                f"{r.net_volume_m3:.3f}",
                f"{r.gross_volume_m3:.3f}",
                f"{r.formwork_area_m2:.2f}",
            ]
            for r in bom.concrete_rows
        ]
        conc_rows.append(
            [
                "TOTAL CONCRETE & FORMWORK",
                str(sum(r.member_count for r in bom.concrete_rows)),
                f"{bom.total_concrete_net_m3:.3f}",
                f"{bom.total_concrete_gross_m3:.3f}",
                f"{bom.total_formwork_m2:.2f}",
            ]
        )
        add_table(
            ["Element Group", "Members", "Net Vol (m³)", f"Gross (+{rep.bom_params.concrete_waste_pct:.0f}%)", "Formwork (m²)"],
            conc_rows,
            col_weights=[34, 14, 17, 18, 17],
            right_cols={1, 2, 3, 4},
            bold_last=True,
        )

        add_sub("6.2 PNS 49:2020 Reinforcing Steel Schedule")
        rb_rows = [
            [
                f"D{r.diameter_mm} mm",
                r.grade_label,
                f"{r.unit_mass_kg_m:.4f}",
                f"{r.net_length_m:,.2f}",
                f"{r.gross_length_m:,.2f}",
                f"{r.total_weight_kg:,.2f}",
                f"{r.commercial_pieces:,} pcs",
            ]
            for r in bom.rebar_rows
        ]
        rb_rows.append(
            [
                "TOTAL REBAR",
                f"Steel Ratio: {bom.rebar_ratio_kg_per_m3:.1f} kg/m³",
                "",
                f"{sum(r.net_length_m for r in bom.rebar_rows):,.2f}",
                f"{sum(r.gross_length_m for r in bom.rebar_rows):,.2f}",
                f"{bom.total_rebar_kg:,.2f}",
                f"{sum(r.commercial_pieces for r in bom.rebar_rows):,} pcs",
            ]
        )
        add_table(
            ["Bar Size", "Grade", "kg/m", "Net (m)", "Gross (m)", "Weight (kg)", f"Pcs ({rep.bom_params.commercial_bar_length_m:g}m)"],
            rb_rows,
            col_weights=[11, 23, 10, 14, 14, 14, 14],
            right_cols={2, 3, 4, 5, 6},
            bold_last=True,
        )

        add_sub("6.3 Structural Cost Estimate Summary (PHP)")
        cost_rows = [
            [
                c.item_no,
                c.description,
                f"{c.quantity:,.2f}",
                c.unit,
                f"PHP {c.unit_cost_php:,.2f}",
                f"PHP {c.material_cost_php:,.2f}",
                f"PHP {c.labor_cost_php:,.2f}",
                f"PHP {c.total_cost_php:,.2f}",
            ]
            for c in bom.cost_lines
        ]
        cost_rows.append(
            [
                "TOTAL",
                f"Grand Total Structural Cost (Labor = {rep.bom_params.labor_pct_of_materials:.1f}% of Materials)",
                "",
                "",
                "",
                f"PHP {bom.total_material_cost_php:,.2f}",
                f"PHP {bom.total_labor_cost_php:,.2f}",
                f"PHP {bom.grand_total_cost_php:,.2f}",
            ]
        )
        add_table(
            ["Item", "Description", "Qty", "Unit", "Unit Rate", "Material", "Labor", "Total"],
            cost_rows,
            col_weights=[6, 30, 9, 6, 12, 12, 12, 13],
            right_cols={2, 4, 5, 6, 7},
            bold_last=True,
        )

    if opts.include_staad_snippet:
        add_section("Appendix A - STAAD.Pro Input Excerpt")
        std_lines = build_staad_text(project).splitlines()
        snippet = "\n".join(std_lines[:60])
        story.append(Preformatted(_safe_pdf_text(snippet, escape_xml=False), st_code))

    # =========================================================================
    # SECTION 7: PROFESSIONAL CERTIFICATION & DRY SEAL BLOCK
    # =========================================================================
    story.append(PageBreak())
    add_section("Section 7 - Professional Certification & Dry Seal Block (NBCP PD 1096)")
    story.append(
        Paragraph(
            "I hereby certify that the structural analysis, design calculations, reinforcement schedules, "
            "and structural bill of materials contained herein have been prepared in accordance with the "
            "National Structural Code of the Philippines (NSCP 2015, Volume 1, 7th Edition) and the "
            "National Building Code of the Philippines (PD 1096), under my direct professional supervision "
            "and engineering verification.",
            st_body,
        )
    )
    cert_rows = [
        ["Signature over Printed Name", f"____________________________________   {sig['engineer_name'] or '[Engineer Name]'} ({sig['title']})"],
        ["PRC License No. / Validity", f"{sig['prc_license_no'] or 'TBD'}  (Valid: {sig['prc_validity'] or 'TBD'})"],
        ["PTR No. / Date / Place", f"{sig['ptr_no'] or 'TBD'} / {sig['ptr_date'] or 'TBD'} / {sig['ptr_place'] or 'TBD'}"],
        ["Tax Identification No. (TIN)", sig["tin"] or "TBD"],
    ]
    if sig["firm_name"]:
        cert_rows.append(["Firm / Practice", sig["firm_name"]])
    if sig["office_address"]:
        cert_rows.append(["Office Address", sig["office_address"]])
    if sig["contact_info"]:
        cert_rows.append(["Contact Information", sig["contact_info"]])
    cert_rows.append(["Professional Dry Seal", "[ AFFIX DRY SEAL HERE ]"])
    add_table(
        ["Certification Field", "Engineer Attestation & Credentials"],
        cert_rows,
        col_weights=[32, 68],
    )

    # OPTIONAL APPENDIX: PRC ID & CURRENT-YEAR PTR RECEIPT ATTACHMENTS (OBO REQUIREMENT)
    if opts.include_prc_ptr_attachments and (prc_id_bytes or ptr_img_bytes):
        story.append(PageBreak())
        add_section("Appendix B - Valid PRC License ID & Current-Year PTR Receipt")
        story.append(
            Paragraph(
                _safe_pdf_text(
                    "Attached copies of the Structural Engineer of Record's valid Professional Regulation "
                    "Commission (PRC) Identification Card and current-year Professional Tax Receipt (PTR) "
                    "for Office of the Building Official (OBO) permit verification."
                ),
                st_body,
            )
        )
        if prc_id_bytes:
            add_sub("PRC Professional Identification Card")
            try:
                story.append(RLImage(io.BytesIO(prc_id_bytes), width=avail_w * 0.72, height=avail_w * 0.45))
                story.append(Spacer(1, 8))
            except Exception:
                pass
        if ptr_img_bytes:
            add_sub("Current-Year Professional Tax Receipt (PTR)")
            try:
                story.append(RLImage(io.BytesIO(ptr_img_bytes), width=avail_w * 0.72, height=avail_w * 0.45))
            except Exception:
                pass

    canvas_cls = _make_numbered_canvas_class(
        header_left=f"{pi.project_name} ({pi.project_id}) | NSCP 2015 / NBCP Sec. 302-5",
        footer_left=opts.report_revision,
        initials=sig.get("initials", ""),
        sig_img_bytes=sig_img_bytes,
        logo_img_bytes=logo_img_bytes,
    )
    if opts.include_toc and is_obo:
        doc.multiBuild(story, canvasmaker=canvas_cls)
    else:
        doc.build(story, canvasmaker=canvas_cls)
    return buf.getvalue()
