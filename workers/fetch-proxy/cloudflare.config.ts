import { bindings, defineConfig, exports } from "cf/config";

import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
  worker: {
    name: "atomizer-fetch-proxy",
    compatibilityDate: "2026-12-08",
    entrypoint,
    workersDev: true,
    previewUrls: false,
    // The public entrypoint must run on every request to check the token, so only ImageCache is cached.
    cache: {
      enabled: false,
      crossVersionCache: true,
    },
    observability: {
      enabled: true,
      headSamplingRate: 1,
      traces: {
        enabled: true,
        headSamplingRate: 0.1,
      },
    },
    env: {
      MAX_BODY_BYTES: bindings.json<number>(33554432),
      UPSTREAM_TIMEOUT_MS: bindings.json<number>(12000),
      ALLOWED_HOSTS_JSON: bindings.secret(),
      FETCH_TOKEN: bindings.secret(),
    },
    exports: {
      ImageCache: exports.worker({
        cache: {
          enabled: true,
        },
      }),
    },
  },
});
