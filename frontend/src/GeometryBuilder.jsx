import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiJson } from "./api.js";
import { createPinchTracker } from "./utils/touchGestures.js";
import { handleInteractiveKeyDown, useDialogA11y, useEscapeKey } from "./utils/useDialogA11y.js";

const MEMBER_COLORS = {
  column: "#38bdf8",
  primary_beam: "#45c9a8",
  secondary_beam: "#f59e0b",
  tie_beam: "#f59e0b",
  trimmer_beam: "#fb923c",
  cantilever_beam: "#ec4899",
  edge_beam: "#2dd4bf",
};

const OPENING_COLORS = {
  stairwell: "#f59e0b",
  airwell: "#38bdf8",
  shaft_other: "#c084fc",
};

function project3D(pt, center, yaw, pitch, scale, width, height) {
  const dx = pt.x - center.x;
  const dy = pt.y - center.y;
  const dz = pt.z - center.z;

  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);

  // Rotate around Y-up axis (yaw)
  const x1 = dx * cy - dz * sy;
  const z1 = dx * sy + dz * cy;
  // Rotate around X axis (pitch)
  const y2 = dy * cp - z1 * sp;
  const z2 = dy * sp + z1 * cp;

  // Gentle perspective foreshortening
  const camDist = 65;
  const persp = camDist / Math.max(camDist - z2, 12);

  return {
    sx: width * 0.5 + x1 * scale * persp,
    sy: height * 0.54 - y2 * scale * persp,
    depth: z2,
  };
}

export default function GeometryBuilder({ project, onClose, onUpdated }) {
  const pid = encodeURIComponent(project.project_id);
  const canvasRef = useRef(null);
  const svg2dRef = useRef(null);
  const orbitRef = useRef({ dragging: false, lastX: 0, lastY: 0 });
  const pinch3dRef = useRef(createPinchTracker());
  const pinch2dRef = useRef(createPinchTracker());

  const [fullProject, setFullProject] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [stdPreview, setStdPreview] = useState(null);
  useEscapeKey(Boolean(stdPreview), () => setStdPreview(null));

  // Generation options
  const [supportType, setSupportType] = useState("FIXED");
  const [includeBaseTies, setIncludeBaseTies] = useState(false);
  const [skipOpenings, setSkipOpenings] = useState(true);
  const [includeRoofSlab, setIncludeRoofSlab] = useState(false);
  const [snapTol, setSnapTol] = useState("0.05");
  const [maxBeamSpan, setMaxBeamSpan] = useState("20.0");
  const [deleteConfirm, setDeleteConfirm] = useState(null);
  const deleteModalRef = useRef(null);
  useDialogA11y(Boolean(deleteConfirm), () => setDeleteConfirm(null), deleteModalRef);
  const [footingDepth, setFootingDepth] = useState("0.00");
  const [autoDetectCantilevers, setAutoDetectCantilevers] = useState(false);
  const [autoConnectEdgeBeams, setAutoConnectEdgeBeams] = useState(false);
  const [autoInsertSecondaryBeams, setAutoInsertSecondaryBeams] = useState(false);
  const [maxSlabPanelSpan, setMaxSlabPanelSpan] = useState("4.0");
  const [endReleaseMode, setEndReleaseMode] = useState("hybrid");

  // Viewports & Interactive Editor state
  const [viewLayout, setViewLayout] = useState("split"); // split | 3d | 2d
  const [storyFilter, setStoryFilter] = useState("ALL");
  const [activeFloor, setActiveFloor] = useState("");
  const [editorMode, setEditorMode] = useState("inspect"); // inspect | add_beam | delete_member | toggle_support
  const [addBeamType, setAddBeamType] = useState("primary_beam");
  const [replicateAllFloors, setReplicateAllFloors] = useState(false);
  const [beamStartNodeId, setBeamStartNodeId] = useState(null);
  const [beamSnapPreview, setBeamSnapPreview] = useState(null);
  const [cantileverLenM, setCantileverLenM] = useState("1.5");
  const [cantileverDir, setCantileverDir] = useState("+X");
  const [rwStartNodeId, setRwStartNodeId] = useState(null);
  const [rwHeightM, setRwHeightM] = useState("2.8");
  const [rwBackfillSide, setRwBackfillSide] = useState("exterior");
  const [rwChainMode, setRwChainMode] = useState(true);
  const [selectedEntity, setSelectedEntity] = useState(null);
  const [selectedMemberIds, setSelectedMemberIds] = useState([]);
  const [selectedIssueIdx, setSelectedIssueIdx] = useState(null);

  // 3D Orbit camera state
  const [yaw, setYaw] = useState(-0.68);
  const [pitch, setPitch] = useState(0.46);
  const [zoom3d, setZoom3d] = useState(1.0);

  // 2D Floor Plan Zoom & Pan state
  const [zoom2d, setZoom2d] = useState(1.0);
  const [pan2d, setPan2d] = useState({ x: 0, y: 0 });
  const [show2dLabels, setShow2dLabels] = useState(true);
  const pan2dRef = useRef({
    dragging: false,
    moved: false,
    startX: 0,
    startY: 0,
    origPanX: 0,
    origPanY: 0,
  });

  const vbW2d = 640 / zoom2d;
  const vbH2d = 440 / zoom2d;
  const vbX2d = (640 - vbW2d) * 0.5 + pan2d.x;
  const vbY2d = (440 - vbH2d) * 0.5 + pan2d.y;
  const zoom2dStateRef = useRef({ zoom2d: 1.0, pan2d: { x: 0, y: 0 } });
  zoom2dStateRef.current = { zoom2d, pan2d };

  function handleZoom2dStep(factor) {
    setZoom2d((z) => {
      const next = Math.max(1.0, Math.min(8.0, Number((z * factor).toFixed(3))));
      if (next <= 1.001) setPan2d({ x: 0, y: 0 });
      return next;
    });
  }

  function handleReset2dView() {
    setZoom2d(1.0);
    setPan2d({ x: 0, y: 0 });
  }

  useEffect(() => {
    const svg = svg2dRef.current;
    if (!svg) return;
    const onSvgWheel = (e) => {
      e.preventDefault();
      const { zoom2d: curZoom, pan2d: curPan } = zoom2dStateRef.current;
      const factor = e.deltaY < 0 ? 1.2 : 1 / 1.2;
      const nextZoom = Math.max(1.0, Math.min(8.0, Number((curZoom * factor).toFixed(3))));
      if (nextZoom === curZoom) return;
      if (nextZoom <= 1.001) {
        setZoom2d(1.0);
        setPan2d({ x: 0, y: 0 });
        return;
      }
      const rect = svg.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        const fx = (e.clientX - rect.left) / rect.width;
        const fy = (e.clientY - rect.top) / rect.height;
        const curW = 640 / curZoom;
        const curH = 440 / curZoom;
        const curX = (640 - curW) * 0.5 + curPan.x;
        const curY = (440 - curH) * 0.5 + curPan.y;
        const focusX = curX + fx * curW;
        const focusY = curY + fy * curH;
        const newW = 640 / nextZoom;
        const newH = 440 / nextZoom;
        const newVbX = focusX - fx * newW;
        const newVbY = focusY - fy * newH;
        setPan2d({
          x: newVbX - (640 - newW) * 0.5,
          y: newVbY - (440 - newH) * 0.5,
        });
      }
      setZoom2d(nextZoom);
    };
    svg.addEventListener("wheel", onSvgWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onSvgWheel);
  }, [viewLayout, activeFloor, fullProject?.structural_model?.nodes?.length]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onCanvasWheel = (e) => {
      e.preventDefault();
      const f = e.deltaY < 0 ? 1.12 : 1 / 1.12;
      setZoom3d((z) => Math.min(4.0, Math.max(0.4, Number((z * f).toFixed(3)))));
    };
    canvas.addEventListener("wheel", onCanvasWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onCanvasWheel);
  }, [viewLayout, fullProject?.structural_model?.nodes?.length]);

  function handleSvg2DPointerDown(e) {
    const res = pinch2dRef.current.onDown(e);
    if (res.pinching) {
      pan2dRef.current.dragging = false;
      pan2dRef.current.moved = true;
      return;
    }
    if (e.pointerType !== "touch" && e.button !== 0 && e.button !== 1) return;
    if (e.button === 1) e.preventDefault();
    pan2dRef.current = {
      dragging: true,
      moved: false,
      startX: e.clientX,
      startY: e.clientY,
      origPanX: pan2d.x,
      origPanY: pan2d.y,
    };
  }

  function handleSvg2DPointerMove(e) {
    const pinchRes = pinch2dRef.current.onMove(e);
    if (pinchRes.pinching) {
      pan2dRef.current.dragging = false;
      pan2dRef.current.moved = true;
      const svg = svg2dRef.current;
      const { zoom2d: curZoom, pan2d: curPan } = zoom2dStateRef.current;
      const nextZoom = Math.max(
        1.0,
        Math.min(8.0, Number((curZoom * pinchRes.scaleDelta).toFixed(3)))
      );
      let nextPan = curPan;
      if (nextZoom <= 1.001) {
        nextPan = { x: 0, y: 0 };
      } else if (svg) {
        const rect = svg.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          const fx = (pinchRes.midX - rect.left) / rect.width;
          const fy = (pinchRes.midY - rect.top) / rect.height;
          const curW = 640 / curZoom;
          const curH = 440 / curZoom;
          const curX = (640 - curW) * 0.5 + curPan.x;
          const curY = (440 - curH) * 0.5 + curPan.y;
          const focusX = curX + fx * curW;
          const focusY = curY + fy * curH;
          const newW = 640 / nextZoom;
          const newH = 440 / nextZoom;
          const panShiftX = -(pinchRes.panDx * newW) / rect.width;
          const panShiftY = -(pinchRes.panDy * newH) / rect.height;
          const newVbX = focusX - fx * newW;
          const newVbY = focusY - fy * newH;
          nextPan = {
            x: newVbX - (640 - newW) * 0.5 + panShiftX,
            y: newVbY - (440 - newH) * 0.5 + panShiftY,
          };
        }
      }
      zoom2dStateRef.current = { zoom2d: nextZoom, pan2d: nextPan };
      setZoom2d(nextZoom);
      setPan2d(nextPan);
      return;
    }

    if (pan2dRef.current.dragging) {
      const dx = e.clientX - pan2dRef.current.startX;
      const dy = e.clientY - pan2dRef.current.startY;
      if (Math.hypot(dx, dy) > 4) {
        pan2dRef.current.moved = true;
      }
      const svg = svg2dRef.current;
      if (svg && pan2dRef.current.moved) {
        const rect = svg.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          const scaleX = vbW2d / rect.width;
          const scaleY = vbH2d / rect.height;
          const nextPan = {
            x: pan2dRef.current.origPanX - dx * scaleX,
            y: pan2dRef.current.origPanY - dy * scaleY,
          };
          zoom2dStateRef.current = { zoom2d: zoom2dStateRef.current.zoom2d, pan2d: nextPan };
          setPan2d(nextPan);
        }
      }
      return;
    }
    handleSvg2DMouseMove(e);
  }

  function handleSvg2DPointerUp(e) {
    const res = pinch2dRef.current.onUp(e);
    if (res.count === 0) {
      pan2dRef.current.dragging = false;
    } else if (res.remaining) {
      const { zoom2d: curZoom, pan2d: curPan } = zoom2dStateRef.current;
      pan2dRef.current = {
        dragging: curZoom > 1.001,
        moved: true,
        startX: res.remaining.x,
        startY: res.remaining.y,
        origPanX: curPan.x,
        origPanY: curPan.y,
      };
    }
    if (res.wasPinch) {
      pan2dRef.current.moved = true;
    }
  }



  async function loadProject(signal = null) {
    try {
      const opts = signal ? { signal } : {};
      const data = await apiJson(`/api/projects/${pid}`, opts);
      if (signal?.aborted) return;
      setFullProject(data);
      const sm = data.structural_model;
      if (sm?.options) {
        setSupportType(sm.options.default_support_type || "FIXED");
        setIncludeBaseTies(sm.options.include_base_tie_beams ?? false);
        setSkipOpenings(sm.options.skip_beams_through_openings ?? true);
        setIncludeRoofSlab(sm.options.include_roof_slab ?? false);
        setSnapTol(String(sm.options.snap_tolerance_m ?? 0.05));
        setMaxBeamSpan(String(sm.options.max_beam_span_m ?? 20.0));
        setFootingDepth(Number(sm.options.footing_depth_m ?? 0).toFixed(2));
        setAutoDetectCantilevers(sm.options.auto_detect_cantilevers ?? false);
        setAutoConnectEdgeBeams(sm.options.auto_connect_edge_beams ?? false);
        setAutoInsertSecondaryBeams(sm.options.auto_insert_secondary_beams ?? false);
        setMaxSlabPanelSpan(String(sm.options.max_slab_panel_span_m ?? 4.0));
        setEndReleaseMode(sm.options.end_release_mode || "hybrid");
      }
      const sortedLvls = (data.levels || []).slice().sort((a, b) => a.elevation_m - b.elevation_m);
      if (sortedLvls.length > 0) {
        setActiveFloor((prev) =>
          sortedLvls.some((l) => l.id === prev)
            ? prev
            : (sortedLvls[1]?.id || sortedLvls[0].id)
        );
      }
      // Run fresh structured integrity validation on load when geometry exists
      if (sm?.nodes?.length > 0 && !signal?.aborted) {
        try {
          const validated = await apiJson(
            `/api/projects/${pid}/geometry/validate`,
            signal ? { method: "POST", signal } : { method: "POST" }
          );
          if (!signal?.aborted) {
            setFullProject((prev) => (prev ? { ...prev, structural_model: validated } : prev));
          }
        } catch (valErr) {
          if (valErr?.name === "AbortError" || signal?.aborted) return;
          // Non-fatal; keep loaded model
        }
      }
    } catch (e) {
      if (e?.name === "AbortError" || signal?.aborted) return;
      setError(e.message);
    }
  }

  useEffect(() => {
    const ctrl = new AbortController();
    loadProject(ctrl.signal);
    return () => {
      ctrl.abort();
    };
  }, [project.project_id]);

  const model = fullProject?.structural_model || {
    nodes: [],
    members: [],
    slab_panels: [],
    validation_issues: [],
    engineer_approved: false,
  };

  const sortedLevels = useMemo(
    () => (fullProject?.levels || []).slice().sort((a, b) => a.elevation_m - b.elevation_m),
    [fullProject?.levels]
  );

  const nodeMap = useMemo(() => {
    const m = new Map();
    for (const n of model.nodes || []) m.set(n.node_id, n);
    return m;
  }, [model.nodes]);

  const memberMap = useMemo(() => {
    const m = new Map();
    for (const mem of model.members || []) m.set(mem.member_id, mem);
    return m;
  }, [model.members]);

  const assignmentByMemberId = useMemo(() => {
    const map = new Map();
    for (const asgn of fullProject?.member_sizing?.member_assignments || []) {
      map.set(asgn.member_id, asgn);
    }
    return map;
  }, [fullProject?.member_sizing?.member_assignments]);

  const selectedIssue =
    selectedIssueIdx !== null ? (model.validation_issues || [])[selectedIssueIdx] || null : null;

  const hasDuplicateIssues = useMemo(
    () =>
      (model.validation_issues || []).some(
        (iss) => iss.code === "DUPLICATE_NODE" || iss.code === "DUPLICATE_MEMBER"
      ),
    [model.validation_issues]
  );

  const issueHighlight = useMemo(() => {
    const primaryNodes = new Set();
    const duplicateNodes = new Set();
    const warnNodes = new Set();
    const primaryMembers = new Set();
    const duplicateMembers = new Set();
    const warnMembers = new Set();

    if (!selectedIssue) {
      return { primaryNodes, duplicateNodes, warnNodes, primaryMembers, duplicateMembers, warnMembers };
    }

    if (selectedIssue.primary_node_id != null) primaryNodes.add(selectedIssue.primary_node_id);
    if (selectedIssue.duplicate_node_id != null) duplicateNodes.add(selectedIssue.duplicate_node_id);
    if (selectedIssue.primary_member_id != null) primaryMembers.add(selectedIssue.primary_member_id);
    if (selectedIssue.duplicate_member_id != null) duplicateMembers.add(selectedIssue.duplicate_member_id);

    for (const nid of selectedIssue.node_ids || []) {
      if (!primaryNodes.has(nid) && !duplicateNodes.has(nid)) warnNodes.add(nid);
    }
    for (const mid of selectedIssue.member_ids || []) {
      if (!primaryMembers.has(mid) && !duplicateMembers.has(mid)) warnMembers.add(mid);
    }

    // Fallback parse from entity_ids (e.g. "N12", "M7")
    for (const eid of selectedIssue.entity_ids || []) {
      if (typeof eid !== "string") continue;
      if (eid.startsWith("N")) {
        const nid = parseInt(eid.slice(1), 10);
        if (Number.isFinite(nid) && !primaryNodes.has(nid) && !duplicateNodes.has(nid)) {
          warnNodes.add(nid);
        }
      } else if (eid.startsWith("M")) {
        const mid = parseInt(eid.slice(1), 10);
        if (Number.isFinite(mid) && !primaryMembers.has(mid) && !duplicateMembers.has(mid)) {
          warnMembers.add(mid);
        }
      }
    }

    return { primaryNodes, duplicateNodes, warnNodes, primaryMembers, duplicateMembers, warnMembers };
  }, [selectedIssue]);

  const stats = useMemo(() => {
    const nodes = model.nodes || [];
    const members = model.members || [];
    const panels = model.slab_panels || [];
    const issues = model.validation_issues || [];
    return {
      nodes: nodes.length,
      columns: members.filter((m) => m.member_type === "column").length,
      beams: members.filter((m) => m.member_type !== "column").length,
      panels: panels.length,
      supports: nodes.filter((n) => n.is_support && n.support_type !== "NONE").length,
      errors: issues.filter((i) => i.severity === "error").length,
      warnings: issues.filter((i) => i.severity === "warning").length,
    };
  }, [model]);

  async function applyModelUpdate(updatedModel, msg = "") {
    setFullProject((prev) => (prev ? { ...prev, structural_model: updatedModel } : prev));
    if (msg) setNotice(msg);
    if (onUpdated) onUpdated(updatedModel);
  }

  async function handleGenerate() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/generate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          snap_tolerance_m: Math.min(0.5, Math.max(0.005, parseFloat(snapTol) || 0.05)),
          max_beam_span_m: Math.min(100.0, Math.max(1.0, parseFloat(maxBeamSpan) || 20.0)),
          default_support_type: supportType,
          include_base_tie_beams: includeBaseTies,
          skip_beams_through_openings: skipOpenings,
          auto_detect_slab_panels: true,
          include_roof_slab: includeRoofSlab,
          footing_depth_m: Math.min(6.0, Math.max(0.0, parseFloat(footingDepth) || 0.0)),
          auto_detect_cantilevers: autoDetectCantilevers,
          auto_connect_edge_beams: autoConnectEdgeBeams,
          auto_insert_secondary_beams: autoInsertSecondaryBeams,
          max_slab_panel_span_m: Math.min(12.0, Math.max(1.1, parseFloat(maxSlabPanelSpan) || 4.0)),
          end_release_mode: endReleaseMode,
        }),
      });
      await applyModelUpdate(
        updated,
        `Generated 3D frame: ${updated.nodes.length} nodes, ${updated.members.length} members, ${updated.slab_panels.length} slab panel(s).`
      );
      setBeamStartNodeId(null);
      setStdPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleValidate() {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/validate`, { method: "POST" });
      setSelectedIssueIdx(null);
      await applyModelUpdate(
        updated,
        `Integrity check complete: ${updated.validation_issues.filter((i) => i.severity === "error").length} error(s), ${updated.validation_issues.filter((i) => i.severity === "warning").length} warning(s).`
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function handleSelectIssue(iss, idx) {
    if (selectedIssueIdx === idx) {
      setSelectedIssueIdx(null);
      return;
    }
    setSelectedIssueIdx(idx);
    // Auto-switch 2D Floor Framing Editor to the relevant floor level
    let targetFloor = iss.floor_level || "";
    if (!targetFloor && (iss.node_ids || []).length > 0) {
      targetFloor = nodeMap.get(iss.node_ids[0])?.floor_level || "";
    }
    if (!targetFloor && (iss.member_ids || []).length > 0) {
      targetFloor = memberMap.get(iss.member_ids[0])?.floor_level || "";
    }
    if (targetFloor && sortedLevels.some((lv) => lv.id === targetFloor)) {
      setActiveFloor(targetFloor);
    }
  }

  async function handleDeleteDuplicateMember(primaryId, duplicateId) {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/delete-duplicate-member`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          primary_member_id: primaryId || null,
          duplicate_member_id: duplicateId,
        }),
      });
      setSelectedIssueIdx(null);
      setStdPreview(null);
      await applyModelUpdate(
        updated,
        `Deleted duplicate member M${duplicateId}${primaryId ? ` (kept primary M${primaryId})` : ""}.`
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleMergeDuplicateNode(primaryId, duplicateId) {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/merge-duplicate-node`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          primary_node_id: primaryId,
          duplicate_node_id: duplicateId,
        }),
      });
      setSelectedIssueIdx(null);
      setStdPreview(null);
      await applyModelUpdate(
        updated,
        `Merged duplicate node N${duplicateId} into primary node N${primaryId} and rewired connected members.`
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteOrphanNodes() {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/delete-orphan-nodes`, {
        method: "POST",
      });
      setSelectedIssueIdx(null);
      setStdPreview(null);
      await applyModelUpdate(updated, "Removed orphan / unconnected nodes and re-validated.");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleCleanAllDuplicates() {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/clean-all-duplicates`, {
        method: "POST",
      });
      setSelectedIssueIdx(null);
      setStdPreview(null);
      await applyModelUpdate(
        updated,
        `Cleaned all duplicate nodes and members (${updated.nodes.length} nodes, ${updated.members.length} members remaining).`
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleApprove() {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/approve`, { method: "POST" });
      await applyModelUpdate(updated, "Analytical structural geometry approved by engineer.");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleStaadPreview() {
    setBusy(true);
    setError("");
    try {
      const res = await apiJson(`/api/projects/${pid}/staad-preview`, { method: "POST" });
      setStdPreview(res);
      setNotice(
        `STAAD.Pro preview written to ${res.path} (${res.nodes} nodes, ${res.members} members).`
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleAddBeam(
    startNid,
    endNid,
    endXyzM = null,
    overrideBeamType = null,
    splitEnd = null
  ) {
    setBusy(true);
    setError("");
    const prevCount = (model.members || []).length;
    const effectiveType = overrideBeamType || addBeamType;
    try {
      const payload = {
        start_node: startNid,
        member_type: effectiveType,
        floor_level: activeFloor,
        replicate_all_floors: replicateAllFloors,
      };
      if (endNid !== null && endNid !== undefined) {
        payload.end_node = endNid;
      } else if (splitEnd && splitEnd.member_id) {
        payload.split_end_member_id = splitEnd.member_id;
        payload.split_end_ratio = Number(splitEnd.ratio.toFixed(4));
      } else if (Array.isArray(endXyzM) && endXyzM.length === 3) {
        const coords = endXyzM.map((v) => Number(v));
        if (coords.some((v) => !Number.isFinite(v))) {
          throw new Error("Invalid beam target coordinates.");
        }
        payload.end_xyz_m = coords;
      }
      const updated = await apiJson(`/api/projects/${pid}/geometry/members`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const addedCount = Math.max(1, (updated.members || []).length - prevCount);
      await applyModelUpdate(
        updated,
        splitEnd
          ? `Added ${effectiveType} from N${startNid} to T-junction on M${splitEnd.member_id} (${endXyzM ? `${endXyzM[0].toFixed(2)}, ${endXyzM[2].toFixed(2)} m` : "split"}).`
          : endXyzM
          ? `Added ${effectiveType} from N${startNid} to (${endXyzM[0].toFixed(2)}, ${endXyzM[2].toFixed(2)}) m${
              replicateAllFloors && addedCount > 1 ? ` across ${addedCount} floor(s)` : ""
            }.`
          : replicateAllFloors && addedCount > 1
          ? `Added ${effectiveType} N${startNid}→N${endNid} and replicated across ${addedCount} matching floor(s).`
          : `Added ${effectiveType} from N${startNid} to N${endNid}.`
      );
      setBeamStartNodeId(null);
      setBeamSnapPreview(null);
      setStdPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteMember(memberId) {
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/members/${memberId}`, {
        method: "DELETE",
      });
      await applyModelUpdate(updated, `Deleted member M${memberId}.`);
      setSelectedEntity((prev) =>
        prev?.type === "member" && prev.data.member_id === memberId ? null : prev
      );
      setStdPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleClearInteriorRoofBeams() {
    if (!activeFloor || busy) return;
    setBusy(true);
    setError("");
    const prevBeams = floorData.beams.length;
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/geometry/clear-interior-roof-beams?floor_level=${encodeURIComponent(activeFloor)}`,
        { method: "POST" }
      );
      const afterBeams = (updated.members || []).filter(
        (m) => m.member_type !== "column" && m.floor_level === activeFloor
      ).length;
      const removed = Math.max(0, prevBeams - afterBeams);
      await applyModelUpdate(
        updated,
        removed > 0
          ? `Cleared ${removed} interior beam(s) on ${activeFloor}; kept ${afterBeams} perimeter tie-beam(s).`
          : `No interior beams to clear on ${activeFloor} (${afterBeams} perimeter beam(s) kept).`
      );
      setSelectedEntity(null);
      setStdPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleConnectChamfers() {
    if (!activeFloor || busy) return;
    setBusy(true);
    setError("");
    const prevBeams = (model.members || []).filter((m) => m.member_type !== "column").length;
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/geometry/connect-chamfers?floor_level=${encodeURIComponent(activeFloor)}`,
        { method: "POST" }
      );
      const afterBeams = (updated.members || []).filter((m) => m.member_type !== "column").length;
      const added = Math.max(0, afterBeams - prevBeams);
      await applyModelUpdate(
        updated,
        added > 0
          ? `Connected ${added} outer chamfer edge beam(s) on ${activeFloor}.`
          : `No open outer chamfer corner pairs detected on ${activeFloor}.`
      );
      setStdPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRestoreOmittedBeams() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(`/api/projects/${pid}/geometry/restore-omitted-beams`, {
        method: "POST",
      });
      await applyModelUpdate(
        updated,
        `Restored omitted beams and regenerated frame (${updated.members.length} members).`
      );
      setSelectedEntity(null);
      setStdPreview(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteMembersBatch(memberIds) {
    const ids = Array.from(new Set(memberIds || [])).filter((id) => id != null);
    if (ids.length === 0 || busy) return;
    if (ids.length === 1) {
      await handleDeleteMember(ids[0]);
      setSelectedMemberIds([]);
      return;
    }
    setBusy(true);
    setError("");
    let latest = null;
    const deleted = [];
    try {
      for (const mid of ids) {
        latest = await apiJson(`/api/projects/${pid}/geometry/members/${mid}`, {
          method: "DELETE",
        });
        deleted.push(mid);
      }
      if (latest) {
        await applyModelUpdate(
          latest,
          `Deleted ${deleted.length} member(s) (${deleted.map((m) => `M${m}`).join(", ")}).`
        );
      }
      setSelectedEntity(null);
      setSelectedMemberIds([]);
      setStdPreview(null);
    } catch (e) {
      if (latest) {
        await applyModelUpdate(latest, `Deleted ${deleted.length} member(s) before error.`);
      }
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  // Safe Delete/Backspace shortcut for any selected member/retaining wall/duplicate (never fires inside input/textarea/select/contentEditable)
  useEffect(() => {
    function onKeyDown(e) {
      const active = document.activeElement;
      const tag = active?.tagName?.toLowerCase();
      if (
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        Boolean(active?.isContentEditable)
      ) {
        return;
      }
      if (e.key === "Escape") {
        setSelectedEntity(null);
        setSelectedMemberIds([]);
        setBeamStartNodeId(null);
        setRwStartNodeId(null);
        return;
      }
      if (e.key !== "Delete" && e.key !== "Backspace") return;
      if (busy) return;
      if (selectedMemberIds.length > 0) {
        e.preventDefault();
        setDeleteConfirm({
          kind: "members_batch",
          ids: [...selectedMemberIds],
          title: "Delete Selected Members?",
          message: `Delete ${selectedMemberIds.length} selected member(s) from the structural model?`,
        });
      } else if (selectedEntity?.type === "member") {
        e.preventDefault();
        setDeleteConfirm({
          kind: "member",
          id: selectedEntity.data.member_id,
          title: `Delete Member M${selectedEntity.data.member_id}?`,
          message: `Delete member M${selectedEntity.data.member_id} from the structural model?`,
        });
      } else if (selectedEntity?.type === "retaining_wall") {
        e.preventDefault();
        setDeleteConfirm({
          kind: "retaining_wall",
          id: selectedEntity.data.wall_id,
          title: `Delete Retaining Wall ${selectedEntity.data.wall_id}?`,
          message: `Delete retaining wall ${selectedEntity.data.wall_id}?`,
        });
      } else if (selectedIssue?.duplicate_member_id != null) {
        e.preventDefault();
        handleDeleteDuplicateMember(
          selectedIssue.primary_member_id,
          selectedIssue.duplicate_member_id
        );
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy, selectedEntity, selectedMemberIds, selectedIssue, pid]);

  async function handleToggleSupport(node) {
    const nextSupport =
      node.support_type === "NONE"
        ? "FIXED"
        : node.support_type === "FIXED"
          ? "PINNED"
          : "NONE";
    setBusy(true);
    setError("");
    try {
      const updated = await apiJson(
        `/api/projects/${pid}/geometry/nodes/${node.node_id}/support`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ support_type: nextSupport }),
        }
      );
      await applyModelUpdate(updated, `Node N${node.node_id} support set to ${nextSupport}.`);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  // Draw 3D HTML5 Canvas Wireframe
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || (viewLayout !== "split" && viewLayout !== "3d")) return;

    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(rect.width, 320);
    const h = Math.max(rect.height, 320);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#070c14";
    ctx.fillRect(0, 0, w, h);

    const nodes = model.nodes || [];
    const members = model.members || [];
    const openings = fullProject?.openings || [];

    if (nodes.length === 0) {
      ctx.fillStyle = "#6e829e";
      ctx.font = "13px Inter, system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Click 'Generate 3D Frame' to build the analytical model.", w / 2, h / 2);
      return;
    }

    const xs = nodes.map((n) => n.x_m);
    const ys = nodes.map((n) => n.y_m);
    const zs = nodes.map((n) => n.z_m);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    const minZ = Math.min(...zs);
    const maxZ = Math.max(...zs);

    const center = {
      x: (minX + maxX) * 0.5,
      y: (minY + maxY) * 0.5,
      z: (minZ + maxZ) * 0.5,
    };
    const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ, 4.0);
    const baseScale = (Math.min(w, h) * 0.62) / span;
    const scale = baseScale * zoom3d;

    const elevByLevel = new Map();
    for (const lv of sortedLevels) elevByLevel.set(lv.id.toUpperCase(), lv.elevation_m);

    // Subtle ground reference grid at minY
    ctx.strokeStyle = "rgba(56, 189, 248, 0.08)";
    ctx.lineWidth = 1;
    const gx0 = Math.floor(minX) - 1;
    const gx1 = Math.ceil(maxX) + 1;
    const gz0 = Math.floor(minZ) - 1;
    const gz1 = Math.ceil(maxZ) + 1;
    for (let gx = gx0; gx <= gx1; gx += 2) {
      const p1 = project3D({ x: gx, y: minY, z: gz0 }, center, yaw, pitch, scale, w, h);
      const p2 = project3D({ x: gx, y: minY, z: gz1 }, center, yaw, pitch, scale, w, h);
      ctx.beginPath();
      ctx.moveTo(p1.sx, p1.sy);
      ctx.lineTo(p2.sx, p2.sy);
      ctx.stroke();
    }
    for (let gz = gz0; gz <= gz1; gz += 2) {
      const p1 = project3D({ x: gx0, y: minY, z: gz }, center, yaw, pitch, scale, w, h);
      const p2 = project3D({ x: gx1, y: minY, z: gz }, center, yaw, pitch, scale, w, h);
      ctx.beginPath();
      ctx.moveTo(p1.sx, p1.sy);
      ctx.lineTo(p2.sx, p2.sy);
      ctx.stroke();
    }

    // Draw translucent floor opening polygons
    for (const op of openings) {
      if (storyFilter !== "ALL" && op.floor_level && op.floor_level !== storyFilter) continue;
      const yElev = elevByLevel.get((op.floor_level || "").toUpperCase());
      if (yElev === undefined || !op.polygon_m || op.polygon_m.length < 3) continue;
      const col = OPENING_COLORS[op.category] || "#c084fc";
      const projected = op.polygon_m.map(([px, pz]) =>
        project3D({ x: px, y: yElev, z: pz }, center, yaw, pitch, scale, w, h)
      );
      ctx.beginPath();
      projected.forEach((p, idx) => (idx === 0 ? ctx.moveTo(p.sx, p.sy) : ctx.lineTo(p.sx, p.sy)));
      ctx.closePath();
      ctx.fillStyle = col + "33";
      ctx.fill();
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.4;
      ctx.stroke();
    }

    // Draw spatially placed retaining walls (exact X, Y-up, Z coordinates)
    const retainingWalls =
      fullProject?.analysis_design?.retaining_wall_designs ||
      fullProject?.analysis_design?.retaining_wall_inputs ||
      [];
    for (const rw of retainingWalls) {
      if (!Array.isArray(rw.start_xyz_m) || !Array.isArray(rw.end_xyz_m)) continue;
      if (storyFilter !== "ALL" && rw.floor_level && rw.floor_level !== storyFilter) continue;
      const [sx, sy, sz] = rw.start_xyz_m;
      const [ex, ey, ez] = rw.end_xyz_m;
      const hRw = Number(rw.retained_height_m || 2.8);
      const c1 = project3D({ x: sx, y: sy, z: sz }, center, yaw, pitch, scale, w, h);
      const c2 = project3D({ x: ex, y: ey, z: ez }, center, yaw, pitch, scale, w, h);
      const c3 = project3D({ x: ex, y: ey + hRw, z: ez }, center, yaw, pitch, scale, w, h);
      const c4 = project3D({ x: sx, y: sy + hRw, z: sz }, center, yaw, pitch, scale, w, h);
      ctx.beginPath();
      ctx.moveTo(c1.sx, c1.sy);
      ctx.lineTo(c2.sx, c2.sy);
      ctx.lineTo(c3.sx, c3.sy);
      ctx.lineTo(c4.sx, c4.sy);
      ctx.closePath();
      ctx.fillStyle = "rgba(148, 163, 184, 0.25)";
      ctx.fill();
      ctx.strokeStyle = "#cbd5e1";
      ctx.lineWidth = 1.6;
      ctx.stroke();
    }

    // Project & depth-sort members (never filter out manual/diagonal beams by member_type or story filter)
    const projectedMembers = [];
    const visibleManualNodeIds = new Set();
    for (const m of members) {
      if (storyFilter !== "ALL" && !m.manual_override && m.floor_level !== storyFilter) continue;
      const na = nodeMap.get(m.start_node);
      const nb = nodeMap.get(m.end_node);
      if (!na || !nb) continue;
      if (m.manual_override) {
        visibleManualNodeIds.add(na.node_id);
        visibleManualNodeIds.add(nb.node_id);
      }
      const pa = project3D({ x: na.x_m, y: na.y_m, z: na.z_m }, center, yaw, pitch, scale, w, h);
      const pb = project3D({ x: nb.x_m, y: nb.y_m, z: nb.z_m }, center, yaw, pitch, scale, w, h);
      projectedMembers.push({
        member: m,
        pa,
        pb,
        depth: (pa.depth + pb.depth) * 0.5,
      });
    }
    projectedMembers.sort((a, b) => a.depth - b.depth);

    for (const item of projectedMembers) {
      const { member, pa, pb } = item;
      const isDupMem = issueHighlight.duplicateMembers.has(member.member_id);
      const isPrimMem = issueHighlight.primaryMembers.has(member.member_id);
      const isWarnMem = issueHighlight.warnMembers.has(member.member_id);
      ctx.strokeStyle = isDupMem
        ? "#f43f5e"
        : isPrimMem
          ? "#10b981"
          : isWarnMem
            ? "#f59e0b"
            : member.is_pedestal
              ? "#6366f1"
              : member.member_type === "cantilever_beam"
                ? MEMBER_COLORS.cantilever_beam
                : member.member_type === "edge_beam"
                  ? MEMBER_COLORS.edge_beam
                  : member.manual_override
                    ? "#c084fc"
                    : MEMBER_COLORS[member.member_type] || "#45c9a8";
      ctx.lineWidth = isDupMem
        ? 5.0
        : isPrimMem || isWarnMem
          ? 4.4
          : member.is_pedestal
            ? 3.4
            : member.manual_override
              ? 2.9
              : member.member_type === "column"
                ? 2.8
                : 2.1;
      ctx.beginPath();
      ctx.moveTo(pa.sx, pa.sy);
      ctx.lineTo(pb.sx, pb.sy);
      ctx.stroke();
    }

    // Draw nodes & support triangles
    for (const n of nodes) {
      const matchesStory =
        storyFilter === "ALL" ||
        n.floor_level === storyFilter ||
        n.floor_level === `FTG_${storyFilter}` ||
        visibleManualNodeIds.has(n.node_id);
      if (!matchesStory) {
        continue;
      }
      const p = project3D({ x: n.x_m, y: n.y_m, z: n.z_m }, center, yaw, pitch, scale, w, h);
      if (n.is_support && n.support_type !== "NONE") {
        ctx.fillStyle = "#f87171";
        ctx.strokeStyle = "#f87171";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(p.sx, p.sy + 2);
        ctx.lineTo(p.sx - 6, p.sy + 12);
        ctx.lineTo(p.sx + 6, p.sy + 12);
        ctx.closePath();
        if (n.support_type === "FIXED") ctx.fill();
        else ctx.stroke();
      }
      const isDupNode = issueHighlight.duplicateNodes.has(n.node_id);
      const isPrimNode = issueHighlight.primaryNodes.has(n.node_id);
      const isWarnNode = issueHighlight.warnNodes.has(n.node_id);
      if (isDupNode || isPrimNode || isWarnNode) {
        const ringCol = isDupNode ? "#f43f5e" : isPrimNode ? "#10b981" : "#f59e0b";
        ctx.strokeStyle = ringCol;
        ctx.lineWidth = 2.6;
        ctx.beginPath();
        ctx.arc(p.sx, p.sy, 8.5, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = ringCol;
        ctx.font = "bold 10px Inter, system-ui, sans-serif";
        ctx.textAlign = "left";
        ctx.fillText(
          `N${n.node_id}${isDupNode ? " DUP" : isPrimNode ? " PRIM" : ""}`,
          p.sx + 10,
          p.sy - 4
        );
      }
      ctx.fillStyle = isDupNode
        ? "#f43f5e"
        : isPrimNode
          ? "#10b981"
          : isWarnNode
            ? "#f59e0b"
            : n.is_support
              ? "#fca5a5"
              : "#eaf0f6";
      ctx.beginPath();
      ctx.arc(p.sx, p.sy, isDupNode || isPrimNode || isWarnNode ? 4.8 : 3.2, 0, Math.PI * 2);
      ctx.fill();
    }

    // Bottom-left 3D Axis Triad (X, Y-up, Z)
    const tx = 44;
    const ty = h - 42;
    const axes = [
      { vec: { x: 1, y: 0, z: 0 }, label: "X", color: "#f87171" },
      { vec: { x: 0, y: 1, z: 0 }, label: "Y (Up)", color: "#45c9a8" },
      { vec: { x: 0, y: 0, z: 1 }, label: "Z", color: "#38bdf8" },
    ];
    for (const ax of axes) {
      const originP = project3D({ x: 0, y: 0, z: 0 }, { x: 0, y: 0, z: 0 }, yaw, pitch, 26, tx * 2, ty * 2);
      const endP = project3D(ax.vec, { x: 0, y: 0, z: 0 }, yaw, pitch, 26, tx * 2, ty * 2);
      const ex = tx + (endP.sx - originP.sx);
      const ey = ty + (endP.sy - originP.sy);
      ctx.strokeStyle = ax.color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(tx, ty);
      ctx.lineTo(ex, ey);
      ctx.stroke();
      ctx.fillStyle = ax.color;
      ctx.font = "bold 10px Inter, system-ui, sans-serif";
      ctx.textAlign = "left";
      ctx.fillText(ax.label, ex + 3, ey + 3);
    }
  }, [model, fullProject?.openings, fullProject?.analysis_design?.retaining_wall_designs, fullProject?.analysis_design?.retaining_wall_inputs, sortedLevels, nodeMap, yaw, pitch, zoom3d, storyFilter, viewLayout, issueHighlight]);

  // Map grade-level node_id -> buried footing support node when footing_depth_m > 0
  const pedestalSupportByGradeNodeId = useMemo(() => {
    const map = new Map();
    for (const m of model.members || []) {
      if (!m.is_pedestal) continue;
      const na = nodeMap.get(m.start_node);
      const nb = nodeMap.get(m.end_node);
      if (!na || !nb) continue;
      const ftgNode = na.y_m <= nb.y_m ? na : nb;
      const gradeNode = na.y_m <= nb.y_m ? nb : na;
      map.set(gradeNode.node_id, ftgNode);
    }
    return map;
  }, [model.members, nodeMap]);

  // 2D Floor Framing data for activeFloor (matches both story tag and exact story elevation)
  const floorData = useMemo(() => {
    const activeLevel = sortedLevels.find((lv) => lv.id === activeFloor) || null;
    const activeUpper = (activeFloor || "").trim().toUpperCase();
    const isBuriedFtg = (lvl) => (lvl || "").trim().toUpperCase().startsWith("FTG_");

    const nodes = (model.nodes || []).filter((n) => {
      if (isBuriedFtg(n.floor_level)) return false;
      const nUpper = (n.floor_level || "").trim().toUpperCase();
      if (nUpper === activeUpper) return true;
      if (activeLevel && Math.abs(Number(n.y_m) - Number(activeLevel.elevation_m)) <= 0.05) {
        return true;
      }
      return false;
    });
    const floorNodeIds = new Set(nodes.map((n) => n.node_id));
    const beams = (model.members || []).filter((m) => {
      if (m.member_type === "column") return false;
      if (floorNodeIds.has(m.start_node) && floorNodeIds.has(m.end_node)) return true;
      const na = nodeMap.get(m.start_node);
      const nb = nodeMap.get(m.end_node);
      if (na && nb && (isBuriedFtg(na.floor_level) || isBuriedFtg(nb.floor_level))) {
        return false;
      }
      const mUpper = (m.floor_level || "").trim().toUpperCase();
      if (mUpper === activeUpper) return true;
      if (
        activeLevel &&
        na &&
        nb &&
        Math.abs(Number(na.y_m) - Number(activeLevel.elevation_m)) <= 0.05 &&
        Math.abs(Number(nb.y_m) - Number(activeLevel.elevation_m)) <= 0.05
      ) {
        return true;
      }
      return false;
    });
    const panels = (model.slab_panels || []).filter(
      (p) => (p.floor_level || "").trim().toUpperCase() === activeUpper
    );
    const openings = (fullProject?.openings || []).filter(
      (o) => !o.floor_level || o.floor_level.trim().toUpperCase() === activeUpper
    );
    const allNodes = model.nodes || [];
    const xs = [...allNodes.map((n) => n.x_m), ...(fullProject?.grids?.x_grids || []).map((g) => g.coord_m)];
    const zs = [...allNodes.map((n) => n.z_m), ...(fullProject?.grids?.y_grids || []).map((g) => g.coord_m)];
    const minX = xs.length ? Math.min(...xs) : 0;
    const maxX = xs.length ? Math.max(...xs) : 10;
    const minZ = zs.length ? Math.min(...zs) : 0;
    const maxZ = zs.length ? Math.max(...zs) : 10;
    const pad = Math.max((maxX - minX) * 0.18, (maxZ - minZ) * 0.18, 1.5);
    return {
      nodes,
      beams,
      panels,
      openings,
      bounds: {
        minX: minX - pad,
        maxX: maxX + pad,
        minZ: minZ - pad,
        maxZ: maxZ + pad,
      },
    };
  }, [model, fullProject, activeFloor, sortedLevels, nodeMap]);

  function toSvg2D(x_m, z_m) {
    const { minX, maxX, minZ, maxZ } = floorData.bounds;
    const W = 640;
    const H = 440;
    const spanX = Math.max(maxX - minX, 1);
    const spanZ = Math.max(maxZ - minZ, 1);
    const scale = Math.min((W - 60) / spanX, (H - 60) / spanZ);
    const ox = (W - spanX * scale) * 0.5;
    const oy = (H - spanZ * scale) * 0.5;
    return {
      x: ox + (x_m - minX) * scale,
      y: H - (oy + (z_m - minZ) * scale),
    };
  }

  function fromSvg2D(e) {
    const svg = svg2dRef.current;
    if (!svg) return null;
    const W = 640;
    const H = 440;
    let sx;
    let sy;
    const ctm = typeof svg.getScreenCTM === "function" ? svg.getScreenCTM() : null;
    if (ctm && typeof svg.createSVGPoint === "function") {
      const pt = svg.createSVGPoint();
      pt.x = e.clientX;
      pt.y = e.clientY;
      const svgPt = pt.matrixTransform(ctm.inverse());
      sx = svgPt.x;
      sy = svgPt.y;
    } else {
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      sx = ((e.clientX - rect.left) / rect.width) * W;
      sy = ((e.clientY - rect.top) / rect.height) * H;
    }
    const { minX, maxX, minZ, maxZ } = floorData.bounds;
    const spanX = Math.max(maxX - minX, 1);
    const spanZ = Math.max(maxZ - minZ, 1);
    const scale = Math.min((W - 60) / spanX, (H - 60) / spanZ);
    const ox = (W - spanX * scale) * 0.5;
    const oy = (H - spanZ * scale) * 0.5;
    return {
      x_m: Number((minX + (sx - ox) / scale).toFixed(3)),
      z_m: Number((minZ + (H - sy - oy) / scale).toFixed(3)),
    };
  }

  function findBeamSnapTarget(e, restrictedMember = null) {
    if (editorMode !== "add_beam" || beamStartNodeId === null || addBeamType === "cantilever_beam") {
      return null;
    }
    const startNode = nodeMap.get(beamStartNodeId);
    if (!startNode) return null;
    const pt = fromSvg2D(e);
    if (!pt) return null;
    const clickSvg = toSvg2D(pt.x_m, pt.z_m);
    const candidates = restrictedMember ? [restrictedMember] : floorData.beams || [];
    let best = null;
    let bestPx = restrictedMember ? 48 : 18;
    for (const m of candidates) {
      if (m.start_node === beamStartNodeId || m.end_node === beamStartNodeId) continue;
      const na = nodeMap.get(m.start_node);
      const nb = nodeMap.get(m.end_node);
      if (!na || !nb) continue;
      const dx = nb.x_m - na.x_m;
      const dz = nb.z_m - na.z_m;
      const lenSq = dx * dx + dz * dz;
      if (lenSq < 1e-6) continue;
      const t = ((pt.x_m - na.x_m) * dx + (pt.z_m - na.z_m) * dz) / lenSq;
      if (t <= 0.03 || t >= 0.97) continue;
      const projX = na.x_m + t * dx;
      const projZ = na.z_m + t * dz;
      const projSvg = toSvg2D(projX, projZ);
      const distPx = Math.hypot(clickSvg.x - projSvg.x, clickSvg.y - projSvg.y);
      if (distPx <= bestPx) {
        bestPx = distPx;
        const pa = toSvg2D(na.x_m, na.z_m);
        const pb = toSvg2D(nb.x_m, nb.z_m);
        best = {
          member_id: m.member_id,
          ratio: t,
          x_m: Number(projX.toFixed(4)),
          y_m: startNode.y_m,
          z_m: Number(projZ.toFixed(4)),
          sx: projSvg.x,
          sy: projSvg.y,
          pa,
          pb,
        };
      }
    }
    return best;
  }

  function handleSvg2DMouseMove(e) {
    if (busy || editorMode !== "add_beam" || beamStartNodeId === null || addBeamType === "cantilever_beam") {
      if (beamSnapPreview) setBeamSnapPreview(null);
      return;
    }
    const snap = findBeamSnapTarget(e);
    setBeamSnapPreview(snap);
  }

  function handleSvg2DClick(e) {
    if (busy) return;
    if (editorMode !== "add_beam" || beamStartNodeId === null) {
      return;
    }
    const startNode = nodeMap.get(beamStartNodeId);
    if (!startNode) return;
    if (addBeamType === "cantilever_beam") {
      const pt = fromSvg2D(e);
      if (!pt) return;
      handleAddBeam(beamStartNodeId, null, [pt.x_m, startNode.y_m, pt.z_m]);
      return;
    }
    const snap = findBeamSnapTarget(e);
    if (snap) {
      const effectiveType =
        !addBeamType || addBeamType === "primary_beam" ? "secondary_beam" : addBeamType;
      handleAddBeam(
        beamStartNodeId,
        null,
        [snap.x_m, snap.y_m, snap.z_m],
        effectiveType,
        { member_id: snap.member_id, ratio: snap.ratio }
      );
    }
  }

  function handlePlaceDirectionalCantilever() {
    if (busy || beamStartNodeId === null) return;
    const startNode = nodeMap.get(beamStartNodeId);
    if (!startNode) return;
    const len = parseFloat(cantileverLenM);
    if (!Number.isFinite(len) || len < 0.05 || len > 6.0) {
      setError("Enter a cantilever overhang length between 0.05 m and 6.0 m.");
      return;
    }
    let tx = startNode.x_m;
    let tz = startNode.z_m;
    if (cantileverDir === "+X") tx += len;
    else if (cantileverDir === "-X") tx -= len;
    else if (cantileverDir === "+Z") tz += len;
    else if (cantileverDir === "-Z") tz -= len;
    handleAddBeam(beamStartNodeId, null, [Number(tx.toFixed(4)), startNode.y_m, Number(tz.toFixed(4))]);
  }

  async function handlePlaceRetainingWall(startNid, endNid) {
    const na = nodeMap.get(startNid);
    const nb = nodeMap.get(endNid);
    if (!na || !nb) return;
    const hVal = Math.min(12.0, Math.max(0.5, parseFloat(rwHeightM) || 2.8));
    const lenM = Math.hypot(nb.x_m - na.x_m, nb.z_m - na.z_m);
    if (lenM < 0.5) {
      setError("Retaining wall length must be at least 0.50 m.");
      return;
    }
    const existing = fullProject?.analysis_design?.retaining_wall_inputs || [];
    let idx = existing.length + 1;
    const usedIds = new Set(existing.map((x) => x.wall_id));
    while (usedIds.has(`RW-${idx}`)) idx += 1;
    const wallId = `RW-${idx}`;

    setBusy(true);
    setError("");
    try {
      const updatedAd = await apiJson(`/api/projects/${pid}/design/retaining-walls`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          wall_id: wallId,
          label: `Retaining Wall ${wallId} (${activeFloor || na.floor_level})`,
          retained_height_m: hVal,
          total_length_m: Number(lenM.toFixed(2)),
          floor_level: activeFloor || na.floor_level,
          start_xyz_m: [na.x_m, na.y_m, na.z_m],
          end_xyz_m: [nb.x_m, nb.y_m, nb.z_m],
          backfill_side: rwBackfillSide,
        }),
      });
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updatedAd } : prev));
      setRwStartNodeId(rwChainMode ? endNid : null);
      setNotice(
        rwChainMode
          ? `Placed ${wallId} (L=${lenM.toFixed(2)}m, H=${hVal.toFixed(2)}m). Chain active from N${endNid} — click next node or Finish Chain.`
          : `Placed retaining wall ${wallId} on ${activeFloor || na.floor_level} (L=${lenM.toFixed(2)} m, H=${hVal.toFixed(2)} m) — synced with Tab 8 & 3D view.`
      );
      if (onUpdated) await onUpdated();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteRetainingWall(wallId) {
    if (!wallId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updatedAd = await apiJson(
        `/api/projects/${pid}/design/retaining-walls/${encodeURIComponent(wallId)}`,
        { method: "DELETE" }
      );
      setFullProject((prev) => (prev ? { ...prev, analysis_design: updatedAd } : prev));
      setNotice(`Deleted retaining wall ${wallId} from 2D plan, 3D view, and Module 06.`);
      if (onUpdated) await onUpdated();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function handleNode2DClick(node, e) {
    if (e) e.stopPropagation();
    if (busy) return;
    if (editorMode === "toggle_support") {
      // When footing pedestals exist below grade, toggle support on the underlying footing node
      const supportTarget = pedestalSupportByGradeNodeId.get(node.node_id) || node;
      handleToggleSupport(supportTarget);
      return;
    }
    if (editorMode === "add_retwall") {
      if (rwStartNodeId === null) {
        setRwStartNodeId(node.node_id);
        setNotice(`Retaining wall start: N${node.node_id}. Click end node on ${activeFloor}.`);
      } else if (rwStartNodeId === node.node_id) {
        setRwStartNodeId(null);
      } else {
        handlePlaceRetainingWall(rwStartNodeId, node.node_id);
      }
      return;
    }
    if (editorMode === "add_beam") {
      if (beamStartNodeId === null) {
        setBeamStartNodeId(node.node_id);
        setNotice(
          addBeamType === "cantilever_beam"
            ? `Support node N${node.node_id} selected — click overhang tip on ${activeFloor} 2D plan (or use Place Cantilever).`
            : `Beam start: N${node.node_id}. Click destination node on ${activeFloor}.`
        );
      } else if (beamStartNodeId === node.node_id) {
        setBeamStartNodeId(null);
      } else {
        handleAddBeam(beamStartNodeId, node.node_id);
      }
      return;
    }
    setSelectedMemberIds([]);
    setSelectedEntity({ type: "node", data: node });
  }

  function handleBeam2DClick(member, e) {
    if (busy) return;
    if (editorMode === "add_beam" && beamStartNodeId !== null) {
      if (addBeamType === "cantilever_beam") return;
      const snap = findBeamSnapTarget(e, member);
      if (snap) {
        if (e) e.stopPropagation();
        const effectiveType =
          !addBeamType || addBeamType === "primary_beam" ? "secondary_beam" : addBeamType;
        handleAddBeam(
          beamStartNodeId,
          null,
          [snap.x_m, snap.y_m, snap.z_m],
          effectiveType,
          { member_id: snap.member_id, ratio: snap.ratio }
        );
        return;
      }
    }
    if (editorMode === "delete_member") {
      handleDeleteMember(member.member_id);
      return;
    }
    const isMulti = Boolean(e && (e.ctrlKey || e.metaKey || e.shiftKey));
    if (isMulti) {
      setSelectedMemberIds((prev) => {
        const base =
          prev.length > 0
            ? prev
            : selectedEntity?.type === "member"
              ? [selectedEntity.data.member_id]
              : [];
        const exists = base.includes(member.member_id);
        return exists
          ? base.filter((id) => id !== member.member_id)
          : [...base, member.member_id];
      });
    } else {
      setSelectedMemberIds([member.member_id]);
    }
    setSelectedEntity({ type: "member", data: member });
  }

  return (
    <section className="geom-builder">
      <div className="pdf-topbar">
        <div>
          <label>MODULE 03 · STRUCTURAL GEOMETRY GENERATION</label>
          <h2>
            {project.project_name} <small>({project.project_id})</small>
          </h2>
        </div>
        <div className="pdf-topbar-actions">
          <button className="primary" disabled={busy} onClick={handleGenerate}>
            Generate 3D Frame
          </button>
          <button
            className="secondary pdf-launch-btn"
            disabled={busy || stats.nodes === 0 || stats.errors > 0 || model.engineer_approved}
            onClick={handleApprove}
            title={
              stats.errors > 0
                ? "Resolve all error-level integrity checks before approving"
                : "Mark analytical geometry as engineer-approved"
            }
          >
            {model.engineer_approved ? "Geometry Approved ✓" : "Approve Geometry"}
          </button>
          <button className="secondary" disabled={busy} onClick={handleStaadPreview}>
            Preview STAAD.Pro (.std)
          </button>
          <button className="secondary" onClick={onClose}>
            Back to Dashboard
          </button>
        </div>
      </div>

      {error && <div className="pdf-alert error">{error}</div>}
      {notice && <div className="notice">{notice}</div>}

      {/* Top Generation Options & Layout Switcher */}
      <div className="geom-options-bar">
        <div className="pdf-inline-form">
          <label className="pdf-field-chip">
            <span>Support Type</span>
            <select
              className="pdf-select"
              value={supportType}
              onChange={(e) => setSupportType(e.target.value)}
            >
              <option value="FIXED">FIXED</option>
              <option value="PINNED">PINNED</option>
            </select>
          </label>
          <label className="pdf-check-chip">
            <input
              type="checkbox"
              checked={skipOpenings}
              onChange={(e) => setSkipOpenings(e.target.checked)}
            />
            <span>Skip Beams Through Openings</span>
          </label>
          <label
            className="pdf-check-chip"
            title="Schedule roof framing bays (ROOF / ROOF_LEVEL) as RC slab panels; leave unchecked for non-slab roof framing"
          >
            <input
              type="checkbox"
              checked={includeRoofSlab}
              onChange={(e) => setIncludeRoofSlab(e.target.checked)}
            />
            <span>Include Roof RC Slab</span>
          </label>
          <label className="pdf-field-chip">
            <span>Snap Tol (m)</span>
            <input
              type="number"
              step="0.01"
              min="0.01"
              max="0.5"
              value={snapTol}
              onChange={(e) => setSnapTol(e.target.value)}
            />
          </label>
          <label
            className="pdf-field-chip"
            title="Maximum column-to-column span (m) auto-connected with primary beams on each grid line"
          >
            <span>Max Span (m)</span>
            <input
              type="number"
              step="1"
              min="2"
              max="100"
              value={maxBeamSpan}
              onChange={(e) => setMaxBeamSpan(e.target.value)}
            />
          </label>
          <label
            className="pdf-field-chip"
            title="Extends base columns downward to Top of Footing (e.g., 1.50 m) while keeping tie beams at grade"
          >
            <span>Footing Depth (m)</span>
            <input
              type="number"
              step="0.1"
              min="0"
              max="6"
              value={footingDepth}
              onChange={(e) => setFootingDepth(e.target.value)}
            />
          </label>
        </div>

        <div className="pdf-modes">
          <button
            className={`secondary ${viewLayout === "split" ? "active" : ""}`}
            onClick={() => setViewLayout("split")}
          >
            Split View
          </button>
          <button
            className={`secondary ${viewLayout === "3d" ? "active" : ""}`}
            onClick={() => setViewLayout("3d")}
          >
            3D Wireframe
          </button>
          <button
            className={`secondary ${viewLayout === "2d" ? "active" : ""}`}
            onClick={() => setViewLayout("2d")}
          >
            2D Floor Framing
          </button>
        </div>

        <div className="pdf-settings-divider" />
        <div className="pdf-inline-form" style={{ width: "100%" }}>
          <small className="pdf-hint" style={{ fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.4px" }}>
            Geometry Rules:
          </small>
          <label
            className="pdf-check-chip"
            title="Generate foundation/support-level tie or strap beams connecting base column supports (leave unchecked unless required; explicit strap footings remain connected)"
          >
            <input
              type="checkbox"
              checked={includeBaseTies}
              onChange={(e) => setIncludeBaseTies(e.target.checked)}
            />
            <span>Support-level tie/strap beams</span>
          </label>
          <label className="pdf-check-chip" title="Detect and classify upper-floor overhanging cantilever beams">
            <input
              type="checkbox"
              checked={autoDetectCantilevers}
              onChange={(e) => setAutoDetectCantilevers(e.target.checked)}
            />
            <span>Auto-detect cantilevers</span>
          </label>
          <label className="pdf-check-chip" title="Connect floating perimeter/cantilever tips with continuous edge beams">
            <input
              type="checkbox"
              checked={autoConnectEdgeBeams}
              onChange={(e) => setAutoConnectEdgeBeams(e.target.checked)}
            />
            <span>Auto-connect edge beams</span>
          </label>
          <label className="pdf-check-chip" title="Split oversized slab bays with intermediate secondary beams">
            <input
              type="checkbox"
              checked={autoInsertSecondaryBeams}
              onChange={(e) => setAutoInsertSecondaryBeams(e.target.checked)}
            />
            <span>Auto-insert secondary beams</span>
          </label>
          <label
            className="pdf-field-chip"
            style={{ opacity: autoInsertSecondaryBeams ? 1 : 0.5 }}
            title="Maximum slab panel span before auto-inserting intermediate secondary beams"
          >
            <span>Max slab panel span (m)</span>
            <input
              type="number"
              step="0.5"
              min="1.1"
              max="12"
              disabled={!autoInsertSecondaryBeams}
              value={maxSlabPanelSpan}
              onChange={(e) => setMaxSlabPanelSpan(e.target.value)}
            />
          </label>
          <label className="pdf-field-chip" title="Pin both ends of secondary beams (My/Mz) or keep all joints rigid">
            <span>End-Release Mode</span>
            <select
              className="pdf-select"
              value={endReleaseMode}
              onChange={(e) => setEndReleaseMode(e.target.value)}
            >
              <option value="hybrid">Hybrid (Pin Secondary)</option>
              <option value="all_rigid">All Rigid</option>
            </select>
          </label>
        </div>
      </div>

      {/* Main Split Workspace + Right Integrity Sidebar */}
      <div className="geom-workspace">
        <div className={`geom-viewports layout-${viewLayout}`}>
          {/* 3D Analytical Wireframe Viewport */}
          {(viewLayout === "split" || viewLayout === "3d") && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div>
                  <strong>3D Wireframe (STAAD Y-Up)</strong>
                  <small>Drag to orbit · Pinch or scroll to zoom</small>
                </div>
                <div className="pdf-inline-form">
                  <select
                    className="pdf-select"
                    value={storyFilter}
                    onChange={(e) => setStoryFilter(e.target.value)}
                    aria-label="Filter 3D story"
                  >
                    <option value="ALL">All Stories</option>
                    {sortedLevels.map((lv) => (
                      <option key={lv.id} value={lv.id}>
                        {lv.id} ({lv.elevation_m.toFixed(2)} m)
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="mini-btn"
                    data-testid="geom-3d-zoom-out"
                    aria-label="Zoom out 3D"
                    onClick={() =>
                      setZoom3d((z) => Math.max(0.4, Number((z / 1.2).toFixed(3))))
                    }
                  >
                    −
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    data-testid="geom-3d-zoom-in"
                    aria-label="Zoom in 3D"
                    onClick={() =>
                      setZoom3d((z) => Math.min(4.0, Number((z * 1.2).toFixed(3))))
                    }
                  >
                    +
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    onClick={() => {
                      setYaw(-0.68);
                      setPitch(0.46);
                      setZoom3d(1.0);
                    }}
                  >
                    Reset
                  </button>
                </div>
              </div>
              <canvas
                ref={canvasRef}
                className="geom-canvas-3d"
                role="img"
                aria-label="3D structural frame wireframe viewer"
                tabIndex={0}
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture?.(e.pointerId);
                  const res = pinch3dRef.current.onDown(e);
                  if (res.startedPinch) {
                    orbitRef.current.dragging = false;
                  } else if (res.count === 1) {
                    orbitRef.current = { dragging: true, lastX: e.clientX, lastY: e.clientY };
                  }
                }}
                onPointerMove={(e) => {
                  const res = pinch3dRef.current.onMove(e);
                  if (res.pinching) {
                    setZoom3d((z) =>
                      Math.max(0.4, Math.min(4.0, Number((z * res.scaleDelta).toFixed(3))))
                    );
                    return;
                  }
                  if (!orbitRef.current.dragging) return;
                  const dx = e.clientX - orbitRef.current.lastX;
                  const dy = e.clientY - orbitRef.current.lastY;
                  orbitRef.current.lastX = e.clientX;
                  orbitRef.current.lastY = e.clientY;
                  setYaw((y) => y + dx * 0.01);
                  setPitch((p) => Math.max(-1.45, Math.min(1.45, p + dy * 0.01)));
                }}
                onPointerUp={(e) => {
                  const res = pinch3dRef.current.onUp(e);
                  if (res.count === 0) {
                    orbitRef.current.dragging = false;
                  } else if (res.remaining) {
                    orbitRef.current = {
                      dragging: true,
                      lastX: res.remaining.x,
                      lastY: res.remaining.y,
                    };
                  }
                }}
                onPointerCancel={(e) => {
                  const res = pinch3dRef.current.onUp(e);
                  if (res.count === 0) {
                    orbitRef.current.dragging = false;
                  } else if (res.remaining) {
                    orbitRef.current = {
                      dragging: true,
                      lastX: res.remaining.x,
                      lastY: res.remaining.y,
                    };
                  }
                }}
              />
              <div className="geom-legend">
                <span>
                  <i style={{ background: "#38bdf8" }} /> Columns
                </span>
                <span>
                  <i style={{ background: "#45c9a8" }} /> Primary Beams
                </span>
                <span>
                  <i style={{ background: "#f59e0b" }} /> Tie / Secondary Beams
                </span>
                <span>
                  <i style={{ background: "#ec4899" }} /> Cantilever Beams
                </span>
                <span>
                  <i style={{ background: "#2dd4bf" }} /> Edge Beams
                </span>
                <span>
                  <i style={{ background: "#c084fc" }} /> Manual / Diagonal Beams
                </span>
                {((parseFloat(footingDepth) || 0) > 0 ||
                  (model.members || []).some((m) => m.is_pedestal)) && (
                  <span>
                    <i style={{ background: "#6366f1" }} /> Pedestals / Footing Drop
                  </span>
                )}
                <span>
                  <i style={{ background: "#f87171" }} /> Supports
                </span>
              </div>
            </div>
          )}

          {/* 2D Floor Framing Editor */}
          {(viewLayout === "split" || viewLayout === "2d") && (
            <div className="geom-panel">
              <div className="geom-panel-head">
                <div className="geom-floor-tabs">
                  {sortedLevels.map((lv) => (
                    <button
                      key={lv.id}
                      type="button"
                      className={`mini-btn ${activeFloor === lv.id ? "on-approve" : ""}`}
                      onClick={() => {
                        setActiveFloor(lv.id);
                        setBeamStartNodeId(null);
                      }}
                    >
                      {lv.id} ({lv.elevation_m}m)
                    </button>
                  ))}
                </div>
                <div className="pdf-modes">
                  <button
                    className={`mini-btn ${editorMode === "inspect" ? "on-approve" : ""}`}
                    onClick={() => {
                      setEditorMode("inspect");
                      setBeamStartNodeId(null);
                    }}
                  >
                    Inspect
                  </button>
                  <button
                    className={`mini-btn ${editorMode === "add_beam" ? "on-approve" : ""}`}
                    onClick={() => {
                      setEditorMode("add_beam");
                      setBeamStartNodeId(null);
                    }}
                  >
                    Add Beam
                  </button>
                  <button
                    className={`mini-btn ${editorMode === "delete_member" ? "on-reject" : ""}`}
                    onClick={() => {
                      setEditorMode("delete_member");
                      setBeamStartNodeId(null);
                    }}
                  >
                    Delete Member
                  </button>
                  <button
                    className={`mini-btn ${editorMode === "toggle_support" ? "on-approve" : ""}`}
                    onClick={() => {
                      setEditorMode("toggle_support");
                      setBeamStartNodeId(null);
                      setRwStartNodeId(null);
                    }}
                  >
                    Toggle Support
                  </button>
                  <button
                    className={`mini-btn ${editorMode === "add_retwall" ? "on-approve" : ""}`}
                    onClick={() => {
                      setEditorMode("add_retwall");
                      setBeamStartNodeId(null);
                      setRwStartNodeId(null);
                    }}
                    title="Place a spatial retaining wall along two nodes on this floor (syncs with Tab 8 & 3D view)"
                  >
                    Add Retaining Wall
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    disabled={busy || !activeFloor || (model.nodes || []).length === 0}
                    onClick={handleConnectChamfers}
                    title="Auto-connect outer stepped/chamfered corner pairs (e.g. E-2 to F-1) with persistent edge beams"
                  >
                    Connect Chamfers
                  </button>
                  {(model.omitted_beams?.length || 0) > 0 && (
                    <button
                      type="button"
                      className="mini-btn"
                      disabled={busy}
                      onClick={handleRestoreOmittedBeams}
                      title="Clear deleted-beam omissions and restore full auto-generated frame"
                    >
                      Restore Omitted ({model.omitted_beams.length})
                    </button>
                  )}
                  {sortedLevels.length > 0 &&
                    (/ROOF|^RB$|^RD$|^RF$/i.test(activeFloor || "") ||
                      activeFloor === sortedLevels[sortedLevels.length - 1]?.id) && (
                      <button
                        type="button"
                        className="mini-btn on-reject"
                        disabled={busy || floorData.beams.length === 0}
                        onClick={handleClearInteriorRoofBeams}
                        title="Remove interior roof beams while keeping outer perimeter tie-beams"
                      >
                        Clear Interior Roof Beams
                      </button>
                    )}
                </div>
              </div>

              {editorMode === "add_beam" && (
                <div className="geom-subbar">
                  <label className="pdf-field-chip">
                    <span>Beam Type</span>
                    <select
                      className="pdf-select"
                      value={addBeamType}
                      onChange={(e) => setAddBeamType(e.target.value)}
                    >
                      <option value="primary_beam">Primary Beam</option>
                      <option value="secondary_beam">Secondary Beam</option>
                      <option value="trimmer_beam">Trimmer Beam</option>
                      <option value="tie_beam">Tie Beam</option>
                      <option value="cantilever_beam">Cantilever Beam</option>
                      <option value="edge_beam">Edge Beam</option>
                    </select>
                  </label>
                  <label className="pdf-check-chip">
                    <input
                      type="checkbox"
                      checked={replicateAllFloors}
                      onChange={(e) => setReplicateAllFloors(e.target.checked)}
                    />
                    <span>Replicate to matching floors</span>
                  </label>
                  {addBeamType === "cantilever_beam" && beamStartNodeId !== null && (
                    <>
                      <label className="pdf-field-chip">
                        <span>Dir</span>
                        <select
                          className="pdf-select"
                          aria-label="Cantilever direction"
                          value={cantileverDir}
                          onChange={(e) => setCantileverDir(e.target.value)}
                        >
                          <option value="+X">+X</option>
                          <option value="-X">-X</option>
                          <option value="+Z">+Z</option>
                          <option value="-Z">-Z</option>
                        </select>
                      </label>
                      <label className="pdf-field-chip">
                        <span>Overhang (m)</span>
                        <input
                          type="number"
                          step="0.1"
                          min="0.1"
                          max="6.0"
                          aria-label="Cantilever overhang length"
                          value={cantileverLenM}
                          onChange={(e) => setCantileverLenM(e.target.value)}
                          style={{ width: 64 }}
                        />
                      </label>
                      <button
                        type="button"
                        className="mini-btn on-approve"
                        disabled={busy}
                        onClick={handlePlaceDirectionalCantilever}
                      >
                        Place Cantilever
                      </button>
                    </>
                  )}
                  <small className="pdf-hint">
                    {beamStartNodeId
                      ? addBeamType === "cantilever_beam"
                        ? `Support N${beamStartNodeId} selected — click overhang tip on 2D plan or use Place Cantilever.`
                        : `Selected start N${beamStartNodeId} — click target node or snap onto an existing beam (T-junction).`
                      : addBeamType === "cantilever_beam"
                        ? "Click support node, then click overhang tip on 2D plan (or enter length)."
                        : "Click start node, then click target node or existing beam (T-junction)."}
                  </small>
                </div>
              )}

              {editorMode === "add_retwall" && (
                <div className="geom-subbar">
                  <label className="pdf-field-chip">
                    <span>Height H (m)</span>
                    <input
                      type="number"
                      step="0.1"
                      min="0.5"
                      max="12.0"
                      value={rwHeightM}
                      onChange={(e) => setRwHeightM(e.target.value)}
                      style={{ width: 64 }}
                    />
                  </label>
                  <label className="pdf-field-chip">
                    <span>Backfill Side</span>
                    <select
                      className="pdf-select"
                      value={rwBackfillSide}
                      onChange={(e) => setRwBackfillSide(e.target.value)}
                    >
                      <option value="exterior">Exterior</option>
                      <option value="left">Left</option>
                      <option value="right">Right</option>
                    </select>
                  </label>
                  <label className="pdf-check-chip" title="Keep chaining from the previous end node to trace a perimeter continuously">
                    <input
                      type="checkbox"
                      checked={rwChainMode}
                      onChange={(e) => setRwChainMode(e.target.checked)}
                    />
                    <span>Chain Mode</span>
                  </label>
                  {rwStartNodeId !== null && (
                    <button
                      type="button"
                      className="mini-btn on-reject"
                      onClick={() => setRwStartNodeId(null)}
                    >
                      Finish Chain
                    </button>
                  )}
                  <small className="pdf-hint">
                    {rwStartNodeId
                      ? `Start N${rwStartNodeId} selected — click next node on ${activeFloor} to place wall.`
                      : "Click start node, then end node on 2D plan to place a retaining wall."}
                  </small>
                </div>
              )}

              {((fullProject?.analysis_design?.retaining_wall_inputs || []).length > 0 ||
                (fullProject?.analysis_design?.retaining_wall_designs || []).length > 0) && (
                <div className="geom-subbar" style={{ flexWrap: "wrap", gap: 6 }}>
                  <small className="pdf-hint" style={{ fontWeight: 600 }}>
                    Retaining Walls:
                  </small>
                  {(
                    fullProject?.analysis_design?.retaining_wall_inputs?.length
                      ? fullProject.analysis_design.retaining_wall_inputs
                      : fullProject?.analysis_design?.retaining_wall_designs || []
                  ).map((rw) => (
                    <span
                      key={`rw-chip-${rw.wall_id}`}
                      className="pdf-field-chip"
                      style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "4px 8px" }}
                    >
                      <span>
                        <strong>{rw.wall_id}</strong>
                        {rw.floor_level ? ` (${rw.floor_level})` : ""} · H={Number(rw.retained_height_m || 0).toFixed(1)}m
                      </span>
                      <button
                        type="button"
                        className="mini-btn on-reject"
                        disabled={busy}
                        title={`Delete retaining wall ${rw.wall_id}`}
                        aria-label={`Delete retaining wall ${rw.wall_id}`}
                        onClick={() => handleDeleteRetainingWall(rw.wall_id)}
                      >
                        &times;
                      </button>
                    </span>
                  ))}
                </div>
              )}

              {/* 2D Plan Zoom / Pan / Label Controls */}
              <div
                className="geom-subbar"
                style={{ justifyContent: "space-between", alignItems: "center", gap: 6, flexWrap: "wrap" }}
              >
                <div style={{ display: "inline-flex", alignItems: "center", gap: 5, flexWrap: "wrap" }}>
                  <small className="pdf-hint" style={{ fontWeight: 600 }}>
                    2D Zoom:
                  </small>
                  <button
                    type="button"
                    className="mini-btn"
                    aria-label="Zoom out 2D floor plan"
                    title="Zoom Out 2D Plan"
                    onClick={() => handleZoom2dStep(1 / 1.3)}
                    disabled={zoom2d <= 1.01}
                  >
                    −
                  </button>
                  <span style={{ fontSize: 11, fontWeight: 700, minWidth: 42, textAlign: "center", color: "#cbd5e1" }}>
                    {Math.round(zoom2d * 100)}%
                  </span>
                  <button
                    type="button"
                    className="mini-btn"
                    aria-label="Zoom in 2D floor plan"
                    title="Zoom In 2D Plan"
                    onClick={() => handleZoom2dStep(1.3)}
                    disabled={zoom2d >= 7.99}
                  >
                    +
                  </button>
                  <button
                    type="button"
                    className="mini-btn"
                    title="Reset 2D Zoom & Pan"
                    onClick={handleReset2dView}
                    disabled={zoom2d <= 1.01 && pan2d.x === 0 && pan2d.y === 0}
                  >
                    Reset
                  </button>
                  <small className="pdf-hint" style={{ marginLeft: 4 }}>
                    Scroll to zoom · Drag to pan
                  </small>
                </div>
                <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <button
                    type="button"
                    aria-pressed={show2dLabels}
                    className={`mini-btn ${show2dLabels ? "on-approve" : ""}`}
                    title="Toggle node & member text labels for clearer view on dense plans"
                    onClick={() => setShow2dLabels((v) => !v)}
                  >
                    {show2dLabels ? "Labels: ON" : "Labels: OFF"}
                  </button>
                  <button
                    type="button"
                    aria-expanded={viewLayout === "2d"}
                    className={`mini-btn ${viewLayout === "2d" ? "on-approve" : ""}`}
                    title="Expand 2D plan to full width for easier node selection"
                    onClick={() => setViewLayout((v) => (v === "2d" ? "split" : "2d"))}
                  >
                    {viewLayout === "2d" ? "Split 3D+2D" : "⤢ Expand 2D"}
                  </button>
                </div>
              </div>

              <svg
                ref={svg2dRef}
                className="geom-svg-2d"
                role="application"
                aria-label="2D floor framing plan editor"
                tabIndex={0}
                viewBox={`${vbX2d} ${vbY2d} ${vbW2d} ${vbH2d}`}
                style={{
                  cursor: pan2dRef.current.dragging ? "grabbing" : zoom2d > 1.01 ? "grab" : "default",
                  height: viewLayout === "2d" ? 620 : undefined,
                  userSelect: "none",
                }}
                onPointerDown={handleSvg2DPointerDown}
                onPointerUp={handleSvg2DPointerUp}
                onPointerCancel={handleSvg2DPointerUp}
                onClick={(e) => {
                  if (pan2dRef.current.moved) {
                    pan2dRef.current.moved = false;
                    return;
                  }
                  handleSvg2DClick(e);
                }}
                onPointerMove={handleSvg2DPointerMove}
                onPointerLeave={() => {
                  if (!pinch2dRef.current) return;
                  pan2dRef.current.dragging = false;
                  setBeamSnapPreview(null);
                }}
              >
                {/* Grid lines */}
                {(fullProject?.grids?.x_grids || []).map((g) => {
                  const p1 = toSvg2D(g.coord_m, floorData.bounds.minZ);
                  const p2 = toSvg2D(g.coord_m, floorData.bounds.maxZ);
                  return (
                    <g key={`xg-${g.label}`}>
                      <line
                        x1={p1.x}
                        y1={p1.y}
                        x2={p2.x}
                        y2={p2.y}
                        stroke="#475569"
                        strokeOpacity={0.45}
                        strokeDasharray="4 4"
                      />
                      <text x={p2.x} y={16} textAnchor="middle" fill="#94a3b8" fontSize="10" fontWeight="700">
                        {g.label}
                      </text>
                    </g>
                  );
                })}
                {(fullProject?.grids?.y_grids || []).map((g) => {
                  const p1 = toSvg2D(floorData.bounds.minX, g.coord_m);
                  const p2 = toSvg2D(floorData.bounds.maxX, g.coord_m);
                  return (
                    <g key={`yg-${g.label}`}>
                      <line
                        x1={p1.x}
                        y1={p1.y}
                        x2={p2.x}
                        y2={p2.y}
                        stroke="#475569"
                        strokeOpacity={0.45}
                        strokeDasharray="4 4"
                      />
                      <text x={14} y={p1.y + 3} fill="#94a3b8" fontSize="10" fontWeight="700">
                        {g.label}
                      </text>
                    </g>
                  );
                })}

                {/* Slab Panels */}
                {floorData.panels.map((sp) => {
                  const pts = sp.polygon_m.map(([x, z]) => toSvg2D(x, z));
                  const cx = pts.reduce((s, p) => s + p.x, 0) / pts.length;
                  const cy = pts.reduce((s, p) => s + p.y, 0) / pts.length;
                  const isVoid = sp.slab_action === "void";
                  return (
                    <g key={sp.panel_id}>
                      <polygon
                        points={pts.map((p) => `${p.x},${p.y}`).join(" ")}
                        fill={isVoid ? "#e06c75" : sp.slab_action === "one_way" ? "#38bdf8" : "#45c9a8"}
                        fillOpacity={isVoid ? 0.1 : 0.11}
                        stroke="#28405a"
                        strokeWidth="1"
                      />
                      <text x={cx} y={cy - 3} textAnchor="middle" fill="#9fb5cc" fontSize="10" fontWeight="800">
                        {sp.slab_action === "one_way" ? "1-WAY" : sp.slab_action === "two_way" ? "2-WAY" : "VOID"}
                      </text>
                      <text x={cx} y={cy + 10} textAnchor="middle" fill="#7c93ac" fontSize="9">
                        {sp.net_area_sqm.toFixed(1)} m²
                      </text>
                    </g>
                  );
                })}

                {/* Spatially Placed Retaining Walls on Active Floor */}
                {(
                  fullProject?.analysis_design?.retaining_wall_designs ||
                  fullProject?.analysis_design?.retaining_wall_inputs ||
                  []
                )
                  .filter(
                    (rw) =>
                      Array.isArray(rw.start_xyz_m) &&
                      Array.isArray(rw.end_xyz_m) &&
                      (!rw.floor_level ||
                        rw.floor_level.trim().toUpperCase() === (activeFloor || "").trim().toUpperCase())
                  )
                  .map((rw) => {
                    const p1 = toSvg2D(rw.start_xyz_m[0], rw.start_xyz_m[2]);
                    const p2 = toSvg2D(rw.end_xyz_m[0], rw.end_xyz_m[2]);
                    const isDeleteMode = editorMode === "delete_member";
                    const isRwSel =
                      selectedEntity?.type === "retaining_wall" &&
                      selectedEntity.data?.wall_id === rw.wall_id;
                    return (
                      <g
                        key={`rw-2d-${rw.wall_id}`}
                        style={{ cursor: "pointer" }}
                        role="button"
                        tabIndex={0}
                        aria-label={`Select retaining wall ${rw.wall_id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (isDeleteMode) {
                            handleDeleteRetainingWall(rw.wall_id);
                            return;
                          }
                          setSelectedMemberIds([]);
                          setSelectedEntity({ type: "retaining_wall", data: rw });
                        }}
                        onKeyDown={(e) =>
                          handleInteractiveKeyDown(e, () => {
                            if (isDeleteMode) {
                              handleDeleteRetainingWall(rw.wall_id);
                              return;
                            }
                            setSelectedMemberIds([]);
                            setSelectedEntity({ type: "retaining_wall", data: rw });
                          })
                        }
                      >
                        <title>
                          {isDeleteMode
                            ? `Click to delete retaining wall ${rw.wall_id}`
                            : `Retaining wall ${rw.wall_id} (H=${Number(rw.retained_height_m || 0).toFixed(1)}m) — click to select, press Delete to remove`}
                        </title>
                        <line
                          x1={p1.x}
                          y1={p1.y}
                          x2={p2.x}
                          y2={p2.y}
                          stroke={isDeleteMode || isRwSel ? "#f87171" : "#94a3b8"}
                          strokeWidth={isDeleteMode || isRwSel ? "9" : "7"}
                          strokeOpacity={isDeleteMode || isRwSel ? 0.72 : 0.55}
                          strokeLinecap="round"
                        />
                        <line
                          x1={p1.x}
                          y1={p1.y}
                          x2={p2.x}
                          y2={p2.y}
                          stroke={isDeleteMode ? "#fecaca" : "#e2e8f0"}
                          strokeWidth="1.6"
                          strokeDasharray="6 3"
                        />
                        <text
                          x={(p1.x + p2.x) * 0.5}
                          y={(p1.y + p2.y) * 0.5 - 8}
                          textAnchor="middle"
                          fill={isDeleteMode ? "#fecaca" : "#e2e8f0"}
                          fontSize="9.5"
                          fontWeight="800"
                        >
                          {rw.wall_id} (H={Number(rw.retained_height_m || 0).toFixed(1)}m)
                        </text>
                      </g>
                    );
                  })}

                {/* Openings */}
                {floorData.openings.map((op) => {
                  const pts = op.polygon_m.map(([x, z]) => toSvg2D(x, z));
                  const col = OPENING_COLORS[op.category] || "#c084fc";
                  const cx = pts.reduce((s, p) => s + p.x, 0) / pts.length;
                  const cy = pts.reduce((s, p) => s + p.y, 0) / pts.length;
                  return (
                    <g key={op.id}>
                      <polygon
                        points={pts.map((p) => `${p.x},${p.y}`).join(" ")}
                        fill={col}
                        fillOpacity={0.28}
                        stroke={col}
                        strokeWidth="1.6"
                        strokeDasharray="4 3"
                      />
                      <text x={cx} y={cy + 3} textAnchor="middle" fill={col} fontSize="10" fontWeight="800">
                        {op.label}
                      </text>
                    </g>
                  );
                })}

                {/* Beams on Active Floor */}
                {floorData.beams.map((m) => {
                  const na = nodeMap.get(m.start_node);
                  const nb = nodeMap.get(m.end_node);
                  if (!na || !nb) return null;
                  const pa = toSvg2D(na.x_m, na.z_m);
                  const pb = toSvg2D(nb.x_m, nb.z_m);
                  const col =
                    m.member_type === "cantilever_beam"
                      ? MEMBER_COLORS.cantilever_beam
                      : m.member_type === "edge_beam"
                        ? MEMBER_COLORS.edge_beam
                        : m.manual_override
                          ? "#c084fc"
                          : MEMBER_COLORS[m.member_type] || "#45c9a8";
                  const isSel =
                    selectedMemberIds.includes(m.member_id) ||
                    (selectedEntity?.type === "member" && selectedEntity.data.member_id === m.member_id);
                  const isDupMem = issueHighlight.duplicateMembers.has(m.member_id);
                  const isPrimMem = issueHighlight.primaryMembers.has(m.member_id);
                  const isWarnMem = issueHighlight.warnMembers.has(m.member_id);
                  const strokeCol = isDupMem
                    ? "#f43f5e"
                    : isPrimMem
                      ? "#10b981"
                      : isWarnMem
                        ? "#f59e0b"
                        : editorMode === "delete_member"
                          ? "#f87171"
                          : col;
                  const asgn = assignmentByMemberId.get(m.member_id);
                  const activeEndReleaseMode = model.options?.end_release_mode || endReleaseMode;
                  const relStart = asgn
                    ? Boolean(asgn.release_start_moment)
                    : m.member_type === "secondary_beam" && activeEndReleaseMode === "hybrid";
                  const relEnd = asgn
                    ? Boolean(asgn.release_end_moment)
                    : m.member_type === "secondary_beam" && activeEndReleaseMode === "hybrid";
                  const segDx = pb.x - pa.x;
                  const segDy = pb.y - pa.y;
                  const segLen = Math.hypot(segDx, segDy);
                  const zScale = 1 / Math.sqrt(zoom2d);
                  const pinOffset = segLen > 1e-3 ? Math.min(11 * zScale, segLen * 0.22) : 0;
                  const pinUx = segLen > 1e-3 ? segDx / segLen : 0;
                  const pinUy = segLen > 1e-3 ? segDy / segLen : 0;
                  const pinR = 3.2 * zScale;
                  return (
                    <g
                      key={m.member_id}
                      className="geom-clickable"
                      role="button"
                      tabIndex={0}
                      aria-label={`Select ${m.member_type.replace("_", " ")} M${m.member_id} (${m.length_m.toFixed(2)} m)`}
                      onClick={(ev) => handleBeam2DClick(m, ev)}
                      onKeyDown={(ev) => handleInteractiveKeyDown(ev, () => handleBeam2DClick(m, ev))}
                    >
                      <title>
                        {`M${m.member_id} (${m.member_type.replace("_", " ")}) — ${
                          relStart && relEnd
                            ? "Both ends pinned"
                            : relStart
                              ? "Start end pinned"
                              : relEnd
                                ? "End pinned"
                                : "Moment fixed"
                        }`}
                      </title>
                      <line x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y} stroke="transparent" strokeWidth="12" />
                      {(isDupMem || isPrimMem || isWarnMem) && (
                        <line
                          x1={pa.x}
                          y1={pa.y}
                          x2={pb.x}
                          y2={pb.y}
                          stroke={strokeCol}
                          strokeOpacity={0.35}
                          strokeWidth="10"
                        />
                      )}
                      <line
                        x1={pa.x}
                        y1={pa.y}
                        x2={pb.x}
                        y2={pb.y}
                        stroke={strokeCol}
                        strokeWidth={isDupMem || isPrimMem || isWarnMem ? 5.2 : isSel ? 4.5 : m.manual_override ? 3.3 : 2.8}
                      />
                      {relStart && segLen > 10 * zScale && (
                        <circle
                          className="geom-pin-release"
                          cx={pa.x + pinUx * pinOffset}
                          cy={pa.y + pinUy * pinOffset}
                          r={pinR}
                          fill="#070c14"
                          stroke={strokeCol}
                          strokeWidth={1.7 * zScale}
                          pointerEvents="none"
                        >
                          <title>Start end pin release (My/Mz)</title>
                        </circle>
                      )}
                      {relEnd && segLen > 10 * zScale && (
                        <circle
                          className="geom-pin-release"
                          cx={pb.x - pinUx * pinOffset}
                          cy={pb.y - pinUy * pinOffset}
                          r={pinR}
                          fill="#070c14"
                          stroke={strokeCol}
                          strokeWidth={1.7 * zScale}
                          pointerEvents="none"
                        >
                          <title>End pin release (My/Mz)</title>
                        </circle>
                      )}
                      <text
                        x={(pa.x + pb.x) * 0.5}
                        y={(pa.y + pb.y) * 0.5 - 5}
                        textAnchor="middle"
                        fill={isDupMem ? "#fda4af" : isPrimMem ? "#6ee7b7" : isWarnMem ? "#fcd34d" : "#cbd5e1"}
                        fontSize="9"
                        fontWeight={isDupMem || isPrimMem || isWarnMem ? "800" : "400"}
                      >
                        {m.length_m.toFixed(2)}m
                        {isDupMem ? " [DUP]" : isPrimMem ? " [PRIM]" : ""}
                      </text>
                    </g>
                  );
                })}

                {/* T-Junction Snap-to-Beam Preview Overlay */}
                {beamSnapPreview && beamStartNodeId !== null && (() => {
                  const sNode = nodeMap.get(beamStartNodeId);
                  if (!sNode) return null;
                  const ps = toSvg2D(sNode.x_m, sNode.z_m);
                  return (
                    <g pointerEvents="none">
                      <line
                        x1={beamSnapPreview.pa.x}
                        y1={beamSnapPreview.pa.y}
                        x2={beamSnapPreview.pb.x}
                        y2={beamSnapPreview.pb.y}
                        stroke="#facc15"
                        strokeOpacity={0.45}
                        strokeWidth="7"
                      />
                      <line
                        x1={ps.x}
                        y1={ps.y}
                        x2={beamSnapPreview.sx}
                        y2={beamSnapPreview.sy}
                        stroke="#38bdf8"
                        strokeWidth="2.4"
                        strokeDasharray="5 3"
                      />
                      <circle
                        cx={beamSnapPreview.sx}
                        cy={beamSnapPreview.sy}
                        r="6"
                        fill="#facc15"
                        stroke="#0f172a"
                        strokeWidth="1.6"
                      />
                      <text
                        x={beamSnapPreview.sx}
                        y={beamSnapPreview.sy - 10}
                        textAnchor="middle"
                        fill="#fef08a"
                        fontSize="9"
                        fontWeight="800"
                      >
                        T-JUNCTION ({beamSnapPreview.x_m.toFixed(1)}, {beamSnapPreview.z_m.toFixed(1)})
                      </text>
                    </g>
                  );
                })()}

                {/* Nodes on Active Floor */}
                {floorData.nodes.map((n) => {
                  const p = toSvg2D(n.x_m, n.z_m);
                  const isStart = beamStartNodeId === n.node_id || rwStartNodeId === n.node_id;
                  const isDupNode = issueHighlight.duplicateNodes.has(n.node_id);
                  const isPrimNode = issueHighlight.primaryNodes.has(n.node_id);
                  const isWarnNode = issueHighlight.warnNodes.has(n.node_id);
                  const hiCol = isDupNode ? "#f43f5e" : isPrimNode ? "#10b981" : isWarnNode ? "#f59e0b" : null;
                  const pedFtgNode = pedestalSupportByGradeNodeId.get(n.node_id) || null;
                  const effectiveSupportNode = pedFtgNode || n;
                  const hasSupport =
                    effectiveSupportNode.is_support && effectiveSupportNode.support_type !== "NONE";
                  const zScale = 1 / Math.sqrt(zoom2d);
                  const lblFont = Math.max(3.2, 9.5 / Math.pow(zoom2d, 0.72));
                  return (
                    <g
                      key={n.node_id}
                      className="geom-clickable"
                      onClick={(ev) => {
                        if (pan2dRef.current.moved) {
                          pan2dRef.current.moved = false;
                          ev.stopPropagation();
                          return;
                        }
                        handleNode2DClick(n, ev);
                      }}
                    >
                      <title>
                        N{n.node_id}
                        {n.grid_ref ? ` (${n.grid_ref})` : ""} · ({n.x_m.toFixed(2)}m, {n.z_m.toFixed(2)}m)
                      </title>
                      {(hiCol || isStart) && (
                        <circle
                          cx={p.x}
                          cy={p.y}
                          r={12 * zScale}
                          fill={hiCol || "#10b981"}
                          fillOpacity={0.22}
                          stroke={hiCol || "#10b981"}
                          strokeWidth={2.4 * zScale}
                        />
                      )}
                      {hasSupport && (
                        <polygon
                          points={`${p.x},${p.y + 3 * zScale} ${p.x - 7 * zScale},${p.y + 14 * zScale} ${p.x + 7 * zScale},${p.y + 14 * zScale}`}
                          fill={effectiveSupportNode.support_type === "FIXED" ? "#f87171" : "none"}
                          stroke="#f87171"
                          strokeWidth={1.8 * zScale}
                        />
                      )}
                      <circle
                        cx={p.x}
                        cy={p.y}
                        r={(hiCol || isStart ? 7 : 5.5) * zScale}
                        fill={hiCol || (isStart ? "#10b981" : hasSupport ? "#fca5a5" : "#38bdf8")}
                        stroke="#0b1220"
                        strokeWidth={1.8 * zScale}
                      />
                      {show2dLabels && (
                        <text
                          x={p.x + 8 * zScale}
                          y={p.y - 6 * zScale}
                          fill={hiCol || "#eaf0f6"}
                          fontSize={lblFont}
                          fontWeight="700"
                        >
                          N{n.node_id}
                          {n.grid_ref ? ` (${n.grid_ref})` : ""}
                          {isDupNode ? " [DUP]" : isPrimNode ? " [PRIM]" : ""}
                        </text>
                      )}
                    </g>
                  );
                })}
              </svg>
              <div className="geom-legend">
                <span>
                  <i style={{ background: "#45c9a8" }} /> Primary Beams
                </span>
                <span>
                  <i style={{ background: "#f59e0b" }} /> Secondary / Tie Beams
                </span>
                <span>
                  <i style={{ background: "#ec4899" }} /> Cantilever Beams
                </span>
                <span>
                  <i style={{ background: "#2dd4bf" }} /> Edge Beams
                </span>
                <span>
                  <i
                    style={{
                      background: "#070c14",
                      border: "2px solid #f59e0b",
                      borderRadius: "50%",
                      boxSizing: "border-box",
                    }}
                  />{" "}
                  Released End (Pin)
                </span>
              </div>
            </div>
          )}
        </div>

        {/* Right Sidebar: Model Stats & Integrity Checks */}
        <aside className="pdf-review-col geom-sidebar">
          <div className="pdf-review-header">
            <div>
              <label>ANALYTICAL MODEL SUMMARY</label>
              <h3>
                {model.engineer_approved ? "Approved for STAAD Export" : "Pending Engineer Approval"}
              </h3>
            </div>
            <div className="geom-stats-grid">
              <div>
                <strong>{stats.nodes}</strong>
                <small>Nodes</small>
              </div>
              <div>
                <strong>{stats.columns}</strong>
                <small>Columns</small>
              </div>
              <div>
                <strong>{stats.beams}</strong>
                <small>Beams</small>
              </div>
              <div>
                <strong>{stats.panels}</strong>
                <small>Slab Panels</small>
              </div>
              <div>
                <strong>{stats.supports}</strong>
                <small>Supports</small>
              </div>
              <div>
                <strong>{stats.errors}</strong>
                <small>Errors</small>
              </div>
            </div>
          </div>

          {(selectedEntity || selectedMemberIds.length > 0) && (
            <div className="geom-selected-box">
              <strong>
                {selectedMemberIds.length > 1
                  ? `${selectedMemberIds.length} Members Selected (${selectedMemberIds.map((id) => `M${id}`).join(", ")})`
                  : selectedEntity?.type === "node"
                    ? `Node N${selectedEntity.data.node_id} (${selectedEntity.data.floor_level})`
                    : selectedEntity?.type === "retaining_wall"
                      ? `Retaining Wall ${selectedEntity.data.wall_id}`
                      : `Member M${selectedEntity?.data?.member_id} (${selectedEntity?.data?.member_type})`}
              </strong>
              <small>
                {selectedMemberIds.length > 1
                  ? "Ctrl/Shift+Click more beams to toggle selection."
                  : selectedEntity?.type === "node"
                    ? `X=${selectedEntity.data.x_m}m · Y=${selectedEntity.data.y_m}m · Z=${selectedEntity.data.z_m}m · Support: ${selectedEntity.data.support_type}`
                    : selectedEntity?.type === "retaining_wall"
                      ? `H=${Number(selectedEntity.data.retained_height_m || 0).toFixed(2)}m · Floor: ${selectedEntity.data.floor_level || activeFloor}`
                      : `N${selectedEntity?.data?.start_node} → N${selectedEntity?.data?.end_node} · L=${selectedEntity?.data?.length_m}m`}
              </small>
              {(selectedMemberIds.length > 0 ||
                selectedEntity?.type === "member" ||
                selectedEntity?.type === "retaining_wall") && (
                <div style={{ marginTop: 8, display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="mini-btn on-reject"
                    disabled={busy}
                    onClick={() => {
                      if (selectedMemberIds.length > 0) {
                        handleDeleteMembersBatch(selectedMemberIds);
                      } else if (selectedEntity?.type === "member") {
                        handleDeleteMember(selectedEntity.data.member_id);
                      } else if (selectedEntity?.type === "retaining_wall") {
                        handleDeleteRetainingWall(selectedEntity.data.wall_id);
                        setSelectedEntity(null);
                      }
                    }}
                  >
                    {selectedMemberIds.length > 1
                      ? `Delete Selected (${selectedMemberIds.length})`
                      : selectedEntity?.type === "retaining_wall"
                        ? "Delete Retaining Wall"
                        : "Delete Selected Member"}
                  </button>
                  <small className="pdf-hint">or press Delete · Ctrl/Shift+Click to multi-select</small>
                </div>
              )}
            </div>
          )}

          <div className="geom-checks-head">
            <h4>Geometry Integrity Check ({(model.validation_issues || []).length})</h4>
            <div style={{ display: "flex", gap: 6 }}>
              {hasDuplicateIssues && (
                <button
                  type="button"
                  className="mini-btn on-reject"
                  disabled={busy}
                  onClick={handleCleanAllDuplicates}
                  title="Batch-merge all duplicate nodes and delete all duplicate members"
                >
                  Clean All Duplicates
                </button>
              )}
              <button className="mini-btn" disabled={busy} onClick={handleValidate}>
                Re-Validate
              </button>
            </div>
          </div>

          <div className="pdf-review-list">
            {(model.validation_issues || []).length === 0 ? (
              <p className="pdf-muted">
                {stats.nodes > 0
                  ? "No integrity issues detected."
                  : "Generate the 3D frame to run structural integrity checks."}
              </p>
            ) : (
              model.validation_issues.map((iss, idx) => {
                const isSelected = selectedIssueIdx === idx;
                return (
                  <div
                    key={`${iss.code}-${idx}`}
                    tabIndex={0}
                    role="button"
                    className={`geom-issue sev-${iss.severity}`}
                    onClick={() => handleSelectIssue(iss, idx)}
                    onKeyDown={(e) => handleInteractiveKeyDown(e, () => handleSelectIssue(iss, idx))}
                    style={{
                      cursor: "pointer",
                      outline: isSelected ? "2px solid #38bdf8" : "none",
                      background: isSelected ? "rgba(56, 189, 248, 0.1)" : undefined,
                    }}
                    title="Click to highlight affected nodes/members in 2D and 3D views"
                  >
                    <div className="geom-issue-top">
                      <span className={`geom-sev-badge sev-${iss.severity}`}>
                        {iss.severity.toUpperCase()}
                      </span>
                      <code>{iss.code}</code>
                      {iss.floor_level && <small>{iss.floor_level}</small>}
                    </div>
                    <p>{iss.message}</p>
                    {iss.code === "DUPLICATE_MEMBER" && iss.duplicate_member_id != null && (
                      <div style={{ marginTop: 6, display: "flex", gap: 6, alignItems: "center" }}>
                        <button
                          type="button"
                          className="mini-btn on-reject"
                          disabled={busy}
                          onClick={(ev) => {
                            ev.stopPropagation();
                            handleDeleteDuplicateMember(iss.primary_member_id, iss.duplicate_member_id);
                          }}
                        >
                          Delete Duplicate
                        </button>
                        <small className="pdf-hint">
                          Keeps M{iss.primary_member_id}, removes M{iss.duplicate_member_id}
                        </small>
                      </div>
                    )}
                    {iss.code === "DUPLICATE_NODE" &&
                      iss.primary_node_id != null &&
                      iss.duplicate_node_id != null && (
                        <div style={{ marginTop: 6, display: "flex", gap: 6, alignItems: "center" }}>
                          <button
                            type="button"
                            className="mini-btn on-reject"
                            disabled={busy}
                            onClick={(ev) => {
                              ev.stopPropagation();
                              handleMergeDuplicateNode(iss.primary_node_id, iss.duplicate_node_id);
                            }}
                          >
                            Delete Duplicate
                          </button>
                          <small className="pdf-hint">
                            Merges N{iss.duplicate_node_id} → N{iss.primary_node_id}
                          </small>
                        </div>
                      )}
                    {iss.code === "ORPHAN_NODE" && (
                      <div style={{ marginTop: 6 }}>
                        <button
                          type="button"
                          className="mini-btn on-reject"
                          disabled={busy}
                          onClick={(ev) => {
                            ev.stopPropagation();
                            handleDeleteOrphanNodes();
                          }}
                        >
                          Delete Orphan Nodes
                        </button>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </aside>
      </div>

      {/* Live STAAD.Pro (.std) Preview Drawer */}
      {stdPreview && (
        <div
          className="geom-std-drawer"
          role="region"
          aria-label="STAAD.Pro .std preview"
        >
          <div className="geom-panel-head">
            <strong>STAAD.Pro Geometry Preview ({stdPreview.path})</strong>
            <div className="pdf-inline-form">
              <button
                type="button"
                className="mini-btn on-approve"
                onClick={() => navigator.clipboard?.writeText(stdPreview.std_preview || "")}
              >
                Copy .std
              </button>
              <button type="button" className="mini-btn" onClick={() => setStdPreview(null)}>
                Close
              </button>
            </div>
          </div>
          <pre className="geom-std-code">{stdPreview.std_preview}</pre>
        </div>
      )}
      {deleteConfirm && (
        <div
          className="modal-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) setDeleteConfirm(null);
          }}
        >
          <div
            className="modal"
            ref={deleteModalRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="geom-delete-modal-title"
            tabIndex={-1}
          >
            <div className="modal-head">
              <h2 id="geom-delete-modal-title">{deleteConfirm.title}</h2>
              <button
                type="button"
                className="secondary mini"
                onClick={() => setDeleteConfirm(null)}
              >
                Close
              </button>
            </div>
            <p className="pdf-hint" style={{ marginTop: "6px" }}>
              {deleteConfirm.message}
            </p>
            <div className="geom-header-actions" style={{ justifyContent: "flex-end", marginTop: "14px" }}>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => setDeleteConfirm(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                disabled={busy}
                onClick={async () => {
                  const pending = deleteConfirm;
                  setDeleteConfirm(null);
                  if (pending.kind === "members_batch") {
                    await handleDeleteMembersBatch(pending.ids);
                  } else if (pending.kind === "member") {
                    await handleDeleteMember(pending.id);
                  } else if (pending.kind === "retaining_wall") {
                    await handleDeleteRetainingWall(pending.id);
                    setSelectedEntity(null);
                  }
                }}
              >
                Delete
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
