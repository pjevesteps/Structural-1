import { expect, test } from "@playwright/test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SAMPLE_PDF = path.resolve(__dirname, ".tmp-data", "sample_plan.pdf");
const PROJECT_NAME = "E2E Module02 Advanced";

function attachRuntimeGuards(page) {
  const pageErrors = [];
  const serverErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message || String(err)));
  page.on("response", (res) => {
    if (res.status() >= 500) {
      serverErrors.push(`${res.status()} ${res.url()}`);
    }
  });
  return {
    assertClean() {
      expect(pageErrors, `Uncaught browser JS errors: ${pageErrors.join("; ")}`).toEqual([]);
      expect(serverErrors, `HTTP 5xx server errors: ${serverErrors.join("; ")}`).toEqual([]);
    },
  };
}

test.describe.serial("Module 02 Advanced Workflows — Smart Scan, Layers, A11y & Delete", () => {
  test("Upload PDF, run Smart Auto-Scan, toggle layers & opacity, verify keyboard region focus, and delete import", async ({
    page,
  }) => {
    const guards = attachRuntimeGuards(page);

    await page.goto("/");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    // Create dedicated project
    await page.getByRole("button", { name: "+ New Project" }).click();
    await page.getByLabel("Project name").fill(PROJECT_NAME);
    await page.getByRole("button", { name: "Create Project" }).click();

    const projectCard = page.locator("section.projects article", { hasText: PROJECT_NAME });
    await expect(projectCard).toBeVisible();

    // Open Module 02 and upload fixture PDF
    await projectCard.getByRole("button", { name: "Import PDF" }).click();
    await expect(page.getByText("MODULE 02 · PDF PLAN IMPORTER")).toBeVisible();

    await page.locator('input[type="file"][accept*="pdf"]').setInputFiles(SAMPLE_PDF);
    const sheetPills = page.locator(".pdf-sheet-pill");
    await expect(sheetPills).toHaveCount(2);

    // Switch to Page 2 (Floor Plan) and run Smart Auto-Scan
    await sheetPills.nth(1).click();
    const smartScanBtn = page.getByRole("button", { name: /Smart Auto-Scan/i });
    await expect(smartScanBtn).toBeVisible();
    await smartScanBtn.click();
    await expect(page.locator('[role="status"]')).toBeVisible({ timeout: 15000 });

    // Verify Plan Opacity slider & layer visibility toggles work without runtime errors
    const opacitySlider = page.getByLabel("Plan opacity");
    await expect(opacitySlider).toBeVisible();
    await opacitySlider.fill("60");

    const hideRejected = page.getByLabel("Hide Rejected");
    await expect(hideRejected).toBeVisible();
    await hideRejected.check();
    await hideRejected.uncheck();

    // Verify layer visibility toggles deterministically hide and restore SVG grid overlays
    const gridsToggle = page.getByLabel("Grids", { exact: true });
    await expect(gridsToggle).toBeVisible();
    const gridSvg = page.locator('svg.pdf-overlay-svg g[data-layer="grids"]');
    await expect(gridSvg.first()).toBeVisible();
    const initialGridCount = await gridSvg.count();
    expect(initialGridCount).toBeGreaterThan(0);
    await gridsToggle.uncheck();
    await expect(gridSvg).toHaveCount(0);
    await gridsToggle.check();
    await expect(gridSvg).toHaveCount(initialGridCount);

    // Verify keyboard focusability on region cards (P2-3 A11y)
    const firstRegionCard = page.locator(".pdf-region-card").first();
    await expect(firstRegionCard).toBeVisible();
    await expect(firstRegionCard).toHaveAttribute("tabindex", "0");
    await firstRegionCard.focus();
    await page.keyboard.press("Enter");

    // Verify Delete Import opens accessible confirmation modal and cleans up cleanly
    const deleteImportBtn = page.getByRole("button", { name: /Delete Import/i });
    await expect(deleteImportBtn).toBeVisible();
    await deleteImportBtn.click();
    const modal = page.getByRole("dialog", { name: /Delete Imported Plan/i });
    await expect(modal).toBeVisible();
    await modal.getByRole("button", { name: /Delete Import/i }).click();
    await expect(page.locator(".pdf-sheet-pill")).toHaveCount(0, { timeout: 10000 });

    guards.assertClean();
  });
});
