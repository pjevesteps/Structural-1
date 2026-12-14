import { expect, test } from "@playwright/test";

function attachPageErrorGuard(page) {
  const pageErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message || String(err)));
  return () => {
    expect(pageErrors, `Uncaught browser JS errors: ${pageErrors.join("; ")}`).toEqual([]);
  };
}

async function assertNoHorizontalOverflow(page, label) {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(
    dims.scrollWidth,
    `${label}: horizontal overflow detected (scrollWidth=${dims.scrollWidth}, innerWidth=${dims.innerWidth})`
  ).toBeLessThanOrEqual(dims.innerWidth + 1);
}

test.describe("Mobile UI & Offline PWA Sprint 1", () => {
  test("PWA manifest, PNG icons, and /api-safe service worker contract", async ({ page, request }) => {
    const assertClean = attachPageErrorGuard(page);

    const manifestRes = await request.get("/manifest.webmanifest");
    expect(manifestRes.status()).toBe(200);
    const manifest = await manifestRes.json();
    expect(manifest.short_name).toBe("StructFlow");
    expect(manifest.display).toBe("standalone");
    expect(Array.isArray(manifest.icons)).toBe(true);

    const pngIcons = manifest.icons.filter((ic) => ic.type === "image/png");
    expect(pngIcons.some((ic) => ic.sizes === "192x192")).toBe(true);
    expect(pngIcons.some((ic) => ic.sizes === "512x512")).toBe(true);
    for (const ic of pngIcons) {
      const iconRes = await request.get(ic.src);
      expect(iconRes.status()).toBe(200);
      expect(iconRes.headers()["content-type"] || "").toContain("image/png");
    }

    const swRes = await request.get("/sw.js");
    expect(swRes.status()).toBe(200);
    const swText = await swRes.text();
    expect(swText).toContain("structflow-shell-v1");
    expect(swText).toContain('url.pathname.startsWith("/api/")');

    await page.goto("/");
    await expect(page.locator('link[rel="manifest"]')).toHaveAttribute("href", "/manifest.webmanifest");
    await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#090e17");
    assertClean();
  });

  test("Mobile (390x844) layout, touch targets, and offline snapshot recovery", async ({
    page,
    context,
  }) => {
    const assertClean = attachPageErrorGuard(page);
    await page.setViewportSize({ width: 390, height: 844 });

    await page.goto("/");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    // Ensure at least one project is available (reuse existing or load demonstration project)
    const projectCards = page.locator("section.projects article");
    if ((await projectCards.count()) === 0) {
      await page.getByTestId("user-menu-button").click();
      await page.getByRole("menuitem", { name: "Load demonstration project" }).click();
      await expect(projectCards.first()).toBeVisible();
    }

    // 1. Dashboard: no horizontal overflow and comfortable touch targets
    await assertNoHorizontalOverflow(page, "Dashboard 390px");
    for (const locator of [
      page.getByTestId("resume-btn"),
      page.getByRole("button", { name: "+ New Project" }),
      page.getByTestId("user-menu-button"),
    ]) {
      const box = await locator.boundingBox();
      expect(box).not.toBeNull();
      expect(box.height).toBeGreaterThanOrEqual(44);
    }

    // 2. Module 03 GeometryBuilder mobile layout (390px)
    await projectCards.first().getByRole("button", { name: "3D Geometry" }).click();
    await expect(page.getByText(/Geometry Rules:/i)).toBeVisible();
    await assertNoHorizontalOverflow(page, "Module 03 Geometry 390px");
    await page.getByRole("button", { name: "Back to Dashboard" }).click();
    await expect(page.getByTestId("active-target-card")).toBeVisible();

    // 3. Module 06 DesignReview mobile layout (390px)
    await projectCards.first().getByRole("button", { name: "Analysis & Design" }).click();
    await expect(page.locator(".design-param-bar")).toBeVisible();
    await expect(page.locator(".geom-floor-tabs.loads-tabs")).toBeVisible();
    await assertNoHorizontalOverflow(page, "Module 06 DesignReview 390px");
    await page.getByRole("button", { name: "Back to Dashboard" }).click();
    await expect(page.getByTestId("active-target-card")).toBeVisible();

    // 4. Offline detection & cached project snapshot retention
    await context.setOffline(true);
    await page.getByTestId("active-target-card").getByRole("button", { name: "Validate" }).click();

    await expect(page.getByTestId("offline-banner")).toBeVisible();
    await expect(projectCards.first()).toBeVisible();

    // 5. Recovery when connection returns
    await context.setOffline(false);
    await page.getByTestId("offline-retry-btn").click();
    await expect(page.getByTestId("offline-banner")).toHaveCount(0);
    await expect(page.getByTestId("reconnected-banner")).toContainText("Connection restored");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    assertClean();
  });

  test("Tablet (768x1024) layout maintains zero horizontal overflow across views", async ({
    page,
  }) => {
    const assertClean = attachPageErrorGuard(page);
    await page.setViewportSize({ width: 768, height: 1024 });

    await page.goto("/");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    const projectCards = page.locator("section.projects article");
    if ((await projectCards.count()) === 0) {
      await page.getByTestId("user-menu-button").click();
      await page.getByRole("menuitem", { name: "Load demonstration project" }).click();
      await expect(projectCards.first()).toBeVisible();
    }

    await assertNoHorizontalOverflow(page, "Dashboard 768px");

    await projectCards.first().getByRole("button", { name: "3D Geometry" }).click();
    await expect(page.getByText(/Geometry Rules:/i)).toBeVisible();
    await assertNoHorizontalOverflow(page, "Module 03 Geometry 768px");
    await page.getByRole("button", { name: "Back to Dashboard" }).click();
    await expect(page.getByTestId("active-target-card")).toBeVisible();

    await projectCards.first().getByRole("button", { name: "Analysis & Design" }).click();
    await expect(page.locator(".design-param-bar")).toBeVisible();
    await expect(page.locator(".geom-floor-tabs.loads-tabs")).toBeVisible();
    await assertNoHorizontalOverflow(page, "Module 06 DesignReview 768px");
    await page.getByRole("button", { name: "Back to Dashboard" }).click();

    assertClean();
  });

  test("Module 03 supports touch 2-finger pinch-to-zoom and 3D zoom controls on mobile", async ({
    page,
  }) => {
    const assertClean = attachPageErrorGuard(page);
    await page.setViewportSize({ width: 390, height: 844 });

    await page.goto("/");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    const projectCards = page.locator("section.projects article");
    if ((await projectCards.count()) === 0) {
      await page.getByTestId("user-menu-button").click();
      await page.getByRole("menuitem", { name: "Load demonstration project" }).click();
      await expect(projectCards.first()).toBeVisible();
    }

    await projectCards.first().getByRole("button", { name: "3D Geometry" }).click();
    await expect(page.getByText(/Geometry Rules:/i)).toBeVisible();

    // 1. 3D zoom +/- buttons
    const zoomIn3d = page.getByTestId("geom-3d-zoom-in");
    const zoomOut3d = page.getByTestId("geom-3d-zoom-out");
    await expect(zoomIn3d).toBeVisible();
    await zoomIn3d.click();
    await zoomOut3d.click();

    // 2. 2D Floor Framing SVG 2-finger pinch-out updates viewBox width (< 640)
    const svg2d = page.locator("svg.geom-svg-2d");
    await svg2d.scrollIntoViewIfNeeded();
    await expect(svg2d).toBeVisible();

    const vbBefore = await svg2d.getAttribute("viewBox");
    expect(vbBefore).not.toBeNull();
    const widthBefore = parseFloat(vbBefore.split(/\s+/)[2]);
    expect(widthBefore).toBeCloseTo(640, 1);

    await svg2d.evaluate((el) => {
      const r = el.getBoundingClientRect();
      const cx = r.left + r.width * 0.5;
      const cy = r.top + r.height * 0.5;
      const fire = (type, id, x, y) => {
        el.dispatchEvent(
          new PointerEvent(type, {
            bubbles: true,
            cancelable: true,
            pointerId: id,
            pointerType: "touch",
            isPrimary: id === 101,
            clientX: x,
            clientY: y,
            button: 0,
            buttons: type === "pointerup" ? 0 : 1,
          })
        );
      };
      fire("pointerdown", 101, cx - 25, cy);
      fire("pointerdown", 102, cx + 25, cy);
      fire("pointermove", 101, cx - 75, cy);
      fire("pointermove", 102, cx + 75, cy);
      fire("pointerup", 101, cx - 75, cy);
      fire("pointerup", 102, cx + 75, cy);
    });

    await expect(async () => {
      const vbAfter = await svg2d.getAttribute("viewBox");
      const widthAfter = parseFloat((vbAfter || "").split(/\s+/)[2]);
      expect(widthAfter).toBeLessThan(widthBefore - 50);
    }).toPass({ timeout: 3000 });

    await assertNoHorizontalOverflow(page, "Module 03 after pinch 390px");
    assertClean();
  });

  test("Offline cache is user-namespaced and purges foreign/expired session snapshots", async ({
    page,
  }) => {
    const assertClean = attachPageErrorGuard(page);

    await page.goto("/");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    const projectCards = page.locator("section.projects article");
    if ((await projectCards.count()) === 0) {
      await page.getByTestId("user-menu-button").click();
      await page.getByRole("menuitem", { name: "Load demonstration project" }).click();
      await expect(projectCards.first()).toBeVisible();
    }

    // Verify namespaced anonymous key is stored cleanly and seed foreign/legacy keys
    await page.evaluate(() => {
      window.localStorage.setItem(
        "structflow_offline:other_user:project:SECRET-01",
        JSON.stringify({ data: { secret: true }, savedAt: new Date().toISOString() })
      );
      window.localStorage.setItem(
        "structflow_offline_cache_v1:project:OLD-01",
        JSON.stringify({ data: { legacy: true }, savedAt: new Date().toISOString() })
      );
    });

    await page.reload();
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    const afterReloadKeys = await page.evaluate(() => Object.keys(window.localStorage));
    expect(afterReloadKeys.some((k) => k.startsWith("structflow_offline:anonymous:"))).toBe(true);
    expect(afterReloadKeys).not.toContain("structflow_offline:other_user:project:SECRET-01");
    expect(afterReloadKeys).not.toContain("structflow_offline_cache_v1:project:OLD-01");

    // Simulate an expired/unauthenticated session when AUTH_ENABLED is true
    await page.route("**/api/auth/me", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          auth_enabled: true,
          authenticated: false,
          username: null,
          role: "viewer",
        }),
      })
    );

    await page.reload();
    await expect(page.getByRole("button", { name: "Sign In" })).toBeVisible();

    const expiredKeys = await page.evaluate(() =>
      Object.keys(window.localStorage).filter(
        (k) => k.startsWith("structflow_offline:") || k.startsWith("structflow_offline_cache_v1:")
      )
    );
    expect(expiredKeys).toEqual([]);
    assertClean();
  });
});
