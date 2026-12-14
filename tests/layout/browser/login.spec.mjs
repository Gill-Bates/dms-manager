//
// tests/layout/browser/login.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Behaviour of the login page. Only two real refusals: five from one address would lock out the other specs.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, DEMO_LOGIN, cspViolations, overflowsHorizontally, reportScreenshot, setTheme, unsafeHeaders, watchCsp } from "./support.mjs";
// The spec changes server state (accounts, queue, sources, stored layout); each test starts from the server baseline.
test.use({ pristine: true });

test.use({ storageState: { cookies: [], origins: [] } });

async function submit(page, password) {
	await page.locator("#name").fill("admin");
	await page.locator("#password").fill(password);
	await page.locator("#password").press("Enter");
}

for (const [device, viewport] of [["desktop", { width: 1280, height: 800 }], ["mobile", { width: 360, height: 640 }]]) {
	for (const theme of ["light", "dark"]) {
		test(`login page fits a ${device} viewport in the ${theme} theme`, async ({ page }) => {
			const problems = [];
			page.on("console", (message) => message.type() === "error" && problems.push(message.text()));
			page.on("pageerror", (error) => problems.push(error.message));
			await page.setViewportSize(viewport);
			await page.goto("/ui/login");
			await setTheme(page, theme);
			await expect(page.locator("#name")).toBeVisible();
			await expect(page.getByRole("button", { name: "Sign in" })).toBeInViewport();
			await expect(page.locator("#contact_reference")).not.toBeInViewport();
			expect(await overflowsHorizontally(page)).toBe(false);
			expect(problems).toEqual([]);
			await reportScreenshot(page, { path: `.agents/reports/login/${device}-${theme}.png`, fullPage: true });
		});
	}
}

test("wrong password and filled honeypot show the same error and keep the user name", async ({ page, allow }) => {
	allow.status(401, "/ui/login");
	await page.goto("/ui/login");
	await submit(page, "not-the-password");
	const alert = page.locator("[role=alert]:not([data-toast-alert])");
	await expect(alert).toContainText("name or password is wrong");
	await expect(page.locator("#password")).toBeFocused();
	await expect(page.locator("#password")).toHaveValue("");
	await expect(page.locator("#name")).toHaveValue("admin");
	await expect(page.locator("#password")).toHaveAttribute("aria-invalid", "true");
	await reportScreenshot(page, { path: ".agents/reports/login/error.png" });
	const first = await alert.textContent();

	await page.locator("#contact_reference").evaluate((field) => {
		field.value = "bot";
	});
	const refused = page.waitForResponse("**/ui/login");
	await submit(page, DEMO_LOGIN);
	expect((await refused).status()).toBe(401);
	await expect(alert).toHaveText(first);
	await expect(page).toHaveURL(/\/ui\/login$/);
});

test("a rate limited login counts down and blocks the button", async ({ page, allow }) => {
	allow.status(429, "/ui/login");
	await page.clock.install();
	await page.route("**/ui/login", (route) => (route.request().method() === "POST"
		? route.fulfill({ status: 429, headers: { "Retry-After": "3" }, json: {} })
		: route.continue()));
	await page.goto("/ui/login");
	await submit(page, "anything");
	await expect(page.locator("[role=alert]:not([data-toast-alert])")).toContainText("Too many attempts");
	const button = page.locator("form button[type='submit']");
	await expect(button).toBeDisabled();
	await expect(button).toContainText("Retry in");
	await page.clock.runFor(4000);
	await expect(button).toBeEnabled();
	await expect(button).toHaveText("Sign in");
});

test("correct credentials sign in", async ({ page }) => {
	await page.goto("/ui/login");
	await submit(page, DEMO_LOGIN);
	await page.waitForURL((url) => !url.pathname.endsWith("/login"));
});

const NEW_PASSWORD = "Fresh-Passw0rd-42";

async function signInPending(page, request) {
	const pending = await request.post(`${CONTROL_URL}/external/require-password-change?name=operator`);
	expect(pending.ok()).toBe(true);
	await page.goto("/ui/login");
	await page.locator("#name").fill("operator");
	await page.locator("#password").fill(DEMO_LOGIN);
	await page.locator("#password").press("Enter");
	await expect(page).toHaveURL(/\/ui\/change-password$/);
}

/** The Show/Hide toggle sits behind its input in the same input group (DMS-FORM-004) and toggles the masking. */
async function expectToggleBehind(page, id) {
	const input = page.locator(`#${id}`);
	const toggle = page.locator(`[data-password-toggle="${id}"]`);
	await expect(toggle).toBeVisible();
	await expect.poll(async () => {
		const [field, button] = await Promise.all([input.boundingBox(), toggle.boundingBox()]);
		return button.x >= field.x + field.width - 1 && button.y >= field.y - 1 && button.y + button.height <= field.y + field.height + 1;
	}, { message: `${id}: toggle behind the input` }).toBe(true);
	await expect(input.locator("xpath=ancestor::*[contains(@class, 'ui-input-group')][1]").locator(`[data-password-toggle="${id}"]`)).toHaveCount(1);
	await toggle.click();
	await expect(input).toHaveAttribute("type", "text");
	await expect(toggle).toHaveAccessibleName("Hide password");
	await toggle.click();
	await expect(input).toHaveAttribute("type", "password");
}

for (const theme of ["light", "dark"]) {
	test(`the login password field has its toggle behind the field in the ${theme} theme`, async ({ page }) => {
		await page.goto("/ui/login");
		await setTheme(page, theme);
		await expect(page.locator("#password")).toHaveAttribute("autocomplete", "current-password");
		await expectToggleBehind(page, "password");
		await expect(page.locator("[data-password-requirements], [data-password-generate], [data-password-copy]")).toHaveCount(0);
	});
	test(`required password change shows both fields with the toggle behind the input and a closed panel in the ${theme} theme`, async ({ page, request }) => {
		await watchCsp(page);
		await signInPending(page, request);
		await setTheme(page, theme);
		await expect(page.getByRole("heading", { level: 1, name: "Change your password" })).toBeVisible();
		await expect(page.locator("#new_password")).toHaveAttribute("autocomplete", "new-password");
		await expect(page.locator("#confirm_password")).toHaveAttribute("autocomplete", "new-password");
		await expect(page.getByLabel("New password", { exact: true })).toBeVisible();
		await expect(page.getByLabel("Confirm new password")).toBeVisible();
		await expectToggleBehind(page, "new_password");
		await expectToggleBehind(page, "confirm_password");
		const panel = page.locator("#change-password-form [data-password-requirements]");
		await expect(panel).toHaveCount(1);
		await expect(panel).not.toHaveAttribute("open", "");
		await expect(panel.locator("[data-req-summary]")).toHaveText("Password requirements");
		await expect(page.locator("#confirm_password").locator("xpath=ancestor::*[@data-password-field]").locator("small.text-muted")).toHaveCount(0);
		await page.locator("#new_password").fill("abc");
		await expect(page.locator("#new_password-requirements [data-req='length']")).toHaveAttribute("data-state", "invalid");
		await expect(page.locator("#new_password-requirements [data-req='lower']")).toHaveAttribute("data-state", "valid");
		await expect(panel.locator("[data-req-summary]")).toHaveText("1 of 3 requirements met");
		await page.locator("#new_password").fill(NEW_PASSWORD);
		await expect(page.locator("#new_password-requirements [data-req='strength']")).toHaveAttribute("data-state", "valid");
		await expect(panel.locator("[data-req-summary]")).toHaveText("All requirements met");
		await expect(panel).not.toHaveAttribute("open", "");
		expect(await overflowsHorizontally(page)).toBe(false);
		expect(await cspViolations(page)).toEqual([]);
		await reportScreenshot(page, { path: `.agents/reports/login/change-password-${theme}.png`, fullPage: true });
	});
}

test("a refused new password opens the requirements panel and focuses the invalid field", async ({ page, request, allow }) => {
	allow.status(422, "/ui/change-password");
	await signInPending(page, request);
	await page.locator("#new_password").fill("password123");
	await page.locator("#confirm_password").fill("password123");
	await page.locator("#confirm_password").press("Enter");
	const input = page.locator("#new_password");
	await expect(input).toHaveAttribute("aria-invalid", "true");
	await expect(input).toBeFocused();
	await expect(page.locator("#new_password-error")).toBeVisible();
	await expect(page.locator("#change-password-form [data-password-requirements]")).toHaveAttribute("open", "");
	await expect(input).toHaveAttribute("aria-describedby", /new_password-requirements.*new_password-error/);
});

test("the required password change offers no Generate, Copy or sign-out and keeps the requirements panel", async ({ page, request }) => {
	await signInPending(page, request);
	const form = page.locator("#change-password-form");
	await expect(form.locator("#new_password")).toBeVisible();
	await expect(form.getByRole("button", { name: "Generate password", exact: true })).toHaveCount(0);
	await expect(form.getByRole("button", { name: "Copy to clipboard", exact: true })).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(0);
	await expect(form.locator("[data-password-requirements]")).toHaveCount(1);
});
test("a mismatching confirmation is flagged at once and blocks the submit", async ({ page, request }) => {
	await signInPending(page, request);
	await page.locator("#new_password").fill(NEW_PASSWORD);
	await page.locator("#confirm_password").fill(`${NEW_PASSWORD}x`);
	const hint = page.locator("#confirm_password-error");
	await expect(hint).toBeVisible();
	await expect(hint).toContainText("do not match");
	await expect(page.locator("#confirm_password")).toHaveAttribute("aria-invalid", "true");
	await expect(page.locator("#confirm_password")).toHaveAttribute("aria-describedby", /confirm_password-error/);
	await page.locator("#confirm_password").press("Enter");
	await expect(page).toHaveURL(/\/ui\/change-password$/);
	await expect(page.locator("#confirm_password")).toBeFocused();
});

test("the server refuses a mismatching confirmation on its own", async ({ page, request }) => {
	await signInPending(page, request);
	const answer = await page.request.post("/ui/change-password", {
		headers: { ...(await unsafeHeaders(page.context())), "HX-Request": "true" },
		form: { new_password: NEW_PASSWORD, confirm_password: `${NEW_PASSWORD}x` },
	});
	expect(answer.status()).toBe(422);
	expect(await answer.text()).toContain("do not match");
	await page.goto("/ui/change-password");
	await expect(page.locator("#new_password")).toBeVisible();
});

test("a matching confirmation changes the password and the next sign-in reaches the dashboard", async ({ page, request }) => {
	await signInPending(page, request);
	await page.locator("#new_password").fill(NEW_PASSWORD);
	await page.locator("#confirm_password").fill(NEW_PASSWORD);
	await page.locator("#confirm_password").press("Enter");
	await expect(page).toHaveURL(/\/ui\/login$/);
	await page.locator("#name").fill("operator");
	await page.locator("#password").fill(NEW_PASSWORD);
	await page.locator("#password").press("Enter");
	await expect(page).toHaveURL(/\/ui\/dashboard$/);
});
