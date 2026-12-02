// Pure helper: derive live status + one-line metric for Modules 01-08 from a project payload.
// Accepts either the full ProjectState (GET /api/projects/{id}) or the lightweight summary
// returned by GET /api/projects (uses `phases_done`). Never mutates its inputs.

export const MODULE_IDS = ["01", "02", "03", "04", "05", "06", "07", "08"];

export const STATUS_LABELS = {
  approved: "APPROVED",
  review: "NEEDS REVIEW",
  stale: "STALE",
  ready: "READY",
  locked: "LOCKED",
};

const ACTIONABLE = new Set(["review", "stale", "ready"]);
const STALE_TOLERANCE_MS = 500;

// Downstream module -> upstream modules whose regeneration invalidates it.
const UPSTREAM = {
  "04": ["03"],
  "05": ["03", "04"],
  "06": ["03", "04", "05"],
  "07": ["03", "04", "05", "06"],
  "08": ["03", "04", "05", "06"],
};

function toMs(value) {
  if (!value) return null;
  const t = Date.parse(value);
  return Number.isNaN(t) ? null : t;
}

function errorCount(issues) {
  return (Array.isArray(issues) ? issues : []).filter((i) => i && i.severity === "error").length;
}

function num(value, digits = 0) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "0";
  return n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function finalize(rows) {
  const firstActionable = rows.findIndex((r) => ACTIONABLE.has(r.status));
  return rows.map((r, idx) => ({ ...r, isNext: idx === firstActionable }));
}

function deriveFromSummary(project) {
  const ph = project.phases_done || {};
  const rows = MODULE_IDS.map((id, idx) => {
    const done = Boolean(ph[id]);
    const prevDone = idx === 0 || Boolean(ph[MODULE_IDS[idx - 1]]);
    let status = "locked";
    if (done) status = "approved";
    else if (prevDone || id === "02") status = "ready";
    return { id, status, metric: "" };
  });
  return finalize(rows);
}

/**
 * @param {object|null} project  Full ProjectState or summary item (or null).
 * @param {{imports?: Array}} [extras]  Optional Module 02 import summaries
 *        (GET /api/projects/{id}/pdf-imports) used for the calibrated-scale metric.
 * @returns {Array<{id:string,status:string,metric:string,isNext:boolean}>}
 */
export function deriveModuleStatuses(project, extras = {}) {
  if (!project) {
    return finalize(
      MODULE_IDS.map((id) => ({
        id,
        status: id === "01" ? "ready" : "locked",
        metric: id === "01" ? "No active project" : "",
      }))
    );
  }
  if (!project.project_info) return deriveFromSummary(project);

  const sm = project.structural_model || {};
  const ms = project.member_sizing || {};
  const lg = project.load_generation || {};
  const ad = project.analysis_design || {};
  const cd = project.cad_drawings || {};
  const rp = project.reporting || {};
  const columns = project.columns || [];
  const levels = project.levels || [];
  const openings = project.openings || [];

  const has = {
    "01": true,
    "02": columns.length > 0 || levels.length > 1,
    "03": (sm.nodes || []).length > 0,
    "04": (ms.member_assignments || []).length > 0,
    "05": Boolean(lg.generated_at),
    "06": Boolean(ad.generated_at),
    "07": Boolean(cd.generated_at),
    "08": Boolean(rp.generated_at),
  };
  const ts = {
    "03": toMs(sm.generated_at),
    "04": toMs(ms.generated_at),
    "05": toMs(lg.generated_at),
    "06": toMs(ad.generated_at),
    "07": toMs(cd.generated_at),
    "08": toMs(rp.generated_at),
  };

  function isStale(id) {
    if (!has[id] || ts[id] == null) return false;
    return (UPSTREAM[id] || []).some((u) => ts[u] != null && ts[u] > ts[id] + STALE_TOLERANCE_MS);
  }

  const smErrors = errorCount(sm.validation_issues);
  const msErrors = errorCount(ms.validation_issues);
  const lgErrors = errorCount(lg.validation_issues);
  const adErrors = errorCount(ad.validation_issues);

  const failBeams = (ad.beam_designs || []).filter((b) => b.status === "FAIL").length;
  const failCols = (ad.column_designs || []).filter((c) => c.status === "FAIL").length;
  const failFtgs = (ad.footing_designs || []).filter((f) => f.status === "FAIL").length;
  const failDrifts = (ad.story_drifts || []).filter((d) => d.status === "FAIL").length;
  const adFailures = failBeams + failCols + failFtgs + failDrifts;

  const statusById = {
    "01": "approved",
    "02": has["02"] ? "approved" : "ready",
    "03": has["03"]
      ? sm.engineer_approved && smErrors === 0
        ? "approved"
        : "review"
      : has["02"]
      ? "ready"
      : "locked",
    "04": has["04"]
      ? ms.engineer_approved && msErrors === 0
        ? "approved"
        : "review"
      : has["03"]
      ? "ready"
      : "locked",
    "05": has["05"]
      ? lg.engineer_approved && lgErrors === 0
        ? "approved"
        : "review"
      : has["04"]
      ? "ready"
      : "locked",
    "06": has["06"]
      ? ad.engineer_approved && adErrors === 0 && adFailures === 0
        ? "approved"
        : "review"
      : has["05"]
      ? "ready"
      : "locked",
    "07": has["07"]
      ? (cd.warnings || []).length
        ? "review"
        : "approved"
      : has["06"]
      ? "ready"
      : "locked",
    "08": has["08"]
      ? (rp.readiness_warnings || []).length
        ? "review"
        : "approved"
      : has["06"]
      ? "ready"
      : "locked",
  };
  for (const id of MODULE_IDS) {
    if (isStale(id)) statusById[id] = "stale";
  }

  // ---- Metrics (one concise line per module) ----
  const seismic = lg.seismic || {};
  const zone = seismic.zone ?? 4;
  const soil = seismic.soil_profile ?? "SD";
  const qa = project.soil_investigation?.allowable_bearing_kpa ?? ad.params?.soil_bearing_qa_kpa ?? 150;
  const metric = {};
  metric["01"] = `Zone ${zone} · Soil ${soil} · qa ${num(qa)} kPa`;

  const imports = Array.isArray(extras.imports) ? extras.imports : [];
  const calibrated = imports.reduce((a, d) => a + Number(d.calibrated_pages || 0), 0);
  const confirmed = imports.reduce((a, d) => a + Number(d.confirmed_pages || 0), 0);
  const scaleText = imports.length
    ? confirmed > 0
      ? "Scale confirmed"
      : calibrated > 0
      ? "Scale draft"
      : "Scale uncalibrated"
    : "No import";
  metric["02"] = `${scaleText} · ${columns.length} col · ${openings.length} openings`;

  const nodes = (sm.nodes || []).length;
  const members = (sm.members || []).length;
  metric["03"] = nodes ? `${nodes} nodes · ${members} members · ${smErrors} errors` : "No 3D model yet";

  const sections = ms.sections || [];
  if (has["04"]) {
    const tags = sections.slice(0, 3).map((s) => s.section_id).join("/");
    // Frame concrete volume (m³) = Σ member length × assigned section area (slabs excluded).
    const secById = Object.fromEntries(sections.map((s) => [s.section_id, s]));
    const asgnByMember = Object.fromEntries(
      (ms.member_assignments || []).map((a) => [a.member_id, a])
    );
    let volumeM3 = 0;
    for (const m of sm.members || []) {
      const sec = secById[asgnByMember[m.member_id]?.section_id];
      if (sec) volumeM3 += Number(m.length_m || 0) * ((sec.width_mm * sec.depth_mm) / 1e6);
    }
    metric["04"] = `${sections.length} sections${tags ? ` (${tags})` : ""} · ${num(volumeM3, 1)} m³`;
  } else {
    metric["04"] = "No sections assigned";
  }

  const combos = (lg.combinations || []).length;
  const ss = lg.seismic_summary;
  const baseShear = ss ? Math.max(Number(ss.v_design_x_kn || 0), Number(ss.v_design_z_kn || 0)) : 0;
  metric["05"] = has["05"]
    ? `${combos} combos${baseShear ? ` · V ${num(baseShear)} kN` : ""}`
    : "Loads not generated";

  if (has["06"]) {
    const dcrs = [
      ...(ad.beam_designs || []),
      ...(ad.column_designs || []),
      ...(ad.footing_designs || []),
    ].map((m) => Number(m.governing_dcr || 0));
    const maxDcr = dcrs.length ? Math.max(...dcrs) : 0;
    metric["06"] = `Max DCR ${maxDcr.toFixed(2)} · Drift ${failDrifts ? `${failDrifts} FAIL` : "OK"}`;
  } else {
    metric["06"] = "Not analyzed";
  }

  const sheetCount = (cd.sheets || []).length;
  metric["07"] = has["07"] ? `${sheetCount} sheet${sheetCount === 1 ? "" : "s"}` : "No drawings";

  const grand = rp.bom?.grand_total_cost_php;
  metric["08"] = has["08"]
    ? `BOM ₱${num(grand || 0)}${(rp.readiness_warnings || []).length ? " · warnings" : ""}`
    : "No report / BOM";

  return finalize(
    MODULE_IDS.map((id) => ({ id, status: statusById[id], metric: metric[id] || "" }))
  );
}
