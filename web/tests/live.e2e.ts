// A live end-to-end session in headless Chromium: real session server, real Gemini Live,
// a fake microphone. It spends free quota, so it is not part of `npm test`.
// Run it by hand: start the server (`uv run tizzai`), then `npx playwright test -c playwright.live.config.ts`.
import { expect, test } from "@playwright/test";

test("the tutor draws both shapes on the board over WebRTC", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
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
