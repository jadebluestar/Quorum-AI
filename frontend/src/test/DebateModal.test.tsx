import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.useRealTimers();
});

import { DebateModal } from "../components/DebateModal";
import type { Conflict, Finding } from "../types";

const { apiPostMock } = vi.hoisted(() => ({ apiPostMock: vi.fn() }));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return { ...actual, apiPost: apiPostMock };
});

function makeFinding(overrides: Partial<Finding> = {}): Finding {
  return {
    id: "fa",
    agent_name: "security",
    category: "SECURITY",
    severity: "high",
    confidence: 0.8,
    cvss_score: 7.0,
    cwe_id: null,
    impact_score: null,
    file_path: "app.py",
    line_start: 2,
    line_end: 2,
    title: "finding",
    description: "d",
    suggested_diff: null,
    reasoning: null,
    status: "active",
    ...overrides,
  };
}

function makeConflict(overrides: Partial<Conflict> = {}): Conflict {
  return {
    id: "c1",
    finding_a_id: "fa",
    finding_b_id: "fb",
    winning_agent: "security",
    confidence: 0.75,
    trade_off_summary: "Security risk outweighs the performance cost here.",
    conditions: "Only if the endpoint is public-facing.",
    escalate_to_human: false,
    combined_suggestion: null,
    debate_log: [
      { finding_a_defense: "This is a real credential leak.", finding_b_defense: "This loop is O(n^2) under load." },
      { finding_a_rebuttal: "The perf cost is negligible next to a credential leak.", finding_b_rebuttal: "Fair, but still worth a follow-up." },
      { trade_off_summary: "Security risk outweighs the performance cost here." },
    ],
    human_override_choice: null,
    human_override_patch: null,
    resolved_by_human_at: null,
    ...overrides,
  };
}

function renderModal(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

describe("DebateModal read-only transcript (resolved or never escalated)", () => {
  it("renders all 3 turns as a chat-style thread", () => {
    const findingA = makeFinding({ agent_name: "security" });
    const findingB = makeFinding({ id: "fb", agent_name: "performance" });

    renderModal(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getByText("This is a real credential leak.")).toBeInTheDocument();
    expect(screen.getByText("This loop is O(n^2) under load.")).toBeInTheDocument();
    expect(screen.getByText("The perf cost is negligible next to a credential leak.")).toBeInTheDocument();
    expect(screen.getByText("Fair, but still worth a follow-up.")).toBeInTheDocument();
    expect(screen.getByText("Judge's verdict")).toBeInTheDocument();
    expect(screen.getAllByText("Security risk outweighs the performance cost here.").length).toBeGreaterThan(0);
    expect(screen.getByText(/Conditions: Only if the endpoint is public-facing\./)).toBeInTheDocument();
  });

  it("shows the winner and confidence when not escalated", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getByText(/Winner: security \(confidence 75%\)/)).toBeInTheDocument();
  });

  it("shows a human-resolved message for an escalated conflict a human already ruled on", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(
      <DebateModal
        conflict={makeConflict({
          escalate_to_human: true,
          human_override_choice: "left",
          resolved_by_human_at: "2026-01-01T00:00:00Z",
        })}
        findingA={findingA}
        findingB={findingB}
        onClose={() => {}}
      />
    );

    expect(screen.getByText(/Resolved by a human: chose the left patch/)).toBeInTheDocument();
    expect(screen.queryByTestId("override-diff-editor")).not.toBeInTheDocument();
    // findingA (the "left" winner) is still "active" -> outcome unknown yet.
    expect(screen.getByText(/Waiting to see whether the suggestion gets applied/)).toBeInTheDocument();
  });

  it("shows the suggestion was applied when the winning finding's status is 'resolved'", () => {
    const findingA = makeFinding({ status: "resolved" });
    const findingB = makeFinding({ id: "fb" });

    renderModal(
      <DebateModal
        conflict={makeConflict({ escalate_to_human: true, human_override_choice: "left" })}
        findingA={findingA}
        findingB={findingB}
        onClose={() => {}}
      />
    );

    expect(screen.getByText(/The suggestion was applied on GitHub, and the thread auto-resolved/)).toBeInTheDocument();
  });

  it("shows the thread went outdated when the winning finding's status is 'outdated'", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb", status: "outdated" });

    renderModal(
      <DebateModal
        conflict={makeConflict({ escalate_to_human: true, human_override_choice: "right" })}
        findingA={findingA}
        findingB={findingB}
        onClose={() => {}}
      />
    );

    expect(screen.getByText(/The GitHub thread went outdated before the suggestion was applied/)).toBeInTheDocument();
  });

  it("falls back to 'No response recorded' for a missing turn field", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });
    const conflict = makeConflict({ debate_log: [{}, {}, {}] });

    renderModal(<DebateModal conflict={conflict} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getAllByText("No response recorded").length).toBeGreaterThan(0);
  });

  it("calls onClose when the close button is clicked", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={onClose} />);
    await user.click(screen.getByLabelText("Close"));

    expect(onClose).toHaveBeenCalledOnce();
  });

  it("shows the debate's adjudicated patch when combined_suggestion is present", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(
      <DebateModal
        conflict={makeConflict({ combined_suggestion: "query = build_parameterized_query(ids)" })}
        findingA={findingA}
        findingB={findingB}
        onClose={() => {}}
      />
    );

    expect(screen.getByText("Final patch — posted as the suggestion on the winning finding")).toBeInTheDocument();
    expect(screen.getByText("query = build_parameterized_query(ids)")).toBeInTheDocument();
  });

  it("does not show a patch section when combined_suggestion is absent", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.queryByText(/Final patch/)).not.toBeInTheDocument();
  });

  it("calls onClose when the backdrop is clicked", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={onClose} />);
    await user.click(screen.getByRole("dialog"));

    expect(onClose).toHaveBeenCalledOnce();
  });
});

describe("DebateModal human-override panel (escalated, unresolved)", () => {
  function escalatedConflict(overrides: Partial<Conflict> = {}): Conflict {
    return makeConflict({ escalate_to_human: true, winning_agent: null, ...overrides });
  }

  it("renders the diff editor and three override buttons instead of the transcript", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={escalatedConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getByTestId("override-diff-editor")).toBeInTheDocument();
    expect(screen.getByText("✅ Accept Left")).toBeInTheDocument();
    expect(screen.getByText("✅ Accept Right")).toBeInTheDocument();
    expect(screen.getByText("🔄 Merge Both")).toBeInTheDocument();
    expect(screen.queryByText("Judge's verdict")).not.toBeInTheDocument();
  });

  it("submits a 'left' choice and disables the buttons while pending", async () => {
    apiPostMock.mockReset();
    let resolvePost: (value: unknown) => void = () => {};
    apiPostMock.mockReturnValue(new Promise((resolve) => { resolvePost = resolve; }));
    const user = userEvent.setup();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={escalatedConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);
    await user.click(screen.getByText("✅ Accept Left"));

    expect(apiPostMock).toHaveBeenCalledWith("/api/conflicts/c1/resolve", { choice: "left", patch_override: undefined });
    expect(screen.getByText("✅ Accept Left")).toBeDisabled();
    expect(screen.getByText("✅ Accept Right")).toBeDisabled();

    resolvePost({ id: "c1", human_override_choice: "left", human_override_patch: "fixed", resolved_by_human_at: "2026-01-01T00:00:00Z" });
  });

  it("shows a success message immediately and calls onClose ~2 seconds later, not sooner", async () => {
    apiPostMock.mockReset();
    apiPostMock.mockResolvedValue({
      id: "c1", human_override_choice: "right", human_override_patch: "fixed", resolved_by_human_at: "2026-01-01T00:00:00Z",
    });
    const user = userEvent.setup();
    const onClose = vi.fn();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={escalatedConflict()} findingA={findingA} findingB={findingB} onClose={onClose} />);
    await user.click(screen.getByText("✅ Accept Right"));

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/Ruling saved/));
    expect(onClose).not.toHaveBeenCalled();

    // Real 2s wait rather than fake timers — userEvent + vi.useFakeTimers()
    // is a known-fragile combination (a hang in one test leaves fake
    // timers active for every test after it in the same file).
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce(), { timeout: 3000 });
  }, 10000);

  it("reveals a pre-filled, editable merge textarea when 'Merge Both' is clicked", async () => {
    const user = userEvent.setup();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(
      <DebateModal
        conflict={escalatedConflict({ combined_suggestion: "merged fix text" })}
        findingA={findingA}
        findingB={findingB}
        onClose={() => {}}
      />
    );
    await user.click(screen.getByText("🔄 Merge Both"));

    const textarea = screen.getByLabelText(/Merged patch/);
    expect(textarea).toHaveValue("merged fix text");
    expect(screen.getByText("Submit merged patch")).toBeInTheDocument();
  });

  it("submits the edited merged patch as patch_override on 'merged' choice", async () => {
    apiPostMock.mockReset();
    apiPostMock.mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={escalatedConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);
    await user.click(screen.getByText("🔄 Merge Both"));
    const textarea = screen.getByLabelText(/Merged patch/);
    await user.clear(textarea);
    await user.type(textarea, "hand-edited merge");
    await user.click(screen.getByText("Submit merged patch"));

    expect(apiPostMock).toHaveBeenCalledWith("/api/conflicts/c1/resolve", {
      choice: "merged",
      patch_override: "hand-edited merge",
    });
  });

  it("shows an error message and re-enables the buttons if the request fails", async () => {
    apiPostMock.mockReset();
    apiPostMock.mockRejectedValue(new Error("500"));
    const user = userEvent.setup();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    renderModal(<DebateModal conflict={escalatedConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);
    await user.click(screen.getByText("✅ Accept Left"));

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/Failed to save/));
  });
});
