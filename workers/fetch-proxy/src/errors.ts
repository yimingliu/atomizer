const ERROR_HEADER = "X-Atomizer-Error";
const UPSTREAM_STATUS_HEADER = "X-Atomizer-Upstream-Status";

/** A failure that is reported to the caller as a status and a reason code. */
export class ProxyError extends Error {
  constructor(
    readonly status: number,
    readonly reason: string,
    readonly upstreamStatus?: number,
  ) {
    super(reason);
    this.name = "ProxyError";
  }

  toResponse(): Response {
    const headers = new Headers({ "Cache-Control": "no-store", [ERROR_HEADER]: this.reason });
    if (this.upstreamStatus !== undefined) {
      headers.set(UPSTREAM_STATUS_HEADER, String(this.upstreamStatus));
    }
    return Response.json({ error: this.reason }, { status: this.status, headers });
  }

  /** Runs a handler, turning a thrown ProxyError into its response. */
  static async capture(handler: () => Promise<Response>): Promise<Response> {
    try {
      return await handler();
    } catch (error) {
      if (error instanceof ProxyError) {
        return error.toResponse();
      }
      throw error;
    }
  }
}
