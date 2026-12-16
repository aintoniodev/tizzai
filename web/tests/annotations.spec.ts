// Learner annotations: a mark drawn on one device reaches the other, and the board
// tells the learner's marks from the tutor's shapes. The session server runs the
// scripted fake tutor (tests/fake/session.yaml): it draws A (a rectangle at 80, 120)
// and B (an ellipse at 400, 120, 200 x 110).
import { type Browser, type BrowserContext, expect, type Page, test } from "@playwright/test";

const LAPTOP = { viewport: { width: 1440, height: 900 } };
const IPAD = { viewport: { width: 1180, height: 820 }, hasTouch: true, deviceScaleFactor: 2 };

type Element = { id: string; type: string; strokeColor: string; by?: unknown };

const contexts: BrowserContext[] = [];

async function open(browser: Browser, device: typeof LAPTOP | typeof IPAD): Promise<Page> {
  const context = await browser.newContext({ ...device, permissions: ["microphone"] });
  contexts.push(context);
  const page = await context.newPage();
  await page.goto("/");
  await expect(page.getByTestId("board")).toHaveText("conectada");
  await expect(page.getByTestId("voice")).not.toHaveText("");
  return page;
}

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
});

test.afterEach(async () => {
  for (const context of contexts.splice(0)) await context.close();
});

/** Every element on the board, text labels left out, with who drew it. */
async function elements(page: Page): Promise<Element[]> {
  return page.evaluate(() =>
    window
      .__tizzai!.api.getSceneElements()
      .filter((e) => e.type !== "text")
      .map((e) => ({ id: e.id, type: e.type, strokeColor: e.strokeColor, by: e.customData?.by })),
  );
}

const marks = async (page: Page) => (await elements(page)).filter((e) => e.type === "freedraw");

/** Draws a loop around a scene point with the pencil: a pen pointer, as an Apple Pencil sends. */
async function penLoop(page: Page, center: { x: number; y: number }, rx: number, ry: number) {
  await page.evaluate(() => window.__tizzai!.api.setActiveTool({ type: "freedraw" }));
  const points = await page.evaluate(
    ({ center, rx, ry }) => {
      const { scrollX, scrollY, zoom, offsetLeft, offsetTop } = window.__tizzai!.api.getAppState();
      return Array.from({ length: 37 }, (_, i) => {
        const a = (2 * Math.PI * 0.97 * i) / 36;
        const x = center.x + rx * Math.cos(a);
        const y = center.y + ry * Math.sin(a);
        return { x: (x + scrollX) * zoom.value + offsetLeft, y: (y + scrollY) * zoom.value + offsetTop };
      });
    },
    { center, rx, ry },
  );
  const cdp = await page.context().newCDPSession(page);
  const pen = { button: "left" as const, pointerType: "pen" as const, clickCount: 1 };
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", ...points[0], pointerType: "pen" });
  await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", ...points[0], ...pen, buttons: 1 });
  for (const p of points.slice(1)) {
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", ...p, ...pen, buttons: 1 });
  }
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", ...points.at(-1)!, ...pen, buttons: 0 });
}

async function lessonDrawn(laptop: Page, ipad: Page) {
  await laptop.getByTestId("start").click();
  for (const page of [laptop, ipad]) {
    await expect.poll(async () => (await elements(page)).map((e) => e.id), { timeout: 10_000 }).toEqual(["a", "b"]);
    await expect.poll(() => page.evaluate(() => window.__tizzai!.idle())).toBe(true);
  }
}

test("a circle drawn with the pencil on the iPad appears on the laptop, as the learner's", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);
  await lessonDrawn(laptop, ipad);

  await penLoop(ipad, { x: 500, y: 175 }, 135, 85);

  await expect.poll(() => marks(laptop)).toHaveLength(1);
  const [mark] = await marks(laptop);
  // The iPad keeps one copy of its mark: the server's echo replaced it, same id.
  await expect.poll(() => marks(ipad)).toEqual([mark]);
  expect(mark.by).toBe("learner");
  expect(mark.strokeColor).toBe("#1971c2");
  // The tutor's shapes are the tutor's, in dark ink.
  for (const shape of (await elements(laptop)).filter((e) => e.type !== "freedraw")) {
    expect(shape).toMatchObject({ by: "tutor", strokeColor: "#1e1e1e" });
  }
});

test("a mark erased on one device leaves every device, and a late device gets the marks", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);
  await lessonDrawn(laptop, ipad);
  await penLoop(ipad, { x: 500, y: 175 }, 135, 85);
  await penLoop(ipad, { x: 190, y: 165 }, 150, 75);
  await expect.poll(() => marks(laptop)).toHaveLength(2);

  const late = await open(browser, LAPTOP);
  await expect.poll(() => marks(late)).toEqual(await marks(laptop));

  const [first] = await marks(laptop);
  await laptop.evaluate((id) => {
    const api = window.__tizzai!.api;
    api.updateScene({
      elements: api.getSceneElementsIncludingDeleted().map((e) => (e.id === id ? { ...e, isDeleted: true, version: e.version + 1 } : e)),
    });
  }, first.id);

  for (const page of [ipad, late, laptop]) {
    await expect.poll(async () => (await marks(page)).map((m) => m.id)).not.toContain(first.id);
    await expect.poll(() => marks(page)).toHaveLength(1);
  }
});
