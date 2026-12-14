const CACHE_PREFIX = "structflow_offline_cache_v1:";
const PROJECT_KEY_PREFIX = `${CACHE_PREFIX}project:`;
const LIST_KEY = `${CACHE_PREFIX}project_list`;
const MAX_STRING_BYTES = 50_000;
export const MAX_PROJECT_JSON_BYTES = 1_500_000;
export const MAX_CACHED_PROJECTS = 3;

function projectKey(projectId) {
  return `${PROJECT_KEY_PREFIX}${String(projectId || "").trim()}`;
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
  const entries = [];
  for (let i = 0; i < window.localStorage.length; i += 1) {
    const k = window.localStorage.key(i);
    if (!k || !k.startsWith(PROJECT_KEY_PREFIX) || k === currentKey) continue;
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
  if (typeof window === "undefined" || !Array.isArray(projects)) return;
  try {
    const payload = {
      projects,
      savedAt: new Date().toISOString(),
    };
    window.localStorage.setItem(LIST_KEY, JSON.stringify(payload));
  } catch {
    // Ignore storage quota / privacy-mode errors
  }
}

export function loadProjectListSnapshot() {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(LIST_KEY);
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
  if (typeof window === "undefined" || !projectId || !fullProject) return false;
  try {
    const light = stripHeavyMedia(fullProject);
    const serialized = JSON.stringify({
      data: light,
      savedAt: new Date().toISOString(),
    });
    if (serialized.length > MAX_PROJECT_JSON_BYTES) {
      return false;
    }
    const key = projectKey(projectId);
    enforceProjectLruCap(key);
    window.localStorage.setItem(key, serialized);
    return true;
  } catch {
    // Ignore storage quota / privacy-mode errors
    return false;
  }
}

export function loadProjectSnapshot(projectId) {
  if (typeof window === "undefined" || !projectId) return null;
  try {
    const raw = window.localStorage.getItem(projectKey(projectId));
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
      if (k && k.startsWith(CACHE_PREFIX)) keys.push(k);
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
