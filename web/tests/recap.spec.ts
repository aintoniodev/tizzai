import { expect, type Page, test } from "@playwright/test";
import { closePaired, pairOpen } from "./helpers";

// At the recap the server sends a fit-board operation (server/tests/test_check_questions.py):
// the view moves so that everything drawn fits on the screen.
const shapes = [
  { id: "respuesta", kind: "rectangle", label: "Respuesta", x: 120, y: 160 },
  { id: "juez", kind: "ellipse", label: "Juez", x: 2600, y: 160 },
  { id: "sello", kind: "diamond", label: "Pasa o no pasa", x: 1400, y: 1900 },
];
const ops = [
  ...shapes.map((shape, i) => ({ type: "board-op", seq: i + 1, op: "add-shape", shape })),
  { type: "board-op", seq: shapes.length + 1, op: "fit-board" },
];

type Box = { id: string; left: number; top: number; right: number; bottom: number };

/** Each element's box on screen, in CSS pixels, and the screen's size. */
async function onScreen(page: Page) {
  return page.evaluate(() => {
    const api = window.__tizzai!.api;
    const { scrollX, scrollY, zoom, width, height } = api.getAppState();
    const boxes = api.getSceneElements().map((e) => ({
      id: e.id,
      left: (e.x + scrollX) * zoom.value,
      top: (e.y + scrollY) * zoom.value,
      right: (e.x + e.width + scrollX) * zoom.value,
      bottom: (e.y + e.height + scrollY) * zoom.value,
    }));
    return { boxes, width, height };
  });
}

function outside(boxes: Box[], width: number, height: number) {
  return boxes
    .filter((b) => b.left < 0 || b.top < 0 || b.right > width || b.bottom > height)
    .map((b) => b.id);
}

let page: Page;

test.beforeEach(async ({ browser, request }) => {
  // An empty session; the board has heard from the server before the test sends it operations.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
  page = await pairOpen(browser, request);
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
});

test.afterEach(closePaired);

test("the recap moves the view so that the whole board fits on screen", async () => {
  await page.evaluate((all) => all.slice(0, -1).forEach((op) => window.__tizzai!.receive(op)), ops);
  // Each shape is drawn stroke by stroke before it is committed to the board.
  await page.waitForFunction(() => window.__tizzai!.idle());
  const before = await onScreen(page);
  expect(before.boxes).toHaveLength(6);
  expect(outside(before.boxes, before.width, before.height)).not.toEqual([]);

  await page.evaluate((op) => window.__tizzai!.receive(op), ops.at(-1));
  await page.waitForFunction(() => window.__tizzai!.idle());

  await expect
    .poll(async () => {
      const after = await onScreen(page);
      return outside(after.boxes, after.width, after.height);
    })
    .toEqual([]);
  await page.screenshot({ path: "test-results/recap.png" });
});
