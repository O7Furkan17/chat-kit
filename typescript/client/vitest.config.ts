import { fileURLToPath } from 'node:url';

import { defineProject } from 'vitest/config';

export default defineProject({
  resolve: {
    alias: {
      // The sources of the sibling package, so tests need no build first.
      '@chat-kit/core': fileURLToPath(
        new URL('../core/src/index.ts', import.meta.url),
      ),
    },
  },
  test: {
    name: 'client',
    include: ['tests/**/*.test.{ts,tsx}'],
    environment: 'node',
  },
});
