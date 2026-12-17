import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const apiProxyTarget = process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8000";

function swCacheVersionPlugin() {
  return {
    name: "structflow-sw-cache-version",
    configureServer(server) {
      server.middlewares.use("/sw.js", (req, res, next) => {
        const swSrc = path.resolve(__dirname, "public", "sw.js");
        if (!fs.existsSync(swSrc)) return next();
        const raw = fs.readFileSync(swSrc, "utf8");
        res.setHeader("Content-Type", "application/javascript; charset=utf-8");
        res.end(raw.replaceAll("__SW_BUILD_HASH__", "dev"));
      });
    },
    writeBundle(options, bundle) {
      const outDir = options.dir ? path.resolve(options.dir) : path.resolve(__dirname, "dist");
      const swOut = path.join(outDir, "sw.js");
      if (!fs.existsSync(swOut)) return;
      const hash = crypto.createHash("sha256");
      for (const fileName of Object.keys(bundle).sort()) {
        hash.update(fileName);
        const item = bundle[fileName];
        if (item.type === "chunk" && typeof item.code === "string") {
          hash.update(item.code);
        } else if (item.type === "asset" && item.source != null) {
          hash.update(typeof item.source === "string" ? item.source : Buffer.from(item.source));
        }
      }
      const buildHash = hash.digest("hex").slice(0, 8);
      const raw = fs.readFileSync(swOut, "utf8");
      fs.writeFileSync(swOut, raw.replaceAll("__SW_BUILD_HASH__", buildHash), "utf8");
    },
  };
}

export default defineConfig({
  plugins: [react(), swCacheVersionPlugin()],
  server: {
    host: "0.0.0.0",
    proxy: {
      "/api": apiProxyTarget,
    },
  },
});
