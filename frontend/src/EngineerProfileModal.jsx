import React, { useEffect, useRef, useState } from "react";
import { apiUrl, formatApiError } from "./api.js";
import { useDialogA11y } from "./utils/useDialogA11y.js";

const EMPTY_PROFILE = {
  full_name: "",
  prc_license_no: "",
  prc_validity: "",
  ptr_no: "",
  ptr_date_issued: "",
  ptr_place_issued: "",
  tin: "",
  firm_name: "",
  office_address: "",
  contact_info: "",
  initials: "",
  signature_image_b64: "",
  firm_logo_b64: "",
  prc_id_image_b64: "",
  ptr_receipt_image_b64: "",
};

const IMAGE_UPLOADS = [
  {
    key: "signature_image_b64",
    label: "E-Signature / Initials Stamp (Cover & Running Footer)",
    maxBytes: 400_000,
    maxLabel: "400 KB",
  },
  {
    key: "firm_logo_b64",
    label: "Firm / Practice Logo (Cover & Top Running Header)",
    maxBytes: 400_000,
    maxLabel: "400 KB",
  },
  {
    key: "prc_id_image_b64",
    label: "PRC License ID Copy (Optional OBO Appendix B Attachment)",
    maxBytes: 650_000,
    maxLabel: "650 KB",
  },
  {
    key: "ptr_receipt_image_b64",
    label: "Current-Year PTR Receipt Copy (Optional OBO Appendix B Attachment)",
    maxBytes: 650_000,
    maxLabel: "650 KB",
  },
];

const PROFILE_FIELDS = [
  { key: "full_name", label: "Full Name", placeholder: "e.g. Engr. Juan Dela Cruz, RCE" },
  { key: "initials", label: "Footer Stamp Initials (auto if blank)", placeholder: "e.g. JDC" },
  { key: "prc_license_no", label: "PRC License No.", placeholder: "e.g. 0123456" },
  { key: "prc_validity", label: "PRC Validity", placeholder: "e.g. 2028-12-31" },
  { key: "ptr_no", label: "PTR No.", placeholder: "e.g. 9876543" },
  { key: "ptr_date_issued", label: "PTR Date Issued", placeholder: "e.g. 2026-01-15" },
  { key: "ptr_place_issued", label: "PTR Place Issued", placeholder: "e.g. Baguio City" },
  { key: "tin", label: "TIN", placeholder: "e.g. 123-456-789-000" },
  { key: "firm_name", label: "Firm / Practice Name", placeholder: "e.g. Dela Cruz Structural Consultancy" },
  { key: "contact_info", label: "Contact Info", placeholder: "e.g. +63 917 000 0000 · engr@firm.ph" },
];

export default function EngineerProfileModal({ open, onClose }) {
  const dialogRef = useRef(null);
  useDialogA11y(open, onClose, dialogRef);
  const [form, setForm] = useState(EMPTY_PROFILE);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedMsg, setSavedMsg] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    const ctrl = new AbortController();
    setLoading(true);
    setSavedMsg("");
    setError("");

    fetch(apiUrl("/api/profile"), { credentials: "include", signal: ctrl.signal })
      .then(async (res) => {
        const body = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(formatApiError(body, `Failed to load profile (${res.status})`));
        return body;
      })
      .then((data) => {
        if (ctrl.signal.aborted) return;
        setForm({ ...EMPTY_PROFILE, ...(data || {}) });
      })
      .catch((err) => {
        if (err?.name === "AbortError" || ctrl.signal.aborted) return;
        setError(err.message || "Failed to load engineer profile.");
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });

    return () => {
      ctrl.abort();
    };
  }, [open]);

  if (!open) return null;

  function updateField(key, value) {
    setForm((prev) => ({ ...prev, [key]: value }));
    if (savedMsg) setSavedMsg("");
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setSaving(true);
    setSavedMsg("");
    setError("");
    try {
      const res = await fetch(apiUrl("/api/profile"), {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(form),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(body, `Failed to save profile (${res.status})`));
      setForm({ ...EMPTY_PROFILE, ...body });
      setSavedMsg("Engineer profile saved.");
    } catch (err) {
      setError(err.message || "Failed to save engineer profile.");
    } finally {
      setSaving(false);
    }
  }

  const disabled = loading || saving;

  return (
    <div
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1000,
        background: "rgba(5, 9, 18, 0.78)",
        backdropFilter: "blur(4px)",
        display: "grid",
        placeItems: "center",
        padding: 16,
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="engineer-profile-title"
        tabIndex={-1}
        className="geom-panel"
        style={{
          width: "100%",
          maxWidth: 620,
          maxHeight: "90vh",
          overflowY: "auto",
          padding: 20,
          border: "1px solid #334155",
          boxShadow: "0 20px 60px rgba(0,0,0,0.65)",
        }}
      >
        <div className="geom-panel-head" style={{ marginBottom: 8 }}>
          <div>
            <h2 id="engineer-profile-title" style={{ margin: 0, fontSize: 15 }}>
              Engineer Profile
            </h2>
            <small style={{ display: "block", color: "#94a3b8", marginTop: 2 }}>
              Auto-fills DXF title blocks and OBO reports when project engineer fields are blank.
            </small>
          </div>
          <button type="button" className="mini-btn" onClick={onClose}>
            Close
          </button>
        </div>

        {loading && (
          <div className="notice sf-skeleton-stack" role="status" aria-live="polite" style={{ marginBottom: 10 }}>
            <span className="sf-visually-hidden">Loading saved engineer profile...</span>
            <span className="sf-skeleton sf-skeleton-line med" aria-hidden="true" />
            <span className="sf-skeleton sf-skeleton-line lg" aria-hidden="true" />
          </div>
        )}
        {error && (
          <div className="pdf-alert error" style={{ marginBottom: 10 }}>
            {error}
          </div>
        )}
        {savedMsg && (
          <div className="notice" style={{ marginBottom: 10 }}>
            {savedMsg}
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: "grid", gap: 10 }}>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
              gap: 10,
            }}
          >
            {PROFILE_FIELDS.map((f) => (
              <label
                key={f.key}
                className="pdf-field-chip"
                style={{ flexDirection: "column", alignItems: "stretch" }}
              >
                <span>{f.label}</span>
                <input
                  type="text"
                  value={form[f.key] || ""}
                  placeholder={f.placeholder}
                  disabled={disabled}
                  maxLength={200}
                  onChange={(e) => updateField(f.key, e.target.value)}
                />
              </label>
            ))}
          </div>

          <label
            className="pdf-field-chip"
            style={{ flexDirection: "column", alignItems: "stretch" }}
          >
            <span>Office Address</span>
            <input
              type="text"
              value={form.office_address || ""}
              placeholder="e.g. 2F Engineering Bldg., Session Rd., Baguio City"
              disabled={disabled}
              maxLength={400}
              onChange={(e) => updateField("office_address", e.target.value)}
            />
          </label>

          <div style={{ display: "grid", gap: 8 }}>
            {IMAGE_UPLOADS.map((slot) => (
              <div
                key={slot.key}
                className="pdf-field-chip"
                style={{ flexDirection: "column", alignItems: "stretch", gap: 6 }}
              >
                <label htmlFor={`ep-upload-${slot.key}`}>{slot.label}</label>
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <input
                    id={`ep-upload-${slot.key}`}
                    aria-label={slot.label}
                    type="file"
                    accept="image/png,image/jpeg"
                    disabled={disabled}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      if (file.size > slot.maxBytes) {
                        setError(`${slot.label} must be under ${slot.maxLabel}.`);
                        return;
                      }
                      const reader = new FileReader();
                      reader.onload = () => {
                        if (typeof reader.result === "string") {
                          updateField(slot.key, reader.result);
                          setError("");
                        }
                      };
                      reader.onerror = () => {
                        setError(`Failed to read ${slot.label} image file.`);
                      };
                      reader.readAsDataURL(file);
                      e.target.value = "";
                    }}
                  />
                  {form[slot.key] && (
                    <>
                      <img
                        src={form[slot.key]}
                        alt={slot.label}
                        style={{
                          height: 36,
                          maxWidth: 140,
                          objectFit: "contain",
                          background: "#ffffff",
                          border: "1px solid #cbd5e1",
                          borderRadius: 4,
                          padding: 2,
                        }}
                      />
                      <button
                        type="button"
                        className="mini-btn"
                        disabled={disabled}
                        onClick={() => updateField(slot.key, "")}
                      >
                        Clear
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 6 }}>
            <button type="button" className="secondary" disabled={saving} onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="primary" disabled={disabled}>
              {saving ? "Saving..." : "Save Profile"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
