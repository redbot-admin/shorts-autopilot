// Exercise web/functions/_middleware.js. Prints one JSON object. No network.
import { onRequest } from "../web/functions/_middleware.js";

const PASS = "secret";
const PEPPER = "pepper";
const FULL = { DASH_PASSWORD: PASS, DASH_SECRET: PEPPER };

async function call(url, { method = "GET", password = null, cookie = null, env = FULL } = {}) {
  const headers = {};
  let body;
  if (password !== null) {
    headers["content-type"] = "application/x-www-form-urlencoded";
    body = new URLSearchParams({ password }).toString();
  }
  if (cookie) headers.cookie = cookie;
  const req = new Request(url, { method, headers, body });
  let hits = 0;
  const res = await onRequest({
    request: req,
    env,
    next: async () => {
      hits += 1;
      return new Response("page", { status: 200 });
    },
  });
  const text = await res.text();
  return {
    status: res.status,
    location: res.headers.get("location"),
    cookie: res.headers.get("set-cookie"),
    hits,
    form: text.includes('type="password"'),
  };
}

function cookiePair(setCookie) {
  if (!setCookie) return null;
  const m = /sa_auth=([^;]*)/.exec(setCookie);
  return m ? `sa_auth=${m[1]}` : null;
}

const cases = [];

cases.push({ name: "no-secrets", ...(await call("https://dash.example/", { env: {} })) });
cases.push({ name: "secret-only", ...(await call("https://dash.example/", { env: { DASH_SECRET: PEPPER } })) });
cases.push({ name: "robots-without-cookie", ...(await call("https://dash.example/robots.txt")) });
cases.push({ name: "logged-out", ...(await call("https://dash.example/")) });

const bad = await call("https://dash.example/login", { method: "POST", password: "nope" });
cases.push({ name: "bad-password", ...bad });

const good = await call("https://dash.example/login", { method: "POST", password: PASS });
cases.push({ name: "good-password", ...good });
const session = cookiePair(good.cookie);

const authed = await call("https://dash.example/", { cookie: session });
cases.push({ name: "cookie-replay", ...authed });
const authed2 = await call("https://dash.example/channel", { cookie: session });
cases.push({ name: "cookie-replay-2", ...authed2 });

const tampered = session.replace(/.$/, session.endsWith("a") ? "b" : "a");
cases.push({ name: "tampered-cookie", ...(await call("https://dash.example/", { cookie: tampered })) });

const out = await call("https://dash.example/logout", { cookie: session });
cases.push({ name: "logout", ...out });
cases.push({ name: "after-logout", ...(await call("https://dash.example/", { cookie: cookiePair(out.cookie) })) });

const again = await call("https://dash.example/login", { method: "POST", password: PASS });
cases.push({ name: "login-again", ...again });

// Reachable cookie states × events, except the 900ms bad-password path (measured once above).
const events = ["good", "get", "logout", "tamper", "robots"];
const start = { kind: "none", cookie: null };
const seen = new Set(["none"]);
const queue = [start];
let edges = 0;
while (queue.length) {
  const s = queue.shift();
  for (const ev of events) {
    edges += 1;
    let next = s;
    if (ev === "good") {
      const r = await call("https://dash.example/login", { method: "POST", password: PASS });
      next = { kind: "valid", cookie: cookiePair(r.cookie) };
    } else if (ev === "get") {
      const r = await call("https://dash.example/", { cookie: s.cookie });
      if (s.kind === "valid" && r.hits !== 1) throw new Error("valid cookie did not open the page");
      if (s.kind !== "valid" && r.hits !== 0) throw new Error("invalid cookie opened the page");
    } else if (ev === "logout") {
      const r = await call("https://dash.example/logout", { cookie: s.cookie });
      next = { kind: "none", cookie: cookiePair(r.cookie) };
    } else if (ev === "tamper") {
      if (s.kind === "valid") next = { kind: "junk", cookie: tampered };
    } else if (ev === "robots") {
      const r = await call("https://dash.example/robots.txt", { cookie: s.cookie });
      if (r.hits !== 1) throw new Error("robots.txt did not bypass the gate");
    }
    if (!seen.has(next.kind)) {
      seen.add(next.kind);
      queue.push(next);
    }
  }
}

console.log(JSON.stringify({ cases, edges, states: seen.size }));
