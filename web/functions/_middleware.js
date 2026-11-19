// Password gate for the dashboard (Cloudflare Pages Functions). The password never lives in this repo:
// set two secrets on your Pages project once (docs/SETUP.md, dashboard step):
//   npx wrangler pages secret put DASH_PASSWORD --project-name <your-project>
//   npx wrangler pages secret put DASH_SECRET   --project-name <your-project>   (any long random string)
// After a correct password the browser keeps a signed cookie for 90 days.
const COOKIE = "sa_auth";
const enc = new TextEncoder();

async function hmac(secret, msg) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(msg));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const SEC = {
  "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://i.ytimg.com; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'",
  "x-content-type-options": "nosniff", "x-frame-options": "DENY", "referrer-policy": "same-origin",
};

function page(bad) {
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>Shorts Dashboard</title>
<style>:root{color-scheme:light dark;--bg:#f6f6f4;--ink:#1c1c1e;--ink2:#55555a;--line:#d8d8d4;--field:#fff;--accent:#2f6fdf}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--ink:#ececee;--ink2:#b4b4ba;--line:#33333a;--field:#1c1c1f;--accent:#6b9cf0}}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
form{width:min(92vw,340px)}h1{font-weight:650;font-size:1.8rem;letter-spacing:-.02em;margin:0 0 1.2rem}
input{width:100%;box-sizing:border-box;font:inherit;font-size:16px;padding:.8rem .9rem;border-radius:10px;border:1px solid var(--line);background:var(--field);color:inherit}
button{margin-top:.8rem;width:100%;font:inherit;font-weight:600;padding:.8rem;border:0;border-radius:10px;background:var(--accent);color:#fff;cursor:pointer}
p{color:var(--ink2);font-size:.9rem;margin:.7rem 0 0}</style></head><body>
<form method="post" action="/login"><h1>Shorts Dashboard</h1>
<input type="password" name="password" autocomplete="current-password" placeholder="Password" required autofocus aria-label="Password">
<button type="submit">Open</button>${bad ? "<p>That password didn't match.</p>" : ""}</form></body></html>`;
  return new Response(html, { status: bad ? 401 : 200, headers: { "content-type": "text/html; charset=utf-8",
    "x-robots-tag": "noindex, nofollow", "cache-control": "no-store", ...SEC } });
}

export async function onRequest({ request, env, next }) {
  const url = new URL(request.url);
  if (url.pathname === "/robots.txt") return next();
  if (!env.DASH_PASSWORD || !env.DASH_SECRET) return new Response("Not set up: add the DASH_PASSWORD and DASH_SECRET secrets", { status: 503 });
  const token = await hmac(env.DASH_SECRET, "v1:" + env.DASH_PASSWORD);

  if (url.pathname === "/login" && request.method === "POST") {
    const form = await request.formData();
    const given = await hmac(env.DASH_SECRET, "cmp:" + String(form.get("password") || ""));
    const want = await hmac(env.DASH_SECRET, "cmp:" + env.DASH_PASSWORD);
    if (given === want) {
      return new Response(null, { status: 303, headers: { location: "/",
        "set-cookie": `${COOKIE}=${token}; Path=/; Max-Age=7776000; HttpOnly; Secure; SameSite=Lax` } });
    }
    await new Promise((r) => setTimeout(r, 900));
    return page(true);
  }
  if (url.pathname === "/logout") {
    return new Response(null, { status: 303, headers: { location: "/",
      "set-cookie": `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax` } });
  }
  const m = (request.headers.get("cookie") || "").match(new RegExp(`(?:^|;\\s*)${COOKIE}=([a-f0-9]{64})`));
  if (!m || m[1] !== token) return page(false);
  const res = await next();
  const out = new Response(res.body, res);
  out.headers.set("x-robots-tag", "noindex, nofollow");
  out.headers.set("cache-control", "private, no-store");
  for (const [k, v] of Object.entries(SEC)) out.headers.set(k, v);
  return out;
}
