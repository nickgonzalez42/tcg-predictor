import { z } from "zod";

// zod decides whether it may compile its validators by trying
// `new Function("")`. Under the site's Content-Security-Policy (2026-12-10,
// deploy/Caddyfile) the browser refuses that and logs a violation on every
// visit to the sign-in and register pages. jitless skips the attempt; two
// small forms do not need compiled validators.
z.config({ jitless: true });

export { z };
