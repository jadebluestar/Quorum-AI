import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { MergeTimePoint } from "../types";

/** Two series being compared (unlike AcceptanceLineChart's single line),
 * so per the dataviz skill this gets an explicit legend: the primary
 * sequential blue for "Quorum reviewed" and a muted gray for "not
 * reviewed" — the reference/baseline series, not a second thing to
 * highlight equally. A day with no PRs merged in a bucket renders as a
 * gap (Recharts' default connectNulls=false), not a misleading dip to 0h.
 */
export function MergeTimeChart({ points }: { points: MergeTimePoint[] }) {
  return (
    <div data-testid="merge-time-chart">
      <div className="flex items-center gap-4 px-4 pt-3 text-xs" style={{ color: "var(--text-secondary)" }}>
        <LegendSwatch color="var(--seq-500)" label="Quorum reviewed" />
        <LegendSwatch color="var(--text-muted)" label="Not reviewed" />
      </div>
      <div className="h-56 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="date"
              tick={{ fontSize: 11, fill: "var(--text-muted)" }}
              tickFormatter={(value: string) => value.slice(5)}
              interval={Math.max(Math.floor(points.length / 6), 0)}
              axisLine={{ stroke: "var(--border)" }}
              tickLine={false}
            />
            <YAxis
              tick={{ fontSize: 11, fill: "var(--text-muted)" }}
              tickFormatter={(value: number) => `${value}h`}
              axisLine={false}
              tickLine={false}
              width={36}
            />
            <Tooltip
              contentStyle={{ fontSize: 12, backgroundColor: "var(--surface-1)", border: "1px solid var(--border)" }}
              formatter={(value: number | string, name: string) => [
                value === null ? "no PRs merged" : `${value}h`,
                name,
              ]}
            />
            <Line
              type="monotone"
              dataKey="reviewed_avg_hours"
              name="Quorum reviewed"
              stroke="var(--seq-500)"
              strokeWidth={2}
              dot={false}
              activeDot={{ r: 3 }}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Line
              type="monotone"
              dataKey="not_reviewed_avg_hours"
              name="Not reviewed"
              stroke="var(--text-muted)"
              strokeWidth={2}
              strokeDasharray="4 3"
              dot={false}
              activeDot={{ r: 3 }}
              connectNulls={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

function LegendSwatch({ color, label }: { color: string; label: string }) {
  return (
    <span className="flex items-center gap-1.5">
      <span className="inline-block h-0.5 w-3" style={{ backgroundColor: color }} />
      {label}
    </span>
  );
}

export interface MergeTimeBadge {
  tone: "good" | "warning";
  message: string;
}

/** Compares the average of every non-null point in each series across the
 * visible window — a single up-front verdict ("Quorum saves you X hours"
 * or a warning) rather than making the reader eyeball two wiggly lines.
 * Returns null when there isn't at least one merged PR in *each* bucket —
 * not enough signal yet to claim anything either way.
 */
export function computeMergeTimeBadge(points: MergeTimePoint[]): MergeTimeBadge | null {
  const reviewedHours = points.map((p) => p.reviewed_avg_hours).filter((v): v is number => v !== null);
  const notReviewedHours = points.map((p) => p.not_reviewed_avg_hours).filter((v): v is number => v !== null);
  if (reviewedHours.length === 0 || notReviewedHours.length === 0) return null;

  const avg = (values: number[]) => values.reduce((sum, v) => sum + v, 0) / values.length;
  const reviewedAvg = avg(reviewedHours);
  const notReviewedAvg = avg(notReviewedHours);
  const diffHours = Math.round((notReviewedAvg - reviewedAvg) * 10) / 10;

  if (diffHours >= 0) {
    return { tone: "good", message: `Quorum AI saves ${diffHours} hours per PR on average` };
  }
  return {
    tone: "warning",
    message: `Warning: reviews are correlated with ${Math.abs(diffHours)}h slower merges — consider raising the severity floor`,
  };
}
