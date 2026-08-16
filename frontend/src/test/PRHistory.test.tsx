import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/useAuth";
import { ThemeProvider } from "../lib/useTheme";
import { PRHistory } from "../pages/PRHistory";
import type { PRHistoryEntry } from "../types";

const { apiFetchMock, apiPutMock } = vi.hoisted(() => ({
  apiFetchMock: vi.fn(),
  apiPutMock: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return { ...actual, apiFetch: apiFetchMock, apiPut: apiPutMock };
});

function makeEntry(overrides: Partial<PRHistoryEntry> = {}): PRHistoryEntry {
  return {
    review_job_id: "job-1",
    pr_number: 1,
    pr_title: "Older PR",
    status: "completed",
    completed_at: "2026-08-01T00:00:00Z",
    pr_merged_at: null,
    finding_count: 2,
    is_hidden: false,
    ...overrides,
  };
}

function renderHistory() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <MemoryRouter initialEntries={["/repos/repo-1/history"]}>
            <Routes>
              <Route path="/repos/:repositoryId/history" element={<PRHistory />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

describe("PRHistory", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiPutMock.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("lists every distinct PR, not just the most recent", async () => {
    apiFetchMock.mockResolvedValue([
      makeEntry({ review_job_id: "job-1", pr_number: 1 }),
      makeEntry({ review_job_id: "job-2", pr_number: 2, finding_count: 0 }),
    ]);

    renderHistory();

    await waitFor(() => expect(screen.getAllByTestId("pr-history-row")).toHaveLength(2));
    expect(screen.getByText("#1")).toBeInTheDocument();
    expect(screen.getByText("#2")).toBeInTheDocument();
  });

  it("shows an empty state when nothing's been reviewed yet", async () => {
    apiFetchMock.mockResolvedValue([]);

    renderHistory();

    await waitFor(() => expect(screen.getByText("No PRs reviewed yet.")).toBeInTheDocument());
  });

  it("shows 'Not merged' for a PR with no pr_merged_at", async () => {
    apiFetchMock.mockResolvedValue([makeEntry({ pr_merged_at: null })]);

    renderHistory();

    await waitFor(() => expect(screen.getByText("Not merged")).toBeInTheDocument());
  });

  it("hides a PR after confirming, and calls the visibility endpoint", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    apiFetchMock.mockResolvedValue([makeEntry({ review_job_id: "job-1", pr_number: 1 })]);
    apiPutMock.mockResolvedValue({ review_job_id: "job-1", is_hidden: true });
    const user = userEvent.setup();

    renderHistory();
    await waitFor(() => expect(screen.getByText("#1")).toBeInTheDocument());
    await user.click(screen.getByText("Hide"));

    expect(window.confirm).toHaveBeenCalled();
    await waitFor(() =>
      expect(apiPutMock).toHaveBeenCalledWith("/api/repositories/repo-1/reviews/job-1/visibility", { hidden: true })
    );
  });

  it("does not call the API when the hide confirmation is dismissed", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    apiFetchMock.mockResolvedValue([makeEntry({ review_job_id: "job-1", pr_number: 1 })]);
    const user = userEvent.setup();

    renderHistory();
    await waitFor(() => expect(screen.getByText("#1")).toBeInTheDocument());
    await user.click(screen.getByText("Hide"));

    expect(apiPutMock).not.toHaveBeenCalled();
  });

  it("keeps hidden PRs out of the main list, behind a 'Show N hidden' toggle", async () => {
    apiFetchMock.mockResolvedValue([
      makeEntry({ review_job_id: "job-1", pr_number: 1, is_hidden: false }),
      makeEntry({ review_job_id: "job-2", pr_number: 2, is_hidden: true }),
    ]);
    const user = userEvent.setup();

    renderHistory();

    await waitFor(() => expect(screen.getByText("#1")).toBeInTheDocument());
    expect(screen.queryByText("#2")).not.toBeInTheDocument();
    expect(screen.getByText("Show 1 hidden PR")).toBeInTheDocument();

    await user.click(screen.getByText("Show 1 hidden PR"));

    expect(screen.getByText("#2")).toBeInTheDocument();
  });

  it("unhiding does not require a confirmation dialog", async () => {
    const confirmSpy = vi.spyOn(window, "confirm");
    apiFetchMock.mockResolvedValue([makeEntry({ review_job_id: "job-2", pr_number: 2, is_hidden: true })]);
    apiPutMock.mockResolvedValue({ review_job_id: "job-2", is_hidden: false });
    const user = userEvent.setup();

    renderHistory();
    await waitFor(() => expect(screen.getByText("Show 1 hidden PR")).toBeInTheDocument());
    await user.click(screen.getByText("Show 1 hidden PR"));
    await user.click(screen.getByText("Unhide"));

    expect(confirmSpy).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(apiPutMock).toHaveBeenCalledWith("/api/repositories/repo-1/reviews/job-2/visibility", { hidden: false })
    );
  });
});
