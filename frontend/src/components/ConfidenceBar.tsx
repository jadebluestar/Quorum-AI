export function ConfidenceBar({ confidence }: { confidence: number }) {
  const percent = Math.round(confidence * 100);
  return (
    <div className="flex items-center gap-2" role="meter" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
      <div className="h-1.5 w-24 overflow-hidden rounded-full" style={{ backgroundColor: "var(--seq-track)" }}>
        <div
          className="h-full rounded-full"
          style={{ width: `${percent}%`, backgroundColor: "var(--seq-500)" }}
        />
      </div>
      <span className="text-xs" style={{ color: "var(--text-secondary)" }}>
        {percent}% confidence
      </span>
    </div>
  );
}
