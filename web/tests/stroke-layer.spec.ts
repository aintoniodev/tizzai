import { expect, type Page, test } from "@playwright/test";

// The stroke layer (ADR-0002): each tutor shape is drawn stroke by stroke before
// it becomes an Excalidraw element, and signals mark what the tutor talks about.
// The operations match what server/tests/test_board_tools.py asserts on the server.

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

async function open(page: Page) {
  await page.goto("/");
  await page.waitForFunction(() => window.__tizzai !== undefined);
}

async function receive(page: Page, ...ops: object[]) {
  await page.evaluate((ops) => ops.forEach((op) => window.__tizzai!.receive(op)), ops);
}

async function elementIds(page: Page): Promise<string[]> {
  return page.evaluate(() => window.__tizzai!.api.getSceneElements().map((e) => e.id));
}

async function settled(page: Page) {
  await page.waitForFunction(() => window.__tizzai!.idle());
}

test("a tutor shape is drawn stroke by stroke before it is committed as an element", async ({ page }) => {
  await open(page);

  // Sample the board every frame from the moment the operation arrives.
  const samples = await page.evaluate(async (op) => {
    const { api, receive } = window.__tizzai!;
    const out: { t: number; offset: number | null; committed: boolean; layer: boolean }[] = [];
    const t0 = performance.now();
    receive(op);
    await new Promise<void>((done) => {
      const tick = () => {
        const path = document.querySelector<SVGPathElement>(
          '[data-testid="stroke-layer"] [data-stroke-id="respuesta"] path',
        );
        out.push({
          t: performance.now() - t0,
          offset: path ? parseFloat(getComputedStyle(path).strokeDashoffset) : null,
          committed: api.getSceneElements().some((e) => e.id === "respuesta"),
          layer: path !== null,
        });
        if (performance.now() - t0 < 1500) requestAnimationFrame(tick);
        else done();
      };
      tick();
    });
    return out;
  }, respuesta);

  const drawing = samples.filter((s) => s.layer && !s.committed && s.offset! > 0 && s.offset! < 1);
  expect(drawing.length, "the stroke is seen part-drawn before the element exists").toBeGreaterThan(5);
  const committedAt = samples.find((s) => s.committed)!.t;
  expect(committedAt).toBeGreaterThan(400); // about half a second of drawing
  expect(committedAt).toBeLessThan(1200);
  const last = samples.at(-1)!;
  expect(last.committed).toBe(true);
  expect(last.layer, "the stroke layer lets go of the shape once it is committed").toBe(false);
});

test("shapes that arrive together are drawn one after the other", async ({ page }) => {
  await open(page);
  await receive(page, respuesta, juez);

  await expect.poll(() => elementIds(page)).toContain("respuesta");
  expect(await elementIds(page)).not.toContain("juez");
  await settled(page);
  expect(await elementIds(page)).toEqual(expect.arrayContaining(["respuesta", "juez"]));
});
