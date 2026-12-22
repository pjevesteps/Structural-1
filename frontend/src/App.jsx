import React, { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { apiUrl, formatApiError } from "./api.js";
import {
  clearOfflineCache,
  formatSavedTimestamp,
  loadProjectListSnapshot,
  loadProjectSnapshot,
  saveProjectListSnapshot,
  saveProjectSnapshot,
  setOfflineCacheUser,
} from "./utils/offlineCache.js";
import { useInstallPrompt, useSwUpdate } from "./utils/pwa.js";
import { MODULE_IDS, STATUS_LABELS, deriveModuleStatuses } from "./utils/moduleStatus.js";
import { useEscapeKey } from "./utils/useDialogA11y.js";

const EngineerProfileModal = lazy(() => import("./EngineerProfileModal.jsx"));
const VerificationCenter = lazy(() => import("./VerificationCenter.jsx"));
const ProjectManagement = lazy(() => import("./ProjectManagement.jsx"));
const PdfImporter = lazy(() => import("./PdfImporter.jsx"));
const GeometryBuilder = lazy(() => import("./GeometryBuilder.jsx"));
const MemberSizing = lazy(() => import("./MemberSizing.jsx"));
const LoadGenerator = lazy(() => import("./LoadGenerator.jsx"));
const DesignReview = lazy(() => import("./DesignReview.jsx"));
const CadDrawings = lazy(() => import("./CadDrawings.jsx"));
const ReportBuilder = lazy(() => import("./ReportBuilder.jsx"));
const LegalPage = lazy(() => import("./LegalPage.jsx"));

const MODULES = [
  ["01", "Project Management", "Project metadata, seismic/wind site parameters & revision snapshots"],
  ["02", "Plan Import", "Direct AutoCAD .dxf/.dwg & PDF import, Master Grid tracing & openings"],
  ["03", "Structural Geometry", "3D wireframe generator, 2D floor framing editor & STAAD .std export"],
  ["04", "Member Sizing & Properties", "Preliminary NSCP 2015 sections, cracked modifiers & slab thickness"],
  ["05", "NSCP 2015 Loads & Export", "Gravity tributary loads, Method B Rayleigh seismic, P-Delta & full .std"],
  ["06", "Analysis & RC Design", "3D DSM solver, Auto-Resolve, SMRF SCWB, retaining walls & 2D/3D Studio"],
  ["07", "Structural Drawings", "Per-page Sheet Composer, anti-collision CAD & .dwg/.dxf/.pdf/.zip export"],
  ["08", "Calculation Reports & BOM", "NBCP 302-5 DOCX/PDF reports, PNS 49 takeoff, regional rates & rev deltas"],
];

const PHASE_KEYS = MODULE_IDS;
const ACTIVE_PROJECT_STORAGE_KEY = "structural_ai_active_project_id";
const STD_JUMP_SECTIONS = [
  ["JOINT COORDINATES", "JOINT COORDINATES"],
  ["MEMBER PROPERTY", "MEMBER PROPERTY"],
  ["DEFINE UBC LOAD", "DEFINE UBC LOAD"],
  ["LOAD COMB", "LOAD COMB"],
];
const STD_LINE_HEIGHT_PX = 17;
const ANALYSIS_SOURCE_LABELS = {
  internal_dsm: "Internal 3D DSM",
  staad_anl: "STAAD .anl",
};

function moduleShortName(id) {
  const row = MODULES.find((m) => m[0] === id);
  return row ? row[1] : id;
}

class ModuleErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, message: "" };
  }
  static getDerivedStateFromError(error) {
    return { hasError: true, message: error?.message || "Unexpected rendering error." };
  }
  componentDidUpdate(prevProps) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.hasError) {
      this.setState({ hasError: false, message: "" });
    }
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="panel err-boundary-panel">
          <h3 className="err-boundary-title">Module encountered an error</h3>
          <p className="err-boundary-msg">{this.state.message}</p>
          <button
            type="button"
            className="primary"
            onClick={() => {
              this.setState({ hasError: false, message: "" });
              if (this.props.onRecover) this.props.onRecover();
            }}
          >
            Return to Dashboard
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function App() {
  const [health, setHealth] = useState("Checking");
  const [projects, setProjects] = useState([]);
  const [activeProjectId, setActiveProjectId] = useState(() => {
    try {
      return window.localStorage.getItem(ACTIVE_PROJECT_STORAGE_KEY) || "";
    } catch {
      return "";
    }
  });
  const [message, setMessage] = useState("");
  const [messageType, setMessageType] = useState("info");
  const [busy, setBusy] = useState(false);
  const [isOnline, setIsOnline] = useState(() =>
    typeof navigator !== "undefined" ? navigator.onLine !== false : true
  );
  const [offlineSavedAt, setOfflineSavedAt] = useState("");
  const [reconnectedNotice, setReconnectedNotice] = useState(false);
  const wasOfflineRef = useRef(
    typeof navigator !== "undefined" ? navigator.onLine === false : false
  );
  const reconnectedTimerRef = useRef(null);
  const { canInstall, promptInstall } = useInstallPrompt();
  const { updateAvailable, applyUpdate } = useSwUpdate();

  function triggerReconnectedNotice() {
    setReconnectedNotice(true);
    if (reconnectedTimerRef.current) {
      clearTimeout(reconnectedTimerRef.current);
    }
    reconnectedTimerRef.current = window.setTimeout(() => {
      setReconnectedNotice(false);
      reconnectedTimerRef.current = null;
    }, 4000);
  }

  function showNotice(text) {
    setMessageType("info");
    setMessage(text);
  }

  function showError(text) {
    setMessageType("error");
    setMessage(text);
  }
  const [showModule01, setShowModule01] = useState(false);
  const [showProfileModal, setShowProfileModal] = useState(false);
  const [showVerificationModal, setShowVerificationModal] = useState(false);
  const [verificationGate, setVerificationGate] = useState("UNVERIFIED_BUILD");
  const [importProject, setImportProject] = useState(null);
  const [geometryProject, setGeometryProject] = useState(null);
  const [sizingProject, setSizingProject] = useState(null);
  const [loadsProject, setLoadsProject] = useState(null);
  const [designProject, setDesignProject] = useState(null);
  const [cadProject, setCadProject] = useState(null);
  const [reportProject, setReportProject] = useState(null);
  const [showNewForm, setShowNewForm] = useState(false);
  const [routePath, setRoutePath] = useState(() =>
    typeof window !== "undefined" ? window.location.pathname || "/" : "/"
  );

  function navigateToPath(nextPath) {
    const normalized = nextPath || "/";
    if (typeof window !== "undefined" && window.location.pathname !== normalized) {
      window.history.pushState({}, "", normalized);
    }
    setRoutePath(normalized);
  }

  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const onPopState = () => setRoutePath(window.location.pathname || "/");
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    if (typeof document === "undefined") return;
    const cleanPath = (routePath || "/").replace(/\/+$/, "") || "/";
    let title = "StructFlow — Structural Analysis & NSCP 2015 RC Design";
    let description =
      "StructFlow is a deterministic 3D DSM structural analysis, NSCP 2015 RC design, CAD drawing, and NBCP 302-5 OBO calculation report workspace.";
    let canonicalPath = "/";
    let isNotFound = false;

    if (cleanPath === "/privacy") {
      title = "Privacy Policy — StructFlow";
      description =
        "How StructFlow stores engineering project data, strictly necessary session cookies, and offline local cache.";
      canonicalPath = "/privacy";
    } else if (cleanPath === "/terms") {
      title = "Terms of Service — StructFlow";
      description =
        "Terms of Service and professional engineering responsibility for StructFlow NSCP 2015 structural workflows.";
      canonicalPath = "/terms";
    } else if (cleanPath !== "/" && cleanPath !== "/index.html") {
      title = "Page Not Found — StructFlow";
      description = "The requested StructFlow page could not be found.";
      canonicalPath = null;
      isNotFound = true;
    } else if (reportProject) {
      title = "Module 08 · Calculation Reports & BOM — StructFlow";
    } else if (cadProject) {
      title = "Module 07 · Structural Drawings — StructFlow";
    } else if (designProject) {
      title = "Module 06 · Analysis & RC Design — StructFlow";
    } else if (loadsProject) {
      title = "Module 05 · NSCP 2015 Loads — StructFlow";
    } else if (sizingProject) {
      title = "Module 04 · Member Sizing — StructFlow";
    } else if (geometryProject) {
      title = "Module 03 · Structural Geometry — StructFlow";
    } else if (importProject) {
      title = "Module 02 · Plan Import — StructFlow";
    } else if (showModule01) {
      title = "Module 01 · Project Management — StructFlow";
    }

    document.title = title;

    const descMeta = document.querySelector('meta[name="description"]');
    if (descMeta) {
      descMeta.setAttribute("content", description);
    }

    const baseOrigin =
      typeof window !== "undefined" && /^https?:\/\//.test(window.location?.origin || "")
        ? window.location.origin
        : "https://structural-1-production.up.railway.app";
    let canonicalLink = document.querySelector('link[rel="canonical"]');
    if (canonicalPath) {
      if (!canonicalLink) {
        canonicalLink = document.createElement("link");
        canonicalLink.setAttribute("rel", "canonical");
        document.head.appendChild(canonicalLink);
      }
      canonicalLink.setAttribute("href", `${baseOrigin}${canonicalPath}`);
    } else if (canonicalLink) {
      canonicalLink.remove();
    }

    let robotsMeta = document.querySelector('meta[name="robots"]');
    if (isNotFound) {
      if (!robotsMeta) {
        robotsMeta = document.createElement("meta");
        robotsMeta.setAttribute("name", "robots");
        document.head.appendChild(robotsMeta);
      }
      robotsMeta.setAttribute("content", "noindex, nofollow");
    } else if (robotsMeta) {
      robotsMeta.remove();
    }
  }, [
    routePath,
    showModule01,
    importProject,
    geometryProject,
    sizingProject,
    loadsProject,
    designProject,
    cadProject,
    reportProject,
  ]);
  const [newName, setNewName] = useState("");
  const [newLocation, setNewLocation] = useState("Baguio City, Philippines");
  const [revProject, setRevProject] = useState(null);
  const [revLabel, setRevLabel] = useState("");
  const [revNotes, setRevNotes] = useState("");
  const [confirmRestoreId, setConfirmRestoreId] = useState("");

  // Dashboard UX state (live module status, target switcher, user menu, .std drawer)
  const [activeFull, setActiveFull] = useState(null);
  const [activeImports, setActiveImports] = useState([]);
  const [needsAttentionOnly, setNeedsAttentionOnly] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [stdPreview, setStdPreview] = useState(null);
  const [stdCopied, setStdCopied] = useState(false);
  useEscapeKey(Boolean(stdPreview), () => setStdPreview(null));
  const userMenuRef = useRef(null);
  const stdDrawerRef = useRef(null);
  const stdPreRef = useRef(null);

  // Phase 1 Beta Auth state
  const [authChecked, setAuthChecked] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [authUsername, setAuthUsername] = useState("");
  const [authRole, setAuthRole] = useState("engineer");
  const [loginUser, setLoginUser] = useState("");
  const [loginPass, setLoginPass] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);

  async function openRevisions(p) {
    setBusy(true);
    setMessage("");
    setConfirmRestoreId("");
    try {
      const res = await fetch(apiUrl(`/api/projects/${encodeURIComponent(p.project_id)}`));
      const body = await res.json().catch(() => null);
      if (!res.ok) throw new Error(formatApiError(body, `HTTP ${res.status}`));
      setRevProject(body);
      setRevLabel(`Rev. ${(body?.revisions || []).length} — Milestone Snapshot`);
      setRevNotes("");
    } catch (e) {
      showError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function saveRevision(e) {
    e.preventDefault();
    if (!revProject) return;
    setBusy(true);
    setMessage("");
    try {
      const pid = encodeURIComponent(revProject?.project_info?.project_id || revProject?.project_id || "");
      const r = await fetch(apiUrl(`/api/projects/${pid}/revisions`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          label: revLabel.trim() || "Revision Snapshot",
          notes: revNotes.trim(),
        }),
      });
      const b = await r.json().catch(() => null);
      if (!r.ok) throw new Error(formatApiError(b, `HTTP ${r.status}`));
      const fullRes = await fetch(apiUrl(`/api/projects/${pid}`));
      const full = await fullRes.json().catch(() => null);
      if (!fullRes.ok) throw new Error(formatApiError(full, `HTTP ${fullRes.status}`));
      setRevProject(full);
      setRevLabel(`Rev. ${(full?.revisions || []).length} — Milestone Snapshot`);
      setRevNotes("");
      showNotice(`Saved revision ${b?.revision_id || ""} (${b?.label || ""}).`);
      await refresh();
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function restoreRevision(revId) {
    if (!revProject) return;
    setBusy(true);
    setMessage("");
    setConfirmRestoreId("");
    try {
      const pid = encodeURIComponent(revProject?.project_info?.project_id || revProject?.project_id || "");
      const r = await fetch(apiUrl(`/api/projects/${pid}/revisions/${encodeURIComponent(revId)}/restore`), {
        method: "POST",
      });
      const b = await r.json().catch(() => null);
      if (!r.ok) throw new Error(formatApiError(b, `HTTP ${r.status}`));
      setRevProject(b);
      showNotice(`Restored working state to ${revId} (full revision history preserved).`);
      await refresh();
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function persistActiveProjectId(pid) {
    setActiveProjectId(pid || "");
    try {
      if (pid) window.localStorage.setItem(ACTIVE_PROJECT_STORAGE_KEY, pid);
      else window.localStorage.removeItem(ACTIVE_PROJECT_STORAGE_KEY);
    } catch {
      // Ignore storage errors in restricted environments
    }
  }

  async function refresh(signal) {
    try {
      const hRes = await fetch(apiUrl("/api/health"), signal ? { signal } : undefined);
      const h = hRes.ok ? await hRes.json() : { status: "error" };
      if (signal?.aborted) return [];
      const connected = hRes.ok && h.status === "ok";
      setHealth(connected ? "Connected" : "Unavailable");
      setIsOnline(true);
      const listRes = await fetch(apiUrl("/api/projects"), signal ? { signal } : undefined);
      if (signal?.aborted) return [];
      if (listRes.ok) {
        const list = await listRes.json();
        if (signal?.aborted) return [];
        const safeList = Array.isArray(list) ? list : [];
        setProjects(safeList);
        saveProjectListSnapshot(safeList);
        setOfflineSavedAt("");
        if (connected && wasOfflineRef.current) {
          wasOfflineRef.current = false;
          triggerReconnectedNotice();
        }

        // Reconcile persisted activeProjectId so missing/deleted/corrupted IDs never cause 404s
        const validProjects = safeList.filter((p) => !p.corrupted);
        setActiveProjectId((prevId) => {
          const stillValid = prevId && validProjects.some((p) => p.project_id === prevId);
          const nextId = stillValid ? prevId : (validProjects[0]?.project_id || "");
          try {
            if (nextId) window.localStorage.setItem(ACTIVE_PROJECT_STORAGE_KEY, nextId);
            else window.localStorage.removeItem(ACTIVE_PROJECT_STORAGE_KEY);
          } catch {
            // ignore
          }
          return nextId;
        });
        return safeList;
      }
      return [];
    } catch (err) {
      if (err?.name === "AbortError" || signal?.aborted) return [];
      wasOfflineRef.current = true;
      setReconnectedNotice(false);
      setHealth("Backend unavailable");
      const snap = loadProjectListSnapshot();
      if (snap && Array.isArray(snap.projects)) {
        setProjects((prev) => (prev.length > 0 ? prev : snap.projects));
        setOfflineSavedAt(snap.savedAt || "");
        const validCached = snap.projects.filter((p) => !p.corrupted);
        setActiveProjectId((prevId) => {
          const stillValid = prevId && validCached.some((p) => p.project_id === prevId);
          return stillValid ? prevId : (validCached[0]?.project_id || "");
        });
        return snap.projects;
      }
      return [];
    }
  }

  function clearWorkspaceState() {
    clearOfflineCache();
    setOfflineSavedAt("");
    wasOfflineRef.current = false;
    setReconnectedNotice(false);
    if (reconnectedTimerRef.current) {
      clearTimeout(reconnectedTimerRef.current);
      reconnectedTimerRef.current = null;
    }
    setProjects([]);
    setShowModule01(false);
    setShowProfileModal(false);
    setShowVerificationModal(false);
    setConfirmRestoreId("");
    setImportProject(null);
    setGeometryProject(null);
    setSizingProject(null);
    setLoadsProject(null);
    setDesignProject(null);
    setCadProject(null);
    setReportProject(null);
    setRevProject(null);
    setShowNewForm(false);
    setMessage("");
    setActiveFull(null);
    setActiveImports([]);
    setStdPreview(null);
    setUserMenuOpen(false);
    persistActiveProjectId("");
  }

  useEffect(() => {
    const ctrl = new AbortController();
    async function bootstrapSession() {
      try {
        const res = await fetch(apiUrl("/api/auth/me"), {
          credentials: "include",
          signal: ctrl.signal,
        });
        const data = await res.json().catch(() => ({ auth_enabled: false, authenticated: false, username: null }));
        if (ctrl.signal.aborted) return;
        const enabled = Boolean(data.auth_enabled);
        const authed = Boolean(data.authenticated);
        setOfflineCacheUser(authed ? data.username : null, enabled);
        setAuthEnabled(enabled);
        setAuthenticated(authed);
        setAuthUsername(data.username || "");
        setAuthRole(data.role || "viewer");
        setAuthChecked(true);
        if (!enabled || authed) {
          await refresh(ctrl.signal);
        }
      } catch (err) {
        if (err?.name === "AbortError" || ctrl.signal.aborted) return;
        setOfflineCacheUser(null, false);
        setAuthEnabled(false);
        setAuthenticated(false);
        setAuthChecked(true);
        await refresh(ctrl.signal);
      }
    }
    bootstrapSession();
    return () => {
      ctrl.abort();
    };
  }, []);

  useEffect(() => {
    function onOnline() {
      setIsOnline(true);
    }
    function onOffline() {
      wasOfflineRef.current = true;
      setReconnectedNotice(false);
      setIsOnline(false);
      setHealth("Backend unavailable");
    }
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    window.addEventListener("sao:network-online", onOnline);
    window.addEventListener("sao:network-offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("sao:network-online", onOnline);
      window.removeEventListener("sao:network-offline", onOffline);
      if (reconnectedTimerRef.current) {
        clearTimeout(reconnectedTimerRef.current);
        reconnectedTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    function onUnauthorized() {
      if (!authEnabled) return;
      setOfflineCacheUser(null, true);
      clearWorkspaceState();
      setAuthenticated(false);
      setAuthUsername("");
      setLoginError("Your session has expired. Please sign in again.");
    }
    window.addEventListener("sao:unauthorized", onUnauthorized);
    return () => window.removeEventListener("sao:unauthorized", onUnauthorized);
  }, [authEnabled]);

  useEffect(() => {
    if (authEnabled && !authenticated) return undefined;
    const ctrl = new AbortController();
    fetch(apiUrl("/api/verification/status"), { credentials: "include", signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!ctrl.signal.aborted && d?.release_gate) setVerificationGate(d.release_gate);
      })
      .catch(() => {});
    return () => {
      ctrl.abort();
    };
  }, [authEnabled, authenticated]);

  // Close the user dropdown on outside click / Escape
  useEffect(() => {
    if (!userMenuOpen) return undefined;
    function onDocClick(ev) {
      if (userMenuRef.current && !userMenuRef.current.contains(ev.target)) setUserMenuOpen(false);
    }
    function onKey(ev) {
      if (ev.key === "Escape") setUserMenuOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [userMenuOpen]);

  // Hydrate the active project's full ProjectState (+ Module 02 import summaries) so the
  // dashboard can derive live module status/metrics. Read-only; no schema or endpoint changes.
  const workspaceOpen = Boolean(
    showModule01 ||
      importProject ||
      geometryProject ||
      sizingProject ||
      loadsProject ||
      designProject ||
      cadProject ||
      reportProject
  );
  const activeStamp = (projects.find((p) => p.project_id === activeProjectId) || {}).updated_at || "";
  useEffect(() => {
    if (!activeProjectId || (authEnabled && !authenticated) || workspaceOpen) return undefined;
    const ctrl = new AbortController();
    const pid = encodeURIComponent(activeProjectId);
    fetch(apiUrl(`/api/projects/${pid}`), { signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (ctrl.signal.aborted) return;
        if (d && d.project_info) {
          setActiveFull(d);
          saveProjectSnapshot(activeProjectId, d);
        } else {
          setActiveFull(null);
        }
      })
      .catch((err) => {
        if (err?.name === "AbortError" || ctrl.signal.aborted) return;
        const cached = loadProjectSnapshot(activeProjectId);
        if (cached?.data) {
          setActiveFull(cached.data);
          if (cached.savedAt) setOfflineSavedAt(cached.savedAt);
        } else {
          setActiveFull(null);
        }
      });
    fetch(apiUrl(`/api/projects/${pid}/pdf-imports`), { signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : []))
      .then((d) => {
        if (!ctrl.signal.aborted) setActiveImports(Array.isArray(d) ? d : []);
      })
      .catch((err) => {
        if (err?.name === "AbortError" || ctrl.signal.aborted) return;
        setActiveImports([]);
      });
    return () => {
      ctrl.abort();
    };
  }, [activeProjectId, activeStamp, authEnabled, authenticated, workspaceOpen]);

  async function handleLoginSubmit(e) {
    e.preventDefault();
    if (!loginUser.trim() || !loginPass) return;
    setLoginBusy(true);
    setLoginError("");
    try {
      const res = await fetch(apiUrl("/api/auth/login"), {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: loginUser.trim(),
          password: loginPass,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        setLoginError(formatApiError(body, "Invalid username or password."));
        return;
      }
      let resolvedUsername = body.username || loginUser.trim().toLowerCase();
      setAuthenticated(true);
      setAuthUsername(resolvedUsername);
      try {
        const meRes = await fetch(apiUrl("/api/auth/me"), { credentials: "include" });
        const me = await meRes.json().catch(() => null);
        if (meRes.ok && me) {
          setAuthRole(me.role || "viewer");
          if (me.username) {
            resolvedUsername = me.username;
            setAuthUsername(me.username);
          }
        } else {
          setAuthRole("viewer");
        }
      } catch {
        setAuthRole("viewer");
      }
      setOfflineCacheUser(resolvedUsername, true);
      setLoginPass("");
      setLoginError("");
      await refresh();
    } catch {
      setLoginError("Unable to reach backend server. Please retry.");
    } finally {
      setLoginBusy(false);
    }
  }

  async function handleLogout() {
    setBusy(true);
    try {
      await fetch(apiUrl("/api/auth/logout"), { method: "POST", credentials: "include" });
    } catch {
      // ignore
    } finally {
      setOfflineCacheUser(null, authEnabled);
      clearWorkspaceState();
      setAuthenticated(false);
      setAuthUsername("");
      setAuthRole("");
      setLoginError("");
      setBusy(false);
    }
  }

  async function loadSample() {
    setBusy(true);
    setMessage("");
    try {
      const sampleRes = await fetch("/sample_project.json");
      if (!sampleRes.ok) throw Error("Failed to load sample project template");
      const sample = await sampleRes.json();
      const r = await fetch(apiUrl("/api/projects"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(sample),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(formatApiError(b, "Save failed"));
      if (b.project_id) persistActiveProjectId(b.project_id);
      showNotice("Demonstration project saved.");
      await refresh();
    } catch (e) {
      showError(e.message);
      throw e;
    } finally {
      setBusy(false);
    }
  }

  async function createProjectByFields(name, location) {
    const trimmed = name.trim();
    if (!trimmed) return null;
    const slug =
      trimmed
        .toUpperCase()
        .replace(/[^A-Z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "")
        .slice(0, 24) || "PROJ";
    const existingIds = new Set(projects.map((p) => String(p.project_id || "").toUpperCase()));
    let seq = 1;
    let pid = `${slug}-01`;
    while (existingIds.has(pid.toUpperCase()) && seq < 999) {
      seq += 1;
      pid = `${slug}-${String(seq).padStart(2, "0")}`;
    }
    const payload = {
      project_info: {
        project_id: pid,
        project_name: trimmed,
        location: (location || "").trim() || "Philippines",
        design_code: "NSCP 2015",
        materials: {
          fc_mpa: 28.0,
          fy_mpa: 415.0,
          concrete_density_kn_m3: 23.54,
        },
      },
      levels: [{ id: "BASE", elevation_m: 0.0 }],
      columns: [],
    };
    const r = await fetch(apiUrl("/api/projects"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const b = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(formatApiError(b, "Create failed"));
    persistActiveProjectId(pid);
    await refresh();
    return pid;
  }

  async function createNewProject(e) {
    e.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed) return;
    setBusy(true);
    setMessage("");
    try {
      const pid = await createProjectByFields(trimmed, newLocation);
      setNewName("");
      setShowNewForm(false);
      showNotice(`Created project ${trimmed} (${pid}).`);
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeletedProject(deletedId) {
    if (importProject?.project_id === deletedId) setImportProject(null);
    if (geometryProject?.project_id === deletedId) setGeometryProject(null);
    if (sizingProject?.project_id === deletedId) setSizingProject(null);
    if (loadsProject?.project_id === deletedId) setLoadsProject(null);
    if (designProject?.project_id === deletedId) setDesignProject(null);
    if (cadProject?.project_id === deletedId) setCadProject(null);
    if (reportProject?.project_id === deletedId) setReportProject(null);
    if (revProject?.project_info?.project_id === deletedId) setRevProject(null);

    const updatedList = await refresh();
    if (activeProjectId === deletedId) {
      const nextValid = updatedList.find((p) => !p.corrupted && p.project_id !== deletedId);
      persistActiveProjectId(nextValid ? nextValid.project_id : "");
    }
  }

  async function action(id, a) {
    setBusy(true);
    setMessage("");
    try {
      const r = await fetch(apiUrl(`/api/projects/${encodeURIComponent(id)}/${a}`), { method: "POST" });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(formatApiError(b, "Request failed"));
      if (a === "staad-preview" && typeof b.std_preview === "string") {
        setStdPreview({
          projectId: id,
          text: b.std_preview,
          path: b.path,
          source: b.source,
          nodes: b.nodes,
          members: b.members,
        });
        setStdCopied(false);
        window.setTimeout(() => {
          if (stdDrawerRef.current && stdDrawerRef.current.scrollIntoView) {
            stdDrawerRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        }, 50);
      }
      showNotice(
        a === "staad-preview"
          ? `STAAD.Pro export created: ${b.path} · ${b.nodes} nodes · ${b.members} members. ${b.notice}`
          : a === "validate"
          ? `Schema valid. ${(b.warnings || []).join(" ") || "No basic schema warnings."}`
          : b.message
      );
    } catch (e) {
      showError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const activeWorkspace =
    showModule01 ||
    importProject ||
    geometryProject ||
    sizingProject ||
    loadsProject ||
    designProject ||
    cadProject ||
    reportProject;

  const validProjects = projects.filter((p) => !p.corrupted);
  const activeLeadProject =
    validProjects.find((p) => p.project_id === activeProjectId) || validProjects[0] || null;
  const activeFullMatch =
    activeFull && activeLeadProject && activeFull.project_info?.project_id === activeLeadProject.project_id
      ? activeFull
      : null;
  const activeStatuses = useMemo(
    () => deriveModuleStatuses(activeFullMatch || activeLeadProject, { imports: activeImports }),
    [activeFullMatch, activeLeadProject, activeImports]
  );
  const statusById = useMemo(
    () => Object.fromEntries(activeStatuses.map((s) => [s.id, s])),
    [activeStatuses]
  );
  const nextModule = activeStatuses.find((s) => s.isNext) || null;
  const resumeModuleId = nextModule ? nextModule.id : "08";
  const needsAttentionCount = activeStatuses.filter(
    (s) => s.status === "review" || s.status === "stale" || s.status === "ready"
  ).length;
  const visibleModules = MODULES.filter(([n]) => {
    if (!needsAttentionOnly) return true;
    const st = statusById[n]?.status;
    return st === "review" || st === "stale" || st === "ready";
  });
  const analysisSourceLabel = (() => {
    const ad = activeFullMatch?.analysis_design;
    if (!ad || !ad.generated_at) return "Geometry-Only";
    return ANALYSIS_SOURCE_LABELS[ad.source] || "Internal 3D DSM";
  })();
  const activeZone =
    activeFullMatch?.load_generation?.seismic?.zone ?? activeLeadProject?.seismic_zone ?? 4;
  const activePhases = activeLeadProject?.phases_done || {};

  function summaryStatuses(p) {
    if (activeLeadProject && p.project_id === activeLeadProject.project_id) return activeStatuses;
    return deriveModuleStatuses(p);
  }

  const stdJumpTargets = useMemo(() => {
    if (!stdPreview) return {};
    const lines = stdPreview.text.split(/\r?\n/);
    const out = {};
    for (const [label, keyword] of STD_JUMP_SECTIONS) {
      const idx = lines.findIndex((ln) => ln.trim().toUpperCase().startsWith(keyword));
      out[label] = idx;
    }
    return out;
  }, [stdPreview]);

  function jumpToStdSection(label) {
    const idx = stdJumpTargets[label];
    if (idx == null || idx < 0 || !stdPreRef.current) return;
    stdPreRef.current.scrollTo({ top: idx * STD_LINE_HEIGHT_PX, behavior: "smooth" });
  }

  async function copyStdPreview() {
    if (!stdPreview) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(stdPreview.text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = stdPreview.text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      setStdCopied(true);
      window.setTimeout(() => setStdCopied(false), 1800);
    } catch {
      showError("Copy failed — select the .std text manually.");
    }
  }

  function openModuleForProject(n, proj) {
    if (n === "01") {
      setShowModule01(true);
      return;
    }
    if (!proj || proj.corrupted) return;
    setShowModule01(false);
    setShowProfileModal(false);
    setImportProject(null);
    setGeometryProject(null);
    setSizingProject(null);
    setLoadsProject(null);
    setDesignProject(null);
    setCadProject(null);
    setReportProject(null);
    persistActiveProjectId(proj.project_id);
    if (n === "02") setImportProject(proj);
    if (n === "03") setGeometryProject(proj);
    if (n === "04") setSizingProject(proj);
    if (n === "05") setLoadsProject(proj);
    if (n === "06") setDesignProject(proj);
    if (n === "07") setCadProject(proj);
    if (n === "08") setReportProject(proj);
  }

  const disclaimerText =
    "Engineering aid only — all structural calculations, BOMs, and plans must be independently verified by a licensed Civil/Structural Engineer prior to signing and sealing.";

  const normalizedRoutePath = (routePath || "/").replace(/\/+$/, "") || "/";
  if (normalizedRoutePath === "/privacy" || normalizedRoutePath === "/terms") {
    return (
      <Suspense fallback={null}>
        <LegalPage
          mode={normalizedRoutePath === "/privacy" ? "privacy" : "terms"}
          path={normalizedRoutePath}
          onBack={() => navigateToPath("/")}
          onNavigate={navigateToPath}
        />
      </Suspense>
    );
  }
  if (normalizedRoutePath !== "/" && normalizedRoutePath !== "/index.html") {
    return (
      <Suspense fallback={null}>
        <LegalPage
          mode="not-found"
          path={normalizedRoutePath}
          onBack={() => navigateToPath("/")}
          onNavigate={navigateToPath}
        />
      </Suspense>
    );
  }

  if (!authChecked) {
    return (
      <main className="shell auth-check-shell">
        <div className="geom-panel auth-check-card sf-skeleton-stack" role="status" aria-live="polite">
          <strong className="auth-brand-title">STRUCTFLOW</strong>
          <p className="auth-check-sub">
            Checking workspace session...
          </p>
          <span className="sf-skeleton sf-skeleton-line lg" aria-hidden="true" />
          <span className="sf-skeleton sf-skeleton-line med" aria-hidden="true" />
        </div>
      </main>
    );
  }

  if (authEnabled && !authenticated) {
    return (
      <div className="shell auth-page-shell">
        <main className="auth-page-main">
          <form
            className="geom-panel auth-login-form"
            onSubmit={handleLoginSubmit}
          >
            <div className="auth-brand-row">
              <div className="logo">SF</div>
              <div>
                <h1 className="auth-login-title">STRUCTFLOW</h1>
                <small className="text-muted-note">Colleague Beta Access · NSCP 2015</small>
              </div>
            </div>
            {loginError && <div className="pdf-alert error auth-login-err">{loginError}</div>}
            <label className="pdf-field-chip" style={{ flexDirection: "column", alignItems: "stretch" }}>
              <span>Username</span>
              <input
                type="text"
                autoComplete="username"
                placeholder="e.g. engr_juan"
                value={loginUser}
                onChange={(e) => setLoginUser(e.target.value)}
                required
                autoFocus
              />
            </label>
            <label className="pdf-field-chip" style={{ flexDirection: "column", alignItems: "stretch" }}>
              <span>Password</span>
              <input
                type="password"
                autoComplete="current-password"
                placeholder="Enter password"
                value={loginPass}
                onChange={(e) => setLoginPass(e.target.value)}
                required
              />
            </label>
            <button type="submit" className="primary" disabled={loginBusy || !loginUser.trim() || !loginPass}>
              {loginBusy ? "Signing In..." : "Sign In"}
            </button>
          </form>
        </main>
        <footer>
        <span>{disclaimerText}</span>
        {" · "}
        <a
          href="/privacy"
          onClick={(e) => {
            e.preventDefault();
            navigateToPath("/privacy");
          }}
        >
          Privacy Policy
        </a>
        {" · "}
        <a
          href="/terms"
          onClick={(e) => {
            e.preventDefault();
            navigateToPath("/terms");
          }}
        >
          Terms of Service
        </a>
      </footer>
      </div>
    );
  }

  return (
    <div className="shell">
      {/* Workstation Command Header — compact single row */}
      <header className="cmd-header">
        <div className="cmd-brand">
          <div className="logo">SF</div>
          <div>
            <div className="cmd-title-row">
              <h1>STRUCTFLOW</h1>
              <span
                className={`cmd-conn ${health === "Connected" ? "online" : "status"}`}
                title="Backend connection status"
              >
                <span
                  className={`cmd-conn-dot${health === "Connected" ? " pulse" : ""}`}
                  aria-hidden="true"
                />
                {health}
              </span>
            </div>
            <small>NSCP 2015 · NBCP 302-5 · PNS 49</small>
          </div>
        </div>
        <div className="cmd-actions">
          <button
            type="button"
            className={`secondary vv-trigger-btn ${
              verificationGate === "VERIFIED_RELEASE" ? "is-verified" : "is-unverified"
            }`}
            onClick={() => setShowVerificationModal(true)}
            title="Open Engineering Verification & Validation (V&V) Center"
            data-testid="vv-center-button"
          >
            <span>V&amp;V Center</span>
            <span
              className={`status-pill vv-trigger-pill ${
                verificationGate === "VERIFIED_RELEASE" ? "pass" : "warn"
              }`}
            >
              {verificationGate === "VERIFIED_RELEASE" ? "VERIFIED" : "UNVERIFIED"}
            </span>
          </button>
          {!activeWorkspace && (
            <button
              className={!activeLeadProject && !showNewForm && !revProject ? "primary" : "secondary"}
              disabled={busy}
              onClick={() => setShowNewForm((v) => !v)}
            >
              + New Project
            </button>
          )}
          {canInstall && (
            <button
              type="button"
              className="secondary"
              onClick={() => promptInstall()}
              data-testid="install-app-header-btn"
            >
              Install App
            </button>
          )}
          <div className="user-menu" ref={userMenuRef}>
            <button
              type="button"
              className="secondary user-menu-btn"
              aria-haspopup="menu"
              aria-expanded={userMenuOpen}
              onClick={() => setUserMenuOpen((v) => !v)}
              data-testid="user-menu-button"
            >
              {(authEnabled && authenticated && authUsername)
                ? `${authUsername} (${authRole})`
                : "Account"}{" "}
              ▾
            </button>
            {userMenuOpen && (
              <div className="user-menu-panel" role="menu" data-testid="user-menu-panel">
                <button
                  type="button"
                  role="menuitem"
                  className="user-menu-item"
                  disabled={busy}
                  onClick={() => {
                    setUserMenuOpen(false);
                    setShowProfileModal(true);
                  }}
                  title="Configure Engineer Profile for DXF title blocks and OBO reports"
                >
                  Profile
                </button>
                {!activeWorkspace && (
                  <button
                    type="button"
                    role="menuitem"
                    className="user-menu-item"
                    disabled={busy}
                    onClick={() => {
                      setUserMenuOpen(false);
                      loadSample().catch(() => {});
                    }}
                  >
                    Load demonstration project
                  </button>
                )}
                {canInstall && (
                  <button
                    type="button"
                    role="menuitem"
                    className="user-menu-item"
                    onClick={() => {
                      setUserMenuOpen(false);
                      promptInstall();
                    }}
                  >
                    Install App
                  </button>
                )}
                {authEnabled && authenticated && (
                  <button
                    type="button"
                    role="menuitem"
                    className="user-menu-item danger"
                    disabled={busy}
                    onClick={() => {
                      setUserMenuOpen(false);
                      handleLogout();
                    }}
                  >
                    Sign Out
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </header>

      {(!isOnline || health === "Backend unavailable") && (
        <div className="offline-banner" role="status" data-testid="offline-banner">
          <div>
            <strong>Offline mode</strong> — viewing locally cached project snapshots
            {offlineSavedAt ? ` (last synced ${formatSavedTimestamp(offlineSavedAt)})` : ""}. Running
            analysis, saving changes, and downloading exports require an active server connection.
          </div>
          <button
            type="button"
            className="secondary mini"
            data-testid="offline-retry-btn"
            disabled={busy}
            onClick={() => refresh()}
          >
            Retry Connection
          </button>
        </div>
      )}

      {isOnline && health !== "Backend unavailable" && reconnectedNotice && (
        <div className="notice" role="status" data-testid="reconnected-banner">
          Connection restored — workspace synced.
        </div>
      )}

      {updateAvailable && (
        <div className="offline-banner" role="status" data-testid="sw-update-banner">
          <div>
            <strong>Update available</strong> — a newer StructFlow shell is ready. Refresh when convenient so active calculations are not interrupted.
          </div>
          <button
            type="button"
            className="secondary mini"
            data-testid="sw-update-refresh-btn"
            onClick={applyUpdate}
          >
            Update available — Refresh
          </button>
        </div>
      )}

      <main>
      {activeWorkspace && (() => {
        const activeModuleId = showModule01
          ? "01"
          : importProject
          ? "02"
          : geometryProject
          ? "03"
          : sizingProject
          ? "04"
          : loadsProject
          ? "05"
          : designProject
          ? "06"
          : cadProject
          ? "07"
          : reportProject
          ? "08"
          : "";
        const activeModuleProject =
          importProject ||
          geometryProject ||
          sizingProject ||
          loadsProject ||
          designProject ||
          cadProject ||
          reportProject ||
          activeLeadProject;
        return (
          <nav className="mod-switcher" aria-label="Module switcher" data-testid="module-switcher">
            {activeModuleProject?.project_id && (
              <span className="proj-id-pill mod-switcher-proj" title={activeModuleProject.project_name || ""}>
                {activeModuleProject.project_id}
              </span>
            )}
            <div className="mod-switcher-list">
              {MODULES.map(([n, t]) => {
                const isAct = activeModuleId === n;
                const canOpen = n === "01" || Boolean(activeModuleProject);
                return (
                  <button
                    key={n}
                    type="button"
                    className={`mod-switch-btn${isAct ? " active" : ""}`}
                    aria-current={isAct ? "page" : undefined}
                    disabled={!canOpen}
                    onClick={() => openModuleForProject(n, activeModuleProject)}
                    title={`Module ${n}: ${t}`}
                  >
                    <span className="mod-switch-num">{n}</span>
                    <span className="mod-switch-lbl">{t}</span>
                  </button>
                );
              })}
            </div>
          </nav>
        );
      })()}
      <ModuleErrorBoundary resetKey={`${activeProjectId}:${showModule01 ? "m01" : importProject ? "m02" : geometryProject ? "m03" : sizingProject ? "m04" : loadsProject ? "m05" : designProject ? "m06" : cadProject ? "m07" : reportProject ? "m08" : "dash"}`} onRecover={() => { setShowModule01(false); setImportProject(null); setGeometryProject(null); setSizingProject(null); setLoadsProject(null); setDesignProject(null); setCadProject(null); setReportProject(null); }}>
      <Suspense fallback={
        <div className="panel suspense-fallback sf-skeleton-stack" role="status" aria-live="polite">
          <span className="sf-visually-hidden">Loading module...</span>
          <span className="sf-skeleton sf-skeleton-line short" aria-hidden="true" />
          <span className="sf-skeleton sf-skeleton-line lg" aria-hidden="true" />
          <div className="sf-skeleton-grid" aria-hidden="true">
            <span className="sf-skeleton sf-skeleton-card" />
            <span className="sf-skeleton sf-skeleton-card" />
          </div>
        </div>
      }>
      {showModule01 ? (
        <ProjectManagement
          projects={projects}
          activeProject={activeLeadProject}
          onSelectProject={(p) => persistActiveProjectId(p.project_id)}
          onDeletedProject={handleDeletedProject}
          onRefreshProjects={refresh}
          onLoadSample={loadSample}
          onCreateProject={createProjectByFields}
          onOpenModule={(modNum, proj) => openModuleForProject(modNum, proj)}
          onClose={() => setShowModule01(false)}
        />
      ) : importProject ? (
        <PdfImporter
          key={importProject.project_id}
          project={importProject}
          onClose={() => setImportProject(null)}
          onOpenGeometry={() => openModuleForProject("03", importProject)}
          onTransferred={async (res) => {
            showNotice(res.notice);
            await refresh();
          }}
        />
      ) : geometryProject ? (
        <GeometryBuilder
          key={geometryProject.project_id}
          project={geometryProject}
          onClose={() => setGeometryProject(null)}
          onUpdated={async () => {
            await refresh();
          }}
        />
      ) : sizingProject ? (
        <MemberSizing
          key={sizingProject.project_id}
          project={sizingProject}
          userRole={authRole || "engineer"}
          onClose={() => setSizingProject(null)}
          onUpdated={async () => {
            await refresh();
          }}
        />
      ) : loadsProject ? (
        <LoadGenerator
          key={loadsProject.project_id}
          project={loadsProject}
          userRole={authRole || "engineer"}
          onClose={() => setLoadsProject(null)}
          onUpdated={async () => {
            await refresh();
          }}
        />
      ) : designProject ? (
        <DesignReview
          key={designProject.project_id}
          project={designProject}
          userRole={authRole || "engineer"}
          onClose={() => setDesignProject(null)}
          onUpdated={async () => {
            await refresh();
          }}
        />
      ) : cadProject ? (
        <CadDrawings
          key={cadProject.project_id}
          project={cadProject}
          onClose={() => setCadProject(null)}
          onUpdated={async () => {
            await refresh();
          }}
        />
      ) : reportProject ? (
        <ReportBuilder
          key={reportProject.project_id}
          project={reportProject}
          onClose={() => setReportProject(null)}
          onUpdated={async () => {
            await refresh();
          }}
        />
      ) : (
        <>
          {showNewForm && (
            <form className="new-proj-form cmd-new-proj" onSubmit={createNewProject}>
              <input
                type="text"
                placeholder="Project name (e.g. E2E Browser Frame)"
                aria-label="Project name"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                required
              />
              <input
                type="text"
                placeholder="Location"
                aria-label="Project location"
                value={newLocation}
                onChange={(e) => setNewLocation(e.target.value)}
              />
              <button type="submit" className="primary" disabled={busy || !newName.trim()}>
                Create Project
              </button>
              <button type="button" className="secondary" onClick={() => setShowNewForm(false)}>
                Cancel
              </button>
            </form>
          )}

          {message && (
            <div
              className={`notice${messageType === "error" ? " error" : ""}`}
              role={messageType === "error" ? "alert" : "status"}
            >
              {message}
            </div>
          )}

          {/* Active Workspace Target switcher & resume bar */}
          <section className="target-card" aria-label="Active workspace target" data-testid="active-target-card">
            {activeLeadProject ? (
              <>
                <div className="target-top">
                  <div className="target-select-col">
                    <label htmlFor="active-project-select">ACTIVE WORKSPACE TARGET</label>
                    <select
                      id="active-project-select"
                      data-testid="active-project-select"
                      className="target-select"
                      aria-label="Active project"
                      value={activeLeadProject.project_id}
                      onChange={(e) => persistActiveProjectId(e.target.value)}
                    >
                      {validProjects.map((p) => (
                        <option key={p.project_id} value={p.project_id}>
                          {p.project_id} — {p.project_name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="target-actions">
                    <button
                      type="button"
                      className="resume-btn"
                      data-testid="resume-btn"
                      disabled={busy}
                      onClick={() => openModuleForProject(resumeModuleId, activeLeadProject)}
                    >
                      Resume {resumeModuleId} {moduleShortName(resumeModuleId)} →
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => action(activeLeadProject.project_id, "validate")}
                    >
                      Validate
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => action(activeLeadProject.project_id, "staad-preview")}
                    >
                      .std Preview
                    </button>
                  </div>
                </div>
                <div className="target-meta">
                  <span>{activeLeadProject.location || "Location n/a"}</span>
                  <span className="proj-zone-pill">Zone {activeZone}</span>
                  <span className="proj-code-pill" title={activeLeadProject.design_code}>{activeLeadProject.design_code}</span>
                  <span>Revisions: {activeLeadProject.revision_count || 0}</span>
                  <span className="source-pill">Analysis: {analysisSourceLabel}</span>
                </div>
                <div className="pipeline-pills" role="list" aria-label="Module pipeline status">
                  {activeStatuses.map((s) => (
                    <div key={s.id} role="listitem">
                      <button
                        type="button"
                        className={`pipe-pill status-${s.status}${s.isNext ? " next" : ""}`}
                        aria-label={`${s.id} ${moduleShortName(s.id)} — ${STATUS_LABELS[s.status]}`}
                        title={`${s.id} ${moduleShortName(s.id)} — ${STATUS_LABELS[s.status]}${s.metric ? ` · ${s.metric}` : ""}`}
                        onClick={() => openModuleForProject(s.id, activeLeadProject)}
                      >
                        {s.id}
                      </button>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <div className="target-empty">
                <label>ACTIVE WORKSPACE TARGET</label>
                <p>
                  No active project. Use <strong>+ New Project</strong> or load the demonstration project
                  from the account menu (top-right).
                </p>
              </div>
            )}
          </section>

          {stdPreview && (
            <section
              className="std-drawer"
              role="region"
              aria-label="STAAD.Pro .std preview"
              ref={stdDrawerRef}
              data-testid="std-drawer"
            >
              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>
                      STAAD .std Preview — {stdPreview.projectId}
                    </strong>
                    <small>
                      {stdPreview.nodes} nodes · {stdPreview.members} members · source{" "}
                      {stdPreview.source}
                    </small>
                  </div>
                  <div className="std-head-actions">
                    <button type="button" className="secondary" onClick={copyStdPreview}>
                      {stdCopied ? "Copied ✓" : "Copy"}
                    </button>
                    <button type="button" className="secondary" onClick={() => setStdPreview(null)}>
                      Close
                    </button>
                  </div>
                </div>
                <div className="std-jump-row">
                  {STD_JUMP_SECTIONS.map(([label]) => {
                    const found = (stdJumpTargets[label] ?? -1) >= 0;
                    return (
                      <button
                        key={label}
                        type="button"
                        className="pdf-chip std-jump-pill"
                        disabled={!found}
                        title={found ? `Jump to ${label}` : `${label} not present in this export`}
                        onClick={() => jumpToStdSection(label)}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
                <pre className="std-pre" ref={stdPreRef} data-testid="std-pre">
                  {stdPreview.text}
                </pre>
              </div>
            </section>
          )}

          <div className="dash-section-head">
            <div>
              <label>WORKSPACE</label>
              <h2>Engineering modules</h2>
            </div>
            <div className="module-filter" role="group" aria-label="Module filter">
              <button
                type="button"
                className={`filter-btn${!needsAttentionOnly ? " active" : ""}`}
                onClick={() => setNeedsAttentionOnly(false)}
              >
                All ({MODULES.length})
              </button>
              <button
                type="button"
                className={`filter-btn${needsAttentionOnly ? " active" : ""}`}
                onClick={() => setNeedsAttentionOnly(true)}
              >
                Needs Attention ({needsAttentionCount})
              </button>
            </div>
          </div>

          <section className="grid module-grid">
            {visibleModules.map(([n, t, d]) => {
              const st = statusById[n] || { status: "locked", metric: "", isNext: false };
              const clickable = n === "01" || Boolean(activeLeadProject);
              return (
                <article
                  key={n}
                  data-testid={`module-card-${n}`}
                  role="button"
                  tabIndex={clickable ? 0 : -1}
                  aria-label={`Open Module ${n} ${t}`}
                  className={`${clickable ? "module-clickable" : ""}${st.isNext ? " module-next" : ""} module-status-${st.status}`}
                  onClick={() => clickable && openModuleForProject(n, activeLeadProject)}
                  onKeyDown={(e) => {
                    if (clickable && (e.key === "Enter" || e.key === " ")) {
                      e.preventDefault();
                      openModuleForProject(n, activeLeadProject);
                    }
                  }}
                >
                  <div className="module-card-top">
                    <i>{n}</i>
                    <span className="module-card-pills">
                      {st.isNext && <span className="next-pill">NEXT</span>}
                      <span className={`status-pill status-${st.status}`}>
                        {STATUS_LABELS[st.status]}
                      </span>
                    </span>
                  </div>
                  <h3>{t}</h3>
                  <p>{d}</p>
                  <div className="module-metric" title={st.metric || ""}>
                    {st.metric || "—"}
                  </div>
                </article>
              );
            })}
          </section>

          <div className="dash-section-head">
            <div>
              <label>PROJECT DATA</label>
              <h2>Recent projects</h2>
            </div>
            <span className="dash-count-pill">{projects.length} project(s)</span>
          </div>

          <section className="projects">
            {projects.length === 0 ? (
              <div className="proj-empty">
                No projects yet. Click <strong>+ New Project</strong> or{" "}
                <strong>Load demonstration project</strong> above to begin.
              </div>
            ) : (
              projects.map((p) => {
                const ph = p.phases_done || {};
                const completedCount = PHASE_KEYS.filter((k) => ph[k]).length;
                return (
                  <article key={p.project_id}>
                    <div className="proj-meta-col">
                      <div className="proj-title-row">
                        <code className="proj-id-pill">{p.project_id}</code>
                        <h3>{p.project_name}</h3>
                        <span className="proj-zone-pill">Zone {p.seismic_zone || 4}</span>
                        <span className="proj-code-pill" title={p.design_code}>{p.design_code}</span>
                      </div>
                      <p className="proj-sub-row">
                        <span>{p.location}</span>
                        <span>·</span>
                        <span>Revisions: {p.revision_count || 0}</span>
                        <span>·</span>
                        <span>
                          Pipeline: {completedCount}/8 phases
                        </span>
                      </p>
                      <div className="proj-phase-bar" title="Completed modules 01 to 08">
                        {PHASE_KEYS.map((k) => (
                          <span key={k} className={ph[k] ? "phase-seg done" : "phase-seg"}>
                            {k}
                          </span>
                        ))}
                      </div>
                    </div>

                    <nav>
                      {p.corrupted ? (
                        <button
                          className="secondary"
                          onClick={() => setShowModule01(true)}
                          title={p.error || "Corrupted project file — manage in Module 01"}
                        >
                          Manage Corrupted in Module 01
                        </button>
                      ) : (
                        <>
                          <button
                            className="secondary pdf-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("02", p)}
                          >
                            Import PDF
                          </button>
                          <button
                            className="secondary geom-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("03", p)}
                          >
                            3D Geometry
                          </button>
                          <button
                            className="secondary sizing-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("04", p)}
                          >
                            Member Sizing
                          </button>
                          <button
                            className="secondary loads-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("05", p)}
                          >
                            NSCP Loads
                          </button>
                          <button
                            className="secondary design-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("06", p)}
                          >
                            Analysis &amp; Design
                          </button>
                          <button
                            className="secondary cad-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("07", p)}
                          >
                            CAD / DXF
                          </button>
                          <button
                            className="secondary report-launch-btn"
                            disabled={busy}
                            onClick={() => openModuleForProject("08", p)}
                          >
                            Reports &amp; BOM
                          </button>
                          <button
                            className="secondary rev-launch-btn"
                            disabled={busy}
                            onClick={() => openRevisions(p)}
                          >
                            Revisions ({p.revision_count || 0})
                          </button>
                          <button
                            className="secondary"
                            disabled={busy}
                            onClick={() => action(p.project_id, "validate")}
                          >
                            Validate
                          </button>
                          <button
                            className="secondary"
                            disabled={busy}
                            onClick={() => action(p.project_id, "staad-preview")}
                          >
                            STAAD preview
                          </button>
                          <button
                            className="secondary"
                            disabled={busy}
                            onClick={() => action(p.project_id, "simulate")}
                          >
                            Simulation status
                          </button>
                        </>
                      )}
                    </nav>
                  </article>
                );
              })
            )}
          </section>

          {revProject && (
            <section className="rev-drawer">
              <div className="geom-panel">
                <div className="geom-panel-head">
                  <div>
                    <strong>
                      Revision Snapshots &amp; History —{" "}
                      {revProject?.project_info?.project_name || "Project"} (
                      {revProject?.project_info?.project_id || revProject?.project_id || ""})
                    </strong>
                    <small>
                      Freeze immutable design milestones (Rev. 0, Rev. 1…) for BOM delta comparison
                      or safe rollback.
                    </small>
                  </div>
                  <button
                    className="secondary"
                    onClick={() => {
                      setConfirmRestoreId("");
                      setRevProject(null);
                    }}
                  >
                    Close
                  </button>
                </div>
                <form className="rev-create-form" onSubmit={saveRevision}>
                  <input
                    type="text"
                    placeholder="Revision label (e.g. Rev. 0 — Initial Permit Submission)"
                    aria-label="Revision label"
                    value={revLabel}
                    onChange={(e) => setRevLabel(e.target.value)}
                    required
                  />
                  <input
                    type="text"
                    placeholder="Optional engineering notes"
                    aria-label="Revision notes"
                    value={revNotes}
                    onChange={(e) => setRevNotes(e.target.value)}
                  />
                  <button type="submit" className="primary" disabled={busy}>
                    Save Revision
                  </button>
                </form>
                {(revProject.revisions || []).length === 0 ? (
                  <div className="loads-empty">
                    No saved revisions yet. Click <strong>Save Revision</strong> above to freeze
                    Rev. 0.
                  </div>
                ) : (
                  <div className="sizing-table-wrap">
                    <table className="sizing-table">
                      <thead>
                        <tr>
                          <th scope="col">ID</th>
                          <th scope="col">Label</th>
                          <th scope="col">Saved</th>
                          <th scope="col">Nodes / Members</th>
                          <th scope="col">Concrete (m³)</th>
                          <th scope="col">Rebar (kg)</th>
                          <th scope="col">Est. Cost (PHP)</th>
                          <th scope="col">Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[...revProject.revisions].reverse().map((r) => (
                          <tr key={r.revision_id}>
                            <td>
                              <strong>{r.revision_id}</strong>
                            </td>
                            <td>
                              {r.label}
                              {r.notes ? (
                                <small className="rev-note-sub">
                                  {r.notes}
                                </small>
                              ) : null}
                            </td>
                            <td>{new Date(r.created_at).toLocaleString()}</td>
                            <td>
                              {r.node_count} / {r.member_count}
                            </td>
                            <td>{Number(r.total_concrete_m3 || 0).toFixed(2)}</td>
                            <td>{Number(r.total_rebar_kg || 0).toLocaleString()}</td>
                            <td>
                              ₱
                              {Number(r.grand_total_cost_php || 0).toLocaleString("en-PH", {
                                minimumFractionDigits: 2,
                                maximumFractionDigits: 2,
                              })}
                            </td>
                            <td>
                              {confirmRestoreId === r.revision_id ? (
                                <div className="rev-confirm-row">
                                  <button
                                    type="button"
                                    className="pdf-chip danger"
                                    disabled={busy}
                                    onClick={() => restoreRevision(r.revision_id)}
                                  >
                                    Confirm Restore
                                  </button>
                                  <button
                                    type="button"
                                    className="pdf-chip"
                                    disabled={busy}
                                    onClick={() => setConfirmRestoreId("")}
                                  >
                                    Cancel
                                  </button>
                                </div>
                              ) : (
                                <button
                                  type="button"
                                  className="pdf-chip"
                                  disabled={busy}
                                  onClick={() => setConfirmRestoreId(r.revision_id)}
                                >
                                  Restore
                                </button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>
          )}
        </>
      )}
      </Suspense>
      </ModuleErrorBoundary>
      </main>

      <footer>
        <span>{disclaimerText}</span>
        {" · "}
        <a
          href="/privacy"
          onClick={(e) => {
            e.preventDefault();
            navigateToPath("/privacy");
          }}
        >
          Privacy Policy
        </a>
        {" · "}
        <a
          href="/terms"
          onClick={(e) => {
            e.preventDefault();
            navigateToPath("/terms");
          }}
        >
          Terms of Service
        </a>
      </footer>
      {showProfileModal && (
        <Suspense fallback={null}>
          <EngineerProfileModal
            open={showProfileModal}
            onClose={() => setShowProfileModal(false)}
          />
        </Suspense>
      )}
      {showVerificationModal && (
        <Suspense fallback={null}>
          <VerificationCenter
            open={showVerificationModal}
            onClose={() => setShowVerificationModal(false)}
            onStatusChange={(s) => {
              if (s?.release_gate) setVerificationGate(s.release_gate);
            }}
          />
        </Suspense>
      )}
    </div>
  );
}
