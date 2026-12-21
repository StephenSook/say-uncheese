import { isAbsolute, resolve } from "node:path";
import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import { registerCommand } from "./command.js";
import { registerHooks } from "./hooks.js";

export default definePluginEntry({
  id: "say-uncheese",
  name: "Say Uncheese",
  description: "Check helper calls against the latest picture withdrawals.",
  register(api) {
    const config = api.pluginConfig;
    const paths = [config.state_file, config.record_file];
    if (config.session_file !== undefined) paths.push(config.session_file);
    if (paths.some(p => typeof p !== "string" || !isAbsolute(p) || p.includes("\0")) ||
        new Set(paths.map(p => resolve(p))).size !== paths.length) {
      throw new Error("Use separate absolute host paths.");
    }
    registerHooks(api, config);
    registerCommand(api, config.session_file);
  },
});
