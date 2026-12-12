const FETCH_PATH = "/fetch";
const IMAGE_PATH = "/image";
const PURGE_PATH = "/purge";
const SOURCE_URL_HEADER = "X-Atomizer-Source-URL";
const ERROR_HEADER = "X-Atomizer-Error";
const UPSTREAM_STATUS_HEADER = "X-Atomizer-Upstream-Status";
const CACHE_STATUS_HEADER = "X-Atomizer-Cache";
const FORWARDED_REQUEST_HEADERS = ["Accept", "User-Agent"] as const;
const REDIRECT_STATUSES: ReadonlySet<number> = new Set([301, 302, 303, 307, 308]);
const MAX_REDIRECTS = 3;
const IMAGE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60;

type UpstreamFetch = (input: string, init: RequestInit) => Promise<Response>;

/** The cached entrypoint: fetch() is answered from the cache when possible, purge() empties it. */
export interface ImageCacheStub {
  fetch(input: string, init: RequestInit): Promise<Response>;
  purge(): Promise<boolean>;
}

interface AllowedTarget {
  target: URL;
  allowedHosts: ReadonlySet<string>;
}

function errorResponse(status: number, reason: string, upstreamStatus?: number): Response {
  const headers = new Headers({
    "Cache-Control": "no-store",
    [ERROR_HEADER]: reason,
  });
  if (upstreamStatus !== undefined) {
    headers.set(UPSTREAM_STATUS_HEADER, String(upstreamStatus));
  }
  return Response.json({ error: reason }, { status, headers });
}

async function hasValidToken(request: Request, expectedToken: string): Promise<boolean> {
  const authorization = request.headers.get("Authorization") ?? "";
  const presentedToken = authorization.startsWith("Bearer ") ? authorization.slice("Bearer ".length) : "";
  if (!presentedToken || !expectedToken) {
    return false;
  }
  // timingSafeEqual needs equal lengths; hashing provides that without revealing the token's length.
  const encoder = new TextEncoder();
  const [presentedHash, expectedHash] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(presentedToken)),
    crypto.subtle.digest("SHA-256", encoder.encode(expectedToken)),
  ]);
  return crypto.subtle.timingSafeEqual(presentedHash, expectedHash);
}

function parseAllowedHosts(encoded: string): ReadonlySet<string> {
  const parsed: unknown = JSON.parse(encoded);
  if (
    !Array.isArray(parsed)
    || parsed.length === 0
    || !parsed.every((host): host is string => typeof host === "string" && host !== "")
  ) {
    throw new TypeError("ALLOWED_HOSTS_JSON must be a non-empty JSON array of hostnames");
  }
  return new Set(parsed.map((host) => host.toLowerCase()));
}

function allowedTarget(value: string, allowedHosts: ReadonlySet<string>, base?: URL): URL | null {
  let target: URL;
  try {
    target = new URL(value, base);
  } catch {
    return null;
  }
  // URL drops an explicit :443, so any remaining port is a non-default one.
  const allowed = target.protocol === "https:"
    && target.port === ""
    && target.username === ""
    && target.password === ""
    && allowedHosts.has(target.hostname);
  return allowed ? target : null;
}

function forwardedHeaders(request: Request): Headers {
  const headers = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) {
      headers.set(name, value);
    }
  }
  return headers;
}

function limitBody(body: ReadableStream<Uint8Array> | null, maxBytes: number, host: string): ReadableStream<Uint8Array> | null {
  let receivedBytes = 0;
  return body?.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
    transform(chunk, controller) {
      receivedBytes += chunk.byteLength;
      if (receivedBytes > maxBytes) {
        // The 200 status is already sent, so the only way to signal failure is to break the stream.
        console.warn(JSON.stringify({ event: "fetch_aborted", reason: "upstream_too_large", host }));
        controller.error(new RangeError(`Upstream body exceeded ${maxBytes} bytes`));
        return;
      }
      controller.enqueue(chunk);
    },
  })) ?? null;
}

async function rejectUpstream(upstream: Response, host: string, reason: string, status = 502): Promise<Response> {
  console.warn(JSON.stringify({ event: "fetch_rejected", reason, host, upstreamStatus: upstream.status }));
  await upstream.body?.cancel();
  return errorResponse(status, reason, upstream.status);
}

function checkTarget(source: string | null, env: Env): AllowedTarget | Response {
  let allowedHosts: ReadonlySet<string>;
  try {
    allowedHosts = parseAllowedHosts(env.ALLOWED_HOSTS_JSON);
  } catch (error) {
    console.error(JSON.stringify({ event: "misconfigured", error: String(error) }));
    return errorResponse(500, "proxy_misconfigured");
  }
  const target = allowedTarget(source ?? "", allowedHosts);
  return target ? { target, allowedHosts } : errorResponse(403, "host_not_allowed");
}

async function fetchTarget(
  { target, allowedHosts }: AllowedTarget,
  headers: Headers,
  env: Env,
  fetchUpstream: UpstreamFetch,
): Promise<Response> {
  // One signal for every hop and the body, so the timeout bounds the whole fetch.
  const signal = AbortSignal.timeout(env.UPSTREAM_TIMEOUT_MS);

  for (let redirects = 0; ; redirects += 1) {
    const host = target.hostname;
    let upstream: Response;
    try {
      upstream = await fetchUpstream(target.href, { headers, redirect: "manual", signal });
    } catch (error) {
      console.error(JSON.stringify({ event: "fetch_failed", host, error: String(error) }));
      return errorResponse(502, "upstream_unreachable");
    }

    if (upstream.headers.get("cf-mitigated") === "challenge") {
      return rejectUpstream(upstream, host, "upstream_challenge");
    }

    const location = upstream.headers.get("Location");
    if (REDIRECT_STATUSES.has(upstream.status) && location && redirects < MAX_REDIRECTS) {
      const next = allowedTarget(location, allowedHosts, target);
      if (!next) {
        return rejectUpstream(upstream, host, "host_not_allowed", 403);
      }
      await upstream.body?.cancel();
      target = next;
      continue;
    }

    if (!upstream.ok) {
      return rejectUpstream(upstream, host, "upstream_http_error");
    }
    if (Number(upstream.headers.get("Content-Length")) > env.MAX_BODY_BYTES) {
      return rejectUpstream(upstream, host, "upstream_too_large");
    }

    const contentType = upstream.headers.get("Content-Type");
    const isImage = upstream.status === 200 && /^image\//i.test(contentType ?? "");
    const responseHeaders = new Headers({
      "Cache-Control": isImage ? `public, max-age=${IMAGE_MAX_AGE_SECONDS}` : "no-store",
      "X-Content-Type-Options": "nosniff",
    });
    if (contentType) {
      responseHeaders.set("Content-Type", contentType);
    }
    return new Response(limitBody(upstream.body, env.MAX_BODY_BYTES, host), { headers: responseHeaders });
  }
}

/** Handles a cache miss in the ImageCache entrypoint. */
export async function handleImageMiss(
  request: Request,
  env: Env,
  fetchUpstream: UpstreamFetch = (input, init) => fetch(input, init),
): Promise<Response> {
  const checked = checkTarget(new URL(request.url).searchParams.get("url"), env);
  return checked instanceof Response ? checked : fetchTarget(checked, forwardedHeaders(request), env, fetchUpstream);
}

async function fetchCachedImage(target: URL, headers: Headers, imageCache: ImageCacheStub): Promise<Response> {
  // Cache keys cover the path and query but no headers, so the target has to be in the query.
  const cached = await imageCache.fetch(`https://image-cache/?url=${encodeURIComponent(target.href)}`, { headers });
  const response = new Response(cached.body, cached);
  response.headers.set(CACHE_STATUS_HEADER, cached.headers.get("Cf-Cache-Status") ?? "NONE");
  return response;
}

async function purgeImages(imageCache: ImageCacheStub): Promise<Response> {
  const purged = await imageCache.purge();
  console.log(JSON.stringify({ event: "cache_purge", purged }));
  return purged ? Response.json({ purged }) : errorResponse(502, "purge_failed");
}

export async function handleRequest(
  request: Request,
  env: Env,
  imageCache: ImageCacheStub,
  fetchUpstream: UpstreamFetch = (input, init) => fetch(input, init),
): Promise<Response> {
  const { pathname, search } = new URL(request.url);
  if (![FETCH_PATH, IMAGE_PATH, PURGE_PATH].includes(pathname) || search) {
    return errorResponse(404, "not_found");
  }
  if (request.method !== (pathname === PURGE_PATH ? "POST" : "GET")) {
    return errorResponse(405, "method_not_allowed");
  }
  if (!(await hasValidToken(request, env.FETCH_TOKEN))) {
    return errorResponse(401, "unauthorized");
  }
  if (pathname === PURGE_PATH) {
    return purgeImages(imageCache);
  }

  const checked = checkTarget(request.headers.get(SOURCE_URL_HEADER), env);
  if (checked instanceof Response) {
    return checked;
  }
  const headers = forwardedHeaders(request);
  return pathname === IMAGE_PATH
    ? fetchCachedImage(checked.target, headers, imageCache)
    : fetchTarget(checked, headers, env, fetchUpstream);
}
