import { Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip } from "recharts";

import type { Severity, SeverityCount } from "../types";

// Status palette, fixed — matches SeverityChip exactly, since a slice here
// and a chip elsewhere for the same severity must read as the same thing.
const SEVERITY_COLOR: Record<Severity, string> = {
  low: "var(--status-good)",
  medium: "var(--status-warning)",
  high: "var(--status-serious)",
  critical: "var(--status-critical)",
};

export function SeverityPieChart({ counts }: { counts: SeverityCount[] }) {
  const total = counts.reduce((sum, c) => sum + c.count, 0);
  if (total === 0) {
    return (
      <p className="p-4 text-sm" style={{ color: "var(--text-muted)" }}>
        No active findings yet.
      </p>
    );
  }

  return (
    <div className="h-56 w-full" data-testid="severity-pie-chart">
      <ResponsiveContainer width="100%" height="100%">
        <PieChart>
          <Pie
            data={counts}
            dataKey="count"
            nameKey="severity"
            innerRadius={40}
            outerRadius={70}
            paddingAngle={2}
            isAnimationActive={false}
            label={({ severity, count }: SeverityCount) => `${severity} (${count})`}
            labelLine={false}
          >
            {counts.map((c) => (
              <Cell key={c.severity} fill={SEVERITY_COLOR[c.severity]} stroke="var(--surface-1)" strokeWidth={2} />
            ))}
          </Pie>
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Tooltip
            contentStyle={{ fontSize: 12, backgroundColor: "var(--surface-1)", border: "1px solid var(--border)" }}
          />
        </PieChart>
      </ResponsiveContainer>
    </div>
  );
}
