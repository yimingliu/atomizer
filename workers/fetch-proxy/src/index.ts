import { WorkerEntrypoint } from "cloudflare:workers";

import { handleImageMiss, handleRequest } from "./proxy";

/** Cached by Cloudflare: fetch() runs only on a miss. Reachable only from the default entrypoint. */
export class ImageCache extends WorkerEntrypoint<Env> {
  fetch(request: Request): Promise<Response> {
    return handleImageMiss(request, this.env);
  }

  // A purge covers only the entrypoint that calls it, so it has to run here.
  async purge(): Promise<boolean> {
    const result = await this.ctx.cache?.purge({ purgeEverything: true });
    return result?.success ?? false;
  }
}

export default {
  fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    return handleRequest(request, env, ctx.exports.ImageCache);
  },
} satisfies ExportedHandler<Env>;
