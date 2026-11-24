import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    projects: ['typescript/*'],
    passWithNoTests: true,
  },
});
