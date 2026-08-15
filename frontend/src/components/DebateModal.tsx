import { DiffEditor } from "@monaco-editor/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { apiPost } from "../lib/api";
import type { Conflict, Finding, HumanOverrideChoice } from "../types";

interface DebateModalProps {
  conflict: Conflict;
  findingA: Finding;
  findingB: Finding;
  onClose: () => void;
}

/** Renders the 3-turn debate_log (app/agents/conflict_resolver.py:
 * [defend, rebut, judge]) as a chat-style thread. An *unresolved* escalated
 * conflict (escalate_to_human, no human_override_choice yet) replaces that
 * read-only view with an interactive split-diff editor + override buttons
 * instead — see app/services/conflict_override.py for what a choice here
 * actually does.
 */
export function DebateModal({ conflict, findingA, findingB, onClose }: DebateModalProps) {
  const needsHumanRuling = conflict.escalate_to_human && !conflict.human_override_choice;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Conflict debate"
      onClick={onClose}
    >
      <div
        className="max-h-[85vh] w-full max-w-3xl overflow-y-auto rounded-lg p-6"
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

        {needsHumanRuling ? (
          <HumanOverridePanel conflict={conflict} findingA={findingA} findingB={findingB} onClose={onClose} />
        ) : (
          <DebateTranscript conflict={conflict} findingA={findingA} findingB={findingB} />
        )}
      </div>
    </div>
  );
}

function DebateTranscript({ conflict, findingA, findingB }: { conflict: Conflict; findingA: Finding; findingB: Finding }) {
  const [turn1, turn2, turn3] = conflict.debate_log ?? [];

  return (
    <>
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
          {conflict.human_override_choice
            ? `Resolved by a human: chose the ${conflict.human_override_choice} patch${
                conflict.resolved_by_human_at ? ` on ${new Date(conflict.resolved_by_human_at).toLocaleString()}` : ""
              }.`
            : conflict.escalate_to_human
              ? "Escalated to human review — confidence too low for an automatic verdict."
              : `Winner: ${conflict.winning_agent ?? "no clear winner"} (confidence ${Math.round(conflict.confidence * 100)}%)`}
        </p>
        {conflict.human_override_choice && (
          <p className="mt-1 text-xs" style={{ color: "var(--text-secondary)" }}>
            {suggestionOutcomeMessage(winningFindingStatuses(conflict, findingA, findingB))}
          </p>
        )}
        {(conflict.human_override_patch ?? conflict.combined_suggestion) && (
          <div className="mt-3">
            <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
              Final patch — posted as the suggestion on the winning finding
            </p>
            <pre
              className="mt-1 overflow-x-auto rounded p-2 text-xs"
              style={{ backgroundColor: "var(--surface-1)", color: "var(--text-primary)" }}
            >
              {conflict.human_override_patch ?? conflict.combined_suggestion}
            </pre>
          </div>
        )}
      </div>
    </>
  );
}

/** The finding(s) a human override actually kept, mirroring
 * app/agents/override_tasks.py's _winning_findings — used to surface
 * whether the posted suggestion was actually applied, since
 * Finding.status ("resolved"/"outdated"/still "active") previously had
 * no UI representation anywhere despite the backend fully tracking it. */
function winningFindingStatuses(conflict: Conflict, findingA: Finding, findingB: Finding): string[] {
  if (conflict.human_override_choice === "left") return [findingA.status];
  if (conflict.human_override_choice === "right") return [findingB.status];
  if (conflict.human_override_choice === "merged") return [findingA.status, findingB.status];
  return [];
}

function suggestionOutcomeMessage(statuses: string[]): string {
  if (statuses.includes("resolved")) return "✅ The suggestion was applied on GitHub, and the thread auto-resolved.";
  if (statuses.includes("outdated")) return "⚠️ The GitHub thread went outdated before the suggestion was applied.";
  return "⏳ Waiting to see whether the suggestion gets applied on GitHub.";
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

/** Pulls each side's most recently-refined patch out of the debate log —
 * rebut (turn 2) refines defend's (turn 1) proposal, same precedence
 * app/services/conflict_override.py's _latest_patch uses server-side. */
function latestPatch(conflict: Conflict, key: "finding_a_patch" | "finding_b_patch"): string {
  const turns = conflict.debate_log ?? [];
  for (let i = turns.length - 1; i >= 0; i--) {
    const value = turns[i]?.[key];
    if (typeof value === "string" && value) return value;
  }
  return "";
}

interface ResolveResponse {
  id: string;
  human_override_choice: HumanOverrideChoice;
  human_override_patch: string | null;
  resolved_by_human_at: string | null;
}

function HumanOverridePanel({ conflict, findingA, findingB, onClose }: Omit<DebateModalProps, "onClose"> & { onClose: () => void }) {
  const queryClient = useQueryClient();
  const defenderPatch = latestPatch(conflict, "finding_a_patch");
  const rebuttalPatch = latestPatch(conflict, "finding_b_patch");

  const [showMergeEditor, setShowMergeEditor] = useState(false);
  const [mergedPatch, setMergedPatch] = useState(() => conflict.combined_suggestion ?? [defenderPatch, rebuttalPatch].filter(Boolean).join("\n"));
  const [submittedChoice, setSubmittedChoice] = useState<HumanOverrideChoice | null>(null);

  const mutation = useMutation({
    mutationFn: (payload: { choice: HumanOverrideChoice; patch_override?: string }) =>
      apiPost<ResolveResponse>(`/api/conflicts/${conflict.id}/resolve`, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });

  useEffect(() => {
    if (!mutation.isSuccess) return;
    const timer = setTimeout(onClose, 2000);
    return () => clearTimeout(timer);
  }, [mutation.isSuccess, onClose]);

  const disabled = mutation.isPending || mutation.isSuccess;

  const submit = (choice: HumanOverrideChoice, patchOverride?: string) => {
    setSubmittedChoice(choice);
    mutation.mutate({ choice, patch_override: patchOverride });
  };

  return (
    <div className="mt-4">
      <p className="text-xs" style={{ color: "var(--text-secondary)" }}>
        The judge escalated this — confidence was too low to pick a side automatically. Compare both proposed
        patches below and rule on it yourself.
      </p>

      <div className="mt-3 flex gap-4 text-xs" style={{ color: "var(--text-muted)" }}>
        <span>◀ Left: {findingA.agent_name}</span>
        <span>Right: {findingB.agent_name} ▶</span>
      </div>
      <div className="mt-1 h-64 overflow-hidden rounded border" style={{ borderColor: "var(--border)" }} data-testid="override-diff-editor">
        <DiffEditor
          original={defenderPatch || "(no patch proposed)"}
          modified={rebuttalPatch || "(no patch proposed)"}
          theme="vs-dark"
          options={{ readOnly: true, minimap: { enabled: false }, fontSize: 12, renderSideBySide: true }}
        />
      </div>

      <div className="mt-4 flex flex-wrap gap-3">
        <button
          type="button"
          onClick={() => submit("left")}
          disabled={disabled}
          className="rounded px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
          style={{ backgroundColor: "var(--status-good)" }}
        >
          ✅ Accept Left
        </button>
        <button
          type="button"
          onClick={() => submit("right")}
          disabled={disabled}
          className="rounded px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
          style={{ backgroundColor: "var(--status-good)" }}
        >
          ✅ Accept Right
        </button>
        <button
          type="button"
          onClick={() => setShowMergeEditor((v) => !v)}
          disabled={disabled}
          className="rounded px-4 py-2 text-sm font-medium disabled:opacity-50"
          style={{ border: "1px solid var(--border)", color: "var(--text-primary)" }}
        >
          🔄 Merge Both
        </button>
      </div>

      {showMergeEditor && (
        <div className="mt-3">
          <label
            htmlFor="merged-patch-editor"
            className="text-xs font-medium uppercase tracking-wide"
            style={{ color: "var(--text-muted)" }}
          >
            Merged patch — edit before submitting
          </label>
          <textarea
            id="merged-patch-editor"
            value={mergedPatch}
            onChange={(e) => setMergedPatch(e.target.value)}
            rows={6}
            disabled={disabled}
            className="mt-1 w-full rounded border p-2 font-mono text-xs"
            style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-2)", color: "var(--text-primary)" }}
          />
          <button
            type="button"
            onClick={() => submit("merged", mergedPatch)}
            disabled={disabled}
            className="mt-2 rounded px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
            style={{ backgroundColor: "var(--seq-500)" }}
          >
            Submit merged patch
          </button>
        </div>
      )}

      {mutation.isSuccess && (
        <p className="mt-3 text-sm font-medium" style={{ color: "var(--status-good)" }} role="status">
          ✅ Ruling saved — posting the suggestion to GitHub now. Closing…
        </p>
      )}
      {mutation.isError && (
        <p className="mt-3 text-sm" style={{ color: "var(--status-critical)" }} role="alert">
          Failed to save your ruling — try again.
        </p>
      )}
      {submittedChoice && !mutation.isSuccess && !mutation.isError && mutation.isPending && (
        <p className="mt-3 text-xs" style={{ color: "var(--text-muted)" }}>
          Saving…
        </p>
      )}
    </div>
  );
}
