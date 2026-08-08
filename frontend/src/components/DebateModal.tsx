import type { Conflict, Finding } from "../types";

interface DebateModalProps {
  conflict: Conflict;
  findingA: Finding;
  findingB: Finding;
  onClose: () => void;
}

/** Renders the 3-turn debate_log (app/agents/conflict_resolver.py:
 * [defend, rebut, judge]) as a chat-style thread. Falls back to "No
 * response recorded" per message rather than crashing if a turn's JSON is
 * missing an expected key — the LLM's own JSON shape isn't schema-enforced
 * server-side, so a malformed turn shouldn't take the whole modal down.
 */
export function DebateModal({ conflict, findingA, findingB, onClose }: DebateModalProps) {
  const [turn1, turn2, turn3] = conflict.debate_log ?? [];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Conflict debate"
      onClick={onClose}
    >
      <div
        className="max-h-[80vh] w-full max-w-2xl overflow-y-auto rounded-lg p-6"
        style={{ backgroundColor: "var(--surface-1)", border: "1px solid var(--border)" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h2 className="font-semibold" style={{ color: "var(--text-primary)" }}>
            Conflict debate
          </h2>
          <button type="button" onClick={onClose} aria-label="Close" className="text-sm" style={{ color: "var(--text-muted)" }}>
            ✕
          </button>
        </div>

        <div className="mt-4 space-y-3">
          <DebateBubble speaker={findingA.agent_name} text={turn1?.finding_a_defense as string} label="Opening defense" />
          <DebateBubble speaker={findingB.agent_name} text={turn1?.finding_b_defense as string} label="Opening defense" align="right" />
          <DebateBubble speaker={findingA.agent_name} text={turn2?.finding_a_rebuttal as string} label="Rebuttal" />
          <DebateBubble speaker={findingB.agent_name} text={turn2?.finding_b_rebuttal as string} label="Rebuttal" align="right" />
        </div>

        <div className="mt-5 rounded-lg p-4" style={{ backgroundColor: "var(--seq-track)" }}>
          <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
            Judge's verdict
          </p>
          <p className="mt-1 text-sm" style={{ color: "var(--text-primary)" }}>
            {(turn3?.trade_off_summary as string) ?? conflict.trade_off_summary ?? "No response recorded"}
          </p>
          {conflict.conditions && (
            <p className="mt-1 text-xs" style={{ color: "var(--text-secondary)" }}>
              Conditions: {conflict.conditions}
            </p>
          )}
          <p className="mt-2 text-xs" style={{ color: "var(--text-muted)" }}>
            {conflict.escalate_to_human
              ? "Escalated to human review — confidence too low for an automatic verdict."
              : `Winner: ${conflict.winning_agent ?? "no clear winner"} (confidence ${Math.round(conflict.confidence * 100)}%)`}
          </p>
        </div>
      </div>
    </div>
  );
}

function DebateBubble({
  speaker,
  text,
  label,
  align = "left",
}: {
  speaker: string;
  text: string | undefined;
  label: string;
  align?: "left" | "right";
}) {
  return (
    <div className={align === "right" ? "flex justify-end" : "flex justify-start"}>
      <div
        className="max-w-[80%] rounded-lg px-3 py-2"
        style={{ border: "1px solid var(--border)" }}
      >
        <p className="text-xs font-semibold" style={{ color: "var(--text-muted)" }}>
          {speaker} · {label}
        </p>
        <p className="mt-0.5 text-sm" style={{ color: "var(--text-primary)" }}>
          {text ?? "No response recorded"}
        </p>
      </div>
    </div>
  );
}
