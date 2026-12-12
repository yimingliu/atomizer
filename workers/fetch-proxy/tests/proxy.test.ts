import { describe, expect, it, vi } from "vitest";

import { Gateway, type ImageCacheStub } from "../src/gateway";
import { ImageCache } from "../src/index";
import type { FetchFunction } from "../src/upstream";

const TOKEN = "test-token";
const PAGE_URL = "https://pages.test/files/?page=2";
const env: Env = {
  ALLOWED_HOSTS_JSON: JSON.stringify(["pages.test", "images.test"]),
  FETCH_TOKEN: TOKEN,
  MAX_BODY_BYTES: 33554432,
  UPSTREAM_TIMEOUT_MS: 12000,
};

function proxyRequest(source: string | null = PAGE_URL, headers: Record<string, string> = {}): Request {
  return new Request("https://proxy.test/fetch", {
    headers: {
      Authorization: `Bearer ${TOKEN}`,
      ...(source === null ? {} : { "X-Atomizer-Source-URL": source }),
      ...headers,
    },
  });
}

function cacheStub(response = new Response()) {
  return {
    fetch: vi.fn(async (_input: string, _init: RequestInit) => response),
    purge: vi.fn(async () => true),
  };
}

function handle(request: Request, requestEnv: Env, cache: ImageCacheStub, fetchUpstream: FetchFunction) {
  return new Gateway(requestEnv, cache, fetchUpstream).handle(request);
}

function handleRequest(request: Request, requestEnv: Env, fetchUpstream: FetchFunction) {
  return handle(request, requestEnv, cacheStub(), fetchUpstream);
}

function upstream(...responses: Response[]) {
  const queue = [...responses];
  return vi.fn(
    async (_input: string, _init: RequestInit) => queue.shift() ?? new Response("unexpected", { status: 500 }),
  );
}

function hang(_input: string, init: RequestInit): Promise<Response> {
  return new Promise((_resolve, reject) => {
    init.signal?.addEventListener("abort", () => reject(new Error("timed out")));
  });
}

function redirect(location: string): Response {
  return new Response(null, { status: 302, headers: { Location: location } });
}

async function expectRejection(response: Response, status: number, reason: string): Promise<void> {
  expect(response.status).toBe(status);
  expect(response.headers.get("X-Atomizer-Error")).toBe(reason);
  await response.body?.cancel();
}

describe("request checks", () => {
  it.each([
    ["wrong token", { Authorization: "Bearer wrong" }],
    ["empty token", { Authorization: "Bearer " }],
    ["other scheme", { Authorization: `Basic ${TOKEN}` }],
  ])("rejects %s without contacting the site", async (_name, headers) => {
    const fetchUpstream = upstream();
    await expectRejection(
      await handleRequest(proxyRequest(PAGE_URL, headers), env, fetchUpstream),
      401,
      "unauthorized",
    );
    expect(fetchUpstream).not.toHaveBeenCalled();
  });

  it("rejects every token when the secret is empty", async () => {
    const response = await handleRequest(proxyRequest(), { ...env, FETCH_TOKEN: "" }, upstream());
    await expectRejection(response, 401, "unauthorized");
  });

  it("serves only known routes and methods", async () => {
    const headers = { Authorization: `Bearer ${TOKEN}` };
    const other = new Request("https://proxy.test/other", { headers });
    const query = new Request("https://proxy.test/fetch?url=https://pages.test/", { headers });
    const post = new Request("https://proxy.test/fetch", { method: "POST", headers });
    await expectRejection(await handleRequest(other, env, upstream()), 404, "not_found");
    await expectRejection(await handleRequest(query, env, upstream()), 404, "not_found");
    await expectRejection(await handleRequest(post, env, upstream()), 405, "method_not_allowed");
  });

  it.each([
    null,
    "not a url",
    "http://pages.test/",
    "https://other.test/",
    "https://pages.test.other.test/",
    "https://xpages.test/",
    "https://sub.pages.test/",
    "https://pages.test./",
    "https://pages.test:8443/",
    "https://user@pages.test/",
    "https://:secret@pages.test/",
    "https://pages.test@other.test/",
  ])("rejects target %s", async (source) => {
    const fetchUpstream = upstream();
    await expectRejection(await handleRequest(proxyRequest(source), env, fetchUpstream), 403, "host_not_allowed");
    expect(fetchUpstream).not.toHaveBeenCalled();
  });

  it.each(["", "{}", "[]", "[1]"])("reports a malformed allowlist: %s", async (hosts) => {
    const response = await handleRequest(proxyRequest(), { ...env, ALLOWED_HOSTS_JSON: hosts }, upstream());
    await expectRejection(response, 500, "proxy_misconfigured");
  });
});

describe("upstream fetch", () => {
  it("matches allowlist entries regardless of case", async () => {
    const response = await handleRequest(
      proxyRequest(),
      { ...env, ALLOWED_HOSTS_JSON: '["Pages.Test"]' },
      upstream(new Response("ok")),
    );
    expect(response.status).toBe(200);
  });

  it("never lets fetch follow redirects by itself, which would skip the host check", async () => {
    const fetchUpstream = upstream(redirect("/moved"), new Response("ok"));
    await handleRequest(proxyRequest(), env, fetchUpstream);
    expect(fetchUpstream.mock.calls.map(([, init]) => init.redirect)).toEqual(["manual", "manual"]);
  });

  it("returns the body and content type, forwarding only Accept and User-Agent", async () => {
    const fetchUpstream = upstream(
      new Response("<html>", {
        headers: { "Content-Type": "text/html;charset=UTF-8", "Set-Cookie": "session=1" },
      }),
    );
    const request = proxyRequest(PAGE_URL, { Accept: "text/html", Cookie: "a=b", "User-Agent": "Reader/1.0" });
    const response = await handleRequest(request, env, fetchUpstream);

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html;charset=UTF-8");
    expect(response.headers.has("Set-Cookie")).toBe(false);
    expect(await response.text()).toBe("<html>");
    const [target, init] = fetchUpstream.mock.calls[0];
    expect(target).toBe(PAGE_URL);
    expect(Object.fromEntries(new Headers(init.headers))).toEqual({ accept: "text/html", "user-agent": "Reader/1.0" });
  });

  it("follows relative and cross-host redirects between allowed hosts", async () => {
    const fetchUpstream = upstream(redirect("/moved"), redirect("https://images.test/a.png"), new Response("png"));
    const response = await handleRequest(proxyRequest(), env, fetchUpstream);

    expect(await response.text()).toBe("png");
    expect(fetchUpstream.mock.calls.map(([target]) => target)).toEqual([
      PAGE_URL,
      "https://pages.test/moved",
      "https://images.test/a.png",
    ]);
  });

  it.each(["https://other.test/", "http://pages.test/", "//other.test/"])(
    "refuses a redirect to %s",
    async (location) => {
      const fetchUpstream = upstream(redirect(location));
      await expectRejection(await handleRequest(proxyRequest(), env, fetchUpstream), 403, "host_not_allowed");
      expect(fetchUpstream).toHaveBeenCalledTimes(1);
    },
  );

  it("stops after three redirects", async () => {
    const fetchUpstream = upstream(...Array.from({ length: 6 }, () => redirect("/loop")));
    await expectRejection(await handleRequest(proxyRequest(), env, fetchUpstream), 502, "upstream_http_error");
    expect(fetchUpstream).toHaveBeenCalledTimes(4);
  });

  it("reports a challenge", async () => {
    const challenge = new Response("challenge", { status: 403, headers: { "cf-mitigated": "challenge" } });
    await expectRejection(await handleRequest(proxyRequest(), env, upstream(challenge)), 502, "upstream_challenge");
  });

  it("reports the status of an upstream error", async () => {
    const response = await handleRequest(proxyRequest(), env, upstream(new Response("gone", { status: 404 })));
    expect(response.headers.get("X-Atomizer-Upstream-Status")).toBe("404");
    await expectRejection(response, 502, "upstream_http_error");
  });

  it.each([204, 206])("rejects an incomplete %i response", async (status) => {
    const partial = new Response(status === 204 ? null : "half", { status, headers: { "Content-Type": "image/png" } });
    await expectRejection(await handleRequest(proxyRequest(), env, upstream(partial)), 502, "upstream_http_error");
  });

  it("rejects a declared length over the cap", async () => {
    const large = new Response("12345", { headers: { "Content-Length": "5" } });
    const response = await handleRequest(proxyRequest(), { ...env, MAX_BODY_BYTES: 4 }, upstream(large));
    await expectRejection(response, 502, "upstream_too_large");
  });

  it("breaks the stream when an undeclared body passes the cap", async () => {
    const small = { ...env, MAX_BODY_BYTES: 4 };
    const exact = await handleRequest(proxyRequest(), small, upstream(new Response("1234")));
    expect(await exact.text()).toBe("1234");
    const over = await handleRequest(proxyRequest(), small, upstream(new Response("12345")));
    await expect(over.text()).rejects.toThrow("exceeded 4 bytes");
  });

  it("gives up when the site does not answer in time", async () => {
    const response = await handleRequest(proxyRequest(), { ...env, UPSTREAM_TIMEOUT_MS: 20 }, hang);
    await expectRejection(response, 502, "upstream_unreachable");
  });
});

describe("image cache", () => {
  const IMAGE_URL = "https://images.test/a.png?v=1&w=2";
  const auth = { Authorization: `Bearer ${TOKEN}` };

  function imageRequest(source: string, headers: Record<string, string> = {}): Request {
    return new Request("https://proxy.test/image", {
      headers: { ...auth, "X-Atomizer-Source-URL": source, ...headers },
    });
  }

  it("keys the cache on the image URL and never passes the token", async () => {
    const cache = cacheStub(
      new Response("png", { headers: { "Cf-Cache-Status": "HIT", "Content-Type": "image/png" } }),
    );
    const response = await handle(imageRequest(IMAGE_URL, { "User-Agent": "Reader/1.0" }), env, cache, upstream());

    expect(await response.text()).toBe("png");
    expect(response.headers.get("X-Atomizer-Cache")).toBe("HIT");
    const [key, init] = cache.fetch.mock.calls[0];
    expect(new URL(key).searchParams.get("url")).toBe(IMAGE_URL);
    expect([...new Headers(init.headers).keys()]).toEqual(["user-agent"]);
  });

  it("checks the token and the host before the cache", async () => {
    const cache = cacheStub();
    const badToken = imageRequest(IMAGE_URL, { Authorization: "Bearer wrong" });
    await expectRejection(await handle(badToken, env, cache, upstream()), 401, "unauthorized");
    await expectRejection(
      await handle(imageRequest("https://other.test/a.png"), env, cache, upstream()),
      403,
      "host_not_allowed",
    );
    expect(cache.fetch).not.toHaveBeenCalled();
  });

  it("does not use the cache for pages", async () => {
    const cache = cacheStub();
    const response = await handle(
      proxyRequest(),
      env,
      cache,
      upstream(new Response("<html>", { headers: { "Content-Type": "text/html" } })),
    );
    expect(await response.text()).toBe("<html>");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(cache.fetch).not.toHaveBeenCalled();
  });

  const miss = (response: Response, source = IMAGE_URL) =>
    ImageCache.handleMiss(
      new Request(`https://image-cache/?url=${encodeURIComponent(source)}`),
      env,
      upstream(response),
    );

  it("marks only successful images as cacheable", async () => {
    const image = await miss(new Response("png", { headers: { "Content-Type": "image/png" } }));
    expect(image.headers.get("Cache-Control")).toBe("public, max-age=2592000");
    expect(await image.text()).toBe("png");

    const uncacheable = [
      new Response("<html>", { headers: { "Content-Type": "text/html" } }),
      new Response("png", { status: 404, headers: { "Content-Type": "image/png" } }),
      new Response("challenge", { status: 403, headers: { "cf-mitigated": "challenge" } }),
    ];
    for (const response of uncacheable) {
      const result = await miss(response);
      expect(result.headers.get("Cache-Control")).toBe("no-store");
      await result.body?.cancel();
    }
  });

  it("purges only for an authenticated POST", async () => {
    const cache = cacheStub();
    const purge = (method: string, headers: Record<string, string>) =>
      handle(new Request("https://proxy.test/purge", { method, headers }), env, cache, upstream());

    await expectRejection(await purge("POST", {}), 401, "unauthorized");
    await expectRejection(await purge("GET", auth), 405, "method_not_allowed");
    expect(cache.purge).not.toHaveBeenCalled();

    expect(await (await purge("POST", auth)).json()).toEqual({ purged: true });
    cache.purge.mockResolvedValueOnce(false);
    await expectRejection(await purge("POST", auth), 502, "purge_failed");
  });
});
