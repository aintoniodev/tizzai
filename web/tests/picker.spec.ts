import { expect, test } from "@playwright/test";

// What the session server lists at /api/lessons (server/tests/test_bot.py checks the server side).
const lessons = [
  { id: "juez-en-dos-trazos", title: "Un juez en dos trazos", private: false, problems: [] },
  { id: "validar-un-juez", title: "Cómo se valida un juez", private: false, problems: [] },
  { id: "juez-con-datos-reales", title: "Un juez con datos reales", private: true, problems: [] },
  { id: "roto", title: "Una lección rota", private: true, problems: ["segment 'a' has no hints"] },
];

test("the board lists the lessons, marking private and broken ones", async ({ page }) => {
  await page.route("/api/lessons", (route) => route.fulfill({ json: lessons }));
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

test("the board says so when the server cannot list the lessons", async ({ page }) => {
  await page.route("/api/lessons", (route) => route.fulfill({ status: 500, body: "boom" }));
  await page.goto("/");

  await expect(page.getByTestId("status")).toContainText("no puedo listar las lecciones");
  await expect(page.getByRole("button", { name: "Empezar la lección" })).toBeDisabled();
});

test("starting the session gives the chosen lesson", async ({ page, request }) => {
  // Through the session server (tizzai.fake_server): its lessons are tests/fake/lessons.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
  await page.goto("/");
  const picker = page.getByRole("combobox", { name: "Lección" });
  await expect(picker.getByRole("option")).toHaveText([
    "Tres formas",
    "Una forma sola",
    /^Una cita rota/,
  ]);

  await picker.selectOption("una-forma");
  await page.getByRole("button", { name: "Empezar la lección" }).click();

  // The fake tutor draws the lesson's shape: only Una forma sola has a shape x.
  await expect
    .poll(() => page.evaluate(() => window.__tizzai!.api.getSceneElements().map((e) => e.id)), { timeout: 10_000 })
    .toEqual(["x", expect.any(String)]);
  // The picker stays open: choosing another lesson asks first (shared-board.spec.ts).
  await expect(picker).toHaveValue("una-forma");
  await expect(page.getByRole("button", { name: "Terminar", exact: true })).toBeVisible();
});

test("a lesson whose cited quote is not in its source is listed as one that cannot be given", async ({
  page,
  request,
}) => {
  // Through the session server: tests/fake/private/citada-rota.yaml quotes words its source lacks.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
  await page.goto("/");
  const picker = page.getByRole("combobox", { name: "Lección" });

  const broken = picker.getByRole("option", { name: /Una cita rota/ });
  await expect(broken).toHaveText(
    "Una cita rota (no se puede dar: segment 'cita' quotes «Esta forma es una elipse», " +
      "which is not in source 'prueba' (fuentes/prueba.txt))",
  );
  await expect(broken).toBeDisabled();
  await expect(picker.selectOption("citada-rota", { timeout: 1_000 })).rejects.toThrow();
  await expect(picker).toHaveValue("tres-formas");
});

test("the board says why the server refuses the chosen lesson", async ({ page, request }) => {
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
  // A lesson that broke after the board listed it (server/tests/test_session_host.py).
  await page.route("/api/session", (route) =>
    route.fulfill({ status: 422, json: { problems: ["segment 'a' has no hints"] } }),
  );
  await page.goto("/");
  await page.getByRole("combobox", { name: "Lección" }).selectOption("una-forma");

  await page.getByRole("button", { name: "Empezar la lección" }).click();

  await expect(page.getByTestId("status")).toHaveText("error: segment 'a' has no hints");
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
});
