// Interruptions and pauses on the board: a freeze stops the board animating at once,
// and the pause button reaches the session server from any device.
import { type Browser, type BrowserContext, expect, type Page, test } from "@playwright/test";

const shape = (seq: number, id: string, x: number) => ({
  type: "board-op",
  seq,
  op: "add-shape",
  shape: { id, kind: "rectangle", label: id, x, y: 160 },
});
const freeze = (seq: number, reason = "interruption") => ({ type: "board-op", seq, op: "freeze", reason });
const unfreeze = (seq: number) => ({ type: "board-op", seq, op: "unfreeze" });

const contexts: BrowserContext[] = [];

async function open(browser: Browser): Promise<Page> {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, permissions: ["microphone"] });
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

/** Sample the stroke layer every frame for `ms` after receiving `ops`. */
async function watch(page: Page, ops: object[], ms: number) {
  return page.evaluate(
    async ({ ops, ms }) => {
      const { api, receive } = window.__tizzai!;
      const layer = document.querySelector<SVGSVGElement>('[data-testid="stroke-layer"]')!;
      const out: { t: number; running: number; committed: string[] }[] = [];
      const t0 = performance.now();
      ops.forEach((op) => receive(op));
      await new Promise<void>((done) => {
        const tick = () => {
          out.push({
            t: performance.now() - t0,
            running: layer.getAnimations({ subtree: true }).filter((a) => a.playState === "running").length,
            committed: api.getSceneElements().map((e) => e.id),
          });
          if (performance.now() - t0 < ms) requestAnimationFrame(tick);
          else done();
        };
        tick();
      });
      return out;
    },
    { ops, ms },
  );
}

test("on freeze the board stops animating at once, and animates again once unfrozen", async ({ browser }) => {
  const page = await open(browser);

  // A stroke is half drawn when the freeze arrives.
  const drawing = await watch(page, [shape(1, "a", 120)], 200);
  expect(drawing.at(-1)!.running).toBeGreaterThan(0);
  const frozen = await watch(page, [freeze(2)], 150);
  // Within two frames nothing moves, and the half-drawn stroke is on the board, whole.
  expect(frozen.slice(2).every((s) => s.running === 0)).toBe(true);
  expect(frozen.at(-1)!.committed).toContain("a");
  await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "interruption");

  // While frozen, a new shape appears whole, without being drawn.
  const still = await watch(page, [shape(3, "b", 420)], 300);
  expect(still.every((s) => s.running === 0)).toBe(true);
  expect(still.at(-1)!.committed).toContain("b");

  // Unfrozen, the next shape is drawn stroke by stroke again.
  const thawed = await watch(page, [unfreeze(4), shape(5, "c", 720)], 300);
  expect(thawed.some((s) => s.running > 0)).toBe(true);
  await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "");
});

test("the pause button pauses and resumes the session on every device", async ({ browser }) => {
  const laptop = await open(browser);
  const ipad = await open(browser);
  await laptop.getByTestId("start").click();
  await expect(laptop.getByTestId("pause")).toHaveText("Pausa", { timeout: 10_000 });

  await ipad.getByTestId("pause").click();

  for (const page of [laptop, ipad]) {
    await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "pause");
    await expect(page.getByTestId("pause")).toHaveText("Seguir");
  }

  await laptop.getByTestId("pause").click();

  for (const page of [laptop, ipad]) {
    await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "");
    await expect(page.getByTestId("pause")).toHaveText("Pausa");
  }
});

test("a device that opens a frozen board sees it frozen", async ({ browser }) => {
  const page = await open(browser);
  await page.evaluate(
    (ops) => window.__tizzai!.receive({ type: "board-snapshot", seq: 2, ops }),
    [shape(1, "a", 120), freeze(2, "pause")],
  );
  await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "pause");

  const still = await watch(page, [shape(3, "b", 420)], 300);
  expect(still.every((s) => s.running === 0)).toBe(true);
  expect(still.at(-1)!.committed).toEqual(expect.arrayContaining(["a", "b"]));
});
