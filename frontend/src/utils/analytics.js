/**
 * Privacy-aware, opt-in analytics initializer (Plausible / Umami compatible).
 * Strictly disabled in development, on localhost/loopback hosts, when Do-Not-Track
 * is enabled, or when VITE_ANALYTICS_URL / VITE_ANALYTICS_SITE_ID are unset.
 */
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0"]);

export function isLocalAnalyticsExcluded(hostname) {
  const host = String(hostname || "").trim().toLowerCase();
  return !host || LOCAL_HOSTS.has(host) || host.endsWith(".local");
}

export function initAnalytics() {
  if (!import.meta.env.PROD) return false;
  if (typeof window === "undefined" || typeof document === "undefined") return false;
  if (isLocalAnalyticsExcluded(window.location?.hostname)) return false;

  const dnt =
    navigator.doNotTrack === "1" ||
    window.doNotTrack === "1" ||
    navigator.msDoNotTrack === "1";
  if (dnt) return false;

  const scriptUrl = String(import.meta.env.VITE_ANALYTICS_URL || "").trim();
  const siteId = String(import.meta.env.VITE_ANALYTICS_SITE_ID || "").trim();
  if (!scriptUrl || !siteId) return false;

  if (document.querySelector('script[data-structflow-analytics="true"]')) {
    return true;
  }

  const script = document.createElement("script");
  script.defer = true;
  script.src = scriptUrl;
  script.dataset.structflowAnalytics = "true";
  if (scriptUrl.includes("plausible")) {
    script.dataset.domain = siteId;
  } else {
    script.dataset.websiteId = siteId;
  }
  document.head.appendChild(script);
  return true;
}
