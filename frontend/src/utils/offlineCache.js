const BASE_PREFIX = "structflow_offline:";
const LEGACY_PREFIX = "structflow_offline_cache_v1:";
const MAX_STRING_BYTES = 50_000;
export const MAX_PROJECT_JSON_BYTES = 1_500_000;
export const MAX_CACHED_PROJECTS = 3;

let activeScope = "anonymous";

function normalizeUser(username) {
  const clean = String(username || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]/g, "");
  return clean || "";
}

function scopePrefix() {
  return activeScope ? `${BASE_PREFIX}${activeScope}:` : "";
}

function listKey() {
  const prefix = scopePrefix();
  return prefix ? `${prefix}project_list` : "";
}

function projectKeyPrefix() {
  const prefix = scopePrefix();
  return prefix ? `${prefix}project:` : "";
}

function projectKey(projectId) {
  const prefix = projectKeyPrefix();
  const cleanId = String(projectId || "").trim();
  return prefix && cleanId ? `${prefix}${cleanId}` : "";
}

export function getOfflineCacheScope() {
  return activeScope;
}

/**
 * Scope offline snapshots to the authenticated user (or "anonymous" when auth is disabled)
 * and immediately purge legacy or foreign-user snapshots from localStorage.
 */
export function setOfflineCacheUser(username, authEnabled) {
  const clean = normalizeUser(username);
  activeScope = authEnabled ? (clean || null) : "anonymous";
  if (typeof window === "undefined") return;
  const keepPrefix = scopePrefix();
  try {
    const keysToDelete = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const k = window.localStorage.key(i);
      if (!k) continue;
      if (k.startsWith(LEGACY_PREFIX)) {
        keysToDelete.push(k);
        continue;
      }
      if (k.startsWith(BASE_PREFIX) && (!keepPrefix || !k.startsWith(keepPrefix))) {
        keysToDelete.push(k);
      }
    }
    for (const k of keysToDelete) {
      window.localStorage.removeItem(k);
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

function stripHeavyMedia(value) {
  if (value == null || typeof value !== "object") return value;
  if (Array.isArray(value)) {
    return value.map((item) => stripHeavyMedia(item));
  }
  const out = {};
  for (const [k, v] of Object.entries(value)) {
    if (k === "pinned_views") {
      continue;
    }
    if (typeof v === "string" && v.startsWith("data:") && v.length > MAX_STRING_BYTES) {
      continue;
    }
    out[k] = typeof v === "object" && v !== null ? stripHeavyMedia(v) : v;
  }
  return out;
}

function enforceProjectLruCap(currentKey) {
  const keyPrefix = projectKeyPrefix();
  if (!keyPrefix) return;
  const entries = [];
  for (let i = 0; i < window.localStorage.length; i += 1) {
    const k = window.localStorage.key(i);
    if (!k || !k.startsWith(keyPrefix) || k === currentKey) continue;
    let savedMs = 0;
    try {
      const parsed = JSON.parse(window.localStorage.getItem(k) || "{}");
      const t = Date.parse(parsed?.savedAt || "");
      savedMs = Number.isNaN(t) ? 0 : t;
    } catch {
      savedMs = 0;
    }
    entries.push({ key: k, savedMs });
  }
  entries.sort((a, b) => a.savedMs - b.savedMs);
  while (entries.length >= MAX_CACHED_PROJECTS) {
    const oldest = entries.shift();
    if (oldest) {
      window.localStorage.removeItem(oldest.key);
    }
  }
}

export function saveProjectListSnapshot(projects) {
  const key = listKey();
  if (typeof window === "undefined" || !key || !Array.isArray(projects)) return false;
  try {
    const payload = {
      projects,
      savedAt: new Date().toISOString(),
    };
    window.localStorage.setItem(key, JSON.stringify(payload));
    return true;
  } catch {
    return false;
  }
}

export function loadProjectListSnapshot() {
  const key = listKey();
  if (typeof window === "undefined" || !key) return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed?.projects)) return null;
    return {
      projects: parsed.projects,
      savedAt: parsed.savedAt || "",
    };
  } catch {
    return null;
  }
}

export function saveProjectSnapshot(projectId, fullProject) {
  const key = projectKey(projectId);
  if (typeof window === "undefined" || !key || !fullProject) return false;
  try {
    const light = stripHeavyMedia(fullProject);
    const serialized = JSON.stringify({
      data: light,
      savedAt: new Date().toISOString(),
    });
    if (serialized.length > MAX_PROJECT_JSON_BYTES) {
      return false;
    }
    enforceProjectLruCap(key);
    window.localStorage.setItem(key, serialized);
    return true;
  } catch {
    return false;
  }
}

export function loadProjectSnapshot(projectId) {
  const key = projectKey(projectId);
  if (typeof window === "undefined" || !key) return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed?.data) return null;
    return {
      data: parsed.data,
      savedAt: parsed.savedAt || "",
    };
  } catch {
    return null;
  }
}

export function clearOfflineCache() {
  if (typeof window === "undefined") return;
  try {
    const keys = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const k = window.localStorage.key(i);
      if (k && (k.startsWith(BASE_PREFIX) || k.startsWith(LEGACY_PREFIX))) {
        keys.push(k);
      }
    }
    for (const k of keys) {
      window.localStorage.removeItem(k);
    }
  } catch {
    // Ignore storage errors
  }
}

export function formatSavedTimestamp(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
