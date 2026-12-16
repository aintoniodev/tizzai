// The live session protocol from the browser: pairing is required, pairing tokens
// are one-time, the shared clock schedules presentation, cuts freeze at once, and
// the voice lease drives the voice controls.
import { expect, test } from "@playwright/test";
import { closePaired, openContext, pairOpen, pairToken } from "./helpers";

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
});

test.afterEach(closePaired);

test("an unpaired device sees the pairing screen and no board", async ({ browser }) => {
  const context = await openContext(browser);
  const page = await context.newPage();
  await page.goto("/");

  await expect(page.getByTestId("pairing")).toBeVisible();
  await expect(page.getByTestId("pair-code")).toBeVisible();
  await expect(page.getByTestId("pair-submit")).toBeVisible();
  await expect(page.getByTestId("board")).toHaveCount(0);
  await expect(page.getByTestId("voice")).toHaveCount(0);
});

test("a device pairs with the code in the form and connects", async ({ browser, request }) => {
  const token = await pairToken(request);
  const context = await openContext(browser);
  const page = await context.newPage();
  await page.goto("/");
  await expect(page.getByTestId("pairing")).toBeVisible();

  // The form accepts a full pairing link as well as the bare token.
  await page.getByTestId("pair-code").fill(`/?pair=${encodeURIComponent(token)}`);
  await page.getByTestId("pair-submit").click();

  await expect(page.getByTestId("board")).toHaveText("conectada");
  await expect(page.getByTestId("voice")).not.toHaveText("");
  await expect(page.getByTestId("pairing")).toHaveCount(0);
});

test("a pairing token pairs a device once and a reused token is refused", async ({ browser, request }) => {
  const token = await pairToken(request);

  const firstContext = await openContext(browser);
  const first = await firstContext.newPage();
  await first.goto(`/?pair=${encodeURIComponent(token)}`);
  await expect(first.getByTestId("board")).toHaveText("conectada");
  await expect(first.getByTestId("voice")).toHaveText("Nadie tiene la voz");
  await expect.poll(() => new URL(first.url()).searchParams.has("pair")).toBe(false);

  const secondContext = await openContext(browser);
  const second = await secondContext.newPage();
  await second.goto(`/?pair=${encodeURIComponent(token)}`);
  await expect(second.getByTestId("pairing")).toBeVisible();
  await expect(second.getByTestId("pair-error")).toContainText("No se pudo emparejar");
  await expect(second.getByTestId("board")).toHaveCount(0);
});

test("a view-only device sees the board but no controls to change it", async ({ browser, request }) => {
  const page = await pairOpen(browser, request, { capabilities: ["view"] });

  await expect(page.getByTestId("board")).toHaveText("conectada");
  await expect(page.getByTestId("start")).toHaveCount(0);
  await expect(page.getByTestId("pause")).toHaveCount(0);
  await expect(page.getByTestId("take-voice")).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "Lección" })).toBeDisabled();
});

test("the live link syncs the shared server clock", async ({ browser, request }) => {
  const page = await pairOpen(browser, request);
  await expect
    .poll(() => page.evaluate(() => window.__tizzai!.clockSettled), { timeout: 5_000 })
    .toBe(true);

  const first = await page.evaluate(() => ({
    offset: window.__tizzai!.clockOffset,
    serverTime: window.__tizzai!.serverTime(),
    device: window.__tizzai!.device,
  }));
  expect(Number.isFinite(first.offset)).toBe(true);
  expect(Number.isFinite(first.serverTime)).toBe(true);
  expect(typeof first.device).toBe("string");
  expect(first.device).not.toBe("");

  await page.waitForTimeout(80);
  const second = await page.evaluate(() => window.__tizzai!.serverTime());
  expect(second).toBeGreaterThan(first.serverTime);
});

test("a live board operation with present_at waits for the shared clock", async ({ browser, request }) => {
  const page = await pairOpen(browser, request);
  await expect
    .poll(() => page.evaluate(() => window.__tizzai!.clockSettled), { timeout: 5_000 })
    .toBe(true);

  const result = await page.evaluate(async () => {
    const surface = window.__tizzai!;
    const presentAt = surface.serverTime() + 0.4;
    surface.receive({
      type: "board-op",
      seq: 1,
      op: "add-shape",
      present_at: presentAt,
      shape: { id: "tarde", kind: "rectangle", label: "Tarde", x: 120, y: 160 },
    });
    await new Promise((done) => setTimeout(done, 120));
    const early = {
      committed: surface.api.getSceneElements().some((e) => e.id === "tarde"),
      layer: document.querySelector('[data-stroke-id="tarde"]') !== null,
      idle: surface.idle(),
    };
    await new Promise((done) => setTimeout(done, 450));
    const deadline = performance.now() + 5_000;
    await new Promise<void>((resolve, reject) => {
      const tick = () => {
        if (surface.idle()) resolve();
        else if (performance.now() > deadline) reject(new Error("la pizarra no terminó"));
        else requestAnimationFrame(tick);
      };
      tick();
    });
    return {
      early,
      late: surface.api.getSceneElements().some((e) => e.id === "tarde"),
    };
  });

  expect(result.early.committed).toBe(false);
  expect(result.early.layer).toBe(false);
  expect(result.early.idle).toBe(false);
  expect(result.late).toBe(true);
});

test("a snapshot applies at once and cancels a live operation waiting for its time", async ({
  browser,
  request,
}) => {
  const page = await pairOpen(browser, request);
  await expect
    .poll(() => page.evaluate(() => window.__tizzai!.clockSettled), { timeout: 5_000 })
    .toBe(true);

  const result = await page.evaluate(async () => {
    const surface = window.__tizzai!;
    const op = {
      type: "board-op",
      seq: 1,
      op: "add-shape",
      present_at: surface.serverTime() + 2,
      shape: { id: "importante", kind: "rectangle", label: "Importante", x: 120, y: 160 },
    };
    surface.receive(op);
    await new Promise((done) => setTimeout(done, 50));
    const waiting = {
      committed: surface.api.getSceneElements().some((e) => e.id === "importante"),
      idle: surface.idle(),
    };
    const started = surface.serverTime();
    surface.receive({ type: "board-snapshot", seq: 1, ops: [op] });
    const deadline = performance.now() + 2_000;
    await new Promise<void>((resolve, reject) => {
      const tick = () => {
        if (surface.idle()) resolve();
        else if (performance.now() > deadline) reject(new Error("el snapshot no se aplicó"));
        else requestAnimationFrame(tick);
      };
      tick();
    });
    return {
      waiting,
      elapsed: surface.serverTime() - started,
      committed: surface.api.getSceneElements().some((e) => e.id === "importante"),
    };
  });

  expect(result.waiting).toEqual({ committed: false, idle: false });
  expect(result.committed).toBe(true);
  expect(result.elapsed).toBeLessThan(1);
});

test("a cut freezes the board at once and an unfreeze lets it draw again", async ({ browser, request }) => {
  const page = await pairOpen(browser, request);

  const frozen = await page.evaluate(async () => {
    const surface = window.__tizzai!;
    const layer = document.querySelector<SVGSVGElement>('[data-testid="stroke-layer"]')!;
    const running = () => layer.getAnimations({ subtree: true }).filter((a) => a.playState === "running").length;
    surface.receive({
      type: "board-op",
      seq: 1,
      op: "add-shape",
      shape: { id: "corte", kind: "rectangle", label: "Corte", x: 120, y: 160 },
    });
    const started = performance.now();
    let before = 0;
    while (performance.now() - started < 2_000) {
      before = running();
      if (before > 0) break;
      await new Promise(requestAnimationFrame);
    }
    surface.receive({
      type: "cut",
      seq: 2,
      reason: "interruption",
      at: surface.serverTime(),
      freeze: { type: "board-op", seq: 2, op: "freeze", reason: "interruption" },
    });
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    const after = running();
    const deadline = performance.now() + 3_000;
    await new Promise<void>((resolve, reject) => {
      const tick = () => {
        if (surface.idle()) resolve();
        else if (performance.now() > deadline) reject(new Error("la pizarra no terminó"));
        else requestAnimationFrame(tick);
      };
      tick();
    });
    return {
      before,
      after,
      committed: surface.api.getSceneElements().some((e) => e.id === "corte"),
    };
  });

  expect(frozen.before).toBeGreaterThan(0);
  expect(frozen.after).toBe(0);
  expect(frozen.committed).toBe(true);
  await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "interruption");

  const thawed = await page.evaluate(async () => {
    const surface = window.__tizzai!;
    const layer = document.querySelector<SVGSVGElement>('[data-testid="stroke-layer"]')!;
    const running = () => layer.getAnimations({ subtree: true }).filter((a) => a.playState === "running").length;
    surface.receive({ type: "board-op", seq: 3, op: "unfreeze" });
    surface.receive({
      type: "board-op",
      seq: 4,
      op: "add-shape",
      shape: { id: "despues", kind: "rectangle", label: "Después", x: 420, y: 160 },
    });
    const started = performance.now();
    let sawDrawing = false;
    while (performance.now() - started < 1_000) {
      if (running() > 0) {
        sawDrawing = true;
        break;
      }
      await new Promise(requestAnimationFrame);
    }
    const deadline = performance.now() + 3_000;
    await new Promise<void>((resolve, reject) => {
      const tick = () => {
        if (surface.idle()) resolve();
        else if (performance.now() > deadline) reject(new Error("la pizarra no terminó"));
        else requestAnimationFrame(tick);
      };
      tick();
    });
    return {
      sawDrawing,
      committed: surface.api.getSceneElements().some((e) => e.id === "despues"),
    };
  });

  expect(thawed.sawDrawing).toBe(true);
  expect(thawed.committed).toBe(true);
  await expect(page.getByTestId("frozen")).toHaveAttribute("data-reason", "");
});

test("voice-lease drives the voice text and the pause button", async ({ browser, request }) => {
  const page = await pairOpen(browser, request);
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
  await expect(page.getByTestId("pause")).toHaveCount(0);
  const device = await page.evaluate(() => window.__tizzai!.device);

  await page.evaluate((holder) => {
    window.__tizzai!.receive({
      type: "voice-lease",
      lease: { holder, epoch: 1, state: "active" },
    });
  }, device);
  await expect(page.getByTestId("voice")).toHaveText("Tienes la voz");
  await expect(page.getByTestId("pause")).toHaveText("Pausa");

  await page.evaluate(() => {
    window.__tizzai!.receive({
      type: "voice-lease",
      lease: { holder: "dev_otro", epoch: 2, state: "active" },
    });
  });
  await expect(page.getByTestId("voice")).toHaveText("La voz está en otro dispositivo");
  await expect(page.getByTestId("pause")).toBeVisible();

  await page.evaluate(() => {
    window.__tizzai!.receive({
      type: "voice-lease",
      lease: { holder: null, epoch: 3, state: "idle" },
    });
  });
  await expect(page.getByTestId("voice")).toHaveText("Nadie tiene la voz");
  await expect(page.getByTestId("pause")).toHaveCount(0);
});

test("a live connection rejected for lack of a valid cookie returns to pairing", async ({
  browser,
  request,
}) => {
  const page = await pairOpen(browser, request);
  await page.context().clearCookies();
  await page.evaluate(() => window.__tizzai!.dropBoard(0));

  await expect(page.getByTestId("pairing")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("pair-error")).toBeVisible();
  await expect(page.getByTestId("board")).toHaveCount(0);
});
