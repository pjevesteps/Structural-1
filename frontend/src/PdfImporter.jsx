import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiUrl } from "./api.js";
import { createPinchTracker } from "./utils/touchGestures.js";
import { handleInteractiveKeyDown, useDialogA11y } from "./utils/useDialogA11y.js";
import { pdfImportApiJson } from "./api/pdfImportApi.js";

const UNITS = ["mm", "cm", "m", "ft", "in"];
const METHODS = [
  { value: "auto", label: "Auto (Vector / Raster)" },
  { value: "vector", label: "Vector (PyMuPDF)" },
  { value: "raster", label: "Raster (OpenCV)" },
  ...(import.meta.env.DEV ? [{ value: "vlm", label: "Experimental VLM (Placeholder)" }] : []),
];
const SHEET_TYPE_OPTIONS = [
  { value: "floor_plan", label: "Floor Plan" },
  { value: "structural_plan", label: "Structural Plan" },
  { value: "roof_plan", label: "Roof Plan" },
  { value: "elevation", label: "Elevation" },
  { value: "section", label: "Section" },
  { value: "cover_toc", label: "Cover / TOC" },
  { value: "lot_site", label: "Lot / Site Plan" },
  { value: "schedule_detail", label: "Schedule / Detail" },
  { value: "unknown", label: "Unknown / Plan" },
];
const OPENING_CATEGORIES = [
  { value: "stairwell", label: "Stairwell", color: "#f59e0b" },
  { value: "airwell", label: "Airwell / Air Vent", color: "#38bdf8" },
  { value: "shaft_other", label: "Shaft / Other", color: "#c084fc" },
];
const COLUMN_FILL_MODES = [
  { value: "shaded_or_hatched", label: "Shaded / Hatched Only" },
  { value: "gray_shaded_only", label: "Gray Shaded Only" },
  { value: "any_filled", label: "Any Filled" },
];
const BEAM_MEMBER_TYPES = [
  { value: "primary_beam", label: "Primary Beam" },
  { value: "secondary_beam", label: "Secondary Beam" },
  { value: "tie_beam", label: "Tie Beam" },
  { value: "trimmer_beam", label: "Trimmer Beam" },
  { value: "cantilever_beam", label: "Cantilever Beam" },
  { value: "edge_beam", label: "Edge Beam" },
];

function openingColor(category) {
  const found = OPENING_CATEGORIES.find((c) => c.value === category);
  return found ? found.color : "#c084fc";
}

function statusColor(status) {
  if (status === "approved") return "#45c9a8";
  if (status === "rejected") return "#e06c75";
  return "#efc37d";
}

function sheetBadgeInfo(page) {
  const st = page.sheet_type || "unknown";
  if (st === "floor_plan") {
    return {
      label: page.viewport_count > 1 ? `FLOOR PLAN (${page.viewport_count})` : "FLOOR PLAN",
      cls: "sheet-floor",
    };
  }
  if (st === "structural_plan") {
    return {
      label: page.viewport_count > 1 ? `STRUCTURAL PLAN (${page.viewport_count})` : "STRUCTURAL PLAN",
      cls: "sheet-floor",
    };
  }
  if (st === "roof_plan") return { label: "ROOF PLAN", cls: "sheet-roof" };
  if (st === "elevation") return { label: "ELEVATION", cls: "sheet-elev" };
  if (st === "section") return { label: "SECTION", cls: "sheet-sect" };
  if (st === "cover_toc") return { label: "SKIP: COVER", cls: "sheet-skip" };
  if (st === "lot_site") return { label: "SKIP: SITE", cls: "sheet-skip" };
  if (st === "schedule_detail") return { label: "SKIP: SCHEDULE", cls: "sheet-skip" };
  return { label: "PLAN", cls: "sheet-unknown" };
}

function nextGridLabel(current, axis) {
  const raw = (current || "").trim();
  if (!raw) return axis === "x" ? "A" : "1";
  // Numeric with optional prime (e.g. "1'" -> "1", "1" -> "2")
  const numPrime = raw.match(/^(\d+)'$/);
  if (numPrime) return numPrime[1];
  const numOnly = raw.match(/^(\d+)$/);
  if (numOnly) return String(parseInt(numOnly[1], 10) + 1);
  // Single or multi uppercase letter (A -> B -> ... -> Z -> AA)
  const alphaOnly = raw.match(/^([A-Z]+)$/);
  if (alphaOnly) {
    const chars = alphaOnly[1].split("");
    let i = chars.length - 1;
    while (i >= 0) {
      if (chars[i] !== "Z") {
        chars[i] = String.fromCharCode(chars[i].charCodeAt(0) + 1);
        return chars.join("");
      }
      chars[i] = "A";
      i--;
    }
    return "A" + chars.join("");
  }
  return raw;
}

export default function PdfImporter({ project, onClose, onTransferred, onOpenGeometry }) {
  const pid = encodeURIComponent(project.project_id);
  const viewportRef = useRef(null);
  const svgRef = useRef(null);
  const panStateRef = useRef({ active: false, startX: 0, startY: 0, origX: 0, origY: 0, moved: false });
  const pinchRef = useRef(createPinchTracker());
  const zoomPanRef = useRef({ zoom: 1, pan: { x: 0, y: 0 } });

  const [imports, setImports] = useState([]);
  const [doc, setDoc] = useState(null);
  const [manualLvlName, setManualLvlName] = useState("");
  const [manualLvlElev, setManualLvlElev] = useState("0.00");
  const [manualLvlApprove, setManualLvlApprove] = useState(true);
  const [manualLvlYPx, setManualLvlYPx] = useState(0);
  const [projectLevels, setProjectLevels] = useState(() =>
    Array.isArray(project?.levels) ? project.levels : []
  );
  const [pageNum, setPageNum] = useState(1);
  // inspect | calibrate | draw_region | set_origin | trace_grid_x | trace_grid_y | stamp_master_grid | place_column | trace_opening
  const [mode, setMode] = useState("inspect");
  const [busy, setBusy] = useState(false);
  const [busyOp, setBusyOp] = useState("");
  const abortCtrlRef = useRef(null);
  const [imgLoadState, setImgLoadState] = useState("loading");
  const [lastTransferred, setLastTransferred] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [clearGridsConfirm, setClearGridsConfirm] = useState(null);
  const clearGridsModalRef = useRef(null);
  useDialogA11y(Boolean(clearGridsConfirm), () => setClearGridsConfirm(null), clearGridsModalRef);
  const [deleteImportConfirm, setDeleteImportConfirm] = useState(null);
  const deleteImportModalRef = useRef(null);
  useDialogA11y(Boolean(deleteImportConfirm), () => setDeleteImportConfirm(null), deleteImportModalRef);

  // Zoom & Pan state
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  zoomPanRef.current = { zoom, pan };
  const [spacePressed, setSpacePressed] = useState(false);
  const [shiftPressed, setShiftPressed] = useState(false);
  const [isPanning, setIsPanning] = useState(false);
  const [hoverPt, setHoverPt] = useState(null);
  // P1-6: Plan opacity, layer visibility toggles, and Ghost-Floor overlay
  const [planOpacity, setPlanOpacity] = useState(100);
  const [hideRejected, setHideRejected] = useState(false);
  const [layerVis, setLayerVis] = useState({
    grids: true,
    columns: true,
    beams: true,
    openings: true,
    chb: true,
  });
  const [ghostRegionId, setGhostRegionId] = useState("");

  // Calibration draft state
  const [calP1, setCalP1] = useState(null);
  const [calP2, setCalP2] = useState(null);
  const [knownDist, setKnownDist] = useState("6.0");
  const [unit, setUnit] = useState("m");

  // Detection controls
  const [method, setMethod] = useState("auto");
  const [showDetectSettings, setShowDetectSettings] = useState(false);
  const [minSpanPct, setMinSpanPct] = useState("28");
  const [borderMarginPct, setBorderMarginPct] = useState("4");
  const [clusterTolPx, setClusterTolPx] = useState("8");
  const [mergeDashed, setMergeDashed] = useState(true);
  const [detectLabels, setDetectLabels] = useState(true);
  const [requireGridLabel, setRequireGridLabel] = useState(true);
  const [columnFillMode, setColumnFillMode] = useState("shaded_or_hatched");
  const [minColSizeM, setMinColSizeM] = useState("0.18");
  const [maxColSizeM, setMaxColSizeM] = useState("1.10");
  const [minColFillPct, setMinColFillPct] = useState("35");
  const [maxColAspect, setMaxColAspect] = useState("2.5");
  const [requireNearGrid, setRequireNearGrid] = useState(false);
  const [detectDiagonalBeams, setDetectDiagonalBeams] = useState(true);

  // Diagonal beam drawing, CHB wall tagging, Snap & Clean, and Pre-Flight Diagnostics
  const [beamStartPt, setBeamStartPt] = useState(null);
  const [newBeamType, setNewBeamType] = useState("primary_beam");
  const [chbStartPt, setChbStartPt] = useState(null);
  const [chbThicknessMm, setChbThicknessMm] = useState(150);
  const [chbHeightM, setChbHeightM] = useState("2.8");
  const [snapTolMm, setSnapTolMm] = useState("120");
  const [diagnostics, setDiagnostics] = useState(null);
  const [highlightedCandIds, setHighlightedCandIds] = useState([]);

  // Manual tracing & column/opening inputs
  const [nextGridXLabel, setNextGridXLabel] = useState("A");
  const [nextGridYLabel, setNextGridYLabel] = useState("1");
  const [undoStack, setUndoStack] = useState([]);
  const [redoStack, setRedoStack] = useState([]);
  const [manualWidthMm, setManualWidthMm] = useState("400");
  const [manualDepthMm, setManualDepthMm] = useState("400");
  const [manualGridRef, setManualGridRef] = useState("");
  const [mergeMode, setMergeMode] = useState("merge");
  const [autoAddRoof, setAutoAddRoof] = useState(true);
  const [roofFramingStyle, setRoofFramingStyle] = useState("full_grid");
  const [defaultRoofHeightM, setDefaultRoofHeightM] = useState("3.00");
  const [selectedId, setSelectedId] = useState(null);
  const [selectedIds, setSelectedIds] = useState([]);

  function selectCandidate(id, ev = null) {
    if (!id) {
      setSelectedId(null);
      setSelectedIds([]);
      return;
    }
    const isMulti = Boolean(ev && (ev.ctrlKey || ev.metaKey || ev.shiftKey));
    if (isMulti) {
      setSelectedIds((prev) => {
        const base = prev.length > 0 ? prev : selectedId ? [selectedId] : [];
        const exists = base.includes(id);
        const next = exists ? base.filter((x) => x !== id) : [...base, id];
        setSelectedId(next.length > 0 ? next[next.length - 1] : null);
        return next;
      });
    } else {
      setSelectedIds([id]);
      setSelectedId(id);
    }
  }

  function clearSelection() {
    setSelectedId(null);
    setSelectedIds([]);
  }

  // Plan Regions & Openings state
  const [activeRegionId, setActiveRegionId] = useState("");
  const [copyOpeningsSourceId, setCopyOpeningsSourceId] = useState("");
  const [regionCorner1, setRegionCorner1] = useState(null);
  const [newRegionName, setNewRegionName] = useState("");
  const [newRegionType, setNewRegionType] = useState("plan");
  const [newRegionLevel, setNewRegionLevel] = useState("");
  const [openingCategory, setOpeningCategory] = useState("stairwell");
  const [openingLabel, setOpeningLabel] = useState("STAIR-1");
  const [openingVertices, setOpeningVertices] = useState([]);
  const [levelEdits, setLevelEdits] = useState({});
  const [imgRevision, setImgRevision] = useState(0);
  const [showCadLayers, setShowCadLayers] = useState(false);
  const [cadLayerDraft, setCadLayerDraft] = useState([]);

  function startBusy(label = "Working...") {
    if (abortCtrlRef.current) {
      try {
        abortCtrlRef.current.abort();
      } catch {
        // ignore prior abort error
      }
    }
    const ctrl = new AbortController();
    abortCtrlRef.current = ctrl;
    setBusyOp(label);
    setBusy(true);
    return ctrl.signal;
  }

  function stopBusy(expectedSignal = null) {
    if (expectedSignal && (!abortCtrlRef.current || abortCtrlRef.current.signal !== expectedSignal)) {
      return;
    }
    abortCtrlRef.current = null;
    setBusyOp("");
    setBusy(false);
  }

  function cancelBusy() {
    if (abortCtrlRef.current) {
      abortCtrlRef.current.abort();
      abortCtrlRef.current = null;
    }
    setBusyOp("");
    setBusy(false);
    setNotice("Operation cancelled.");
  }

  async function apiJson(url, options = {}) {
    return pdfImportApiJson(url, options, abortCtrlRef.current ? abortCtrlRef.current.signal : null);
  }

  async function loadImportsList(selectDocId = null, preloadedDoc = null, signal = null) {
    try {
      const opts = signal ? { signal } : {};
      const list = await apiJson(`/api/projects/${pid}/pdf-imports`, opts);
      if (signal?.aborted) return;
      setImports(list);
      const targetId = selectDocId || (list.length > 0 ? list[0].doc_id : null);
      if (preloadedDoc && preloadedDoc.doc_id === targetId) {
        setDoc(preloadedDoc);
        setPageNum((prev) => Math.min(Math.max(1, prev), preloadedDoc.page_count));
      } else if (targetId) {
        const full = await apiJson(`/api/projects/${pid}/pdf-imports/${encodeURIComponent(targetId)}`, opts);
        if (signal?.aborted) return;
        setDoc(full);
        setPageNum((prev) => Math.min(Math.max(1, prev), full.page_count));
      } else {
        setDoc(null);
      }
    } catch (e) {
      if (e?.name === "AbortError" || signal?.aborted) return;
      setError(e.message);
    }
  }

  async function loadProjectLevels(signal = null) {
    try {
      const fullProj = await apiJson(`/api/projects/${pid}`, signal ? { signal } : {});
      if (signal?.aborted) return;
      const lvls = Array.isArray(fullProj?.levels)
        ? [...fullProj.levels].sort((a, b) => a.elevation_m - b.elevation_m)
        : [];
      setProjectLevels(lvls);
    } catch (e) {
      if (e?.name === "AbortError" || signal?.aborted) return;
      // keep existing projectLevels if fetch fails
    }
  }

  useEffect(() => {
    const ctrl = new AbortController();
    loadImportsList(null, null, ctrl.signal);
    loadProjectLevels(ctrl.signal);
    return () => {
      ctrl.abort();
    };
  }, [project.project_id]);

  useEffect(() => {
    if (doc?.cad_layers && Array.isArray(doc.cad_layers)) {
      setCadLayerDraft(doc.cad_layers.filter((ly) => ly.selected).map((ly) => ly.name));
    } else {
      setCadLayerDraft([]);
    }
  }, [doc?.doc_id, doc?.cad_layers]);

  const activePage = useMemo(() => {
    if (!doc) return null;
    return doc.pages.find((p) => p.page_number === pageNum) || doc.pages[0] || null;
  }, [doc, pageNum]);

  const isElevationOrSection =
    activePage?.sheet_type === "elevation" || activePage?.sheet_type === "section";

  const activeCalibration = useMemo(() => {
    if (!doc || !activePage) return null;
    return doc.calibrations?.[String(activePage.page_number)] || null;
  }, [doc, activePage]);

  const pageRegions = useMemo(
    () => (doc ? (doc.regions || []).filter((r) => r.page_number === pageNum) : []),
    [doc, pageNum]
  );

  const activeRegion = useMemo(
    () => pageRegions.find((r) => r.region_id === activeRegionId) || null,
    [pageRegions, activeRegionId]
  );

  const pageGrids = useMemo(
    () => (doc ? doc.grid_candidates.filter((g) => g.page_number === pageNum) : []),
    [doc, pageNum]
  );

  const pageCols = useMemo(
    () => (doc ? doc.column_candidates.filter((c) => c.page_number === pageNum) : []),
    [doc, pageNum]
  );

  const pageBeams = useMemo(
    () => (doc ? (doc.beam_candidates || []).filter((b) => b.page_number === pageNum) : []),
    [doc, pageNum]
  );

  const pageOpenings = useMemo(
    () => (doc ? (doc.openings || []).filter((o) => o.page_number === pageNum) : []),
    [doc, pageNum]
  );

  const pageChbWalls = useMemo(
    () => (doc ? (doc.chb_walls || []).filter((w) => w.page_number === pageNum) : []),
    [doc, pageNum]
  );

  const pageLevels = useMemo(() => {
    if (!doc) return [];
    return (doc.detected_levels || [])
      .filter((l) => l.page_number === pageNum)
      .slice()
      .sort((a, b) => a.elevation_m - b.elevation_m);
  }, [doc, pageNum]);

  const hasElevationRegion = useMemo(
    () => pageRegions.some((r) => (r.region_type || "plan") === "elevation"),
    [pageRegions]
  );

  const showLevelsPanel = isElevationOrSection || hasElevationRegion || pageLevels.length > 0;

  const availableLevelOptions = useMemo(() => {
    const seen = new Set();
    const out = [];
    for (const lv of projectLevels) {
      const id = lv.id || lv.name;
      if (id && !seen.has(id.toUpperCase())) {
        seen.add(id.toUpperCase());
        out.push({ id, label: `${lv.name || lv.id} (${lv.elevation_m} m)` });
      }
    }
    for (const dl of doc?.detected_levels || []) {
      if (dl.engineer_approved || dl.review_status === "approved") {
        const id = (dl.name || "").trim();
        if (id && !seen.has(id.toUpperCase())) {
          seen.add(id.toUpperCase());
          out.push({ id, label: `${id} (${dl.elevation_m} m)` });
        }
      }
    }
    return out;
  }, [projectLevels, doc?.detected_levels]);

  // Active-region grids for intersection snapping
  const activeRegionGrids = useMemo(() => {
    if (!activeRegionId) return pageGrids.filter((g) => g.status !== "rejected");
    const scoped = pageGrids.filter(
      (g) => g.status !== "rejected" && (g.region_id === activeRegionId || !g.region_id)
    );
    return scoped;
  }, [pageGrids, activeRegionId]);

  const gridIntersections = useMemo(() => {
    const xs = activeRegionGrids.filter((g) => g.axis === "x");
    const ys = activeRegionGrids.filter((g) => g.axis === "y");
    const pts = [];
    for (const gx of xs) {
      for (const gy of ys) {
        pts.push({
          x_px: gx.coord_px,
          y_px: gy.coord_px,
          xLabel: gx.label,
          yLabel: gy.label,
          gridRef: `${gx.label}-${gy.label}`,
        });
      }
    }
    return pts;
  }, [activeRegionGrids]);

  const openingSourceRegions = useMemo(() => {
    if (!doc) return [];
    return (doc.regions || []).filter((r) => {
      if (r.region_id === activeRegionId) return false;
      return (doc.openings || []).some(
        (o) =>
          (o.engineer_approved || o.review_status === "approved") &&
          (o.region_id === r.region_id || (!o.region_id && o.page_number === r.page_number))
      );
    });
  }, [doc, activeRegionId]);

  const approvedLevelsCount = useMemo(
    () => pageLevels.filter((l) => l.engineer_approved || l.review_status === "approved").length,
    [pageLevels]
  );

  const counts = useMemo(() => {
    const all = [...pageGrids, ...pageCols, ...pageBeams];
    return {
      total: all.length,
      pending: all.filter((x) => x.status === "pending").length,
      approved: all.filter((x) => x.status === "approved").length,
      rejected: all.filter((x) => x.status === "rejected").length,
      approvedGrids: pageGrids.filter((x) => x.status === "approved").length,
      approvedCols: pageCols.filter((x) => x.status === "approved").length,
      approvedBeams: pageBeams.filter((x) => x.status === "approved" || x.engineer_approved).length,
      approvedOpenings: pageOpenings.filter((o) => o.engineer_approved || o.review_status === "approved").length,
    };
  }, [pageGrids, pageCols, pageBeams, pageOpenings]);

  useEffect(() => {
    if (!doc || !activePage || isElevationOrSection) {
      setDiagnostics(null);
      return undefined;
    }
    if (activeRegion && (activeRegion.region_type || "plan") === "elevation") {
      setDiagnostics(null);
      return undefined;
    }
    const ctrl = new AbortController();
    const validRegionId = activeRegion ? activeRegion.region_id : "";
    const qs = validRegionId ? `?region_id=${encodeURIComponent(validRegionId)}` : "";
    apiJson(
      `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/diagnostics${qs}`,
      { signal: ctrl.signal }
    )
      .then((res) => {
        if (!ctrl.signal.aborted) setDiagnostics(res);
      })
      .catch((err) => {
        if (err?.name === "AbortError" || ctrl.signal.aborted) return;
        setDiagnostics(null);
      });
    return () => {
      ctrl.abort();
    };
  }, [
    pid,
    doc?.doc_id,
    doc?.updated_at,
    activePage?.page_number,
    activeRegion?.region_id,
    activeRegion?.region_type,
    isElevationOrSection,
  ]);

  const draftPixelDist = useMemo(() => {
    if (!calP1 || !calP2) return null;
    return Math.hypot(calP2.x_px - calP1.x_px, calP2.y_px - calP1.y_px);
  }, [calP1, calP2]);

  // Reset zoom/pan and transient drafts when switching page or document
  function resetView() {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  }

  useEffect(() => {
    resetView();
    setRegionCorner1(null);
    setOpeningVertices([]);
    setHoverPt(null);
    setImgLoadState("loading");
  }, [doc?.doc_id, pageNum]);

  useEffect(() => {
    if (pageRegions.length > 0) {
      if (!pageRegions.some((r) => r.region_id === activeRegionId)) {
        setActiveRegionId(pageRegions[0].region_id);
      }
    } else {
      setActiveRegionId("");
    }
  }, [doc?.doc_id, pageNum, pageRegions.length]);

  useEffect(() => {
    if (openingSourceRegions.length > 0) {
      if (!openingSourceRegions.some((r) => r.region_id === copyOpeningsSourceId)) {
        setCopyOpeningsSourceId(openingSourceRegions[0].region_id);
      }
    } else {
      setCopyOpeningsSourceId("");
    }
  }, [openingSourceRegions]);

  useEffect(() => {
    if (activeCalibration) {
      setCalP1(activeCalibration.p1);
      setCalP2(activeCalibration.p2);
      setKnownDist(String(activeCalibration.known_distance));
      setUnit(activeCalibration.unit);
    } else {
      setCalP1(null);
      setCalP2(null);
    }
    setSelectedId(null);
  }, [doc?.doc_id, pageNum, activeCalibration?.calibrated_at]);

  // Wheel zoom centered on cursor (non-passive listener)
  useEffect(() => {
    const vp = viewportRef.current;
    if (!vp) return;
    function onWheel(e) {
      e.preventDefault();
      const vpRect = vp.getBoundingClientRect();
      const mouseX = e.clientX - vpRect.left;
      const mouseY = e.clientY - vpRect.top;
      const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      setZoom((prevZoom) => {
        const nextZoom = Math.min(8, Math.max(0.5, Number((prevZoom * factor).toFixed(4))));
        const ratio = nextZoom / prevZoom;
        setPan((prevPan) => ({
          x: mouseX - (mouseX - prevPan.x) * ratio,
          y: mouseY - (mouseY - prevPan.y) * ratio,
        }));
        return nextZoom;
      });
    }
    vp.addEventListener("wheel", onWheel, { passive: false });
    return () => vp.removeEventListener("wheel", onWheel);
  }, [doc?.doc_id, pageNum]);

  useEffect(() => {
    setUndoStack([]);
    setRedoStack([]);
  }, [doc?.doc_id]);

  // Keyboard shortcuts (Space to pan, Shift to bypass snap, Ctrl+Z/Ctrl+Y for grid Undo/Redo, Enter/Backspace/Esc for polygon tracing)
  useEffect(() => {
    function onKeyDown(e) {
      const tag = e.target?.tagName?.toLowerCase();
      const isInteractive =
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        tag === "button" ||
        tag === "a" ||
        e.target?.getAttribute?.("role") === "button" ||
        Boolean(e.target?.isContentEditable);
      const inInput =
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        Boolean(e.target?.isContentEditable);
      if (e.code === "Space" && !isInteractive) {
        e.preventDefault();
        setSpacePressed(true);
      }
      if (e.key === "Shift") setShiftPressed(true);
      if (inInput) return;

      if ((e.ctrlKey || e.metaKey) && !e.altKey) {
        const k = e.key.toLowerCase();
        if (k === "z" && !e.shiftKey) {
          e.preventDefault();
          handleUndoGrid();
          return;
        }
        if (k === "y" || (k === "z" && e.shiftKey)) {
          e.preventDefault();
          handleRedoGrid();
          return;
        }
      }

      if (!e.ctrlKey && !e.metaKey && !e.altKey) {
        const hk = e.key.toLowerCase();
        if (hk === "v") { setMode("inspect"); return; }
        if (hk === "x") { setMode("trace_grid_x"); setRegionCorner1(null); setOpeningVertices([]); return; }
        if (hk === "y") { setMode("trace_grid_y"); setRegionCorner1(null); setOpeningVertices([]); return; }
        if (hk === "c") { setMode("place_column"); setRegionCorner1(null); setOpeningVertices([]); setBeamStartPt(null); return; }
        if (hk === "b") { setMode("place_beam"); setRegionCorner1(null); setOpeningVertices([]); setBeamStartPt(null); return; }
        if (hk === "o") { setMode("trace_opening"); setRegionCorner1(null); setOpeningVertices([]); setChbStartPt(null); return; }
        if (hk === "w") { setMode("trace_chb_wall"); setRegionCorner1(null); setOpeningVertices([]); setChbStartPt(null); return; }
      }

      if (e.key === "Escape") {
        setOpeningVertices([]);
        setRegionCorner1(null);
        setBeamStartPt(null);
        setChbStartPt(null);
        setHighlightedCandIds([]);
        clearSelection();
        setNotice("Cancelled active draft / cleared selection.");
      } else if (e.key === "Backspace" && mode === "trace_opening" && openingVertices.length > 0) {
        e.preventDefault();
        setOpeningVertices((prev) => prev.slice(0, -1));
      } else if (e.key === "Enter" && mode === "trace_opening" && openingVertices.length >= 3) {
        e.preventDefault();
        commitPolygonOpening(openingVertices);
      } else if (
        (e.key === "Delete" || e.key === "Backspace") &&
        !busy &&
        (selectedIds.length > 0 || selectedId)
      ) {
        e.preventDefault();
        handleDeleteSelected();
      }
    }
    function onKeyUp(e) {
      if (e.code === "Space") setSpacePressed(false);
      if (e.key === "Shift") setShiftPressed(false);
    }
    function onWindowBlur() {
      setSpacePressed(false);
      setShiftPressed(false);
    }
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onWindowBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onWindowBlur);
    };
  }, [
    mode,
    openingVertices,
    openingCategory,
    openingLabel,
    activeRegionId,
    activePage,
    doc,
    undoStack,
    redoStack,
    busy,
    selectedId,
    selectedIds,
  ]);

  function zoomBy(factor) {
    const vp = viewportRef.current;
    if (!vp) {
      setZoom((z) => Math.min(8, Math.max(0.5, z * factor)));
      return;
    }
    const vpRect = vp.getBoundingClientRect();
    const cx = vpRect.width / 2;
    const cy = vpRect.height / 2;
    setZoom((prevZoom) => {
      const nextZoom = Math.min(8, Math.max(0.5, Number((prevZoom * factor).toFixed(4))));
      const ratio = nextZoom / prevZoom;
      setPan((prevPan) => ({
        x: cx - (cx - prevPan.x) * ratio,
        y: cy - (cy - prevPan.y) * ratio,
      }));
      return nextZoom;
    });
  }

  function getSvgPoint(e) {
    if (!svgRef.current || !activePage) return null;
    const rect = svgRef.current.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const x_px = Number((((e.clientX - rect.left) / rect.width) * activePage.width_px).toFixed(2));
    const y_px = Number((((e.clientY - rect.top) / rect.height) * activePage.height_px).toFixed(2));
    return {
      x_px: Math.min(Math.max(0, x_px), activePage.width_px),
      y_px: Math.min(Math.max(0, y_px), activePage.height_px),
      screenScale: rect.width / activePage.width_px,
    };
  }

  // Compute nearest grid intersection (or column center for beam drawing) within 18 screen-px (unless Shift is held)
  // For cantilever_beam second click, allow free placement at the overhang tip without forcing a snap.
  const snappedIntersection = useMemo(() => {
    if (!hoverPt || shiftPressed) return null;
    if (mode === "place_beam" && newBeamType === "cantilever_beam" && beamStartPt) {
      return null;
    }
    if (
      mode !== "place_column" &&
      mode !== "place_beam" &&
      mode !== "trace_opening" &&
      mode !== "set_origin" &&
      mode !== "stamp_master_grid"
    ) {
      return null;
    }
    const scale = hoverPt.screenScale || 1;
    const maxImgDist = 18 / Math.max(scale, 0.05);
    let best = null;
    let bestDist = Infinity;
    if (mode === "place_beam") {
      for (const col of pageCols) {
        if (col.status === "rejected") continue;
        const d = Math.hypot(hoverPt.x_px - col.x_px, hoverPt.y_px - col.y_px);
        if (d <= maxImgDist && d < bestDist) {
          bestDist = d;
          best = { x_px: col.x_px, y_px: col.y_px, gridRef: col.grid || col.column_id };
        }
      }
    }
    for (const inter of gridIntersections) {
      const d = Math.hypot(hoverPt.x_px - inter.x_px, hoverPt.y_px - inter.y_px);
      if (d <= maxImgDist && d < bestDist) {
        bestDist = d;
        best = inter;
      }
    }
    return best;
  }, [hoverPt, shiftPressed, mode, gridIntersections, pageCols, newBeamType, beamStartPt]);

  // Live cursor readout in plan meters (if calibrated or master grid scale exists)
  const hoverMeters = useMemo(() => {
    if (!hoverPt || !activePage) return null;
    const ppm = activeCalibration?.pixels_per_m || doc?.master_grid?.source_pixels_per_meter || null;
    const origin = activeRegion?.origin_px || activeCalibration?.origin_px || null;
    if (!ppm || !origin) return null;
    return {
      x_m: ((hoverPt.x_px - origin.x_px) / ppm).toFixed(2),
      y_m: ((origin.y_px - hoverPt.y_px) / ppm).toFixed(2),
    };
  }, [hoverPt, activePage, activeCalibration, doc?.master_grid, activeRegion]);

  function handleViewportPointerDown(e) {
    const res = pinchRef.current.onDown(e);
    if (res.pinching) {
      panStateRef.current.active = false;
      panStateRef.current.moved = true;
      setIsPanning(false);
      return;
    }
    const canPan =
      e.button === 1 ||
      (e.button === 0 && (mode === "inspect" || spacePressed)) ||
      (e.pointerType === "touch" && mode === "inspect");
    if (!canPan) return;
    panStateRef.current = {
      active: true,
      startX: e.clientX,
      startY: e.clientY,
      origX: pan.x,
      origY: pan.y,
      moved: false,
    };
    setIsPanning(true);
  }

  function handleViewportPointerMove(e) {
    const res = pinchRef.current.onMove(e);
    if (res.pinching) {
      panStateRef.current.active = false;
      panStateRef.current.moved = true;
      setIsPanning(false);
      const vp = viewportRef.current;
      const { zoom: curZoom, pan: curPan } = zoomPanRef.current;
      const nextZoom = Math.min(8, Math.max(0.5, Number((curZoom * res.scaleDelta).toFixed(4))));
      const ratio = curZoom > 0 ? nextZoom / curZoom : 1;
      let nextPan = curPan;
      if (vp) {
        const vpRect = vp.getBoundingClientRect();
        const focusX = res.midX - vpRect.left;
        const focusY = res.midY - vpRect.top;
        nextPan = {
          x: focusX - (focusX - curPan.x) * ratio + res.panDx,
          y: focusY - (focusY - curPan.y) * ratio + res.panDy,
        };
      }
      zoomPanRef.current = { zoom: nextZoom, pan: nextPan };
      setZoom(nextZoom);
      setPan(nextPan);
      return;
    }

    if (panStateRef.current.active) {
      const dx = e.clientX - panStateRef.current.startX;
      const dy = e.clientY - panStateRef.current.startY;
      if (Math.hypot(dx, dy) > 4) panStateRef.current.moved = true;
      const nextPan = { x: panStateRef.current.origX + dx, y: panStateRef.current.origY + dy };
      zoomPanRef.current = { zoom: zoomPanRef.current.zoom, pan: nextPan };
      setPan(nextPan);
      return;
    }
    const pt = getSvgPoint(e);
    if (pt) setHoverPt(pt);
  }

  function handleViewportPointerUp(e) {
    const res = pinchRef.current.onUp(e);
    if (res.wasPinch && res.count === 0) {
      panStateRef.current.active = false;
      panStateRef.current.moved = true;
      setIsPanning(false);
      window.setTimeout(() => {
        panStateRef.current.moved = false;
      }, 60);
      return;
    }
    if (panStateRef.current.active) {
      panStateRef.current.active = false;
      setIsPanning(false);
    }
  }

  async function commitPolygonOpening(verts) {
    if (!doc || !activePage || verts.length < 3) return;
    setBusy(true);
    setError("");
    try {
      const label = openingLabel.trim() || `${openingCategory.toUpperCase()}-${pageOpenings.length + 1}`;
      const prevIds = new Set((doc.openings || []).map((o) => o.opening_id));
      const payload = {
        page_number: activePage.page_number,
        region_id: activeRegionId || null,
        floor_level: activeRegion?.floor_level || activeRegion?.name || "",
        category: openingCategory,
        label,
        polygon_px: verts.map((v) => ({ x_px: v.x_px, y_px: v.y_px })),
      };
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/openings`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      setDoc(updated);
      const created =
        (updated.openings || []).find((o) => !prevIds.has(o.opening_id)) ||
        updated.openings?.[updated.openings.length - 1];
      if (created?.opening_id) {
        setUndoStack((prev) => [
          ...prev,
          { action: "add_opening", element_id: created.opening_id, payload, label },
        ]);
        setRedoStack([]);
      }
      setOpeningVertices([]);
      setNotice(`Saved ${openingCategory} opening '${label}' (${verts.length} vertices).`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleCanvasClick(e) {
    if (panStateRef.current.moved) {
      panStateRef.current.moved = false;
      return;
    }
    if (!doc || !activePage || busy || spacePressed) return;
    const pt = getSvgPoint(e);
    if (!pt) return;

    if (mode === "pick_datum") {
      setError("");
      setManualLvlYPx(pt.y_px);
      // If 2+ levels already exist on this page with distinct y_px, estimate elevation linearly
      const refLvls = pageLevels.filter((l) => typeof l.y_px === "number" && l.y_px > 0);
      if (refLvls.length >= 2) {
        const sortedRef = [...refLvls].sort((a, b) => a.elevation_m - b.elevation_m);
        const low = sortedRef[0];
        const high = sortedRef[sortedRef.length - 1];
        if (Math.abs(low.y_px - high.y_px) > 10) {
          const est =
            low.elevation_m +
            ((low.y_px - pt.y_px) / (low.y_px - high.y_px)) * (high.elevation_m - low.elevation_m);
          setManualLvlElev(est.toFixed(2));
        }
      }
      setNotice(
        `Picked datum at y = ${pt.y_px.toFixed(0)} px — enter Level Label & Elevation (m) and click + Add Level Manually.`
      );
      return;
    }

    if (mode === "calibrate") {
      setError("");
      if (!calP1 || (calP1 && calP2)) {
        setCalP1({ x_px: pt.x_px, y_px: pt.y_px });
        setCalP2(null);
        setNotice(`Calibration Point 1 set at (${pt.x_px}, ${pt.y_px}) px. Click Point 2.`);
      } else {
        setCalP2({ x_px: pt.x_px, y_px: pt.y_px });
        const dist = Math.hypot(pt.x_px - calP1.x_px, pt.y_px - calP1.y_px).toFixed(1);
        setNotice(`Calibration Point 2 set (${dist} px). Enter known real distance and apply scale.`);
      }
      return;
    }

    if (mode === "draw_region") {
      setError("");
      if (!regionCorner1) {
        setRegionCorner1({ x_px: pt.x_px, y_px: pt.y_px });
        setNotice(`Region Corner 1 set at (${pt.x_px}, ${pt.y_px}) px. Click opposite corner.`);
        return;
      }
      const x0 = Math.min(regionCorner1.x_px, pt.x_px);
      const y0 = Math.min(regionCorner1.y_px, pt.y_px);
      const w = Math.abs(pt.x_px - regionCorner1.x_px);
      const h = Math.abs(pt.y_px - regionCorner1.y_px);
      if (w < 20 || h < 20) {
        setError("Drawn region is too small. Click two opposite corners.");
        setRegionCorner1(null);
        return;
      }
      setBusy(true);
      try {
        const elevCount = pageRegions.filter((r) => (r.region_type || "plan") === "elevation").length;
        const regName =
          newRegionName.trim() ||
          (newRegionType === "elevation"
            ? `Elevation ${elevCount + 1}`
            : `Page ${activePage.page_number} Region ${pageRegions.length + 1}`);
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              page_number: activePage.page_number,
              name: regName,
              region_type: newRegionType,
              floor_level: newRegionType === "elevation" ? "" : newRegionLevel.trim(),
              x_px: x0,
              y_px: y0,
              width_px: w,
              height_px: h,
            }),
          }
        );
        setDoc(updated);
        const created = updated.regions[updated.regions.length - 1];
        if (created) setActiveRegionId(created.region_id);
        setRegionCorner1(null);
        setNewRegionName("");
        setMode("inspect");
        setNotice(`Created region '${regName}'.`);
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "set_origin") {
      const targetReg = activeRegion || pageRegions[0] || null;
      if (!targetReg) {
        setError("Create or select a Plan Region first before setting (0,0) origin.");
        return;
      }
      const anchor = snappedIntersection
        ? { x_px: snappedIntersection.x_px, y_px: snappedIntersection.y_px }
        : { x_px: pt.x_px, y_px: pt.y_px };
      setBusy(true);
      setError("");
      try {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions/${encodeURIComponent(targetReg.region_id)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ origin_px: anchor }),
          }
        );
        setDoc(updated);
        setActiveRegionId(targetReg.region_id);
        setMode("inspect");
        setNotice(`Origin (0,0) for '${targetReg.name}' set at (${anchor.x_px}, ${anchor.y_px}) px.`);
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "trace_grid_x" || mode === "trace_grid_y") {
      const isX = mode === "trace_grid_x";
      const label = (isX ? nextGridXLabel : nextGridYLabel).trim();
      if (!label) {
        setError("Enter a Next Grid Label first.");
        return;
      }
      const rx0 = activeRegion ? activeRegion.x_px : 0;
      const ry0 = activeRegion ? activeRegion.y_px : 0;
      const rx1 = activeRegion ? activeRegion.x_px + activeRegion.width_px : activePage.width_px;
      const ry1 = activeRegion ? activeRegion.y_px + activeRegion.height_px : activePage.height_px;
      const p1 = isX ? { x_px: pt.x_px, y_px: ry0 } : { x_px: rx0, y_px: pt.y_px };
      const p2 = isX ? { x_px: pt.x_px, y_px: ry1 } : { x_px: rx1, y_px: pt.y_px };
      const payload = {
        page_number: activePage.page_number,
        region_id: activeRegionId || null,
        element_type: isX ? "grid_x" : "grid_y",
        label,
        p1,
        p2,
      };
      const prevIds = new Set((doc.grid_candidates || []).map((g) => g.id));
      const nextLabelAfter = nextGridLabel(label, isX ? "x" : "y");

      setBusy(true);
      setError("");
      try {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/manual-grid`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          }
        );
        const created =
          (updated.grid_candidates || []).find((g) => !prevIds.has(g.id)) ||
          updated.grid_candidates?.[updated.grid_candidates.length - 1];
        setDoc(updated);
        if (isX) setNextGridXLabel(nextLabelAfter);
        else setNextGridYLabel(nextLabelAfter);
        if (created?.id) {
          setUndoStack((prev) => [
            ...prev,
            {
              action: "add_grid",
              element_id: created.id,
              payload,
              prevNextLabel: label,
              nextLabelAfter,
            },
          ]);
          setRedoStack([]);
        }
        setNotice(`Traced ${isX ? "Grid X (V)" : "Grid Y (H)"} '${label}'.`);
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "stamp_master_grid") {
      const targetReg = activeRegion || pageRegions[0] || null;
      if (!targetReg) {
        setError("Select a target Plan Region before stamping the Master Grid.");
        return;
      }
      const anchor = snappedIntersection
        ? { x_px: snappedIntersection.x_px, y_px: snappedIntersection.y_px }
        : { x_px: pt.x_px, y_px: pt.y_px };
      setBusy(true);
      setError("");
      try {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions/${encodeURIComponent(targetReg.region_id)}/stamp-master-grid`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              anchor_px: anchor,
              clear_existing_grids: true,
            }),
          }
        );
        setDoc(updated);
        setMode("place_column");
        setNotice(
          `Stamped Master Grid onto '${targetReg.name}' at anchor (${anchor.x_px}, ${anchor.y_px}) px. Ready to snap columns!`
        );
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "place_column") {
      const targetPt = snappedIntersection
        ? { x_px: snappedIntersection.x_px, y_px: snappedIntersection.y_px }
        : { x_px: pt.x_px, y_px: pt.y_px };
      const gridRef = snappedIntersection ? snappedIntersection.gridRef : manualGridRef.trim();

      setBusy(true);
      setError("");
      try {
        const w = parseFloat(manualWidthMm) || 400;
        const d = parseFloat(manualDepthMm) || 400;
        const prevIds = new Set((doc.column_candidates || []).map((c) => c.id));
        const payload = {
          page_number: activePage.page_number,
          region_id: activeRegionId || null,
          x_px: targetPt.x_px,
          y_px: targetPt.y_px,
          grid: gridRef,
          width_mm: w,
          depth_mm: d,
          status: "approved",
        };
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/candidates/columns`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          }
        );
        setDoc(updated);
        const newest =
          (updated.column_candidates || []).find((c) => !prevIds.has(c.id)) ||
          updated.column_candidates[updated.column_candidates.length - 1];
        setSelectedId(newest?.id || null);
        if (newest?.id) {
          setUndoStack((prev) => [
            ...prev,
            { action: "add_column", element_id: newest.id, payload, label: newest.column_id || gridRef || "column" },
          ]);
          setRedoStack([]);
        }
        setNotice(
          snappedIntersection
            ? `Placed column ${newest?.column_id || ""} snapped to ${gridRef}.`
            : `Placed off-grid column ${newest?.column_id || ""} at (${targetPt.x_px}, ${targetPt.y_px}) px.`
        );
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "place_beam") {
      const clickPt = snappedIntersection
        ? { x_px: snappedIntersection.x_px, y_px: snappedIntersection.y_px }
        : { x_px: pt.x_px, y_px: pt.y_px };
      setError("");
      if (!beamStartPt) {
        setBeamStartPt(clickPt);
        setNotice(
          snappedIntersection
            ? `Beam start snapped to ${snappedIntersection.gridRef}. Click end point (column or grid intersection).`
            : `Beam start set at (${clickPt.x_px}, ${clickPt.y_px}) px. Click end point.`
        );
        return;
      }
      if (Math.hypot(clickPt.x_px - beamStartPt.x_px, clickPt.y_px - beamStartPt.y_px) < 4) {
        setError("Beam end point must be different from start point.");
        return;
      }
      setBusy(true);
      try {
        const prevIds = new Set((doc.beam_candidates || []).map((b) => b.id));
        const payload = {
          page_number: activePage.page_number,
          region_id: activeRegionId || null,
          x1_px: beamStartPt.x_px,
          y1_px: beamStartPt.y_px,
          x2_px: clickPt.x_px,
          y2_px: clickPt.y_px,
          member_type: newBeamType,
          status: "approved",
        };
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/candidates/beams`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          }
        );
        setDoc(updated);
        const newest =
          (updated.beam_candidates || []).find((b) => !prevIds.has(b.id)) ||
          updated.beam_candidates?.[updated.beam_candidates.length - 1];
        setSelectedId(newest?.id || null);
        if (newest?.id) {
          setUndoStack((prev) => [
            ...prev,
            { action: "add_beam", element_id: newest.id, payload, label: newest.beam_id || "beam" },
          ]);
          setRedoStack([]);
        }
        setBeamStartPt(null);
        setNotice(
          `Added diagonal beam ${newest?.beam_id || ""} (${newest?.length_m != null ? `${newest.length_m.toFixed(2)} m` : `${newest?.angle_deg || 0}°`}).`
        );
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "trace_chb_wall") {
      const clickPt = snappedIntersection
        ? { x_px: snappedIntersection.x_px, y_px: snappedIntersection.y_px }
        : { x_px: pt.x_px, y_px: pt.y_px };
      setError("");
      if (!chbStartPt) {
        setChbStartPt(clickPt);
        setNotice(`CHB Wall (${chbThicknessMm} mm) start set — click end point to save (Esc cancels).`);
        return;
      }
      if (Math.hypot(clickPt.x_px - chbStartPt.x_px, clickPt.y_px - chbStartPt.y_px) < 4) {
        setError("CHB wall end point must differ from start point.");
        return;
      }
      setBusy(true);
      try {
        const reg = pageRegions.find((r) => r.region_id === activeRegionId);
        const hVal = Math.max(0.5, Math.min(12.0, Number(chbHeightM) || 2.8));
        const prevIds = new Set((doc.chb_walls || []).map((w) => w.wall_id));
        const payload = {
          page_number: activePage.page_number,
          region_id: activeRegionId || null,
          floor_level: reg?.floor_level || "",
          start_px: { x_px: chbStartPt.x_px, y_px: chbStartPt.y_px },
          end_px: { x_px: clickPt.x_px, y_px: clickPt.y_px },
          thickness_mm: Number(chbThicknessMm),
          height_m: hVal,
          plastered: true,
          label: `${chbThicknessMm}mm CHB`,
        };
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/chb-walls`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          }
        );
        setDoc(updated);
        const newest =
          (updated.chb_walls || []).find((w) => !prevIds.has(w.wall_id)) ||
          updated.chb_walls?.[updated.chb_walls.length - 1];
        if (newest?.wall_id) {
          setUndoStack((prev) => [
            ...prev,
            { action: "add_chb_wall", element_id: newest.wall_id, payload, label: payload.label },
          ]);
          setRedoStack([]);
        }
        setChbStartPt(null);
        setNotice(`Tagged ${chbThicknessMm} mm CHB wall line (H=${hVal.toFixed(2)} m).`);
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "trace_opening") {
      const clickPt = snappedIntersection
        ? { x_px: snappedIntersection.x_px, y_px: snappedIntersection.y_px }
        : { x_px: pt.x_px, y_px: pt.y_px };

      // Close polygon if clicking near the first vertex (>= 3 vertices)
      if (openingVertices.length >= 3) {
        const first = openingVertices[0];
        const closeRadius = 16 / Math.max(pt.screenScale || 1, 0.05);
        if (Math.hypot(clickPt.x_px - first.x_px, clickPt.y_px - first.y_px) <= closeRadius) {
          await commitPolygonOpening(openingVertices);
          return;
        }
      }
      setOpeningVertices((prev) => [...prev, clickPt]);
    }
  }

  async function handleCanvasDoubleClick(e) {
    if (mode !== "trace_opening" || openingVertices.length < 3) return;
    e.preventDefault();
    e.stopPropagation();
    await commitPolygonOpening(openingVertices);
  }

  async function handleUpload(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const signal = startBusy(`Uploading ${file.name}...`);
    setError("");
    setNotice("");
    setLastTransferred(false);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const uploaded = await apiJson(`/api/projects/${pid}/pdf-imports`, {
        method: "POST",
        body: fd,
        signal,
      });
      setDoc(uploaded);
      const firstFloor = uploaded.pages.find(
        (p) => p.sheet_type === "floor_plan" || p.sheet_type === "structural_plan"
      );
      setPageNum(firstFloor ? firstFloor.page_number : 1);
      setMode("inspect");
      setNotice(
        `Uploaded ${uploaded.filename} (${uploaded.page_count} page${uploaded.page_count > 1 ? "s" : ""}, ${uploaded.regions?.length || 0} auto-region(s)).`
      );
      await loadImportsList(uploaded.doc_id, uploaded);
    } catch (err) {
      if (err?.name !== "AbortError") setError(err.message);
    } finally {
      stopBusy(signal);
    }
  }

  async function handleAppendPdf(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !doc) return;
    const prevCount = doc.page_count || doc.pages?.length || 0;
    const signal = startBusy(`Appending pages from ${file.name}...`);
    setError("");
    setNotice("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports?append=true&doc_id=${encodeURIComponent(doc.doc_id)}`,
        {
          method: "POST",
          body: fd,
          signal,
        }
      );
      setDoc(updated);
      const added = Math.max(0, (updated.page_count || 0) - prevCount);
      if (added > 0) {
        setPageNum(prevCount + 1);
      }
      setMode("inspect");
      setNotice(
        `Appended ${added} page${added === 1 ? "" : "s"} from ${file.name} (total: ${updated.page_count} pages). Existing tracings preserved.`
      );
      await loadImportsList(updated.doc_id, updated);
    } catch (err) {
      if (err?.name !== "AbortError") setError(err.message);
    } finally {
      stopBusy(signal);
    }
  }

  async function handleUploadCad(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const signal = startBusy(`Importing CAD ${file.name}...`);
    setError("");
    setNotice("");
    setLastTransferred(false);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const uploaded = await apiJson(`/api/projects/${pid}/pdf-imports/upload-cad`, {
        method: "POST",
        body: fd,
        signal,
      });
      setDoc(uploaded);
      setPageNum(1);
      setMode("inspect");
      setNotice(
        `Imported CAD ${uploaded.filename}: ${uploaded.grid_candidates?.length || 0} grid line(s), ` +
          `${uploaded.column_candidates?.length || 0} column(s), ${uploaded.openings?.length || 0} opening(s) ` +
          `extracted at exact CAD precision (scale pre-confirmed).`
      );
      await loadImportsList(uploaded.doc_id, uploaded);
    } catch (err) {
      if (err?.name !== "AbortError") setError(err.message);
    } finally {
      stopBusy(signal);
    }
  }

  async function handleUploadStaad(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const signal = startBusy(`Importing STAAD ${file.name}...`);
    setError("");
    setNotice("");
    setLastTransferred(false);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const uploaded = await apiJson(`/api/projects/${pid}/pdf-imports/upload-staad`, {
        method: "POST",
        body: fd,
        signal,
      });
      setDoc(uploaded);
      setPageNum(1);
      setMode("inspect");
      clearSelection();
      setNotice(
        `Imported STAAD ${uploaded.filename}: ${uploaded.page_count} sheet(s), ` +
          `${uploaded.detected_levels?.length || 0} floor level(s), ${uploaded.column_candidates?.length || 0} column(s). ` +
          `Click Transfer to Project to sync exact 1:1 STAAD nodes, members, supports & sections into Module 03/04.`
      );
      await loadImportsList(uploaded.doc_id, uploaded);
    } catch (err) {
      if (err?.name !== "AbortError") setError(err.message);
    } finally {
      stopBusy(signal);
    }
  }

  function handleDeleteImport() {
    if (!doc || busy) return;
    setDeleteImportConfirm({ doc_id: doc.doc_id, filename: doc.filename });
  }

  async function executeDeleteImport(target) {
    if (!target || busy) return;
    setDeleteImportConfirm(null);
    const signal = startBusy(`Deleting ${target.filename}...`);
    setError("");
    setNotice("");
    try {
      await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(target.doc_id)}`,
        { method: "DELETE" }
      );
      setLastTransferred(false);
      setNotice(`Deleted import '${target.filename}'.`);
      await loadImportsList(null);
    } catch (err) {
      if (err?.name !== "AbortError") setError(err.message);
    } finally {
      stopBusy(signal);
    }
  }

  async function handleSelectDoc(docId) {
    if (!docId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const full = await apiJson(`/api/projects/${pid}/pdf-imports/${encodeURIComponent(docId)}`);
      setDoc(full);
      setPageNum(1);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleChangePageType(newSheetType) {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sheet_type: newSheetType }),
        }
      );
      setDoc(updated);
      setNotice(`Page ${activePage.page_number} type set to ${newSheetType}.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteRegion(regionId) {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions/${encodeURIComponent(regionId)}`,
        { method: "DELETE" }
      );
      setDoc(updated);
      if (activeRegionId === regionId) setActiveRegionId("");
      setNotice("Deleted plan region.");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleUpdateRegionMeta(regionId, patch) {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions/${encodeURIComponent(regionId)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        }
      );
      setDoc(updated);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleLockMasterGrid() {
    if (!doc || !activeRegionId) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/master-grid`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_region_id: activeRegionId }),
        }
      );
      setDoc(updated);
      const mg = updated.master_grid;
      setNotice(
        `Master Grid locked (${mg.grid_x_m.length} X-grids × ${mg.grid_y_m.length} Y-grids). Switch to another floor region and click 'Stamp Master Grid'.`
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleCopyOpenings() {
    if (!doc || !activeRegionId || !copyOpeningsSourceId) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions/${encodeURIComponent(activeRegionId)}/copy-openings`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_region_id: copyOpeningsSourceId }),
        }
      );
      setDoc(res.document);
      setNotice(res.notice);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function applyGridNextLabel(elementType, labelValue) {
    if (elementType === "grid_x") setNextGridXLabel(labelValue);
    else setNextGridYLabel(labelValue);
  }

  async function handleUndoGrid() {
    if (!doc || busy || undoStack.length === 0) return;
    const entry = undoStack[undoStack.length - 1];
    setBusy(true);
    setError("");
    try {
      if (entry.action === "add_grid") {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/${encodeURIComponent(entry.element_id)}`,
          { method: "DELETE" }
        );
        setDoc(updated);
        applyGridNextLabel(entry.payload.element_type, entry.prevNextLabel);
        setUndoStack((prev) => prev.slice(0, -1));
        setRedoStack((prev) => [...prev, entry]);
        setNotice(`Undid manual grid '${entry.payload.label}'.`);
      } else if (entry.action === "delete_grid") {
        const prevIds = new Set((doc.grid_candidates || []).map((g) => g.id));
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/manual-grid`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(entry.payload),
          }
        );
        const recreated =
          (updated.grid_candidates || []).find((g) => !prevIds.has(g.id)) ||
          updated.grid_candidates?.[updated.grid_candidates.length - 1];
        setDoc(updated);
        applyGridNextLabel(entry.payload.element_type, entry.prevNextLabel);
        setUndoStack((prev) => prev.slice(0, -1));
        setRedoStack((prev) => [
          ...prev,
          { ...entry, element_id: recreated?.id || entry.element_id },
        ]);
        setNotice(`Restored deleted grid '${entry.payload.label}'.`);
      } else if (entry.action === "add_column" || entry.action === "add_beam") {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/${encodeURIComponent(entry.element_id)}`,
          { method: "DELETE" }
        );
        setDoc(updated);
        setUndoStack((prev) => prev.slice(0, -1));
        setRedoStack((prev) => [...prev, entry]);
        setNotice(`Undid ${entry.action === "add_column" ? "column" : "beam"} '${entry.label}'.`);
      } else if (entry.action === "add_opening") {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/openings/${encodeURIComponent(entry.element_id)}`,
          { method: "DELETE" }
        );
        setDoc(updated);
        setUndoStack((prev) => prev.slice(0, -1));
        setRedoStack((prev) => [...prev, entry]);
        setNotice(`Undid opening '${entry.label}'.`);
      } else if (entry.action === "add_chb_wall") {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/chb-walls/${encodeURIComponent(entry.element_id)}`,
          { method: "DELETE" }
        );
        setDoc(updated);
        setUndoStack((prev) => prev.slice(0, -1));
        setRedoStack((prev) => [...prev, entry]);
        setNotice(`Undid CHB wall '${entry.label}'.`);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRedoGrid() {
    if (!doc || busy || redoStack.length === 0) return;
    const entry = redoStack[redoStack.length - 1];
    setBusy(true);
    setError("");
    try {
      if (entry.action === "add_grid") {
        const prevIds = new Set((doc.grid_candidates || []).map((g) => g.id));
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/manual-grid`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(entry.payload),
          }
        );
        const recreated =
          (updated.grid_candidates || []).find((g) => !prevIds.has(g.id)) ||
          updated.grid_candidates?.[updated.grid_candidates.length - 1];
        setDoc(updated);
        applyGridNextLabel(entry.payload.element_type, entry.nextLabelAfter);
        setRedoStack((prev) => prev.slice(0, -1));
        setUndoStack((prev) => [
          ...prev,
          { ...entry, element_id: recreated?.id || entry.element_id },
        ]);
        setNotice(`Redid manual grid '${entry.payload.label}'.`);
      } else if (entry.action === "delete_grid") {
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/${encodeURIComponent(entry.element_id)}`,
          { method: "DELETE" }
        );
        setDoc(updated);
        applyGridNextLabel(entry.payload.element_type, entry.nextLabelAfter);
        setRedoStack((prev) => prev.slice(0, -1));
        setUndoStack((prev) => [...prev, entry]);
        setNotice(`Redid delete of grid '${entry.payload.label}'.`);
      } else if (entry.action === "add_column") {
        const prevIds = new Set((doc.column_candidates || []).map((c) => c.id));
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/candidates/columns`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(entry.payload),
          }
        );
        const recreated =
          (updated.column_candidates || []).find((c) => !prevIds.has(c.id)) ||
          updated.column_candidates?.[updated.column_candidates.length - 1];
        setDoc(updated);
        setRedoStack((prev) => prev.slice(0, -1));
        setUndoStack((prev) => [...prev, { ...entry, element_id: recreated?.id || entry.element_id }]);
        setNotice(`Redid column '${entry.label}'.`);
      } else if (entry.action === "add_beam") {
        const prevIds = new Set((doc.beam_candidates || []).map((b) => b.id));
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/candidates/beams`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(entry.payload),
          }
        );
        const recreated =
          (updated.beam_candidates || []).find((b) => !prevIds.has(b.id)) ||
          updated.beam_candidates?.[updated.beam_candidates.length - 1];
        setDoc(updated);
        setRedoStack((prev) => prev.slice(0, -1));
        setUndoStack((prev) => [...prev, { ...entry, element_id: recreated?.id || entry.element_id }]);
        setNotice(`Redid beam '${entry.label}'.`);
      } else if (entry.action === "add_opening") {
        const prevIds = new Set((doc.openings || []).map((o) => o.opening_id));
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/openings`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(entry.payload),
          }
        );
        const recreated =
          (updated.openings || []).find((o) => !prevIds.has(o.opening_id)) ||
          updated.openings?.[updated.openings.length - 1];
        setDoc(updated);
        setRedoStack((prev) => prev.slice(0, -1));
        setUndoStack((prev) => [...prev, { ...entry, element_id: recreated?.opening_id || entry.element_id }]);
        setNotice(`Redid opening '${entry.label}'.`);
      } else if (entry.action === "add_chb_wall") {
        const prevIds = new Set((doc.chb_walls || []).map((w) => w.wall_id));
        const updated = await apiJson(
          `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/chb-walls`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(entry.payload),
          }
        );
        const recreated =
          (updated.chb_walls || []).find((w) => !prevIds.has(w.wall_id)) ||
          updated.chb_walls?.[updated.chb_walls.length - 1];
        setDoc(updated);
        setRedoStack((prev) => prev.slice(0, -1));
        setUndoStack((prev) => [...prev, { ...entry, element_id: recreated?.wall_id || entry.element_id }]);
        setNotice(`Redid CHB wall '${entry.label}'.`);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function handleClearRegionGrids() {
    if (!doc || !activeRegion || busy) return;
    const regionGridCount = (doc.grid_candidates || []).filter(
      (g) => g.region_id === activeRegion.region_id
    ).length;
    if (regionGridCount === 0) {
      setNotice(`Region '${activeRegion.name}' has no grid lines to clear.`);
      return;
    }
    setClearGridsConfirm({
      regionId: activeRegion.region_id,
      regionName: activeRegion.name,
      count: regionGridCount,
    });
  }

  async function executeClearRegionGrids(confirmTarget) {
    if (!doc || !confirmTarget || busy) return;
    setClearGridsConfirm(null);
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/regions/${encodeURIComponent(confirmTarget.regionId)}/grids`,
        { method: "DELETE" }
      );
      setDoc(updated);
      setUndoStack((prev) => prev.filter((e) => e.payload?.region_id !== confirmTarget.regionId));
      setRedoStack((prev) => prev.filter((e) => e.payload?.region_id !== confirmTarget.regionId));
      setNotice(`Cleared ${confirmTarget.count} grid line(s) from '${confirmTarget.regionName}'.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteElement(elementId) {
    if (!doc) return;
    const existingGrid = (doc.grid_candidates || []).find((g) => g.id === elementId) || null;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/${encodeURIComponent(elementId)}`,
        { method: "DELETE" }
      );
      setDoc(updated);
      if (existingGrid) {
        const isX = existingGrid.axis === "x";
        const curNext = isX ? nextGridXLabel : nextGridYLabel;
        setUndoStack((prev) => [
          ...prev,
          {
            action: "delete_grid",
            element_id: existingGrid.id,
            payload: {
              page_number: existingGrid.page_number,
              region_id: existingGrid.region_id || null,
              element_type: isX ? "grid_x" : "grid_y",
              label: existingGrid.label,
              p1: { x_px: existingGrid.x1_px, y_px: existingGrid.y1_px },
              p2: { x_px: existingGrid.x2_px, y_px: existingGrid.y2_px },
            },
            prevNextLabel: curNext,
            nextLabelAfter: curNext,
          },
        ]);
        setRedoStack([]);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteOpening(openingId) {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/openings/${encodeURIComponent(openingId)}`,
        { method: "DELETE" }
      );
      setDoc(updated);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteLevel(levelId) {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/levels/${encodeURIComponent(levelId)}`,
        { method: "DELETE" }
      );
      setDoc(updated);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteSelected() {
    if (!doc || busy) return;
    const ids = selectedIds.length > 0 ? [...selectedIds] : selectedId ? [selectedId] : [];
    if (ids.length === 0) return;

    const openingSet = new Set((doc.openings || []).map((o) => o.opening_id));
    const wallSet = new Set((doc.chb_walls || []).map((w) => w.wall_id));
    const levelSet = new Set((doc.detected_levels || []).map((l) => l.level_id));
    const elementSet = new Set([
      ...(doc.grid_candidates || []).map((g) => g.id),
      ...(doc.column_candidates || []).map((c) => c.id),
      ...(doc.beam_candidates || []).map((b) => b.id),
    ]);

    setBusy(true);
    setError("");
    let latest = doc;
    let deletedCount = 0;
    try {
      for (const id of ids) {
        let url = null;
        if (elementSet.has(id)) {
          url = `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/elements/${encodeURIComponent(id)}`;
        } else if (openingSet.has(id)) {
          url = `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/openings/${encodeURIComponent(id)}`;
        } else if (wallSet.has(id)) {
          url = `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/chb-walls/${encodeURIComponent(id)}`;
        } else if (levelSet.has(id)) {
          url = `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/levels/${encodeURIComponent(id)}`;
        }
        if (!url) continue;
        latest = await apiJson(url, { method: "DELETE" });
        deletedCount += 1;
      }
      if (deletedCount > 0) {
        setDoc(latest);
        setNotice(`Deleted ${deletedCount} selected element(s).`);
      }
      clearSelection();
    } catch (err) {
      if (latest !== doc) setDoc(latest);
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleApplyCalibration(confirmImmediately = false) {
    if (!doc || !activePage || !calP1 || !calP2) {
      setError("Click two points on the plan image first.");
      return;
    }
    const distVal = parseFloat(knownDist);
    if (!Number.isFinite(distVal) || distVal <= 0) {
      setError("Enter a positive known distance.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/calibrate`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            p1: calP1,
            p2: calP2,
            known_distance: distVal,
            unit,
            confirmed: confirmImmediately,
          }),
        }
      );
      setDoc(updated);
      const cal = updated.calibrations[String(activePage.page_number)];
      setNotice(
        `Scale ${confirmImmediately ? "confirmed" : "calibrated"}: ${cal.real_distance_m} m over ${cal.pixel_distance} px (${cal.meters_per_px.toFixed(6)} m/px).`
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmCalibration() {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/confirm-calibration`,
        { method: "POST" }
      );
      setDoc(updated);
      setNotice(`Page ${activePage.page_number} scale calibration confirmed by engineer.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRunExtraction({ detectGrids = true, detectColumns = true } = {}) {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    try {
      const minSpanVal = Math.min(100, Math.max(1, parseFloat(minSpanPct) || 28));
      const borderMarginVal = Math.min(40, Math.max(0, parseFloat(borderMarginPct) || 4));
      const clusterTolVal = Math.min(100, Math.max(1, parseFloat(clusterTolPx) || 8));
      const minColVal = Math.min(5, Math.max(0.05, parseFloat(minColSizeM) || 0.18));
      const maxColVal = Math.min(10, Math.max(minColVal + 0.05, parseFloat(maxColSizeM) || 1.1));
      const minFillVal = Math.min(100, Math.max(0, parseFloat(minColFillPct) || 35));
      const maxAspectVal = Math.min(10, Math.max(1, parseFloat(maxColAspect) || 2.5));

      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/extract`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            method,
            replace_unreviewed: true,
            region_id: activeRegionId || null,
            options: {
              min_span_ratio: Number((minSpanVal / 100).toFixed(4)),
              border_margin_ratio: Number((borderMarginVal / 100).toFixed(4)),
              cluster_tolerance_px: clusterTolVal,
              merge_dashed_segments: mergeDashed,
              detect_grid_labels: detectLabels,
              require_grid_label: requireGridLabel,
              detect_grids: detectGrids,
              detect_columns: detectColumns,
              detect_diagonal_beams: detectDiagonalBeams,
              column_fill_mode: columnFillMode,
              min_column_size_m: Number(minColVal.toFixed(3)),
              max_column_size_m: Number(maxColVal.toFixed(3)),
              column_min_fill_ratio: Number((minFillVal / 100).toFixed(4)),
              column_max_aspect_ratio: Number(maxAspectVal.toFixed(2)),
              require_near_grid: requireNearGrid,
            },
          }),
        }
      );
      setDoc(res.document);
      setMode("inspect");
      setNotice(
        res.notice ||
          `Detection (${res.method_used}) found ${res.grids_detected} grids and ${res.columns_detected} columns.`
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleAddManualLevel(e) {
    e.preventDefault();
    if (!doc || !activePage || !manualLvlName.trim()) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/levels`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            page_number: activePage.page_number,
            name: manualLvlName.trim(),
            elevation_m: parseFloat(manualLvlElev) || 0.0,
            y_px: manualLvlYPx || 0.0,
            engineer_approved: manualLvlApprove,
          }),
        }
      );
      setDoc(updated);
      setManualLvlName("");
      setManualLvlYPx(0);
      if (mode === "pick_datum") setMode("inspect");
      setNotice(`Added manual level '${manualLvlName.trim()}'.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleExtractLevels(regionId = null) {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    try {
      const fetchOpts = regionId
        ? {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ region_id: regionId }),
          }
        : { method: "POST" };
      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/extract-levels`,
        fetchOpts
      );
      setDoc(res.document);
      setNotice(res.notice || `Extracted ${res.levels_detected} floor level(s).`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSmartScanPage() {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/smart-scan`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            region_id: activeRegionId || null,
            auto_calibrate: true,
            detect_openings: true,
            auto_snap_and_clean: true,
            infer_levels_if_empty: true,
          }),
        }
      );
      setDoc(res.document);
      setNotice(res.notice || "Smart Auto-Scan completed.");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handlePropagateMasterGridAll() {
    if (!doc || !activeRegionId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/propagate-master-grid-all`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source_region_id: activeRegionId,
            probe_columns: true,
          }),
        }
      );
      setDoc(res.document);
      setNotice(res.notice || "Propagated Master Grid to all floor regions.");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleApplyCadLayers() {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/cad-layers`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ selected_layers: cadLayerDraft }),
        }
      );
      setDoc(updated);
      setImgRevision((v) => v + 1);
      setNotice(
        `Applied ${cadLayerDraft.length} DXF layer(s) and re-rendered sheet preview. Re-run detection if you want to refresh candidates.`
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleQuickSetUnit(newUnit) {
    if (!doc || !activePage || !newUnit) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/set-unit`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ unit: newUnit, page_number: activePage.page_number }),
        }
      );
      setDoc(updated);
      setUnit(newUnit);
      setNotice(`Drawing unit overridden to '${newUnit}' and all page coordinates recalculated in meters.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleUpdateLevel(levelId, patch) {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/levels/${encodeURIComponent(levelId)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        }
      );
      setDoc(updated);
      setLevelEdits((prev) => {
        const next = { ...prev };
        delete next[levelId];
        return next;
      });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleTransferLevels() {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/transfer-levels`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            page_number: activePage.page_number,
            replace_existing: true,
          }),
        }
      );
      setDoc(res.document);
      if (Array.isArray(res.project?.levels)) {
        setProjectLevels([...res.project.levels].sort((a, b) => a.elevation_m - b.elevation_m));
      } else {
        loadProjectLevels();
      }
      setNotice(res.notice);
      if (onTransferred) onTransferred(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleReviewCandidate(candidateId, patch) {
    if (!doc) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/candidates/${encodeURIComponent(candidateId)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        }
      );
      setDoc(updated);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleBulkReview(status) {
    if (!doc) return;
    const ids = [...pageGrids, ...pageCols, ...pageBeams].map((x) => x.id);
    if (ids.length === 0) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/candidates/bulk-review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ candidate_ids: ids, status }),
        }
      );
      setDoc(updated);
      setNotice(`Marked ${ids.length} candidate(s) on page ${pageNum} as ${status}.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSnapAndClean({ snapColumns = true, mergeDuplicates = true } = {}) {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    try {
      const tol = Math.min(2000, Math.max(10, parseFloat(snapTolMm) || 120));
      const updated = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/snap-and-clean`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            page_number: activePage.page_number,
            region_id: activeRegionId || null,
            snap_tolerance_mm: tol,
            merge_grid_tolerance_mm: Math.min(tol, 150),
            merge_column_tolerance_mm: Math.min(tol, 200),
            snap_columns: snapColumns,
            merge_duplicates: mergeDuplicates,
          }),
        }
      );
      setDoc(updated);
      setHighlightedCandIds([]);
      setNotice(
        snapColumns && mergeDuplicates
          ? `Snapped columns & beams to grids and merged duplicates (tol ${tol} mm).`
          : snapColumns
          ? `Snapped columns & diagonal beam endpoints to grid intersections (tol ${tol} mm).`
          : `Merged duplicate grids and overlapping columns (tol ${tol} mm).`
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSnapSingleColumn(col) {
    if (!doc || gridIntersections.length === 0) return;
    let best = null;
    let bestDist = Infinity;
    for (const inter of gridIntersections) {
      const d = Math.hypot(col.x_px - inter.x_px, col.y_px - inter.y_px);
      if (d < bestDist) {
        bestDist = d;
        best = inter;
      }
    }
    if (!best) return;
    await handleReviewCandidate(col.id, {
      x_px: best.x_px,
      y_px: best.y_px,
      grid: best.gridRef,
    });
    setNotice(`Snapped ${col.column_id} to grid intersection ${best.gridRef}.`);
  }

  async function handleTransfer() {
    if (!doc || !activePage) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiJson(
        `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/transfer`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            page_number: activePage.page_number,
            region_id: activeRegionId || null,
            merge_mode: mergeMode,
            auto_add_roof_level: autoAddRoof,
            roof_framing_style: roofFramingStyle,
            default_roof_height_m: Math.min(10.0, Math.max(1.0, parseFloat(defaultRoofHeightM) || 3.0)),
          }),
        }
      );
      setDoc(res.document);
      setNotice(res.notice);
      setLastTransferred(true);
      if (onTransferred) {
        onTransferred(res);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const hasConfirmedScale = Boolean(
    activeCalibration?.confirmed ||
      (doc?.master_grid && doc.calibrations?.[String(doc.master_grid.source_page_number)]?.confirmed)
  );
  const totalApprovedToTransfer = counts.approved + counts.approvedOpenings;
  const canTransfer = Boolean(hasConfirmedScale && totalApprovedToTransfer > 0 && !busy);
  const canLockMaster = Boolean(
    activeRegion && activeCalibration && (activeRegion.origin_px || activeCalibration.origin_px) && counts.approvedGrids > 0 && !busy
  );
  const footprintSummary = useMemo(() => {
    const xs = activeRegionGrids
      .filter((g) => g.axis === "x" && typeof g.coord_m === "number" && Number.isFinite(g.coord_m))
      .map((g) => g.coord_m)
      .sort((a, b) => a - b);
    const ys = activeRegionGrids
      .filter((g) => g.axis === "y" && typeof g.coord_m === "number" && Number.isFinite(g.coord_m))
      .map((g) => g.coord_m)
      .sort((a, b) => a - b);
    const colXs = pageCols
      .filter((c) => c.status !== "rejected" && typeof c.x_m === "number" && Number.isFinite(c.x_m))
      .map((c) => c.x_m)
      .sort((a, b) => a - b);
    const colYs = pageCols
      .filter((c) => c.status !== "rejected" && typeof c.y_m === "number" && Number.isFinite(c.y_m))
      .map((c) => c.y_m)
      .sort((a, b) => a - b);

    const xVals = xs.length >= 2 ? xs : colXs;
    const yVals = ys.length >= 2 ? ys : colYs;
    const xSpan = xVals.length >= 2 ? xVals[xVals.length - 1] - xVals[0] : 0;
    const ySpan = yVals.length >= 2 ? yVals[yVals.length - 1] - yVals[0] : 0;

    const bays = [];
    for (let i = 1; i < xs.length; i++) {
      const d = xs[i] - xs[i - 1];
      if (d > 1e-4) bays.push(d);
    }
    for (let i = 1; i < ys.length; i++) {
      const d = ys[i] - ys[i - 1];
      if (d > 1e-4) bays.push(d);
    }
    const minBay = bays.length > 0 ? Math.min(...bays) : null;
    const maxBay = bays.length > 0 ? Math.max(...bays) : null;

    const hasSpan = xSpan > 0 || ySpan > 0;
    const maxSpan = Math.max(xSpan, ySpan);
    const unitMismatch =
      hasSpan &&
      (maxSpan < 1.5 ||
        maxSpan > 250.0 ||
        (minBay !== null && minBay < 0.5) ||
        (maxBay !== null && maxBay > 30.0));

    return { hasSpan, xSpan, ySpan, minBay, maxBay, unitMismatch };
  }, [activeRegionGrids, pageCols]);

  const imageUrl =
    doc && activePage
      ? apiUrl(`/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/pages/${activePage.page_number}/image${
          imgRevision > 0 ? `?v=${imgRevision}` : ""
        }`)
      : null;

  // Inverse zoom scale for crisp overlays at high magnification
  const invZ = 1 / Math.max(zoom, 0.5);

  return (
    <section className="pdf-importer">
      <div className="pdf-topbar">
        <div>
          <label>MODULE 02 · PDF PLAN IMPORTER</label>
          <h2>
            {project.project_name} <small>({project.project_id})</small>
          </h2>
        </div>
        <div className="pdf-topbar-actions">
          <label className="pdf-upload-btn">
            {busy ? "Working..." : "Upload PDF Plan"}
            <input
              type="file"
              accept=".pdf,application/pdf"
              disabled={busy}
              onChange={handleUpload}
            />
          </label>
          {doc && (
            <label
              className="pdf-upload-btn"
              style={{ background: "#1e293b", borderColor: "#38bdf8", color: "#e0f2fe" }}
              title="Append additional PDF pages (e.g., 2nd floor, elevations, structural plans) into this document"
            >
              {busy ? "Working..." : "Append PDF Pages"}
              <input
                type="file"
                accept=".pdf,application/pdf"
                disabled={busy}
                onChange={handleAppendPdf}
              />
            </label>
          )}
          <label className="pdf-upload-btn cad-upload-btn" title="Exact millimeter CAD extraction">
            {busy ? "Working..." : "Upload CAD (.dxf / .dwg)"}
            <input
              type="file"
              accept=".dxf,.dwg"
              disabled={busy}
              onChange={handleUploadCad}
            />
          </label>
          <label
            className="pdf-upload-btn staad-upload-btn"
            title="Import STAAD.Pro .std model directly into Module 02 & exact 1:1 Module 03/04 geometry + sections"
          >
            {busy ? "Working..." : "Upload STAAD (.std)"}
            <input
              type="file"
              accept=".std,.STD,.txt"
              disabled={busy}
              onChange={handleUploadStaad}
            />
          </label>
          <span className="pdf-badge class-vector" title="CAD uploads skip raster detection">
            CAD = exact mm extraction
          </span>
          {imports.length > 0 && (
            <select
              className="pdf-select"
              aria-label="Select imported PDF or CAD document"
              value={doc?.doc_id || ""}
              onChange={(e) => handleSelectDoc(e.target.value)}
              disabled={busy}
            >
              {imports.map((item) => (
                <option key={item.doc_id} value={item.doc_id}>
                  {item.filename} ({item.page_count}p · {item.doc_id})
                </option>
              ))}
            </select>
          )}
          {doc && (
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={handleDeleteImport}
              title="Permanently delete this imported PDF/CAD document"
            >
              Delete Import
            </button>
          )}
          <button className="secondary" onClick={onClose}>
            Back to Dashboard
          </button>
        </div>
      </div>

      {busy && busyOp && (
        <div
          className="notice"
          style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}
        >
          <span>{busyOp}</span>
          <button type="button" className="secondary" onClick={cancelBusy}>
            Cancel
          </button>
        </div>
      )}
      {error && <div className="pdf-alert error" role="alert" aria-live="assertive">{error}</div>}
      {notice && (
        <div
          className="notice"
          role="status"
          aria-live="polite"
          style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}
        >
          <span>{notice}</span>
          {lastTransferred && onOpenGeometry && (
            <button type="button" className="primary" onClick={onOpenGeometry}>
              Open Module 03: 3D Geometry →
            </button>
          )}
        </div>
      )}

      {!doc || !activePage ? (
        <div className="pdf-empty">
          <h3>No PDF plan uploaded yet</h3>
          <p>
            Upload a multi-page architectural or structural PDF set to auto-classify sheets (Cover,
            Floor Plans, Elevations, Sections, Schedules), zoom &amp; pan with precision, lock a
            Master Grid, snap columns, trace polygon floor openings, and transfer approved geometry.
          </p>
        </div>
      ) : (
        <>
          {/* Architectural Set Page Navigator Strip */}
          <div className="pdf-page-strip" role="navigation" aria-label="PDF Sheet Navigator">
            {doc.pages.map((pg) => {
              const badge = sheetBadgeInfo(pg);
              const isActive = pg.page_number === activePage.page_number;
              return (
                <button
                  key={pg.page_number}
                  type="button"
                  className={`pdf-sheet-pill ${isActive ? "active" : ""} ${badge.cls}`}
                  onClick={() => { setActiveRegionId(""); setPageNum(pg.page_number); }}
                  title={pg.sheet_title || `Page ${pg.page_number}`}
                >
                  <span className="sheet-num">
                    {pg.sheet_number || `P${pg.page_number}`}
                  </span>
                  <span className={`sheet-tag ${badge.cls}`}>{badge.label}</span>
                </button>
              );
            })}
          </div>

          <div className="pdf-workspace">
            {/* Left / Main Canvas Column */}
            <div className="pdf-canvas-col">
              {/* Page Header & Zoom Toolbar */}
              <div className="pdf-toolbar">
                <div className="pdf-pager">
                  <button
                    className="secondary"
                    disabled={busy || pageNum <= 1}
                    onClick={() => { setActiveRegionId(""); setPageNum((p) => Math.max(1, p - 1)); }}
                  >
                    Prev
                  </button>
                  <span className="pdf-page-label">
                    {activePage.sheet_number ? `${activePage.sheet_number} · ` : ""}
                    Page {activePage.page_number} / {doc.page_count}
                  </span>
                  <button
                    className="secondary"
                    disabled={busy || pageNum >= doc.page_count}
                    onClick={() => { setActiveRegionId(""); setPageNum((p) => Math.min(doc.page_count, p + 1)); }}
                  >
                    Next
                  </button>
                  <span className={`pdf-badge class-${activePage.classification}`}>
                    {activePage.classification.toUpperCase()}
                  </span>
                  <select
                    className={`pdf-type-select ${sheetBadgeInfo(activePage).cls}`}
                    value={activePage.sheet_type || "unknown"}
                    onChange={(e) => handleChangePageType(e.target.value)}
                    disabled={busy}
                    aria-label="Override page sheet type"
                  >
                    {SHEET_TYPE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                  {activePage.sheet_title && (
                    <span className="pdf-meta-dim" title={activePage.sheet_title}>
                      {activePage.sheet_title}
                    </span>
                  )}
                </div>

                {/* Precision Zoom Controls */}
                <div className="pdf-zoom-bar">
                  <button
                    type="button"
                    className="mini-btn"
                    onClick={() => zoomBy(1 / 1.25)}
                    aria-label="Zoom out"
                    title="Zoom out"
                  >
                    -
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    onClick={() => {
                      setZoom(1);
                      setPan({ x: 0, y: 0 });
                    }}
                    aria-label={`Reset zoom from ${Math.round(zoom * 100)}% to 100%`}
                    title="Reset to 100%"
                  >
                    {Math.round(zoom * 100)}%
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    onClick={() => zoomBy(1.25)}
                    aria-label="Zoom in"
                    title="Zoom in"
                  >
                    +
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    onClick={resetView}
                    aria-label="Fit to viewport"
                    title="Fit to viewport"
                  >
                    Fit
                  </button>
                  {hoverPt && (
                    <span className="pdf-cursor-readout">
                      {hoverMeters
                        ? `(${hoverMeters.x_m}, ${hoverMeters.y_m}) m`
                        : `(${Math.round(hoverPt.x_px)}, ${Math.round(hoverPt.y_px)}) px`}
                    </span>
                  )}
                </div>
              </div>

              {/* Unified Tracing & Master Grid Mode Toolbar */}
              {!isElevationOrSection && (
                <div className="pdf-modes-bar">
                  <div className="pdf-modes">
                    <button
                      className={`secondary ${mode === "inspect" ? "active" : ""}`}
                      onClick={() => {
                        setMode("inspect");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                      }}
                    >
                      Inspect (Pan)
                    </button>
                    <button
                      className={`secondary ${mode === "calibrate" ? "active" : ""}`}
                      onClick={() => {
                        setMode("calibrate");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                      }}
                    >
                      Calibrate (2-Pt)
                    </button>
                    <button
                      className={`secondary ${mode === "draw_region" ? "active" : ""}`}
                      onClick={() => {
                        setMode("draw_region");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                      }}
                    >
                      Draw Region
                    </button>
                    <button
                      className={`secondary ${mode === "set_origin" ? "active" : ""}`}
                      onClick={() => {
                        setMode("set_origin");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                      }}
                    >
                      Set Origin (0,0)
                    </button>
                    <button
                      className={`secondary ${mode === "trace_grid_x" ? "active" : ""}`}
                      onClick={() => {
                        setMode("trace_grid_x");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                      }}
                    >
                      Trace Grid X (V)
                    </button>
                    <button
                      className={`secondary ${mode === "trace_grid_y" ? "active" : ""}`}
                      onClick={() => {
                        setMode("trace_grid_y");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                      }}
                    >
                      Trace Grid Y (H)
                    </button>
                    <button
                      className={`secondary ${mode === "stamp_master_grid" ? "active" : ""}`}
                      disabled={!doc.master_grid}
                      title={
                        doc.master_grid
                          ? "Click the reference grid intersection on this floor to stamp the locked Master Grid"
                          : "Lock a Master Grid from a calibrated floor region first"
                      }
                      onClick={() => {
                        setMode("stamp_master_grid");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                        setNotice(
                          "Stamp Master Grid mode: click the reference intersection (e.g. Grid A-1') on this floor region."
                        );
                      }}
                    >
                      Stamp Master Grid
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy || !activeRegionId || (doc.regions || []).filter((r) => r.region_type === "plan").length < 2}
                      title="1-click copy approved grids from this floor region to all other floor regions and probe columns"
                      onClick={handlePropagateMasterGridAll}
                    >
                      Propagate to All Floors
                    </button>
                    <button
                      className={`secondary ${mode === "place_column" ? "active" : ""}`}
                      onClick={() => {
                        setMode("place_column");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                        setBeamStartPt(null);
                      }}
                    >
                      Place Column
                    </button>
                    <button
                      className={`secondary ${mode === "place_beam" ? "active" : ""}`}
                      onClick={() => {
                        setMode("place_beam");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                        setBeamStartPt(null);
                        setNotice(
                          "Draw Diagonal Beam: click start column/grid intersection, then click end point (Shift bypasses snap, Esc cancels)."
                        );
                      }}
                    >
                      Draw Diagonal Beam
                    </button>
                    <button
                      className={`secondary ${mode === "trace_opening" ? "active" : ""}`}
                      onClick={() => {
                        setMode("trace_opening");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                        setChbStartPt(null);
                        setNotice(
                          "Trace Opening: click vertices around the opening. Click first vertex, double-click, or press Enter to close (Backspace=undo, Esc=cancel)."
                        );
                      }}
                    >
                      Trace Opening (Polygon)
                    </button>
                    <button
                      className={`secondary ${mode === "trace_chb_wall" ? "active" : ""}`}
                      onClick={() => {
                        setMode("trace_chb_wall");
                        setRegionCorner1(null);
                        setOpeningVertices([]);
                        setBeamStartPt(null);
                        setChbStartPt(null);
                        setNotice(
                          `Trace CHB Wall (${chbThicknessMm} mm): click start and end points along a wall line (Esc cancels).`
                        );
                      }}
                    >
                      Trace CHB Wall
                    </button>
                    {mode !== "trace_grid_x" && mode !== "trace_grid_y" && (
                      <div className="pdf-history-group">
                        <button
                          type="button"
                          className="mini-btn"
                          disabled={busy || undoStack.length === 0}
                          onClick={handleUndoGrid}
                          title="Undo last manual grid action (Ctrl+Z)"
                        >
                          ↶ Undo{undoStack.length > 0 ? ` (${undoStack.length})` : ""}
                        </button>
                        <button
                          type="button"
                          className="mini-btn"
                          disabled={busy || redoStack.length === 0}
                          onClick={handleRedoGrid}
                          title="Redo manual grid action (Ctrl+Y / Ctrl+Shift+Z)"
                        >
                          ↷ Redo{redoStack.length > 0 ? ` (${redoStack.length})` : ""}
                        </button>
                      </div>
                    )}
                  </div>

                  {/* Active Mode Contextual Controls */}
                  {(mode === "trace_grid_x" || mode === "trace_grid_y") && (
                    <div className="pdf-mode-subbar">
                      <label className="pdf-field-chip">
                        <span>Next Grid Label</span>
                        <input
                          type="text"
                          value={mode === "trace_grid_x" ? nextGridXLabel : nextGridYLabel}
                          onChange={(e) =>
                            mode === "trace_grid_x"
                              ? setNextGridXLabel(e.target.value)
                              : setNextGridYLabel(e.target.value)
                          }
                          placeholder={mode === "trace_grid_x" ? "A, B, C..." : "1', 1, 2..."}
                        />
                      </label>
                      <button
                        type="button"
                        className="mini-btn"
                        disabled={busy || undoStack.length === 0}
                        onClick={handleUndoGrid}
                        title="Undo last manual grid action (Ctrl+Z)"
                      >
                        ↶ Undo{undoStack.length > 0 ? ` (${undoStack.length})` : ""}
                      </button>
                      <button
                        type="button"
                        className="mini-btn"
                        disabled={busy || redoStack.length === 0}
                        onClick={handleRedoGrid}
                        title="Redo manual grid action (Ctrl+Y / Ctrl+Shift+Z)"
                      >
                        ↷ Redo{redoStack.length > 0 ? ` (${redoStack.length})` : ""}
                      </button>
                      <small className="pdf-hint">
                        Click on the grid line to place and auto-approve (auto-increments; supports
                        primes like <code>1&apos;</code>). Ctrl+Z Undo · Ctrl+Y Redo · Space+drag
                        Pan.
                      </small>
                    </div>
                  )}

                  {mode === "place_column" && (
                    <div className="pdf-mode-subbar">
                      <label className="pdf-field-chip">
                        <span>Width (mm)</span>
                        <input
                          type="number"
                          min="100"
                          step="50"
                          value={manualWidthMm}
                          onChange={(e) => setManualWidthMm(e.target.value)}
                        />
                      </label>
                      <label className="pdf-field-chip">
                        <span>Depth (mm)</span>
                        <input
                          type="number"
                          min="100"
                          step="50"
                          value={manualDepthMm}
                          onChange={(e) => setManualDepthMm(e.target.value)}
                        />
                      </label>
                      <label className="pdf-field-chip">
                        <span>Off-Grid Ref</span>
                        <input
                          type="text"
                          value={manualGridRef}
                          onChange={(e) => setManualGridRef(e.target.value)}
                          placeholder="Optional"
                          style={{ width: 90 }}
                        />
                      </label>
                      <small className="pdf-hint">
                        Hover near any grid intersection to snap automatically. Hold{" "}
                        <strong>Shift</strong> to place off-grid.
                      </small>
                    </div>
                  )}

                  {mode === "place_beam" && (
                    <div className="pdf-mode-subbar">
                      <label className="pdf-field-chip">
                        <span>Member Type</span>
                        <select
                          className="pdf-select"
                          value={newBeamType}
                          onChange={(e) => setNewBeamType(e.target.value)}
                          aria-label="Diagonal beam member type"
                        >
                          {BEAM_MEMBER_TYPES.map((t) => (
                            <option key={t.value} value={t.value}>
                              {t.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      {beamStartPt && (
                        <button
                          type="button"
                          className="mini-btn on-reject"
                          onClick={() => setBeamStartPt(null)}
                        >
                          Cancel Start
                        </button>
                      )}
                      <small className="pdf-hint">
                        {beamStartPt
                          ? newBeamType === "cantilever_beam"
                            ? "Start anchored — click freely at the overhang tip to place cantilever beam."
                            : "Start point set — click a second column or grid intersection to complete beam."
                          : newBeamType === "cantilever_beam"
                          ? "Click a column/grid intersection as the cantilever support, then click freely at the overhang tip."
                          : "Click 2 points to draw a diagonal, edge, or cantilever beam. Snaps to columns & grid intersections (hold Shift for freehand)."}
                      </small>
                    </div>
                  )}

                  {mode === "trace_chb_wall" && (
                    <div className="pdf-mode-subbar">
                      <label className="pdf-field-chip">
                        <span>CHB Thickness</span>
                        <select
                          className="pdf-select"
                          aria-label="CHB wall thickness"
                          value={chbThicknessMm}
                          onChange={(e) => setChbThicknessMm(Number(e.target.value))}
                        >
                          <option value={100}>100 mm CHB (4&quot; Interior · 2.11 kPa)</option>
                          <option value={150}>150 mm CHB (6&quot; Exterior · 2.73 kPa)</option>
                          <option value={200}>200 mm CHB (8&quot; Firewall · 3.16 kPa)</option>
                        </select>
                      </label>
                      <label className="pdf-field-chip">
                        <span>Height (m)</span>
                        <input
                          type="number"
                          min="0.5"
                          max="12"
                          step="0.1"
                          value={chbHeightM}
                          onChange={(e) => setChbHeightM(e.target.value)}
                          style={{ width: 68 }}
                        />
                      </label>
                      {chbStartPt && (
                        <button
                          type="button"
                          className="mini-btn on-reject"
                          onClick={() => setChbStartPt(null)}
                        >
                          Cancel Start
                        </button>
                      )}
                      <small className="pdf-hint">
                        {chbStartPt
                          ? "Start set — click end point to save CHB wall line."
                          : "Click 2 points to tag a 100 / 150 / 200 mm CHB wall for Module 05 beam loads."}
                      </small>
                    </div>
                  )}

                  {mode === "trace_opening" && (
                    <div className="pdf-mode-subbar">
                      <select
                        className="pdf-select"
                        aria-label="Opening category"
                        value={openingCategory}
                        onChange={(e) => {
                          const cat = e.target.value;
                          setOpeningCategory(cat);
                          const prefix =
                            cat === "stairwell" ? "STAIR" : cat === "airwell" ? "AIRWELL" : "SHAFT";
                          setOpeningLabel(`${prefix}-${pageOpenings.length + 1}`);
                        }}
                      >
                        {OPENING_CATEGORIES.map((c) => (
                          <option key={c.value} value={c.value}>
                            {c.label}
                          </option>
                        ))}
                      </select>
                      <input
                        type="text"
                        className="pdf-select"
                        aria-label="Opening label"
                        value={openingLabel}
                        onChange={(e) => setOpeningLabel(e.target.value)}
                        placeholder="Opening label"
                        style={{ width: 130 }}
                      />
                      <button
                        type="button"
                        className="mini-btn on-approve"
                        disabled={busy || openingVertices.length < 3}
                        onClick={() => commitPolygonOpening(openingVertices)}
                      >
                        Close &amp; Save ({openingVertices.length} pts)
                      </button>
                      <button
                        type="button"
                        className="mini-btn"
                        disabled={openingVertices.length === 0}
                        onClick={() => setOpeningVertices((prev) => prev.slice(0, -1))}
                      >
                        Undo
                      </button>
                      <button
                        type="button"
                        className="mini-btn on-reject"
                        disabled={openingVertices.length === 0}
                        onClick={() => setOpeningVertices([])}
                      >
                        Cancel
                      </button>
                    </div>
                  )}
                </div>
              )}

              {/* P1-6: View, Plan Opacity, Layer Visibility & Ghost-Floor Overlay Bar */}
              <div
                className="pdf-toolbar"
                style={{ gap: 10, flexWrap: "wrap", padding: "6px 10px", fontSize: "0.82rem" }}
                aria-label="Canvas View and Layer Controls"
              >
                <label className="pdf-field-chip" title="Adjust architectural plan image opacity">
                  <span>Plan Opacity ({planOpacity}%)</span>
                  <input
                    type="range"
                    min="20"
                    max="100"
                    step="5"
                    value={planOpacity}
                    onChange={(e) => setPlanOpacity(Number(e.target.value))}
                    style={{ width: 84 }}
                  />
                </label>
                {[
                  ["grids", "Grids"],
                  ["columns", "Cols"],
                  ["beams", "Beams"],
                  ["openings", "Openings"],
                  ["chb", "CHB"],
                ].map(([k, lbl]) => (
                  <label key={k} className="pdf-check-chip">
                    <input
                      type="checkbox"
                      checked={layerVis[k]}
                      onChange={(e) => setLayerVis((prev) => ({ ...prev, [k]: e.target.checked }))}
                    />
                    <span>{lbl}</span>
                  </label>
                ))}
                <label className="pdf-check-chip">
                  <input
                    type="checkbox"
                    checked={hideRejected}
                    onChange={(e) => setHideRejected(e.target.checked)}
                  />
                  <span>Hide Rejected</span>
                </label>
                {(doc.regions || []).filter((r) => (r.region_type || "plan") === "plan" && r.region_id !== activeRegionId).length > 0 && (
                  <label className="pdf-field-chip" title="Overlay columns from another floor region as translucent cyan guides">
                    <span>Ghost Floor</span>
                    <select
                      className="pdf-select pdf-compact-select"
                      value={ghostRegionId}
                      onChange={(e) => setGhostRegionId(e.target.value)}
                    >
                      <option value="">None</option>
                      {(doc.regions || [])
                        .filter((r) => (r.region_type || "plan") === "plan" && r.region_id !== activeRegionId)
                        .map((r) => (
                          <option key={r.region_id} value={r.region_id}>
                            {r.name || r.floor_level || r.region_id} (P{r.page_number})
                          </option>
                        ))}
                    </select>
                  </label>
                )}
                <span className="pdf-meta-dim">
                  Hotkeys: V Inspect · X/Y Grid · C Col · B Beam · O Opening · W CHB
                </span>
              </div>

              {/* Precision Zoom & Pan Viewport */}
              <div
                ref={viewportRef}
                className={`pdf-viewport mode-${mode} ${spacePressed || isPanning ? "panning" : ""}`}
                onPointerDown={handleViewportPointerDown}
                onPointerMove={handleViewportPointerMove}
                onPointerUp={handleViewportPointerUp}
                onPointerCancel={handleViewportPointerUp}
                onPointerLeave={handleViewportPointerUp}
              >
                <div
                  className="pdf-pan-layer"
                  style={{
                    transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
                    transformOrigin: "0 0",
                  }}
                >
                  <img
                    src={imageUrl}
                    alt={`${doc.filename} page ${activePage.page_number}`}
                    className="pdf-page-img"
                    style={{ opacity: planOpacity / 100 }}
                    draggable={false}
                    onLoad={() => setImgLoadState("loaded")}
                    onError={() => setImgLoadState("error")}
                  />
                  {imgLoadState === "error" && (
                    <div
                      className="pdf-alert error"
                      style={{
                        position: "absolute",
                        top: 16,
                        left: 16,
                        zIndex: 20,
                        display: "flex",
                        alignItems: "center",
                        gap: 10,
                      }}
                    >
                      <span>Failed to load rendered page image.</span>
                      <button
                        type="button"
                        className="secondary"
                        onClick={() => {
                          setImgLoadState("loading");
                          setImgRevision((v) => v + 1);
                        }}
                      >
                        Retry
                      </button>
                    </div>
                  )}
                  <svg
                    ref={svgRef}
                    className="pdf-overlay-svg"
                    viewBox={`0 0 ${activePage.width_px} ${activePage.height_px}`}
                    preserveAspectRatio="none"
                    onClick={handleCanvasClick}
                    onDoubleClick={handleCanvasDoubleClick}
                  >
                    {/* P1-6: Calibration rubber-band preview line */}
                    {mode === "calibrate" && calP1 && !calP2 && hoverPt && (
                      <line
                        x1={calP1.x_px}
                        y1={calP1.y_px}
                        x2={hoverPt.x_px}
                        y2={hoverPt.y_px}
                        stroke="#38bdf8"
                        strokeWidth={Math.max(activePage.width_px * 0.002, 1.5) * invZ}
                        strokeDasharray={`${6 * invZ} ${4 * invZ}`}
                        pointerEvents="none"
                      />
                    )}
                    {/* P1-6: Ghost Floor Reference Columns Overlay */}
                    {ghostRegionId && (() => {
                      const gReg = (doc.regions || []).find((r) => r.region_id === ghostRegionId);
                      if (!gReg) return null;
                      const gCal = doc.calibrations?.[String(gReg.page_number)];
                      const gOrig = gReg.origin_px || gCal?.origin_px;
                      const aOrig = activeRegion?.origin_px || activeCalibration?.origin_px;
                      const gPpm = gCal?.pixels_per_m || 0;
                      const aPpm = activeCalibration?.pixels_per_m || 0;
                      const scaleR = gPpm > 0 && aPpm > 0 ? aPpm / gPpm : 1;
                      const ghostCols = (doc.column_candidates || []).filter(
                        (c) => c.region_id === ghostRegionId && c.status !== "rejected"
                      );
                      return ghostCols.map((gc) => {
                        const gx = gOrig && aOrig ? aOrig.x_px + (gc.x_px - gOrig.x_px) * scaleR : gc.x_px;
                        const gy = gOrig && aOrig ? aOrig.y_px + (gc.y_px - gOrig.y_px) * scaleR : gc.y_px;
                        const gw = Math.max(8, (gc.width_px || 16) * scaleR);
                        const gh = Math.max(8, (gc.height_px || 16) * scaleR);
                        return (
                          <rect
                            key={`ghost-${gc.id}`}
                            x={gx - gw / 2}
                            y={gy - gh / 2}
                            width={gw}
                            height={gh}
                            fill="rgba(56, 189, 248, 0.16)"
                            stroke="#38bdf8"
                            strokeWidth={1.6 * invZ}
                            strokeDasharray={`${4 * invZ} ${3 * invZ}`}
                            pointerEvents="none"
                          />
                        );
                      });
                    })()}
                    {/* Saved PlanRegion Boxes & (0,0) Origin Crosshairs */}
                    {pageRegions.map((reg) => {
                      const isActiveReg = reg.region_id === activeRegionId;
                      const isElevReg = (reg.region_type || "plan") === "elevation";
                      const strokeW = Math.max(activePage.width_px * 0.0022, 1.8) * invZ;
                      const fontSize = Math.max(activePage.width_px * 0.012, 12) * invZ;
                      const cross = Math.max(activePage.width_px * 0.01, 12) * invZ;
                      const boxStroke = isElevReg
                        ? isActiveReg
                          ? "#f59e0b"
                          : "#d97706"
                        : isActiveReg
                        ? "#38bdf8"
                        : "#94a3b8";
                      const boxFill = isElevReg ? "#f59e0b" : isActiveReg ? "#38bdf8" : "none";
                      const boxFillOp = isElevReg ? (isActiveReg ? 0.12 : 0.06) : isActiveReg ? 0.04 : 0;
                      return (
                        <g key={reg.region_id} opacity={isActiveReg ? 0.96 : 0.62}>
                          <rect
                            x={reg.x_px}
                            y={reg.y_px}
                            width={Math.max(10, reg.width_px)}
                            height={Math.max(10, reg.height_px)}
                            fill={boxFill}
                            fillOpacity={boxFillOp}
                            stroke={boxStroke}
                            strokeWidth={strokeW}
                            strokeDasharray={`${strokeW * 4} ${strokeW * 3}`}
                          />
                          <text
                            x={reg.x_px + 10 * invZ}
                            y={reg.y_px + fontSize + 6 * invZ}
                            fill={isElevReg ? "#fbbf24" : isActiveReg ? "#38bdf8" : "#cbd5e1"}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.4}
                            paintOrder="stroke"
                          >
                            {isElevReg ? "[ELEV] " : ""}
                            {reg.name}
                            {!isElevReg && reg.floor_level ? ` (${reg.floor_level})` : ""}
                          </text>
                          {reg.origin_px && (
                            <g>
                              <circle
                                cx={reg.origin_px.x_px}
                                cy={reg.origin_px.y_px}
                                r={cross * 0.65}
                                fill="none"
                                stroke="#45c9a8"
                                strokeWidth={strokeW}
                              />
                              <line
                                x1={reg.origin_px.x_px - cross}
                                y1={reg.origin_px.y_px}
                                x2={reg.origin_px.x_px + cross}
                                y2={reg.origin_px.y_px}
                                stroke="#45c9a8"
                                strokeWidth={strokeW}
                              />
                              <line
                                x1={reg.origin_px.x_px}
                                y1={reg.origin_px.y_px - cross}
                                x2={reg.origin_px.x_px}
                                y2={reg.origin_px.y_px + cross}
                                stroke="#45c9a8"
                                strokeWidth={strokeW}
                              />
                              <text
                                x={reg.origin_px.x_px + cross}
                                y={reg.origin_px.y_px - 6 * invZ}
                                fill="#45c9a8"
                                fontSize={fontSize * 0.9}
                                fontWeight="800"
                                stroke="#0b1220"
                                strokeWidth={strokeW * 1.4}
                                paintOrder="stroke"
                              >
                                (0,0)
                              </text>
                            </g>
                          )}
                        </g>
                      );
                    })}

                    {/* Saved Tagged CHB Wall Lines */}
                    {layerVis.chb && pageChbWalls.map((w) => {
                      const isSel = selectedId === w.wall_id || selectedIds.includes(w.wall_id);
                      const col = isSel
                        ? "#f43f5e"
                        : w.thickness_mm === 200
                        ? "#fb7185"
                        : w.thickness_mm === 150
                        ? "#f59e0b"
                        : "#38bdf8";
                      const strokeW = Math.max(activePage.width_px * 0.0032, 2.6) * invZ;
                      const fontSize = Math.max(activePage.width_px * 0.0095, 10) * invZ;
                      const mx = 0.5 * (w.start_px.x_px + w.end_px.x_px);
                      const my = 0.5 * (w.start_px.y_px + w.end_px.y_px);
                      return (
                        <g
                          key={w.wall_id}
                          data-layer="chb"
                          style={mode === "inspect" ? { cursor: "pointer" } : undefined}
                          onClick={(ev) => {
                            if (mode !== "inspect") return;
                            ev.stopPropagation();
                            selectCandidate(w.wall_id, ev);
                          }}
                        >
                          <line
                            x1={w.start_px.x_px}
                            y1={w.start_px.y_px}
                            x2={w.end_px.x_px}
                            y2={w.end_px.y_px}
                            stroke={col}
                            strokeWidth={isSel ? strokeW * 1.9 : strokeW}
                            strokeLinecap="round"
                          />
                          <text
                            x={mx}
                            y={my - strokeW * 1.4}
                            textAnchor="middle"
                            fill={col}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.1}
                            paintOrder="stroke"
                          >
                            {w.thickness_mm}mm CHB
                          </text>
                        </g>
                      );
                    })}
                    {mode === "trace_chb_wall" && chbStartPt && hoverPt && (
                      <g pointerEvents="none">
                        <line
                          x1={chbStartPt.x_px}
                          y1={chbStartPt.y_px}
                          x2={(snappedIntersection || hoverPt).x_px}
                          y2={(snappedIntersection || hoverPt).y_px}
                          stroke="#f59e0b"
                          strokeWidth={Math.max(activePage.width_px * 0.003, 2.4) * invZ}
                          strokeDasharray={`${6 * invZ} ${4 * invZ}`}
                        />
                      </g>
                    )}

                    {/* Saved Polygon Floor Openings */}
                    {layerVis.openings && pageOpenings.map((op) => {
                      const isSel = selectedId === op.opening_id || selectedIds.includes(op.opening_id);
                      const col = isSel ? "#f43f5e" : openingColor(op.category);
                      const strokeW = Math.max(activePage.width_px * 0.0022, 1.8) * invZ;
                      const fontSize = Math.max(activePage.width_px * 0.011, 11) * invZ;
                      const ptsStr = op.polygon_px.map((p) => `${p.x_px},${p.y_px}`).join(" ");
                      const cx =
                        op.polygon_px.reduce((s, p) => s + p.x_px, 0) /
                        Math.max(op.polygon_px.length, 1);
                      const cy =
                        op.polygon_px.reduce((s, p) => s + p.y_px, 0) /
                        Math.max(op.polygon_px.length, 1);
                      return (
                        <g
                          key={op.opening_id}
                          data-layer="openings"
                          style={mode === "inspect" ? { cursor: "pointer" } : undefined}
                          onClick={(ev) => {
                            if (mode !== "inspect") return;
                            ev.stopPropagation();
                            selectCandidate(op.opening_id, ev);
                          }}
                        >
                          <polygon
                            points={ptsStr}
                            fill={col}
                            fillOpacity={isSel ? 0.36 : 0.24}
                            stroke={col}
                            strokeWidth={isSel ? strokeW * 1.9 : strokeW}
                          />
                          <text
                            x={cx}
                            y={cy}
                            textAnchor="middle"
                            fill={col}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.5}
                            paintOrder="stroke"
                          >
                            {op.label}
                          </text>
                        </g>
                      );
                    })}

                    {/* Live Polygon Opening Rubber-Band Preview */}
                    {mode === "trace_opening" && openingVertices.length > 0 && (
                      <g>
                        <polyline
                          points={[
                            ...openingVertices,
                            ...(hoverPt
                              ? [snappedIntersection || { x_px: hoverPt.x_px, y_px: hoverPt.y_px }]
                              : []),
                          ]
                            .map((p) => `${p.x_px},${p.y_px}`)
                            .join(" ")}
                          fill={openingColor(openingCategory)}
                          fillOpacity={0.14}
                          stroke={openingColor(openingCategory)}
                          strokeWidth={Math.max(activePage.width_px * 0.0024, 2) * invZ}
                          strokeDasharray={`${6 * invZ} ${4 * invZ}`}
                        />
                        {openingVertices.map((v, idx) => (
                          <circle
                            key={idx}
                            cx={v.x_px}
                            cy={v.y_px}
                            r={(idx === 0 ? 7 : 5) * invZ * (activePage.width_px / 1100)}
                            fill={idx === 0 ? "#45c9a8" : openingColor(openingCategory)}
                            stroke="#0b1220"
                            strokeWidth={1.5 * invZ}
                          />
                        ))}
                      </g>
                    )}

                    {/* Live Preview Box while Drawing a Region */}
                    {mode === "draw_region" && regionCorner1 && hoverPt && (
                      <rect
                        x={Math.min(regionCorner1.x_px, hoverPt.x_px)}
                        y={Math.min(regionCorner1.y_px, hoverPt.y_px)}
                        width={Math.abs(hoverPt.x_px - regionCorner1.x_px)}
                        height={Math.abs(hoverPt.y_px - regionCorner1.y_px)}
                        fill="#45c9a8"
                        fillOpacity={0.12}
                        stroke="#45c9a8"
                        strokeWidth={Math.max(activePage.width_px * 0.0024, 2) * invZ}
                        strokeDasharray={`${8 * invZ} ${5 * invZ}`}
                      />
                    )}

                    {/* Live Full-Region Crosshair Preview for Manual Grid Tracing */}
                    {(mode === "trace_grid_x" || mode === "trace_grid_y") && hoverPt && (
                      <g pointerEvents="none">
                        {mode === "trace_grid_x" ? (
                          <line
                            x1={hoverPt.x_px}
                            y1={activeRegion ? activeRegion.y_px : 0}
                            x2={hoverPt.x_px}
                            y2={
                              activeRegion
                                ? activeRegion.y_px + activeRegion.height_px
                                : activePage.height_px
                            }
                            stroke="#45c9a8"
                            strokeWidth={Math.max(activePage.width_px * 0.0022, 1.8) * invZ}
                            strokeDasharray={`${6 * invZ} ${4 * invZ}`}
                          />
                        ) : (
                          <line
                            x1={activeRegion ? activeRegion.x_px : 0}
                            y1={hoverPt.y_px}
                            x2={
                              activeRegion
                                ? activeRegion.x_px + activeRegion.width_px
                                : activePage.width_px
                            }
                            y2={hoverPt.y_px}
                            stroke="#45c9a8"
                            strokeWidth={Math.max(activePage.width_px * 0.0022, 1.8) * invZ}
                            strokeDasharray={`${6 * invZ} ${4 * invZ}`}
                          />
                        )}
                      </g>
                    )}

                    {/* Elevation / Section Horizontal Structural Floor Levels */}
                    {pageLevels.filter((lvl) => !hideRejected || lvl.review_status !== "rejected").map((lvl) => {
                      const isSel = selectedId === lvl.level_id || selectedIds.includes(lvl.level_id);
                      const color = isSel ? "#f43f5e" : statusColor(lvl.review_status);
                      const strokeW = Math.max(activePage.width_px * 0.0022, 1.8) * invZ;
                      const fontSize = Math.max(activePage.width_px * 0.012, 12) * invZ;
                      return (
                        <g
                          key={lvl.level_id}
                          opacity={lvl.review_status === "rejected" ? 0.3 : 0.95}
                          style={mode === "inspect" ? { cursor: "pointer" } : undefined}
                          onClick={(ev) => {
                            if (mode !== "inspect") return;
                            ev.stopPropagation();
                            selectCandidate(lvl.level_id, ev);
                          }}
                        >
                          <line
                            x1={0}
                            y1={lvl.y_px}
                            x2={activePage.width_px}
                            y2={lvl.y_px}
                            stroke={color}
                            strokeWidth={isSel ? strokeW * 1.9 : strokeW}
                            strokeDasharray={`${strokeW * 6} ${strokeW * 3}`}
                          />
                          <text
                            x={14 * invZ}
                            y={Math.max(fontSize + 4 * invZ, lvl.y_px - 6 * invZ)}
                            fill={color}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.6}
                            paintOrder="stroke"
                          >
                            {lvl.name}
                          </text>
                          <text
                            x={activePage.width_px - 14 * invZ}
                            y={Math.max(fontSize + 4 * invZ, lvl.y_px - 6 * invZ)}
                            textAnchor="end"
                            fill={color}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.6}
                            paintOrder="stroke"
                          >
                            {lvl.elevation_m >= 0 ? "+" : ""}
                            {lvl.elevation_m.toFixed(2)} m
                            {lvl.story_height_m !== null
                              ? ` (ΔH ${lvl.story_height_m.toFixed(2)}m)`
                              : " (BASE)"}
                          </text>
                        </g>
                      );
                    })}

                    {/* Grid Candidates */}
                    {layerVis.grids && pageGrids.filter((g) => !hideRejected || g.status !== "rejected").map((g) => {
                      const isHi = highlightedCandIds.includes(g.id);
                      const isSel = selectedId === g.id || selectedIds.includes(g.id);
                      const color = isSel ? "#f43f5e" : isHi ? "#f59e0b" : statusColor(g.status);
                      const strokeW = Math.max(activePage.width_px * 0.002, 1.5) * invZ;
                      const bubbleR = Math.max(activePage.width_px * 0.013, 11) * invZ;
                      const topY = Math.min(g.y1_px, g.y2_px);
                      const leftX = Math.min(g.x1_px, g.x2_px);
                      const bx =
                        g.axis === "x"
                          ? Math.min(Math.max(bubbleR + 4, g.x1_px), activePage.width_px - bubbleR - 4)
                          : Math.max(bubbleR + 4, leftX - bubbleR - 2);
                      const by =
                        g.axis === "x"
                          ? Math.max(bubbleR + 4, topY - bubbleR - 2)
                          : Math.min(Math.max(bubbleR + 4, g.y1_px), activePage.height_px - bubbleR - 4);
                      return (
                        <g
                          key={g.id}
                          data-layer="grids"
                          opacity={g.status === "rejected" ? 0.3 : 0.92}
                          style={mode === "inspect" ? { cursor: "pointer" } : undefined}
                          onClick={(ev) => {
                            if (mode !== "inspect") return;
                            ev.stopPropagation();
                            selectCandidate(g.id, ev);
                          }}
                        >
                          <line
                            x1={g.x1_px}
                            y1={g.y1_px}
                            x2={g.x2_px}
                            y2={g.y2_px}
                            stroke={color}
                            strokeWidth={isSel || isHi ? strokeW * 2.1 : strokeW}
                            strokeDasharray={`${strokeW * 5} ${strokeW * 3}`}
                          />
                          <circle
                            cx={bx}
                            cy={by}
                            r={bubbleR}
                            fill="#0b1220"
                            stroke={color}
                            strokeWidth={strokeW}
                          />
                          <text
                            x={bx}
                            y={by + bubbleR * 0.36}
                            textAnchor="middle"
                            fill={color}
                            fontSize={bubbleR * 0.95}
                            fontWeight="800"
                          >
                            {g.label}
                          </text>
                        </g>
                      );
                    })}

                    {/* Diagonal / Skewed Beam Candidates */}
                    {layerVis.beams && pageBeams.filter((b) => !hideRejected || b.status !== "rejected").map((b) => {
                      const isHi = highlightedCandIds.includes(b.id);
                      const isSel = selectedId === b.id || selectedIds.includes(b.id);
                      const color = isSel
                        ? "#f43f5e"
                        : isHi
                        ? "#f59e0b"
                        : b.status === "approved"
                        ? "#a855f7"
                        : statusColor(b.status);
                      const strokeW = Math.max(activePage.width_px * 0.0026, 2.2) * invZ;
                      const fontSize = Math.max(activePage.width_px * 0.0105, 10) * invZ;
                      const mx = (b.x1_px + b.x2_px) * 0.5;
                      const my = (b.y1_px + b.y2_px) * 0.5;
                      return (
                        <g
                          key={b.id}
                          data-layer="beams"
                          opacity={b.status === "rejected" ? 0.25 : 0.95}
                          style={mode === "inspect" ? { cursor: "pointer" } : undefined}
                          onClick={(ev) => {
                            if (mode !== "inspect") return;
                            ev.stopPropagation();
                            selectCandidate(b.id, ev);
                          }}
                        >
                          <line
                            x1={b.x1_px}
                            y1={b.y1_px}
                            x2={b.x2_px}
                            y2={b.y2_px}
                            stroke={color}
                            strokeWidth={isSel || isHi ? strokeW * 1.9 : strokeW}
                          />
                          <circle cx={b.x1_px} cy={b.y1_px} r={strokeW * 1.4} fill={color} />
                          <circle cx={b.x2_px} cy={b.y2_px} r={strokeW * 1.4} fill={color} />
                          <text
                            x={mx}
                            y={my - 5 * invZ}
                            textAnchor="middle"
                            fill={color}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.3}
                            paintOrder="stroke"
                          >
                            {b.beam_id || "DB"}
                            {b.length_m != null ? ` (${b.length_m.toFixed(1)}m)` : ""}
                          </text>
                        </g>
                      );
                    })}

                    {/* Live Diagonal Beam Preview Line */}
                    {mode === "place_beam" && beamStartPt && hoverPt && (
                      <g pointerEvents="none">
                        <line
                          x1={beamStartPt.x_px}
                          y1={beamStartPt.y_px}
                          x2={(snappedIntersection || hoverPt).x_px}
                          y2={(snappedIntersection || hoverPt).y_px}
                          stroke="#c084fc"
                          strokeWidth={Math.max(activePage.width_px * 0.0026, 2.2) * invZ}
                          strokeDasharray={`${6 * invZ} ${4 * invZ}`}
                        />
                        <circle
                          cx={beamStartPt.x_px}
                          cy={beamStartPt.y_px}
                          r={Math.max(activePage.width_px * 0.005, 5) * invZ}
                          fill="#c084fc"
                          stroke="#0b1220"
                          strokeWidth={1.5 * invZ}
                        />
                      </g>
                    )}

                    {/* Column Candidates: outlined rect matching detected width_px × height_px + center crosshair + grid label */}
                    {layerVis.columns && pageCols.filter((c) => !hideRejected || c.status !== "rejected").map((c) => {
                      const isHi = highlightedCandIds.includes(c.id);
                      const isSel = selectedId === c.id || selectedIds.includes(c.id);
                      const color = isSel ? "#f43f5e" : isHi ? "#f59e0b" : statusColor(c.status);
                      const rw = Math.max(c.width_px || 12, 4);
                      const rh = Math.max(c.height_px || 12, 4);
                      const strokeW = Math.max(activePage.width_px * 0.002, 1.6) * invZ;
                      const crossLen = Math.min(Math.max(Math.min(rw, rh) * 0.35, 4 * invZ), 12 * invZ);
                      const fontSize = Math.max(activePage.width_px * 0.011, 11) * invZ;
                      return (
                        <g
                          key={c.id}
                          data-layer="columns"
                          opacity={c.status === "rejected" ? 0.28 : 0.96}
                          style={mode === "inspect" ? { cursor: "pointer" } : undefined}
                          onClick={(ev) => {
                            if (mode !== "inspect") return;
                            ev.stopPropagation();
                            selectCandidate(c.id, ev);
                          }}
                        >
                          {isHi && (
                            <circle
                              cx={c.x_px}
                              cy={c.y_px}
                              r={Math.max(rw, rh) * 0.95}
                              fill="none"
                              stroke="#f59e0b"
                              strokeWidth={strokeW * 1.6}
                              strokeDasharray={`${strokeW * 3} ${strokeW * 2}`}
                            />
                          )}
                          <rect
                            x={c.x_px - rw / 2}
                            y={c.y_px - rh / 2}
                            width={rw}
                            height={rh}
                            fill={color}
                            fillOpacity={isSel || isHi ? 0.28 : 0.12}
                            stroke={color}
                            strokeWidth={isSel || isHi ? strokeW * 1.8 : strokeW}
                          />
                          <line
                            x1={c.x_px - crossLen}
                            y1={c.y_px}
                            x2={c.x_px + crossLen}
                            y2={c.y_px}
                            stroke={color}
                            strokeWidth={strokeW * 0.85}
                          />
                          <line
                            x1={c.x_px}
                            y1={c.y_px - crossLen}
                            x2={c.x_px}
                            y2={c.y_px + crossLen}
                            stroke={color}
                            strokeWidth={strokeW * 0.85}
                          />
                          <text
                            x={c.x_px + rw / 2 + 4 * invZ}
                            y={c.y_px - rh / 2 + 4 * invZ}
                            fill={color}
                            fontSize={fontSize}
                            fontWeight="800"
                            stroke="#0b1220"
                            strokeWidth={strokeW * 1.4}
                            paintOrder="stroke"
                          >
                            {c.column_id}
                            {c.grid ? ` (${c.grid})` : ""}
                          </text>
                        </g>
                      );
                    })}

                    {/* Grid Intersection Snap Ring Highlight */}
                    {snappedIntersection && (
                      <g pointerEvents="none">
                        <circle
                          cx={snappedIntersection.x_px}
                          cy={snappedIntersection.y_px}
                          r={Math.max(activePage.width_px * 0.012, 12) * invZ}
                          fill="#45c9a8"
                          fillOpacity={0.22}
                          stroke="#45c9a8"
                          strokeWidth={Math.max(activePage.width_px * 0.0025, 2) * invZ}
                        />
                        <text
                          x={snappedIntersection.x_px + 14 * invZ * (activePage.width_px / 1100)}
                          y={snappedIntersection.y_px - 10 * invZ * (activePage.width_px / 1100)}
                          fill="#7be0c3"
                          fontSize={Math.max(activePage.width_px * 0.012, 12) * invZ}
                          fontWeight="900"
                          stroke="#0b1220"
                          strokeWidth={Math.max(activePage.width_px * 0.003, 2.5) * invZ}
                          paintOrder="stroke"
                        >
                          Snap: {snappedIntersection.gridRef}
                        </text>
                      </g>
                    )}

                    {/* 2-Point Calibration Overlay */}
                    {calP1 && !isElevationOrSection && (
                      <g className="cal-overlay">
                        {calP2 && (
                          <line
                            x1={calP1.x_px}
                            y1={calP1.y_px}
                            x2={calP2.x_px}
                            y2={calP2.y_px}
                            stroke="#38bdf8"
                            strokeWidth={Math.max(activePage.width_px * 0.0028, 2.2) * invZ}
                          />
                        )}
                        <circle
                          cx={calP1.x_px}
                          cy={calP1.y_px}
                          r={Math.max(activePage.width_px * 0.006, 6) * invZ}
                          fill="#38bdf8"
                          stroke="#0b1220"
                          strokeWidth={1.8 * invZ}
                        />
                        {calP2 && (
                          <circle
                            cx={calP2.x_px}
                            cy={calP2.y_px}
                            r={Math.max(activePage.width_px * 0.006, 6) * invZ}
                            fill="#38bdf8"
                            stroke="#0b1220"
                            strokeWidth={1.8 * invZ}
                          />
                        )}
                      </g>
                    )}
                  </svg>
                </div>
              </div>
              {/* Plan Regions & Master Grid Panel */}
              {!isElevationOrSection && (
                <div className="pdf-regions-bar">
                  <div className="pdf-regions-top">
                    <span className="pdf-group-title">
                      Plan Regions ({pageRegions.length})
                      {doc.master_grid && (
                        <em className="pdf-cal-status confirmed">
                          Master Grid Locked ({doc.master_grid.grid_x_m.length}X ×{" "}
                          {doc.master_grid.grid_y_m.length}Y)
                        </em>
                      )}
                    </span>
                    <div className="pdf-inline-form">
                      <label className="pdf-field-chip">
                        <span>Active Target Region</span>
                        <select
                          className="pdf-select"
                          value={activeRegionId}
                          onChange={(e) => setActiveRegionId(e.target.value)}
                          disabled={busy}
                        >
                          <option value="">Full Sheet (No Crop)</option>
                          {pageRegions.map((reg) => (
                            <option key={reg.region_id} value={reg.region_id}>
                              {reg.name}
                              {reg.floor_level ? ` [${reg.floor_level}]` : ""}
                              {reg.origin_px ? " ◎" : ""}
                            </option>
                          ))}
                        </select>
                      </label>
                      {activeRegion && (
                        <>
                          <button
                            type="button"
                            className="secondary pdf-launch-btn"
                            disabled={!canLockMaster}
                            onClick={handleLockMasterGrid}
                            title="Lock this region's approved grids and (0,0) origin as the document Master Grid"
                          >
                            Lock as Master Grid
                          </button>

                        </>
                      )}
                    </div>
                  </div>

                  {mode === "draw_region" && (
                    <div className="pdf-inline-form">
                      <select
                        className="pdf-select"
                        value={newRegionType}
                        onChange={(e) => {
                          const nextType = e.target.value;
                          setNewRegionType(nextType);
                          if (nextType === "elevation") {
                            setNewRegionLevel("");
                            if (!newRegionName.trim()) {
                              const elevCount = pageRegions.filter(
                                (r) => (r.region_type || "plan") === "elevation"
                              ).length;
                              setNewRegionName(`Elevation ${elevCount + 1}`);
                            }
                          }
                        }}
                        disabled={busy}
                        aria-label="New region type"
                      >
                        <option value="plan">Plan Region</option>
                        <option value="elevation">Elevation Region</option>
                      </select>
                      <input
                        type="text"
                        aria-label="New region name"
                        value={newRegionName}
                        onChange={(e) => setNewRegionName(e.target.value)}
                        placeholder={
                          newRegionType === "elevation"
                            ? "New elevation name (e.g. Elevation 1)"
                            : "New region name (e.g. Second Floor Plan)"
                        }
                        style={{ minWidth: 210 }}
                      />
                      <select
                        className="pdf-select"
                        value={newRegionType === "elevation" ? "" : newRegionLevel}
                        onChange={(e) => setNewRegionLevel(e.target.value)}
                        disabled={busy || newRegionType === "elevation"}
                        aria-label="New region floor level"
                      >
                        {newRegionType === "elevation" ? (
                          <option value="">Elevation (N/A)</option>
                        ) : availableLevelOptions.length === 0 ? (
                          <>
                            <option value="">Extract levels on Elevation/Section first</option>
                            <option value="ALL">All Stories (Typical)</option>
                          </>
                        ) : (
                          <>
                            <option value="">Select Level...</option>
                            <option value="ALL">All Stories (Typical)</option>
                            {availableLevelOptions.map((lv) => (
                              <option key={lv.id} value={lv.id}>
                                {lv.label}
                              </option>
                            ))}
                          </>
                        )}
                      </select>
                      <small className="pdf-hint">
                        {regionCorner1
                          ? "Corner 1 set — click opposite corner to save region."
                          : "Click two opposite corners on the plan image."}
                      </small>
                    </div>
                  )}

                  {pageRegions.length > 0 && (
                    <div className="pdf-region-cards">
                      {pageRegions.map((reg) => {
                        const isAct = reg.region_id === activeRegionId;
                        const isElevReg = (reg.region_type || "plan") === "elevation";
                        const currentLevel = reg.floor_level || "";
                        const hasCurrentInList =
                          !currentLevel ||
                          currentLevel.toUpperCase() === "ALL" ||
                          availableLevelOptions.some(
                            (lv) => lv.id.toUpperCase() === currentLevel.toUpperCase()
                          );
                        return (
                          <div
                            key={reg.region_id}
                            role="button"
                            tabIndex={0}
                            className={`pdf-region-card ${isAct ? "active" : ""}`}
                            style={isElevReg ? { borderLeftColor: "#f59e0b" } : undefined}
                            onClick={() => setActiveRegionId(reg.region_id)}
                            onKeyDown={(ev) =>
                              handleInteractiveKeyDown(ev, () => setActiveRegionId(reg.region_id))
                            }
                          >
                            <div className="pdf-region-card-main">
                              <strong>
                                {isElevReg ? "[ELEV] " : ""}
                                {reg.name}
                              </strong>
                              <small>
                                {isElevReg
                                  ? "Elevation Region · "
                                  : reg.floor_level
                                  ? `Level: ${reg.floor_level === "ALL" ? "All Stories (Typical)" : reg.floor_level} · `
                                  : ""}
                                {Math.round(reg.width_px)}×{Math.round(reg.height_px)} px ·{" "}
                                {isElevReg
                                  ? "Scoped datum extraction"
                                  : reg.origin_px
                                  ? `Origin (${Math.round(reg.origin_px.x_px)}, ${Math.round(reg.origin_px.y_px)})`
                                  : "Origin not set"}
                              </small>
                            </div>
                            <div className="pdf-cand-actions">
                              <select
                                className="region-level-select"
                                value={reg.region_type || "plan"}
                                disabled={busy}
                                title="Switch region between Plan and Elevation"
                                aria-label={`Region type for ${reg.name}`}
                                onClick={(ev) => ev.stopPropagation()}
                                onChange={(ev) => {
                                  ev.stopPropagation();
                                  handleUpdateRegionMeta(reg.region_id, {
                                    region_type: ev.target.value,
                                  });
                                }}
                              >
                                <option value="plan">Plan</option>
                                <option value="elevation">Elevation</option>
                              </select>
                              {isElevReg ? (
                                <button
                                  type="button"
                                  className="mini-btn on-approve"
                                  disabled={busy}
                                  onClick={(ev) => {
                                    ev.stopPropagation();
                                    handleExtractLevels(reg.region_id);
                                  }}
                                  title="Extract floor-to-floor levels strictly inside this elevation region"
                                >
                                  Extract Region Levels
                                </button>
                              ) : (
                                <select
                                  className="region-level-select"
                                  value={currentLevel}
                                  disabled={busy}
                                  title="Assign floor level from ProjectState.levels or All Stories (Typical)"
                                  aria-label={`Floor level for ${reg.name}`}
                                  onClick={(ev) => ev.stopPropagation()}
                                  onChange={(ev) => {
                                    ev.stopPropagation();
                                    handleUpdateRegionMeta(reg.region_id, {
                                      floor_level: ev.target.value,
                                    });
                                  }}
                                >
                                  {availableLevelOptions.length === 0 ? (
                                    <option value="">Extract levels on Elevation/Section first</option>
                                  ) : (
                                    <option value="">-- Level --</option>
                                  )}
                                  <option value="ALL">All Stories (Typical)</option>
                                  {!hasCurrentInList && (
                                    <option value={currentLevel}>{currentLevel} (unmatched)</option>
                                  )}
                                  {availableLevelOptions.map((lv) => (
                                    <option key={lv.id} value={lv.id}>
                                      {lv.label}
                                    </option>
                                  ))}
                                </select>
                              )}
                              <button
                                type="button"
                                className="mini-btn on-reject"
                                disabled={busy}
                                onClick={(ev) => {
                                  ev.stopPropagation();
                                  handleDeleteRegion(reg.region_id);
                                }}
                                aria-label={`Delete region ${reg.name || reg.region_id}`}
                                title="Delete region"
                              >
                                ×
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {activeRegion && openingSourceRegions.length > 0 && (
                    <div className="pdf-master-grid-row">
                      <select
                        className="pdf-select"
                        value={copyOpeningsSourceId}
                        onChange={(e) => setCopyOpeningsSourceId(e.target.value)}
                        disabled={busy}
                        aria-label="Copy openings source region"
                      >
                        {openingSourceRegions.map((src) => (
                          <option key={src.region_id} value={src.region_id}>
                            Openings from: P{src.page_number} · {src.name}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="secondary"
                        disabled={busy || !activeRegion.origin_px || !copyOpeningsSourceId}
                        onClick={handleCopyOpenings}
                        title={
                          activeRegion.origin_px
                            ? "Copy stairwells/airwells/shafts aligned by (0,0) origin"
                            : "Set (0,0) origin or stamp Master Grid on this region first"
                        }
                      >
                        Copy Openings From...
                      </button>
                    </div>
                  )}
                </div>
              )}

              {/* Elevation / Section Level Extraction Strip */}
              {isElevationOrSection ? (
                <div className="pdf-controls-strip elev-strip">
                  <div className="pdf-control-group">
                    <span className="pdf-group-title">
                      Structural Floor-to-Floor Level Extraction
                    </span>
                    <div className="pdf-inline-form">
                      <button className="primary" disabled={busy} onClick={() => handleExtractLevels(null)}>
                        Extract Floor Levels
                      </button>
                      <small className="pdf-hint">
                        Extracts structural floor &amp; roof framing datums only (ignores ceilings,
                        firewalls, parapets, NGL, and curbs &lt; 1.50 m).
                      </small>
                    </div>
                  </div>
                </div>
              ) : (
                <>
                  {/* Calibration & Detection Strip */}
                  <div className="pdf-controls-strip">
                    <div className="pdf-control-group">
                      <span className="pdf-group-title">
                        Scale Calibration{" "}
                        <em
                          className={`pdf-cal-status ${
                            activeCalibration?.confirmed
                              ? "confirmed"
                              : activeCalibration
                                ? "draft"
                                : "none"
                          }`}
                        >
                          {activeCalibration?.confirmed
                            ? `Confirmed (${activeCalibration.meters_per_px.toFixed(5)} m/px)`
                            : activeCalibration
                              ? `Unconfirmed (${activeCalibration.meters_per_px.toFixed(5)} m/px)`
                              : "Uncalibrated"}
                        </em>
                      </span>
                      <div className="pdf-inline-form">
                        <input
                          type="number"
                          step="any"
                          min="0.0001"
                          value={knownDist}
                          onChange={(e) => setKnownDist(e.target.value)}
                          placeholder="Distance"
                          aria-label="Known distance"
                        />
                        <select
                          value={unit}
                          onChange={(e) => setUnit(e.target.value)}
                          aria-label="Unit"
                        >
                          {UNITS.map((u) => (
                            <option key={u} value={u}>
                              {u}
                            </option>
                          ))}
                        </select>
                        <button
                          className="secondary"
                          disabled={busy || !calP1 || !calP2}
                          onClick={() => handleApplyCalibration(false)}
                        >
                          Apply Scale
                        </button>
                        <button
                          className={activeCalibration && !activeCalibration.confirmed ? "primary" : "secondary"}
                          disabled={busy || !activeCalibration || activeCalibration.confirmed}
                          onClick={handleConfirmCalibration}
                        >
                          {activeCalibration?.confirmed ? "Scale Confirmed" : "Confirm Scale"}
                        </button>
                      </div>
                      <small className="pdf-hint">
                        {draftPixelDist
                          ? `Span: ${draftPixelDist.toFixed(1)} px`
                          : "Use Calibrate (2-Pt) and click two known reference points."}
                      </small>
                      {activeCalibration && (
                        <div
                          style={{
                            display: "flex",
                            flexWrap: "wrap",
                            alignItems: "center",
                            gap: "8px",
                            marginTop: "6px",
                            padding: "6px 8px",
                            borderRadius: "6px",
                            background: footprintSummary.unitMismatch
                              ? "rgba(245, 158, 11, 0.14)"
                              : "rgba(56, 189, 248, 0.08)",
                            border: footprintSummary.unitMismatch
                              ? "1px solid rgba(245, 158, 11, 0.55)"
                              : "1px solid rgba(148, 163, 184, 0.2)",
                            fontSize: "11px",
                          }}
                        >
                          {footprintSummary.hasSpan ? (
                            <span>
                              <strong>Footprint:</strong> {footprintSummary.xSpan.toFixed(2)} ×{" "}
                              {footprintSummary.ySpan.toFixed(2)} m
                              {footprintSummary.minBay !== null && (
                                <>
                                  {" "}
                                  · <strong>Bays:</strong> {footprintSummary.minBay.toFixed(2)}–
                                  {footprintSummary.maxBay.toFixed(2)} m
                                </>
                              )}{" "}
                              · <strong>Unit:</strong> {activeCalibration.unit}
                            </span>
                          ) : (
                            <span>
                              <strong>Active Unit:</strong> {activeCalibration.unit}
                            </span>
                          )}
                          {footprintSummary.unitMismatch && (
                            <span
                              style={{
                                background: "#92400e",
                                color: "#fef3c7",
                                padding: "3px 8px",
                                borderRadius: "4px",
                                fontWeight: 700,
                              }}
                            >
                              Possible Unit Mismatch
                            </span>
                          )}
                          <label style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
                            <span>Quick Unit:</span>
                            <select
                              className="pdf-select"
                              aria-label="Quick override drawing unit"
                              value={activeCalibration.unit}
                              disabled={busy}
                              onChange={(e) => handleQuickSetUnit(e.target.value)}
                              style={{ padding: "4px 8px", fontSize: "12px" }}
                            >
                              {UNITS.map((u) => (
                                <option key={u} value={u}>
                                  {u}
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>
                      )}
                    </div>

                    <div className="pdf-control-group">
                      <span className="pdf-group-title">Element Detection</span>
                      <div className="pdf-inline-form">
                        <select
                          value={method}
                          onChange={(e) => setMethod(e.target.value)}
                          aria-label="Detection method"
                        >
                          {METHODS.map((m) => (
                            <option key={m.value} value={m.value}>
                              {m.label}
                            </option>
                          ))}
                        </select>
                        <button
                          className="secondary"
                          disabled={busy}
                          onClick={() => handleRunExtraction({ detectGrids: true, detectColumns: true })}
                        >
                          2. Detect Grids &amp; Columns
                        </button>
                        <button
                          className="secondary pdf-launch-btn"
                          disabled={busy}
                          onClick={() => handleRunExtraction({ detectGrids: false, detectColumns: true })}
                          title="Scan only shaded/hatched columns while preserving stamped or traced grids"
                        >
                          Scan Columns Only
                        </button>
                        <button
                          type="button"
                          className="secondary pdf-launch-btn"
                          disabled={busy}
                          onClick={handleSmartScanPage}
                          title="1-click Smart Auto-Scan: auto-detect scale (1:100M), infer floor levels, extract grids, columns, diagonal beams, stairs/openings, and snap & clean"
                        >
                          Smart Auto-Scan Page
                        </button>
                      </div>
                      <div
                        className="pdf-inline-form"
                        style={{ marginTop: "6px", flexWrap: "wrap", gap: "6px" }}
                      >
                        <label className="pdf-field-chip" title="Snap & merge tolerance in millimeters">
                          <span>Snap Tol (mm)</span>
                          <input
                            type="number"
                            min="10"
                            max="2000"
                            step="10"
                            value={snapTolMm}
                            onChange={(e) => setSnapTolMm(e.target.value)}
                            aria-label="Snap tolerance (mm)"
                            style={{ width: 68 }}
                          />
                        </label>
                        <button
                          type="button"
                          className="mini-btn"
                          disabled={busy || !activeCalibration?.confirmed}
                          onClick={() =>
                            handleSnapAndClean({ snapColumns: true, mergeDuplicates: false })
                          }
                          title="Snap columns and diagonal beam endpoints onto nearest grid intersections"
                        >
                          Snap Columns to Grids
                        </button>
                        <button
                          type="button"
                          className="mini-btn"
                          disabled={busy || !activeCalibration?.confirmed}
                          onClick={() =>
                            handleSnapAndClean({ snapColumns: false, mergeDuplicates: true })
                          }
                          title="Merge duplicate same-axis grids and overlapping columns"
                        >
                          Merge Duplicates
                        </button>
                      </div>
                    </div>
                  </div>

                  {/* Collapsible DXF Layer Filter Panel (CAD imports only) */}
                  {doc.source_format === "CAD" && (doc.cad_layers || []).length > 0 && (
                    <div className="pdf-detect-settings" style={{ marginBottom: "8px" }}>
                      <button
                        type="button"
                        className="pdf-settings-toggle"
                        aria-expanded={showCadLayers}
                        onClick={() => setShowCadLayers((v) => !v)}
                      >
                        <span>{showCadLayers ? "▾" : "▸"} DXF Layers</span>
                        <small>
                          {cadLayerDraft.length} / {doc.cad_layers.length} selected
                          {doc.detected_cad_unit ? ` · Unit: ${doc.detected_cad_unit}` : ""}
                        </small>
                      </button>
                      {showCadLayers && (
                        <div style={{ padding: "8px 10px", display: "flex", flexDirection: "column", gap: "8px" }}>
                          <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", alignItems: "center" }}>
                            <button
                              type="button"
                              className="mini-btn"
                              disabled={busy}
                              onClick={() =>
                                setCadLayerDraft(
                                  doc.cad_layers
                                    .filter(
                                      (ly) =>
                                        ly.is_on &&
                                        !ly.is_frozen &&
                                        ["structural", "grid", "opening"].includes(ly.category)
                                    )
                                    .map((ly) => ly.name)
                                )
                              }
                            >
                              Select Structural
                            </button>
                            <button
                              type="button"
                              className="mini-btn"
                              disabled={busy}
                              onClick={() => setCadLayerDraft(doc.cad_layers.map((ly) => ly.name))}
                            >
                              Select All
                            </button>
                            <button
                              type="button"
                              className="mini-btn"
                              disabled={busy}
                              onClick={() =>
                                setCadLayerDraft(
                                  doc.cad_layers.filter((ly) => ly.selected).map((ly) => ly.name)
                                )
                              }
                            >
                              Reset
                            </button>
                            <button
                              type="button"
                              className="mini-btn on-approve"
                              disabled={busy || cadLayerDraft.length === 0}
                              onClick={handleApplyCadLayers}
                            >
                              Apply Layers &amp; Re-Render
                            </button>
                          </div>
                          <div
                            style={{
                              display: "grid",
                              gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))",
                              gap: "6px",
                              maxHeight: "170px",
                              overflowY: "auto",
                            }}
                          >
                            {doc.cad_layers.map((ly) => {
                              const checked = cadLayerDraft.includes(ly.name);
                              return (
                                <label
                                  key={ly.name}
                                  className="pdf-check-chip"
                                  style={{ justifyContent: "space-between", fontSize: "11px" }}
                                  title={`Category: ${ly.category} | Entities: ${ly.entity_count} | ${
                                    ly.is_frozen ? "Frozen" : ly.is_on ? "On" : "Off"
                                  }`}
                                >
                                  <span style={{ display: "inline-flex", alignItems: "center", gap: "5px", overflow: "hidden" }}>
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      onChange={(e) => {
                                        if (e.target.checked) {
                                          setCadLayerDraft((prev) =>
                                            prev.includes(ly.name) ? prev : [...prev, ly.name]
                                          );
                                        } else {
                                          setCadLayerDraft((prev) => prev.filter((n) => n !== ly.name));
                                        }
                                      }}
                                    />
                                    <span style={{ textOverflow: "ellipsis", overflow: "hidden", whiteSpace: "nowrap" }}>
                                      {ly.name}
                                    </span>
                                  </span>
                                  <small style={{ opacity: 0.75, whiteSpace: "nowrap" }}>
                                    {ly.category.slice(0, 4)} · {ly.entity_count}
                                    {ly.is_frozen ? " (F)" : !ly.is_on ? " (Off)" : ""}
                                  </small>
                                </label>
                              );
                            })}
                          </div>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Collapsible Detection Settings Bar */}
                  <div className="pdf-detect-settings">
                    <button
                      type="button"
                      className="pdf-settings-toggle"
                      aria-expanded={showDetectSettings}
                      onClick={() => setShowDetectSettings((v) => !v)}
                    >
                      <span>{showDetectSettings ? "▾" : "▸"} Detection Settings</span>
                      <small>
                        {requireGridLabel ? "Labeled Grids" : "All Lines"} ·{" "}
                        {COLUMN_FILL_MODES.find((m) => m.value === columnFillMode)?.label || columnFillMode}{" "}
                        · Col {minColSizeM}–{maxColSizeM}m · Fill ≥{minColFillPct}%
                      </small>
                    </button>
                    {showDetectSettings && (
                      <div className="pdf-settings-fields">
                        <label className="pdf-check-chip">
                          <input
                            type="checkbox"
                            checked={requireGridLabel}
                            onChange={(e) => setRequireGridLabel(e.target.checked)}
                          />
                          <span>Labeled Grids Only</span>
                        </label>
                        <label className="pdf-field-chip">
                          <span>Min Grid Span (%)</span>
                          <input
                            type="number"
                            min="5"
                            max="95"
                            step="1"
                            value={minSpanPct}
                            onChange={(e) => setMinSpanPct(e.target.value)}
                          />
                        </label>
                        <label className="pdf-field-chip">
                          <span>Border Margin (%)</span>
                          <input
                            type="number"
                            min="0"
                            max="25"
                            step="1"
                            value={borderMarginPct}
                            onChange={(e) => setBorderMarginPct(e.target.value)}
                          />
                        </label>
                        <label className="pdf-field-chip">
                          <span>Cluster Tolerance (px)</span>
                          <input
                            type="number"
                            min="1"
                            max="50"
                            step="1"
                            value={clusterTolPx}
                            onChange={(e) => setClusterTolPx(e.target.value)}
                          />
                        </label>
                        <label className="pdf-check-chip">
                          <input
                            type="checkbox"
                            checked={mergeDashed}
                            onChange={(e) => setMergeDashed(e.target.checked)}
                          />
                          <span>Merge dashed</span>
                        </label>
                        <label className="pdf-check-chip">
                          <input
                            type="checkbox"
                            checked={detectLabels}
                            onChange={(e) => setDetectLabels(e.target.checked)}
                          />
                          <span>Detect labels</span>
                        </label>

                        <span className="pdf-settings-divider" aria-hidden="true" />

                        <label className="pdf-field-chip">
                          <span>Column Fill Mode</span>
                          <select
                            className="pdf-select pdf-compact-select"
                            value={columnFillMode}
                            onChange={(e) => setColumnFillMode(e.target.value)}
                          >
                            {COLUMN_FILL_MODES.map((m) => (
                              <option key={m.value} value={m.value}>
                                {m.label}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="pdf-field-chip">
                          <span>Col Size (m)</span>
                          <input
                            type="number"
                            min="0.05"
                            max="5"
                            step="0.02"
                            value={minColSizeM}
                            onChange={(e) => setMinColSizeM(e.target.value)}
                            aria-label="Min column size (m)"
                          />
                          <span>–</span>
                          <input
                            type="number"
                            min="0.1"
                            max="10"
                            step="0.05"
                            value={maxColSizeM}
                            onChange={(e) => setMaxColSizeM(e.target.value)}
                            aria-label="Max column size (m)"
                          />
                        </label>
                        <label className="pdf-field-chip">
                          <span>Min Fill (%)</span>
                          <input
                            type="number"
                            min="5"
                            max="100"
                            step="5"
                            value={minColFillPct}
                            onChange={(e) => setMinColFillPct(e.target.value)}
                          />
                        </label>
                        <label className="pdf-field-chip">
                          <span>Max Aspect Ratio</span>
                          <input
                            type="number"
                            min="1"
                            max="10"
                            step="0.1"
                            value={maxColAspect}
                            onChange={(e) => setMaxColAspect(e.target.value)}
                          />
                        </label>
                        <label className="pdf-check-chip">
                          <input
                            type="checkbox"
                            checked={requireNearGrid}
                            onChange={(e) => setRequireNearGrid(e.target.checked)}
                          />
                          <span>Near Grids Only</span>
                        </label>
                        <label className="pdf-check-chip">
                          <input
                            type="checkbox"
                            checked={detectDiagonalBeams}
                            onChange={(e) => setDetectDiagonalBeams(e.target.checked)}
                          />
                          <span>Detect Diagonal Beams</span>
                        </label>
                      </div>
                    )}
                  </div>
                </>
              )}

            </div>

            {/* Right Review & Transfer Panel */}
            <aside className="pdf-review-col">
              {showLevelsPanel && (
                <>
                  <div className="pdf-review-header">
                    <div>
                      <label>FLOOR-TO-FLOOR LEVELS · PAGE {activePage.page_number}</label>
                      <h3>
                        {approvedLevelsCount} Approved · {pageLevels.length} Structural Levels
                      </h3>
                    </div>
                  </div>

                  {/* Manual Level Entry & Click-on-Sheet Datum Picker (works on scanned / SHX elevations) */}
                  <form
                    onSubmit={handleAddManualLevel}
                    className="pdf-manual-level-card"
                    style={{ marginBottom: "8px", borderLeftColor: "#38bdf8" }}
                  >
                    <div className="pdf-level-top" style={{ gap: "6px" }}>
                      <input
                        type="text"
                        placeholder="Level Label (e.g. 2ND FLOOR LINE)"
                        aria-label="Manual level label"
                        value={manualLvlName}
                        onChange={(e) => setManualLvlName(e.target.value)}
                        required
                      />
                    </div>
                    <div className="pdf-level-num-row" style={{ flexWrap: "wrap", gap: "6px" }}>
                      <label className="pdf-field-chip">
                        <span>Elev (m)</span>
                        <input
                          type="number"
                          step="0.05"
                          aria-label="Manual level elevation"
                          value={manualLvlElev}
                          onChange={(e) => setManualLvlElev(e.target.value)}
                        />
                      </label>
                      <label className="pdf-check-chip">
                        <input
                          type="checkbox"
                          checked={manualLvlApprove}
                          onChange={(e) => setManualLvlApprove(e.target.checked)}
                        />
                        Approve
                      </label>
                    </div>
                    <div className="pdf-cand-actions" style={{ flexWrap: "wrap", gap: "6px" }}>
                      <button
                        type="submit"
                        className="mini-btn on-approve"
                        disabled={busy || !manualLvlName.trim()}
                      >
                        + Add Level Manually
                      </button>
                      <button
                        type="button"
                        className={`mini-btn ${mode === "pick_datum" ? "on-approve" : ""}`}
                        disabled={busy}
                        onClick={() => setMode((m) => (m === "pick_datum" ? "inspect" : "pick_datum"))}
                      >
                        {mode === "pick_datum" ? "Picking Datum (Click Sheet)..." : "Click-on-Sheet to Pick Datum"}
                      </button>
                    </div>
                  </form>

                  <div className="pdf-review-list">
                    {pageLevels.length === 0 ? (
                      <p className="pdf-muted">
                        Click <strong>Extract Floor Levels</strong> to parse structural floor and
                        roof framing levels on this sheet.
                      </p>
                    ) : (
                      pageLevels.map((lvl, idx) => {
                        const draft = levelEdits[lvl.level_id] || {
                          name: lvl.name,
                          elevation_m: String(lvl.elevation_m),
                          story_height_m:
                            lvl.story_height_m !== null ? String(lvl.story_height_m) : "",
                        };
                        const dirty =
                          draft.name !== lvl.name ||
                          String(draft.elevation_m) !== String(lvl.elevation_m) ||
                          (lvl.story_height_m !== null &&
                            String(draft.story_height_m) !== String(lvl.story_height_m));
                        return (
                          <div
                            key={lvl.level_id}
                            className={`pdf-level-card status-${lvl.review_status}`}
                          >
                            <div className="pdf-level-top">
                              <input
                                type="text"
                                value={draft.name}
                                onChange={(e) =>
                                  setLevelEdits((prev) => ({
                                    ...prev,
                                    [lvl.level_id]: { ...draft, name: e.target.value },
                                  }))
                                }
                                aria-label="Level name"
                              />
                              <button
                                type="button"
                                className="mini-btn on-reject"
                                disabled={busy}
                                onClick={() => handleDeleteLevel(lvl.level_id)}
                                aria-label={`Remove level ${draft.name || lvl.level_id}`}
                                title="Remove level"
                              >
                                ×
                              </button>
                            </div>
                            <div className="pdf-level-num-row">
                              <label className="pdf-field-chip">
                                <span>Elev (m)</span>
                                <input
                                  type="number"
                                  step="0.05"
                                  value={draft.elevation_m}
                                  onChange={(e) =>
                                    setLevelEdits((prev) => ({
                                      ...prev,
                                      [lvl.level_id]: { ...draft, elevation_m: e.target.value },
                                    }))
                                  }
                                />
                              </label>
                              {idx > 0 ? (
                                <label className="pdf-field-chip">
                                  <span>ΔH (m)</span>
                                  <input
                                    type="number"
                                    step="0.05"
                                    value={draft.story_height_m}
                                    onChange={(e) =>
                                      setLevelEdits((prev) => ({
                                        ...prev,
                                        [lvl.level_id]: { ...draft, story_height_m: e.target.value },
                                      }))
                                    }
                                  />
                                </label>
                              ) : (
                                <small className="pdf-hint">Base Level</small>
                              )}
                            </div>
                            {lvl.warnings && lvl.warnings.length > 0 && (
                              <div className="pdf-level-warn">{lvl.warnings.join(" ")}</div>
                            )}
                            <div className="pdf-cand-actions">
                              {dirty && (
                                <button
                                  className="mini-btn"
                                  disabled={busy}
                                  onClick={() => {
                                    const patch = { name: draft.name };
                                    if (String(draft.elevation_m) !== String(lvl.elevation_m)) {
                                      patch.elevation_m = parseFloat(draft.elevation_m);
                                    } else if (
                                      idx > 0 &&
                                      String(draft.story_height_m) !== String(lvl.story_height_m)
                                    ) {
                                      patch.story_height_m = parseFloat(draft.story_height_m);
                                    }
                                    handleUpdateLevel(lvl.level_id, patch);
                                  }}
                                >
                                  Save
                                </button>
                              )}
                              <button
                                className={`mini-btn ${lvl.engineer_approved ? "on-approve" : ""}`}
                                disabled={busy}
                                onClick={() =>
                                  handleUpdateLevel(lvl.level_id, {
                                    name: draft.name,
                                    elevation_m: parseFloat(draft.elevation_m),
                                    review_status: "approved",
                                    engineer_approved: true,
                                  })
                                }
                              >
                                Approve
                              </button>
                              <button
                                className={`mini-btn ${lvl.review_status === "rejected" ? "on-reject" : ""}`}
                                disabled={busy}
                                onClick={() =>
                                  handleUpdateLevel(lvl.level_id, {
                                    review_status: "rejected",
                                    engineer_approved: false,
                                  })
                                }
                              >
                                Reject
                              </button>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>

                  <div className="pdf-transfer-box">
                    <button
                      className="primary pdf-transfer-btn"
                      disabled={busy || approvedLevelsCount === 0}
                      onClick={handleTransferLevels}
                    >
                      Transfer Approved Levels to Project ({approvedLevelsCount})
                    </button>
                    <small className="pdf-hint">
                      Writes engineer-approved structural levels into <code>ProjectState.levels</code>{" "}
                      sorted ascending by <code>elevation_m</code>.
                    </small>
                  </div>
                </>
              )}
              {!isElevationOrSection && (
                <>
                  <div className="pdf-review-header">
                    <div>
                      <label>STAGED REVIEW · PAGE {activePage.page_number}</label>
                      <h3>
                        {counts.approved} Approved · {counts.pending} Pending ·{" "}
                        {counts.approvedOpenings} Openings
                      </h3>
                    </div>
                    <div className="pdf-bulk-actions">
                      {selectedIds.length > 0 && (
                        <button
                          type="button"
                          className="secondary"
                          disabled={busy}
                          style={{ borderColor: "#f43f5e", color: "#fda4af" }}
                          title="Delete selected item(s) — or press Delete on keyboard (Ctrl/Shift+Click for multi-select)"
                          onClick={handleDeleteSelected}
                        >
                          Delete Selected ({selectedIds.length})
                        </button>
                      )}
                      <button
                        className="secondary"
                        disabled={busy || counts.total === 0}
                        onClick={() => handleBulkReview("approved")}
                      >
                        Approve All
                      </button>
                      <button
                        className="secondary"
                        disabled={busy || counts.total === 0}
                        onClick={() => handleBulkReview("rejected")}
                      >
                        Reject All
                      </button>
                    </div>
                  </div>

                  <div className="pdf-review-list">
                    <div className="pdf-review-section-head">
                      <h4>Grid Lines ({pageGrids.length})</h4>
                      {activeRegion && (
                        <button
                          type="button"
                          className="mini-btn on-reject"
                          disabled={
                            busy ||
                            !(doc.grid_candidates || []).some(
                              (g) => g.region_id === activeRegion.region_id
                            )
                          }
                          onClick={handleClearRegionGrids}
                          title={`Clear all grid lines in '${activeRegion.name}'`}
                        >
                          Clear Grids
                        </button>
                      )}
                    </div>
                    {pageGrids.length === 0 ? (
                      <p className="pdf-muted">
                        No grids on this page yet. Detect, trace manually, or stamp Master Grid.
                      </p>
                    ) : (
                      pageGrids.map((g) => (
                        <div
                          key={g.id}
                          tabIndex={0}
                          className={`pdf-cand-row status-${g.status} ${selectedId === g.id || selectedIds.includes(g.id) ? "selected" : ""}`}
                          onClick={(ev) => selectCandidate(g.id, ev)}
                          onKeyDown={(ev) => handleInteractiveKeyDown(ev, () => selectCandidate(g.id, ev))}
                        >
                          <div className="pdf-cand-info">
                            <strong>
                              {g.axis.toUpperCase()}-Grid {g.label}
                            </strong>
                            <small>
                              {g.coord_m !== null ? `${g.coord_m.toFixed(3)} m` : `${g.coord_px} px`}{" "}
                              · {g.source}
                              {g.transferred ? " · Transferred" : ""}
                            </small>
                          </div>
                          <div className="pdf-cand-actions">
                            {selectedId === g.id && (
                              <>
                                <button
                                  type="button"
                                  className="mini-btn"
                                  disabled={busy}
                                  aria-label={`Nudge grid ${g.label} left (-2 px)`}
                                  title="Nudge grid -2 px"
                                  onClick={(ev) => {
                                    ev.stopPropagation();
                                    handleReviewCandidate(g.id, { coord_px: g.coord_px - 2 });
                                  }}
                                >
                                  ◀
                                </button>
                                <button
                                  type="button"
                                  className="mini-btn"
                                  disabled={busy}
                                  aria-label={`Nudge grid ${g.label} right (+2 px)`}
                                  title="Nudge grid +2 px"
                                  onClick={(ev) => {
                                    ev.stopPropagation();
                                    handleReviewCandidate(g.id, { coord_px: g.coord_px + 2 });
                                  }}
                                >
                                  ▶
                                </button>
                              </>
                            )}
                            <button
                              type="button"
                              className={`mini-btn ${g.status === "approved" ? "on-approve" : ""}`}
                              disabled={busy}
                              aria-label={`Approve grid ${g.label}`}
                              title={`Approve grid ${g.label}`}
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(g.id, { status: "approved" });
                              }}
                            >
                              ✓
                            </button>
                            <button
                              type="button"
                              className={`mini-btn ${g.status === "rejected" ? "on-reject" : ""}`}
                              disabled={busy}
                              aria-label={`Reject grid ${g.label}`}
                              title={`Reject grid ${g.label}`}
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(g.id, { status: "rejected" });
                              }}
                            >
                              −
                            </button>
                            <button
                              type="button"
                              className="mini-btn on-reject"
                              disabled={busy}
                              aria-label={`Delete grid ${g.label}`}
                              title="Delete grid"
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleDeleteElement(g.id);
                              }}
                            >
                              ×
                            </button>
                          </div>
                        </div>
                      ))
                    )}

                    <h4>Columns ({pageCols.length})</h4>
                    {pageCols.length === 0 ? (
                      <p className="pdf-muted">
                        No columns yet. Switch to <strong>Place Column</strong> and snap to grid
                        intersections.
                      </p>
                    ) : (
                      pageCols.map((c) => (
                        <div
                          key={c.id}
                          tabIndex={0}
                          className={`pdf-cand-row status-${c.status} ${selectedId === c.id || selectedIds.includes(c.id) ? "selected" : ""}`}
                          onClick={(ev) => selectCandidate(c.id, ev)}
                          onKeyDown={(ev) => handleInteractiveKeyDown(ev, () => selectCandidate(c.id, ev))}
                        >
                          <div className="pdf-cand-info">
                            <strong>
                              {c.column_id} {c.grid ? `(${c.grid})` : ""}
                            </strong>
                            <small>
                              {c.x_m !== null && c.y_m !== null
                                ? `(${c.x_m.toFixed(2)}, ${c.y_m.toFixed(2)}) m`
                                : `(${c.x_px}, ${c.y_px}) px`}{" "}
                              · {Math.round(c.width_mm)}×{Math.round(c.depth_mm)} mm
                              {c.transferred ? " · Transferred" : ""}
                            </small>
                          </div>
                          <div className="pdf-cand-actions">
                            {selectedId === c.id && gridIntersections.length > 0 && (
                              <button
                                type="button"
                                className="mini-btn"
                                disabled={busy}
                                aria-label={`Snap column ${c.column_id} to nearest grid intersection`}
                                title="Snap column to nearest grid intersection"
                                onClick={(ev) => {
                                  ev.stopPropagation();
                                  handleSnapSingleColumn(c);
                                }}
                              >
                                ⌖
                              </button>
                            )}
                            <button
                              type="button"
                              className={`mini-btn ${c.status === "approved" ? "on-approve" : ""}`}
                              disabled={busy}
                              aria-label={`Approve column ${c.column_id}`}
                              title={`Approve column ${c.column_id}`}
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(c.id, { status: "approved" });
                              }}
                            >
                              ✓
                            </button>
                            <button
                              type="button"
                              className={`mini-btn ${c.status === "rejected" ? "on-reject" : ""}`}
                              disabled={busy}
                              aria-label={`Reject column ${c.column_id}`}
                              title={`Reject column ${c.column_id}`}
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(c.id, { status: "rejected" });
                              }}
                            >
                              −
                            </button>
                            <button
                              type="button"
                              className="mini-btn on-reject"
                              disabled={busy}
                              aria-label={`Delete column ${c.column_id}`}
                              title="Delete column"
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleDeleteElement(c.id);
                              }}
                            >
                              ×
                            </button>
                          </div>
                        </div>
                      ))
                    )}

                    <h4>Diagonal Beams ({pageBeams.length})</h4>
                    {pageBeams.length === 0 ? (
                      <p className="pdf-muted">
                        No diagonal beams yet. Detect vector framing or use{" "}
                        <strong>Draw Diagonal Beam</strong>.
                      </p>
                    ) : (
                      pageBeams.map((b) => (
                        <div
                          key={b.id}
                          tabIndex={0}
                          className={`pdf-cand-row status-${b.status} ${selectedId === b.id || selectedIds.includes(b.id) ? "selected" : ""}`}
                          style={{ borderLeftColor: "#a855f7" }}
                          onClick={(ev) => selectCandidate(b.id, ev)}
                          onKeyDown={(ev) => handleInteractiveKeyDown(ev, () => selectCandidate(b.id, ev))}
                        >
                          <div className="pdf-cand-info">
                            <strong>
                              {b.beam_id || "DB"} {b.grid_ref ? `(${b.grid_ref})` : ""}
                            </strong>
                            <small>
                              {b.length_m != null ? `${b.length_m.toFixed(2)} m · ` : ""}
                              {b.angle_deg.toFixed(1)}° · {b.source}
                              {b.transferred ? " · Transferred" : ""}
                            </small>
                          </div>
                          <div className="pdf-cand-actions" style={{ flexWrap: "wrap" }}>
                            <select
                              className="region-level-select"
                              value={b.member_type}
                              disabled={busy}
                              aria-label={`Member type for ${b.beam_id || b.id}`}
                              onClick={(ev) => ev.stopPropagation()}
                              onChange={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(b.id, { member_type: ev.target.value });
                              }}
                            >
                              {BEAM_MEMBER_TYPES.map((t) => (
                                <option key={t.value} value={t.value}>
                                  {t.label}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              className={`mini-btn ${b.status === "approved" ? "on-approve" : ""}`}
                              disabled={busy}
                              aria-label={`Approve beam ${b.beam_id || b.id}`}
                              title={`Approve beam ${b.beam_id || b.id}`}
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(b.id, { status: "approved" });
                              }}
                            >
                              ✓
                            </button>
                            <button
                              type="button"
                              className={`mini-btn ${b.status === "rejected" ? "on-reject" : ""}`}
                              disabled={busy}
                              aria-label={`Reject beam ${b.beam_id || b.id}`}
                              title={`Reject beam ${b.beam_id || b.id}`}
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleReviewCandidate(b.id, { status: "rejected" });
                              }}
                            >
                              −
                            </button>
                            <button
                              type="button"
                              className="mini-btn on-reject"
                              disabled={busy}
                              aria-label={`Delete beam ${b.beam_id || b.id}`}
                              title="Delete diagonal beam"
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleDeleteElement(b.id);
                              }}
                            >
                              ×
                            </button>
                          </div>
                        </div>
                      ))
                    )}

                    <h4>Floor Openings ({pageOpenings.length})</h4>
                    {pageOpenings.length === 0 ? (
                      <p className="pdf-muted">
                        No openings yet. Use <strong>Trace Opening (Polygon)</strong> for
                        stairwells, airwells, or shafts.
                      </p>
                    ) : (
                      pageOpenings.map((op) => (
                        <div
                          key={op.opening_id}
                          tabIndex={0}
                          className={`pdf-cand-row ${selectedId === op.opening_id || selectedIds.includes(op.opening_id) ? "selected" : ""}`}
                          style={{ borderLeftColor: openingColor(op.category) }}
                          onClick={(ev) => selectCandidate(op.opening_id, ev)}
                          onKeyDown={(ev) =>
                            handleInteractiveKeyDown(ev, () => selectCandidate(op.opening_id, ev))
                          }
                        >
                          <div className="pdf-cand-info">
                            <strong>{op.label}</strong>
                            <small>
                              {op.category} · {op.polygon_px.length} pts
                              {op.floor_level ? ` · ${op.floor_level}` : ""}
                              {op.transferred ? " · Transferred" : ""}
                            </small>
                          </div>
                          <div className="pdf-cand-actions">
                            <button
                              type="button"
                              className="mini-btn on-reject"
                              disabled={busy}
                              aria-label={`Delete opening ${op.label || op.opening_id}`}
                              title="Delete opening"
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleDeleteOpening(op.opening_id);
                              }}
                            >
                              ×
                            </button>
                          </div>
                        </div>
                      ))
                    )}

                    <h4>CHB Wall Lines ({pageChbWalls.length})</h4>
                    {pageChbWalls.length === 0 ? (
                      <p className="pdf-muted">
                        No tagged CHB walls yet. Use <strong>Trace CHB Wall</strong> to tag 100 / 150 / 200 mm walls.
                      </p>
                    ) : (
                      pageChbWalls.map((w) => (
                        <div
                          key={w.wall_id}
                          tabIndex={0}
                          className={`pdf-cand-row ${selectedId === w.wall_id || selectedIds.includes(w.wall_id) ? "selected" : ""}`}
                          style={{
                            borderLeftColor:
                              w.thickness_mm === 200 ? "#fb7185" : w.thickness_mm === 150 ? "#f59e0b" : "#38bdf8",
                          }}
                          onClick={(ev) => selectCandidate(w.wall_id, ev)}
                          onKeyDown={(ev) =>
                            handleInteractiveKeyDown(ev, () => selectCandidate(w.wall_id, ev))
                          }
                        >
                          <div className="pdf-cand-info">
                            <strong>{w.label || `${w.thickness_mm}mm CHB`}</strong>
                            <small>
                              {w.thickness_mm} mm · H={w.height_m.toFixed(2)} m
                              {w.floor_level ? ` · ${w.floor_level}` : ""}
                              {w.transferred ? " · Transferred" : ""}
                            </small>
                          </div>
                          <div className="pdf-cand-actions">
                            <button
                              type="button"
                              className="mini-btn on-reject"
                              disabled={busy}
                              aria-label={`Delete CHB wall ${w.label || w.wall_id}`}
                              title="Delete CHB wall"
                              onClick={async (ev) => {
                                ev.stopPropagation();
                                setBusy(true);
                                setError("");
                                try {
                                  const updated = await apiJson(
                                    `/api/projects/${pid}/pdf-imports/${encodeURIComponent(doc.doc_id)}/chb-walls/${encodeURIComponent(w.wall_id)}`,
                                    { method: "DELETE" }
                                  );
                                  setDoc(updated);
                                  setNotice(`Deleted CHB wall ${w.label || w.wall_id}.`);
                                } catch (err) {
                                  setError(err.message);
                                } finally {
                                  setBusy(false);
                                }
                              }}
                            >
                              ×
                            </button>
                          </div>
                        </div>
                      ))
                    )}
                  </div>

                  {diagnostics && (
                    <div
                      data-testid="preflight-diagnostics-card"
                      style={{
                        marginBottom: "8px",
                        padding: "8px 10px",
                        borderRadius: "8px",
                        background: "rgba(15, 23, 42, 0.72)",
                        border:
                          diagnostics.issues && diagnostics.issues.length > 0
                            ? "1px solid rgba(245, 158, 11, 0.5)"
                            : "1px solid rgba(69, 201, 168, 0.4)",
                        fontSize: "11px",
                        display: "flex",
                        flexDirection: "column",
                        gap: "6px",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <strong>Pre-Flight Diagnostics</strong>
                        <span style={{ opacity: 0.85 }}>
                          {diagnostics.x_grid_count}X × {diagnostics.y_grid_count}Y ·{" "}
                          {diagnostics.approved_column_count}/{diagnostics.column_count}C
                          {diagnostics.diagonal_beam_count > 0
                            ? ` · ${diagnostics.approved_diagonal_beam_count}/${diagnostics.diagonal_beam_count}DB`
                            : ""}
                        </span>
                      </div>
                      {diagnostics.footprint_x_m != null && diagnostics.footprint_y_m != null && (
                        <div style={{ opacity: 0.85 }}>
                          Footprint: {diagnostics.footprint_x_m.toFixed(2)} ×{" "}
                          {diagnostics.footprint_y_m.toFixed(2)} m
                          {diagnostics.min_bay_m != null && diagnostics.max_bay_m != null
                            ? ` · Bays ${diagnostics.min_bay_m.toFixed(2)}–${diagnostics.max_bay_m.toFixed(2)} m`
                            : ""}
                        </div>
                      )}
                      {diagnostics.issues && diagnostics.issues.length > 0 ? (
                        <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                          {diagnostics.issues.map((iss, idx) => {
                            const isActive =
                              iss.candidate_ids.length > 0 &&
                              iss.candidate_ids.every((cid) => highlightedCandIds.includes(cid));
                            return (
                              <button
                                key={`${iss.code}-${idx}`}
                                type="button"
                                className="mini-btn"
                                style={{
                                  textAlign: "left",
                                  whiteSpace: "normal",
                                  lineHeight: 1.3,
                                  background: isActive
                                    ? "rgba(245, 158, 11, 0.28)"
                                    : iss.severity === "info"
                                    ? "rgba(56, 189, 248, 0.14)"
                                    : "rgba(245, 158, 11, 0.14)",
                                  borderColor:
                                    iss.severity === "info"
                                      ? "rgba(56, 189, 248, 0.45)"
                                      : "rgba(245, 158, 11, 0.55)",
                                  color: "#f8fafc",
                                }}
                                onClick={() => {
                                  if (iss.candidate_ids.length === 0) return;
                                  setHighlightedCandIds(isActive ? [] : iss.candidate_ids);
                                }}
                                title={
                                  iss.candidate_ids.length > 0
                                    ? "Click to highlight affected candidates on canvas"
                                    : iss.message
                                }
                              >
                                {iss.severity === "info" ? "ℹ " : "⚠ "}
                                {iss.message}
                              </button>
                            );
                          })}
                        </div>
                      ) : (
                        <div style={{ color: "#45c9a8" }}>
                          ✓ Ready for transfer — no geometric conflicts detected.
                        </div>
                      )}
                    </div>
                  )}

                  <div className="pdf-transfer-box">
                    <div className="pdf-inline-form">
                      <select
                        value={mergeMode}
                        onChange={(e) => setMergeMode(e.target.value)}
                        disabled={busy}
                        aria-label="Transfer merge mode"
                      >
                        <option value="merge">Merge with existing project geometry</option>
                        <option value="replace_geometry">Replace project grids, columns &amp; openings</option>
                      </select>
                    </div>
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 6,
                        padding: "8px 10px",
                        borderRadius: 6,
                        background: "rgba(15, 23, 42, 0.7)",
                        border: "1px solid #1e293b",
                        marginBottom: 8,
                      }}
                    >
                      <label className="pdf-check-chip" style={{ margin: 0 }}>
                        <input
                          type="checkbox"
                          checked={autoAddRoof}
                          onChange={(e) => setAutoAddRoof(e.target.checked)}
                          disabled={busy}
                        />
                        <span>Auto-add Roof Beam level (+1 story) if no Roof Plan is included</span>
                      </label>
                      {autoAddRoof && (
                        <div className="pdf-inline-form" style={{ gap: 6 }}>
                          <select
                            className="pdf-select"
                            value={roofFramingStyle}
                            onChange={(e) => setRoofFramingStyle(e.target.value)}
                            disabled={busy}
                            aria-label="Roof framing style"
                            style={{ flex: 1 }}
                          >
                            <option value="full_grid">Full Grid (Roof Deck)</option>
                            <option value="perimeter_only">Perimeter Tie-Beams Only (Pitched Roof)</option>
                          </select>
                          <label className="pdf-field-chip" title="Default story height above top floor">
                            <span>+H (m)</span>
                            <input
                              type="number"
                              step="0.1"
                              min="1.5"
                              max="8.0"
                              value={defaultRoofHeightM}
                              onChange={(e) => setDefaultRoofHeightM(e.target.value)}
                              disabled={busy}
                              style={{ width: 64 }}
                            />
                          </label>
                        </div>
                      )}
                    </div>
                    <button
                      className="primary pdf-transfer-btn"
                      disabled={!canTransfer}
                      onClick={handleTransfer}
                    >
                      Transfer Approved to Project ({counts.approvedGrids}G · {counts.approvedCols}C
                      {counts.approvedBeams > 0 ? ` · ${counts.approvedBeams}B` : ""}
                      {counts.approvedOpenings > 0 ? ` · ${counts.approvedOpenings}O` : ""})
                    </button>
                    <small className="pdf-hint">
                      {!hasConfirmedScale
                        ? "Confirm scale calibration to unlock transfer."
                        : totalApprovedToTransfer === 0
                          ? "Approve at least one grid, column, or opening to enable transfer."
                          : "Transfers approved grids, columns, and polygon openings to ProjectState."}
                    </small>
                  </div>
                </>
              )}
            </aside>
          </div>
        </>
      )}

      {clearGridsConfirm && (
        <div
          className="modal-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) setClearGridsConfirm(null);
          }}
        >
          <div
            className="modal"
            ref={clearGridsModalRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="clear-grids-modal-title"
            tabIndex={-1}
          >
            <div className="modal-head">
              <h2 id="clear-grids-modal-title">Clear Region Grid Lines?</h2>
              <button
                type="button"
                className="secondary mini"
                onClick={() => setClearGridsConfirm(null)}
              >
                Close
              </button>
            </div>
            <p className="pdf-hint" style={{ marginTop: "6px" }}>
              Clear all <strong>{clearGridsConfirm.count}</strong> grid line(s) in region{" "}
              <strong>&lsquo;{clearGridsConfirm.regionName}&rsquo;</strong>? Columns and openings
              will be kept.
            </p>
            <div className="geom-header-actions" style={{ justifyContent: "flex-end", marginTop: "14px" }}>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => setClearGridsConfirm(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                disabled={busy}
                onClick={() => executeClearRegionGrids(clearGridsConfirm)}
              >
                Clear {clearGridsConfirm.count} Grid Line(s)
              </button>
            </div>
          </div>
        </div>
      )}

      {deleteImportConfirm && (
        <div
          className="modal-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) setDeleteImportConfirm(null);
          }}
        >
          <div
            className="modal"
            ref={deleteImportModalRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-import-modal-title"
            tabIndex={-1}
          >
            <div className="modal-head">
              <h2 id="delete-import-modal-title">Delete Imported Plan?</h2>
              <button
                type="button"
                className="secondary mini"
                onClick={() => setDeleteImportConfirm(null)}
              >
                Close
              </button>
            </div>
            <p className="pdf-hint" style={{ marginTop: "6px" }}>
              Delete imported plan <strong>&lsquo;{deleteImportConfirm.filename}&rsquo;</strong> (
              <code>{deleteImportConfirm.doc_id}</code>) and all its rendered pages? This cannot be
              undone.
            </p>
            <div className="geom-header-actions" style={{ justifyContent: "flex-end", marginTop: "14px" }}>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => setDeleteImportConfirm(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                disabled={busy}
                onClick={() => executeDeleteImport(deleteImportConfirm)}
              >
                Delete Import
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
