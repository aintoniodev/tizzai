// Seam 2, board sync: one session, two devices (a laptop and an iPad), one board.
// The session server runs a scripted fake tutor (tests/fake/session.yaml) and is
// reached the way a real device reaches it: board over WebSocket, voice over WebRTC.
import { type Browser, type BrowserContext, expect, type Page, test } from "@playwright/test";

const LAPTOP = { viewport: { width: 1440, height: 900 } };
const IPAD = { viewport: { width: 1180, height: 820 }, hasTouch: true, deviceScaleFactor: 2 };

type Mark = { id: string; type: string; x: number; y: number; width: number; height: number; label?: string };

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

/** The board as the learner sees it: every shape, where it is, and the label written on it. */
async function board(page: Page): Promise<Mark[]> {
  return page.evaluate(() => {
    const elements = window.__tizzai!.api.getSceneElements();
    const labels = new Map(
      elements
        .map((e) => e as typeof e & { containerId?: string | null; text?: string })
        .filter((e) => e.type === "text" && e.containerId)
        .map((e) => [e.containerId, e.text]),
    );
    return elements
      .filter((e) => e.type !== "text")
      .map((e) => ({ id: e.id, type: e.type, x: e.x, y: e.y, width: e.width, height: e.height, label: labels.get(e.id) }));
  });
}

test.afterEach(async () => {
  for (const context of contexts.splice(0)) await context.close();
});

const ids = async (page: Page) => (await board(page)).map((m) => m.id);

const micLive = (page: Page) => page.evaluate(() => window.__tizzai!.micLive());

test.beforeEach(async ({ request }) => {
  // A fresh session for each test: empty board, nobody has the voice.
  expect((await request.post("/api/test/reset")).ok()).toBe(true);
});

test("the same operation stream ends in the same board on a laptop and an iPad", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);

  await laptop.getByTestId("start").click();

  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["a", "b"]);
  await expect.poll(() => ids(laptop)).toEqual(["a", "b"]);
  expect(await board(ipad)).toEqual(await board(laptop));
  expect((await board(ipad)).map((m) => m.label)).toEqual(["A", "B"]);
});

test("a device that opens the board mid-session receives the board drawn so far", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  await laptop.getByTestId("start").click();
  await expect.poll(() => ids(laptop), { timeout: 10_000 }).toEqual(["a", "b"]);

  const ipad = await open(browser, IPAD);

  await expect.poll(() => ids(ipad)).toEqual(["a", "b"]);
  expect(await board(ipad)).toEqual(await board(laptop));
});

test("a device that drops and reconnects mid-session catches up on what it missed", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);
  await laptop.getByTestId("start").click();
  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["a"]);

  // The iPad loses the network for three seconds; the tutor draws B meanwhile.
  await ipad.evaluate(() => window.__tizzai!.dropBoard(3_000));
  await expect(ipad.getByTestId("board")).not.toHaveText("conectada");
  await expect.poll(() => ids(laptop)).toEqual(["a", "b"]);
  expect(await ids(ipad)).toEqual(["a"]);

  await expect(ipad.getByTestId("board")).toHaveText("conectada", { timeout: 10_000 });
  await expect.poll(() => ids(ipad)).toEqual(["a", "b"]);
  expect(await board(ipad)).toEqual(await board(laptop));
});

test("switching the voice device mid-session moves the microphone and the session goes on", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);
  await expect(ipad.getByTestId("voice")).toHaveText("Nadie tiene la voz");

  await laptop.getByTestId("start").click();
  await expect(laptop.getByTestId("voice")).toHaveText("Tienes la voz", { timeout: 10_000 });
  await expect(ipad.getByTestId("voice")).toHaveText("La voz está en otro dispositivo");
  await expect.poll(() => micLive(laptop)).toBe(true);
  expect(await micLive(ipad)).toBe(false);
  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["a", "b"]);

  await ipad.getByTestId("take-voice").click();

  await expect(ipad.getByTestId("voice")).toHaveText("Tienes la voz", { timeout: 10_000 });
  await expect(laptop.getByTestId("voice")).toHaveText("La voz está en otro dispositivo");
  await expect.poll(() => micLive(ipad)).toBe(true);
  await expect.poll(() => micLive(laptop)).toBe(false);
  // The tutor goes on from the iPad, on the same board.
  await expect.poll(() => ids(laptop), { timeout: 10_000 }).toEqual(["a", "b", "c"]);
  await expect.poll(() => ids(ipad)).toEqual(["a", "b", "c"]);
  expect(await board(ipad)).toEqual(await board(laptop));
});

test("choosing another lesson on a second device asks first, and once confirmed both boards switch", async ({
  browser,
}) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);
  await laptop.getByTestId("start").click();
  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["a", "b"]);
  const picker = ipad.getByRole("combobox", { name: "Lección" });
  await expect(picker).toHaveValue("tres-formas"); // every device shows the lesson being given

  await picker.selectOption("una-forma");
  await ipad.getByTestId("start").click();
  const ask = ipad.getByRole("dialog", { name: "¿Terminar la lección en curso?" });
  await expect(ask).toBeVisible();
  await ask.getByRole("button", { name: "Cancelar" }).click();

  // Cancel leaves everything as it was.
  await expect(ask).toBeHidden();
  await expect(picker).toHaveValue("tres-formas");
  await expect(laptop.getByTestId("voice")).toHaveText("Tienes la voz");
  expect(await micLive(laptop)).toBe(true);
  expect(await ids(laptop)).toEqual(["a", "b"]);
  expect(await ids(ipad)).toEqual(["a", "b"]);

  await picker.selectOption("una-forma");
  await ipad.getByTestId("start").click();
  await ask.getByRole("button", { name: "Terminar y empezar" }).click();

  // The old session ends on both devices; the new one starts with the iPad's voice.
  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["x"]);
  await expect.poll(() => ids(laptop)).toEqual(["x"]);
  await expect(ipad.getByTestId("voice")).toHaveText("Tienes la voz");
  await expect(laptop.getByTestId("voice")).toHaveText("La voz está en otro dispositivo");
  await expect.poll(() => micLive(laptop)).toBe(false);
  await expect(laptop.getByRole("combobox", { name: "Lección" })).toHaveValue("una-forma");
});

test("choosing the lesson being given joins it, with no question", async ({ browser }) => {
  const laptop = await open(browser, LAPTOP);
  const ipad = await open(browser, IPAD);
  await laptop.getByTestId("start").click();
  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["a", "b"]);
  await laptop.getByRole("button", { name: "Terminar", exact: true }).click();
  await expect(ipad.getByTestId("voice")).toHaveText("Nadie tiene la voz", { timeout: 10_000 });

  await ipad.getByTestId("start").click();

  await expect(ipad.getByTestId("voice")).toHaveText("Tienes la voz", { timeout: 10_000 });
  await expect(ipad.getByRole("dialog")).toHaveCount(0);
  // The same session goes on: the tutor's second reply, on the same board.
  await expect.poll(() => ids(ipad), { timeout: 10_000 }).toEqual(["a", "b", "c"]);
});
