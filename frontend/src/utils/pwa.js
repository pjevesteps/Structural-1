import { useCallback, useEffect, useState } from "react";

let waitingWorker = null;
let applyingUpdate = false;
let controllerChanged = false;
let passiveControllerListenerBound = false;
const swUpdateListeners = new Set();

function getSwUpdateState() {
  return {
    updateAvailable: Boolean(waitingWorker) || controllerChanged,
    controllerChanged,
  };
}

function notifySwUpdate(worker) {
  waitingWorker = worker || null;
  const nextState = getSwUpdateState();
  for (const listener of swUpdateListeners) {
    listener(nextState);
  }
}

function bindPassiveControllerChangeListener() {
  if (passiveControllerListenerBound) return;
  if (typeof window === "undefined" || !("serviceWorker" in navigator)) return;
  passiveControllerListenerBound = true;

  let hadController = Boolean(navigator.serviceWorker.controller);
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!hadController) {
      hadController = true;
      return;
    }
    if (applyingUpdate) return;
    controllerChanged = true;
    notifySwUpdate(null);
  });
}

/**
 * Registers the production service worker after initial page load without
 * forcing immediate clients.claim()/skipWaiting() mid-calculation.
 * Skipped during Vite dev/HMR so local development stays unaffected.
 */
export function registerServiceWorker() {
  if (!import.meta.env.PROD) return;
  if (typeof window === "undefined" || !("serviceWorker" in navigator)) return;

  bindPassiveControllerChangeListener();

  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/sw.js")
      .then((reg) => {
        if (reg.waiting && navigator.serviceWorker.controller) {
          notifySwUpdate(reg.waiting);
        }
        reg.addEventListener("updatefound", () => {
          const installing = reg.installing;
          if (!installing) return;
          installing.addEventListener("statechange", () => {
            if (installing.state === "installed" && navigator.serviceWorker.controller) {
              notifySwUpdate(reg.waiting || installing);
            }
          });
        });
      })
      .catch(() => {
        // Ignore registration failures in restricted/private browsing contexts
      });
  });
}

/**
 * Subscribes to waiting service worker updates and triggers a user-initiated refresh.
 */
export function useSwUpdate() {
  const [swState, setSwState] = useState(getSwUpdateState);

  useEffect(() => {
    bindPassiveControllerChangeListener();
    swUpdateListeners.add(setSwState);
    setSwState(getSwUpdateState());

    return () => {
      swUpdateListeners.delete(setSwState);
    };
  }, []);

  const applyUpdate = useCallback(() => {
    if (!waitingWorker || typeof window === "undefined" || !("serviceWorker" in navigator)) {
      if (typeof window !== "undefined") {
        window.location.reload();
      }
      return;
    }
    let reloaded = false;
    const onControllerChange = () => {
      if (reloaded) return;
      reloaded = true;
      window.location.reload();
    };
    applyingUpdate = true;
    navigator.serviceWorker.addEventListener("controllerchange", onControllerChange, { once: true });
    try {
      waitingWorker.postMessage({ type: "SKIP_WAITING" });
    } catch {
      applyingUpdate = false;
      waitingWorker = null;
      navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
      notifySwUpdate();
      if (typeof window !== "undefined") {
        window.location.reload();
      }
    }
  }, []);

  return {
    updateAvailable: swState.updateAvailable,
    controllerChanged: swState.controllerChanged,
    applyUpdate,
  };
}

/**
 * Captures browser beforeinstallprompt so the UI can offer a clean Install App action.
 */
export function useInstallPrompt() {
  const [deferredPrompt, setDeferredPrompt] = useState(null);
  const [installed, setInstalled] = useState(false);

  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    if (window.matchMedia?.("(display-mode: standalone)")?.matches) {
      setInstalled(true);
    }

    function onBeforeInstallPrompt(e) {
      e.preventDefault();
      setDeferredPrompt(e);
    }

    function onAppInstalled() {
      setDeferredPrompt(null);
      setInstalled(true);
    }

    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    window.addEventListener("appinstalled", onAppInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
      window.removeEventListener("appinstalled", onAppInstalled);
    };
  }, []);

  const promptInstall = useCallback(async () => {
    if (!deferredPrompt) return false;
    deferredPrompt.prompt();
    const choice = await deferredPrompt.userChoice.catch(() => ({ outcome: "dismissed" }));
    setDeferredPrompt(null);
    return choice?.outcome === "accepted";
  }, [deferredPrompt]);

  return {
    canInstall: Boolean(deferredPrompt) && !installed,
    promptInstall,
  };
}
