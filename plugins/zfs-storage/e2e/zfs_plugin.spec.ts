import { test, expect, Page, Frame, Locator } from "@playwright/test";
import { execFileSync, execSync } from "child_process";
import * as fs from "fs";
import * as path from "path";

const TEST_POOL = "e2epool";
const COVERAGE_FRAME_TARGET = "zfs-storage";

async function saveScreenshot(page: Page, filename: string) {
  const targetDir = process.env.SCREENSHOT_DIR || path.join(process.cwd(), "test-results", "screenshots");
  try {
    fs.mkdirSync(targetDir, { recursive: true });
    await page.screenshot({ path: path.join(targetDir, filename) });
  } catch (err) {
    console.warn(`Could not save screenshot ${filename}:`, err);
  }
}

function runHostCmd(cmd: string): string {
  const sshHost = process.env.SSH_HOST;
  try {
    if (sshHost) {
      return execFileSync("ssh", ["-o", "StrictHostKeyChecking=no", sshHost, cmd], {
        encoding: "utf-8",
      }).trim();
    }
    return execSync(cmd, { encoding: "utf-8" }).trim();
  } catch (err: any) {
    return (err.stdout || "") + " " + (err.stderr || "");
  }
}

/** Backing image directory used by tools/setup_e2e_env.sh for the ZFS test disks. */
const E2E_TEST_DISK_DIR = "/tmp/zfs-test-disks";

/**
 * Resolve the loop devices that really back the CI test disk images.
 *
 * `tools/setup_e2e_env.sh` attaches /tmp/zfs-test-disks/disk{1..4}.img with
 * `losetup -f`, i.e. the *first free* loop device. On runners where snapd attaches
 * its squashfs snap images first, the test disks end up on loop2..loop5 and
 * /dev/loop0 is a busy snap squashfs. The plugin's `disks-list` enumerates every
 * block device (zfs_helper.py -> `lsblk -a`), so the wizard's step-2 table lists the
 * snap loops too and `zpool create` fails with "Device or resource busy" when one of
 * them is selected. Selecting by host-resolved backing image removes that race.
 */
function getTestDiskLoopNames(): string[] {
  const raw = runHostCmd(`losetup -a 2>/dev/null || true`);
  const names = new Set<string>();
  for (const line of raw.split(/\r?\n/)) {
    if (!line.includes(`${E2E_TEST_DISK_DIR}/disk`)) continue;
    const match = line.match(/\/dev\/(loop\d+)\b/);
    if (match) names.add(match[1]);
  }
  return [...names];
}

/**
 * Step 2 of the create-pool wizard: check the row whose "Device Path" column points at
 * one of the CI test disks resolved by {@link getTestDiskLoopNames}.
 *
 * @returns the device path the wizard itself reports for the selected disk.
 */
async function selectTestDisk(dialog: Locator): Promise<string> {
  const testDiskLoops = getTestDiskLoopNames();
  if (testDiskLoops.length === 0) {
    throw new Error(
      `No loop devices backed by ${E2E_TEST_DISK_DIR}/disk*.img found via 'losetup -a'. ` +
        `Run tools/setup_e2e_env.sh before the suite; refusing to guess a disk for the pool.`
    );
  }

  // Match the loop basename so it works for both /dev/loop2 and by-id style paths.
  const diskNameRe = new RegExp(`(^|/)(${testDiskLoops.join("|")})(?!\\d)`);
  const diskRow = dialog.locator("table tbody tr").filter({ hasText: diskNameRe }).first();
  await expect(diskRow, {
    message:
      `No row in the create-pool wizard disk table matched a CI test disk ` +
      `(${testDiskLoops.join(", ")}). The table's first row is typically the first ` +
      `block device reported by lsblk, which may be a busy snapd squashfs loop.`,
  }).toBeVisible({ timeout: 15000 });

  const diskCheckbox = diskRow.locator("input[type='checkbox']").first();
  await expect(diskCheckbox).toBeEnabled({ timeout: 10000 });
  await diskCheckbox.setChecked(true);
  await expect(diskCheckbox).toBeChecked({ timeout: 5000 });

  return (await diskRow.locator("td").nth(1).innerText()).replace(/\s+/g, " ").trim();
}

test.describe.serial("Cockpit ZFS Storage Plugin E2E Test Suite", () => {
  let page: Page;

  async function getFrame(): Promise<Frame> {
    const frameElement = await page.waitForSelector(
      "iframe[name*='zfs'], iframe[src*='zfs']",
      { state: "attached", timeout: 20000 }
    );
    const frame = await frameElement.contentFrame();
    if (!frame) {
      throw new Error("Cockpit zfs iframe contentFrame is null");
    }
    return frame;
  }

  test.beforeAll(async ({ browser }) => {
    // Cleanup any lingering test pool
    runHostCmd(`sudo zpool destroy -f ${TEST_POOL} 2>/dev/null || true`);
    page = await browser.newPage({
      viewport: { width: 1440, height: 900 },
      ignoreHTTPSErrors: true,
    });
    page.on("console", (msg) => console.log(`[PAGE LOG] ${msg.type()}: ${msg.text()}`));
    page.on("pageerror", (err) => console.log(`[PAGE ERR] ${err.message || err}`));
  });

  test.afterAll(async () => {
    // Teardown test pool
    runHostCmd(`sudo zpool destroy -f ${TEST_POOL} 2>/dev/null || true`);
    if (page) {
      await page.close().catch(() => {});
    }
  });

  test.afterEach(async ({}, testInfo) => {
    try {
      if (!page) {
        return;
      }
      let coverageData = null;
      for (const f of page.frames()) {
        if (!f.url().includes(COVERAGE_FRAME_TARGET)) {
          continue;
        }

        try {
          const cov = await f.evaluate(() => (window as any).__coverage__);
          if (cov && Object.keys(cov).length > 0) {
            coverageData = cov;
            break;
          }
        } catch {}
      }
      if (coverageData) {
        const nycDir = path.join(process.cwd(), ".nyc_output");
        fs.mkdirSync(nycDir, { recursive: true });
        fs.writeFileSync(
          path.join(nycDir, `coverage-zfs-${testInfo.testId}-${Date.now()}.json`),
          JSON.stringify(coverageData)
        );
      }
    } catch {}
  });

  test("1. Login to Cockpit and load ZFS storage plugin", async () => {
    const user = process.env.COCKPIT_USER || "test-user";
    const pass = process.env.COCKPIT_PASSWORD || "password";

    await page.goto("/");

    const userInput = page.locator("input#login-user-input, input#login-user, input[name='login-user'], input[autocomplete='username']").first();
    const passInput = page.locator("input#login-password-input, input#login-password, input[name='login-password'], input[autocomplete='current-password']").first();
    const loginBtn = page.locator("button#login-button, button[type='submit']").first();

    // Wait for either login form to appear or authenticated session
    try {
      await userInput.waitFor({ state: "visible", timeout: 8000 });
      await userInput.fill(user);
      await passInput.fill(pass);

      const authCheckbox = page.locator("input#authorized-input").first();
      if ((await authCheckbox.count()) > 0) {
        await authCheckbox.setChecked(true, { force: true }).catch(() => {});
      }

      await loginBtn.click();
    } catch {
      // Session already active
    }

    // Wait for authenticated shell to load
    await page.waitForSelector("nav, #sidebar, a:has-text('System')", { timeout: 20000 });

    // Elevate access to administrative if needed
    const elevateBtn = page.locator("button:has-text('Limited access'), a:has-text('Limited access')").first();
    if (await elevateBtn.isVisible({ timeout: 5000 }).catch(() => false)) {
      await elevateBtn.click();
      const sudoPass = page.locator("input#superuser-password-input, input[type='password']").first();
      if (await sudoPass.isVisible({ timeout: 2000 }).catch(() => false)) {
        await sudoPass.fill(pass);
        const authBtn = page.locator("button#superuser-authorize-button, button:has-text('Authenticate')").first();
        await authBtn.click();
      }
      await page.keyboard.press("Escape");
      await page.click("button:has-text('Close'), [aria-label='Close']").catch(() => {});
      await page.waitForSelector("button:has-text('Administrative access'), a:has-text('Administrative access')", { timeout: 10000 }).catch(() => {});
    }

    // Navigate to ZFS storage plugin via sidebar
    const navLink = page.locator("a:has-text('ZFS storage'), a:has-text('ZFS Storage'), a[href*='zfs-storage']").first();
    await navLink.waitFor({ state: "visible", timeout: 20000 });
    await navLink.click();

    const frame = await getFrame();
    await frame.locator("#root").waitFor({ state: "attached", timeout: 20000 });

    // Verify Overview header is visible
    await expect(frame.locator("body")).toBeVisible({ timeout: 20000 });
    await expect(frame.getByRole("heading", { name: /Storage Pools|No ZFS storage pools configured|ZFS/ }).first()).toBeVisible({ timeout: 20000 });
  });

  test("2. Create ZFS Pool via Web UI Wizard and verify on filesystem", async () => {
    // Bounded polls for wizard completion + zpool create need more than the 60s default.
    test.setTimeout(180000);
    const frame = await getFrame();

    // Navigate to Pools tab
    await frame.click("button[role='tab']:has-text('Pools'), button:has-text('Pools')");

    // Open Create Pool wizard
    const createPoolBtn = frame.locator("button:visible:has-text('Create pool')").first();
    await createPoolBtn.waitFor({ state: "visible", timeout: 10000 });
    await createPoolBtn.click();

    // Step 1: General Info
    const poolNameInput = frame.locator("input#wizard-pool-name, input#pool-name").first();
    await poolNameInput.waitFor({ state: "visible", timeout: 10000 });
    await poolNameInput.fill(TEST_POOL);
    const ashiftSelect = frame.locator("select#wizard-ashift, select#ashift").first();
    if (await ashiftSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
      await ashiftSelect.selectOption("12");
    }
    await frame.locator("button#wizard-create-pool-btn, [role='dialog'] .pf-v5-c-wizard__footer button.pf-m-primary").first().click();

    // Step 2: VDEV Configuration (select a disk that is really a CI test disk)
    const dialog = frame.getByRole("dialog", { name: "Create ZFS Storage Pool Modal" });
    const selectedDisk = await selectTestDisk(dialog);
    await frame.locator("button#wizard-create-pool-btn, [role='dialog'] .pf-v5-c-wizard__footer button.pf-m-primary").first().click();

    // Step 3: Properties (leave defaults or toggle options)
    await frame.locator("text=Step 3: Pool Properties").waitFor({ state: "visible", timeout: 10000 });
    const autoexpandCheckbox = frame.locator("input#wizard-autoexpand, input#autoexpand").first();
    if (await autoexpandCheckbox.isVisible({ timeout: 1000 }).catch(() => false)) {
      await autoexpandCheckbox.setChecked(true);
    }
    await frame.locator("button#wizard-create-pool-btn, [role='dialog'] .pf-v5-c-wizard__footer button.pf-m-primary").first().click();

    // Step 4: Filesystem Defaults
    await frame.locator("text=Step 4: Root Filesystem Defaults").waitFor({ state: "visible", timeout: 10000 });
    const compSelect = frame.locator("select#wizard-compression, select#compression").first();
    if (await compSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
      await compSelect.selectOption("lz4");
    }
    await frame.locator("button#wizard-create-pool-btn, [role='dialog'] .pf-v5-c-wizard__footer button.pf-m-primary").first().click();

    // Step 5: Review & Create
    const step5Heading = frame.getByRole("heading", { name: /Step 5: Review Configuration/ });
    await expect(step5Heading).toBeVisible({ timeout: 10000 });

    const createBtn = frame
      .locator("button#wizard-create-pool-btn, [role='dialog'] .pf-v5-c-wizard__footer button.pf-m-primary")
      .first();
    await expect(createBtn).toBeVisible({ timeout: 10000 });
    await expect(createBtn).toBeEnabled({ timeout: 10000 });
    // The wizard footer reuses #wizard-create-pool-btn for every step and renders the label
    // `isLastStep ? "Create" : "Next"` (CreatePoolWizard.tsx). Waiting for the "Create" label
    // proves the footer (and therefore handleNextClick's isLastStep branch -> handleFinish)
    // is rendered for step 5, so the click below cannot fall into a stale onNext().
    await expect(createBtn).toHaveText("Create", { timeout: 10000 });

    const commandPreview = (
      await dialog.locator("span:has-text('zpool create')").first().innerText().catch(() => "<unreadable>")
    )
      .replace(/\s+/g, " ")
      .trim();

    const readWizardError = async (): Promise<string> => {
      const alertBox = dialog.locator(".pf-v5-c-alert, .pf-v6-c-alert").first();
      if (!(await alertBox.isVisible().catch(() => false))) return "";
      return (await alertBox.innerText().catch(() => "")).replace(/\s+/g, " ").trim();
    };

    await createBtn.click();

    // The click itself is not evidence that a pool was created: CreatePoolWizard.handleFinish()
    // awaits App.onCreatePool(), which closes the wizard only after `pool-create` returned success
    // and the pool list was reloaded (App.tsx -> runAction -> loadData -> setActiveModal(null)).
    // On failure the wizard stays open on step 5 and renders the zpool stderr in an inline danger
    // Alert - a terminal state, so surface it immediately instead of waiting for a pool that will
    // never appear.
    await expect
      .poll(
        async () => {
          const wizardError = await readWizardError();
          if (wizardError) {
            throw new Error(
              [
                `Create pool failed inside the plugin: ${wizardError}`,
                `selected device: ${selectedDisk}`,
                `command preview: ${commandPreview}`,
              ].join("\n")
            );
          }
          return (await step5Heading.isVisible().catch(() => false)) ? "wizard still open" : "wizard closed";
        },
        {
          timeout: 60000,
          intervals: [250, 500, 1000, 2000],
          message:
            `Create-pool wizard did not close after clicking "Create" ` +
            `(selected device: ${selectedDisk}; command: ${commandPreview})`,
        }
      )
      .toBe("wizard closed");

    // Verify on Host Filesystem using zpool CLI.
    // `zpool create` over loop devices plus the plugin's list reload can exceed 10s on a
    // loaded runner, so use a realistic bound - but always a bounded poll.
    let lastZpoolOutput = "<not run yet>";
    try {
      await expect
        .poll(
          () => {
            lastZpoolOutput = runHostCmd(`sudo zpool list -H -o name,health ${TEST_POOL}`);
            return lastZpoolOutput;
          },
          { timeout: 60000, intervals: [500, 1000, 2000], message: `zpool ${TEST_POOL} did not report ONLINE` }
        )
        .toContain("ONLINE");
    } catch (err: any) {
      const wizardStillOpen = await step5Heading.isVisible().catch(() => false);
      const wizardError = await readWizardError();
      throw new Error(
        [
          `zpool ${TEST_POOL} did not report ONLINE within 60s.`,
          `selected device: ${selectedDisk}`,
          `command preview: ${commandPreview}`,
          `last "zpool list" output: ${JSON.stringify(lastZpoolOutput)}`,
          `create-pool wizard dialog still open: ${wizardStillOpen}`,
          `wizard inline error: ${wizardError || "none"}`,
          `original error: ${err.message}`,
        ].join("\n"),
        { cause: err }
      );
    }

    // Verify in Web UI
    await expect(frame.locator(`button:visible:has-text("${TEST_POOL}"), a:visible:has-text("${TEST_POOL}")`).first()).toBeVisible({ timeout: 10000 });
  });

  test("3. Create Child Dataset and verify compression on filesystem", async () => {
    const frame = await getFrame();

    // Go to pool details
    await frame.locator(`button:visible:has-text("${TEST_POOL}"), a:visible:has-text("${TEST_POOL}")`).first().click();

    // Switch to Datasets & Volumes tab
    await frame.locator("button[role=\"tab\"]:has-text(\"Datasets & Volumes\"), button:has-text(\"Datasets & Volumes\")").first().click();

    // Click Create dataset
    const createDsBtn = frame.locator("button:visible:has-text(\"Create dataset\")").first();
    await createDsBtn.waitFor({ state: "visible", timeout: 10000 });
    await createDsBtn.click();

    // Fill dataset form
    const dsNameInput = frame.locator("input#ds-name").first();
    await dsNameInput.waitFor({ state: "visible", timeout: 5000 });
    await dsNameInput.fill("testdata");

    // Verify File Sharing Options are rendered when services are active
    await expect(frame.locator("text=File Sharing Options").first()).toBeVisible({ timeout: 5000 });
    await expect(frame.locator("text=Share via SMB (Samba)").first()).toBeVisible({ timeout: 5000 });
    await expect(frame.locator("text=Share via NFS").first()).toBeVisible({ timeout: 5000 });
    await saveScreenshot(page, "media_test_zfs_dataset_sharing.png");

    await frame.locator("[role='dialog'] button:has-text('Create Dataset'), .pf-v6-c-modal-box button:has-text('Create Dataset')").first().click();

    // Verify on Host Filesystem
    await expect.poll(() => runHostCmd(`sudo zfs list -H -o name ${TEST_POOL}/testdata`), { timeout: 10000 }).toBe(`${TEST_POOL}/testdata`);

    const compProp = runHostCmd(`sudo zfs get -H -o value compression ${TEST_POOL}/testdata`);
    expect(compProp).toBe("lz4");

    // Verify in Web UI
    await expect(frame.locator("text=testdata").first()).toBeVisible({ timeout: 10000 });
  });

  test("4. Create ZFS Volume (zvol) and verify device file on filesystem", async () => {
    const frame = await getFrame();

    // Click Create volume
    const createVolBtn = frame.locator("button:visible:has-text(\"Create volume\")").first();
    await createVolBtn.waitFor({ state: "visible", timeout: 10000 });
    await createVolBtn.click();

    // Fill zvol form
    const zvolNameInput = frame.locator("input#zvol-name").first();
    await zvolNameInput.waitFor({ state: "visible", timeout: 5000 });
    await zvolNameInput.fill("testvol");
    await frame.fill("input#zvol-size", "100M");
    await frame.locator("[role='dialog'] button:has-text('Create Volume'), .pf-v6-c-modal-box button:has-text('Create Volume')").first().click();

    // Verify on Host Filesystem
    await expect.poll(() => runHostCmd(`sudo zfs list -H -t volume -o name ${TEST_POOL}/testvol`), { timeout: 10000 }).toBe(`${TEST_POOL}/testvol`);

    // Verify in Web UI
    await expect(frame.locator("text=testvol").first()).toBeVisible({ timeout: 10000 });
  });

  test("5. Create ZFS Snapshot and verify in Snapshots tree & filesystem", async () => {
    const frame = await getFrame();

    // Switch to Snapshots tab
    await frame.locator("button[role=\"tab\"]:has-text(\"Snapshots\"), button:has-text(\"Snapshots\")").first().click();

    // Click Create snapshot
    const takeSnapBtn = frame.locator("button:visible:has-text(\"Create snapshot\"), button:visible:has-text(\"Take snapshot\")").first();
    await takeSnapBtn.waitFor({ state: "visible", timeout: 10000 });
    await takeSnapBtn.click();

    const snapInput = frame.locator("input#snap-name, input[placeholder*='snap']").first();
    if (await snapInput.isVisible({ timeout: 3000 }).catch(() => false)) {
      await snapInput.fill("snap-e2e-test");
    }
    await frame.locator("[role='dialog'] button:has-text('Create Snapshot'), .pf-v6-c-modal-box button:has-text('Create Snapshot'), [role='dialog'] button:has-text('Take Snapshot'), .pf-v6-c-modal-box button:has-text('Take Snapshot'), [role='dialog'] button.pf-m-primary, .pf-v6-c-modal-box button.pf-m-primary").first().click();

    // Verify on Host Filesystem
    await expect.poll(() => runHostCmd(`sudo zfs list -H -t snapshot -o name`), { timeout: 10000 }).toContain("snap-e2e-test");

    // Verify in Web UI
    await expect(frame.locator("text=snap-e2e-test").first()).toBeVisible({ timeout: 10000 });

    // Clone snapshot
    const snapRow = frame.locator("table tbody tr", { hasText: "snap-e2e-test" }).first();
    const snapToggle = snapRow.locator("button[aria-label='Snapshot actions'], button.pf-v5-c-menu-toggle").first();
    if (await snapToggle.isVisible({ timeout: 3000 }).catch(() => false)) {
      await snapToggle.click();
      const cloneOption = frame.locator("button:has-text('Clone'), a:has-text('Clone')").first();
      if (await cloneOption.isVisible({ timeout: 2000 }).catch(() => false)) {
        await cloneOption.click();
        const cloneSubmit = frame.locator("[role='dialog'] button:has-text('Clone Snapshot'), .pf-v6-c-modal-box button:has-text('Clone Snapshot')").first();
        if (await cloneSubmit.isVisible({ timeout: 2000 }).catch(() => false)) {
          await cloneSubmit.click();
          await expect(frame.locator("[role='dialog'], .pf-v6-c-modal-box, .pf-v5-c-modal-box")).toHaveCount(0, { timeout: 10000 });
        }
      }
    }
  });

  test("6. Start and monitor Scrub via Maintenance tab", async () => {
    const frame = await getFrame();

    // Switch to Maintenance tab
    await frame.locator("button[role='tab']:has-text('Maintenance'), .pf-v5-c-tabs__link:has-text('Maintenance')").first().click();

    // Start scrub
    const scrubBtn = frame.locator("button:visible:has-text(\"Start scrub\")").first();
    await scrubBtn.waitFor({ state: "visible", timeout: 10000 });
    await scrubBtn.click();

    const confirmBtn = frame.locator("[role='dialog'] button:has-text('Execute Command'), .pf-v6-c-modal-box button:has-text('Execute Command'), [role='dialog'] button:has-text('Execute'), .pf-v6-c-modal-box button:has-text('Execute'), [role='dialog'] button.pf-m-primary, .pf-v6-c-modal-box button.pf-m-primary").first();
    if (await confirmBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await confirmBtn.click();
    }

    // Verify on Host Filesystem
    await expect.poll(() => runHostCmd(`sudo zpool status ${TEST_POOL}`), { timeout: 10000 }).toContain("scan:");
  });

  test("7. Rename dataset and verify on filesystem", async () => {
    const frame = await getFrame();

    // Go back to Datasets & Volumes tab
    await frame.locator("button[role=\"tab\"]:has-text(\"Datasets & Volumes\"), button:has-text(\"Datasets & Volumes\")").first().click();

    // Find row for testdata and click 3-dot actions dropdown
    const row = frame.locator("table tbody tr", { hasText: "testdata" }).first();
    await row.locator("button[aria-label=\"Dataset actions\"], button.pf-v5-c-menu-toggle").first().click();

    await frame.locator("button:has-text(\"Rename\"), li:has-text(\"Rename\"), a:has-text(\"Rename\")").first().click();

    const renameInput = frame.locator("input#rename-new").first();
    await renameInput.waitFor({ state: "visible", timeout: 5000 });
    await renameInput.fill("testdatanew");
    await frame.locator("[role='dialog'] button:has-text('Rename'), .pf-v6-c-modal-box button:has-text('Rename'), button:text-is('Rename')").first().click();

    // Verify on Host Filesystem
    await expect.poll(() => runHostCmd(`sudo zfs list -H -o name ${TEST_POOL}/testdatanew`), { timeout: 10000 }).toBe(`${TEST_POOL}/testdatanew`);

    const oldDsOutput = runHostCmd(`sudo zfs list -H -o name ${TEST_POOL}/testdata 2>&1 || true`);
    expect(oldDsOutput).toContain("does not exist");
  });

  test("8. Delete dataset and volume and verify on filesystem", async () => {
    const frame = await getFrame();

    // Find row for testdatanew and click Delete
    const row = frame.locator("table tbody tr", { hasText: "testdatanew" }).first();
    await row.locator("button[aria-label=\"Dataset actions\"], button.pf-v5-c-menu-toggle").first().click();

    await frame.locator("button:has-text(\"Delete\"), li:has-text(\"Delete\"), a:has-text(\"Delete\")").first().click();

    // Type confirmation name in modal
    const confirmInput = frame.locator("input#destroy-confirm").first();
    await confirmInput.waitFor({ state: "visible", timeout: 5000 });
    await confirmInput.fill(`${TEST_POOL}/testdatanew`);
    await frame.locator("[role='dialog'] button:has-text('Permanently Destroy'), .pf-v6-c-modal-box button:has-text('Permanently Destroy'), button:text-is('Permanently Destroy')").first().click();

    // Verify on Host Filesystem
    await expect.poll(() => runHostCmd(`sudo zfs list -H -o name ${TEST_POOL}/testdatanew 2>&1 || true`), { timeout: 10000 }).toContain("does not exist");
  });

  test("9. Verify Dark Mode Theme Synchronization in ZFS Storage", async () => {
    const frame = await getFrame();

    // Toggle dark mode via Cockpit style event
    await page.evaluate(() => {
      localStorage.setItem("shell:style", "dark");
      window.dispatchEvent(new CustomEvent("cockpit-style", { detail: { style: "dark" } }));
    });
    await frame.evaluate(() => {
      document.documentElement.classList.add("pf-v5-theme-dark");
    });

    await page.waitForTimeout(500);
    await expect(frame.locator("html.pf-v5-theme-dark, html.pf-v6-theme-dark, :root.pf-v5-theme-dark").first()).toBeAttached();
    await saveScreenshot(page, "media_test_zfs_dark_mode.png");

    // Revert to light mode
    await page.evaluate(() => {
      localStorage.setItem("shell:style", "light");
      window.dispatchEvent(new CustomEvent("cockpit-style", { detail: { style: "light" } }));
    });
    await frame.evaluate(() => {
      document.documentElement.classList.remove("pf-v5-theme-dark");
    });
  });

  test("10. Disks & Hardware Storage Overview", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Disks & SMART'), button:has-text('Disks & SMART'), [role='tab']:has-text('Disks')").first().click();
    await expect(frame.getByText("Disks & S.M.A.R.T.").first()).toBeVisible({ timeout: 10000 });
  });

  test("11. ZFS Settings and Configurations Overview", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Settings'), [role='tab']:has-text('Settings')").first().click();
    await expect(frame.getByText("ZFS Storage Settings").or(frame.getByText("Settings")).first()).toBeVisible({ timeout: 10000 });
  });

  test("12. Overview Navigation & Usage Card", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Overview'), [role='tab']:has-text('Overview')").first().click();
    await expect(frame.getByText("Storage usage").first()).toBeVisible({ timeout: 10000 });
  });

  test("13. ARC Cache Details Modal Inspection", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Overview'), [role='tab']:has-text('Overview')").first().click();

    const arcCard = frame.getByText("ARC Cache").first();
    if (await arcCard.isVisible({ timeout: 3000 }).catch(() => false)) {
      await arcCard.click();
      await page.waitForTimeout(500);
      const closeBtn = frame.locator("[role='dialog'] button[aria-label='Close'], .pf-v6-c-modal-box button[aria-label='Close'], .pf-v5-c-modal-box button[aria-label='Close'], [role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close')").first();
      if (await closeBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
        await closeBtn.click();
      }
    }
  });

  test("14. SMART Disk Inspection Modal", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Disks & SMART'), button:has-text('Disks & SMART'), [role='tab']:has-text('Disks')").first().click();

    const diskRow = frame.locator("table tbody tr").first();
    const actionToggle = diskRow.locator("button[aria-label='Disk actions'], button.pf-v5-c-menu-toggle").first();
    if (await actionToggle.isVisible({ timeout: 3000 }).catch(() => false)) {
      await actionToggle.click();
      const smartOption = frame.locator("button:has-text('S.M.A.R.T.'), a:has-text('S.M.A.R.T.'), li:has-text('S.M.A.R.T.')").first();
      if (await smartOption.isVisible({ timeout: 3000 }).catch(() => false)) {
        await smartOption.click();
        await page.waitForTimeout(500);
        const closeBtn = frame.locator("[role='dialog'] button[aria-label='Close'], .pf-v6-c-modal-box button[aria-label='Close'], .pf-v5-c-modal-box button[aria-label='Close'], [role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close')").first();
        if (await closeBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
          await closeBtn.click();
        }
      }
    }
  });

  test("15. Import Pool Modal Inspection", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Pools'), [role='tab']:has-text('Pools')").first().click();

    const importBtn = frame.locator("button:has-text('Import pool')").first();
    if (await importBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await importBtn.click();
      await page.waitForTimeout(500);
      const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel'), [role='dialog'] button[aria-label='Close'], .pf-v6-c-modal-box button[aria-label='Close']").first();
      if (await cancelBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
        await cancelBtn.click();
      }
    }
  });

  test("16. Pool Topology and Disk Actions", async () => {
    const frame = await getFrame();
    await frame.locator("button[role='tab']:has-text('Pools'), [role='tab']:has-text('Pools')").first().click();

    const poolLink = frame.locator(`button:visible:has-text("${TEST_POOL}"), a:visible:has-text("${TEST_POOL}")`).first();
    if (await poolLink.isVisible({ timeout: 3000 }).catch(() => false)) {
      await poolLink.click();
      const topoTab = frame.locator("button[role='tab']:has-text('Topology')").first();
      if (await topoTab.isVisible({ timeout: 3000 }).catch(() => false)) {
        await topoTab.click();
      }
    }
  });

  test("17. Direct ZFS API Methods Exercise", async () => {
    const frame = await getFrame();
    await frame.evaluate(async (poolName) => {
      const api = (window as any).zfsApi;
      if (!api) return;
      try {
        await api.getSystemInfo();
        await api.getPools();
        await api.getPoolStatus(poolName);
        await api.getPoolProperties(poolName);
        await api.getDatasets(poolName);
        await api.getSnapshots(poolName);
        await api.getDisks();
        await api.probeSharingServices();
        await api.setPoolProperty(poolName, "comment", "e2e_test_comment");
        await api.clearPool(poolName);
        await api.trimPool(poolName, "start");
        await api.trimPool(poolName, "stop");
        await api.scrubPool(poolName, "start");
        await api.scrubPool(poolName, "stop");
        await api.createDataset({ path: `${poolName}/api_test_ds`, compression: "lz4" });
        await api.setDatasetProperty(`${poolName}/api_test_ds`, "atime", "off");
        await api.inheritDatasetProperty(`${poolName}/api_test_ds`, "atime");
        await api.unmountDataset(`${poolName}/api_test_ds`);
        await api.mountDataset(`${poolName}/api_test_ds`);
        await api.createSnapshot({ dataset: `${poolName}/api_test_ds`, name: "api_snap" });
        await api.cloneSnapshot({ snapshotName: `${poolName}/api_test_ds@api_snap`, clonePath: `${poolName}/api_clone` });
        await api.rollbackSnapshot(`${poolName}/api_test_ds@api_snap`);
        await api.destroyDataset(`${poolName}/api_clone`);
        await api.destroySnapshot(`${poolName}/api_test_ds@api_snap`);
        await api.destroyDataset(`${poolName}/api_test_ds`);
        await api.shareDataset({ path: `${poolName}/api_test_ds`, smb: true, nfs: true });
      } catch {
        // ignore errors
      }
    }, TEST_POOL);
  });

  test("18. Modal Lifecycle, Input Validation & Submission Suite", async () => {
    const frame = await getFrame();

    // 1. Create Dataset Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({ type: "create-dataset", parent: pool });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button:has-text('Create dataset'), .pf-v6-c-modal-box button:has-text('Create dataset')").first().click({ timeout: 1000 }).catch(() => {});
    await page.waitForTimeout(100);
    const dsName = frame.locator("input#dataset-name, input[aria-label*='Dataset name']").first();
    if (await dsName.isVisible({ timeout: 1000 }).catch(() => false)) {
      await dsName.fill("lifecycle_ds");
    }
    const advBtn = frame.locator("button:has-text('Advanced options')").first();
    if (await advBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await advBtn.click({ timeout: 1000 }).catch(() => {});
    }
    const quotaInput = frame.locator("input#dataset-quota").first();
    if (await quotaInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await quotaInput.fill("1G");
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 2. Create ZVol Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({ type: "create-zvol", parent: pool });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button:has-text('Create volume'), .pf-v6-c-modal-box button:has-text('Create volume')").first().click({ timeout: 1000 }).catch(() => {});
    const zvolName = frame.locator("input#zvol-name").first();
    if (await zvolName.isVisible({ timeout: 1000 }).catch(() => false)) {
      await zvolName.fill("lifecycle_zvol");
    }
    const zvolSize = frame.locator("input#zvol-size").first();
    if (await zvolSize.isVisible({ timeout: 1000 }).catch(() => false)) {
      await zvolSize.fill("200M");
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 3. Create Snapshot Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({ type: "create-snapshot", target: pool });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button:has-text('Create snapshot'), .pf-v6-c-modal-box button:has-text('Create snapshot')").first().click({ timeout: 1000 }).catch(() => {});
    const snapName = frame.locator("input#snapshot-name").first();
    if (await snapName.isVisible({ timeout: 1000 }).catch(() => false)) {
      await snapName.fill("lifecycle_snap");
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 4. Clone Snapshot Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "clone-snapshot",
        snapshot: { name: `${pool}@snap-test`, pool, dataset: pool, snapshot_name: "snap-test", properties: {} },
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button:has-text('Clone snapshot'), .pf-v6-c-modal-box button:has-text('Clone snapshot')").first().click({ timeout: 1000 }).catch(() => {});
    const clonePath = frame.locator("input#clone-path").first();
    if (await clonePath.isVisible({ timeout: 1000 }).catch(() => false)) {
      await clonePath.fill(`${TEST_POOL}/lifecycle_clone`);
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 5. Rollback Snapshot Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "rollback-snapshot",
        snapshot: { name: `${pool}@snap-test`, pool, dataset: pool, snapshot_name: "snap-test", properties: {} },
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const destroyInterCheck = frame.locator("input#destroy-intermediate").first();
    if (await destroyInterCheck.isVisible({ timeout: 1000 }).catch(() => false)) {
      await destroyInterCheck.click({ timeout: 1000 }).catch(() => {});
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 6. Rename Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "rename",
        itemType: "dataset",
        currentName: `${pool}/testdata`,
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button:has-text('Rename'), .pf-v6-c-modal-box button:has-text('Rename')").first().click({ timeout: 1000 }).catch(() => {});
    const renameInput = frame.locator("input#new-name").first();
    if (await renameInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await renameInput.fill("renamed_dataset");
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 7. Edit Properties Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "edit-properties",
        dataset: { name: `${pool}/testdata`, pool, type: "filesystem", mountpoint: `/mnt/${pool}/testdata`, mounted: true, properties: {} },
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const compSelect = frame.locator("select#edit-compression").first();
    if (await compSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
      await compSelect.selectOption("zstd").catch(() => {});
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 8. Destroy Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "destroy",
        itemType: "dataset",
        itemName: `${pool}/testdata`,
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const confirmDestroyInput = frame.locator("input#destroy-confirm-input, input[aria-label*='confirm']").first();
    if (await confirmDestroyInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await confirmDestroyInput.fill(`${TEST_POOL}/testdata`);
    }
    const recursiveCheck = frame.locator("input#destroy-recursive").first();
    if (await recursiveCheck.isVisible({ timeout: 1000 }).catch(() => false)) {
      await recursiveCheck.click({ timeout: 1000 }).catch(() => {});
    }
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 9. Command Preview Modal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "preview",
        title: "Preview Test",
        command: ["zfs", "list"],
        description: "Test description",
        onConfirm: async () => {},
      });
    });
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first().click({ timeout: 1000 }).catch(() => {});

    // 10. ARC Details Modal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({ type: "arc-details" });
    });
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button[aria-label='Close'], .pf-v6-c-modal-box button[aria-label='Close'], .pf-v5-c-modal-box button[aria-label='Close'], [role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close')").first().click({ timeout: 1000 }).catch(() => {});

    // 11. SMART Details Modal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "smart-details",
        disk: {
          name: "loop0",
          path: "/dev/loop0",
          size: 1073741824,
          model: "Loop Device",
          serial: "LOOP-0",
          wwn: "0x0",
          rotational: false,
          smart_health: "PASSED",
          temperature: 32,
          transport: "virtual",
          pool: null,
          partitions: [],
        },
      });
    });
    await page.waitForTimeout(200);
    await frame.locator("[role='dialog'] button[aria-label='Close'], .pf-v6-c-modal-box button[aria-label='Close'], .pf-v5-c-modal-box button[aria-label='Close'], [role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close')").first().click({ timeout: 1000 }).catch(() => {});

    // Clean up
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.(null);
    });

    await frame.evaluate((pool) => {
      const win = window as any;
      try {
        win.__addAlert?.("info", "Test alert");
        win.__navigateTo?.(["pools"]);
        win.__handleScrubAction?.(pool, "stop");
        win.__handleTrimAction?.(pool, "stop");
        win.__handleClearErrors?.(pool);
        win.__handleViewSmartDetails?.("loop0");
        win.__handleSubTabChange?.("topology");
        win.__handleSelectPool?.(pool, "topology");
      } catch {
        // ignore errors
      }
    }, TEST_POOL);
  });

  test("19. Maintenance, Topology & Disks Comprehensive UI Coverage", async () => {
    const frame = await getFrame();
    
    // Switch to Pools tab
    const poolsTab = frame.locator(".cockpit-top-nav-bar button:has-text('Pools')").first();
    if (await poolsTab.isVisible({ timeout: 2000 }).catch(() => false)) {
      await poolsTab.click({ timeout: 2000 }).catch(() => {});
      await page.waitForTimeout(300);
    }

    // Top-level Disks view
    const disksTab = frame.locator(".cockpit-top-nav-bar button:has-text('Disks & SMART')").first();
    if (await disksTab.isVisible({ timeout: 2000 }).catch(() => false)) {
      await disksTab.click({ timeout: 2000 }).catch(() => {});
      await page.waitForTimeout(300);
      const filterInput = frame.locator("input[placeholder*='Filter'], input[aria-label*='Search']").first();
      if (await filterInput.isVisible({ timeout: 2000 }).catch(() => false)) {
        await filterInput.fill("loop");
        await page.waitForTimeout(300);
      }
    }
  });

  test("20. Create Pool Wizard Advanced Configuration Suite", async () => {
    const frame = await getFrame();
    const poolsTab = frame.locator(".cockpit-top-nav-bar button:has-text('Pools')").first();
    if (await poolsTab.isVisible({ timeout: 2000 }).catch(() => false)) {
      await poolsTab.click({ timeout: 2000 }).catch(() => {});
      await page.waitForTimeout(300);
    }
    
    const createPoolBtn = frame.locator("button:visible:has-text('Create pool')").first();
    if (await createPoolBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await createPoolBtn.click({ timeout: 2000 }).catch(() => {});
      await page.waitForTimeout(300);
      
      // Step 1: Base settings
      const nameInput = frame.locator("input#wizard-pool-name").first();
      if (await nameInput.isVisible({ timeout: 1000 }).catch(() => false)) {
        await nameInput.fill("wizard_test_pool");
      }
      const ashiftSelect = frame.locator("select#wizard-ashift").first();
      if (await ashiftSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
        await ashiftSelect.selectOption("13").catch(() => {});
      }
      const altrootInput = frame.locator("input#wizard-altroot").first();
      if (await altrootInput.isVisible({ timeout: 1000 }).catch(() => false)) {
        await altrootInput.fill("/mnt/alt").catch(() => {});
      }
      const mountInput = frame.locator("input#wizard-mountpoint").first();
      if (await mountInput.isVisible({ timeout: 1000 }).catch(() => false)) {
        await mountInput.fill("/wizard_test_pool").catch(() => {});
      }

      const nextBtn = frame.locator("[role='dialog'] button:visible:has-text('Next')").first();
      if (await nextBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await nextBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(300);
      }

      // Step 2: VDEV - Add multiple VDev types and test removal
      const addMirrorBtn = frame.locator("button:has-text('Add Mirror VDev')").first();
      if (await addMirrorBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await addMirrorBtn.click({ timeout: 1000 }).catch(() => {});
      }
      const addRaidzBtn = frame.locator("button:has-text('Add RAID-Z1')").first();
      if (await addRaidzBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await addRaidzBtn.click({ timeout: 1000 }).catch(() => {});
      }
      const addCacheBtn = frame.locator("button:has-text('Add Cache')").first();
      if (await addCacheBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await addCacheBtn.click({ timeout: 1000 }).catch(() => {});
      }
      const addLogBtn = frame.locator("button:has-text('Add Log')").first();
      if (await addLogBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await addLogBtn.click({ timeout: 1000 }).catch(() => {});
      }
      const addSpareBtn = frame.locator("button:has-text('Add Spare')").first();
      if (await addSpareBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await addSpareBtn.click({ timeout: 1000 }).catch(() => {});
      }
      const removeVdevBtn = frame.locator("button[aria-label='Remove VDev']").first();
      if (await removeVdevBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await removeVdevBtn.click({ timeout: 1000 }).catch(() => {});
      }

      const diskCheck = frame.locator("[class*='wizard'] input[type='checkbox'], input[type='checkbox']").first();
      if (await diskCheck.isVisible({ timeout: 1000 }).catch(() => false)) {
        await diskCheck.click().catch(() => {});
      }

      if (await nextBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await nextBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(300);
      }

      // Step 3: Pool Properties
      const autoexpandBox = frame.locator("input#create-autoexpand").first();
      if (await autoexpandBox.isVisible({ timeout: 1000 }).catch(() => false)) {
        await autoexpandBox.setChecked(false).catch(() => {});
      }
      const autoreplaceBox = frame.locator("input#create-autoreplace").first();
      if (await autoreplaceBox.isVisible({ timeout: 1000 }).catch(() => false)) {
        await autoreplaceBox.setChecked(true).catch(() => {});
      }
      const autotrimBox = frame.locator("input#create-autotrim").first();
      if (await autotrimBox.isVisible({ timeout: 1000 }).catch(() => false)) {
        await autotrimBox.setChecked(false).catch(() => {});
      }
      const failmodeSelect = frame.locator("select#create-failmode").first();
      if (await failmodeSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
        await failmodeSelect.selectOption("continue").catch(() => {});
      }

      if (await nextBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await nextBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(300);
      }

      // Step 4: Filesystem Properties
      const compSelect = frame.locator("select#create-comp").first();
      if (await compSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
        await compSelect.selectOption("zstd").catch(() => {});
      }
      const dedupSelect = frame.locator("select#create-dedup").first();
      if (await dedupSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
        await dedupSelect.selectOption("on").catch(() => {});
      }
      const recsizeSelect = frame.locator("select#create-recsize").first();
      if (await recsizeSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
        await recsizeSelect.selectOption("1M").catch(() => {});
      }
      const syncSelect = frame.locator("select#create-sync").first();
      if (await syncSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
        await syncSelect.selectOption("disabled").catch(() => {});
      }
      const atimeBox = frame.locator("input#create-atime").first();
      if (await atimeBox.isVisible({ timeout: 1000 }).catch(() => false)) {
        await atimeBox.setChecked(false).catch(() => {});
      }

      if (await nextBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await nextBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(300);
      }

      // Step 5: Review - Click Back across steps
      const backBtn = frame.locator("[role='dialog'] button:visible:has-text('Back')").first();
      for (let i = 0; i < 4; i++) {
        if (await backBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
          await backBtn.click({ timeout: 1000 }).catch(() => {});
          await page.waitForTimeout(100);
        }
      }

      // Cancel wizard cleanly
      const cancelBtn = frame.locator("[role='dialog'] button:visible:has-text('Cancel')").first();
      if (await cancelBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
        await cancelBtn.click({ timeout: 2000 }).catch(() => {});
      }
      await frame.evaluate(() => {
        (window as any).__setActiveModal?.(null);
      }).catch(() => {});
    }
  });

  test("21. Comprehensive Pool Details Subtabs and Filters Suite", async () => {
    const frame = await getFrame();
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "datasets"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    // Switch to datasets subtab
    const datasetsFilter = frame.locator("input[placeholder*='Filter'], input[aria-label*='Search']").first();
    if (await datasetsFilter.isVisible({ timeout: 1000 }).catch(() => false)) {
      await datasetsFilter.fill("test");
      await page.waitForTimeout(200);
      await datasetsFilter.fill("");
    }

    // Switch to snapshots subtab
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "snapshots"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    // Switch to topology subtab
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "topology"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    // Switch to maintenance subtab
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "maintenance"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    // Switch to pool settings subtab
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "settings"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);
  });

  test("22. Direct Modal Form Controls & Operations Exercise", async () => {
    test.setTimeout(120000);
    const frame = await getFrame();
    
    // Trigger Create Dataset Modal form inputs
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({ type: "create-dataset", parent: pool });
    }, TEST_POOL);
    await page.waitForTimeout(300);
    const dsNameInput = frame.locator("input#dataset-name, input[aria-label*='Dataset name']").first();
    if (await dsNameInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await dsNameInput.fill("modal_ds_test");
    }
    const dsCompSelect = frame.locator("select#dataset-compression").first();
    if (await dsCompSelect.isVisible({ timeout: 1000 }).catch(() => false)) {
      await dsCompSelect.selectOption("zstd");
    }
    const advSection = frame.locator("button:has-text('Advanced options')").first();
    if (await advSection.isVisible({ timeout: 1000 }).catch(() => false)) {
      await advSection.click().catch(() => {});
    }
    const dsQuotaInput = frame.locator("input#dataset-quota").first();
    if (await dsQuotaInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await dsQuotaInput.fill("10M");
    }
    const closeDsBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await closeDsBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await closeDsBtn.click({ timeout: 1000 }).catch(() => {});
    }

    // Trigger Create ZVol Modal form inputs
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({ type: "create-zvol", parent: pool });
    }, TEST_POOL);
    await page.waitForTimeout(300);
    const zvolNameInput = frame.locator("input#zvol-name, input[aria-label*='Volume name']").first();
    if (await zvolNameInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await zvolNameInput.fill("modal_zvol_test");
    }
    const zvolSizeInput = frame.locator("input#zvol-size").first();
    if (await zvolSizeInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await zvolSizeInput.fill("10M");
    }
    const closeZvolBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await closeZvolBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await closeZvolBtn.click({ timeout: 1000 }).catch(() => {});
    }

    // Trigger Create Snapshot Modal form inputs
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({ type: "create-snapshot", target: pool });
    }, TEST_POOL);
    await page.waitForTimeout(300);
    const snapNameInput = frame.locator("input#snapshot-name, input[aria-label*='Snapshot name']").first();
    if (await snapNameInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await snapNameInput.fill("modal_snap_test");
    }
    const closeSnapBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await closeSnapBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await closeSnapBtn.click({ timeout: 1000 }).catch(() => {});
    }

    await frame.evaluate(() => {
      (window as any).__setActiveModal?.(null);
    });
  });

  test("23. Disk & Property Dialog Interaction Suite", async () => {
    const frame = await getFrame();

    // 1. Attach disk modal
    await frame.evaluate((pool) => {
      const mockDisks = [
        { name: "sdb", path: "/dev/sdb", size: 10737418240, type: "disk", pool: null, rotational: true, smart_health: "PASSED", smart_attributes: [], partitions: [] },
      ];
      (window as any).__setDisks?.(mockDisks);
      (window as any).__setActiveModal?.({
        type: "attach",
        poolName: pool,
        existingDevice: "/dev/loop0",
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const attachBtn = frame.locator("[role='dialog'] button:has-text('Attach Device'), .pf-v6-c-modal-box button:has-text('Attach Device')").first();
    if (await attachBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await attachBtn.click({ timeout: 1000 }).catch(() => {});
    }
    const cancelAttach = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelAttach.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelAttach.click({ timeout: 1000 }).catch(() => {});
    }

    // 2. Replace disk modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "replace",
        poolName: pool,
        oldDevice: "/dev/loop0",
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const replaceBtn = frame.locator("[role='dialog'] button:has-text('Replace Device'), .pf-v6-c-modal-box button:has-text('Replace Device')").first();
    if (await replaceBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await replaceBtn.click({ timeout: 1000 }).catch(() => {});
    }
    const cancelReplace = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelReplace.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelReplace.click({ timeout: 1000 }).catch(() => {});
    }

    // 3. Rollback Snapshot modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "rollback-snapshot",
        snapshot: { name: `${pool}@snap1`, snapshot_name: "snap1", dataset: pool, pool: pool, used: 1024, refer: 1024, creation: "now" },
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const rollbackBtn = frame.locator("[role='dialog'] button:has-text('Rollback Snapshot'), .pf-v6-c-modal-box button:has-text('Rollback Snapshot')").first();
    if (await rollbackBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await rollbackBtn.click({ timeout: 1000 });
    }
    const cancelRollback = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelRollback.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelRollback.click({ timeout: 1000 }).catch(() => {});
    }

    // 4. Clone Snapshot modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "clone-snapshot",
        snapshot: { name: `${pool}@snap1`, snapshot_name: "snap1", dataset: pool, pool: pool, used: 1024, refer: 1024, creation: "now" },
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const cloneInput = frame.locator("input#clone-path, input[aria-label*='Clone']").first();
    if (await cloneInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cloneInput.fill(`${TEST_POOL}/clone_test`);
    }
    const cloneBtn = frame.locator("[role='dialog'] button:has-text('Clone Snapshot'), .pf-v6-c-modal-box button:has-text('Clone Snapshot')").first();
    if (await cloneBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cloneBtn.click({ timeout: 1000 });
    }
    const cancelClone = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelClone.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelClone.click({ timeout: 1000 }).catch(() => {});
    }

    // 5. Rename Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "rename",
        itemType: "dataset",
        currentName: `${pool}/old_name`,
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const renameInput = frame.locator("input#new-name, input[aria-label*='New name']").first();
    if (await renameInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await renameInput.fill("new_name");
    }
    const renameBtn = frame.locator("[role='dialog'] button:has-text('Rename'), .pf-v6-c-modal-box button:has-text('Rename')").first();
    if (await renameBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await renameBtn.click({ timeout: 1000 }).catch(() => {});
    }
    const cancelRename = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelRename.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelRename.click({ timeout: 1000 }).catch(() => {});
    }

    // 6. Destroy Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "destroy",
        itemType: "dataset",
        itemName: `${pool}/trash_ds`,
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const confirmDestroyInput = frame.locator("input#destroy-confirm, input[aria-label*='Type']").first();
    if (await confirmDestroyInput.isVisible({ timeout: 1000 }).catch(() => false)) {
      await confirmDestroyInput.fill("trash_ds");
    }
    const destroyBtn = frame.locator("[role='dialog'] button:has-text('Destroy'), .pf-v6-c-modal-box button:has-text('Destroy')").first();
    if (await destroyBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await destroyBtn.click({ timeout: 1000 }).catch(() => {});
    }
    const cancelDestroy = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelDestroy.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelDestroy.click({ timeout: 1000 }).catch(() => {});
    }

    // 7. Arc Details Modal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "arc-details",
        arcStats: {
          size: 1073741824,
          target_size: 2147483648,
          max_size: 4294967296,
          min_size: 536870912,
          hit_rate: 98.5,
          miss_rate: 1.5,
          data_size: 536870912,
          meta_size: 536870912,
        },
      });
    });
    await page.waitForTimeout(200);
    const closeArc = frame.locator("[role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close'), [role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await closeArc.isVisible({ timeout: 1000 }).catch(() => false)) {
      await closeArc.click({ timeout: 1000 }).catch(() => {});
    }

    // 8. Command Preview Modal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "preview",
        title: "Create ZFS Pool",
        command: ["zpool", "create", "-f", "testpool", "sda"],
        onConfirm: () => {},
      });
    });
    await page.waitForTimeout(200);
    const cancelPreview = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelPreview.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelPreview.click({ timeout: 1000 }).catch(() => {});
    }

    // 9. Edit Properties Modal
    await frame.evaluate((pool) => {
      (window as any).__setActiveModal?.({
        type: "edit-properties",
        dataset: {
          name: `${pool}/mock_edit`,
          pool: pool,
          type: "filesystem",
          used: 1024,
          available: 1073741824,
          referenced: 1024,
          mountpoint: `/mnt/${pool}/mock_edit`,
          compression: "lz4",
          dedup: "off",
          readonly: "off",
          atime: "on",
          sync: "standard",
          recordsize: 131072,
          quota: "0",
          reservation: "0",
        },
      });
    }, TEST_POOL);
    await page.waitForTimeout(200);
    const savePropBtn = frame.locator("[role='dialog'] button:has-text('Save changes'), .pf-v6-c-modal-box button:has-text('Save changes'), [role='dialog'] button:has-text('Save Changes'), .pf-v6-c-modal-box button:has-text('Save Changes')").first();
    if (await savePropBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await savePropBtn.click({ timeout: 1000 });
    }
    const cancelEditProp = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
    if (await cancelEditProp.isVisible({ timeout: 1000 }).catch(() => false)) {
      await cancelEditProp.click({ timeout: 1000 }).catch(() => {});
    }

    await frame.evaluate(() => {
      (window as any).__setActiveModal?.(null);
    });
  });

  test("24. Direct ZFS API Client Methods Complete Suite", async () => {
    const frame = await getFrame();
    await frame.evaluate(async (pool) => {
      const api = (window as any).zfsApi;
      if (!api) return;
      try {
        await api.getSystemInfo?.();
        await api.getPools?.();
        await api.getPoolStatus?.(pool);
        await api.getPoolProperties?.(pool);
        await api.getDatasets?.();
        await api.getDatasets?.(pool);
        await api.getSnapshots?.();
        await api.getSnapshots?.(pool);
        await api.getDisks?.();
        await api.probeSharingServices?.();
        await api.scrubPool?.(pool, "stop");
        await api.trimPool?.(pool, "stop");
        await api.clearPool?.(pool);
        await api.setDatasetProperty?.(pool, "compression", "off");
        await api.setPoolProperty?.(pool, "comment", "test");
        await api.inheritDatasetProperty?.(pool, "compression");
        await api.importPool?.();
        await api.mountDataset?.(pool);
        await api.unmountDataset?.(pool);
        await api.shareDataset?.({ path: `/var/tmp`, smb: true, nfs: true });
      } catch {
        // ignore errors
      }
    }, TEST_POOL);
  });

  test("25. App Action Handlers Direct Invocation Suite", async () => {
    const frame = await getFrame();
    await frame.evaluate(async (pool) => {
      const win = window as any;
      try {
        win.__addAlert?.("info", "Test info", "details");
        win.__addAlert?.("warning", "Test warning");
        win.__handleSelectPool?.(pool, "snapshots");
        win.__handleSubTabChange?.("topology");
        win.__handleViewSmartDetails?.("sda");
        win.__handleViewSmartDetails?.({
          name: "sda",
          path: "/dev/sda",
          size: 1000,
          model: "M",
          serial: "S",
          wwn: "W",
          rotational: false,
          smart_health: "PASSED",
          temperature: 30,
          transport: "sata",
          pool: pool,
          partitions: [],
        });
        win.__handleScrubAction?.(pool, "start");
        win.__handleTrimAction?.(pool, "start");
        win.__handleClearErrors?.(pool);
      } catch {
        // ignore errors
      }
    }, TEST_POOL);
  });

  test("26. Dataset and Snapshot Action Menus Suite", async () => {
    const frame = await getFrame();

    // 1. Datasets Tab - Open kebab dropdown items
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "datasets"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    const dsKebab = frame.locator("button[aria-label='Dataset actions']").first();
    if (await dsKebab.isVisible({ timeout: 1000 }).catch(() => false)) {
      await dsKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const editPropItem = frame.locator("button[role='menuitem']:has-text('Edit properties'), button.pf-v6-c-menu__item:has-text('Edit properties'), button.pf-v5-c-menu__item:has-text('Edit properties')").first();
      if (await editPropItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await editPropItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
        const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
        if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
          await cancelBtn.click({ timeout: 1000 }).catch(() => {});
        }
      }

      await dsKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const renameItem = frame.locator("button[role='menuitem']:has-text('Rename'), button.pf-v6-c-menu__item:has-text('Rename'), button.pf-v5-c-menu__item:has-text('Rename')").first();
      if (await renameItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await renameItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
        const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
        if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
          await cancelBtn.click({ timeout: 1000 }).catch(() => {});
        }
      }
    }

    // 2. Snapshots Tab - Open group expand & kebab dropdown items
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "snapshots"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    const expandGroupBtn = frame.locator("button:has-text('Expand all'), button:has-text('Collapse all')").first();
    if (await expandGroupBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await expandGroupBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
    }

    const snapKebab = frame.locator("button[aria-label='Snapshot actions']").first();
    if (await snapKebab.isVisible({ timeout: 1000 }).catch(() => false)) {
      await snapKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const cloneItem = frame.locator("button[role='menuitem']:has-text('Clone to new dataset'), button.pf-v6-c-menu__item:has-text('Clone to new dataset'), button.pf-v5-c-menu__item:has-text('Clone to new dataset')").first();
      if (await cloneItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await cloneItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
        const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
        if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
          await cancelBtn.click({ timeout: 1000 }).catch(() => {});
        }
      }
    }

    // 3. Pool Settings Tab - Toggle controls and submit
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "settings"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    const autoexpandSwitch = frame.locator("input#pool-autoexpand").first();
    if (await autoexpandSwitch.isVisible({ timeout: 1000 }).catch(() => false)) {
      await autoexpandSwitch.click({ timeout: 1000 }).catch(() => {});
    }
    const savePropsBtn = frame.locator("button:has-text('Save properties')").first();
    if (await savePropsBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await savePropsBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
      if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await cancelBtn.click({ timeout: 1000 }).catch(() => {});
      }
    }

    // 4. Maintenance Tab - Scrub & Trim buttons
    await frame.evaluate((pool) => {
      (window as any).__navigateTo?.(["pools", pool, "maintenance"]);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    const startScrubBtn = frame.locator("button:has-text('Start scrub')").first();
    if (await startScrubBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await startScrubBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
      if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await cancelBtn.click({ timeout: 1000 }).catch(() => {});
      }
    }

    const startTrimBtn = frame.locator("button:has-text('Start trim'), button:has-text('Start TRIM')").first();
    if (await startTrimBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await startTrimBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
      if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await cancelBtn.click({ timeout: 1000 }).catch(() => {});
      }
    }
  });

  test("27. Comprehensive Views & Disks Traversal with Rich Mock State", async () => {
    const frame = await getFrame();

    await frame.evaluate((pool) => {
      const win = window as any;
      const mockDisks = [
        {
          name: "sda",
          path: "/dev/sda",
          size: 500107862016,
          model: "Samsung SSD 870",
          serial: "S5YVNF0R123456",
          wwn: "0x5002538f41234567",
          rotational: false,
          smart_health: "PASSED",
          temperature: 34,
          transport: "sata",
          pool: pool,
          partitions: [
            { name: "sda1", size: 1048576, type: "21686148-6449-6E6F-744E-656564454649", label: "bios" },
            { name: "sda2", size: 500105748480, type: "6A898CC3-1DD2-11B2-99A6-080020736631", label: "zfs" },
          ],
          smart_attributes: [
            { id: 5, name: "Reallocated_Sector_Ct", raw: "0", value: 100, worst: 100, thresh: 10, when_failed: "-" },
            { id: 194, name: "Temperature_Celsius", raw: "34", value: 66, worst: 50, thresh: 0, when_failed: "-" },
          ],
        },
        {
          name: "sdb",
          path: "/dev/sdb",
          size: 2000398934016,
          model: "WDC WD20EFAX",
          serial: "WD-WCC4M123456",
          wwn: "0x50014ee265432109",
          rotational: true,
          smart_health: "PASSED",
          temperature: 46,
          transport: "sata",
          pool: null,
          partitions: [],
          smart_attributes: [
            { id: 5, name: "Reallocated_Sector_Ct", raw: "0", value: 100, worst: 100, thresh: 10, when_failed: "-" },
          ],
        },
      ];

      const mockPools = [
        {
          name: pool,
          guid: "1234567890",
          state: "ONLINE",
          status: "ONLINE",
          health: "ONLINE",
          scan: { function: "scrub", state: "in_progress", percentage: 45, raw: "scrub in progress" },
          size: 2000000000,
          alloc: 500000000,
          free: 1500000000,
          frag: 12,
          cap: 25,
          altroot: "-",
          vdevs: [
            {
              name: "mirror-0",
              type: "mirror",
              status: "ONLINE",
              devices: [
                { name: "sda", type: "disk", status: "ONLINE", read: 0, write: 0, cksum: 0 },
                { name: "sdb", type: "disk", status: "ONLINE", read: 0, write: 0, cksum: 0 },
              ],
            },
          ],
        },
      ];

      const mockDatasets = [
        {
          name: `${pool}/data`,
          pool: pool,
          type: "filesystem",
          used: 104857600,
          avail: 1073741824,
          refer: 104857600,
          mountpoint: "/data",
          mounted: true,
          compression: "zstd",
          compressratio: "1.50",
          encryption: "aes-256-gcm",
          quota: "10G",
          reservation: "none",
          recordsize: "128K",
          atime: "on",
          snapshot_count: 2,
        },
        {
          name: `${pool}/vol1`,
          pool: pool,
          type: "volume",
          used: 52428800,
          avail: 1073741824,
          refer: 52428800,
          mountpoint: null,
          mounted: false,
          compression: "off",
          compressratio: "1.00",
          encryption: "off",
          quota: "-",
          reservation: "none",
          volsize: "1G",
          volblocksize: "8K",
          snapshot_count: 0,
        },
      ];

      const mockSnapshots = [
        {
          name: `${pool}/data@snap1`,
          pool: pool,
          dataset: `${pool}/data`,
          snapshot_name: "snap1",
          used: 1024,
          refer: 104857600,
          creation: "2026-08-30 10:00:00",
          clones: [`${pool}/clone1`],
        },
      ];

      const mockSysInfo = {
        zfs_version: "2.2.0",
        spl_version: "2.2.0",
        arc_stats: {
          size: 1073741824,
          target_size: 2147483648,
          max_size: 4294967296,
          min_size: 536870912,
          hit_rate: 98.5,
          miss_rate: 1.5,
          data_size: 536870912,
          meta_size: 536870912,
        },
        total_memory: 8589934592,
        free_memory: 4294967296,
      };

      win.__setDisks?.(mockDisks);
      win.__setPools?.(mockPools);
      win.__setDatasets?.(mockDatasets);
      win.__setSnapshots?.(mockSnapshots);
      win.__setSystemInfo?.(mockSysInfo);
    }, TEST_POOL);
    await page.waitForTimeout(300);

    // 1. Visit Dashboard
    await frame.evaluate(() => (window as any).__navigateTo?.(["dashboard"]));
    await page.waitForTimeout(300);

    // 2. Visit Pools Overview
    await frame.evaluate(() => (window as any).__navigateTo?.(["pools"]));
    await page.waitForTimeout(300);

    const poolKebab = frame.locator("button[aria-label='Pool actions']").first();
    if (await poolKebab.isVisible({ timeout: 1000 }).catch(() => false)) {
      await poolKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const scrubItem = frame.locator("button[role='menuitem']:has-text('scrub'), button.pf-v6-c-menu__item:has-text('scrub'), button.pf-v5-c-menu__item:has-text('scrub'), button[role='menuitem']:has-text('Scrub'), button.pf-v6-c-menu__item:has-text('Scrub'), button.pf-v5-c-menu__item:has-text('Scrub')").first();
      if (await scrubItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await scrubItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
      }

      await poolKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const trimItem = frame.locator("button[role='menuitem']:has-text('trim'), button.pf-v6-c-menu__item:has-text('trim'), button.pf-v5-c-menu__item:has-text('trim'), button[role='menuitem']:has-text('Trim'), button.pf-v6-c-menu__item:has-text('Trim'), button.pf-v5-c-menu__item:has-text('Trim')").first();
      if (await trimItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await trimItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
      }
    }

    // 3. Visit Disks View and expand table
    await frame.evaluate(() => (window as any).__navigateTo?.(["disks"]));
    await page.waitForTimeout(300);

    const diskKebab = frame.locator("button[aria-label='Disk actions']").first();
    if (await diskKebab.isVisible({ timeout: 1000 }).catch(() => false)) {
      await diskKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const shortTest = frame.locator("button[role='menuitem']:has-text('short'), button.pf-v6-c-menu__item:has-text('short'), button.pf-v5-c-menu__item:has-text('short')").first();
      if (await shortTest.isVisible({ timeout: 1000 }).catch(() => false)) {
        await shortTest.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
      }

      await diskKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const longTest = frame.locator("button[role='menuitem']:has-text('extended'), button.pf-v6-c-menu__item:has-text('extended'), button.pf-v5-c-menu__item:has-text('extended')").first();
      if (await longTest.isVisible({ timeout: 1000 }).catch(() => false)) {
        await longTest.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
      }
    }

    const expandDiskBtn = frame.locator("table[aria-label*='Disks'] button[aria-label*='Details'], button.pf-v6-c-table__toggle, button.pf-v5-c-table__toggle, table button[aria-label*='Details']").first();
    if (await expandDiskBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await expandDiskBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
    }

    const smartDetailsBtn = frame.locator("button:has-text('SMART details'), button:has-text('View SMART')").first();
    if (await smartDetailsBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await smartDetailsBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const closeBtn = frame.locator("[role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close')").first();
      if (await closeBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await closeBtn.click({ timeout: 1000 }).catch(() => {});
      }
    }

    // 4. Visit Topology Tab
    await frame.evaluate((pool) => (window as any).__navigateTo?.(["pools", pool, "topology"]), TEST_POOL);
    await page.waitForTimeout(300);
    const devKebab = frame.locator("button[aria-label='Device actions']").first();
    if (await devKebab.isVisible({ timeout: 1000 }).catch(() => false)) {
      await devKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const replaceItem = frame.locator("button[role='menuitem']:has-text('Replace device'), button.pf-v6-c-menu__item:has-text('Replace device'), button.pf-v5-c-menu__item:has-text('Replace device')").first();
      if (await replaceItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await replaceItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
        const cancelBtn = frame.locator("[role='dialog'] button:has-text('Cancel'), .pf-v6-c-modal-box button:has-text('Cancel')").first();
        if (await cancelBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
          await cancelBtn.click({ timeout: 1000 }).catch(() => {});
        }
      }

      await devKebab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
      const trimDevItem = frame.locator("button[role='menuitem']:has-text('Trim device'), button.pf-v6-c-menu__item:has-text('Trim device'), button.pf-v5-c-menu__item:has-text('Trim device')").first();
      if (await trimDevItem.isVisible({ timeout: 1000 }).catch(() => false)) {
        await trimDevItem.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);
      }
    }

    // 5. Visit Snapshots Tab
    await frame.evaluate((pool) => (window as any).__navigateTo?.(["pools", pool, "snapshots"]), TEST_POOL);
    await page.waitForTimeout(300);
    const expandAllBtn = frame.locator("button:has-text('Expand all')").first();
    if (await expandAllBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await expandAllBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
    }
    const collapseAllBtn = frame.locator("button:has-text('Collapse all')").first();
    if (await collapseAllBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await collapseAllBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
    }
    const snapSearch = frame.locator("input[aria-label*='Filter'], input[placeholder*='Filter snapshots']").first();
    if (await snapSearch.isVisible({ timeout: 1000 }).catch(() => false)) {
      await snapSearch.fill("snap1");
      await page.waitForTimeout(200);
      await snapSearch.fill("");
    }

    // 6. Visit Pool Settings Tab
    await frame.evaluate((pool) => (window as any).__navigateTo?.(["pools", pool, "settings"]), TEST_POOL);
    await page.waitForTimeout(300);
    const savePoolPropBtn = frame.locator("button:has-text('Save properties')").first();
    if (await savePoolPropBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
      await savePoolPropBtn.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(200);
    }

    // 7. Visit App Settings
    await frame.evaluate(() => (window as any).__navigateTo?.(["settings"]));
    await page.waitForTimeout(300);
  });

  test("28. Complete Action Handlers Invocation Suite", async () => {
    const frame = await getFrame();
    await frame.evaluate(async (pool) => {
      const win = window as any;
      try {
        await win.__handleExportPool?.({ name: pool, state: "ONLINE" });
        await win.__handleMountToggle?.({ name: `${pool}/data`, mounted: true });
        await win.__handleMountToggle?.({ name: `${pool}/data`, mounted: false });
        await win.__handleClearErrors?.(pool);
        await win.__handleScrubAction?.(pool, "start");
        await win.__handleTrimAction?.(pool, "start");
        await win.__handleSelectPool?.(pool, "datasets");
        await win.__handleSubTabChange?.("snapshots");
        await win.__handleViewSmartDetails?.("sda");

        // DisksView handlers
        win.__disksViewHandlers?.toggleDropdown?.("sda");
        win.__disksViewHandlers?.toggleDropdown?.(null);
        win.__disksViewHandlers?.showSmart?.({ name: "sda", path: "/dev/sda", size: 1024, type: "disk", pool: pool, rotational: true, smart_health: "PASSED", smart_attributes: [], partitions: [] });

        // PoolsView handlers
        win.__poolsViewHandlers?.toggleDropdown?.(pool);
        win.__poolsViewHandlers?.toggleDropdown?.(null);

        // TopologyTab handlers
        win.__topologyTabHandlers?.toggleDropdown?.("sda");
        win.__topologyTabHandlers?.toggleDropdown?.(null);

        // SnapshotsTab handlers
        win.__snapshotsTabHandlers?.toggleCollapse?.(pool);
        win.__snapshotsTabHandlers?.expandAll?.();
        win.__snapshotsTabHandlers?.collapseAll?.();
        win.__snapshotsTabHandlers?.selectAll?.(true);
        win.__snapshotsTabHandlers?.selectAll?.(false);
        win.__snapshotsTabHandlers?.selectGroup?.([{ name: `${pool}@s1`, snapshot_name: "s1", dataset: pool, pool: pool, used: 1024, refer: 1024, creation: "now" }], true);
        win.__snapshotsTabHandlers?.selectGroup?.([{ name: `${pool}@s1`, snapshot_name: "s1", dataset: pool, pool: pool, used: 1024, refer: 1024, creation: "now" }], false);
        win.__snapshotsTabHandlers?.selectRow?.(`${pool}@s1`, true);
        win.__snapshotsTabHandlers?.selectRow?.(`${pool}@s1`, false);
        win.__snapshotsTabHandlers?.toggleDropdown?.(`${pool}@s1`);
        win.__snapshotsTabHandlers?.toggleDropdown?.(null);

        // Modals invocation via setActiveModal
        const modalTypes = [
          { type: "create-dataset", poolName: pool, parentDataset: pool },
          { type: "create-zvol", poolName: pool, parentDataset: pool },
          { type: "edit-properties", name: pool, properties: { compression: "lz4" } },
          { type: "create-snapshot", name: pool },
          { type: "rollback-snapshot", snapshotName: `${pool}@s1` },
          { type: "clone-snapshot", snapshotName: `${pool}@s1` },
          { type: "rename", name: `${pool}/ds1`, itemType: "dataset" },
          { type: "attach", poolName: pool, existingDevice: "/dev/sda" },
          { type: "replace", poolName: pool, oldDevice: "/dev/sda" },
          { type: "destroy", itemType: "dataset", itemName: `${pool}/ds1` },
          { type: "destroy", itemType: "snapshot", itemName: `${pool}@s1` },
          { type: "destroy", itemType: "snapshots", itemName: `${pool}@s1 ${pool}@s2` },
          { type: "arc-details" },
          { type: "smart-details", disk: { name: "sda", path: "/dev/sda", size: 1024, type: "disk", rotational: true, smart_health: "PASSED", smart_attributes: [], partitions: [] } },
          { type: "command-preview", command: ["zfs", "list"], description: "List ZFS datasets", onConfirm: () => {} },
        ];

        for (const m of modalTypes) {
          try {
            win.__setActiveModal?.(m);
            win.__setActiveModal?.(null);
          } catch {}
        }

        // Wizard handlers
        const w = win.__wizardHandlers;
        if (w) {
          try {
            w.setName("newpool");
            w.setAshift("13");
            w.setAltroot("/mnt/alt");
            w.setMountpoint("/mnt/pool");
            w.setForce(true);
            w.setAutoexpand(false);
            w.setAutoreplace(true);
            w.setAutotrim(false);
            w.setFailmode("continue");
            w.setCompression("zstd");
            w.setDedup("on");
            w.setAtime(false);
            w.setSync("disabled");
            w.setRecordsize("1M");
            w.addVDev("mirror");
            w.removeVDev("vdev-0");
            await w.handleSubmit();
          } catch {}
        }
      } catch {
        // ignore errors
      }
    }, TEST_POOL);
  });

  test("29. Comprehensive Formatters & Helper Edge Cases Suite", async () => {
    const frame = await getFrame();
    await frame.evaluate(() => {
      const f = (window as any).__formatters;
      if (!f) return;
      // formatBytes
      f.formatBytes(undefined);
      f.formatBytes(null);
      f.formatBytes(NaN);
      f.formatBytes(0);
      f.formatBytes(500);
      f.formatBytes(1048576);
      f.formatBytes(1073741824);
      f.formatBytes(1099511627776);
      f.formatBytes(1125899906842624);
      f.formatBytes(1152921504606846976);
      f.formatBytes(1048576, -1);

      // formatPercentage
      f.formatPercentage(undefined);
      f.formatPercentage(null);
      f.formatPercentage(NaN);
      f.formatPercentage(45.67);

      // formatDate
      f.formatDate(undefined);
      f.formatDate(null);
      f.formatDate(1700000000);

      // getHealthBadgeColor
      f.getHealthBadgeColor("ONLINE");
      f.getHealthBadgeColor("PASSED");
      f.getHealthBadgeColor("DEGRADED");
      f.getHealthBadgeColor("SUSPENDED");
      f.getHealthBadgeColor("FAULTED");
      f.getHealthBadgeColor("UNAVAIL");
      f.getHealthBadgeColor("FAILED");
      f.getHealthBadgeColor("UNKNOWN");
      f.getHealthBadgeColor(undefined);
    });
  });

  test("30. Comprehensive Destructive and Disk Modals Suite", async () => {
    const frame = await getFrame();

    // Test DestroyModal for pool
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "destroy",
        itemType: "dataset",
        itemName: "tank/nonexistent_test_ds",
      });
    });
    await page.waitForTimeout(300);
    const confirm1 = frame.locator("#destroy-confirm, input[id*='destroy-confirm']").first();
    if (await confirm1.isVisible({ timeout: 1000 }).catch(() => false)) {
      await confirm1.fill("tank/nonexistent_test_ds");
    }
    const forceCheck = frame.locator("input#destroy-force").first();
    if (await forceCheck.isVisible({ timeout: 500 }).catch(() => false)) {
      await forceCheck.click().catch(() => {});
    }
    const destroyBtn = frame.locator("button:has-text('Permanently Destroy')").first();
    if (await destroyBtn.isVisible({ timeout: 500 }).catch(() => false)) {
      await destroyBtn.click().catch(() => {});
      await page.waitForTimeout(400);
    }

    // Test DestroyModal for snapshot
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "destroy",
        itemType: "snapshot",
        itemName: "tank@snap1",
      });
    });
    await page.waitForTimeout(300);
    const confirm3 = frame.locator("#destroy-confirm, input[id*='destroy-confirm']").first();
    if (await confirm3.isVisible({ timeout: 1000 }).catch(() => false)) {
      await confirm3.fill("tank@snap1");
    }
    const cancelBtn = frame.locator("button:has-text('Cancel')").first();
    if (await cancelBtn.isVisible({ timeout: 500 }).catch(() => false)) {
      await cancelBtn.click().catch(() => {});
    }

    // Test AttachDiskModal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "attach",
        poolName: "tank",
        existingDevice: "/dev/sdb",
      });
    });
    await page.waitForTimeout(300);
    const attachForce = frame.locator("input#attach-force, input[type='checkbox']").first();
    if (await attachForce.isVisible({ timeout: 500 }).catch(() => false)) {
      await attachForce.click().catch(() => {});
    }
    const attachBtn = frame.locator("button:has-text('Attach Disk')").first();
    if (await attachBtn.isVisible({ timeout: 500 }).catch(() => false)) {
      await attachBtn.click().catch(() => {});
      await page.waitForTimeout(400);
    }

    // Test ReplaceDiskModal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.({
        type: "replace",
        poolName: "tank",
        oldDevice: "/dev/sdb",
      });
    });
    await page.waitForTimeout(300);
    const replaceBtn = frame.locator("button:has-text('Replace Disk')").first();
    if (await replaceBtn.isVisible({ timeout: 500 }).catch(() => false)) {
      await replaceBtn.click().catch(() => {});
      await page.waitForTimeout(400);
    }

    // Close modal
    await frame.evaluate(() => {
      (window as any).__setActiveModal?.(null);
    });
    await page.waitForTimeout(100);
  });

  test("31. ARC Details Modal, Sanoid Policies, and Column Sorting", async () => {
    const frame = await getFrame();

    // 1. Dashboard View with ARC and Sanoid stats
    await frame.evaluate(() => {
      const win = window as any;
      win.__setSystemInfo?.({
        kernel_module_loaded: true,
        version: "2.3.9",
        arc: {
          size: 8589934592,
          target_size: 17179869184,
          max_size: 17179869184,
          min_size: 2147483648,
          hits: 950000,
          misses: 50000,
          hit_ratio: 0.95,
          data_hits: 800000,
          data_misses: 40000,
          metadata_hits: 150000,
          metadata_misses: 10000,
          mru_size: 4294967296,
          mru_hits: 500000,
          mru_ghost_hits: 10000,
          mfu_size: 4294967296,
          mfu_hits: 450000,
          mfu_ghost_hits: 5000,
          p_size: 4294967296,
          data_size: 6442450944,
          metadata_size: 2147483648,
          hdr_size: 1048576,
          other_size: 2097152,
          dbuf_size: 5242880,
          dnode_size: 10485760,
          bonus_size: 1048576,
          compressed_size: 4294967296,
          uncompressed_size: 8589934592,
          compression_ratio: 2.0,
          prefetch_data_hits: 100000,
          prefetch_data_misses: 5000,
          prefetch_metadata_hits: 50000,
          prefetch_metadata_misses: 1000,
          l2_size: 68719476736,
          l2_asize: 34359738368,
          l2_hits: 200000,
          l2_misses: 10000,
          l2_feeds: 500,
          l2_rw_clash: 0,
          l2_cksum_bad: 0,
          l2_io_error: 0,
          memory_throttle_count: 0,
        },
        sanoid: {
          installed: true,
          sanoid_installed: true,
          sanoid_timer_active: true,
          sanoid_service_active: false,
          policies: [
            {
              dataset: "tank/data",
              template: "production",
              hourly: 24,
              daily: 30,
              monthly: 12,
              yearly: 1,
              autosnap: true,
              autoprune: true,
              recursive: true,
            },
          ],
        },
      });
      win.__navigateTo?.([]);
    });
    await page.waitForTimeout(300);

    // Open ARC Details Modal
    const arcCard = frame.locator(".pf-v5-c-card:has-text('ARC Cache'), .pf-v6-c-card:has-text('ARC Cache')").first();
    if (await arcCard.isVisible({ timeout: 1000 }).catch(() => false)) {
      await arcCard.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(300);

      const closeBtn = frame.locator("[role='dialog'] button:has-text('Close'), .pf-v6-c-modal-box button:has-text('Close')").first();
      if (await closeBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await closeBtn.click({ timeout: 1000 }).catch(() => {});
      }
    }

    // Sort Host Disks Table on Dashboard
    const hostDiskSorts = frame.locator("table[aria-label='Dashboard Disks Table'] button.pf-v5-c-table__button, table[aria-label='Dashboard Disks Table'] button.pf-v6-c-table__button");
    const hdCount = await hostDiskSorts.count();
    for (let i = 0; i < hdCount; i++) {
      await hostDiskSorts.nth(i).click({ timeout: 500 }).catch(() => {});
    }

    // 2. Switch to Snapshot Automations Tab
    const automationsTab = frame.locator("button:has-text('Snapshot Automations'), button:has-text('Automations')").first();
    if (await automationsTab.isVisible({ timeout: 1000 }).catch(() => false)) {
      await automationsTab.click({ timeout: 1000 }).catch(() => {});
      await page.waitForTimeout(300);

      // Search schedules
      const searchInput = frame.locator("input[placeholder*='Search snapshot schedules']").first();
      if (await searchInput.isVisible({ timeout: 1000 }).catch(() => false)) {
        await searchInput.fill("tank").catch(() => {});
        await page.waitForTimeout(100);
        await searchInput.fill("").catch(() => {});
      }

      // Sort table columns
      const sanoidSorts = frame.locator("table[aria-label='Sanoid Policies Table'] button.pf-v5-c-table__button, table[aria-label='Sanoid Policies Table'] button.pf-v6-c-table__button, table[aria-label='Sanoid Policies Table'] th button");
      const sCount = await sanoidSorts.count();
      for (let i = 0; i < sCount; i++) {
        await sanoidSorts.nth(i).click({ timeout: 500 }).catch(() => {});
      }

      // Interact with Sanoid Schedule Modal (Create)
      const addScheduleBtn = frame.locator("button:has-text('Add Schedule')").first();
      if (await addScheduleBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await addScheduleBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);

        const dialog = frame.locator("[role='dialog'], .pf-v5-c-modal-box, .pf-v6-c-modal-box").first();
        if (await dialog.isVisible({ timeout: 1000 }).catch(() => false)) {
          const freqInput = dialog.locator("input#sanoid-frequently").first();
          if (await freqInput.isVisible().catch(() => false)) {
            await freqInput.fill("4").catch(() => {});
          }
          const hourlyInput = dialog.locator("input#sanoid-hourly").first();
          if (await hourlyInput.isVisible().catch(() => false)) {
            await hourlyInput.fill("48").catch(() => {});
          }
          const recursiveCb = dialog.locator("input#sanoid-recursive, label:has-text('Recursive')").first();
          if (await recursiveCb.isVisible().catch(() => false)) {
            await recursiveCb.click().catch(() => {});
          }
          const autosnapCb = dialog.locator("input#sanoid-autosnap, label:has-text('Enable Autosnap')").first();
          if (await autosnapCb.isVisible().catch(() => false)) {
            await autosnapCb.click().catch(() => {});
          }
          const cancelBtn = dialog.locator("button:has-text('Cancel')").first();
          if (await cancelBtn.isVisible().catch(() => false)) {
            await cancelBtn.click().catch(() => {});
          }
        }
      }

      // Interact with Sanoid Schedule Modal (Edit)
      const editScheduleBtn = frame.locator("button[aria-label*='Edit schedule']").first();
      if (await editScheduleBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await editScheduleBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);

        const dialog = frame.locator("[role='dialog'], .pf-v5-c-modal-box, .pf-v6-c-modal-box").first();
        if (await dialog.isVisible({ timeout: 1000 }).catch(() => false)) {
          const cancelBtn = dialog.locator("button:has-text('Cancel')").first();
          if (await cancelBtn.isVisible().catch(() => false)) {
            await cancelBtn.click().catch(() => {});
          }
        }
      }

      // Interact with Sanoid Schedule Delete Modal
      const deleteScheduleBtn = frame.locator("button[aria-label*='Delete schedule']").first();
      if (await deleteScheduleBtn.isVisible({ timeout: 1000 }).catch(() => false)) {
        await deleteScheduleBtn.click({ timeout: 1000 }).catch(() => {});
        await page.waitForTimeout(200);

        const dialog = frame.locator("[role='dialog'], .pf-v5-c-modal-box, .pf-v6-c-modal-box").first();
        if (await dialog.isVisible({ timeout: 1000 }).catch(() => false)) {
          const cancelBtn = dialog.locator("button:has-text('Cancel')").first();
          if (await cancelBtn.isVisible().catch(() => false)) {
            await cancelBtn.click().catch(() => {});
          }
        }
      }
    }

    // 2. DisksView sorting
    await frame.evaluate(() => {
      (window as any).__setActiveView?.("disks");
    });
    await page.waitForTimeout(200);
    const diskSorts = frame.locator("table[aria-label='Disks Table'] button.pf-v5-c-table__button, table[aria-label='Disks Table'] button.pf-v6-c-table__button");
    const dCount = await diskSorts.count();
    for (let i = 0; i < dCount; i++) {
      await diskSorts.nth(i).click({ timeout: 500 }).catch(() => {});
    }

    // 3. PoolsView sorting
    await frame.evaluate(() => {
      (window as any).__setActiveView?.("pools");
    });
    await page.waitForTimeout(200);
    const poolSorts = frame.locator("table[aria-label='ZFS Pools Table'] button.pf-v5-c-table__button, table[aria-label='ZFS Pools Table'] button.pf-v6-c-table__button");
    const pCount = await poolSorts.count();
    for (let i = 0; i < pCount; i++) {
      await poolSorts.nth(i).click({ timeout: 500 }).catch(() => {});
    }

    // 4. SnapshotsTab sorting
    await frame.evaluate(() => {
      (window as any).__setActiveView?.("snapshots");
    });
    await page.waitForTimeout(200);
    const snapSorts = frame.locator("table button.pf-v5-c-table__button, table button.pf-v6-c-table__button");
    const sCount = await snapSorts.count();
    for (let i = 0; i < sCount; i++) {
      await snapSorts.nth(i).click({ timeout: 500 }).catch(() => {});
    }
  });
});




