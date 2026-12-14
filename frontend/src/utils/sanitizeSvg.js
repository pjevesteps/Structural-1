const FORBIDDEN_TAGS = new Set([
  "script",
  "foreignobject",
  "iframe",
  "object",
  "embed",
  "style",
  "animate",
  "set",
  "animatetransform",
  "animatemotion",
]);

function normalizeSchemeCheck(value) {
  return String(value || "").replace(/[\u0000-\u0020]+/g, "").toLowerCase();
}

export function sanitizeSvg(rawSvg) {
  if (!rawSvg || typeof rawSvg !== "string") return "";

  const parser = new DOMParser();
  const doc = parser.parseFromString(rawSvg, "image/svg+xml");
  if (doc.querySelector("parsererror")) return "";

  const root = doc.documentElement;
  if (!root || (root.localName || root.nodeName || "").toLowerCase() !== "svg") {
    return "";
  }

  // Strip dangerous elements first
  const allElements = [root, ...Array.from(root.querySelectorAll("*"))];
  for (const el of allElements) {
    const tag = (el.localName || el.nodeName || "").toLowerCase();
    if (FORBIDDEN_TAGS.has(tag)) {
      el.remove();
    }
  }

  // Strip event handlers and unsafe URI/style attributes on remaining elements
  const safeElements = [root, ...Array.from(root.querySelectorAll("*"))];
  for (const el of safeElements) {
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      if (name.startsWith("on")) {
        el.removeAttribute(attr.name);
        continue;
      }
      if (name === "href" || name === "xlink:href" || name.endsWith(":href")) {
        const normalized = normalizeSchemeCheck(attr.value);
        if (
          normalized.startsWith("javascript:") ||
          normalized.startsWith("vbscript:") ||
          normalized.startsWith("data:text/html") ||
          normalized.startsWith("data:image/svg+xml") ||
          (normalized.startsWith("data:") &&
            !normalized.startsWith("data:image/png;") &&
            !normalized.startsWith("data:image/jpeg;") &&
            !normalized.startsWith("data:image/webp;"))
        ) {
          el.removeAttribute(attr.name);
        }
        continue;
      }
      if (name === "style") {
        const normalized = normalizeSchemeCheck(attr.value);
        if (normalized.includes("javascript:") || normalized.includes("expression(")) {
          el.removeAttribute(attr.name);
        }
      }
    }
  }

  return new XMLSerializer().serializeToString(root);
}
