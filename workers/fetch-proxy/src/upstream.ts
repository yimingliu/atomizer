import { ProxyError } from "./errors";

const FORWARDED_REQUEST_HEADERS = ["Accept", "User-Agent"] as const;
const REDIRECT_STATUSES: ReadonlySet<number> = new Set([301, 302, 303, 307, 308]);
const MAX_REDIRECTS = 3;
const IMAGE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60;

export type FetchFunction = (input: string, init: RequestInit) => Promise<Response>;

/** Fetches from the allowed sites, and from nowhere else. */
export class Upstream {
  private readonly allowedHosts: ReadonlySet<string>;

  constructor(
    private readonly env: Env,
    private readonly fetchFunction: FetchFunction = (input, init) => fetch(input, init),
  ) {
    this.allowedHosts = Upstream.parseAllowedHosts(env.ALLOWED_HOSTS_JSON);
  }

  static forwardedHeaders(request: Request): Headers {
    const headers = new Headers();
    for (const name of FORWARDED_REQUEST_HEADERS) {
      const value = request.headers.get(name);
      if (value) {
        headers.set(name, value);
      }
    }
    return headers;
  }

  /** Parses a URL, throwing host_not_allowed unless it is plain HTTPS on an allowed host. */
  resolve(source: string | null, base?: URL): URL {
    const target = URL.parse(source ?? "", base?.href);
    // URL drops an explicit :443, so any remaining port is a non-default one.
    const allowed =
      target?.protocol === "https:" &&
      target.port === "" &&
      target.username === "" &&
      target.password === "" &&
      this.allowedHosts.has(target.hostname);
    if (!target || !allowed) {
      throw new ProxyError(403, "host_not_allowed");
    }
    return target;
  }

  async fetch(source: string | null, headers: Headers): Promise<Response> {
    // One signal for every hop and the body, so the timeout bounds the whole fetch.
    const signal = AbortSignal.timeout(this.env.UPSTREAM_TIMEOUT_MS);
    let target = this.resolve(source);
    for (let redirects = 0; ; redirects += 1) {
      const response = await this.request(target, headers, signal);
      const location = response.headers.get("Location");
      if (!REDIRECT_STATUSES.has(response.status) || !location || redirects === MAX_REDIRECTS) {
        return this.deliver(response, target);
      }
      await response.body?.cancel();
      target = this.resolve(location, target);
    }
  }

  private async request(target: URL, headers: Headers, signal: AbortSignal): Promise<Response> {
    try {
      return await this.fetchFunction(target.href, { headers, redirect: "manual", signal });
    } catch (error) {
      console.error(JSON.stringify({ event: "fetch_failed", host: target.hostname, error: String(error) }));
      throw new ProxyError(502, "upstream_unreachable");
    }
  }

  private async deliver(response: Response, target: URL): Promise<Response> {
    const reason = this.rejectionReason(response);
    if (reason) {
      console.warn(
        JSON.stringify({ event: "fetch_rejected", reason, host: target.hostname, upstreamStatus: response.status }),
      );
      await response.body?.cancel();
      throw new ProxyError(502, reason, response.status);
    }

    const contentType = response.headers.get("Content-Type");
    const isImage = /^image\//i.test(contentType ?? "");
    const headers = new Headers({
      "Cache-Control": isImage ? `public, max-age=${IMAGE_MAX_AGE_SECONDS}` : "no-store",
      "X-Content-Type-Options": "nosniff",
    });
    if (contentType) {
      headers.set("Content-Type", contentType);
    }
    return new Response(response.body?.pipeThrough(this.sizeLimit(target)) ?? null, { headers });
  }

  private rejectionReason(response: Response): string | null {
    if (response.headers.get("cf-mitigated") === "challenge") {
      return "upstream_challenge";
    }
    // A 206 or an empty 204 would otherwise be passed on as a complete 200.
    if (response.status !== 200) {
      return "upstream_http_error";
    }
    if (Number(response.headers.get("Content-Length")) > this.env.MAX_BODY_BYTES) {
      return "upstream_too_large";
    }
    return null;
  }

  private sizeLimit(target: URL): TransformStream<Uint8Array, Uint8Array> {
    const maxBytes = this.env.MAX_BODY_BYTES;
    let receivedBytes = 0;
    return new TransformStream({
      transform(chunk, controller) {
        receivedBytes += chunk.byteLength;
        if (receivedBytes <= maxBytes) {
          controller.enqueue(chunk);
          return;
        }
        // The 200 status is already sent, so the only way to signal failure is to break the stream.
        console.warn(JSON.stringify({ event: "fetch_aborted", reason: "upstream_too_large", host: target.hostname }));
        controller.error(new RangeError(`Upstream body exceeded ${maxBytes} bytes`));
      },
    });
  }

  private static parseAllowedHosts(encoded: string): ReadonlySet<string> {
    try {
      const parsed: unknown = JSON.parse(encoded);
      if (
        !Array.isArray(parsed) ||
        parsed.length === 0 ||
        !parsed.every((host): host is string => typeof host === "string" && host !== "")
      ) {
        throw new TypeError("ALLOWED_HOSTS_JSON must be a non-empty JSON array of hostnames");
      }
      return new Set(parsed.map((host) => host.toLowerCase()));
    } catch (error) {
      console.error(JSON.stringify({ event: "misconfigured", error: String(error) }));
      throw new ProxyError(500, "proxy_misconfigured");
    }
  }
}
