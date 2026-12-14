// In production single-container builds, API_BASE defaults to "" (same-origin relative /api/...).
// In local Vite dev, vite.config.js proxies /api -> http://127.0.0.1:8000 seamlessly.
export const API_BASE = (import.meta.env.VITE_API_BASE ?? "").replace(/\/+$/, "");

export function apiUrl(path) {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE}${normalized}`;
}

let _fetchWrapped = false;

/**
 * Wrap window.fetch once so every /api/* call automatically includes HttpOnly cookies
 * (credentials: "include"), broadcasts online/offline connectivity transitions,
 * and triggers a clean session-expired event on HTTP 401.
 */
export function installApiFetchDefaults() {
  if (_fetchWrapped || typeof window === "undefined" || typeof window.fetch !== "function") {
    return;
  }
  _fetchWrapped = true;
  const nativeFetch = window.fetch.bind(window);

  window.fetch = async (input, init) => {
    const urlStr = typeof input === "string" ? input : input?.url || "";
    const isApiCall =
      urlStr.startsWith("/api/") ||
      urlStr === "/api" ||
      (API_BASE && urlStr.startsWith(`${API_BASE}/api`));

    const nextInit = isApiCall
      ? { credentials: "include", ...(init || {}) }
      : init;

    let res;
    try {
      res = await nativeFetch(input, nextInit);
    } catch (err) {
      if (isApiCall && err?.name !== "AbortError") {
        window.dispatchEvent(new CustomEvent("sao:network-offline"));
      }
      throw err;
    }

    if (isApiCall) {
      window.dispatchEvent(new CustomEvent("sao:network-online"));
    }

    if (
      isApiCall &&
      res.status === 401 &&
      !urlStr.includes("/api/auth/login") &&
      !urlStr.includes("/api/auth/me")
    ) {
      window.dispatchEvent(new CustomEvent("sao:unauthorized"));
    }
    return res;
  };
}

export function formatApiError(body, fallback = "Request failed") {
  if (!body) return fallback;
  if (typeof body.detail === "string" && body.detail.trim()) return body.detail;
  if (Array.isArray(body.detail) && body.detail.length > 0) {
    return body.detail
      .map((item) => {
        if (typeof item === "string") return item;
        const loc = Array.isArray(item?.loc) ? item.loc.slice(1).join(".") : "";
        return loc ? `${loc}: ${item?.msg || "Invalid value"}` : (item?.msg || JSON.stringify(item));
      })
      .join("; ");
  }
  return body.message || fallback;
}

function createTimedSignal(externalSignal, timeoutMs) {
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const timerId =
    typeof timeoutMs === "number" && timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : null;

  return {
    signal: controller.signal,
    didTimeout: () => timedOut,
    wasCanceled: () => Boolean(externalSignal?.aborted) && !timedOut,
    cleanup: () => {
      if (timerId !== null) clearTimeout(timerId);
      if (externalSignal) externalSignal.removeEventListener("abort", onExternalAbort);
    },
  };
}

function normalizeFetchFailure(err, guard) {
  if (err?.name === "AbortError") {
    if (guard.didTimeout()) {
      return new Error("Request timed out — check your connection and retry.");
    }
    return new Error("Request canceled.");
  }
  if (err?.name === "TypeError") {
    return new Error("Offline or server unreachable — showing last synced data where available.");
  }
  return err;
}

export async function apiJson(path, options = {}) {
  const { timeoutMs = 90000, signal: externalSignal, ...fetchOptions } = options || {};
  const guard = createTimedSignal(externalSignal, timeoutMs);
  let res;
  try {
    res = await fetch(apiUrl(path), { ...fetchOptions, signal: guard.signal });
  } catch (err) {
    throw normalizeFetchFailure(err, guard);
  } finally {
    guard.cleanup();
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(formatApiError(body, `Request failed (${res.status})`));
  }
  return body;
}

export async function apiDownload(path, fallbackFilename = "download", options = {}) {
  const { timeoutMs = 120000, signal: externalSignal, ...fetchOptions } = options || {};
  const guard = createTimedSignal(externalSignal, timeoutMs);
  let res;
  try {
    res = await fetch(apiUrl(path), { ...fetchOptions, signal: guard.signal });
  } catch (err) {
    throw normalizeFetchFailure(err, guard);
  } finally {
    guard.cleanup();
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(formatApiError(body, `Download failed (${res.status})`));
  }
  const blob = await res.blob();
  const cd = res.headers.get("content-disposition") || "";
  const m = cd.match(/filename="?([^";]+)"?/i);
  const filename = (m && m[1]) || fallbackFilename;
  const url = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
