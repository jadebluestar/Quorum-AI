import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/useAuth";
import { ThemeProvider } from "../lib/useTheme";
import { Preferences } from "../pages/Preferences";
import type { RepositoryPreferencesData } from "../types";

const { apiFetchMock, apiPutMock } = vi.hoisted(() => ({
  apiFetchMock: vi.fn(),
  apiPutMock: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return { ...actual, apiFetch: apiFetchMock, apiPut: apiPutMock };
});

const DEFAULT_PREFERENCES: RepositoryPreferencesData = {
  full_name: "quorum-test/preferences-demo",
  category_weights: { BUG: 1.0, SECURITY: 1.0, PERFORMANCE: 1.0, QUALITY: 1.0, TEST: 1.0 },
  severity_thresholds: { BUG: "low", SECURITY: "low", PERFORMANCE: "low", QUALITY: "low", TEST: "low" },
  preference_summary: null,
  updated_at: "2026-07-01T00:00:00Z",
};

function renderPreferences() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <MemoryRouter initialEntries={["/repos/repo-1/preferences"]}>
            <Routes>
              <Route path="/repos/:repositoryId/preferences" element={<Preferences />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

describe("Preferences", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiPutMock.mockReset();
    apiFetchMock.mockResolvedValue(DEFAULT_PREFERENCES);
  });

  it("shows which repository these preferences belong to", async () => {
    renderPreferences();

    await waitFor(() => expect(screen.getByText("quorum-test/preferences-demo")).toBeInTheDocument());
  });

  it("renders a weight slider and severity dropdown per category", async () => {
    renderPreferences();

    await waitFor(() => expect(screen.getByLabelText("QUALITY weight")).toBeInTheDocument());
    expect(screen.getByLabelText("QUALITY weight")).toHaveValue("1");
    expect(screen.getByLabelText("QUALITY minimum severity")).toHaveValue("low");
  });

  it("moving the QUALITY slider to 0.2 and saving sends that weight to the API", async () => {
    const user = userEvent.setup();
    apiPutMock.mockResolvedValue({ ...DEFAULT_PREFERENCES, category_weights: { ...DEFAULT_PREFERENCES.category_weights, QUALITY: 0.2 } });
    renderPreferences();

    await waitFor(() => expect(screen.getByLabelText("QUALITY weight")).toBeInTheDocument());

    // jsdom range inputs don't support pointer-drag interaction, so fire
    // the change event directly — the same handler path a real drag
    // triggers, via Testing Library's act()-wrapped fireEvent.
    const slider = screen.getByLabelText("QUALITY weight");
    fireEvent.change(slider, { target: { value: "0.2" } });

    await waitFor(() => expect(screen.getByText("0.2")).toBeInTheDocument());

    await user.click(screen.getByText("Save"));

    await waitFor(() => expect(apiPutMock).toHaveBeenCalledTimes(1));
    const [path, body] = apiPutMock.mock.calls[0];
    expect(path).toBe("/api/repositories/repo-1/preferences");
    expect(body.category_weights.QUALITY).toBe(0.2);
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
  });

  it("changing the severity dropdown and the summary textarea includes both in the save payload", async () => {
    const user = userEvent.setup();
    apiPutMock.mockResolvedValue(DEFAULT_PREFERENCES);
    renderPreferences();

    await waitFor(() => expect(screen.getByLabelText("SECURITY minimum severity")).toBeInTheDocument());

    await user.selectOptions(screen.getByLabelText("SECURITY minimum severity"), "high");
    await user.type(screen.getByPlaceholderText(/we care most about/), "Security first.");
    await user.click(screen.getByText("Save"));

    await waitFor(() => expect(apiPutMock).toHaveBeenCalledTimes(1));
    const [, body] = apiPutMock.mock.calls[0];
    expect(body.severity_thresholds.SECURITY).toBe("high");
    expect(body.preference_summary).toBe("Security first.");
  });

  it("shows an error message when saving fails", async () => {
    const user = userEvent.setup();
    apiPutMock.mockRejectedValue(new Error("500"));
    renderPreferences();

    await waitFor(() => expect(screen.getByText("Save")).toBeInTheDocument());
    await user.click(screen.getByText("Save"));

    await waitFor(() => expect(screen.getByText(/Failed to save/)).toBeInTheDocument());
  });
});
