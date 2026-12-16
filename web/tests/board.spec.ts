import { expect, type Page, test } from "@playwright/test";
import { closePaired, pairOpen } from "./helpers";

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

let page: Page;

test.beforeEach(async ({ browser, request }) => {
  // An empty session; the board has heard from the server before the test sends it operations.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
  page = await pairOpen(browser, request);
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
});

test.afterEach(closePaired);

test("each board operation adds the tutor's shape with its label written on it", async () => {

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

test("an operation received twice is applied once", async () => {

  await page.evaluate((op) => {
    window.__tizzai!.receive(op);
    window.__tizzai!.receive(op);
  }, respuesta);
  await page.waitForFunction(() => window.__tizzai!.idle());

  expect((await board(page)).filter((e) => e.type === "rectangle")).toHaveLength(1);
});

// A lesson switch starts a new session, whose sequence numbers start again at 1.
// An operation of the old session, still on its way, must not take a new one's place.
const shape = (session: string, seq: number, id: string, x: number) => ({
  type: "board-op",
  session,
  seq,
  op: "add-shape",
  shape: { id, kind: "rectangle", label: id, x, y: 160 },
});
const snapshot = (session: string) => ({ type: "board-snapshot", session, seq: 0, ops: [] });

async function shapes(page: Page): Promise<string[]> {
  await page.waitForFunction(() => window.__tizzai!.idle());
  return (await board(page)).filter((e) => e.type === "rectangle").map((e) => e.id);
}

test("an early operation of the old session is dropped when a new session starts", async () => {
  await page.evaluate((messages) => messages.forEach((m) => window.__tizzai!.receive(m)), [
    snapshot("vieja"),
    shape("vieja", 2, "vieja-2", 120), // waits for the old session's operation 1, which never comes
    snapshot("nueva"),
    shape("nueva", 1, "nueva-1", 120),
    shape("nueva", 2, "nueva-2", 460),
  ]);

  expect(await shapes(page)).toEqual(["nueva-1", "nueva-2"]);
});

test("a late operation of the old session is dropped once the new session's board came", async () => {
  await page.evaluate((messages) => messages.forEach((m) => window.__tizzai!.receive(m)), [
    snapshot("vieja"),
    snapshot("nueva"),
    shape("vieja", 1, "vieja-1", 120),
    shape("nueva", 1, "nueva-1", 120),
  ]);

  expect(await shapes(page)).toEqual(["nueva-1"]);
});
