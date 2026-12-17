// Optional: a stable public address for Telegram that forwards to your ngrok tunnel.
// Deploy with `wrangler deploy` after setting NGROK_URL as a Worker variable.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/healthz") {
      try { const r = await fetch(env.NGROK_URL + "/healthz", { headers: { "ngrok-skip-browser-warning": "1" } }); return new Response(r.ok ? "ok" : "down", { status: r.ok ? 200 : 502 }); }
      catch { return new Response("down", { status: 502 }); }
    }
    const target = env.NGROK_URL + url.pathname + url.search;
    return fetch(target, { method: request.method, headers: request.headers, body: request.body, redirect: "manual" });
  },
};
