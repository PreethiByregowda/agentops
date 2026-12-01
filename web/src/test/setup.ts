import "@testing-library/jest-dom/vitest";

import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// Vitest runs without globals, so Testing Library can't register its automatic cleanup.
afterEach(() => cleanup());

// `connection()` (next/server) only works inside a real request; in unit tests it resolves immediately.
// The real request-time behaviour is covered by the browser tests against a running server.
vi.mock("next/server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/server")>()),
  connection: vi.fn(async () => undefined),
}));
