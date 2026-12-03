import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'

import { searchForWorkspaceRoot } from 'vite'
import { defineConfig } from 'vitest/config'

// Tests only: the drift tests read backend source files (`?raw`):
// src/lib/actionLabels.test.ts -> backend/app/modules/intelligence/actions.py,
// src/lib/signalLabels.test.ts -> backend/app/modules/signals/models.py.
// Vitest may read exactly those two source-code folders (Vite checks the id
// WITH its `?raw` query, which a single-file entry never matches). The dev
// server keeps Vite's default file access (this frontend workspace only).
const TEST_FS_ALLOW = process.env.VITEST
  ? {
      fs: {
        allow: [
          searchForWorkspaceRoot(process.cwd()),
          fileURLToPath(new URL('../backend/app/modules/intelligence', import.meta.url)),
          fileURLToPath(new URL('../backend/app/modules/signals', import.meta.url)),
        ],
      },
    }
  : {}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    strictPort: true,
    ...TEST_FS_ALLOW,
  },
  build: {
    rolldownOptions: {
      output: {
        // Sprint 5.3e: the framework libraries every page needs go into ONE
        // long-lived `vendor` chunk (cached across app deploys); pages are
        // split per route (lazy routes in src/app/routes.tsx).
        codeSplitting: {
          groups: [
            {
              name(moduleId: string) {
                // Both separators: module ids use "/" but may use "\" on Windows.
                return /[\\/]node_modules[\\/](react|react-dom|react-router|scheduler|axios)[\\/]/.test(moduleId)
                  ? 'vendor'
                  : null
              },
            },
          ],
        },
      },
    },
  },
  preview: {
    port: 4173,
    strictPort: true,
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    // The first render in a fresh jsdom worker can take >5 s on a slow disk
    // (e.g. a OneDrive-synced folder). More time, same assertions.
    testTimeout: 15_000,
  },
})
