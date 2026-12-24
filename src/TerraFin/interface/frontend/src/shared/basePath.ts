// The server can run under a prefix (TERRAFIN_BASE_PATH). This script's own URL shows which.
const BASE_PATH = /^(.*)\/static\/js\//.exec(new URL(import.meta.url).pathname)?.[1] ?? '';

/** Turns an app path such as `/stock/AAPL` into the URL to request or link to. */
export const withBase = (path: string): string => `${BASE_PATH}${path}`;

/** The current page's path without the prefix. */
export const appPath = (): string => window.location.pathname.slice(BASE_PATH.length);
