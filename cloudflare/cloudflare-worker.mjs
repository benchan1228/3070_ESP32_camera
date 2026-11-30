// Paste this entire file into Cloudflare's Worker editor, then Deploy.
// Keep the dashboard and cloudflared running on AutoDL.
// Update SERVER after restarting a Quick Tunnel; the public Worker URL stays fixed.
const SERVER = "https://replace-with-your-tunnel.example";

export default {
  async fetch(request) {
    const publicURL = new URL(request.url);
    const target = new URL(SERVER);
    target.pathname = publicURL.pathname;
    target.search = publicURL.search;

    const origin = request.headers.get("Origin");
    const readOnly = ["GET", "HEAD", "OPTIONS"].includes(request.method);
    if (!readOnly && origin && origin !== publicURL.origin) {
      return new Response("Request origin rejected.", {
        status: 403, headers: { "Cache-Control": "no-store" }
      });
    }

    // Preserve JPEG/WAV bodies, authorization, cookies and CSRF headers.
    const outgoing = new Request(target.toString(),
      new Request(request, { redirect: "manual" }));
    outgoing.headers.set("Host", target.host);
    outgoing.headers.set("X-Forwarded-Proto", "https");
    outgoing.headers.set("X-Forwarded-Host", target.host);
    outgoing.headers.delete("Forwarded");

    // Translate only this dashboard's own Origin. Server CSRF checks stay on.
    if (origin === publicURL.origin) {
      outgoing.headers.set("Origin", target.origin);
    }

    try {
      const upstream = await fetch(outgoing, {
        cf: { cacheTtl: 0, cacheEverything: false }
      });
      if (upstream.status === 101) return upstream;
      const response = new Response(upstream.body, upstream);
      response.headers.set("Cache-Control", "no-store");

      // Keep internal redirects on the same public dashboard address.
      const location = response.headers.get("Location");
      if (location && upstream.status >= 300 && upstream.status < 400) {
        const destination = new URL(location, target);
        if (destination.origin === target.origin) {
          destination.protocol = publicURL.protocol;
          destination.host = publicURL.host;
          response.headers.set("Location", destination.toString());
        }
      }
      return response;
    } catch {
      return new Response(JSON.stringify({ detail: "Camera server unavailable. Try again shortly." }), {
        status: 502,
        headers: { "Content-Type": "application/json", "Cache-Control": "no-store" }
      });
    }
  }
};
