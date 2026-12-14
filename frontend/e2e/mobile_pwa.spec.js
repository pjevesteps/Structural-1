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
});
