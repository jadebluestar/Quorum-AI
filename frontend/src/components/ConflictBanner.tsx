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
  const statusVar = conflict.escalate_to_human ? "var(--status-warning)" : "var(--status-good)";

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
          {conflict.escalate_to_human
            ? "Escalated to human review"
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
