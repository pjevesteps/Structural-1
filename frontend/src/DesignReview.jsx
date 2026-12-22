import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiJson, apiUrl, formatApiError } from "./api.js";
import PostDesignViewer from "./PostDesignViewer";
import { createPinchTracker } from "./utils/touchGestures.js";
import {
  formatSavedTimestamp,
  loadProjectSnapshot,
  saveProjectSnapshot,
} from "./utils/offlineCache.js";
import {
  handleInteractiveKeyDown,
  handleTabListKeyDown,
  useDialogA11y,
} from "./utils/useDialogA11y.js";

function project3D(pt, center, yaw, pitch, scale, width, height) {
  const dx = pt.x - center.x;
  const dy = pt.y - center.y;
  const dz = pt.z - center.z;
  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);

  const x1 = dx * cy - dz * sy;
  const z1 = dx * sy + dz * cy;
  const y2 = dy * cp - z1 * sp;
  const z2 = dy * sp + z1 * cp;

  const camDist = 65;
  const persp = camDist / Math.max(camDist - z2, 12);
  return {
    sx: width * 0.5 + x1 * scale * persp,
    sy: height * 0.54 - y2 * scale * persp,
    depth: z2,
  };
}

function pointToSegmentDist(px, py, x1, y1, x2, y2) {
  const vx = x2 - x1;
  const vy = y2 - y1;
  const lenSq = vx * vx + vy * vy;
  if (lenSq < 1e-6) return Math.hypot(px - x1, py - y1);
  const t = Math.max(0, Math.min(1, ((px - x1) * vx + (py - y1) * vy) / lenSq));
  return Math.hypot(px - (x1 + t * vx), py - (y1 + t * vy));
}

function dcrColor(dcr, status) {
  if (status === "FAIL" || dcr > 0.95) return "#ef4444";
  if (dcr >= 0.7) return "#f59e0b";
  return "#10b981";
}

function renderSummaryCardPng({ title, subtitle = "", status = "PASS", rows = [] }) {
  const W = 780;
  const rowCount = Math.max(1, rows.length);
  const cols = rows.length > 4 ? 2 : 1;
  const gridRows = Math.ceil(rowCount / cols);
  const H = Math.max(250, 128 + gridRows * 46 + 40);
  const canvas = document.createElement("canvas");
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");

  ctx.fillStyle = "#f8fafc";
  ctx.fillRect(0, 0, W, H);
  ctx.strokeStyle = "#cbd5e1";
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, W - 2, H - 2);

  ctx.fillStyle = "#0f172a";
  ctx.fillRect(0, 0, W, 68);

  const clampText = (txt, maxW, font) => {
    ctx.font = font;
    let s = String(txt ?? "");
    if (ctx.measureText(s).width <= maxW) return s;
    while (s.length > 3 && ctx.measureText(`${s}…`).width > maxW) {
      s = s.slice(0, -1);
    }
    return `${s}…`;
  };

  ctx.fillStyle = "#ffffff";
  const titleFont = "bold 17px system-ui, -apple-system, Segoe UI, sans-serif";
  ctx.fillText(clampText(title, W - 150, titleFont), 20, 30);

  if (subtitle) {
    ctx.fillStyle = "#cbd5e1";
    const subFont = "12px system-ui, -apple-system, Segoe UI, sans-serif";
    ctx.fillText(clampText(subtitle, W - 150, subFont), 20, 52);
  }

  const stUp = String(status || "INFO").toUpperCase();
  const badgeBg = stUp === "FAIL" ? "#dc2626" : stUp === "PASS" ? "#059669" : "#2563eb";
  ctx.fillStyle = badgeBg;
  ctx.fillRect(W - 108, 18, 88, 30);
  ctx.fillStyle = "#ffffff";
  ctx.font = "bold 13px system-ui, -apple-system, Segoe UI, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText(stUp.slice(0, 8), W - 64, 38);
  ctx.textAlign = "left";

  const padX = 20;
  const gapX = 14;
  const cellW = (W - padX * 2 - gapX * (cols - 1)) / cols;
  const startY = 84;
  rows.forEach(([label, value], idx) => {
    const colIdx = idx % cols;
    const rowIdx = Math.floor(idx / cols);
    const x = padX + colIdx * (cellW + gapX);
    const y = startY + rowIdx * 46;
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(x, y, cellW, 38);
    ctx.strokeStyle = "#e2e8f0";
    ctx.lineWidth = 1;
    ctx.strokeRect(x, y, cellW, 38);

    ctx.fillStyle = "#64748b";
    ctx.font = "bold 10px system-ui, -apple-system, Segoe UI, sans-serif";
    ctx.fillText(clampText(label, cellW - 16, ctx.font), x + 10, y + 14);

    ctx.fillStyle = "#0f172a";
    ctx.font = "bold 12.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.fillText(clampText(value, cellW - 16, ctx.font), x + 10, y + 31);
  });

  ctx.fillStyle = "#64748b";
  ctx.font = "11px system-ui, -apple-system, Segoe UI, sans-serif";
  ctx.fillText(
    `Pinned for NBCP PD 1096 / OBO Structural Calculation Report · ${new Date().toISOString().slice(0, 19).replace("T", " ")} UTC`,
    20,
    H - 14
  );

  return canvas.toDataURL("image/png");
}

export default function DesignReview({ project, userRole = "engineer", onClose, onUpdated }) {
  const isReadOnly = userRole === "viewer";
  const pid = encodeURIComponent(project.project_id);
  const canvasRef = useRef(null);
  const fileInputRef = useRef(null);
  const benchmarkInputRef = useRef(null);
  const overrideModalRef = useRef(null);
  const calcTraceModalRef = useRef(null);
  const orbitRef = useRef({ dragging: false, moved: false, lastX: 0, lastY: 0 });
  const pinch3dRef = useRef(createPinchTracker());
  const projectedRef = useRef([]);

  const [fullProject, setFullProject] = useState(null);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [busyStage, setBusyStage] = useState("");
  const [canCancelBusy, setCanCancelBusy] = useState(false);
  const activeRequestRef = useRef(null);
  const [overrideModalOpen, setOverrideModalOpen] = useState(false);
  const [overrideReason, setOverrideReason] = useState("");
  const [overrideError, setOverrideError] = useState("");
  useDialogA11y(overrideModalOpen, () => setOverrideModalOpen(false), overrideModalRef);
  const [calcTraceOpen, setCalcTraceOpen] = useState(false);
  const [calcTraceLoading, setCalcTraceLoading] = useState(false);
  const [calcTraceError, setCalcTraceError] = useState("");
  const [calcTraceData, setCalcTraceData] = useState(null);
  useDialogA11y(calcTraceOpen, () => setCalcTraceOpen(false), calcTraceModalRef);
  const [benchmarkResult, setBenchmarkResult] = useState(null);
  const [pinningKey, setPinningKey] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [autoLog, setAutoLog] = useState(null);
  const [autoChangesExpanded, setAutoChangesExpanded] = useState(true);
  const [enforceScwb, setEnforceScwb] = useState(true);
  const [upsizeRetainingWalls, setUpsizeRetainingWalls] = useState(true);

  // Pass C-2 Secondary Element Forms
  const [rwForm, setRwForm] = useState({
    wall_id: "RW-1",
    label: "Perimeter Basement Retaining Wall",
    retained_height_m: 2.8,
    total_length_m: 12.0,
    stem_thickness_mm: 250,
    base_width_m: 1.8,
    toe_width_m: 0.45,
    base_thickness_mm: 300,
    soil_unit_weight_kn_m3: 18.0,
    friction_angle_deg: 30.0,
    surcharge_kpa: 10.0,
    water_table_height_m: 0.0,
    allowable_bearing_kpa: 150.0,
    inherit_project_soil_qa: true,
    is_restrained_top: true,
  });
  const [stairForm, setStairForm] = useState({
    stair_id: "ST-1",
    flight_span_m: 3.6,
    riser_mm: 175,
    tread_mm: 275,
    width_m: 1.2,
    waist_thickness_mm: 150,
    live_load_kpa: 4.8,
  });
  const [trussForm, setTrussForm] = useState({
    truss_id: "TR-1",
    span_m: 8.0,
    truss_spacing_m: 3.0,
    pitch_deg: 18.0,
    truss_type: "Pratt",
    steel_fy_mpa: 248.0,
  });
  const [strapForm, setStrapForm] = useState({
    strap_id: "SF-1",
    exterior_node_id: 1,
    interior_node_id: 2,
  });

  // Active tab: util3d | drift | beams | columns | footings | smrf | slabs | retwalls | trusses
  const [activeTab, setActiveTab] = useState("util3d");

  // Design parameters state
  const [params, setParams] = useState({
    clear_cover_beam_mm: 40,
    clear_cover_column_mm: 40,
    clear_cover_footing_mm: 75,
    main_bar_dia_beam_mm: 16,
    main_bar_dia_col_mm: 20,
    stirrup_tie_dia_mm: 10,
    soil_bearing_qa_kpa: 150,
    footing_embedment_m: 1.5,
    soil_unit_weight_kn_m3: 18,
    include_staad_concrete_design: true,
  });

  // 3D Viewer state
  const [storyFilter, setStoryFilter] = useState("ALL");
  const [selectedMemberId, setSelectedMemberId] = useState(null);
  const [studioSelection, setStudioSelection] = useState(null);
  const [yaw, setYaw] = useState(-0.68);
  const [pitch, setPitch] = useState(0.46);
  const [zoom3d, setZoom3d] = useState(1.0);

  // Table filters
  const [beamFloor, setBeamFloor] = useState("ALL");
  const [beamSection, setBeamSection] = useState("ALL");
  const [beamStatus, setBeamStatus] = useState("ALL");
  const [colFloor, setColFloor] = useState("ALL");
  const [colSection, setColSection] = useState("ALL");
  const [colStatus, setColStatus] = useState("ALL");


  async function loadProjectState(signal = null) {
    setBusy(true);
    setError("");
    try {
      const p = await apiJson(`/api/projects/${pid}`, signal ? { signal } : {});
      if (signal?.aborted) return;
      setFullProject(p);
      saveProjectSnapshot(project.project_id, p);
      if (p.analysis_design?.params) {
        const synced = { ...p.analysis_design.params };
        const pedDrop = p.structural_model?.options?.footing_depth_m || 0;
        if (pedDrop > 0 && !p.analysis_design.generated_at) {
          synced.footing_embedment_m = pedDrop;
        }
        setParams(synced);
        if (typeof synced.soil_bearing_qa_kpa === "number") {
          setRwForm((rw) =>
            rw.inherit_project_soil_qa
              ? { ...rw, allowable_bearing_kpa: synced.soil_bearing_qa_kpa }
              : rw
          );
        }
      }
    } catch (err) {
      if (err?.name === "AbortError" || signal?.aborted) return;
      const offline =
        (typeof navigator !== "undefined" && navigator.onLine === false) ||
        /offline|unreachable|timed out/i.test(err?.message || "");
      const cached = offline ? loadProjectSnapshot(project.project_id) : null;
      if (cached?.data) {
        const p = cached.data;
        setFullProject(p);
        if (p.analysis_design?.params) {
          setParams({ ...p.analysis_design.params });
        }
        const stamp = cached.savedAt ? ` (saved ${formatSavedTimestamp(cached.savedAt)})` : "";
        setNotice(`Offline snapshot loaded${stamp}. Viewing schedules read-only.`);
      } else {
        setError(err.message);
      }
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }

  useEffect(() => {
    const ctrl = new AbortController();
    loadProjectState(ctrl.signal);
    return () => {
      ctrl.abort();
      activeRequestRef.current?.abort();
    };
  }, [project.project_id]);

  const model = fullProject?.structural_model;
  const sizing = fullProject?.member_sizing;
  const lg = fullProject?.load_generation;
  const ad = fullProject?.analysis_design;

  const hasPrereqs = Boolean(
    model?.nodes?.length &&
      model?.members?.length &&
      sizing?.member_assignments?.length &&
      lg?.generated_at
  );

  const beamByMid = useMemo(() => {
    const m = {};
    for (const b of ad?.beam_designs || []) m[b.member_id] = b;
    return m;
  }, [ad?.beam_designs]);

  const colByMid = useMemo(() => {
    const m = {};
    for (const c of ad?.column_designs || []) m[c.member_id] = c;
    return m;
  }, [ad?.column_designs]);

  const floorOptions = useMemo(() => {
    const set = new Set((fullProject?.levels || []).map((l) => l.id));
    for (const m of model?.members || []) {
      if (m.floor_level) set.add(m.floor_level);
    }
    return Array.from(set);
  }, [fullProject?.levels, model?.members]);

  const beamSections = useMemo(
    () => Array.from(new Set((ad?.beam_designs || []).map((b) => b.section_id))).sort(),
    [ad?.beam_designs]
  );
  const colSections = useMemo(
    () => Array.from(new Set((ad?.column_designs || []).map((c) => c.section_id))).sort(),
    [ad?.column_designs]
  );

  const filteredBeams = useMemo(
    () =>
      (ad?.beam_designs || []).filter((b) => {
        if (beamFloor !== "ALL" && b.floor_level !== beamFloor) return false;
        if (beamSection !== "ALL" && b.section_id !== beamSection) return false;
        if (beamStatus !== "ALL" && b.status !== beamStatus) return false;
        return true;
      }),
    [ad?.beam_designs, beamFloor, beamSection, beamStatus]
  );

  const filteredCols = useMemo(
    () =>
      (ad?.column_designs || []).filter((c) => {
        if (colFloor !== "ALL" && c.floor_level !== colFloor) return false;
        if (colSection !== "ALL" && c.section_id !== colSection) return false;
        if (colStatus !== "ALL" && c.status !== colStatus) return false;
        return true;
      }),
    [ad?.column_designs, colFloor, colSection, colStatus]
  );

  // Health KPIs
  const kpis = useMemo(() => {
    const beams = ad?.beam_designs || [];
    const cols = ad?.column_designs || [];
    const ftgs = ad?.footing_designs || [];
    const drifts = ad?.story_drifts || [];
    const joints = ad?.smrf_joint_checks || [];
    const beamPass = beams.filter((b) => b.status === "PASS").length;
    const colPass = cols.filter((c) => c.status === "PASS").length;
    const ftgPass = ftgs.filter((f) => f.status === "PASS").length;
    const jointPass = joints.filter(
      (j) => j.scwb_status === "PASS" && j.joint_shear_status === "PASS"
    ).length;
    const maxDrift = drifts.reduce(
      (acc, d) => Math.max(acc, d.drift_ratio_x, d.drift_ratio_z),
      0
    );
    const maxColDcr = cols.reduce((acc, c) => Math.max(acc, c.governing_dcr), 0);
    const maxBeamDcr = beams.reduce((acc, b) => Math.max(acc, b.governing_dcr), 0);
    return {
      beamPass,
      beamTotal: beams.length,
      colPass,
      colTotal: cols.length,
      ftgPass,
      ftgTotal: ftgs.length,
      jointPass,
      jointTotal: joints.length,
      maxDrift,
      maxColDcr,
      maxBeamDcr,
    };
  }, [ad]);

  // Precompute bottom-to-top NSCP 2015 Table 208-9 soft-story stiffness ratios
  const driftStiffnessByFloor = useMemo(() => {
    const rows = ad?.story_drifts || [];
    const map = {};
    const fmtPct = (v) => (v === null ? "—" : `${(v * 100).toFixed(0)}%`);
    const axisRatios = (idx, key) => {
      const ki = Number(rows[idx]?.[key] || 0);
      const kAbove = Number(rows[idx + 1]?.[key] || 0);
      const ratioAbove = ki > 0 && kAbove > 0 ? ki / kAbove : null;
      const above3 = rows
        .slice(idx + 1, Math.min(rows.length, idx + 4))
        .map((r) => Number(r[key] || 0))
        .filter((v) => v > 0);
      const ratioAvg3 =
        ki > 0 && above3.length >= 2
          ? ki / (above3.reduce((acc, v) => acc + v, 0) / above3.length)
          : null;
      return { ratioAbove, ratioAvg3 };
    };

    for (let i = 0; i < rows.length; i += 1) {
      const d = rows[i];
      if (i === rows.length - 1) {
        map[d.floor_level] = {
          severity: "na",
          ratioAboveX: null,
          ratioAboveZ: null,
          ratioAvg3X: null,
          ratioAvg3Z: null,
          tooltip: "Top story — no story above for Table 208-9 stiffness ratio check",
        };
        continue;
      }

      const x = axisRatios(i, "stiffness_x_kn_m");
      const z = axisRatios(i, "stiffness_z_kn_m");
      const isExtreme =
        (x.ratioAbove !== null && x.ratioAbove < 0.6) ||
        (z.ratioAbove !== null && z.ratioAbove < 0.6) ||
        (x.ratioAvg3 !== null && x.ratioAvg3 < 0.7) ||
        (z.ratioAvg3 !== null && z.ratioAvg3 < 0.7);
      const isSoft =
        Boolean(d.soft_story_flag) ||
        (x.ratioAbove !== null && x.ratioAbove < 0.7) ||
        (z.ratioAbove !== null && z.ratioAbove < 0.7) ||
        (x.ratioAvg3 !== null && x.ratioAvg3 < 0.8) ||
        (z.ratioAvg3 !== null && z.ratioAvg3 < 0.8);
      const hasData = x.ratioAbove !== null || z.ratioAbove !== null;
      const severity = isExtreme ? "extreme" : isSoft ? "soft" : hasData ? "ok" : "na";

      let tooltip = hasData
        ? `Ki / K_above: X ${fmtPct(x.ratioAbove)} · Z ${fmtPct(z.ratioAbove)}`
        : "Zero or unavailable story stiffness (no seismic story shear computed)";
      if (x.ratioAvg3 !== null || z.ratioAvg3 !== null) {
        tooltip += ` | Ki / 3-story avg: X ${fmtPct(x.ratioAvg3)} · Z ${fmtPct(z.ratioAvg3)}`;
      }
      if (isExtreme) {
        tooltip += " — EXTREME Soft Story (prohibited in Zone 4)";
      }

      map[d.floor_level] = {
        severity,
        ratioAboveX: x.ratioAbove,
        ratioAboveZ: z.ratioAbove,
        ratioAvg3X: x.ratioAvg3,
        ratioAvg3Z: z.ratioAvg3,
        tooltip,
      };
    }
    return map;
  }, [ad?.story_drifts]);

  const validationIssues = ad?.validation_issues || [];
  const errorCount = validationIssues.filter((i) => i.severity === "error").length;
  const warningCount = validationIssues.filter((i) => i.severity === "warning").length;

  // Draw 3D Utilization Canvas
  useEffect(() => {
    if (activeTab !== "util3d") return;
    const canvas = canvasRef.current;
    if (!canvas || !model?.nodes?.length) return;
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(320, rect.width);
    const h = Math.max(360, rect.height);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#070c14";
    ctx.fillRect(0, 0, w, h);

    const nodes = model.nodes;
    const nodeById = {};
    let minX = Infinity,
      maxX = -Infinity,
      minY = Infinity,
      maxY = -Infinity,
      minZ = Infinity,
      maxZ = -Infinity;
    for (const n of nodes) {
      nodeById[n.node_id] = n;
      minX = Math.min(minX, n.x_m);
      maxX = Math.max(maxX, n.x_m);
      minY = Math.min(minY, n.y_m);
      maxY = Math.max(maxY, n.y_m);
      minZ = Math.min(minZ, n.z_m);
      maxZ = Math.max(maxZ, n.z_m);
    }
    const center = {
      x: (minX + maxX) * 0.5,
      y: (minY + maxY) * 0.5,
      z: (minZ + maxZ) * 0.5,
    };
    const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ, 4.0);
    const scale = (Math.min(w, h) * 0.62 * zoom3d) / span;

    const projNodes = {};
    for (const n of nodes) {
      projNodes[n.node_id] = project3D(
        { x: n.x_m, y: n.y_m, z: n.z_m },
        center,
        yaw,
        pitch,
        scale,
        w,
        h
      );
    }

    const segs = [];
    for (const m of model.members || []) {
      if (storyFilter !== "ALL" && m.floor_level !== storyFilter) continue;
      const pa = projNodes[m.start_node];
      const pb = projNodes[m.end_node];
      if (!pa || !pb) continue;
      const res = m.member_type === "column" ? colByMid[m.member_id] : beamByMid[m.member_id];
      const dcr = res ? res.governing_dcr : 0;
      const status = res ? res.status : "PASS";
      const color = res ? dcrColor(dcr, status) : "#475569";
      segs.push({
        member: m,
        res,
        pa,
        pb,
        depth: (pa.depth + pb.depth) * 0.5,
        color,
      });
    }
    segs.sort((a, b) => a.depth - b.depth);
    projectedRef.current = segs;

    for (const seg of segs) {
      const isSel = seg.member.member_id === selectedMemberId;
      ctx.beginPath();
      ctx.moveTo(seg.pa.sx, seg.pa.sy);
      ctx.lineTo(seg.pb.sx, seg.pb.sy);
      ctx.strokeStyle = isSel ? "#ffffff" : seg.color;
      ctx.lineWidth = isSel ? 4.5 : seg.member.member_type === "column" ? 3.2 : 2.2;
      ctx.stroke();
    }

    // Draw support triangles
    for (const n of nodes) {
      if (!n.is_support) continue;
      const p = projNodes[n.node_id];
      if (!p) continue;
      ctx.fillStyle = n.support_type === "FIXED" ? "#38bdf8" : "#f59e0b";
      ctx.beginPath();
      ctx.moveTo(p.sx, p.sy);
      ctx.lineTo(p.sx - 5, p.sy + 9);
      ctx.lineTo(p.sx + 5, p.sy + 9);
      ctx.closePath();
      ctx.fill();
    }

    // XYZ triad in bottom-left
    const orig = { x: 0, y: 0, z: 0 };
    const oP = project3D(orig, orig, yaw, pitch, 24, 100, 100);
    const ox = 46;
    const oy = h - 42;
    for (const [vec, col, lbl] of [
      [{ x: 1, y: 0, z: 0 }, "#f87171", "X"],
      [{ x: 0, y: 1, z: 0 }, "#34d399", "Y"],
      [{ x: 0, y: 0, z: 1 }, "#60a5fa", "Z"],
    ]) {
      const p = project3D(vec, orig, yaw, pitch, 24, 100, 100);
      const dx = p.sx - oP.sx;
      const dy = p.sy - oP.sy;
      ctx.beginPath();
      ctx.moveTo(ox, oy);
      ctx.lineTo(ox + dx, oy + dy);
      ctx.strokeStyle = col;
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.font = "bold 10px sans-serif";
      ctx.fillText(lbl, ox + dx * 1.25 - 3, oy + dy * 1.25 + 3);
    }
  }, [activeTab, model, ad, beamByMid, colByMid, storyFilter, selectedMemberId, yaw, pitch, zoom3d]);

  function onCanvasPointerDown(e) {
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const res = pinch3dRef.current.onDown(e);
    if (res.startedPinch) {
      orbitRef.current.dragging = false;
      orbitRef.current.moved = true;
      return;
    }
    orbitRef.current = { dragging: true, moved: false, lastX: e.clientX, lastY: e.clientY };
  }
  function onCanvasPointerMove(e) {
    const res = pinch3dRef.current.onMove(e);
    if (res.pinching) {
      orbitRef.current.moved = true;
      setZoom3d((z) => Math.max(0.4, Math.min(3.5, Number((z * res.scaleDelta).toFixed(3)))));
      return;
    }
    if (!orbitRef.current.dragging) return;
    const dx = e.clientX - orbitRef.current.lastX;
    const dy = e.clientY - orbitRef.current.lastY;
    if (Math.hypot(dx, dy) > 2) orbitRef.current.moved = true;
    orbitRef.current.lastX = e.clientX;
    orbitRef.current.lastY = e.clientY;
    setYaw((y) => y + dx * 0.01);
    setPitch((p) => Math.max(-1.35, Math.min(1.35, p + dy * 0.01)));
  }
  function onCanvasPointerUp(e) {
    const pRes = pinch3dRef.current.onUp(e);
    if (pRes.count > 0 && pRes.remaining) {
      orbitRef.current = {
        dragging: true,
        moved: true,
        lastX: pRes.remaining.x,
        lastY: pRes.remaining.y,
      };
      return;
    }
    const wasDrag = orbitRef.current.moved || pRes.wasPinch;
    orbitRef.current.dragging = false;
    if (wasDrag || e.type === "pointercancel") return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const py = e.clientY - rect.top;
    let best = null;
    let bestDist = e.pointerType === "touch" ? 20 : 12;
    for (const seg of projectedRef.current) {
      const d = pointToSegmentDist(px, py, seg.pa.sx, seg.pa.sy, seg.pb.sx, seg.pb.sy);
      if (d < bestDist) {
        bestDist = d;
        best = seg.member.member_id;
      }
    }
    setSelectedMemberId(best);
  }

  useEffect(() => {
    if (activeTab !== "util3d") return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e) => {
      e.preventDefault();
      setZoom3d((z) => Math.max(0.4, Math.min(3.5, z * (e.deltaY < 0 ? 1.1 : 0.91))));
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [activeTab, model?.nodes?.length]);

  function handleCancelBusy() {
    if (activeRequestRef.current) {
      activeRequestRef.current.abort();
      activeRequestRef.current = null;
    }
    setCanCancelBusy(false);
    setBusy(false);
    setBusyStage("");
  }

  async function handleRunDesign() {
    activeRequestRef.current?.abort();
    const ctrl = new AbortController();
    activeRequestRef.current = ctrl;
    setCanCancelBusy(true);
    setBusy(true);
    setBusyStage("Assembling 3D Stiffness Matrix → Solving NSCP 2015 Combos → Designing Beams, Columns, Footings & SMRF Joints...");
    setError("");
    setNotice("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/design/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params }),
        signal: ctrl.signal,
        timeoutMs: 120000,
      });
      setFullProject((prev) => {
        const next = prev ? { ...prev, analysis_design: updated } : prev;
        if (next) saveProjectSnapshot(project.project_id, next);
        return next;
      });
      setNotice("3D DSM elastic analysis, NSCP 2015 drift checks, and RC member design completed.");
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      if (activeRequestRef.current === ctrl) {
        activeRequestRef.current = null;
      }
      setCanCancelBusy(false);
      setBusy(false);
      setBusyStage("");
    }
  }

  async function handleBenchmarkStaad(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setBusy(true);
    setBusyStage(`Benchmarking ${file.name} (STAAD.Pro) vs. Built-in 3D DSM Solver...`);
    setError("");
    setNotice("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiJson(`/api/projects/${pid}/design/benchmark-staad`, {
        method: "POST",
        body: fd,
      });
      setBenchmarkResult(res);
      setNotice(`STAAD Benchmark complete (${res.match_count}/${res.total_metrics} metrics within 10% match).`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
      setBusyStage("");
    }
  }

  async function handleAutoResolve() {
    activeRequestRef.current?.abort();
    const ctrl = new AbortController();
    activeRequestRef.current = ctrl;
    setCanCancelBusy(true);
    setBusy(true);
    setBusyStage("Auto-Resolving failing beams, columns, footings, and drifts...");
    setError("");
    setNotice("");
    setAutoLog(null);
    try {
      const res = await apiJson(`/api/projects/${pid}/design/auto-resolve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          max_iterations: 6,
          enforce_scwb: enforceScwb,
          upsize_retaining_walls: upsizeRetainingWalls,
        }),
        signal: ctrl.signal,
        timeoutMs: 120000,
      });
      setAutoLog(res);
      setAutoChangesExpanded(true);
      setFullProject((prev) => (prev ? { ...prev, analysis_design: res.analysis_design } : prev));
      await loadProjectState();
      setNotice(
        res.converged
          ? `Auto-Resolve converged in ${res.iterations_run} iteration(s): 0 failing members, drifts, or retaining walls.`
          : `Auto-Resolve stopped after ${res.iterations_run} iteration(s) with failures remaining.`
      );
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      if (activeRequestRef.current === ctrl) {
        activeRequestRef.current = null;
      }
      setCanCancelBusy(false);
      setBusy(false);
      setBusyStage("");
    }
  }

  async function handleUploadAnl(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setBusy(true);
    setBusyStage(`Importing STAAD.Pro results from ${file.name}...`);
    setError("");
    setNotice("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const updated = await apiJson(`/api/projects/${pid}/design/upload-anl`, {
        method: "POST",
        body: fd,
      });
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice(`Imported STAAD.Pro results from ${file.name} and updated NSCP 2015 RC design.`);
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
      setBusyStage("");
    }
  }

  async function handleExportCsv() {
    setDownloading(true);
    setError("");
    try {
      const res = await fetch(apiUrl(`/api/projects/${pid}/design/export-csv`));
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(formatApiError(body, `Download failed (${res.status})`));
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${project.project_id}_rc_schedules.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setError(err.message);
    } finally {
      setDownloading(false);
    }
  }

  async function handleApproveDesign() {
    setBusy(true);
    setBusyStage("Recording engineer approval for Module 06...");
    setError("");
    setNotice("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/design/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ allow_unverified_override: false, override_reason: "" }),
      });
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice("Engineer approval recorded for Module 06 Analysis & RC Design.");
      if (onUpdated) await onUpdated();
    } catch (err) {
      if (String(err.message || "").includes("UNVERIFIED_BUILD")) {
        setOverrideReason("");
        setOverrideError("");
        setOverrideModalOpen(true);
        return;
      }
      setError(err.message);
    } finally {
      setBusy(false);
      setBusyStage("");
    }
  }

  async function submitUnverifiedOverride(e) {
    e.preventDefault();
    const trimmed = overrideReason.trim();
    if (trimmed.length < 10) {
      setOverrideError("Enter a documented override justification of at least 10 characters.");
      return;
    }
    setBusy(true);
    setBusyStage("Recording controlled-evaluation override approval...");
    setOverrideError("");
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/design/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          allow_unverified_override: true,
          override_reason: trimmed,
        }),
      });
      setOverrideModalOpen(false);
      setOverrideReason("");
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice(
        `Engineer approval recorded with documented UNVERIFIED_BUILD override: "${trimmed}"`
      );
      if (onUpdated) await onUpdated();
    } catch (overrideErr) {
      setOverrideError(overrideErr.message);
    } finally {
      setBusy(false);
      setBusyStage("");
    }
  }

  async function openCalcTrace(elementType, elementId) {
    setCalcTraceOpen(true);
    setCalcTraceLoading(true);
    setCalcTraceError("");
    setCalcTraceData(null);
    try {
      const data = await apiJson(
        `/api/projects/${pid}/design/calculation-trace/${encodeURIComponent(elementType)}/${encodeURIComponent(String(elementId))}`
      );
      setCalcTraceData(data);
    } catch (traceErr) {
      setCalcTraceError(traceErr.message || "Failed to load calculation trace.");
    } finally {
      setCalcTraceLoading(false);
    }
  }

  async function postSecondary(endpoint, body, msg) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/design/${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice(msg);
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function deleteSecondary(endpoint, msg) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/design/${endpoint}`, {
        method: "DELETE",
      });
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice(msg);
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handlePinToObo(pinKey, title, caption, cardSpec, customDataUrl = null) {
    if (pinningKey || busy) return;
    setPinningKey(pinKey);
    setError("");
    try {
      const imageDataUrl =
        customDataUrl && customDataUrl.startsWith("data:image/")
          ? customDataUrl
          : renderSummaryCardPng(cardSpec);
      const updated = await apiJson(`/api/projects/${pid}/design/pin-snapshot`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title,
          caption,
          image_data_url: imageDataUrl,
        }),
      });
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice(`Pinned "${title}" to OBO Report.`);
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      setPinningKey("");
    }
  }

  async function handleUnpinSnapshot(snapId, title) {
    if (!snapId || busy) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/design/pin-snapshot/${encodeURIComponent(snapId)}`,
        { method: "DELETE" }
      );
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updated } : prev));
      setNotice(`Removed pinned view "${title || snapId}" from OBO Report.`);
      if (onUpdated) await onUpdated();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const selectedBeam = selectedMemberId != null ? beamByMid[selectedMemberId] : null;
  const selectedCol = selectedMemberId != null ? colByMid[selectedMemberId] : null;

  return (
    <section className="design-builder">
      {/* Header */}
      <div className="geom-header">
        <div>
          <label>MODULE 06 · ANALYSIS BRIDGE, NSCP 2015 DRIFT CHECKS &amp; RC DESIGN</label>
          <h2>
            {project.project_name} <small>({project.project_id})</small>
          </h2>
        </div>
        <div className="geom-header-actions">
          <button className="primary" disabled={busy || isReadOnly || !hasPrereqs} onClick={handleRunDesign}>
            {ad?.generated_at ? "Re-Run Analysis & RC Design" : "Run Analysis & RC Design"}
          </button>
          <button
            className="secondary design-autoresolve-btn"
            disabled={busy || isReadOnly || !hasPrereqs}
            onClick={handleAutoResolve}
          >
            Auto-Resolve Failures
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".anl,.txt"
            style={{ display: "none" }}
            onChange={handleUploadAnl}
          />
          <button
            className="secondary design-anl-btn"
            disabled={busy || isReadOnly || !model?.nodes?.length}
            onClick={() => fileInputRef.current?.click()}
          >
            Upload STAAD .anl
          </button>
          <input
            ref={benchmarkInputRef}
            type="file"
            accept=".anl,.txt"
            style={{ display: "none" }}
            onChange={handleBenchmarkStaad}
          />
          <button
            className="secondary"
            disabled={busy || !model?.nodes?.length}
            title="Compare STAAD.Pro .anl output side-by-side against the built-in 3D DSM solver without overwriting your design"
            onClick={() => benchmarkInputRef.current?.click()}
          >
            Compare vs. STAAD
          </button>
          <button
            className="secondary loads-download-btn"
            disabled={busy || downloading || !ad?.generated_at}
            onClick={handleExportCsv}
          >
            Export Schedules (CSV)
          </button>
          <button
            className="secondary"
            disabled={busy || isReadOnly || !ad?.generated_at || errorCount > 0}
            onClick={handleApproveDesign}
          >
            {ad?.engineer_approved ? "Approved ✓" : "Approve Design"}
          </button>
          <button className="secondary" onClick={onClose}>
            Back to Dashboard
          </button>
        </div>
      </div>

      {isReadOnly && (
        <div className="rbac-readonly-banner" role="status">
          Read-only viewer role — engineer access required to modify or approve
        </div>
      )}
      {!hasPrereqs && fullProject && (
        <div className="pdf-alert error">
          Complete Modules 03 (Geometry), 04 (Member Sizing), and 05 (NSCP Loads) before running
          internal analysis &amp; RC design.
        </div>
      )}
      {error && <div className="pdf-alert error">{error}</div>}
      {busy && busyStage && (
        <div
          className="notice"
          style={{
            borderLeft: "3px solid #38bdf8",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 10,
            flexWrap: "wrap",
          }}
        >
          <span>
            <strong>Working...</strong> {busyStage}
          </span>
          {canCancelBusy && (
            <button
              type="button"
              className="secondary mini"
              data-testid="cancel-busy-btn"
              onClick={handleCancelBusy}
            >
              Cancel
            </button>
          )}
        </div>
      )}
      {notice && <div className="notice">{notice}</div>}
      {benchmarkResult && (
        <div className="geom-panel" style={{ marginBottom: 12, border: "1px solid #38bdf8" }}>
          <div className="geom-panel-head" style={{ marginBottom: 8 }}>
            <div>
              <strong>STAAD.Pro vs. Built-In 3D DSM Benchmark Comparison</strong>
              <small style={{ display: "block", color: "#94a3b8" }}>
                File: {benchmarkResult.filename} · {benchmarkResult.match_count}/{benchmarkResult.total_metrics} global metrics within tolerance
                {benchmarkResult.completeness && (
                  <>
                    {" · "}
                    <span
                      className={`design-status-pill ${
                        benchmarkResult.completeness.status === "COMPLETE" ? "pass" : "warn"
                      }`}
                      style={{ marginLeft: 4 }}
                    >
                      {benchmarkResult.completeness.status} ({benchmarkResult.completeness.completeness_pct}%)
                    </span>
                    {" "}
                    (Supports {benchmarkResult.completeness.supports_matched}/{benchmarkResult.completeness.supports_expected},
                    Beams {benchmarkResult.completeness.beams_matched}/{benchmarkResult.completeness.beams_expected},
                    Cols {benchmarkResult.completeness.columns_matched}/{benchmarkResult.completeness.columns_expected})
                  </>
                )}
              </small>
            </div>
            <button type="button" className="mini-btn" onClick={() => setBenchmarkResult(null)}>
              Close
            </button>
          </div>
          <div className="sizing-table-wrap">
            <table className="sizing-table">
              <thead>
                <tr>
                  <th scope="col">Structural Metric</th>
                  <th scope="col" style={{ textAlign: "right" }}>STAAD.Pro (.anl)</th>
                  <th scope="col" style={{ textAlign: "right" }}>Built-In 3D DSM</th>
                  <th scope="col" style={{ textAlign: "right" }}>Variance (%)</th>
                  <th scope="col" style={{ textAlign: "right" }}>Tolerance</th>
                  <th scope="col" style={{ textAlign: "center" }}>Verdict</th>
                </tr>
              </thead>
              <tbody>
                {(benchmarkResult.rows || []).map((r) => (
                  <tr key={r.key}>
                    <td>{r.metric}</td>
                    <td style={{ textAlign: "right" }}>
                      {Number(r.staad_value).toLocaleString()} {r.unit}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      {Number(r.dsm_value).toLocaleString()} {r.unit}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      {r.diff_pct >= 0 ? `+${r.diff_pct}%` : `${r.diff_pct}%`}
                    </td>
                    <td style={{ textAlign: "right", color: "#94a3b8" }}>
                      ±{r.tolerance_pct ?? 10}%
                    </td>
                    <td style={{ textAlign: "center" }}>
                      <span
                        className={`design-status-pill ${
                          r.verdict === "MATCH" ? "pass" : r.verdict === "CLOSE" ? "warn" : "fail"
                        }`}
                      >
                        {r.verdict}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {(benchmarkResult.member_comparisons || []).length > 0 && (
            <div style={{ marginTop: 12 }}>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6, color: "#cbd5e1" }}>
                Individual Member-by-Member Comparison (Top {benchmarkResult.member_comparisons.length} Variance Members ·{" "}
                {benchmarkResult.member_match_count}/{benchmarkResult.member_total_compared} within tolerance)
              </div>
              <div className="sizing-table-wrap">
                <table className="sizing-table">
                  <thead>
                    <tr>
                      <th scope="col">Member</th>
                      <th scope="col">Section / Floor</th>
                      <th scope="col">Metric</th>
                      <th scope="col" style={{ textAlign: "right" }}>STAAD</th>
                      <th scope="col" style={{ textAlign: "right" }}>3D DSM</th>
                      <th scope="col" style={{ textAlign: "right" }}>Variance</th>
                      <th scope="col" style={{ textAlign: "center" }}>Verdict</th>
                    </tr>
                  </thead>
                  <tbody>
                    {benchmarkResult.member_comparisons.map((mc) => (
                      <tr key={`${mc.member_type}-${mc.member_id}`}>
                        <td>
                          {mc.member_type} #{mc.member_id}
                        </td>
                        <td>
                          {mc.section_id} ({mc.floor_level})
                        </td>
                        <td>{mc.metric}</td>
                        <td style={{ textAlign: "right" }}>{Number(mc.staad_value).toLocaleString()}</td>
                        <td style={{ textAlign: "right" }}>{Number(mc.dsm_value).toLocaleString()}</td>
                        <td style={{ textAlign: "right" }}>
                          {mc.diff_pct >= 0 ? `+${mc.diff_pct}%` : `${mc.diff_pct}%`}
                        </td>
                        <td style={{ textAlign: "center" }}>
                          <span
                            className={`design-status-pill ${
                              mc.verdict === "MATCH" ? "pass" : mc.verdict === "CLOSE" ? "warn" : "fail"
                            }`}
                          >
                            {mc.verdict}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}
      {autoLog && (
        <div className="notice auto-resolve-log" data-testid="auto-resolve-summary">
          <div className="auto-resolve-summary-top">
            <strong>
              Auto-Resolve {autoLog.converged ? "converged" : "did not fully converge"} —{" "}
              {autoLog.iterations_run} iteration(s)
            </strong>
            <button
              type="button"
              className="secondary mini"
              aria-expanded={autoChangesExpanded}
              aria-controls="auto-resolve-changes-panel"
              onClick={() => setAutoChangesExpanded((prev) => !prev)}
            >
              {autoChangesExpanded
                ? `Hide Changes (${(autoLog.changes || []).length})`
                : `Show Changes (${(autoLog.changes || []).length})`}
            </button>
          </div>
          <ul className="auto-resolve-list">
            {autoLog.history.map((h) => (
              <li key={h.iteration}>
                Iter {h.iteration}: {h.fail_beams} beam / {h.fail_columns} column / {h.fail_footings}{" "}
                footing / {h.fail_drifts} drift
                {typeof h.fail_retaining_walls === "number"
                  ? ` / ${h.fail_retaining_walls} retaining wall`
                  : ""}
                {typeof h.fail_slabs === "number" && h.fail_slabs > 0
                  ? ` / ${h.fail_slabs} slab`
                  : ""}{" "}
                failures (max drift ratio {h.max_drift_ratio})
                {h.actions?.length ? ` — ${h.actions.join("; ")}` : ""}
              </li>
            ))}
          </ul>

          {autoChangesExpanded && (
            <div id="auto-resolve-changes-panel" className="auto-resolve-changes-panel">
              {(() => {
                const changes = autoLog.changes || [];
                if (changes.length === 0) {
                  return (
                    <p className="auto-resolve-empty" data-testid="auto-resolve-no-changes">
                      {autoLog.converged
                        ? "No member section or rebar changes were required — all checks already pass."
                        : "No eligible unlocked members could be updated."}
                    </p>
                  );
                }
                const counts = changes.reduce((acc, ch) => {
                  acc[ch.element_type] = (acc[ch.element_type] || 0) + 1;
                  return acc;
                }, {});
                const typeLabels = {
                  column: "column(s)",
                  beam: "beam(s)",
                  footing: "footing(s)",
                  slab: "slab(s)",
                  retaining_wall: "retaining wall(s)",
                };
                const breakdown = Object.entries(counts)
                  .map(([k, v]) => `${v} ${typeLabels[k] || k}`)
                  .join(", ");
                return (
                  <>
                    <div className="auto-resolve-changes-head">
                      <span>
                        <strong>Before / After Member Changes</strong> ({changes.length} updated:{" "}
                        {breakdown})
                      </span>
                    </div>
                    <div
                      className="sizing-table-wrap auto-resolve-changes-wrap"
                      data-testid="auto-resolve-changes-table"
                    >
                      <table className="sizing-table">
                        <thead>
                          <tr>
                            <th scope="col">Member</th>
                            <th scope="col">Type</th>
                            <th scope="col">Section (Before &rarr; After)</th>
                            <th scope="col">Rebar (Before &rarr; After)</th>
                            <th scope="col">Status (Before &rarr; After)</th>
                            <th scope="col">Update</th>
                          </tr>
                        </thead>
                        <tbody>
                          {changes.map((ch) => {
                            const secDiff = ch.before_section !== ch.after_section;
                            const barDiff = ch.before_rebar !== ch.after_rebar;
                            const numId = parseInt(String(ch.member_id).replace(/\D+/g, ""), 10);
                            const canSelect =
                              (ch.element_type === "beam" || ch.element_type === "column") &&
                              Number.isFinite(numId) &&
                              numId > 0;
                            return (
                              <tr
                                key={`${ch.element_type}-${ch.member_id}-${ch.label}`}
                                tabIndex={canSelect ? 0 : undefined}
                                style={canSelect ? { cursor: "pointer" } : undefined}
                                onClick={
                                  canSelect
                                    ? () => {
                                        setSelectedMemberId(numId);
                                        setStudioSelection({ type: ch.element_type, id: numId });
                                      }
                                    : undefined
                                }
                                onKeyDown={
                                  canSelect
                                    ? (e) =>
                                        handleInteractiveKeyDown(e, () => {
                                          setSelectedMemberId(numId);
                                          setStudioSelection({ type: ch.element_type, id: numId });
                                        })
                                    : undefined
                                }
                              >
                                <td>
                                  <code>{ch.member_id}</code>{" "}
                                  <small className="auto-resolve-sub">{ch.label}</small>
                                </td>
                                <td className="auto-resolve-type">
                                  {ch.element_type.replace("_", " ")}
                                </td>
                                <td>
                                  {secDiff ? (
                                    <span>
                                      <span className="auto-resolve-before">{ch.before_section}</span>
                                      {" \u2192 "}
                                      <b className="auto-resolve-after">{ch.after_section}</b>
                                    </span>
                                  ) : (
                                    <span>{ch.after_section}</span>
                                  )}
                                </td>
                                <td>
                                  {barDiff ? (
                                    <span>
                                      <span className="auto-resolve-before">{ch.before_rebar}</span>
                                      {" \u2192 "}
                                      <b className="auto-resolve-after">{ch.after_rebar}</b>
                                    </span>
                                  ) : (
                                    <span>{ch.after_rebar}</span>
                                  )}
                                </td>
                                <td>
                                  <span
                                    className={`design-status-pill ${ch.before_status === "PASS" ? "pass" : "fail"}`}
                                  >
                                    {ch.before_status}
                                  </span>
                                  {" \u2192 "}
                                  <span
                                    className={`design-status-pill ${ch.after_status === "PASS" ? "pass" : "fail"}`}
                                  >
                                    {ch.after_status}
                                  </span>
                                  {typeof ch.before_dcr === "number" && typeof ch.after_dcr === "number" && (
                                    <small className="auto-resolve-dcr">
                                      {" "}
                                      ({ch.before_dcr.toFixed(2)} &rarr; {ch.after_dcr.toFixed(2)})
                                    </small>
                                  )}
                                </td>
                                <td>{ch.reason}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </>
                );
              })()}
            </div>
          )}
        </div>
      )}

      {/* Design Parameter Bar */}
      <div className="geom-toolbar design-param-bar">
        <label className="design-param-field">
          <span>Beam Cover (mm)</span>
          <input
            type="number"
            min="20"
            max="75"
            value={params.clear_cover_beam_mm}
            onChange={(e) =>
              setParams((p) => ({ ...p, clear_cover_beam_mm: parseFloat(e.target.value) || 40 }))
            }
          />
        </label>
        <label className="design-param-field">
          <span>Col Cover (mm)</span>
          <input
            type="number"
            min="20"
            max="75"
            value={params.clear_cover_column_mm}
            onChange={(e) =>
              setParams((p) => ({ ...p, clear_cover_column_mm: parseFloat(e.target.value) || 40 }))
            }
          />
        </label>
        <label className="design-param-field">
          <span>Ftg Cover (mm)</span>
          <input
            type="number"
            min="50"
            max="100"
            value={params.clear_cover_footing_mm}
            onChange={(e) =>
              setParams((p) => ({
                ...p,
                clear_cover_footing_mm: parseFloat(e.target.value) || 75,
              }))
            }
          />
        </label>
        <label className="design-param-field" title="Minimum beam bar diameter (steps up via mixed corner or larger bars before growing section size)">
          <span>Beam Bar Min (mm)</span>
          <select
            value={String(params.main_bar_dia_beam_mm)}
            onChange={(e) =>
              setParams((p) => ({ ...p, main_bar_dia_beam_mm: parseInt(e.target.value, 10) }))
            }
          >
            {[12, 16, 20, 25, 28, 32].map((d) => (
              <option key={d} value={d}>
                {d} mm
              </option>
            ))}
          </select>
        </label>
        <label className="design-param-field" title="Minimum column bar diameter (steps up via mixed corner or larger bars before growing section size)">
          <span>Col Bar Min (mm)</span>
          <select
            value={String(params.main_bar_dia_col_mm)}
            onChange={(e) =>
              setParams((p) => ({ ...p, main_bar_dia_col_mm: parseInt(e.target.value, 10) }))
            }
          >
            {[16, 20, 25, 28, 32].map((d) => (
              <option key={d} value={d}>
                {d} mm
              </option>
            ))}
          </select>
        </label>
        <label className="design-param-field">
          <span>Tie/Stirrup (mm)</span>
          <select
            value={String(params.stirrup_tie_dia_mm)}
            onChange={(e) =>
              setParams((p) => ({ ...p, stirrup_tie_dia_mm: parseInt(e.target.value, 10) }))
            }
          >
            <option value="10">10 mm</option>
            <option value="12">12 mm</option>
          </select>
        </label>
        <label className="design-param-field">
          <span>Soil qa (kPa)</span>
          <input
            type="number"
            step="10"
            min="30"
            value={params.soil_bearing_qa_kpa}
            onChange={(e) => {
              const nextQa = parseFloat(e.target.value) || 150;
              setParams((p) => ({ ...p, soil_bearing_qa_kpa: nextQa }));
              setRwForm((rw) =>
                rw.inherit_project_soil_qa
                  ? { ...rw, allowable_bearing_kpa: nextQa }
                  : rw
              );
            }}
          />
        </label>
        <label className="design-param-field">
          <span>Embedment (m)</span>
          <input
            type="number"
            step="0.1"
            min="0"
            value={params.footing_embedment_m}
            onChange={(e) =>
              setParams((p) => ({ ...p, footing_embedment_m: parseFloat(e.target.value) || 1.5 }))
            }
          />
        </label>
        <div className="design-param-toggles">
          <label className="pdf-check-chip">
            <input
              type="checkbox"
              disabled={busy || isReadOnly}
              checked={params.include_staad_concrete_design}
              onChange={(e) =>
                setParams((p) => ({ ...p, include_staad_concrete_design: e.target.checked }))
              }
            />
            STAAD ACI Design Block
          </label>
          <label className="pdf-check-chip" title="Upsize columns during Auto-Resolve if Sum(Mnc)/Sum(Mnb) < 1.20 or joint shear fails">
            <input
              type="checkbox"
              disabled={busy || isReadOnly}
              checked={enforceScwb}
              onChange={(e) => setEnforceScwb(e.target.checked)}
            />
            Enforce SCWB &ge; 1.20
          </label>
          <label className="pdf-check-chip" title="Iteratively widen base and thicken stem/base of failing retaining walls during Auto-Resolve">
            <input
              type="checkbox"
              disabled={busy || isReadOnly}
              checked={upsizeRetainingWalls}
              onChange={(e) => setUpsizeRetainingWalls(e.target.checked)}
            />
            Auto-Resolve Retaining Walls
          </label>
        </div>
      </div>

      {/* Post-Design CAD-BIM Studio (3D/2D Interactive Viewer + Inspector) */}
      {ad?.generated_at && fullProject && (
        <PostDesignViewer
          project={fullProject}
          analysisDesign={ad}
          isReadOnly={isReadOnly}
          selectedEntity={studioSelection}
          onSelectEntity={(ent) => {
            setStudioSelection(ent);
            if (ent && (ent.type === "beam" || ent.type === "column")) {
              setSelectedMemberId(ent.id);
            }
          }}
          onDesignUpdated={(updatedAd) => {
            setFullProject((prev) => (prev ? { ...prev, analysis_design: updatedAd } : prev));
            if (onUpdated) onUpdated();
          }}
          onNotice={setNotice}
          onError={setError}
        />
      )}

      {/* Main Split Workspace */}
      <div className="geom-workspace">
        <div className="sizing-main-col">
          {/* 9 Workspace Tabs */}
          <div
            className="geom-floor-tabs loads-tabs"
            role="tablist"
            aria-label="Analysis and RC design views"
            onKeyDown={(e) =>
              handleTabListKeyDown(
                e,
                ["util3d", "drift", "beams", "columns", "footings", "smrf", "slabs", "retwalls", "trusses"],
                activeTab,
                setActiveTab
              )
            }
          >
            {[
              ["util3d", "1. 3D Utilization View"],
              ["drift", "2. Story Drift & Reactions"],
              ["beams", `3. Beam Schedule (${kpis.beamTotal})`],
              ["columns", `4. Column Schedule (${kpis.colTotal})`],
              ["footings", `5. Footing Schedule (${kpis.ftgTotal})`],
              ["smrf", `6. SMRF Joints (SCWB) (${kpis.jointTotal})`],
              ["slabs", `7. Slabs & Stairs (${(ad?.slab_designs || []).length}/${(ad?.stair_designs || []).length})`],
              ["retwalls", `8. Retaining Walls (${(ad?.retaining_wall_designs || []).length})`],
              ["trusses", `9. Roof Trusses & Straps (${(ad?.roof_truss_designs || []).length}/${(ad?.strap_footing_designs || []).length})`],
            ].map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={activeTab === key}
                className={activeTab === key ? "" : "secondary"}
                onClick={() => setActiveTab(key)}
              >
                {label}
              </button>
            ))}
          </div>

          {/* TAB 1: 3D UTILIZATION VIEW */}
          {activeTab === "util3d" && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>3D Utilization Wireframe (Color-Coded by Governing DCR)</strong>
                  <small>
                    Drag to orbit · Scroll to zoom · Click any beam or column to inspect Mu, Vu,
                    Pu, DCR &amp; rebar callout.
                  </small>
                </div>
                <div className="geom-floor-tabs">
                  <select
                    className="loads-search"
                    aria-label="Filter 3D utilization viewer by story"
                    value={storyFilter}
                    onChange={(e) => setStoryFilter(e.target.value)}
                  >
                    <option value="ALL">All Floors</option>
                    {floorOptions.map((lv) => (
                      <option key={lv} value={lv}>
                        {lv}
                      </option>
                    ))}
                  </select>
                  <button
                    className="secondary mini"
                    onClick={() => {
                      setYaw(-0.68);
                      setPitch(0.46);
                      setZoom3d(1.0);
                    }}
                  >
                    Reset View
                  </button>
                  <button
                    type="button"
                    className="secondary mini"
                    disabled={busy || isReadOnly || Boolean(pinningKey) || !ad?.generated_at}
                    onClick={() => {
                      const maxB = Math.max(0, ...(ad?.beam_designs || []).map((b) => b.governing_dcr));
                      const maxC = Math.max(0, ...(ad?.column_designs || []).map((c) => c.governing_dcr));
                      let dataUrl = null;
                      try {
                        if (canvasRef.current) dataUrl = canvasRef.current.toDataURL("image/png");
                      } catch {
                        dataUrl = null;
                      }
                      handlePinToObo(
                        "tab1-util3d",
                        `3D Utilization View (${storyFilter === "ALL" ? "All Floors" : storyFilter})`,
                        `Filter: ${storyFilter} · Max Beam DCR ${maxB.toFixed(2)} · Max Column DCR ${maxC.toFixed(2)} · Beams ${kpis.beamPass}/${kpis.beamTotal}, Cols ${kpis.colPass}/${kpis.colTotal}`,
                        {
                          title: `3D Utilization View (${storyFilter})`,
                          subtitle: `${project.project_name} (${project.project_id})`,
                          status: maxB > 1 || maxC > 1 ? "FAIL" : "PASS",
                          rows: [
                            ["Story Filter", storyFilter],
                            ["Beams Pass", `${kpis.beamPass} / ${kpis.beamTotal}`],
                            ["Columns Pass", `${kpis.colPass} / ${kpis.colTotal}`],
                            ["Max Beam DCR", maxB.toFixed(2)],
                            ["Max Column DCR", maxC.toFixed(2)],
                          ],
                        },
                        dataUrl
                      );
                    }}
                  >
                    {pinningKey === "tab1-util3d" ? "Pinning..." : "Pin to OBO"}
                  </button>
                </div>
              </div>

              <canvas
                ref={canvasRef}
                className="geom-canvas-3d"
                role="img"
                aria-label="3D member utilization viewer"
                tabIndex={0}
                onPointerDown={onCanvasPointerDown}
                onPointerMove={onCanvasPointerMove}
                onPointerUp={onCanvasPointerUp}
                onPointerCancel={onCanvasPointerUp}
              />

              <div className="geom-legend">
                <span>
                  <i style={{ background: "#10b981" }} /> DCR &lt; 0.70 (Safe)
                </span>
                <span>
                  <i style={{ background: "#f59e0b" }} /> 0.70 – 0.95 (High Util)
                </span>
                <span>
                  <i style={{ background: "#ef4444" }} /> &gt; 0.95 / FAIL
                </span>
                <span>
                  <i style={{ background: "#64748b" }} /> Not Designed Yet
                </span>
              </div>

              {(selectedBeam || selectedCol) && (
                <div className="design-inspect-card">
                  {selectedBeam && (
                    <>
                      <div className="design-inspect-top">
                        <strong>
                          Beam M{selectedBeam.member_id} · {selectedBeam.section_id} (
                          {selectedBeam.width_mm}×{selectedBeam.depth_mm} mm,{" "}
                          {selectedBeam.floor_level})
                        </strong>
                        <span
                          className={`design-status-pill ${
                            selectedBeam.status === "PASS" ? "pass" : "fail"
                          }`}
                        >
                          {selectedBeam.status} · DCR {selectedBeam.governing_dcr.toFixed(2)}
                        </span>
                        <button
                          type="button"
                          className="secondary mini"
                          onClick={() => openCalcTrace("beam", selectedBeam.member_id)}
                        >
                          Calc Trace
                        </button>
                      </div>
                      <div className="design-inspect-grid">
                        <span>
                          Mu(-Start / +Mid / -End): <b>{selectedBeam.mu_neg_start_knm}</b> /{" "}
                          <b>{selectedBeam.mu_pos_mid_knm}</b> /{" "}
                          <b>{selectedBeam.mu_neg_end_knm} kNm</b>
                        </span>
                        <span>
                          Vu Max: <b>{selectedBeam.vu_max_kn} kN</b> ({selectedBeam.governing_combo})
                        </span>
                        <span>
                          Rebar (Top-S / Bot-M / Top-E): <b>{selectedBeam.bars_top_start}</b> /{" "}
                          <b>{selectedBeam.bars_bot_mid}</b> / <b>{selectedBeam.bars_top_end}</b>
                        </span>
                        <span>
                          Stirrups: <b>{selectedBeam.stirrups_support}</b> (supp) ·{" "}
                          <b>{selectedBeam.stirrups_midspan}</b> (mid)
                        </span>
                      </div>
                    </>
                  )}
                  {selectedCol && (
                    <>
                      <div className="design-inspect-top">
                        <strong>
                          Column M{selectedCol.member_id} · {selectedCol.section_id} (
                          {selectedCol.width_mm}×{selectedCol.depth_mm} mm,{" "}
                          {selectedCol.floor_level})
                        </strong>
                        <span
                          className={`design-status-pill ${
                            selectedCol.status === "PASS" ? "pass" : "fail"
                          }`}
                        >
                          {selectedCol.status} · P-M DCR {selectedCol.pm_dcr.toFixed(2)}
                        </span>
                        <button
                          type="button"
                          className="secondary mini"
                          onClick={() => openCalcTrace("column", selectedCol.member_id)}
                        >
                          Calc Trace
                        </button>
                      </div>
                      <div className="design-inspect-grid">
                        <span>
                          Pu (Max / Min): <b>{selectedCol.pu_max_kn}</b> /{" "}
                          <b>{selectedCol.pu_min_kn} kN</b>
                        </span>
                        <span>
                          Mux / Muy: <b>{selectedCol.mux_max_knm}</b> /{" "}
                          <b>{selectedCol.muy_max_knm} kNm</b> · Vu: <b>{selectedCol.vu_max_kn} kN</b>
                        </span>
                        <span>
                          Main Bars: <b>{selectedCol.main_bars}</b> (&rho; ={" "}
                          {(selectedCol.rho_provided * 100).toFixed(2)}%)
                        </span>
                        <span>
                          Ties: <b>{selectedCol.ties_confined}</b> (lo) ·{" "}
                          <b>{selectedCol.ties_mid}</b> (mid)
                        </span>
                      </div>
                    </>
                  )}
                </div>
              )}
            </div>
          )}

          {/* TAB 2: STORY DRIFT & SUPPORT REACTIONS */}
          {activeTab === "drift" && (
            <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
              {ad?.response_spectrum_summary && (
                <div className="geom-panel">
                  <div className="geom-panel-head">
                    <div>
                      <strong>
                        NSCP 2015 Section 208.5.3 · Dynamic Modal &amp; Response Spectrum Analysis (
                        {ad.response_spectrum_summary.combination_method}, 5% Damping)
                      </strong>
                      <small>
                        Status: {ad.response_spectrum_summary.active ? "ACTIVE (Driving Seismic Forces)" : "DIAGNOSTIC MODAL PREVIEW (Enable in Module 05 to drive EX/EZ)"} ·{" "}
                        T0 = {ad.response_spectrum_summary.t0_sec}s, Ts = {ad.response_spectrum_summary.ts_sec}s ·{" "}
                        Mass Participation X/Z: {ad.response_spectrum_summary.total_mass_participation_x_pct}% / {ad.response_spectrum_summary.total_mass_participation_z_pct}%
                      </small>
                    </div>
                    <span className={`design-status-pill ${ad.response_spectrum_summary.active ? "pass" : "warn"}`}>
                      {ad.response_spectrum_summary.active ? "RSA ACTIVE" : "ELFP + MODAL"}
                    </span>
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 10, marginBottom: 8, fontSize: 12, color: "#cbd5e1" }}>
                    <span>
                      <strong>X-Dir:</strong> V_static = {ad.response_spectrum_summary.v_static_x_kn.toLocaleString()} kN | V_RSA(unscaled) = {ad.response_spectrum_summary.v_rsa_unscaled_x_kn.toLocaleString()} kN | SF = {ad.response_spectrum_summary.scale_factor_x} → <strong>{ad.response_spectrum_summary.v_rsa_scaled_x_kn.toLocaleString()} kN</strong>
                    </span>
                    <span>
                      <strong>Z-Dir:</strong> V_static = {ad.response_spectrum_summary.v_static_z_kn.toLocaleString()} kN | V_RSA(unscaled) = {ad.response_spectrum_summary.v_rsa_unscaled_z_kn.toLocaleString()} kN | SF = {ad.response_spectrum_summary.scale_factor_z} → <strong>{ad.response_spectrum_summary.v_rsa_scaled_z_kn.toLocaleString()} kN</strong>
                    </span>
                  </div>
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th scope="col">Dir</th>
                          <th scope="col">Mode</th>
                          <th scope="col" style={{ textAlign: "right" }}>Period T (s)</th>
                          <th scope="col" style={{ textAlign: "right" }}>Freq f (Hz)</th>
                          <th scope="col" style={{ textAlign: "right" }}>Sa (g)</th>
                          <th scope="col" style={{ textAlign: "right" }}>Mass Part. (%)</th>
                          <th scope="col" style={{ textAlign: "right" }}>Cumul. Mass (%)</th>
                          <th scope="col" style={{ textAlign: "right" }}>Modal V (kN)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[...(ad.response_spectrum_summary.modes_x || []), ...(ad.response_spectrum_summary.modes_z || [])].map((m) => (
                          <tr key={`${m.direction}-${m.mode_no}`}>
                            <td>{m.direction}</td>
                            <td>Mode {m.mode_no}</td>
                            <td style={{ textAlign: "right" }}>{m.period_sec.toFixed(4)}</td>
                            <td style={{ textAlign: "right" }}>{m.frequency_hz.toFixed(3)}</td>
                            <td style={{ textAlign: "right" }}>{m.sa_g.toFixed(4)}</td>
                            <td style={{ textAlign: "right" }}>{m.mass_participation_pct.toFixed(1)}%</td>
                            <td style={{ textAlign: "right" }}>{m.cumulative_mass_pct.toFixed(1)}%</td>
                            <td style={{ textAlign: "right" }}>{m.modal_base_shear_kn.toLocaleString()}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>NSCP 2015 Section 208.6.4 · Inelastic Story Drift (&Delta;M = 0.7 R &Delta;s)</strong>
                    <small>
                      Allowable drift: 0.025h (T &lt; 0.7 s) or 0.020h (T &ge; 0.7 s) · Table 208-9
                      soft-story check included.
                    </small>
                  </div>
                  <button
                    type="button"
                    className="secondary mini"
                    disabled={busy || isReadOnly || Boolean(pinningKey) || !(ad?.story_drifts || []).length}
                    onClick={() => {
                      const drifts = ad?.story_drifts || [];
                      const rxns = ad?.support_reactions || [];
                      const maxDr = Math.max(0, ...drifts.map((d) => Math.max(d.drift_ratio_x, d.drift_ratio_z)));
                      const maxDx = Math.max(0, ...drifts.map((d) => d.delta_m_x_mm));
                      const maxDz = Math.max(0, ...drifts.map((d) => d.delta_m_z_mm));
                      const maxPu = Math.max(0, ...rxns.map((r) => r.max_lrfd_pu_kn));
                      const anyFail = drifts.some((d) => d.status === "FAIL");
                      handlePinToObo(
                        "tab2-drift-summary",
                        "Story Drift & Support Reactions Summary",
                        `NSCP 2015 Sec. 208.6.4 · Max Drift Ratio ${maxDr.toFixed(2)} · Max ΔM X/Z ${maxDx.toFixed(1)}/${maxDz.toFixed(1)} mm · Max LRFD Pu ${maxPu.toFixed(1)} kN`,
                        {
                          title: "Story Drift & Support Reactions Summary",
                          subtitle: `${drifts.length} Stories · ${rxns.length} Foundation Supports`,
                          status: anyFail ? "FAIL" : "PASS",
                          rows: [
                            ["Max Drift Ratio", `${maxDr.toFixed(2)} (Limit 1.00)`],
                            ["Max ΔM X / Z", `${maxDx.toFixed(1)} / ${maxDz.toFixed(1)} mm`],
                            ["Max LRFD Pu", `${maxPu.toFixed(1)} kN`],
                            ["Stories Pass", `${drifts.filter((d) => d.status === "PASS").length} / ${drifts.length}`],
                          ],
                        }
                      );
                    }}
                  >
                    {pinningKey === "tab2-drift-summary" ? "Pinning..." : "Pin Summary to OBO"}
                  </button>
                </div>
                {(() => {
                  const periodT = Number(lg?.seismic_summary?.period_t_sec || 0.5);
                  const rx = Number(lg?.seismic?.r_factor_x || 8.5);
                  const rz = Number(lg?.seismic?.r_factor_z || 8.5);
                  const zone = lg?.seismic?.zone ?? 4;
                  const govLimit = periodT < 0.7 ? "0.025h (T < 0.7 s)" : "0.020h (T ≥ 0.7 s)";
                  return (
                    <details
                      style={{
                        margin: "8px 12px",
                        padding: "8px 12px",
                        borderRadius: "6px",
                        background: "#0b1322",
                        border: "1px solid #1e293b",
                        fontSize: "12px",
                        color: "#cbd5e1",
                      }}
                    >
                      <summary style={{ cursor: "pointer", fontWeight: 600, color: "#e2e8f0" }}>
                        How Drift &amp; Soft Story Are Computed — NSCP 2015 Sec. 208.6.4 &amp; Table 208-9
                      </summary>
                      <div style={{ marginTop: "8px", display: "flex", flexDirection: "column", gap: "6px", lineHeight: 1.5 }}>
                        <div style={{ display: "flex", flexWrap: "wrap", gap: "12px", color: "#93c5fd" }}>
                          <span>
                            <strong>Period T:</strong> {periodT.toFixed(3)} s
                            {!lg?.seismic_summary ? " (default)" : ""}
                          </span>
                          <span>
                            <strong>R_x / R_z:</strong> {rx} / {rz}
                          </span>
                          <span>
                            <strong>Governing Drift Limit:</strong> {govLimit}
                          </span>
                          <span>
                            <strong>Seismic Zone:</strong> Zone {zone}
                          </span>
                        </div>
                        <div>
                          <strong>Formulas:</strong>{" "}
                          <code>&Delta;s = |u_i &minus; u_(i&minus;1)|</code> (extreme corner drift used if{" "}
                          <code>&Delta;_max &gt; 1.2&Delta;_avg</code>),{" "}
                          <code>&Delta;M = 0.7 &middot; R &middot; &Delta;s</code> (Eq. 208-21),{" "}
                          <code>K = V / &Delta;s</code>.
                        </div>
                        <div>
                          <strong>Table 208-9 Soft Story:</strong>{" "}
                          <code>K_i &lt; 70%</code> of story above OR <code>&lt; 80%</code> of avg of 3 stories above.{" "}
                          <strong>Extreme Soft Story:</strong>{" "}
                          <code>K_i &lt; 60%</code> of story above OR <code>&lt; 70%</code> of avg of 3 stories above (prohibited in Zone 4).
                        </div>
                      </div>
                    </details>
                  );
                })()}
                <div className="sizing-table-wrap">
                  <table className="sizing-table">
                    <thead>
                      <tr>
                        <th scope="col">Story</th>
                        <th scope="col">h (m)</th>
                        <th scope="col">&Delta;s X / Z (mm)</th>
                        <th scope="col">&Delta;M X / Z (mm)</th>
                        <th scope="col">Allow (mm)</th>
                        <th scope="col">Ratio X / Z</th>
                        <th scope="col">Drift Bar</th>
                        <th scope="col">Stiffness Kx / Kz (kN/m)</th>
                        <th scope="col">Ki / K_above</th>
                        <th scope="col">Soft?</th>
                        <th scope="col">Status</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {[...(ad?.story_drifts || [])].reverse().map((d) => {
                        const maxR = Math.max(d.drift_ratio_x, d.drift_ratio_z);
                        const pk = `drift-${d.floor_level}`;
                        const meta = driftStiffnessByFloor[d.floor_level] || {
                          severity: d.soft_story_flag ? "soft" : "na",
                          ratioAboveX: null,
                          ratioAboveZ: null,
                          tooltip: "",
                        };
                        const kx = Number(d.stiffness_x_kn_m || 0);
                        const kz = Number(d.stiffness_z_kn_m || 0);
                        const hasK = kx > 0 || kz > 0;
                        const hasRatio = meta.ratioAboveX !== null || meta.ratioAboveZ !== null;
                        const fmtRatio = (r) => (r === null ? "—" : `${Math.round(r * 100)}%`);
                        return (
                          <tr key={d.floor_level}>
                            <td>
                              <b>{d.floor_level}</b>
                            </td>
                            <td>{d.story_height_m.toFixed(2)}</td>
                            <td>
                              {d.delta_s_x_mm.toFixed(2)} / {d.delta_s_z_mm.toFixed(2)}
                            </td>
                            <td>
                              {d.delta_m_x_mm.toFixed(1)} / {d.delta_m_z_mm.toFixed(1)}
                            </td>
                            <td>{d.allowable_drift_mm.toFixed(1)}</td>
                            <td>
                              <b>{d.drift_ratio_x.toFixed(2)}</b> /{" "}
                              <b>{d.drift_ratio_z.toFixed(2)}</b>
                            </td>
                            <td className="loads-bar-cell">
                              <div className="loads-bar-track">
                                <div
                                  className="loads-bar-fill"
                                  style={{
                                    width: `${Math.min(100, maxR * 100)}%`,
                                    background: dcrColor(maxR, d.status),
                                  }}
                                />
                              </div>
                            </td>
                            <td>
                              {hasK
                                ? `${Math.round(kx).toLocaleString()} / ${Math.round(kz).toLocaleString()}`
                                : "—"}
                            </td>
                            <td title={meta.tooltip}>
                              {hasRatio
                                ? `${fmtRatio(meta.ratioAboveX)} / ${fmtRatio(meta.ratioAboveZ)}`
                                : "—"}
                            </td>
                            <td>
                              {meta.severity === "extreme" ? (
                                <span className="design-status-pill fail" title={meta.tooltip}>
                                  EXTREME
                                </span>
                              ) : meta.severity === "soft" ? (
                                <span className="design-status-pill warn" title={meta.tooltip}>
                                  SOFT
                                </span>
                              ) : meta.severity === "ok" ? (
                                <span className="design-status-pill pass" title={meta.tooltip}>
                                  OK
                                </span>
                              ) : (
                                <span title={meta.tooltip}>—</span>
                              )}
                            </td>
                            <td>
                              <span
                                className={`design-status-pill ${
                                  d.status === "PASS" ? "pass" : "fail"
                                }`}
                              >
                                {d.status}
                              </span>
                            </td>
                            <td>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handlePinToObo(
                                    pk,
                                    `Story Drift — ${d.floor_level}`,
                                    `h=${d.story_height_m.toFixed(2)}m · ΔM X/Z=${d.delta_m_x_mm.toFixed(1)}/${d.delta_m_z_mm.toFixed(1)}mm (Allow ${d.allowable_drift_mm.toFixed(1)}mm) · Ratio ${d.drift_ratio_x.toFixed(2)}/${d.drift_ratio_z.toFixed(2)} · ${d.status}`,
                                    {
                                      title: `Story Drift — ${d.floor_level}`,
                                      subtitle: `Elevation ${d.elevation_m.toFixed(2)} m · Story Height ${d.story_height_m.toFixed(2)} m`,
                                      status: d.status,
                                      rows: [
                                        ["Elastic Δs X / Z", `${d.delta_s_x_mm.toFixed(2)} / ${d.delta_s_z_mm.toFixed(2)} mm`],
                                        ["Inelastic ΔM X / Z", `${d.delta_m_x_mm.toFixed(1)} / ${d.delta_m_z_mm.toFixed(1)} mm`],
                                        ["Allowable Drift", `${d.allowable_drift_mm.toFixed(1)} mm`],
                                        ["Drift Ratio X / Z", `${d.drift_ratio_x.toFixed(2)} / ${d.drift_ratio_z.toFixed(2)}`],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === pk ? "..." : "Pin"}
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                      {!(ad?.story_drifts || []).length && (
                        <tr>
                          <td colSpan={12} className="loads-empty">
                            Run Analysis &amp; RC Design or upload a STAAD .anl file to inspect
                            story drifts.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>Support Reactions Envelope (ASD Service &amp; LRFD Factored)</strong>
                    <small>Negative Min ASD Fy indicates net uplift.</small>
                  </div>
                </div>
                <div className="sizing-table-wrap">
                  <table className="sizing-table">
                    <thead>
                      <tr>
                        <th scope="col">Node</th>
                        <th scope="col">Grid / Floor</th>
                        <th scope="col">Max ASD Fy (kN)</th>
                        <th scope="col">Min ASD Fy (kN)</th>
                        <th scope="col">Max LRFD Pu (kN)</th>
                        <th scope="col">Max Mux / Muz (kNm)</th>
                        <th scope="col">Max V (kN)</th>
                        <th scope="col">Governing LRFD</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ad?.support_reactions || []).map((r) => {
                        const pk = `rxn-${r.node_id}`;
                        return (
                          <tr key={r.node_id}>
                            <td>
                              <code>N{r.node_id}</code>
                            </td>
                            <td>
                              {r.grid_ref || "—"} · {r.floor_level}
                            </td>
                            <td>
                              <b>{r.max_asd_fy_kn.toFixed(1)}</b>
                            </td>
                            <td style={{ color: r.min_asd_fy_kn < 0 ? "#fca5a5" : undefined }}>
                              {r.min_asd_fy_kn.toFixed(1)}
                            </td>
                            <td>
                              <b>{r.max_lrfd_pu_kn.toFixed(1)}</b>
                            </td>
                            <td>
                              {r.max_lrfd_mux_knm.toFixed(1)} / {r.max_lrfd_muz_knm.toFixed(1)}
                            </td>
                            <td>{r.max_lrfd_v_kn.toFixed(1)}</td>
                            <td>
                              <small>{r.governing_lrfd_combo}</small>
                            </td>
                            <td>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handlePinToObo(
                                    pk,
                                    `Support Reaction — Node N${r.node_id} (${r.grid_ref || r.floor_level})`,
                                    `Max ASD Fy ${r.max_asd_fy_kn.toFixed(1)} kN · Max LRFD Pu ${r.max_lrfd_pu_kn.toFixed(1)} kN · Mux/Muz ${r.max_lrfd_mux_knm.toFixed(1)}/${r.max_lrfd_muz_knm.toFixed(1)} kNm`,
                                    {
                                      title: `Support Reaction — Node N${r.node_id}`,
                                      subtitle: `${r.grid_ref || "Support"} · ${r.floor_level} · ${r.governing_lrfd_combo}`,
                                      status: r.min_asd_fy_kn < 0 ? "UPLIFT" : "PASS",
                                      rows: [
                                        ["ASD Fy Max / Min", `${r.max_asd_fy_kn.toFixed(1)} / ${r.min_asd_fy_kn.toFixed(1)} kN`],
                                        ["LRFD Pu Max", `${r.max_lrfd_pu_kn.toFixed(1)} kN`],
                                        ["LRFD Mux / Muz", `${r.max_lrfd_mux_knm.toFixed(1)} / ${r.max_lrfd_muz_knm.toFixed(1)} kNm`],
                                        ["LRFD Max Shear V", `${r.max_lrfd_v_kn.toFixed(1)} kN`],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === pk ? "..." : "Pin"}
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* TAB 3: BEAM DESIGN SCHEDULE */}
          {activeTab === "beams" && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>RC Beam Reinforcement Schedule (NSCP 2015 / ACI 318)</strong>
                  <small>Flexural reinforcement &amp; SMRF 2-leg closed stirrups.</small>
                </div>
                <div className="geom-floor-tabs">
                  <select
                    className="loads-search"
                    aria-label="Filter beam schedule by floor"
                    value={beamFloor}
                    onChange={(e) => setBeamFloor(e.target.value)}
                  >
                    <option value="ALL">All Floors</option>
                    {floorOptions.map((lv) => (
                      <option key={lv} value={lv}>
                        {lv}
                      </option>
                    ))}
                  </select>
                  <select
                    className="loads-search"
                    aria-label="Filter beam schedule by section"
                    value={beamSection}
                    onChange={(e) => setBeamSection(e.target.value)}
                  >
                    <option value="ALL">All Sections</option>
                    {beamSections.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  <select
                    className="loads-search"
                    aria-label="Filter beam schedule by status"
                    value={beamStatus}
                    onChange={(e) => setBeamStatus(e.target.value)}
                  >
                    <option value="ALL">All Status</option>
                    <option value="PASS">PASS</option>
                    <option value="FAIL">FAIL</option>
                  </select>
                </div>
              </div>
              <div className="sizing-table-wrap">
                <table className="sizing-table">
                  <thead>
                    <tr>
                      <th scope="col">Member</th>
                      <th scope="col">Section</th>
                      <th scope="col">Floor</th>
                      <th scope="col">Mu(- / + / -) kNm</th>
                      <th scope="col">Vu (kN)</th>
                      <th scope="col">Top Start</th>
                      <th scope="col">Bot Mid</th>
                      <th scope="col">Top End</th>
                      <th scope="col">Stirrups (Supp / Mid)</th>
                      <th scope="col">DCR</th>
                      <th scope="col">Status</th>
                      <th scope="col">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredBeams.map((b) => {
                      const pk = `beam-${b.member_id}`;
                      return (
                        <tr
                          key={b.member_id}
                          tabIndex={0}
                          style={{
                            cursor: "pointer",
                            background:
                              studioSelection?.type === "beam" && studioSelection?.id === b.member_id
                                ? "rgba(56,189,248,0.12)"
                                : undefined,
                          }}
                          onClick={() => {
                            setSelectedMemberId(b.member_id);
                            setStudioSelection({ type: "beam", id: b.member_id });
                          }}
                          onKeyDown={(e) =>
                            handleInteractiveKeyDown(e, () => {
                              setSelectedMemberId(b.member_id);
                              setStudioSelection({ type: "beam", id: b.member_id });
                            })
                          }
                        >
                          <td>
                            <code>M{b.member_id}</code>
                          </td>
                          <td>
                            <b>{b.section_id}</b> ({b.width_mm}×{b.depth_mm})
                          </td>
                          <td>{b.floor_level}</td>
                          <td>
                            {b.mu_neg_start_knm.toFixed(1)} / {b.mu_pos_mid_knm.toFixed(1)} /{" "}
                            {b.mu_neg_end_knm.toFixed(1)}
                          </td>
                          <td>{b.vu_max_kn.toFixed(1)}</td>
                          <td title={b.bars_top_start_spec ? `Clear spacing ${b.bars_top_start_spec.clear_spacing_mm} mm (min ${b.bars_top_start_spec.min_clear_spacing_mm} mm)` : undefined}>
                            <b>{b.bars_top_start}</b>
                          </td>
                          <td title={b.bars_bot_mid_spec ? `Clear spacing ${b.bars_bot_mid_spec.clear_spacing_mm} mm (min ${b.bars_bot_mid_spec.min_clear_spacing_mm} mm)` : undefined}>
                            <b>{b.bars_bot_mid}</b>
                          </td>
                          <td title={b.bars_top_end_spec ? `Clear spacing ${b.bars_top_end_spec.clear_spacing_mm} mm (min ${b.bars_top_end_spec.min_clear_spacing_mm} mm)` : undefined}>
                            <b>{b.bars_top_end}</b>
                          </td>
                          <td>
                            <small>
                              {b.stirrups_support} | {b.stirrups_midspan}
                            </small>
                          </td>
                          <td style={{ color: dcrColor(b.governing_dcr, b.status) }}>
                            <b>{b.governing_dcr.toFixed(2)}</b>
                          </td>
                          <td>
                            <span
                              className={`design-status-pill ${b.status === "PASS" ? "pass" : "fail"}`}
                            >
                              {b.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("beam", b.member_id);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handlePinToObo(
                                    pk,
                                    `Beam M${b.member_id} (${b.section_id} · ${b.floor_level})`,
                                    `${b.width_mm}×${b.depth_mm}mm · Mu(-/+/-) ${b.mu_neg_start_knm.toFixed(1)}/${b.mu_pos_mid_knm.toFixed(1)}/${b.mu_neg_end_knm.toFixed(1)} kNm · Vu ${b.vu_max_kn.toFixed(1)} kN · Top ${b.bars_top_start} / Bot ${b.bars_bot_mid} · DCR ${b.governing_dcr.toFixed(2)}`,
                                    {
                                      title: `Beam M${b.member_id} · ${b.section_id}`,
                                      subtitle: `${b.floor_level} · ${b.width_mm} × ${b.depth_mm} mm · DCR ${b.governing_dcr.toFixed(2)}`,
                                      status: b.status,
                                      rows: [
                                        ["Mu (-Start / +Mid / -End)", `${b.mu_neg_start_knm.toFixed(1)} / ${b.mu_pos_mid_knm.toFixed(1)} / ${b.mu_neg_end_knm.toFixed(1)} kNm`],
                                        ["Vu Max", `${b.vu_max_kn.toFixed(1)} kN`],
                                        ["Top Bars (Start / End)", `${b.bars_top_start} / ${b.bars_top_end}`],
                                        ["Bottom Bars (Mid)", b.bars_bot_mid],
                                        ["Stirrups (Supp / Mid)", `${b.stirrups_support} | ${b.stirrups_midspan}`],
                                        ["Governing DCR", b.governing_dcr.toFixed(2)],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === pk ? "..." : "Pin to OBO"}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                    {filteredBeams.length === 0 && (
                      <tr>
                        <td colSpan={12} className="loads-empty">
                          No beam design rows match the current filter.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 4: COLUMN DESIGN SCHEDULE */}
          {activeTab === "columns" && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>RC Column Schedule (Biaxial P-M Interaction &amp; SMRF Confinement)</strong>
                  <small>Checked across all LRFD combinations.</small>
                </div>
                <div className="geom-floor-tabs">
                  <select
                    className="loads-search"
                    aria-label="Filter column schedule by floor"
                    value={colFloor}
                    onChange={(e) => setColFloor(e.target.value)}
                  >
                    <option value="ALL">All Floors</option>
                    {floorOptions.map((lv) => (
                      <option key={lv} value={lv}>
                        {lv}
                      </option>
                    ))}
                  </select>
                  <select
                    className="loads-search"
                    aria-label="Filter column schedule by section"
                    value={colSection}
                    onChange={(e) => setColSection(e.target.value)}
                  >
                    <option value="ALL">All Sections</option>
                    {colSections.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  <select
                    className="loads-search"
                    aria-label="Filter column schedule by status"
                    value={colStatus}
                    onChange={(e) => setColStatus(e.target.value)}
                  >
                    <option value="ALL">All Status</option>
                    <option value="PASS">PASS</option>
                    <option value="FAIL">FAIL</option>
                  </select>
                </div>
              </div>
              <div className="sizing-table-wrap">
                <table className="sizing-table">
                  <thead>
                    <tr>
                      <th scope="col">Member</th>
                      <th scope="col">Section</th>
                      <th scope="col">Floor</th>
                      <th scope="col">Pu Max (kN)</th>
                      <th scope="col">Mux / Muy (kNm)</th>
                      <th scope="col">Main Bars</th>
                      <th scope="col">&rho; (%)</th>
                      <th scope="col">Ties (Conf / Mid)</th>
                      <th scope="col">P-M DCR</th>
                      <th scope="col">Status</th>
                      <th scope="col">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredCols.map((c) => {
                      const pk = `col-${c.member_id}`;
                      return (
                        <tr
                          key={c.member_id}
                          tabIndex={0}
                          style={{
                            cursor: "pointer",
                            background:
                              studioSelection?.type === "column" && studioSelection?.id === c.member_id
                                ? "rgba(56,189,248,0.12)"
                                : undefined,
                          }}
                          onClick={() => {
                            setSelectedMemberId(c.member_id);
                            setStudioSelection({ type: "column", id: c.member_id });
                          }}
                          onKeyDown={(e) =>
                            handleInteractiveKeyDown(e, () => {
                              setSelectedMemberId(c.member_id);
                              setStudioSelection({ type: "column", id: c.member_id });
                            })
                          }
                        >
                          <td>
                            <code>M{c.member_id}</code>
                          </td>
                          <td>
                            <b>{c.section_id}</b> ({c.width_mm}×{c.depth_mm})
                          </td>
                          <td>{c.floor_level}</td>
                          <td>{c.pu_max_kn.toFixed(1)}</td>
                          <td>
                            {c.mux_max_knm.toFixed(1)} / {c.muy_max_knm.toFixed(1)}
                          </td>
                          <td title={c.main_bars_spec ? `Clear spacing ${c.main_bars_spec.clear_spacing_mm} mm (min ${c.main_bars_spec.min_clear_spacing_mm} mm)` : undefined}>
                            <b>{c.main_bars}</b>
                          </td>
                          <td>{(c.rho_provided * 100).toFixed(2)}%</td>
                          <td>
                            <small>
                              {c.ties_confined} | {c.ties_mid}
                            </small>
                          </td>
                          <td style={{ color: dcrColor(c.governing_dcr, c.status) }}>
                            <b>{c.pm_dcr.toFixed(2)}</b>
                          </td>
                          <td>
                            <span
                              className={`design-status-pill ${c.status === "PASS" ? "pass" : "fail"}`}
                            >
                              {c.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("column", c.member_id);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handlePinToObo(
                                    pk,
                                    `Column M${c.member_id} (${c.section_id} · ${c.floor_level})`,
                                    `${c.width_mm}×${c.depth_mm}mm · Pu ${c.pu_max_kn.toFixed(1)} kN · Mux/Muy ${c.mux_max_knm.toFixed(1)}/${c.muy_max_knm.toFixed(1)} kNm · ${c.main_bars} · DCR ${c.governing_dcr.toFixed(2)}`,
                                    {
                                      title: `Column M${c.member_id} · ${c.section_id}`,
                                      subtitle: `${c.floor_level} · ${c.width_mm} × ${c.depth_mm} mm · P-M DCR ${c.pm_dcr.toFixed(2)}`,
                                      status: c.status,
                                      rows: [
                                        ["Pu Max", `${c.pu_max_kn.toFixed(1)} kN`],
                                        ["Mux / Muy", `${c.mux_max_knm.toFixed(1)} / ${c.muy_max_knm.toFixed(1)} kNm`],
                                        ["Main Longitudinal Bars", `${c.main_bars} (ρ=${(c.rho_provided * 100).toFixed(2)}%)`],
                                        ["Ties (Conf / Mid)", `${c.ties_confined} | ${c.ties_mid}`],
                                        ["Governing DCR", c.governing_dcr.toFixed(2)],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === pk ? "..." : "Pin to OBO"}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                    {filteredCols.length === 0 && (
                      <tr>
                        <td colSpan={11} className="loads-empty">
                          No column design rows match the current filter.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 5: FOOTING SCHEDULE */}
          {activeTab === "footings" && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>Isolated Footing Schedule (Bearing, One-Way &amp; Punching Shear)</strong>
                  <small>
                    Grouped by identical B &times; L &times; t dimensions (qa ={" "}
                    {params.soil_bearing_qa_kpa} kPa).
                  </small>
                </div>
              </div>
              <div className="sizing-table-wrap">
                <table className="sizing-table">
                  <thead>
                    <tr>
                      <th scope="col">Tag</th>
                      <th scope="col">Node / Grid</th>
                      <th scope="col">Base Elev</th>
                      <th scope="col">P_serv (kN)</th>
                      <th scope="col">B &times; L &times; t</th>
                      <th scope="col">q_act / q_all (kPa)</th>
                      <th scope="col">Punching DCR</th>
                      <th scope="col">Bottom Bars</th>
                      <th scope="col">Status</th>
                      <th scope="col">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(ad?.footing_designs || []).map((f) => {
                      const pk = `ftg-${f.node_id}`;
                      return (
                        <tr
                          key={f.node_id}
                          tabIndex={0}
                          style={{
                            cursor: "pointer",
                            background:
                              studioSelection?.type === "footing" && studioSelection?.id === f.node_id
                                ? "rgba(56,189,248,0.12)"
                                : undefined,
                          }}
                          onClick={() => setStudioSelection({ type: "footing", id: f.node_id })}
                          onKeyDown={(e) =>
                            handleInteractiveKeyDown(e, () =>
                              setStudioSelection({ type: "footing", id: f.node_id })
                            )
                          }
                        >
                          <td>
                            <b>{f.footing_tag}</b>
                          </td>
                          <td>
                            <code>N{f.node_id}</code> {f.grid_ref ? `(${f.grid_ref})` : ""}
                          </td>
                          <td>{f.base_elevation_m.toFixed(2)} m</td>
                          <td>{f.p_service_kn.toFixed(1)}</td>
                          <td>
                            <b>
                              {f.b_m.toFixed(2)} &times; {f.l_m.toFixed(2)} m &times;{" "}
                              {f.thickness_mm.toFixed(0)} mm
                            </b>
                          </td>
                          <td>
                            {f.q_actual_kpa.toFixed(1)} / {f.q_allow_kpa.toFixed(0)}
                          </td>
                          <td style={{ color: dcrColor(f.punching_shear_dcr, f.status) }}>
                            <b>{f.punching_shear_dcr.toFixed(2)}</b>
                          </td>
                          <td>
                            <b>{f.bottom_bars_x}</b>
                          </td>
                          <td>
                            <span
                              className={`design-status-pill ${f.status === "PASS" ? "pass" : "fail"}`}
                            >
                              {f.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("footing", `N${f.node_id}`);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handlePinToObo(
                                    pk,
                                    `Footing ${f.footing_tag} (N${f.node_id})`,
                                    `${f.b_m.toFixed(2)}×${f.l_m.toFixed(2)}m × ${f.thickness_mm.toFixed(0)}mm · Bars ${f.bottom_bars_x} · Bearing DCR ${f.bearing_dcr.toFixed(2)} · Punching DCR ${f.punching_shear_dcr.toFixed(2)}`,
                                    {
                                      title: `Isolated Footing ${f.footing_tag} (N${f.node_id})`,
                                      subtitle: `${f.grid_ref || "Support"} · Elev ${f.base_elevation_m.toFixed(2)} m`,
                                      status: f.status,
                                      rows: [
                                        ["Dimensions B × L × t", `${f.b_m.toFixed(2)} × ${f.l_m.toFixed(2)} m × ${f.thickness_mm.toFixed(0)} mm`],
                                        ["Soil Bearing q_act / q_all", `${f.q_actual_kpa.toFixed(1)} / ${f.q_allow_kpa.toFixed(0)} kPa (DCR ${f.bearing_dcr.toFixed(2)})`],
                                        ["Punching Shear DCR", f.punching_shear_dcr.toFixed(2)],
                                        ["Bottom Rebar (X / Z)", `${f.bottom_bars_x} / ${f.bottom_bars_z}`],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === pk ? "..." : "Pin to OBO"}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                    {(ad?.combined_footing_designs || []).map((cf) => {
                      const pk = `cftg-${cf.combined_id}`;
                      return (
                        <tr key={`cf-${cf.combined_id}`}>
                          <td><b>{cf.combined_id}</b></td>
                          <td>Combined ({(cf.node_ids || []).map((n) => `N${n}`).join(", ")})</td>
                          <td>—</td>
                          <td>{Number(cf.total_ps_kn || 0).toFixed(1)}</td>
                          <td><b>{cf.length_l_m.toFixed(2)} × {cf.width_b_m.toFixed(2)} m × {cf.thickness_mm.toFixed(0)} mm</b></td>
                          <td>{Number(cf.q_max_kpa || 0).toFixed(1)} / {Number(cf.q_allow_kpa || 0).toFixed(0)}</td>
                          <td><b>{Number(cf.punching_shear_dcr || 0).toFixed(2)}</b></td>
                          <td><b>{cf.bot_long_bars}</b></td>
                          <td>
                            <span className={`design-status-pill ${cf.status === "PASS" ? "pass" : "fail"}`}>
                              {cf.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handlePinToObo(
                                    pk,
                                    `Combined Footing ${cf.combined_id}`,
                                    `${cf.length_l_m.toFixed(2)}×${cf.width_b_m.toFixed(2)}m × ${cf.thickness_mm.toFixed(0)}mm · Top ${cf.top_long_bars} / Bot ${cf.bot_long_bars} · Punching DCR ${Number(cf.punching_shear_dcr || 0).toFixed(2)}`,
                                    {
                                      title: `Combined Footing ${cf.combined_id}`,
                                      subtitle: `Nodes ${(cf.node_ids || cf.merged_node_ids || []).map((n) => `N${n}`).join(", ")}`,
                                      status: cf.status,
                                      rows: [
                                        ["Dimensions L × B × t", `${cf.length_l_m.toFixed(2)} × ${cf.width_b_m.toFixed(2)} m × ${cf.thickness_mm.toFixed(0)} mm`],
                                        ["Top / Bottom Bars", `${cf.top_long_bars} / ${cf.bot_long_bars}`],
                                        ["Bearing / Punching DCR", `${Number(cf.bearing_dcr || 0).toFixed(2)} / ${Number(cf.punching_shear_dcr || 0).toFixed(2)}`],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === pk ? "..." : "Pin to OBO"}
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly}
                                style={{ borderColor: "#f87171", color: "#fca5a5" }}
                                title={`Unmerge ${cf.combined_id} back into isolated footings`}
                                onClick={async (e) => {
                                  e.stopPropagation();
                                  setBusy(true);
                                  setError("");
                                  try {
                                    const updated = await apiJson(
                                      `/api/projects/${pid}/design/merge-footings/${encodeURIComponent(cf.combined_id)}`,
                                      { method: "DELETE" }
                                    );
                                    setFullProject((prev) =>
                                      prev ? { ...prev, analysis_design: updated } : prev
                                    );
                                    setNotice(`Unmerged ${cf.combined_id} back into isolated footings.`);
                                    if (onUpdated) await onUpdated();
                                  } catch (err) {
                                    setError(err.message);
                                  } finally {
                                    setBusy(false);
                                  }
                                }}
                              >
                                Unmerge
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                    {ad?.mat_foundation_design && (() => {
                      const mf = ad.mat_foundation_design;
                      const pk = `mat-${mf.mat_id}`;
                      return (
                        <tr key={`mat-${mf.mat_id}`}>
                          <td><b>{mf.mat_id}</b></td>
                          <td>Mat / Raft Foundation</td>
                          <td>{Number(mf.y_m || 0).toFixed(2)} m</td>
                          <td>{Number(mf.total_ps_kn || 0).toFixed(1)}</td>
                          <td><b>{mf.width_bx_m.toFixed(2)} × {mf.length_lz_m.toFixed(2)} m × {mf.thickness_mm.toFixed(0)} mm</b></td>
                          <td>{mf.q_max_kpa.toFixed(1)} / {mf.q_net_allow_kpa.toFixed(0)}</td>
                          <td><b>{mf.max_punching_dcr.toFixed(2)}</b></td>
                          <td><b>{mf.bot_bars_x}</b></td>
                          <td>
                            <span className={`design-status-pill ${mf.status === "PASS" ? "pass" : "fail"}`}>
                              {mf.status}
                            </span>
                          </td>
                          <td>
                            <button
                              type="button"
                              className="secondary mini"
                              disabled={busy || isReadOnly || Boolean(pinningKey)}
                              onClick={(e) => {
                                e.stopPropagation();
                                handlePinToObo(
                                  pk,
                                  `Mat Foundation ${mf.mat_id}`,
                                  `${mf.width_bx_m.toFixed(2)}×${mf.length_lz_m.toFixed(2)}m × ${mf.thickness_mm.toFixed(0)}mm · Bearing DCR ${mf.bearing_dcr.toFixed(2)} · Punching DCR ${mf.max_punching_dcr.toFixed(2)}`,
                                  {
                                    title: `Mat / Raft Foundation ${mf.mat_id}`,
                                    subtitle: `Elev ${Number(mf.y_m || 0).toFixed(2)} m`,
                                    status: mf.status,
                                    rows: [
                                      ["Dimensions Bx × Lz × t", `${mf.width_bx_m.toFixed(2)} × ${mf.length_lz_m.toFixed(2)} m × ${mf.thickness_mm.toFixed(0)} mm`],
                                      ["Bearing / Punching DCR", `${mf.bearing_dcr.toFixed(2)} / ${mf.max_punching_dcr.toFixed(2)}`],
                                      ["Top Bars (X / Z)", `${mf.top_bars_x} / ${mf.top_bars_z}`],
                                      ["Bot Bars (X / Z)", `${mf.bot_bars_x} / ${mf.bot_bars_z}`],
                                    ],
                                  }
                                );
                              }}
                            >
                              {pinningKey === pk ? "..." : "Pin to OBO"}
                            </button>
                          </td>
                        </tr>
                      );
                    })()}
                    {!(ad?.footing_designs || []).length &&
                      !(ad?.combined_footing_designs || []).length &&
                      !ad?.mat_foundation_design && (
                      <tr>
                        <td colSpan={10} className="loads-empty">
                          Run Analysis &amp; RC Design to generate isolated footing sizing.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 6: SMRF JOINTS (SCWB & JOINT SHEAR) */}
          {activeTab === "smrf" && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>NSCP Sec. 418 SMRF Beam-Column Joint &amp; SCWB Verification</strong>
                  <small>
                    Strong-Column/Weak-Beam (&Sigma;Mnc / &Sigma;Mnb &ge; 1.20, Sec. 418.7.3) &amp;
                    Horizontal Joint Shear (Vu &le; &phi;Vn, Sec. 418.8.4) · {kpis.jointPass}/
                    {kpis.jointTotal} PASS
                  </small>
                </div>
              </div>
              <div className="sizing-table-wrap">
                <table className="sizing-table">
                  <thead>
                    <tr>
                      <th scope="col">Node</th>
                      <th scope="col">Level</th>
                      <th scope="col">Grid</th>
                      <th scope="col">Sum Mnc (kN·m)</th>
                      <th scope="col">Sum Mnb (kN·m)</th>
                      <th scope="col">SCWB Ratio &ge; 1.20</th>
                      <th scope="col">Joint Shear DCR</th>
                      <th scope="col">Status</th>
                      <th scope="col">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(ad?.smrf_joint_checks || []).map((j) => {
                      const bothPass = j.scwb_status === "PASS" && j.joint_shear_status === "PASS";
                      const pk = `smrf-${j.joint_node_id}`;
                      return (
                        <tr
                          key={j.joint_node_id}
                          tabIndex={0}
                          style={{
                            cursor: "pointer",
                            background:
                              studioSelection?.type === "joint" && studioSelection?.id === j.joint_node_id
                                ? "rgba(56,189,248,0.12)"
                                : undefined,
                          }}
                          onClick={() => setStudioSelection({ type: "joint", id: j.joint_node_id })}
                          onKeyDown={(e) =>
                            handleInteractiveKeyDown(e, () =>
                              setStudioSelection({ type: "joint", id: j.joint_node_id })
                            )
                          }
                        >
                          <td>
                            <code>N{j.joint_node_id}</code>
                          </td>
                          <td>{j.floor_level}</td>
                          <td>{j.grid_ref || "—"}</td>
                          <td>{j.sum_mnc_knm.toFixed(1)}</td>
                          <td>{j.sum_mnb_knm.toFixed(1)}</td>
                          <td
                            style={{
                              color: j.scwb_status === "PASS" ? "#6ee7b7" : undefined,
                            }}
                          >
                            {j.scwb_status === "PASS" ? (
                              <b>{j.scwb_ratio.toFixed(2)}</b>
                            ) : (
                              <span className="design-status-pill fail">
                                {j.scwb_ratio.toFixed(2)}
                              </span>
                            )}
                          </td>
                          <td
                            style={{
                              color: dcrColor(j.joint_shear_dcr, j.joint_shear_status),
                            }}
                            title={`Vu = ${j.joint_shear_vu_kn.toFixed(1)} kN / phi Vn = ${j.joint_shear_phi_vn_kn.toFixed(1)} kN`}
                          >
                            <b>{j.joint_shear_dcr.toFixed(2)}</b>
                          </td>
                          <td>
                            <span
                              className={`design-status-pill ${bothPass ? "pass" : "fail"}`}
                            >
                              {bothPass ? "PASS" : "FAIL"}
                            </span>
                          </td>
                          <td>
                            <button
                              type="button"
                              className="secondary mini"
                              disabled={busy || isReadOnly || Boolean(pinningKey)}
                              onClick={(e) => {
                                e.stopPropagation();
                                handlePinToObo(
                                  pk,
                                  `SMRF Joint N${j.joint_node_id} (${j.floor_level} · ${j.grid_ref || "Joint"})`,
                                  `ΣMnc=${j.sum_mnc_knm.toFixed(1)} / ΣMnb=${j.sum_mnb_knm.toFixed(1)} kNm · SCWB=${j.scwb_ratio.toFixed(2)} (${j.scwb_status}) · Joint Shear DCR=${j.joint_shear_dcr.toFixed(2)} (${j.joint_shear_status})`,
                                  {
                                    title: `SMRF Beam-Column Joint N${j.joint_node_id}`,
                                    subtitle: `${j.floor_level} · Grid ${j.grid_ref || "—"} · NSCP Sec. 418`,
                                    status: bothPass ? "PASS" : "FAIL",
                                    rows: [
                                      ["ΣMnc / ΣMnb", `${j.sum_mnc_knm.toFixed(1)} / ${j.sum_mnb_knm.toFixed(1)} kNm`],
                                      ["SCWB Ratio (>= 1.20)", `${j.scwb_ratio.toFixed(2)} (${j.scwb_status})`],
                                      ["Joint Shear DCR", `${j.joint_shear_dcr.toFixed(2)} (${j.joint_shear_status})`],
                                      ["Joint Vu / φVn", `${j.joint_shear_vu_kn.toFixed(1)} / ${j.joint_shear_phi_vn_kn.toFixed(1)} kN`],
                                    ],
                                  }
                                );
                              }}
                            >
                              {pinningKey === pk ? "..." : "Pin to OBO"}
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                    {!(ad?.smrf_joint_checks || []).length && (
                      <tr>
                        <td colSpan={9} className="loads-empty">
                          Run Analysis &amp; RC Design to evaluate elevated SMRF beam-column joints.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 7: SLABS & STAIRS */}
          {activeTab === "slabs" && (
            <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>2-Way / 1-Way RC Slab Schedule (ACI 318 Coefficient Method)</strong>
                    <small>Auto-generated for all active slab panels on every Module 06 run.</small>
                  </div>
                </div>
                <div className="sizing-table-wrap">
                  <table className="sizing-table">
                    <thead>
                      <tr>
                        <th scope="col">Panel</th>
                        <th scope="col">Floor</th>
                        <th scope="col">Lx × Ly (m)</th>
                        <th scope="col">t (mm)</th>
                        <th scope="col">Short Cont (-)</th>
                        <th scope="col">Short Disc (-)</th>
                        <th scope="col">Short Pos (+)</th>
                        <th scope="col">Long Neg (-)</th>
                        <th scope="col">Long Pos (+)</th>
                        <th scope="col">Status</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ad?.slab_designs || []).map((s) => {
                        const isSel =
                          studioSelection?.type === "slab" &&
                          studioSelection.id === s.panel_id &&
                          studioSelection.floor_level === s.floor_level;
                        const selectSlab = () => {
                          setStudioSelection({
                            type: "slab",
                            id: s.panel_id,
                            floor_level: s.floor_level,
                          });
                          setActiveTab("util3d");
                        };
                        return (
                          <tr
                            key={`${s.floor_level}-${s.panel_id}`}
                            tabIndex={0}
                            className={isSel ? "selected" : ""}
                            style={{ cursor: "pointer" }}
                            onClick={selectSlab}
                            onKeyDown={(e) => handleInteractiveKeyDown(e, selectSlab)}
                          >
                            <td><b>{s.panel_id}</b></td>
                            <td>{s.floor_level}</td>
                            <td>{s.lx_m.toFixed(2)} × {s.ly_m.toFixed(2)}</td>
                            <td>{s.thickness_mm.toFixed(0)}</td>
                            <td>{s.short_span_cont_neg}</td>
                            <td>{s.short_span_disc_neg}</td>
                            <td><b>{s.short_span_pos}</b></td>
                            <td>{s.long_span_neg}</td>
                            <td>{s.long_span_pos}</td>
                            <td>
                              <span className={`design-status-pill ${s.status === "PASS" ? "pass" : "fail"}`}>
                                {s.status}
                              </span>
                            </td>
                            <td>
                              <div style={{ display: "inline-flex", gap: 4 }}>
                                <button
                                  type="button"
                                  className="secondary mini"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    selectSlab();
                                  }}
                                >
                                  Preview
                                </button>
                                <button
                                  type="button"
                                  className="secondary mini"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    openCalcTrace("slab", `${s.floor_level}::${s.panel_id}`);
                                  }}
                                >
                                  Calc Trace
                                </button>
                                <button
                                  type="button"
                                  className="secondary mini"
                                  disabled={busy || isReadOnly || Boolean(pinningKey)}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    const pk = `slab-${s.floor_level}-${s.panel_id}`;
                                    handlePinToObo(
                                      pk,
                                      `Slab ${s.panel_id} (${s.floor_level})`,
                                      `${s.lx_m.toFixed(2)}×${s.ly_m.toFixed(2)}m · t=${s.thickness_mm.toFixed(0)}mm · Short(+) ${s.short_span_pos} · Long(+) ${s.long_span_pos} · ${s.status}`,
                                      {
                                        title: `RC Slab Panel ${s.panel_id} (${s.floor_level})`,
                                        subtitle: `Lx × Ly = ${s.lx_m.toFixed(2)} × ${s.ly_m.toFixed(2)} m · Thickness t = ${s.thickness_mm.toFixed(0)} mm`,
                                        status: s.status,
                                        rows: [
                                          ["Short Cont (-)", s.short_span_cont_neg],
                                          ["Short Disc (-)", s.short_span_disc_neg],
                                          ["Short Pos (+)", s.short_span_pos],
                                          ["Long Neg (-)", s.long_span_neg],
                                          ["Long Pos (+)", s.long_span_pos],
                                          ["Status", s.status],
                                        ],
                                      }
                                    );
                                  }}
                                >
                                  {pinningKey === `slab-${s.floor_level}-${s.panel_id}` ? "..." : "Pin to OBO"}
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                      {!(ad?.slab_designs || []).length && (
                        <tr>
                          <td colSpan={11} className="loads-empty">
                            Run Analysis &amp; RC Design to auto-generate slab reinforcement schedules.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>Waist-Slab RC Stair Design (NSCP 2015)</strong>
                    <small>Add or update stair flights to design main/distribution rebar &amp; check L/20 deflection.</small>
                  </div>
                </div>
                <div className="geom-toolbar design-param-bar" style={{ margin: "10px 12px" }}>
                  <label className="design-param-field">
                    <span>ID</span>
                    <input value={stairForm.stair_id} onChange={(e) => setStairForm({ ...stairForm, stair_id: e.target.value })} />
                  </label>
                  <label className="design-param-field">
                    <span>Span (m)</span>
                    <input type="number" step="0.1" value={stairForm.flight_span_m} onChange={(e) => setStairForm({ ...stairForm, flight_span_m: parseFloat(e.target.value) || 3.6 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Riser (mm)</span>
                    <input type="number" value={stairForm.riser_mm} onChange={(e) => setStairForm({ ...stairForm, riser_mm: parseFloat(e.target.value) || 175 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Tread (mm)</span>
                    <input type="number" value={stairForm.tread_mm} onChange={(e) => setStairForm({ ...stairForm, tread_mm: parseFloat(e.target.value) || 275 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Waist (mm)</span>
                    <input type="number" step="25" value={stairForm.waist_thickness_mm} onChange={(e) => setStairForm({ ...stairForm, waist_thickness_mm: parseFloat(e.target.value) || 150 })} />
                  </label>
                  <label className="design-param-field">
                    <span>LL (kPa)</span>
                    <input type="number" step="0.2" value={stairForm.live_load_kpa} onChange={(e) => setStairForm({ ...stairForm, live_load_kpa: parseFloat(e.target.value) || 4.8 })} />
                  </label>
                  <button
                    className="secondary"
                    disabled={busy || isReadOnly}
                    onClick={() => postSecondary("stairs", stairForm, `Designed RC stair ${stairForm.stair_id}.`)}
                  >
                    Design Stair
                  </button>
                </div>
                <div className="sizing-table-wrap">
                  <table className="sizing-table">
                    <thead>
                      <tr>
                        <th scope="col">ID</th>
                        <th scope="col">Span (m)</th>
                        <th scope="col">Riser/Tread</th>
                        <th scope="col">Waist (mm)</th>
                        <th scope="col">Mu (kN·m/m)</th>
                        <th scope="col">Main Bars</th>
                        <th scope="col">Dist Bars</th>
                        <th scope="col">Deflection</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ad?.stair_designs || []).map((st) => (
                        <tr key={st.stair_id}>
                          <td><b>{st.stair_id}</b></td>
                          <td>{st.flight_span_m.toFixed(2)}</td>
                          <td>{st.riser_mm.toFixed(0)} / {st.tread_mm.toFixed(0)}</td>
                          <td>{st.waist_thickness_mm.toFixed(0)}</td>
                          <td>{st.mu_knm_per_m.toFixed(2)}</td>
                          <td><b>{st.main_bars}</b></td>
                          <td>{st.dist_bars}</td>
                          <td>
                            <span className={`design-status-pill ${st.deflection_status === "PASS" ? "pass" : "fail"}`}>
                              {st.deflection_status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("roof_truss", t.truss_id);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  const pk = `stair-${st.stair_id}`;
                                  handlePinToObo(
                                    pk,
                                    `RC Stair ${st.stair_id}`,
                                    `Span ${st.flight_span_m.toFixed(2)}m · Waist ${st.waist_thickness_mm.toFixed(0)}mm · Main ${st.main_bars} · Deflection ${st.deflection_status}`,
                                    {
                                      title: `Waist-Slab RC Stair ${st.stair_id}`,
                                      subtitle: `Span ${st.flight_span_m.toFixed(2)} m · Riser/Tread ${st.riser_mm.toFixed(0)}/${st.tread_mm.toFixed(0)} mm`,
                                      status: st.deflection_status,
                                      rows: [
                                        ["Waist Thickness", `${st.waist_thickness_mm.toFixed(0)} mm`],
                                        ["Design Moment Mu", `${st.mu_knm_per_m.toFixed(2)} kN·m/m`],
                                        ["Main Bars", st.main_bars],
                                        ["Distribution Bars", st.dist_bars],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === `stair-${st.stair_id}` ? "..." : "Pin to OBO"}
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly}
                                onClick={() => deleteSecondary(`stairs/${encodeURIComponent(st.stair_id)}`, `Removed stair ${st.stair_id}.`)}
                              >
                                Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* TAB 8: RETAINING WALLS */}
          {activeTab === "retwalls" && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>NSCP Sec. 209 Basement / Cantilever Retaining Walls</strong>
                  <small>Rankine Ka / Jaky K0 + Mononobe-Okabe Kae seismic thrust, stability &amp; RC stem/base rebar.</small>
                </div>
              </div>
              <div className="geom-toolbar design-param-bar" style={{ margin: "10px 12px" }}>
                <label className="design-param-field">
                  <span>Wall ID</span>
                  <input value={rwForm.wall_id} onChange={(e) => setRwForm({ ...rwForm, wall_id: e.target.value })} />
                </label>
                <label className="design-param-field">
                  <span>Height H (m)</span>
                  <input type="number" step="0.1" value={rwForm.retained_height_m} onChange={(e) => setRwForm({ ...rwForm, retained_height_m: parseFloat(e.target.value) || 2.8 })} />
                </label>
                <label className="design-param-field">
                  <span>Length (m)</span>
                  <input type="number" step="0.5" value={rwForm.total_length_m} onChange={(e) => setRwForm({ ...rwForm, total_length_m: parseFloat(e.target.value) || 12.0 })} />
                </label>
                <label className="design-param-field">
                  <span>Stem (mm)</span>
                  <input type="number" step="25" value={rwForm.stem_thickness_mm} onChange={(e) => setRwForm({ ...rwForm, stem_thickness_mm: parseFloat(e.target.value) || 250 })} />
                </label>
                <label className="design-param-field">
                  <span>Base B (m)</span>
                  <input type="number" step="0.1" value={rwForm.base_width_m} onChange={(e) => setRwForm({ ...rwForm, base_width_m: parseFloat(e.target.value) || 1.8 })} />
                </label>
                <label className="design-param-field">
                  <span>Phi (deg)</span>
                  <input type="number" step="1" value={rwForm.friction_angle_deg} onChange={(e) => setRwForm({ ...rwForm, friction_angle_deg: parseFloat(e.target.value) || 30 })} />
                </label>
                <label className="design-param-field">
                  <span>Surcharge (kPa)</span>
                  <input type="number" step="1" value={rwForm.surcharge_kpa} onChange={(e) => setRwForm({ ...rwForm, surcharge_kpa: parseFloat(e.target.value) || 10 })} />
                </label>
                <label className="pdf-check-chip">
                  <input
                    type="checkbox"
                    checked={rwForm.inherit_project_soil_qa}
                    onChange={(e) => {
                      const inherit = e.target.checked;
                      setRwForm((rw) => ({
                        ...rw,
                        inherit_project_soil_qa: inherit,
                        allowable_bearing_kpa: inherit
                          ? (params.soil_bearing_qa_kpa || 150.0)
                          : rw.allowable_bearing_kpa,
                      }));
                    }}
                  />
                  Use Project Soil qa
                </label>
                <label className="design-param-field">
                  <span>Wall qa (kPa)</span>
                  <input
                    type="number"
                    min="25"
                    max="1000"
                    step="10"
                    disabled={rwForm.inherit_project_soil_qa}
                    value={rwForm.inherit_project_soil_qa ? (params.soil_bearing_qa_kpa || 150.0) : rwForm.allowable_bearing_kpa}
                    onChange={(e) => setRwForm({ ...rwForm, allowable_bearing_kpa: parseFloat(e.target.value) || 150.0 })}
                  />
                </label>
                <label className="pdf-check-chip">
                  <input type="checkbox" checked={rwForm.is_restrained_top} onChange={(e) => setRwForm({ ...rwForm, is_restrained_top: e.target.checked })} />
                  Restrained Top
                </label>
                <button
                  className="secondary"
                  disabled={busy || isReadOnly}
                  onClick={() => postSecondary("retaining-walls", rwForm, `Designed retaining wall ${rwForm.wall_id}.`)}
                >
                  Design Wall
                </button>
              </div>
              <div className="sizing-table-wrap">
                <table className="sizing-table">
                  <thead>
                    <tr>
                      <th scope="col">Wall</th>
                      <th scope="col">H × L (m)</th>
                      <th scope="col">Stem t (mm)</th>
                      <th scope="col">Strip Footing (B × tb)</th>
                      <th scope="col">Ka / K0 / Kae</th>
                      <th scope="col">Stem Mu (kN·m/m)</th>
                      <th scope="col">FS OT / Slide</th>
                      <th scope="col">q_toe (kPa)</th>
                      <th scope="col">Stem Vert</th>
                      <th scope="col">Base Bars</th>
                      <th scope="col">Status</th>
                      <th scope="col">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(ad?.retaining_wall_designs || []).map((r) => {
                      const rwi = (ad?.retaining_wall_inputs || []).find((w) => w.wall_id === r.wall_id);
                      const stemMm = Number(rwi?.stem_thickness_mm ?? 250);
                      const baseW = Number(rwi?.base_width_m ?? Math.max(1.2, 0.6 * r.retained_height_m));
                      const toeW = Number(rwi?.toe_width_m ?? baseW * 0.28);
                      const heelW = Math.max(0, baseW - toeW - stemMm / 1000.0);
                      const baseMm = Number(rwi?.base_thickness_mm ?? 300);
                      const isSel =
                        studioSelection?.type === "retaining_wall" &&
                        studioSelection.id === r.wall_id;
                      const selectRw = () => {
                        setStudioSelection({ type: "retaining_wall", id: r.wall_id });
                        setActiveTab("util3d");
                      };
                      return (
                        <tr
                          key={r.wall_id}
                          tabIndex={0}
                          className={isSel ? "selected" : ""}
                          style={{ cursor: "pointer" }}
                          onClick={selectRw}
                          onKeyDown={(e) => handleInteractiveKeyDown(e, selectRw)}
                        >
                          <td>
                            <b>{r.wall_id}</b>
                            {r.floor_level && (
                              <div style={{ fontSize: "10px", opacity: 0.75 }}>
                                {r.floor_level} · {r.backfill_side || "exterior"}
                              </div>
                            )}
                          </td>
                          <td>{r.retained_height_m.toFixed(2)} × {r.total_length_m.toFixed(1)}</td>
                          <td><b>{stemMm.toFixed(0)} mm</b></td>
                          <td>
                            <b>{baseW.toFixed(2)} m × {baseMm.toFixed(0)} mm</b>
                            <div style={{ fontSize: "10px", opacity: 0.78 }}>
                              Toe {toeW.toFixed(2)}m · Heel {heelW.toFixed(2)}m
                            </div>
                          </td>
                          <td>{r.ka.toFixed(2)} / {r.k0.toFixed(2)} / {r.k_ae_seismic.toFixed(2)}</td>
                          <td>{r.stem_mu_knm_per_m.toFixed(1)}</td>
                          <td>{r.fs_overturning.toFixed(2)} / {r.fs_sliding.toFixed(2)}</td>
                          <td>{r.max_toe_bearing_kpa.toFixed(1)}</td>
                          <td><b>{r.stem_vertical_bars}</b></td>
                          <td>{r.base_heel_toe_bars}</td>
                          <td>
                            <span className={`design-status-pill ${r.status === "PASS" ? "pass" : "fail"}`}>
                              {r.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  selectRw();
                                }}
                              >
                                Preview
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("retaining_wall", r.wall_id);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  const pk = `rw-${r.wall_id}`;
                                  handlePinToObo(
                                    pk,
                                    `Retaining Wall ${r.wall_id}${r.floor_level ? ` (${r.floor_level})` : ""}`,
                                    `H=${r.retained_height_m.toFixed(2)}m × L=${r.total_length_m.toFixed(1)}m · Ka/K0/Kae ${r.ka.toFixed(2)}/${r.k0.toFixed(2)}/${r.k_ae_seismic.toFixed(2)} · FS OT/Slide ${r.fs_overturning.toFixed(2)}/${r.fs_sliding.toFixed(2)} · q_toe ${r.max_toe_bearing_kpa.toFixed(1)} kPa · ${r.stem_vertical_bars}`,
                                    {
                                      title: `Retaining Wall ${r.wall_id}`,
                                      subtitle: `${r.floor_level || "Grade"} · H=${r.retained_height_m.toFixed(2)} m × L=${r.total_length_m.toFixed(1)} m`,
                                      status: r.status,
                                      rows: [
                                        ["Ka / K0 / Kae", `${r.ka.toFixed(2)} / ${r.k0.toFixed(2)} / ${r.k_ae_seismic.toFixed(2)}`],
                                        ["Stem Mu / Vu", `${r.stem_mu_knm_per_m.toFixed(1)} kNm/m / ${r.stem_vu_kn_per_m.toFixed(1)} kN/m`],
                                        ["FS Overturning / Sliding", `${r.fs_overturning.toFixed(2)} / ${r.fs_sliding.toFixed(2)}`],
                                        ["Max Toe Bearing q_toe", `${r.max_toe_bearing_kpa.toFixed(1)} kPa`],
                                        ["Stem Vertical Bars", r.stem_vertical_bars],
                                        ["Base Heel/Toe Bars", r.base_heel_toe_bars],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === `rw-${r.wall_id}` ? "..." : "Pin to OBO"}
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  deleteSecondary(
                                    `retaining-walls/${encodeURIComponent(r.wall_id)}`,
                                    `Removed wall ${r.wall_id}.`
                                  );
                                }}
                              >
                                Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 9: ROOF TRUSSES & STRAP FOOTINGS */}
          {activeTab === "trusses" && (
            <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>Steel Roof Truss Design (NSCP Ch. 5 / Double-Angle Catalog)</strong>
                    <small>Designs top chord, bottom chord, web members, DCRs, and structural steel tonnage for Module 08 BOM.</small>
                  </div>
                </div>
                <div className="geom-toolbar design-param-bar" style={{ margin: "10px 12px" }}>
                  <label className="design-param-field">
                    <span>ID</span>
                    <input value={trussForm.truss_id} onChange={(e) => setTrussForm({ ...trussForm, truss_id: e.target.value })} />
                  </label>
                  <label className="design-param-field">
                    <span>Span (m)</span>
                    <input type="number" step="0.5" value={trussForm.span_m} onChange={(e) => setTrussForm({ ...trussForm, span_m: parseFloat(e.target.value) || 8.0 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Spacing (m)</span>
                    <input type="number" step="0.25" value={trussForm.truss_spacing_m} onChange={(e) => setTrussForm({ ...trussForm, truss_spacing_m: parseFloat(e.target.value) || 3.0 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Pitch (deg)</span>
                    <input type="number" step="1" value={trussForm.pitch_deg} onChange={(e) => setTrussForm({ ...trussForm, pitch_deg: parseFloat(e.target.value) || 18 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Type</span>
                    <select value={trussForm.truss_type} onChange={(e) => setTrussForm({ ...trussForm, truss_type: e.target.value })}>
                      <option value="Pratt">Pratt</option>
                      <option value="Howe">Howe</option>
                      <option value="Fink">Fink</option>
                    </select>
                  </label>
                  <label className="design-param-field">
                    <span>Target Level</span>
                    <input
                      value={trussForm.target_floor_level ?? "ROOF"}
                      onChange={(e) => setTrussForm({ ...trussForm, target_floor_level: e.target.value })}
                      style={{ width: 72 }}
                    />
                  </label>
                  <label className="pdf-check-chip">
                    <input
                      type="checkbox"
                      checked={trussForm.transfer_to_roof_beams ?? true}
                      onChange={(e) => setTrussForm({ ...trussForm, transfer_to_roof_beams: e.target.checked })}
                    />
                    Transfer Reactions to ROOF Beams
                  </label>
                  <button
                    className="secondary"
                    disabled={busy || isReadOnly}
                    onClick={() => postSecondary("roof-trusses", trussForm, `Designed steel roof truss ${trussForm.truss_id}.`)}
                  >
                    Design Truss
                  </button>
                </div>
                <div className="sizing-table-wrap">
                  <table className="sizing-table">
                    <thead>
                      <tr>
                        <th scope="col">ID</th>
                        <th scope="col">Type / Span</th>
                        <th scope="col">Top Chord</th>
                        <th scope="col">Bottom Chord</th>
                        <th scope="col">Webs</th>
                        <th scope="col">Chord / Web DCR</th>
                        <th scope="col">Reactions (DL/LR)</th>
                        <th scope="col">Est. Steel (kg)</th>
                        <th scope="col">Status</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ad?.roof_truss_designs || []).map((t) => (
                        <tr key={t.truss_id}>
                          <td><b>{t.truss_id}</b></td>
                          <td>{t.truss_type} · {t.span_m.toFixed(1)}m @ {t.pitch_deg.toFixed(0)}°</td>
                          <td><b>{t.top_chord_section}</b></td>
                          <td>{t.bottom_chord_section}</td>
                          <td>{t.web_section}</td>
                          <td>{t.max_chord_dcr.toFixed(2)} / {t.max_web_dcr.toFixed(2)}</td>
                          <td>
                            {Number(t.r_dl_kn || 0).toFixed(1)} / {Number(t.r_lr_kn || 0).toFixed(1)} kN
                            {t.transferred_to_roof_beams && (
                              <div style={{ fontSize: "10px", opacity: 0.75 }}>
                                → {t.target_floor_level || "ROOF"} ({Number(t.w_dl_kn_m || 0).toFixed(2)} kN/m)
                              </div>
                            )}
                          </td>
                          <td>{t.estimated_steel_kg.toFixed(1)}</td>
                          <td>
                            <span className={`design-status-pill ${t.status === "PASS" ? "pass" : "fail"}`}>
                              {t.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("roof_truss", t.truss_id);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  const pk = `truss-${t.truss_id}`;
                                  handlePinToObo(
                                    pk,
                                    `Roof Truss ${t.truss_id} (${t.truss_type})`,
                                    `Span ${t.span_m.toFixed(1)}m @ ${t.pitch_deg.toFixed(0)}° · Top ${t.top_chord_section} / Bot ${t.bottom_chord_section} / Web ${t.web_section} · R_DL=${Number(t.r_dl_kn || 0).toFixed(1)}, R_LR=${Number(t.r_lr_kn || 0).toFixed(1)} kN`,
                                    {
                                      title: `Steel Roof Truss ${t.truss_id} (${t.truss_type})`,
                                      subtitle: `Span ${t.span_m.toFixed(1)} m · Pitch ${t.pitch_deg.toFixed(0)}° · Est. Steel ${t.estimated_steel_kg.toFixed(1)} kg`,
                                      status: t.status,
                                      rows: [
                                        ["Top / Bot Chord", `${t.top_chord_section} / ${t.bottom_chord_section}`],
                                        ["Web Members", `${t.web_section} (DCR ${t.max_chord_dcr.toFixed(2)}/${t.max_web_dcr.toFixed(2)})`],
                                        ["Reactions DL / LR", `${Number(t.r_dl_kn || 0).toFixed(1)} / ${Number(t.r_lr_kn || 0).toFixed(1)} kN`],
                                        ["Wind Down / Uplift", `${Number(t.r_wl_down_kn || 0).toFixed(1)} / ${Number(t.r_wl_uplift_kn || 0).toFixed(1)} kN`],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === `truss-${t.truss_id}` ? "..." : "Pin to OBO"}
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly}
                                onClick={() => deleteSecondary(`roof-trusses/${encodeURIComponent(t.truss_id)}`, `Removed truss ${t.truss_id}.`)}
                              >
                                Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>Eccentric Property-Line Strap Footings</strong>
                    <small>Connects an eccentric exterior support node to an interior support node via a rigid strap beam.</small>
                  </div>
                </div>
                <div className="geom-toolbar design-param-bar" style={{ margin: "10px 12px" }}>
                  <label className="design-param-field">
                    <span>Strap ID</span>
                    <input value={strapForm.strap_id} onChange={(e) => setStrapForm({ ...strapForm, strap_id: e.target.value })} />
                  </label>
                  <label className="design-param-field">
                    <span>Exterior Node</span>
                    <input type="number" min="1" value={strapForm.exterior_node_id} onChange={(e) => setStrapForm({ ...strapForm, exterior_node_id: parseInt(e.target.value, 10) || 1 })} />
                  </label>
                  <label className="design-param-field">
                    <span>Interior Node</span>
                    <input type="number" min="1" value={strapForm.interior_node_id} onChange={(e) => setStrapForm({ ...strapForm, interior_node_id: parseInt(e.target.value, 10) || 2 })} />
                  </label>
                  <button
                    className="secondary"
                    disabled={busy || isReadOnly}
                    onClick={() => postSecondary("strap-footings", strapForm, `Designed strap footing ${strapForm.strap_id}.`)}
                  >
                    Design Strap Footing
                  </button>
                </div>
                <div className="sizing-table-wrap">
                  <table className="sizing-table">
                    <thead>
                      <tr>
                        <th scope="col">ID</th>
                        <th scope="col">Nodes (Ext → Int)</th>
                        <th scope="col">Ext Pad (m)</th>
                        <th scope="col">Int Pad (m)</th>
                        <th scope="col">Strap Beam (mm)</th>
                        <th scope="col">Top / Bot Bars</th>
                        <th scope="col">Stirrups</th>
                        <th scope="col">Status</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ad?.strap_footing_designs || []).map((sf) => (
                        <tr key={sf.strap_id}>
                          <td><b>{sf.strap_id}</b></td>
                          <td>N{sf.exterior_node_id} → N{sf.interior_node_id}</td>
                          <td>{sf.ext_pad_b_m.toFixed(2)} × {sf.ext_pad_l_m.toFixed(2)}</td>
                          <td>{sf.int_pad_b_m.toFixed(2)} × {sf.int_pad_l_m.toFixed(2)}</td>
                          <td>{sf.strap_b_mm.toFixed(0)} × {sf.strap_h_mm.toFixed(0)}</td>
                          <td><b>{sf.strap_top_bars}</b> / {sf.strap_bot_bars}</td>
                          <td>{sf.strap_stirrups}</td>
                          <td>
                            <span className={`design-status-pill ${sf.status === "PASS" ? "pass" : "fail"}`}>
                              {sf.status}
                            </span>
                          </td>
                          <td>
                            <div style={{ display: "inline-flex", gap: 4 }}>
                              <button
                                type="button"
                                className="secondary mini"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openCalcTrace("roof_truss", t.truss_id);
                                }}
                              >
                                Calc Trace
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly || Boolean(pinningKey)}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  const pk = `strap-${sf.strap_id}`;
                                  handlePinToObo(
                                    pk,
                                    `Strap Footing ${sf.strap_id}`,
                                    `N${sf.exterior_node_id}→N${sf.interior_node_id} · Beam ${sf.strap_b_mm.toFixed(0)}×${sf.strap_h_mm.toFixed(0)}mm · Top ${sf.strap_top_bars} / Bot ${sf.strap_bot_bars} · ${sf.status}`,
                                    {
                                      title: `Eccentric Strap Footing ${sf.strap_id}`,
                                      subtitle: `Exterior N${sf.exterior_node_id} → Interior N${sf.interior_node_id}`,
                                      status: sf.status,
                                      rows: [
                                        ["Ext / Int Pads", `${sf.ext_pad_b_m.toFixed(2)}×${sf.ext_pad_l_m.toFixed(2)}m / ${sf.int_pad_b_m.toFixed(2)}×${sf.int_pad_l_m.toFixed(2)}m`],
                                        ["Strap Beam (b × h)", `${sf.strap_b_mm.toFixed(0)} × ${sf.strap_h_mm.toFixed(0)} mm`],
                                        ["Top / Bottom Bars", `${sf.strap_top_bars} / ${sf.strap_bot_bars}`],
                                        ["Stirrups", sf.strap_stirrups],
                                      ],
                                    }
                                  );
                                }}
                              >
                                {pinningKey === `strap-${sf.strap_id}` ? "..." : "Pin to OBO"}
                              </button>
                              <button
                                type="button"
                                className="secondary mini"
                                disabled={busy || isReadOnly}
                                onClick={() => deleteSecondary(`strap-footings/${encodeURIComponent(sf.strap_id)}`, `Removed strap ${sf.strap_id}.`)}
                              >
                                Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Right Sidebar */}
        <aside className="geom-sidebar">
          <div className="geom-panel">
            <div className="geom-panel-head">
              <div>
                <strong>Design Health Summary</strong>
                <small>
                  {ad?.generated_at
                    ? `Source: ${ad.source === "staad_anl" ? `STAAD .anl (${ad.source_filename})` : "Internal 3D DSM"}`
                    : "Not yet analyzed"}
                </small>
              </div>
            </div>
            <div style={{ padding: "10px 12px" }}>
              <div className="geom-stats-grid loads-kpi-sidebar">
                <div>
                  <strong>
                    {kpis.beamPass}/{kpis.beamTotal}
                  </strong>
                  <small>Beams Pass</small>
                </div>
                <div>
                  <strong>
                    {kpis.colPass}/{kpis.colTotal}
                  </strong>
                  <small>Cols Pass</small>
                </div>
                <div>
                  <strong>
                    {kpis.ftgPass}/{kpis.ftgTotal}
                  </strong>
                  <small>Footings Pass</small>
                </div>
                <div>
                  <strong style={{ color: dcrColor(kpis.maxDrift, kpis.maxDrift > 1 ? "FAIL" : "PASS") }}>
                    {ad?.generated_at ? `${(kpis.maxDrift * 100).toFixed(0)}%` : "—"}
                  </strong>
                  <small>Max Drift Ratio</small>
                </div>
                <div>
                  <strong style={{ color: dcrColor(kpis.maxBeamDcr, kpis.maxBeamDcr > 1 ? "FAIL" : "PASS") }}>
                    {ad?.generated_at ? kpis.maxBeamDcr.toFixed(2) : "—"}
                  </strong>
                  <small>Max Beam DCR</small>
                </div>
                <div>
                  <strong style={{ color: dcrColor(kpis.maxColDcr, kpis.maxColDcr > 1 ? "FAIL" : "PASS") }}>
                    {ad?.generated_at ? kpis.maxColDcr.toFixed(2) : "—"}
                  </strong>
                  <small>Max Col DCR</small>
                </div>
              </div>
            </div>
          </div>

          <div className="geom-panel">
            <div className="geom-panel-head">
              <div className="geom-checks-head" style={{ width: "100%" }}>
                <h4>NSCP 2015 Design Review</h4>
                <small>
                  {errorCount} fail · {warningCount} warn
                </small>
              </div>
            </div>
            <div
              style={{
                padding: "10px 12px",
                display: "flex",
                flexDirection: "column",
                gap: "8px",
              }}
            >
              {validationIssues.length === 0 ? (
                <div className="geom-issue">
                  <div className="geom-issue-top">
                    <span className="geom-sev-badge sev-info">PASS</span>
                    <code>OK</code>
                  </div>
                  <p>
                    {ad?.generated_at
                      ? "All drift, beam, column, and footing checks passed NSCP 2015 limits. Ready for engineer sign-off."
                      : "Run Analysis & RC Design or upload a STAAD.Pro .anl output file to evaluate member utilization."}
                  </p>
                </div>
              ) : (
                validationIssues.map((iss, idx) => (
                  <div key={`${iss.code}-${idx}`} className={`geom-issue sev-${iss.severity}`}>
                    <div className="geom-issue-top">
                      <span className={`geom-sev-badge sev-${iss.severity}`}>
                        {iss.severity === "error" ? "FAIL" : iss.severity.toUpperCase()}
                      </span>
                      <code>{iss.code}</code>
                    </div>
                    <p>{iss.message}</p>
                  </div>
                ))
              )}
            </div>
          </div>

          {(ad?.pinned_design_views || []).length > 0 && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>Pinned OBO Report Views ({ad.pinned_design_views.length})</strong>
                  <small>Included in Module 08 DOCX &amp; PDF Section 4.4</small>
                </div>
              </div>
              <div style={{ padding: "8px 10px", display: "flex", flexDirection: "column", gap: 6 }}>
                {ad.pinned_design_views.map((snap, idx) => (
                  <div
                    key={snap.id || `pin-${idx}`}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 6,
                      fontSize: 11.5,
                    }}
                  >
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {snap.title || "Pinned View"}
                    </span>
                    {snap.id && (
                      <button
                        type="button"
                        className="secondary mini"
                        disabled={busy || isReadOnly}
                        aria-label={`Remove ${snap.title || "pinned view"}`}
                        title={`Remove ${snap.title || "pinned view"}`}
                        onClick={() => handleUnpinSnapshot(snap.id, snap.title)}
                      >
                        &times;
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
        </aside>
      </div>

      {overrideModalOpen && (
        <div
          className="modal-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget && !busy) setOverrideModalOpen(false);
          }}
        >
          <div
            className="modal"
            ref={overrideModalRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="override-modal-title"
            tabIndex={-1}
          >
            <div className="modal-head">
              <h2 id="override-modal-title">Release Gate is UNVERIFIED_BUILD</h2>
              <button
                type="button"
                className="secondary mini"
                disabled={busy}
                onClick={() => setOverrideModalOpen(false)}
              >
                Close
              </button>
            </div>
            <p className="pdf-hint" style={{ marginTop: "6px" }}>
              Recommended: Cancel and run the Verification &amp; Validation (V&amp;V) Center first.
              Or enter a documented override justification (minimum 10 characters) to record a
              controlled-evaluation approval.
            </p>
            <form onSubmit={submitUnverifiedOverride} style={{ marginTop: "12px" }}>
              <label htmlFor="override-reason-input" style={{ display: "block", fontWeight: 600, marginBottom: "6px" }}>
                Override Justification
              </label>
              <textarea
                id="override-reason-input"
                rows={3}
                value={overrideReason}
                onChange={(e) => {
                  setOverrideReason(e.target.value);
                  if (overrideError) setOverrideError("");
                }}
                placeholder="Document technical justification (at least 10 characters)..."
                disabled={busy}
                style={{ width: "100%", padding: "8px 10px", borderRadius: "6px", border: "1px solid #334155", background: "#0b1322", color: "#e6edf3" }}
              />
              {overrideError && (
                <div className="pdf-alert error" role="alert" style={{ marginTop: "8px" }}>
                  {overrideError}
                </div>
              )}
              <div className="geom-header-actions" style={{ justifyContent: "flex-end", marginTop: "12px" }}>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={() => setOverrideModalOpen(false)}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="danger"
                  disabled={busy || overrideReason.trim().length < 10}
                >
                  Record Override Approval
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {calcTraceOpen && (
        <div
          className="modal-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) setCalcTraceOpen(false);
          }}
        >
          <div
            className="modal calc-trace-modal"
            ref={calcTraceModalRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="calc-trace-modal-title"
            data-testid="calc-trace-modal"
            tabIndex={-1}
          >
            <div className="modal-head">
              <div>
                <h2 id="calc-trace-modal-title">
                  {calcTraceData?.title || "Member Calculation Trace"}
                </h2>
                {calcTraceData?.subtitle && (
                  <p className="pdf-hint" style={{ margin: "2px 0 0" }}>
                    {calcTraceData.subtitle}
                  </p>
                )}
              </div>
              <button
                type="button"
                className="secondary mini"
                onClick={() => setCalcTraceOpen(false)}
              >
                Close
              </button>
            </div>

            {calcTraceLoading && (
              <div className="notice" style={{ marginTop: "10px" }}>
                Computing NSCP 2015 calculation breakdown...
              </div>
            )}
            {calcTraceError && (
              <div className="pdf-alert error" role="alert" style={{ marginTop: "10px" }}>
                {calcTraceError}
              </div>
            )}

            {calcTraceData && (
              <div className="calc-trace-body">
                <div className="calc-trace-badges">
                  <span
                    className={`design-status-pill ${
                      calcTraceData.status === "PASS" ? "pass" : "fail"
                    }`}
                  >
                    {calcTraceData.status}
                    {calcTraceData.governing_dcr != null
                      ? ` · DCR ${Number(calcTraceData.governing_dcr).toFixed(2)}`
                      : ""}
                  </span>
                  <span className="calc-trace-badge">
                    Code: <strong>{calcTraceData.design_code}</strong>
                  </span>
                  <span className="calc-trace-badge">
                    Combo: <strong>{calcTraceData.governing_combo}</strong>
                  </span>
                  <span
                    className={`calc-trace-badge ${
                      calcTraceData.solver_stability_status === "STABLE"
                        ? "ok"
                        : "warn"
                    }`}
                  >
                    Solver: <strong>{calcTraceData.solver_stability_status}</strong>
                  </span>
                </div>

                {calcTraceData.summary_callouts?.length > 0 && (
                  <div className="calc-trace-grid">
                    {calcTraceData.summary_callouts.map((item, idx) => (
                      <div key={`sc-${idx}`} className="calc-trace-card">
                        <small>{item.label}</small>
                        <strong>{item.value}</strong>
                      </div>
                    ))}
                  </div>
                )}

                {calcTraceData.inputs?.length > 0 && (
                  <div className="calc-trace-section">
                    <h3>Input Parameters &amp; Provenance</h3>
                    <div className="calc-trace-grid">
                      {calcTraceData.inputs.map((inp, idx) => (
                        <div key={`in-${idx}`} className="calc-trace-card">
                          <small>
                            {inp.label}
                            {inp.source ? ` (${inp.source})` : ""}
                          </small>
                          <strong>
                            {inp.value}
                            {inp.unit ? ` ${inp.unit}` : ""}
                          </strong>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="calc-trace-section">
                  <h3>Step-by-Step Verification</h3>
                  <div className="sizing-table-wrap">
                    <table
                      className="sizing-table calc-trace-table"
                      data-testid="calc-trace-steps-table"
                    >
                      <thead>
                        <tr>
                          <th scope="col">Check</th>
                          <th scope="col">NSCP 2015 Clause</th>
                          <th scope="col">Equation &amp; Intermediate Values</th>
                          <th scope="col">Demand</th>
                          <th scope="col">Capacity</th>
                          <th scope="col">DCR</th>
                          <th scope="col">Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(calcTraceData.steps || []).map((st, idx) => (
                          <tr key={`step-${idx}`}>
                            <td>
                              <b>{st.check_name}</b>
                            </td>
                            <td>
                              <code>{st.code_clause}</code>
                            </td>
                            <td>
                              <div className="calc-trace-eq">{st.equation}</div>
                              <div className="calc-trace-inter">{st.intermediate}</div>
                            </td>
                            <td>{st.demand}</td>
                            <td>{st.capacity}</td>
                            <td>
                              <b>{st.ratio}</b>
                            </td>
                            <td>
                              <span
                                className={`design-status-pill ${
                                  st.status === "PASS"
                                    ? "pass"
                                    : st.status === "FAIL"
                                    ? "fail"
                                    : "info"
                                }`}
                              >
                                {st.status}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                {calcTraceData.limitations?.length > 0 && (
                  <div
                    className="calc-trace-limitations"
                    data-testid="calc-trace-limitations"
                  >
                    <h3>Scope Boundaries &amp; Unsupported Conditions</h3>
                    <div className="calc-trace-limit-list">
                      {calcTraceData.limitations.map((lim) => (
                        <div
                          key={lim.code}
                          className={`calc-trace-limit-item ${lim.severity}`}
                        >
                          <div className="calc-trace-limit-head">
                            <strong>{lim.title}</strong>
                            <code>{lim.code}</code>
                          </div>
                          <p>{lim.detail}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {calcTraceData.notes?.length > 0 && (
                  <div className="calc-trace-section">
                    <h3>Automated Design Notes</h3>
                    <ul className="auto-resolve-list">
                      {calcTraceData.notes.map((n, idx) => (
                        <li key={`note-${idx}`}>{n}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
