import "@testing-library/jest-dom/vitest";

// jsdom has no ResizeObserver — Recharts' ResponsiveContainer (used by
// every chart component) needs one to mount at all. A no-op stub is
// enough for tests: they assert on data/labels/empty-state text, not on
// actual pixel measurements, which jsdom can't provide either way.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

// @ts-expect-error -- test-only global polyfill, not a real ResizeObserver
global.ResizeObserver = ResizeObserverStub;

// jsdom has no matchMedia — lib/useTheme.tsx reads it once on first render
// to pick a default theme when localStorage has no saved preference.
// Stubbed to "no preference" (matches: false) rather than mocked per-test,
// since no test here asserts on which theme was picked, only that
// components using useTheme (via Layout) render at all.
window.matchMedia = window.matchMedia || (() => ({
  matches: false,
  media: "",
  onchange: null,
  addListener: () => {},
  removeListener: () => {},
  addEventListener: () => {},
  removeEventListener: () => {},
  dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;
