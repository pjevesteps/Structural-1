import React from "react";

export default function LegalPage({ mode, path, onBack, onNavigate }) {
  const isPrivacy = mode === "privacy";
  const isTerms = mode === "terms";

  return (
    <div className="shell">
      <header className="cmd-header">
        <div className="cmd-brand">
          <div className="logo">SF</div>
          <div>
            <div className="cmd-title-row">
              <h1>STRUCTFLOW</h1>
            </div>
            <small>NSCP 2015 · NBCP 302-5 · PNS 49</small>
          </div>
        </div>
        <div className="cmd-actions">
          <button type="button" className={isNotFound ? "secondary" : "primary"} onClick={onBack}>
            Return to Workspace
          </button>
        </div>
      </header>

      <main className="panel" style={{ maxWidth: 820, margin: "24px auto", padding: "24px 28px" }}>
        {isPrivacy && (
          <article>
            <h2 style={{ marginTop: 0 }}>Privacy Policy</h2>
            <p className="muted">Effective Date: December 2026 · StructFlow Structural Engineering Office</p>
            <h3>1. Information We Store</h3>
            <p>
              StructFlow stores only the engineering project data you explicitly create or upload (building geometry,
              structural parameters, architectural PDF/CAD plans, calculation outputs, and optional Engineer Profile
              signatory details) inside your isolated per-user workspace.
            </p>
            <h3>2. Cookies &amp; Local Storage</h3>
            <p>
              We use a single strictly necessary <code>HttpOnly</code>, <code>SameSite=Lax</code> session cookie to keep
              you signed in. Browser <code>localStorage</code> is used solely to cache your active project snapshot for
              offline resilience and is cleared on sign-out. StructFlow does not use third-party advertising cookies or
              cross-site trackers.
            </p>
            <h3>3. Data Retention &amp; Deletion</h3>
            <p>
              You may delete any project or update your Engineer Profile at any time inside the workspace. Deleted
              projects and their generated drawings/reports are removed from server storage.
            </p>
          </article>
        )}

        {isTerms && (
          <article>
            <h2 style={{ marginTop: 0 }}>Terms of Service</h2>
            <p className="muted">Effective Date: December 2026 · StructFlow Structural Engineering Office</p>
            <h3>1. Professional Engineering Responsibility</h3>
            <p>
              StructFlow is a computational structural analysis, reinforced concrete design, and documentation aid
              aligned with NSCP 2015, ACI 318-14, NBCP 302-5, and PNS 49. Outputs do not constitute a signed or sealed
              structural design. A licensed Civil or Structural Engineer of Record remains solely responsible for
              independently verifying all calculations, drawings, bills of materials, and permit submittals prior to
              signing, sealing, or construction.
            </p>
            <h3>2. Acceptable Use &amp; Account Security</h3>
            <p>
              Beta accounts are issued to individual practitioners and must not be shared. You are responsible for
              maintaining the confidentiality of your credentials and for all activity under your account.
            </p>
            <h3>3. Disclaimer of Warranty</h3>
            <p>
              The software is provided &ldquo;as is&rdquo; without warranty of any kind, express or implied. To the
              fullest extent permitted by law, the authors are not liable for any direct, indirect, or consequential
              damages arising from reliance on unverified software output.
            </p>
          </article>
        )}

        {!isPrivacy && !isTerms && (
          <article>
            <h2 style={{ marginTop: 0 }}>404 — Page Not Found</h2>
            <p className="muted">
              No workspace route matches <code>{path || "/"}</code>.
            </p>
            <p>
              Use the button below to return to the StructFlow dashboard, or review our{" "}
              <a
                href="/privacy"
                onClick={(e) => {
                  e.preventDefault();
                  onNavigate("/privacy");
                }}
              >
                Privacy Policy
              </a>{" "}
              and{" "}
              <a
                href="/terms"
                onClick={(e) => {
                  e.preventDefault();
                  onNavigate("/terms");
                }}
              >
                Terms of Service
              </a>
              .
            </p>
            <button type="button" className="primary" onClick={onBack} style={{ marginTop: 8 }}>
              Return to Workspace
            </button>
          </article>
        )}
      </main>

      <footer>
        <nav aria-label="Legal links" style={{ display: "inline-flex", gap: 14, flexWrap: "wrap", justifyContent: "center" }}>
          <a
            href="/"
            onClick={(e) => {
              e.preventDefault();
              onBack();
            }}
          >
            Workspace
          </a>
          <a
            href="/privacy"
            onClick={(e) => {
              e.preventDefault();
              onNavigate("/privacy");
            }}
          >
            Privacy Policy
          </a>
          <a
            href="/terms"
            onClick={(e) => {
              e.preventDefault();
              onNavigate("/terms");
            }}
          >
            Terms of Service
          </a>
        </nav>
      </footer>
    </div>
  );
}
