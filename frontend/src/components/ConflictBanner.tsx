import { useState } from "react";

import type { Conflict, Finding } from "../types";
import { DebateModal } from "./DebateModal";

interface ConflictBannerProps {
  conflict: Conflict;
  findingA: Finding;
  findingB: Finding;
}

export function ConflictBanner({ conflict, findingA, findingB }: ConflictBannerProps) {
  const [debateOpen, setDebateOpen] = useState(false);
  // A conflict a human already ruled on is resolved, even though
  // escalate_to_human is still (and correctly) true — that field records
  // the judge's original verdict, not whether it's still pending. Without
  // checking human_override_choice too, an already-resolved conflict kept
  // reading as "still escalated," the same warning color and text as one
  // genuinely waiting on a human.
  const stillAwaitingHuman = conflict.escalate_to_human && !conflict.human_override_choice;
  const statusVar = stillAwaitingHuman ? "var(--status-warning)" : "var(--status-good)";

  return (
    <div
      className="flex items-center justify-between gap-3 rounded-lg px-4 py-3"
      style={{ border: `1px solid ${statusVar}`, backgroundColor: "var(--seq-track)" }}
      data-testid="conflict-banner"
    >
      <div>
        <p className="text-sm font-medium" style={{ color: "var(--text-primary)" }}>
          {findingA.agent_name} and {findingB.agent_name} disagreed on {findingA.file_path}:{findingA.line_start}
        </p>
        <p className="text-xs" style={{ color: "var(--text-secondary)" }}>
          {stillAwaitingHuman
            ? "Escalated to human review"
            : conflict.human_override_choice
              ? `Resolved by a human: chose the ${conflict.human_override_choice} patch`
              : `Resolved: ${conflict.winning_agent ?? "combined suggestion"} (confidence ${Math.round(conflict.confidence * 100)}%)`}
        </p>
      </div>
      <button
        type="button"
        onClick={() => setDebateOpen(true)}
        className="shrink-0 rounded px-3 py-1.5 text-xs font-medium text-white"
        style={{ backgroundColor: "var(--seq-500)" }}
      >
        View debate
      </button>

      {debateOpen && (
        <DebateModal conflict={conflict} findingA={findingA} findingB={findingB} onClose={() => setDebateOpen(false)} />
      )}
    </div>
  );
}
