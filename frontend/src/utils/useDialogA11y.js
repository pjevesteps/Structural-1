import { useEffect, useRef } from "react";

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not(:disabled)",
  "input:not(:disabled)",
  "select:not(:disabled)",
  "textarea:not(:disabled)",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

function getFocusableElements(container) {
  if (!container) return [];
  return Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.hasAttribute("disabled") || el.getAttribute("aria-hidden") === "true") return false;
    return el.offsetParent !== null || el === document.activeElement;
  });
}

/**
 * Traps Tab/Shift+Tab focus inside an open modal dialog, supports Escape dismissal,
 * moves initial focus into the dialog, and restores focus to the opener on close/unmount.
 */
export function useDialogA11y(isOpen, onClose, dialogRef) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!isOpen) return undefined;
    const prevFocus = document.activeElement;
    const container = dialogRef?.current;

    // Defer focus slightly so portal/lazy mount completes cleanly
    const rafId = window.requestAnimationFrame(() => {
      const targetContainer = dialogRef?.current || container;
      if (!targetContainer) return;
      if (!targetContainer.contains(document.activeElement)) {
        const focusables = getFocusableElements(targetContainer);
        if (focusables.length > 0) {
          focusables[0].focus();
        } else if (typeof targetContainer.focus === "function") {
          targetContainer.focus();
        }
      }
    });

    function onKeyDown(e) {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current?.();
        return;
      }
      if (e.key !== "Tab") return;
      const targetContainer = dialogRef?.current || container;
      if (!targetContainer) return;
      const focusables = getFocusableElements(targetContainer);
      if (focusables.length === 0) {
        e.preventDefault();
        targetContainer.focus?.();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (e.shiftKey) {
        if (active === first || !targetContainer.contains(active)) {
          e.preventDefault();
          last.focus();
        }
      } else if (active === last || !targetContainer.contains(active)) {
        e.preventDefault();
        first.focus();
      }
    }

    document.addEventListener("keydown", onKeyDown);
    return () => {
      window.cancelAnimationFrame(rafId);
      document.removeEventListener("keydown", onKeyDown);
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
    };
  }, [isOpen, dialogRef]);
}

/**
 * Dismisses non-modal preview drawers (such as STAAD .std previews) on Escape.
 */
export function useEscapeKey(isOpen, onClose) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!isOpen) return undefined;
    function onKeyDown(e) {
      if (e.key === "Escape") {
        onCloseRef.current?.();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isOpen]);
}

/**
 * WAI-ARIA Left/Right/Home/End keyboard navigation for role="tablist" containers.
 */
export function handleTabListKeyDown(e, keys, activeKey, onSelect) {
  if (!Array.isArray(keys) || keys.length === 0) return;
  let nextIdx = -1;
  const curIdx = keys.indexOf(activeKey);
  if (e.key === "ArrowRight") {
    nextIdx = curIdx >= 0 ? (curIdx + 1) % keys.length : 0;
  } else if (e.key === "ArrowLeft") {
    nextIdx = curIdx >= 0 ? (curIdx - 1 + keys.length) % keys.length : 0;
  } else if (e.key === "Home") {
    nextIdx = 0;
  } else if (e.key === "End") {
    nextIdx = keys.length - 1;
  } else {
    return;
  }
  e.preventDefault();
  onSelect(keys[nextIdx]);
  const tabs = e.currentTarget.querySelectorAll('[role="tab"]');
  const nextTab = tabs[nextIdx];
  if (nextTab && typeof nextTab.focus === "function") {
    nextTab.focus();
  }
}

/**
 * Activates clickable rows, cards, or SVG groups on Enter/Space while ignoring
 * keystrokes originating inside nested interactive controls.
 */
export function handleInteractiveKeyDown(e, onActivate) {
  if (e.key !== "Enter" && e.key !== " ") return;
  if (
    e.target !== e.currentTarget &&
    e.target instanceof Element &&
    e.target.closest("button, a, input, select, textarea, label")
  ) {
    return;
  }
  e.preventDefault();
  onActivate(e);
}
