import { expect, test } from "@playwright/test";

// What the session server lists at /api/lessons (server/tests/test_bot.py checks the server side).
const lessons = [
  { id: "juez-en-dos-trazos", title: "Un juez en dos trazos", private: false, problems: [] },
  { id: "validar-un-juez", title: "Cómo se valida un juez", private: false, problems: [] },
  { id: "juez-con-datos-reales", title: "Un juez con datos reales", private: true, problems: [] },
  { id: "roto", title: "Una lección rota", private: true, problems: ["segment 'a' has no hints"] },
];

test.beforeEach(async ({ page }) => {
  await page.route("/api/lessons", (route) => route.fulfill({ json: lessons }));
});

test("the board lists the lessons, marking private and broken ones", async ({ page }) => {
  await page.goto("/");

  const picker = page.getByRole("combobox", { name: "Lección" });
  await expect(picker.getByRole("option")).toHaveText([
    "Un juez en dos trazos",
    "Cómo se valida un juez",
    "Un juez con datos reales (privada)",
    "Una lección rota (no se puede dar: segment 'a' has no hints)",
  ]);
  await expect(picker.getByRole("option", { name: /rota/ })).toBeDisabled();
});

test("starting the session asks the server for the chosen lesson", async ({ page }) => {
  // The offer is where the chosen lesson travels; answering it is the server's job, not this test's.
  const offer = page.waitForRequest((request) => request.url().endsWith("/api/offer"));
  await page.route("/api/offer", (route) => route.abort());
  await page.goto("/");

  await page.getByRole("combobox", { name: "Lección" }).selectOption("juez-con-datos-reales");
  await page.getByRole("button", { name: "Empezar la lección" }).click();

  expect((await offer).postDataJSON().requestData).toEqual({ lesson: "juez-con-datos-reales" });
});

test("the board says so when the server cannot list the lessons", async ({ page }) => {
  await page.route("/api/lessons", (route) => route.fulfill({ status: 500, body: "boom" }));
  await page.goto("/");

  await expect(page.getByTestId("status")).toContainText("no puedo listar las lecciones");
  await expect(page.getByRole("button", { name: "Empezar la lección" })).toBeDisabled();
});
