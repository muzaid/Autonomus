import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

// The Definition of Done path, through the real UI, API, worker and database:
// first-run setup -> goal -> plan review -> agent asks to send email -> human approves the exact action
// -> email reaches the (test) mail server once -> goal verified -> sign out and back in.
// The model and mail server are test doubles (e2e/stubs.py); everything else is the real system.

const OWNER = { email: "owner@e2e.example.com", password: "E2e-Correct-Horse-42" };
const inbox = () => {
  try {
    return readFileSync(join(__dirname, ".out", "smtp.log"), "utf-8");
  } catch {
    return "";
  }
};

test.describe.serial("critical path", () => {
  test("first-run setup creates the owner and opens the dashboard", async ({ page }) => {
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: "Create your workspace" })).toBeVisible();
    await page.getByLabel("Workspace name").fill("E2E Workspace");
    await page.getByLabel("Your name").fill("E2E Owner");
    await page.getByLabel("Email").fill(OWNER.email);
    await page.getByLabel("Password", { exact: true }).fill(OWNER.password);
    await page.getByLabel("Confirm password").fill(OWNER.password);
    await page.getByRole("button", { name: "Create workspace" }).click();
    await expect(page).toHaveURL(/\/app$/);
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  });

  test("goal runs, waits for approval, sends exactly once after approval, and is verified", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(OWNER.email);
    await page.getByLabel("Password", { exact: true }).fill(OWNER.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/app$/);

    await page.goto("/app/projects");
    await page.getByLabel("Title").fill("E2E launch note");
    await page.getByLabel("Objective").fill("Email partner@example.com that we launch Monday.");
    await page.getByRole("button", { name: "Create goal" }).click();
    await expect(page).toHaveURL(/\/app\/projects\/[0-9a-f-]{36}$/);

    // Plan review: nothing runs until a person approves the plan.
    await page.getByRole("button", { name: "Approve plan & start" }).click();
    await expect(page.getByText(/Waiting for your approval: Send an email/)).toBeVisible();
    expect(inbox()).not.toContain("E2E launch note");

    await page.goto("/app/approvals");
    await expect(page.getByText("partner@example.com").first()).toBeVisible();
    await page.getByRole("button", { name: "Approve this exact action" }).click();

    await page.goto("/app/projects");
    await page.getByRole("link", { name: /E2E launch note/ }).first().click();
    await expect(page.getByText("verified").first()).toBeVisible({ timeout: 45_000 });
    await expect(page.getByText("Verified by the Auditor agent")).toBeVisible();
    const mail = inbox();
    expect(mail).toContain("Subject: E2E launch note");
    expect(mail.split("Subject: E2E launch note").length - 1).toBe(1);
  });

  test("activity log records the approval and the send", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(OWNER.email);
    await page.getByLabel("Password", { exact: true }).fill(OWNER.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/app$/);
    await page.goto("/app/activity");
    await expect(page.getByText("approval.approved").first()).toBeVisible();
    await expect(page.getByText("tool.execute").first()).toBeVisible();
  });

  test("wrong password is refused and sign-out ends the session", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(OWNER.email);
    await page.getByLabel("Password", { exact: true }).fill("not-the-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Invalid email or password" })).toBeVisible();

    await page.getByLabel("Password", { exact: true }).fill(OWNER.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/app$/);
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login/);
    await page.goto("/app/approvals");
    await expect(page).toHaveURL(/\/login/);
  });
});
