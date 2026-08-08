import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch, clearToken, getToken, setToken, UnauthorizedError } from "../lib/api";

describe("apiFetch", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    localStorage.clear();
    vi.unstubAllGlobals();
  });

  it("clears the stored token and throws UnauthorizedError on a 401", async () => {
    setToken("an-expired-or-invalid-token");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(null, { status: 401 }))
    );

    await expect(apiFetch("/api/repositories")).rejects.toBeInstanceOf(UnauthorizedError);
    expect(getToken()).toBeNull();
  });

  it("returns parsed JSON on success", async () => {
    setToken("a-valid-token");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }))
    );

    const result = await apiFetch<{ ok: boolean }>("/api/repositories");
    expect(result).toEqual({ ok: true });
  });

  it("throws a plain Error (not UnauthorizedError) on a non-401 failure", async () => {
    setToken("a-valid-token");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 500 })));

    await expect(apiFetch("/api/repositories")).rejects.not.toBeInstanceOf(UnauthorizedError);
  });

  it("sends no Authorization header when there is no stored token", async () => {
    clearToken();
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify([]), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/api/repositories");

    const [, options] = fetchMock.mock.calls[0];
    expect(options.headers).toEqual({});
  });
});
