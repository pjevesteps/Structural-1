import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SAMPLE_PDF = path.resolve(__dirname, ".tmp-data", "sample_plan.pdf");
const PROJECT_NAME = "E2E Browser Frame";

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

async function openProjectModule(page, buttonName) {
  await page.goto("/");
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  const card = page.locator("section.projects article", { hasText: PROJECT_NAME });
  await expect(card).toBeVisible();
  await card.getByRole("button", { name: buttonName }).click();
}

test.describe.serial("StructFlow — Full Browser E2E (Modules 01 to 06)", () => {
  let originalProfile = null;
  let profileRestored = false;

  async function restoreOriginalProfile(request) {
    if (originalProfile !== null && !profileRestored) {
      const res = await request.put("/api/profile", { data: originalProfile });
      expect(res.ok()).toBeTruthy();
      profileRestored = true;
    }
  }

  test.beforeAll(async ({ request }) => {
    const res = await request.get("/api/profile");
    expect(res.ok()).toBeTruthy();
    originalProfile = await res.json();
    profileRestored = false;
  });

  test.afterAll(async ({ request }) => {
    await restoreOriginalProfile(request);
  });

  test("Test 0 — Dashboard Modals (V&V Center, Engineer Profile) & Module 01 Project Edit/Delete", async ({
    page,
    request,
  }) => {
    const guards = attachRuntimeGuards(page);

    try {
      await page.goto("/");
      await expect(page.getByText("Connected", { exact: true })).toBeVisible();

      // 1. VerificationCenter modal open & close
      await page.getByRole("button", { name: /V&V Center/i }).click();
      const vvDialog = page.getByRole("dialog", { name: /Engineering Verification & Validation/i });
      await expect(vvDialog).toBeVisible();
      await expect(vvDialog.getByRole("button", { name: "Run V&V Suite Now" })).toBeEnabled();
      await vvDialog.getByRole("button", { name: "Close" }).click();
      await expect(vvDialog).toBeHidden();

      // 2. EngineerProfileModal open, save, & close
      await page.getByTestId("user-menu-button").click();
      await page.getByRole("menuitem", { name: "Profile" }).click();
      const profDialog = page.getByRole("dialog", { name: "Engineer Profile" });
      await expect(profDialog).toBeVisible();
      await profDialog.getByLabel("Full Name").fill("Engr. Maria Clara, RCE");
      await profDialog.getByLabel("PRC License No.").fill("0099887");
      await profDialog.getByRole("button", { name: "Save Profile" }).click();
      await expect(profDialog.locator(".notice", { hasText: /Engineer profile saved/i })).toBeVisible();
      await profDialog.getByRole("button", { name: "Close" }).click();
      await expect(profDialog).toBeHidden();

      // 3. Module 01 (ProjectManagement): create temp project, edit metadata, then delete
      await page.getByTestId("module-card-01").click();
      await expect(page.getByText("MODULE 01 · PROJECT MANAGEMENT & SAVED PROJECTS HUB")).toBeVisible();
      await page.getByRole("button", { name: "+ New Project" }).click();
      await page.getByLabel("New project name").fill("Temp Delete Target");
      await page.getByLabel("New project location").fill("Manila");
      await page.getByRole("button", { name: "Create Project" }).click();
      await expect(page.locator(".notice", { hasText: /Created project Temp Delete Target/i })).toBeVisible();

      await expect(page.getByLabel("Project Name")).toBeVisible();
      await page.getByLabel("Project Name").fill("Temp Updated Target");
      await page.getByLabel("Location").fill("Cebu City");
      await page.getByLabel("Concrete f'c (MPa)").fill("35");
      await page.getByRole("button", { name: "Save Project Info" }).click();
      await expect(page.locator(".notice", { hasText: /Saved metadata for/i })).toBeVisible();

      const targetRow = page.locator("table.sizing-table tbody tr", { hasText: "Temp Updated Target" });
      await expect(targetRow).toBeVisible();
      await targetRow.getByRole("button", { name: "Delete" }).click();
      await targetRow.getByRole("button", { name: "Confirm Delete" }).click();
      await expect(page.locator(".notice", { hasText: /Deleted project/i })).toBeVisible();
      await expect(targetRow).toHaveCount(0);

      await page.getByRole("button", { name: "Back to Dashboard" }).click();
      guards.assertClean();
    } finally {
      await restoreOriginalProfile(request);
    }
  });

  test("Test 1 — Module 01 & 02: Project Creation, PDF Upload, Zoom, Manual Grid Undo/Redo & Transfer", async ({
    page,
  }) => {
    const guards = attachRuntimeGuards(page);

    // 1. Open Dashboard & create a brand-new project in isolated storage
    await page.goto("/");
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "+ New Project" }).click();
    await page.getByLabel("Project name").fill(PROJECT_NAME);
    await page.getByRole("button", { name: "Create Project" }).click();

    const projectCard = page.locator("section.projects article", { hasText: PROJECT_NAME });
    await expect(projectCard).toBeVisible();

    // 2. Open Module 02 (Import PDF) and upload deterministic 2-page architectural PDF
    await projectCard.getByRole("button", { name: "Import PDF" }).click();
    await expect(page.getByText("MODULE 02 · PDF PLAN IMPORTER")).toBeVisible();

    await page.locator('input[type="file"][accept*="pdf"]').setInputFiles(SAMPLE_PDF);

    // Verify page triage pills render for both pages
    const sheetPills = page.locator(".pdf-sheet-pill");
    await expect(sheetPills).toHaveCount(2);

    // 3. Test precision canvas zoom controls (+, -, Fit)
    const zoomInBtn = page.locator('button[title="Zoom in"]');
    const zoomOutBtn = page.locator('button[title="Zoom out"]');
    const fitBtn = page.locator('button[title="Fit to viewport"]');
    await expect(zoomInBtn).toBeVisible();
    await zoomInBtn.click();
    await expect(page.locator('button[title="Reset to 100%"]')).toHaveText("125%");
    await zoomOutBtn.click();
    await expect(page.locator('button[title="Reset to 100%"]')).toHaveText("100%");
    await fitBtn.click();

    // 4. Switch to Page 1 (Elevation), extract floor-to-floor levels, approve all 4, and transfer
    await sheetPills.nth(0).click();
    await expect(page.getByRole("button", { name: "Extract Floor Levels" })).toBeVisible();
    await page.getByRole("button", { name: "Extract Floor Levels" }).click();

    const levelCards = page.locator(".pdf-level-card");
    await expect(levelCards).toHaveCount(4);
    await expect(page.locator(".pdf-review-col")).not.toContainText("NATURAL GRADE");

    for (let i = 0; i < 4; i++) {
      await levelCards.nth(i).getByRole("button", { name: "Approve", exact: true }).click();
    }
    await page.getByRole("button", { name: /Transfer Approved Levels to Project \(4\)/ }).click();
    await expect(page.locator(".notice", { hasText: /Transferred .* level/i })).toBeVisible();

    // 5. Switch to Page 2 (Floor Plan), calibrate scale via 2 clicks on SVG canvas & confirm
    await sheetPills.nth(1).click();
    await expect(page.getByRole("button", { name: "Calibrate (2-Pt)" })).toBeVisible();

    const pageImg = page.locator("img.pdf-page-img");
    await expect(pageImg).toBeVisible();
    await pageImg.evaluate(
      (img) =>
        img.complete && img.naturalWidth > 0
          ? true
          : new Promise((resolve, reject) => {
              img.onload = () => resolve(true);
              img.onerror = () => reject(new Error("Failed to load PDF page raster image"));
            })
    );

    const svgOverlay = page.locator("svg.pdf-overlay-svg");
    await expect(svgOverlay).toBeVisible();

    async function clickSvgFraction(fx, fy) {
      await svgOverlay.scrollIntoViewIfNeeded();
      const b = await svgOverlay.boundingBox();
      expect(b).not.toBeNull();
      await svgOverlay.click({
        position: {
          x: Math.round(b.width * fx),
          y: Math.round(b.height * fy),
        },
      });
    }

    // Grid A is at x = 180/760, Grid C is at x = 420/760 (8.0 m apart), Grid 1 at y = 380/520
    await page.getByRole("button", { name: "Calibrate (2-Pt)" }).click();
    await clickSvgFraction(180 / 760, 380 / 520);
    await clickSvgFraction(420 / 760, 380 / 520);

    await page.getByLabel("Known distance").fill("8");
    await expect(page.getByRole("button", { name: "Apply Scale" })).toBeEnabled();
    await page.getByRole("button", { name: "Apply Scale" }).click();
    await expect(page.getByRole("button", { name: "Confirm Scale" })).toBeEnabled();
    await page.getByRole("button", { name: "Confirm Scale" }).click();
    await expect(page.getByRole("button", { name: "Scale Confirmed" })).toBeDisabled();

    // 6. Trace a manual grid line on Page 2, then verify Ctrl+Z (Undo) & Ctrl+Y (Redo)
    await page.getByRole("button", { name: "Trace Grid X (V)" }).click();
    await clickSvgFraction(180 / 760, 0.5);
    await expect(page.getByRole("heading", { name: "Grid Lines (1)" })).toBeVisible();
    await expect(page.locator('button[title*="Undo last manual grid"]')).toContainText("Undo (1)");

    await page.keyboard.press("Control+z");
    await expect(page.getByRole("heading", { name: "Grid Lines (0)" })).toBeVisible();
    await expect(page.locator('button[title*="Redo manual grid"]')).toContainText("Redo (1)");

    await page.keyboard.press("Control+y");
    await expect(page.getByRole("heading", { name: "Grid Lines (1)" })).toBeVisible();

    // 7. Scan shaded columns (preserving traced grid), approve all, and transfer to ProjectState
    await page.getByRole("button", { name: "Scan Columns Only" }).click();
    await expect(page.getByRole("heading", { name: /Columns \(9\)/ })).toBeVisible();

    await page.getByRole("button", { name: "Approve All" }).click();
    const transferBtn = page.getByRole("button", { name: /Transfer Approved to Project/ });
    await expect(transferBtn).toBeEnabled();
    await transferBtn.click();
    await expect(page.locator(".notice", { hasText: /transfer/i })).toBeVisible();

    await page.getByRole("button", { name: "Back to Dashboard" }).click();
    guards.assertClean();
  });

  test("Test 2 — Module 03: 3D Frame Generation, 2D Floor Framing & Approval", async ({ page }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "3D Geometry");
    await expect(page.getByText("MODULE 03 · STRUCTURAL GEOMETRY GENERATION")).toBeVisible();

    const tieRuleCheckbox = page.getByLabel("Support-level tie/strap beams");
    await expect(tieRuleCheckbox).toBeVisible();
    await expect(tieRuleCheckbox).not.toBeChecked();

    await page.getByRole("button", { name: "Generate 3D Frame" }).click();

    // Verify non-zero Nodes, Columns, Beams and 0 Errors
    const statValue = (label) =>
      page
        .locator(".geom-stats-grid > div", { has: page.locator(`small:text-is("${label}")`) })
        .locator("strong");

    await expect(statValue("Nodes")).not.toHaveText("0");
    await expect(statValue("Columns")).not.toHaveText("0");
    await expect(statValue("Beams")).not.toHaveText("0");
    await expect(statValue("Errors")).toHaveText("0");

    // 3D wireframe canvas is visible
    await expect(page.locator("canvas.geom-canvas-3d")).toBeVisible();

    // Switch to 2D Floor Framing and verify SVG framing renders
    await page.getByRole("button", { name: "2D Floor Framing" }).click();
    const svg2d = page.locator("svg.geom-svg-2d");
    await expect(svg2d).toBeVisible();
    expect(await svg2d.locator("line").count()).toBeGreaterThan(0);
    expect(await svg2d.locator("circle").count()).toBeGreaterThan(0);

    // Approve geometry
    await page.getByRole("button", { name: "Approve Geometry" }).click();
    await expect(page.getByRole("button", { name: /Geometry Approved/ })).toBeVisible();

    guards.assertClean();
  });

  test("Test 3 — Module 04: Auto-Sizing Preliminary Sections & Approval", async ({ page }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "Member Sizing");
    await expect(page.getByText("MODULE 04 · PRELIMINARY MEMBER SIZING & PROPERTIES")).toBeVisible();

    await page.getByRole("button", { name: "Auto-Size Preliminary Sections" }).click();

    // Assert section catalog cards populate (C1, B1, etc.) and 0 unassigned members remain
    const secCards = page.locator(".sizing-sec-card");
    await expect(secCards.first()).toBeVisible();
    await expect(page.locator(".sizing-sec-list")).toContainText("C1");
    await expect(page.locator(".sizing-sec-list")).toContainText("B1");

    const unassignedVal = page
      .locator(".geom-stats-grid > div", { has: page.locator('small:text-is("Unassigned")') })
      .locator("strong");
    await expect(unassignedVal).toHaveText("0");

    // Approve properties
    await page.getByRole("button", { name: "Approve Properties" }).click();
    await expect(page.getByRole("button", { name: /Properties Approved/ })).toBeVisible();

    guards.assertClean();
  });

  test("Test 4 — Module 05: NSCP 2015 Loads, Combinations & STAAD .std Download", async ({
    page,
  }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "NSCP Loads");
    await expect(page.getByText("MODULE 05 · NSCP 2015 LOAD GENERATION & STAAD.PRO EXPORT")).toBeVisible();

    await page.getByRole("button", { name: "Generate NSCP Loads" }).click();
    await expect(page.locator(".notice", { hasText: /generated/i })).toBeVisible();

    // Verify Seismic (NSCP 208) story shear table populates
    await page.getByRole("tab", { name: "2. Seismic (NSCP 208)" }).click();
    const seismicRows = page.locator("table.sizing-table tbody tr");
    expect(await seismicRows.count()).toBeGreaterThanOrEqual(3);

    // Verify Load Combinations (LRFD & ASD) tab populates
    await page.getByRole("tab", { name: /4\. Load Combinations/ }).click();
    const comboTable = page.locator("table.sizing-table tbody");
    await expect(comboTable).toContainText("LRFD");
    await expect(comboTable).toContainText("ASD");
    expect(await comboTable.locator("tr").count()).toBeGreaterThan(10);

    // Approve loads
    await page.getByRole("button", { name: "Approve Loads" }).click();
    await expect(page.getByRole("button", { name: "Approved ✓" })).toBeVisible();

    // Trigger Download .std and verify downloaded content
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Download .std" }).click(),
    ]);
    const stdPath = await download.path();
    expect(stdPath).toBeTruthy();
    const stdText = fs.readFileSync(stdPath, "utf-8");
    expect(stdText).toContain("STAAD SPACE");
    expect(stdText).toContain("JOINT COORDINATES");
    expect(stdText).toContain("MEMBER INCIDENCES");
    expect(stdText).toContain("DEFINE REFERENCE LOADS");
    expect(stdText).toContain("END DEFINE REFERENCE LOADS");
    expect(stdText).toContain("FLOOR DIAPHRAGM");
    expect(stdText).toContain("R1 1.0");
    expect(stdText.indexOf("END DEFINE REFERENCE LOADS")).toBeLessThan(
      stdText.indexOf("FLOOR DIAPHRAGM")
    );
    expect(stdText).toContain("FINISH");

    guards.assertClean();
  });

  test("Test 5 — Module 06: 3D Analysis, RC Design Schedules & CSV Export", async ({ page }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "Analysis & Design");
    await expect(
      page.getByText("MODULE 06 · ANALYSIS BRIDGE, NSCP 2015 DRIFT CHECKS & RC DESIGN")
    ).toBeVisible();

    await page.getByRole("button", { name: "Run Analysis & RC Design" }).click();
    await expect(page.locator(".notice", { hasText: /completed/i })).toBeVisible({ timeout: 20000 });

    // 0. Verify Post-Design CAD-BIM Studio renders, overlay switches work, and clicking opens cross-section inspector
    const studio = page.getByTestId("post-design-viewer");
    await expect(studio).toBeVisible();
    await studio.getByRole("button", { name: "Marks & Sizes" }).click();
    await studio.getByRole("button", { name: "Force Envelopes" }).click();
    await studio.getByRole("button", { name: "Joint SCWB" }).click();
    await studio.getByRole("button", { name: "DCR Heatmap" }).click();
    await studio.getByRole("button", { name: "Zoom in 2D view" }).click();
    await expect(studio.locator(".pdv-2d-zoom-controls")).toContainText("125%");
    await studio.getByRole("button", { name: "Reset 2D zoom and pan" }).click();
    await expect(studio.locator(".pdv-2d-zoom-controls")).toContainText("100%");
    await studio.locator("svg.pdv-2d-svg rect").first().click({ force: true });
    await expect(studio.locator("svg.pdv-blueprint-svg")).toBeVisible();

    // 1. Verify Story Drift & Reactions tab renders rows
    await page.getByRole("tab", { name: "2. Story Drift & Reactions" }).click();
    expect(await page.locator("table.sizing-table").nth(0).locator("tbody tr").count()).toBeGreaterThanOrEqual(3);
    expect(await page.locator("table.sizing-table").nth(1).locator("tbody tr").count()).toBeGreaterThanOrEqual(9);

    // 2. Verify Beam Schedule tab renders rows, row click syncs 2D/3D studio inspector, override & 2D Pin work
    await page.getByRole("tab", { name: /3\. Beam Schedule/ }).click();
    const beamRows = page.locator("table.sizing-table tbody tr");
    expect(await beamRows.count()).toBeGreaterThan(0);
    await beamRows.first().click();
    await expect(studio.locator('svg.pdv-blueprint-svg[aria-label="Beam cross-section blueprint"]')).toBeVisible();
    await expect(studio.locator(".pdv-override-box")).toBeVisible();
    await studio.getByRole("button", { name: "Apply & Re-Check" }).click();
    await expect(page.locator(".notice", { hasText: /Updated beam M.* and recomputed NSCP 2015 DCRs/i })).toBeVisible();
    await studio.getByRole("button", { name: "2D Plan/Elev", exact: true }).click();
    await studio.getByRole("button", { name: "Pin to OBO Report" }).click();
    await expect(page.locator(".notice", { hasText: /Pinned current design studio view/i })).toBeVisible();
    await studio.getByRole("button", { name: "Split (3D + 2D)", exact: true }).click();
    await beamRows.first().getByRole("button", { name: "Pin to OBO" }).click();
    await expect(page.locator(".notice", { hasText: /Pinned/i })).toBeVisible();

    // 2b. Verify Calculation Trace modal opens with NSCP 2015 checks & unsupported-condition flags
    await beamRows.first().getByRole("button", { name: "Calc Trace" }).click();
    const traceModal = page.getByTestId("calc-trace-modal");
    await expect(traceModal).toBeVisible();
    await expect(traceModal).toContainText("NSCP 2015");
    expect(await page.getByTestId("calc-trace-steps-table").locator("tbody tr").count()).toBeGreaterThanOrEqual(4);
    await expect(page.getByTestId("calc-trace-limitations")).toBeVisible();
    await expect(page.getByTestId("calc-trace-limitations")).toContainText("BEAM_ANCHORAGE_CUTOFF");
    await traceModal.getByRole("button", { name: "Close" }).click();
    await expect(traceModal).toBeHidden();

    // 3. Verify Column Schedule tab renders rows
    await page.getByRole("tab", { name: /4\. Column Schedule/ }).click();
    expect(await page.locator("table.sizing-table tbody tr").count()).toBeGreaterThan(0);

    // 4. Verify Footing Schedule tab renders rows
    await page.getByRole("tab", { name: /5\. Footing Schedule/ }).click();
    expect(await page.locator("table.sizing-table tbody tr").count()).toBeGreaterThanOrEqual(9);

    // 5. Trigger Export Schedules (CSV) download and verify non-empty CSV headers
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Export Schedules (CSV)" }).click(),
    ]);
    const csvPath = await download.path();
    expect(csvPath).toBeTruthy();
    const csvText = fs.readFileSync(csvPath, "utf-8");
    expect(csvText.length).toBeGreaterThan(200);
    expect(csvText).toContain("=== BEAM REINFORCEMENT SCHEDULE ===");
    expect(csvText).toContain("=== COLUMN REINFORCEMENT SCHEDULE ===");
    expect(csvText).toContain("=== ISOLATED FOOTING SCHEDULE ===");

    guards.assertClean();
  });

  test("Test 5b — Module 06: Auto-Resolve Failures Before / After Change Summary", async ({ page }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "Analysis & Design");
    await expect(
      page.getByText("MODULE 06 · ANALYSIS BRIDGE, NSCP 2015 DRIFT CHECKS & RC DESIGN")
    ).toBeVisible();

    // Locate the E2E project ID and undersize a beam section so Auto-Resolve produces real updates
    const listResp = await page.request.get("/api/projects");
    expect(listResp.ok()).toBeTruthy();
    const listData = await listResp.json();
    const match = (listData.projects || listData || []).find((p) => p.project_name === PROJECT_NAME);
    expect(match?.project_id).toBeTruthy();
    const pid = match.project_id;

    const projResp = await page.request.get(`/api/projects/${pid}`);
    expect(projResp.ok()).toBeTruthy();
    const projState = await projResp.json();
    const beamSec = (projState.member_sizing?.sections || []).find((s) => s.category !== "column");
    expect(beamSec).toBeTruthy();

    const shrinkResp = await page.request.post(`/api/projects/${pid}/sizing/sections`, {
      data: {
        ...beamSec,
        width_mm: 200,
        depth_mm: 250,
        label: `${beamSec.section_id} (200x250)`,
      },
    });
    expect(shrinkResp.ok()).toBeTruthy();
    const regenLoads = await page.request.post(`/api/projects/${pid}/loads/generate`);
    expect(regenLoads.ok()).toBeTruthy();

    // Re-run baseline analysis so failing beams exist before clicking Auto-Resolve Failures
    await page.getByRole("button", { name: /Re-Run Analysis & RC Design|Run Analysis & RC Design/ }).click();
    await expect(page.locator(".notice", { hasText: /completed/i })).toBeVisible({ timeout: 25000 });

    // 1. Trigger Auto-Resolve Failures and verify Before / After Change Summary table renders
    await page.getByRole("button", { name: "Auto-Resolve Failures" }).click();
    const summaryPanel = page.getByTestId("auto-resolve-summary");
    await expect(summaryPanel).toBeVisible({ timeout: 30000 });
    const changesTable = page.getByTestId("auto-resolve-changes-table");
    await expect(changesTable).toBeVisible();
    expect(await changesTable.locator("tbody tr").count()).toBeGreaterThan(0);
    await expect(changesTable).toContainText("200x250 mm");
    await expect(changesTable).toContainText("FAIL");
    await expect(changesTable).toContainText("PASS");

    // 2. Run Auto-Resolve Failures again right after convergence and verify zero-changes message
    await page.getByRole("button", { name: "Auto-Resolve Failures" }).click();
    await expect(page.getByTestId("auto-resolve-no-changes")).toBeVisible({ timeout: 25000 });
    await expect(page.getByTestId("auto-resolve-no-changes")).toContainText(
      /No member section or rebar changes were required/i
    );

    guards.assertClean();
  });

  test("Test 6 — Module 08: Calculation Reports (DOCX & PDF) & Structural BOM", async ({ page }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "Reports & BOM");
    await expect(
      page.getByText("MODULE 08 · CALCULATION REPORTS (DOCX & PDF) & STRUCTURAL BOM")
    ).toBeVisible();

    // 0. Verify Pinned OBO Report View thumbnail from Module 06 renders and Unpin removes it
    const pinnedThumb = page.locator(".report-pinned-item img.report-pinned-thumb").first();
    await expect(pinnedThumb).toBeVisible();
    expect(await pinnedThumb.getAttribute("src")).toMatch(/^data:image\/png;base64,/);
    await page.locator(".report-pinned-item").first().getByRole("button", { name: "Unpin" }).click();
    await expect(page.locator(".notice", { hasText: /Removed|Unpinned/i })).toBeVisible();

    // 1. Fill signatory details and generate Report & BOM
    await page.getByLabel("Engineer Name").fill("Engr. Playwright Verifier, CE");
    await page.getByLabel("PRC License No.").fill("0192837");
    await page.getByRole("button", { name: "Generate Report & BOM" }).click();
    await expect(page.locator(".notice", { hasText: /generated/i })).toBeVisible({ timeout: 60000 });

    // 2. Switch to BOM & Cost Estimate tab and verify all 3 tables render
    await page.getByRole("tab", { name: "2. Bill of Materials & Cost Estimate (PHP)" }).click();
    await expect(page.locator(".report-grand-banner")).toBeVisible();
    await expect(page.locator("table.sizing-table").nth(0)).toContainText("Isolated Footings");
    await expect(page.locator("table.sizing-table").nth(1)).toContainText("Grade");
    await expect(page.locator("table.sizing-table").nth(2)).toContainText("GRAND TOTAL");

    // 3. Switch to Report Preview tab and verify A4 executive summary renders
    await page.getByRole("tab", { name: "3. Report Preview" }).click();
    await page.getByRole("button", { name: "Executive Summary" }).click();
    await expect(page.locator(".report-paper")).toContainText(PROJECT_NAME);
    await expect(page.locator(".report-paper")).toContainText("Engr. Playwright Verifier, CE");

    // 4. Download DOCX, PDF, and BOM CSV and verify magic headers / content
    const [docxDl] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Download DOCX" }).click(),
    ]);
    const docxBytes = fs.readFileSync(await docxDl.path());
    expect(docxBytes.subarray(0, 2).toString("ascii")).toBe("PK");

    const [pdfDl] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Download PDF" }).click(),
    ]);
    const pdfBytes = fs.readFileSync(await pdfDl.path());
    expect(pdfBytes.subarray(0, 5).toString("ascii")).toBe("%PDF-");

    const [bomDl] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Export BOM (CSV)" }).click(),
    ]);
    const bomCsv = fs.readFileSync(await bomDl.path(), "utf-8");
    expect(bomCsv).toContain("=== CONCRETE & FORMWORK TAKEOFF ===");
    expect(bomCsv).toContain("=== PNS 49:2020 REINFORCING STEEL BREAKDOWN ===");

    guards.assertClean();
  });

  test("Test 7 — Module 07: Structural Drawings (AutoCAD .dxf & Live SVG Viewer)", async ({
    page,
  }) => {
    const guards = attachRuntimeGuards(page);
    await openProjectModule(page, "CAD / DXF");
    await expect(
      page.getByText("MODULE 07 · STRUCTURAL DRAWINGS (AUTOCAD .DXF PLANS, SCHEDULES & DETAILS)")
    ).toBeVisible();

    // 1. Generate CAD drawings and verify S-1 SVG preview renders
    await page.getByRole("button", { name: "Generate CAD Drawings" }).click();
    await expect(page.locator(".notice", { hasText: /Generated 3 AutoCAD sheet/i })).toBeVisible({ timeout: 20000 });
    await expect(page.locator("svg.cad-svg-canvas")).toBeVisible();
    await expect(page.locator('svg.cad-svg-canvas g[data-layer="S-TITLEBLK"]')).toBeVisible();

    // 2. Switch to S-2 and S-3 sheet tabs
    await page.getByRole("tab", { name: /S-2 ·/ }).click();
    await expect(page.locator(".geom-legend")).toContainText("S-2");
    await page.getByRole("tab", { name: /S-3 ·/ }).click();
    await expect(page.locator(".geom-legend")).toContainText("S-3");

    // 3. Toggle a CAD layer visibility checkbox in the sidebar
    const schedLayerToggle = page.locator(".cad-layer-item", { hasText: "S-SCHED" }).locator('input[type="checkbox"]');
    await schedLayerToggle.uncheck();
    await expect(page.locator('svg.cad-svg-canvas g[data-layer="S-SCHED"]')).toBeHidden();
    await schedLayerToggle.check();

    // 4. Download AutoCAD .dxf and vector PDF and verify valid headers / structure
    const [dxfDl] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Download DXF (.dxf)" }).click(),
    ]);
    const dxfText = fs.readFileSync(await dxfDl.path(), "utf-8");
    expect(dxfText).toContain("SECTION");
    expect(dxfText).toContain("S-TITLEBLK");
    expect(dxfText).toContain("EOF");

    const [cadPdfDl] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Download PDF (.pdf)" }).click(),
    ]);
    const cadPdfBytes = fs.readFileSync(await cadPdfDl.path());
    expect(cadPdfBytes.subarray(0, 5).toString("ascii")).toBe("%PDF-");

    guards.assertClean();
  });
});
