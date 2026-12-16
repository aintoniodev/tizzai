// Pairing helpers for the board tests: each browser context gets its own device
// key and one-time pairing token, the way a real device joins a session.
import {
  expect,
  type APIRequestContext,
  type Browser,
  type BrowserContext,
  type BrowserContextOptions,
  type Page,
} from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

export const LAPTOP = { viewport: { width: 1440, height: 900 } };
export const IPAD = { viewport: { width: 1180, height: 820 }, hasTouch: true, deviceScaleFactor: 2 };

const contexts: BrowserContext[] = [];

export interface PairOpenOptions extends BrowserContextOptions {
  /** Runs on the new page before it opens `/?pair=...` (for route stubs). */
  beforeOpen?: (page: Page) => Promise<void> | void;
  /** Capabilities requested for this device (default: all four). */
  capabilities?: string[];
}

/** Creates a fresh browser context tracked for cleanup. */
export async function openContext(browser: Browser, options: BrowserContextOptions = {}): Promise<BrowserContext> {
  const context = await browser.newContext({
    ...LAPTOP,
    permissions: ["microphone"],
    ...options,
  });
  contexts.push(context);
  return context;
}

/** Closes every context opened by `openContext` / `pairOpen`. */
export async function closePaired(): Promise<void> {
  for (const context of contexts.splice(0)) {
    await context.close().catch(() => undefined);
  }
}

/** Asks the server for a fresh one-time pairing token (open pairing, or owner token when set). */
export async function pairToken(request: APIRequestContext, capabilities?: string[]): Promise<string> {
  const owner = process.env.TIZZAI_OWNER_TOKEN;
  const response = await request.post("/api/pair/code", {
    data: capabilities ? { capabilities } : {},
    headers: owner ? { "X-Tizzai-Owner": owner } : undefined,
  });
  expect(response.ok(), `POST /api/pair/code answered ${response.status()}`).toBe(true);
  const body = (await response.json()) as { token?: unknown };
  if (typeof body.token !== "string") throw new Error("POST /api/pair/code returned no token");
  return body.token;
}

/**
 * Opens a paired device page: a fresh context, a fresh one-time pairing token,
 * and `/?pair=<token>` until the live link is attached to the board.
 */
export async function pairOpen(
  browser: Browser,
  request: APIRequestContext,
  options: PairOpenOptions = {},
): Promise<Page> {
  const { beforeOpen, capabilities, ...contextOptions } = options;
  const context = await openContext(browser, contextOptions);
  const page = await context.newPage();
  if (beforeOpen) await beforeOpen(page);
  const token = await pairToken(request, capabilities);
  await page.goto(`/?pair=${encodeURIComponent(token)}`);
  await expect(page.getByTestId("board")).toHaveText("conectada");
  await expect(page.getByTestId("voice")).not.toHaveText("");
  return page;
}
