import { WorkerEntrypoint } from "cloudflare:workers";

import { ProxyError } from "./errors";
import { Gateway } from "./gateway";
import { Upstream, type FetchFunction } from "./upstream";

/** Cached by Cloudflare: fetch() runs only on a miss. Reachable only from the default entrypoint. */
export class ImageCache extends WorkerEntrypoint<Env> {
  fetch(request: Request): Promise<Response> {
    return ImageCache.handleMiss(request, this.env);
  }

  static handleMiss(request: Request, env: Env, fetchFunction?: FetchFunction): Promise<Response> {
    const source = new URL(request.url).searchParams.get("url");
    return ProxyError.capture(async () =>
      new Upstream(env, fetchFunction).fetch(source, Upstream.forwardedHeaders(request)),
    );
  }

  // A purge covers only the entrypoint that calls it, so it has to run here.
  async purge(): Promise<boolean> {
    const result = await this.ctx.cache?.purge({ purgeEverything: true });
    return result?.success ?? false;
  }
}

export default {
  fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    return new Gateway(env, ctx.exports.ImageCache).handle(request);
  },
} satisfies ExportedHandler<Env>;
