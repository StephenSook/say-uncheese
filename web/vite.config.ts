import type { UserConfig } from "vite";

const api = "http://127.0.0.1:8787";

export default {
  server: {
    host: "127.0.0.1",
    proxy: { "/v1": api, "/health": api, "/status.json": api, "/numbers.json": api },
  },
} as UserConfig;
