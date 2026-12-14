/**
 * Lightweight multi-pointer pinch-to-zoom and two-finger pan tracker.
 * Works uniformly across mouse, pen, and touch PointerEvents with zero external deps.
 */
export function createPinchTracker() {
  const pointers = new Map();
  let pinching = false;
  let hadPinch = false;
  let lastDist = 0;
  let lastMidX = 0;
  let lastMidY = 0;

  function pairMetrics() {
    const pts = Array.from(pointers.values());
    const a = pts[0];
    const b = pts[1];
    return {
      dist: Math.hypot(b.x - a.x, b.y - a.y),
      midX: (a.x + b.x) * 0.5,
      midY: (a.y + b.y) * 0.5,
    };
  }

  return {
    onDown(e) {
      if (e?.pointerId == null) {
        return { count: pointers.size, pinching, startedPinch: false, midX: 0, midY: 0 };
      }
      pointers.set(e.pointerId, {
        x: e.clientX,
        y: e.clientY,
        pointerType: e.pointerType || "mouse",
      });
      if (pointers.size >= 2) {
        const { dist, midX, midY } = pairMetrics();
        const startedPinch = !pinching;
        lastDist = dist;
        lastMidX = midX;
        lastMidY = midY;
        pinching = true;
        hadPinch = true;
        return { count: pointers.size, pinching: true, startedPinch, midX, midY };
      }
      return { count: pointers.size, pinching: false, startedPinch: false, midX: e.clientX, midY: e.clientY };
    },

    onMove(e) {
      if (e?.pointerId != null && pointers.has(e.pointerId)) {
        pointers.set(e.pointerId, {
          x: e.clientX,
          y: e.clientY,
          pointerType: e.pointerType || "mouse",
        });
      }
      if (pointers.size >= 2 && pinching) {
        const { dist, midX, midY } = pairMetrics();
        const scaleDelta = lastDist > 4 && dist > 4 ? dist / lastDist : 1;
        const panDx = midX - lastMidX;
        const panDy = midY - lastMidY;
        lastDist = dist;
        lastMidX = midX;
        lastMidY = midY;
        return {
          count: pointers.size,
          pinching: true,
          scaleDelta,
          panDx,
          panDy,
          midX,
          midY,
        };
      }
      return { count: pointers.size, pinching: false, scaleDelta: 1, panDx: 0, panDy: 0, midX: 0, midY: 0 };
    },

    onUp(e) {
      if (e?.pointerId != null) {
        pointers.delete(e.pointerId);
      }
      if (pointers.size < 2) {
        pinching = false;
      }
      const wasPinch = hadPinch;
      if (pointers.size === 0) {
        hadPinch = false;
        return { count: 0, wasPinch, remaining: null };
      }
      return {
        count: pointers.size,
        wasPinch,
        remaining: Array.from(pointers.values())[0],
      };
    },

    reset() {
      pointers.clear();
      pinching = false;
      hadPinch = false;
      lastDist = 0;
      lastMidX = 0;
      lastMidY = 0;
    },
  };
}
