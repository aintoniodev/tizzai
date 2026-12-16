// A live end-to-end session in headless Chromium: real session server, real Gemini Live,
// a fake microphone. It spends free quota, so it is not part of `npm test`.
// Run it by hand: start the server (`uv run tizzai`), set TIZZAI_OWNER_TOKEN to the
// owner token in <state dir>/owner_token (or run a server with open pairing), then
// `npx playwright test -c playwright.live.config.ts`.
import { expect, test } from "@playwright/test";
import { closePaired, pairOpen } from "./helpers";

test.afterEach(closePaired);

test("the tutor draws both shapes on the board over WebRTC", async ({ browser, request }) => {
  test.setTimeout(90_000);
  const page = await pairOpen(browser, request);
  await page.getByTestId("start").click();
  await expect
    .poll(
      () =>
        page.evaluate(() =>
          window.__tizzai!.api
            .getSceneElements()
            .filter((e: any) => e.type !== "text")
            .map((e: any) => e.id)
            .sort(),
        ),
      { timeout: 60_000 },
    )
    .toEqual(["juez", "respuesta"]);
  await page.waitForTimeout(8_000); // let the tutor finish speaking
  await page.screenshot({ path: "test-results/live.png" });
});
