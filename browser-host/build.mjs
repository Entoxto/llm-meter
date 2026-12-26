import { build } from "esbuild"
import { resolve } from "node:path"

await build({
  entryPoints: ["src/app.ts"],
  outfile: "dist/app.cjs",
  bundle: true,
  platform: "node",
  target: "node22",
  format: "cjs",
  external: ["electron"],
  // The pinned Desktop sources still import the pre-release HTTP entry point.
  alias: { "effect/unstable/http": "effect/http" },
  plugins: [{
    name: "desktop-effect-compat",
    setup(build) {
      build.onResolve({ filter: /^@effect\/platform-node$/ }, () => ({ path: resolve("src/effect-node-http.ts") }))
      const network = resolve("vendor/opencode/packages/desktop/src/main/browser/network.ts")
      build.onResolve({ filter: /^effect$/ }, ({ importer }) => {
        if (importer === network) return { path: resolve("src/effect-encoding.ts") }
      })
    },
  }],
  sourcemap: false,
  logLevel: "info",
})

await build({
  entryPoints: ["gate/index.ts"],
  outfile: "dist/gate/index.mjs",
  bundle: true,
  platform: "node",
  target: "node22",
  format: "esm",
  logLevel: "info",
})
