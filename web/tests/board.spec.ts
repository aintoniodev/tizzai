import { expect, type Page, test } from "@playwright/test";

type Element = { id: string; type: string; text?: string };

// The board operations the session server sends for the walking-skeleton lesson
// (server/tests/test_session.py asserts the server side of the same messages).
const respuesta = {
  type: "board-op",
  seq: 1,
  op: "add-shape",
  shape: { id: "respuesta", kind: "rectangle", label: "Respuesta", x: 120, y: 160 },
};
const juez = {
  type: "board-op",
  seq: 2,
  op: "add-shape",
  shape: { id: "juez", kind: "ellipse", label: "Juez", x: 460, y: 160 },
};

async function board(page: Page): Promise<Element[]> {
  return page.evaluate(() =>
    window.__tizzai!.api
      .getSceneElements()
      .map((e) => ({ id: e.id, type: e.type, text: "text" in e ? e.text : undefined })),
  );
}

test.beforeEach(async ({ page, request }) => {
  // An empty session; the board has heard from the server before the test sends it operations.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
  await page.goto("/");
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
});

test("each board operation adds the tutor's shape with its label written on it", async ({ page }) => {

  await page.evaluate(([a, b]) => {
    window.__tizzai!.receive(a);
    window.__tizzai!.receive(b);
  }, [respuesta, juez]);
  await page.waitForFunction(() => window.__tizzai!.idle());

  const elements = await board(page);
  expect(elements.filter((e) => e.type !== "text").map((e) => [e.id, e.type])).toEqual([
    ["respuesta", "rectangle"],
    ["juez", "ellipse"],
  ]);
  expect(elements.filter((e) => e.type === "text").map((e) => e.text)).toEqual(["Respuesta", "Juez"]);
  await page.screenshot({ path: "test-results/board.png" });
});

test("an operation received twice is applied once", async ({ page }) => {

  await page.evaluate((op) => {
    window.__tizzai!.receive(op);
    window.__tizzai!.receive(op);
  }, respuesta);
  await page.waitForFunction(() => window.__tizzai!.idle());

  expect((await board(page)).filter((e) => e.type === "rectangle")).toHaveLength(1);
});
