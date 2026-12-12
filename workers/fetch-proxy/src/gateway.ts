import { ProxyError } from "./errors";
import { Upstream, type FetchFunction } from "./upstream";

const SOURCE_URL_HEADER = "X-Atomizer-Source-URL";
const CACHE_STATUS_HEADER = "X-Atomizer-Cache";

/** The cached entrypoint: fetch() is answered from the cache when possible, purge() empties it. */
export interface ImageCacheStub {
  fetch(input: string, init: RequestInit): Promise<Response>;
  purge(): Promise<boolean>;
}

interface Route {
  method: string;
  handle(request: Request): Promise<Response>;
}

/** The public side of the Worker: checks the route, the token and the target, in that order. */
export class Gateway {
  private readonly routes: ReadonlyMap<string, Route> = new Map<string, Route>([
    ["/fetch", { method: "GET", handle: (request) => this.fetchPage(request) }],
    ["/image", { method: "GET", handle: (request) => this.fetchImage(request) }],
    ["/purge", { method: "POST", handle: () => this.purgeImages() }],
  ]);

  constructor(
    private readonly env: Env,
    private readonly imageCache: ImageCacheStub,
    private readonly fetchFunction?: FetchFunction,
  ) {}

  handle(request: Request): Promise<Response> {
    return ProxyError.capture(async () => {
      const { pathname, search } = new URL(request.url);
      const route = this.routes.get(pathname);
      if (!route || search) {
        throw new ProxyError(404, "not_found");
      }
      if (request.method !== route.method) {
        throw new ProxyError(405, "method_not_allowed");
      }
      if (!(await this.hasValidToken(request))) {
        throw new ProxyError(401, "unauthorized");
      }
      return route.handle(request);
    });
  }

  private fetchPage(request: Request): Promise<Response> {
    const upstream = new Upstream(this.env, this.fetchFunction);
    return upstream.fetch(request.headers.get(SOURCE_URL_HEADER), Upstream.forwardedHeaders(request));
  }

  private async fetchImage(request: Request): Promise<Response> {
    const target = new Upstream(this.env).resolve(request.headers.get(SOURCE_URL_HEADER));
    // Cache keys cover the path and query but no headers, so the target has to be in the query.
    const key = `https://image-cache/?url=${encodeURIComponent(target.href)}`;
    const cached = await this.imageCache.fetch(key, { headers: Upstream.forwardedHeaders(request) });
    const response = new Response(cached.body, cached);
    response.headers.set(CACHE_STATUS_HEADER, cached.headers.get("Cf-Cache-Status") ?? "NONE");
    return response;
  }

  private async purgeImages(): Promise<Response> {
    const purged = await this.imageCache.purge();
    console.log(JSON.stringify({ event: "cache_purge", purged }));
    if (!purged) {
      throw new ProxyError(502, "purge_failed");
    }
    return Response.json({ purged });
  }

  private async hasValidToken(request: Request): Promise<boolean> {
    const authorization = request.headers.get("Authorization") ?? "";
    const presentedToken = authorization.startsWith("Bearer ") ? authorization.slice("Bearer ".length) : "";
    if (!presentedToken) {
      return false;
    }
    // timingSafeEqual needs equal lengths; hashing provides that without revealing the token's length.
    const encoder = new TextEncoder();
    const [presentedHash, expectedHash] = await Promise.all([
      crypto.subtle.digest("SHA-256", encoder.encode(presentedToken)),
      crypto.subtle.digest("SHA-256", encoder.encode(this.env.FETCH_TOKEN)),
    ]);
    return crypto.subtle.timingSafeEqual(presentedHash, expectedHash);
  }
}
