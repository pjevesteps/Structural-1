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
  const totalBenchmarks = latest?.total_count ?? data?.min_required ?? 18;
  const categories = ["ALL", ...Array.from(new Set(benchmarks.map((b) => b.category)))];
  const filteredBenchmarks =
    filterCat === "ALL" ? benchmarks : benchmarks.filter((b) => b.category === filterCat);

  return (
    <div
      className="vv-backdrop"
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
        className={`panel vv-dialog ${isVerified ? "is-verified" : "is-unverified"}`}
      >
        <div className="vv-head">
          <div>
            <h2 id="vv-center-title" className="vv-title">
              Engineering Verification &amp; Validation (V&amp;V) Center
            </h2>
            <small className="text-muted-note">
              Independent closed-form analytical benchmarks, tolerances, release gate enforcement &amp; audit history
            </small>
          </div>
          <div className="vv-actions">
            <button type="button" className="primary" onClick={runSuiteNow} disabled={running || loading}>
              {running ? `Running ${totalBenchmarks} Benchmarks...` : "Run V&V Suite Now"}
            </button>
            <a
              href={apiUrl("/api/verification/report/pdf")}
              target="_blank"
              rel="noreferrer"
              className="secondary vv-cert-link"
            >
              Download V&amp;V Certificate PDF
            </a>
            <button type="button" className="secondary" onClick={onClose}>
              Close
            </button>
          </div>
        </div>

        {error && (
          <div className="pdf-alert error vv-error-alert" role="alert">
            {error}
          </div>
        )}

        {/* Release Gate Banner */}
        <div className={`vv-gate-banner ${isVerified ? "is-verified" : "is-unverified"}`}>
          <div>
            <div className={`vv-gate-title ${isVerified ? "pass" : "fail"}`}>
              {isVerified
                ? "RELEASE GATE: VERIFIED RELEASE"
                : "RELEASE GATE: UNVERIFIED BUILD (DO NOT REPRESENT AS VERIFIED)"}
            </div>
            <div className="vv-gate-reason">
              {data?.gate_reason || "Loading verification gate status..."}
            </div>
          </div>
          {latest && (
            <div className="vv-gate-meta">
              Run <b>{latest.run_id}</b> · v{latest.app_version} · Commit <code>{latest.git_commit || "unknown"}</code>
              <br />
              Suite v{latest.suite_version || "1.1.0"} · Python {latest.python_version || "3.x"} ·{" "}
              {new Date(latest.timestamp).toLocaleString()} ({latest.duration_ms} ms)
            </div>
          )}
        </div>

        {/* KPI Cards */}
        <div className="vv-kpi-grid">
          <div className="geom-panel vv-kpi-card">
            <small className="text-muted-note">Benchmarks Passed</small>
            <div className={`vv-kpi-val ${isVerified ? "pass" : ""}`}>
              {latest ? `${latest.passed_count} / ${latest.total_count}` : `0 / ${totalBenchmarks}`}
            </div>
          </div>
          <div className="geom-panel vv-kpi-card">
            <small className="text-muted-note">Failed Checks</small>
            <div className={`vv-kpi-val ${latest && latest.failed_count > 0 ? "fail" : "pass"}`}>
              {latest ? latest.failed_count : "—"}
            </div>
          </div>
          <div className="geom-panel vv-kpi-card">
            <small className="text-muted-note">Max Analytical Error</small>
            <div className="vv-kpi-val">
              {latest ? `${Number(latest.max_numeric_error_pct ?? 0).toFixed(3)}%` : "—"}
            </div>
          </div>
          <div className="geom-panel vv-kpi-card">
            <small className="text-muted-note">Recorded Runs</small>
            <div className="vv-kpi-val">{(data?.history || []).length}</div>
          </div>
          <div className="geom-panel vv-kpi-card">
            <small className="text-muted-note">Audit Hash Chain</small>
            <div
              className={`vv-kpi-val compact ${auditInfo ? (auditInfo.valid ? "pass" : "fail") : "muted"}`}
              title={auditInfo?.reason || ""}
            >
              {auditInfo ? (auditInfo.valid ? `INTACT (${auditInfo.entries_checked})` : "TAMPERED") : "—"}
            </div>
          </div>
        </div>

        {/* Category Filter Pills */}
        {benchmarks.length > 0 && (
          <div className="vv-cat-bar">
            {categories.map((cat) => (
              <button
                key={cat}
                type="button"
                aria-pressed={filterCat === cat}
                className={`pdf-chip${filterCat === cat ? " active" : ""}`}
                onClick={() => setFilterCat(cat)}
              >
                {cat}
              </button>
            ))}
          </div>
        )}

        {/* Benchmark Evidence Table */}
        {latest ? (
          <div className="sizing-table-wrap vv-table-mb">
            <table className="sizing-table">
              <thead>
                <tr>
                  <th scope="col">ID</th>
                  <th scope="col">Category &amp; Benchmark Evidence</th>
                  <th scope="col">Code / Reference</th>
                  <th scope="col" className="vv-cell-num">Target</th>
                  <th scope="col" className="vv-cell-num">Computed</th>
                  <th scope="col" className="vv-cell-num">Error / Tol</th>
                  <th scope="col" className="vv-cell-center">Status</th>
                </tr>
              </thead>
              <tbody>
                {filteredBenchmarks.map((b) => (
                  <tr key={b.benchmark_id}>
                    <td>
                      <strong>{b.benchmark_id}</strong>
                    </td>
                    <td>
                      <div className="vv-bench-title">
                        {b.category}: {b.title}
                      </div>
                      <small className="text-muted-note">{b.notes}</small>
                    </td>
                    <td>{b.code_ref}</td>
                    <td className="vv-cell-num">
                      {b.analytical_target} {b.unit}
                    </td>
                    <td className="vv-cell-num">
                      {b.computed_value} {b.unit}
                    </td>
                    <td className="vv-cell-num">
                      {Number(b.error_pct).toFixed(2)}% / ±{b.tolerance_pct}%
                    </td>
                    <td className="vv-cell-center">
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
          <div className="geom-panel vv-empty">
            <p className="vv-empty-copy">
              No verification run has been recorded in this workspace yet.
            </p>
            <button type="button" className="secondary" onClick={runSuiteNow} disabled={running}>
              {running ? "Running Benchmarks..." : `Execute Full ${totalBenchmarks}-Benchmark V&V Suite`}
            </button>
          </div>
        )}

        {/* Verification History */}
        {(data?.history || []).length > 0 && (
          <div>
            <h3 className="vv-hist-title">Verification Run History (Last 25)</h3>
            <div className="sizing-table-wrap">
              <table className="sizing-table">
                <thead>
                  <tr>
                    <th scope="col">Run ID</th>
                    <th scope="col">Timestamp</th>
                    <th scope="col">Version</th>
                    <th scope="col">Passed</th>
                    <th scope="col">Max Err %</th>
                    <th scope="col">Duration</th>
                    <th scope="col" className="vv-cell-center">Release Gate</th>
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
                      <td className="vv-cell-center">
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
