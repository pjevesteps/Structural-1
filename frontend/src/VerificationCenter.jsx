import React, { useEffect, useRef, useState } from "react";
import { apiUrl, formatApiError } from "./api.js";
import { useDialogA11y } from "./utils/useDialogA11y.js";

export default function VerificationCenter({ open, onClose, onStatusChange }) {
  const dialogRef = useRef(null);
  useDialogA11y(open, onClose, dialogRef);
  const [data, setData] = useState(null);
  const [auditInfo, setAuditInfo] = useState(null);
  const [loading, setLoading] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [filterCat, setFilterCat] = useState("ALL");

  async function fetchStatus(signal) {
    setLoading(true);
    setError("");
    try {
      const [res, auditRes] = await Promise.all([
        fetch(apiUrl("/api/verification/status"), { credentials: "include", signal }),
        fetch(apiUrl("/api/verification/audit-integrity"), { credentials: "include", signal }).catch(() => null),
      ]);
      if (!res.ok) {
        const errBody = await res.json().catch(() => null);
        throw new Error(formatApiError(errBody, `HTTP ${res.status}`));
      }
      const json = await res.json();
      if (signal?.aborted) return;
      setData(json);
      if (auditRes && auditRes.ok) {
        const auditJson = await auditRes.json();
        if (!signal?.aborted) setAuditInfo(auditJson);
      }
      if (!signal?.aborted && onStatusChange) onStatusChange(json);
    } catch (err) {
      if (err?.name === "AbortError" || signal?.aborted) return;
      setError(err.message || "Failed to load verification status.");
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }

  async function runSuiteNow() {
    setRunning(true);
    setError("");
    try {
      const res = await fetch(apiUrl("/api/verification/run"), {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => null);
        throw new Error(formatApiError(errBody, `HTTP ${res.status}`));
      }
      const json = await res.json();
      setData(json);
      if (onStatusChange) onStatusChange(json);
    } catch (err) {
      setError(err.message || "Failed to execute verification suite.");
    } finally {
      setRunning(false);
    }
  }

  useEffect(() => {
    if (!open) return undefined;
    const ctrl = new AbortController();
    fetchStatus(ctrl.signal);
    return () => {
      ctrl.abort();
    };
  }, [open]);

  if (!open) return null;

  const latest = data?.latest_run || null;
  const isVerified = data?.release_gate === "VERIFIED_RELEASE";
  const benchmarks = latest?.benchmarks || [];
  const categories = ["ALL", ...Array.from(new Set(benchmarks.map((b) => b.category)))];
  const filteredBenchmarks =
    filterCat === "ALL" ? benchmarks : benchmarks.filter((b) => b.category === filterCat);

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1200,
        background: "rgba(2, 6, 23, 0.78)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 20,
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="vv-center-title"
        tabIndex={-1}
        className="panel"
        style={{
          width: "min(1140px, 96vw)",
          maxHeight: "90vh",
          overflowY: "auto",
          padding: 20,
          background: "#0b1220",
          border: `1px solid ${isVerified ? "#10b981" : "#f59e0b"}`,
          boxShadow: "0 20px 50px rgba(0,0,0,0.75)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-start",
            gap: 12,
            flexWrap: "wrap",
            marginBottom: 14,
          }}
        >
          <div>
            <h2 id="vv-center-title" style={{ margin: 0, fontSize: 18 }}>
              Engineering Verification &amp; Validation (V&amp;V) Center
            </h2>
            <small style={{ color: "#94a3b8" }}>
              Independent closed-form analytical benchmarks, tolerances, release gate enforcement &amp; audit history
            </small>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="primary" onClick={runSuiteNow} disabled={running || loading}>
              {running ? "Running 15 Benchmarks..." : "Run V&V Suite Now"}
            </button>
            <a
              href={apiUrl("/api/verification/report/pdf")}
              target="_blank"
              rel="noreferrer"
              className="secondary"
              style={{
                display: "inline-flex",
                alignItems: "center",
                padding: "7px 12px",
                borderRadius: 6,
                textDecoration: "none",
                fontSize: 13,
                border: "1px solid #334155",
                color: "#e2e8f0",
              }}
            >
              Download V&amp;V Certificate PDF
            </a>
            <button type="button" className="secondary" onClick={onClose}>
              Close
            </button>
          </div>
        </div>

        {error && (
          <div className="pdf-alert error" role="alert" style={{ marginBottom: 12 }}>
            {error}
          </div>
        )}

        {/* Release Gate Banner */}
        <div
          style={{
            padding: "12px 14px",
            borderRadius: 8,
            marginBottom: 14,
            background: isVerified ? "rgba(6, 95, 70, 0.28)" : "rgba(153, 27, 27, 0.25)",
            border: `1px solid ${isVerified ? "#10b981" : "#ef4444"}`,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div>
            <div style={{ fontWeight: 700, fontSize: 14, color: isVerified ? "#34d399" : "#fca5a5" }}>
              {isVerified
                ? "RELEASE GATE: VERIFIED RELEASE"
                : "RELEASE GATE: UNVERIFIED BUILD (DO NOT REPRESENT AS VERIFIED)"}
            </div>
            <div style={{ fontSize: 12, color: "#cbd5e1", marginTop: 2 }}>
              {data?.gate_reason || "Loading verification gate status..."}
            </div>
          </div>
          {latest && (
            <div style={{ fontSize: 12, color: "#94a3b8", textAlign: "right" }}>
              Run <b>{latest.run_id}</b> · v{latest.app_version} · Commit <code>{latest.git_commit || "unknown"}</code>
              <br />
              Suite v{latest.suite_version || "1.1.0"} · Python {latest.python_version || "3.x"} ·{" "}
              {new Date(latest.timestamp).toLocaleString()} ({latest.duration_ms} ms)
            </div>
          )}
        </div>

        {/* KPI Cards */}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))",
            gap: 10,
            marginBottom: 14,
          }}
        >
          <div className="geom-panel" style={{ padding: 12 }}>
            <small style={{ color: "#94a3b8" }}>Benchmarks Passed</small>
            <div style={{ fontSize: 20, fontWeight: 700, color: isVerified ? "#34d399" : "#f8fafc" }}>
              {latest ? `${latest.passed_count} / ${latest.total_count}` : `0 / ${data?.min_required ?? 15}`}
            </div>
          </div>
          <div className="geom-panel" style={{ padding: 12 }}>
            <small style={{ color: "#94a3b8" }}>Failed Checks</small>
            <div
              style={{
                fontSize: 20,
                fontWeight: 700,
                color: latest && latest.failed_count > 0 ? "#f87171" : "#34d399",
              }}
            >
              {latest ? latest.failed_count : "—"}
            </div>
          </div>
          <div className="geom-panel" style={{ padding: 12 }}>
            <small style={{ color: "#94a3b8" }}>Max Analytical Error</small>
            <div style={{ fontSize: 20, fontWeight: 700 }}>
              {latest ? `${Number(latest.max_numeric_error_pct ?? 0).toFixed(3)}%` : "—"}
            </div>
          </div>
          <div className="geom-panel" style={{ padding: 12 }}>
            <small style={{ color: "#94a3b8" }}>Recorded Runs</small>
            <div style={{ fontSize: 20, fontWeight: 700 }}>{(data?.history || []).length}</div>
          </div>
          <div className="geom-panel" style={{ padding: 12 }}>
            <small style={{ color: "#94a3b8" }}>Audit Hash Chain</small>
            <div
              style={{
                fontSize: 16,
                fontWeight: 700,
                color: auditInfo ? (auditInfo.valid ? "#34d399" : "#f87171") : "#94a3b8",
                marginTop: 2,
              }}
              title={auditInfo?.reason || ""}
            >
              {auditInfo ? (auditInfo.valid ? `INTACT (${auditInfo.entries_checked})` : "TAMPERED") : "—"}
            </div>
          </div>
        </div>

        {/* Category Filter Pills */}
        {benchmarks.length > 0 && (
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
            {categories.map((cat) => (
              <button
                key={cat}
                type="button"
                className={`pdf-chip${filterCat === cat ? " active" : ""}`}
                style={{ padding: "4px 10px", fontSize: 12 }}
                onClick={() => setFilterCat(cat)}
              >
                {cat}
              </button>
            ))}
          </div>
        )}

        {/* Benchmark Evidence Table */}
        {latest ? (
          <div className="sizing-table-wrap" style={{ marginBottom: 16 }}>
            <table className="sizing-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Category &amp; Benchmark Evidence</th>
                  <th>Code / Reference</th>
                  <th style={{ textAlign: "right" }}>Target</th>
                  <th style={{ textAlign: "right" }}>Computed</th>
                  <th style={{ textAlign: "right" }}>Error / Tol</th>
                  <th style={{ textAlign: "center" }}>Status</th>
                </tr>
              </thead>
              <tbody>
                {filteredBenchmarks.map((b) => (
                  <tr key={b.benchmark_id}>
                    <td>
                      <strong>{b.benchmark_id}</strong>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600 }}>
                        {b.category}: {b.title}
                      </div>
                      <small style={{ color: "#94a3b8" }}>{b.notes}</small>
                    </td>
                    <td>{b.code_ref}</td>
                    <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                      {b.analytical_target} {b.unit}
                    </td>
                    <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                      {b.computed_value} {b.unit}
                    </td>
                    <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                      {Number(b.error_pct).toFixed(2)}% / ±{b.tolerance_pct}%
                    </td>
                    <td style={{ textAlign: "center" }}>
                      <span className={`design-status-pill ${b.status === "PASS" ? "pass" : "fail"}`}>
                        {b.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="geom-panel" style={{ padding: 20, textAlign: "center", marginBottom: 16 }}>
            <p style={{ margin: "0 0 10px", color: "#cbd5e1" }}>
              No verification run has been recorded in this workspace yet.
            </p>
            <button type="button" className="secondary" onClick={runSuiteNow} disabled={running}>
              {running ? "Running Benchmarks..." : "Execute Full 15-Benchmark V&V Suite"}
            </button>
          </div>
        )}

        {/* Verification History */}
        {(data?.history || []).length > 0 && (
          <div>
            <h3 style={{ margin: "0 0 8px", fontSize: 14 }}>Verification Run History (Last 25)</h3>
            <div className="sizing-table-wrap">
              <table className="sizing-table">
                <thead>
                  <tr>
                    <th>Run ID</th>
                    <th>Timestamp</th>
                    <th>Version</th>
                    <th>Passed</th>
                    <th>Max Err %</th>
                    <th>Duration</th>
                    <th style={{ textAlign: "center" }}>Release Gate</th>
                  </tr>
                </thead>
                <tbody>
                  {data.history.map((h) => (
                    <tr key={h.run_id}>
                      <td>
                        <strong>{h.run_id}</strong>
                      </td>
                      <td>{new Date(h.timestamp).toLocaleString()}</td>
                      <td>v{h.app_version}</td>
                      <td>
                        {h.passed_count} / {h.total_count}
                      </td>
                      <td>{Number(h.max_numeric_error_pct || 0).toFixed(3)}%</td>
                      <td>{h.duration_ms} ms</td>
                      <td style={{ textAlign: "center" }}>
                        <span
                          className={`design-status-pill ${
                            h.release_gate === "VERIFIED_RELEASE" ? "pass" : "fail"
                          }`}
                        >
                          {h.release_gate}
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
    </div>
  );
}
