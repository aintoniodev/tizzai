// The voice over a WebSocket (ADR-0007): where WebRTC's UDP cannot get through, the
// voice rides /api/voice on the board's own origin. The fake tutor (tests/fake/session.yaml)
// draws A, says "Esta es A." for two seconds, then draws B.
import { expect, type Page, test } from "@playwright/test";
import { closePaired, LAPTOP, pairOpen } from "./helpers";

test.afterEach(closePaired);

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
});

const ids = (page: Page) =>
  page.evaluate(() =>
    window.__tizzai!.api.getSceneElements()
      .filter((e) => e.type !== "text")
      .map((e) => e.id),
  );

const tutorAudio = (page: Page) => page.evaluate(() => window.__tizzai!.tutorAudio());
const voiceTransport = (page: Page) => page.evaluate(() => window.__tizzai!.voiceTransport());

test("with ?voice=ws the tutor's voice and drawing come over the WebSocket", async ({ browser, request }) => {
  const laptop = await pairOpen(browser, request, LAPTOP);
  const offers: string[] = [];
  laptop.on("request", (r) => {
    if (r.url().includes("/api/offer")) offers.push(r.url());
  });
  const sockets: string[] = [];
  laptop.on("websocket", (ws) => sockets.push(new URL(ws.url()).pathname));
  await laptop.goto("/?voice=ws");
  await expect(laptop.getByTestId("board")).toHaveText("conectada");

  await laptop.getByTestId("start").click();

  await expect.poll(() => ids(laptop), { timeout: 10_000 }).toEqual(["a", "b"]);
  await expect.poll(() => tutorAudio(laptop)).toBeGreaterThan(0);
  expect(await voiceTransport(laptop)).toBe("websocket");
  await expect(laptop.getByTestId("voice")).toHaveText("Tienes la voz");
  expect(sockets).toContain("/api/voice");
  expect(offers).toEqual([]);
  expect(await laptop.evaluate(() => window.__tizzai!.micLive())).toBe(true);
});

test("when WebRTC cannot connect the voice falls back to the WebSocket", async ({ browser, request }) => {
  const laptop = await pairOpen(browser, request, LAPTOP);
  // WebRTC's offer never gets through, as when only TCP reaches the server.
  await laptop.route("**/api/offer**", (route) => route.abort());
  await laptop.goto("/?voice=auto");
  await expect(laptop.getByTestId("board")).toHaveText("conectada");

  await laptop.getByTestId("start").click();

  await expect.poll(() => ids(laptop), { timeout: 15_000 }).toEqual(["a", "b"]);
  await expect.poll(() => tutorAudio(laptop)).toBeGreaterThan(0);
  expect(await voiceTransport(laptop)).toBe("websocket");
  await expect(laptop.getByTestId("voice")).toHaveText("Tienes la voz");
});

test("with ?voice=webrtc the voice stays on WebRTC", async ({ browser, request }) => {
  const laptop = await pairOpen(browser, request, LAPTOP);
  await laptop.goto("/?voice=webrtc");
  await expect(laptop.getByTestId("board")).toHaveText("conectada");

  await laptop.getByTestId("start").click();

  await expect.poll(() => ids(laptop), { timeout: 10_000 }).toEqual(["a", "b"]);
  expect(await voiceTransport(laptop)).toBe("webrtc");
});
