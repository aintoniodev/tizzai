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

test.beforeEach(async ({ request }) => {
  // An empty session on the session server, so its snapshot does not undo what the tests send.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
});

async function open(page: Page) {
  await page.goto("/");
  // The board has heard the server's snapshot before the test sends it operations.
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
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

function op(seq: number, fields: object) {
  return { type: "board-op", seq, ...fields };
}

async function signals(page: Page) {
  return page.evaluate(() =>
    [...document.querySelectorAll<SVGGElement>('[data-testid="stroke-layer"] [data-signal]')].map((g) => ({
      shape: g.dataset.signal,
      mark: g.dataset.mark,
      strokes: g.querySelectorAll("path").length,
    })),
  );
}

test("a signal marks a shape on the board until it is cleared", async ({ page }) => {
  await open(page);
  await receive(page, respuesta, juez, op(3, { op: "signal", shape_id: "respuesta", mark: "circle" }));
  await settled(page);

  const [shown] = await signals(page);
  expect(shown).toMatchObject({ shape: "respuesta", mark: "circle" });
  expect(shown.strokes).toBeGreaterThan(0);
  // A signal points; it is not part of the drawing.
  expect(await elementIds(page)).not.toContain("signal:respuesta");
  await page.screenshot({ path: "test-results/signal-circle.png" });

  await receive(page, op(4, { op: "signal", shape_id: "juez", mark: "underline" }));
  await settled(page);
  expect(await signals(page)).toMatchObject([{ shape: "juez", mark: "underline" }]);

  await receive(page, op(5, { op: "clear-signal" }));
  await settled(page);
  expect(await signals(page)).toEqual([]);
});

// Operations are applied in sequence order from 1 on (the shared board, #7), so a
// test that starts with juez numbers it 1.
const juezFirst = { ...juez, seq: 1 };

test("a pointer signal points at its shape", async ({ page }) => {
  await open(page);
  await receive(page, juezFirst, op(2, { op: "signal", shape_id: "juez", mark: "pointer" }));
  await settled(page);

  expect(await signals(page)).toMatchObject([{ shape: "juez", mark: "pointer" }]);
  await page.screenshot({ path: "test-results/signal-pointer.png" });
});

test("a crossed-out shape stays on the board with a red cross over it", async ({ page }) => {
  await open(page);
  await receive(page, juezFirst, op(2, { op: "cross-out", shape_id: "juez" }));
  await settled(page);

  const cross = await page.evaluate(() =>
    window.__tizzai!.api
      .getSceneElements()
      .filter((e) => e.id.startsWith("cross:juez"))
      .map((e) => ({ type: e.type, color: e.strokeColor })),
  );
  expect(cross).toEqual([
    { type: "line", color: "#e03131" },
    { type: "line", color: "#e03131" },
  ]);
  expect(await elementIds(page)).toContain("juez");
  await page.screenshot({ path: "test-results/cross-out.png" });
});

test("connecting two shapes draws a labelled arrow bound to both", async ({ page }) => {
  await open(page);
  await receive(
    page,
    respuesta,
    juez,
    op(3, { op: "connect", arrow: { id: "respuesta->juez", from: "respuesta", to: "juez", label: "la lee" } }),
  );
  await settled(page);

  const arrow = await page.evaluate(() => {
    const scene = window.__tizzai!.api.getSceneElements();
    const a = scene.find((e) => e.id === "respuesta->juez") as any;
    const label = scene.find((e) => "containerId" in e && e.containerId === "respuesta->juez") as any;
    const boundTo = (id: string) =>
      (scene.find((e) => e.id === id)!.boundElements ?? []).some((b) => b.id === "respuesta->juez");
    return {
      type: a?.type,
      start: a?.startBinding?.elementId,
      end: a?.endBinding?.elementId,
      label: label?.text,
      known: boundTo("respuesta") && boundTo("juez"),
    };
  });
  expect(arrow).toEqual({ type: "arrow", start: "respuesta", end: "juez", label: "la lee", known: true });
  await page.screenshot({ path: "test-results/arrow.png" });
});

async function inView(page: Page, id: string) {
  return page.evaluate((id) => {
    const { api } = window.__tizzai!;
    const e = api.getSceneElements().find((e) => e.id === id)!;
    const { scrollX, scrollY, zoom, width, height } = api.getAppState();
    const left = -scrollX;
    const top = -scrollY;
    return (
      e.x >= left && e.y >= top && e.x + e.width <= left + width / zoom.value && e.y + e.height <= top + height / zoom.value
    );
  }, id);
}

const far = op(2, {
  op: "add-shape",
  shape: { id: "lejos", kind: "rectangle", label: "Lejos", x: 3200, y: 2400 },
});

test("a shape drawn outside the visible area brings the view to it", async ({ page }) => {
  await open(page);
  await receive(page, respuesta, far);

  // The view moves before the stroke is drawn, so the learner watches it being drawn.
  await page.waitForFunction(() => document.querySelector('[data-stroke-id="lejos"]') !== null);
  expect(await inView(page, "respuesta")).toBe(false);
  await settled(page);
  expect(await inView(page, "lejos")).toBe(true);
});

test("moving the view brings a shape on the board back into view", async ({ page }) => {
  await open(page);
  await receive(page, respuesta, far);
  await settled(page);
  expect(await inView(page, "respuesta")).toBe(false);

  await receive(page, op(3, { op: "move-view", shape_id: "respuesta" }));
  await settled(page);
  expect(await inView(page, "respuesta")).toBe(true);
});

test("a signal stays on its shape when the learner scrolls the board", async ({ page }) => {
  await open(page);
  await receive(page, respuesta, op(2, { op: "signal", shape_id: "respuesta", mark: "circle" }));
  await settled(page);

  const offset = () =>
    page.evaluate(() => {
      const { api } = window.__tizzai!;
      const shape = api.getSceneElements().find((e) => e.id === "respuesta")!;
      const { scrollX, scrollY, zoom } = api.getAppState();
      const mark = document.querySelector('[data-signal="respuesta"]')!.getBoundingClientRect();
      // Where the shape is on screen, and where its circle is.
      return { dx: mark.left - (shape.x + scrollX) * zoom.value, dy: mark.top - (shape.y + scrollY) * zoom.value };
    });
  const before = await offset();
  await page.evaluate(() => {
    const { api } = window.__tizzai!;
    const { scrollX, scrollY } = api.getAppState();
    api.updateScene({ appState: { scrollX: scrollX - 250, scrollY: scrollY + 120 } });
  });
  await page.evaluate(() => new Promise(requestAnimationFrame));

  const after = await offset();
  expect(Math.abs(after.dx - before.dx)).toBeLessThan(1);
  expect(Math.abs(after.dy - before.dy)).toBeLessThan(1);
});

test("a snapshot rebuilds crosses, arrows and the current signal at once, without drawing them", async ({ page }) => {
  await open(page);
  const snapshot = {
    type: "board-snapshot",
    seq: 6,
    ops: [
      respuesta,
      juez,
      op(3, { op: "connect", arrow: { id: "respuesta->juez", from: "respuesta", to: "juez", label: "la lee" } }),
      op(4, { op: "cross-out", shape_id: "respuesta" }),
      op(5, { op: "signal", shape_id: "respuesta", mark: "circle" }),
      op(6, { op: "signal", shape_id: "juez", mark: "underline" }),
    ],
  };

  // Right after the snapshot arrives (one frame), the board is whole and nothing is being drawn.
  const seen = await page.evaluate(async (snapshot) => {
    window.__tizzai!.receive(snapshot);
    await new Promise(requestAnimationFrame);
    return {
      ids: window.__tizzai!.api.getSceneElements().map((e) => e.id),
      drawing: document.querySelectorAll("[data-stroke-id]").length,
    };
  }, snapshot);

  expect(seen.ids).toEqual(
    expect.arrayContaining(["respuesta", "juez", "respuesta->juez", "cross:respuesta:1", "cross:respuesta:2"]),
  );
  expect(seen.drawing).toBe(0);
  await settled(page);
  expect(await signals(page)).toMatchObject([{ shape: "juez", mark: "underline" }]);
  const bound = await page.evaluate(() => {
    const a = window.__tizzai!.api.getSceneElements().find((e) => e.id === "respuesta->juez") as any;
    return [a?.startBinding?.elementId, a?.endBinding?.elementId];
  });
  expect(bound).toEqual(["respuesta", "juez"]);

  // Live operations after the snapshot are drawn as usual.
  await receive(page, op(7, { op: "clear-signal" }));
  await settled(page);
  expect(await signals(page)).toEqual([]);
});

test("a snapshot whose signal was cleared shows no signal", async ({ page }) => {
  await open(page);
  await receive(page, respuesta, op(2, { op: "signal", shape_id: "respuesta", mark: "circle" }));
  await settled(page);
  expect(await signals(page)).toHaveLength(1);

  await receive(page, {
    type: "board-snapshot",
    seq: 3,
    ops: [respuesta, op(2, { op: "signal", shape_id: "respuesta", mark: "circle" }), op(3, { op: "clear-signal" })],
  });
  await settled(page);

  expect(await signals(page)).toEqual([]);
  expect(await elementIds(page)).toContain("respuesta");
});
