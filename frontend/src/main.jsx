import React from "react";
import { createRoot } from "react-dom/client";
import { installApiFetchDefaults } from "./api.js";
import { registerServiceWorker } from "./utils/pwa.js";
import { initAnalytics } from "./utils/analytics.js";
import App from "./App.jsx";
import "./style.css";

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  render() {
    if (this.state.hasError) {
      return (
        <main className="shell" style={{ paddingTop: 48 }}>
          <div className="pdf-alert error" role="alert">
            <strong>Unexpected application error</strong>
            <div style={{ marginTop: 6 }}>
              {this.state.error?.message || "A rendering error occurred in StructFlow."}
            </div>
            <button
              type="button"
              className="primary"
              style={{ marginTop: 12 }}
              onClick={() => window.location.reload()}
            >
              Reload Workspace
            </button>
          </div>
        </main>
      );
    }
    return this.props.children;
  }
}

installApiFetchDefaults();
registerServiceWorker();
initAnalytics();
createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </React.StrictMode>
);
