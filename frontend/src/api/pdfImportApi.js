import { apiUrl, formatApiError } from "../api.js";

/**
 * Low-level JSON fetch helper for Module 02 (PDF / CAD / STAAD Importer).
 * Routes every request through apiUrl() so relative /api/* paths and custom
 * VITE_API_BASE deployments behave identically, preserving AbortSignal support.
 */
export async function pdfImportApiJson(path, options = {}, defaultSignal = null) {
  const url = path.startsWith("http://") || path.startsWith("https://") ? path : apiUrl(path);
  const fetchOpts =
    options && options.signal
      ? options
      : defaultSignal
      ? { ...options, signal: defaultSignal }
      : options;
  const res = await fetch(url, fetchOpts);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(formatApiError(body, `Request failed (${res.status})`));
  }
  return body;
}

export function listPdfImports(projectId, signal = null) {
  return pdfImportApiJson(`/api/projects/${encodeURIComponent(projectId)}/pdf-imports`, {}, signal);
}

export function getPdfImport(projectId, docId, signal = null) {
  return pdfImportApiJson(
    `/api/projects/${encodeURIComponent(projectId)}/pdf-imports/${encodeURIComponent(docId)}`,
    {},
    signal
  );
}

export function deletePdfImport(projectId, docId, signal = null) {
  return pdfImportApiJson(
    `/api/projects/${encodeURIComponent(projectId)}/pdf-imports/${encodeURIComponent(docId)}`,
    { method: "DELETE" },
    signal
  );
}

export function runSmartScan(projectId, docId, pageNumber, payload = {}, signal = null) {
  return pdfImportApiJson(
    `/api/projects/${encodeURIComponent(projectId)}/pdf-imports/${encodeURIComponent(docId)}/pages/${pageNumber}/smart-scan`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    signal
  );
}

export function runPageExtract(projectId, docId, pageNumber, payload = {}, signal = null) {
  return pdfImportApiJson(
    `/api/projects/${encodeURIComponent(projectId)}/pdf-imports/${encodeURIComponent(docId)}/pages/${pageNumber}/extract`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    signal
  );
}

export function transferImportToGeometry(projectId, docId, payload = {}, signal = null) {
  return pdfImportApiJson(
    `/api/projects/${encodeURIComponent(projectId)}/pdf-imports/${encodeURIComponent(docId)}/transfer`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    signal
  );
}
