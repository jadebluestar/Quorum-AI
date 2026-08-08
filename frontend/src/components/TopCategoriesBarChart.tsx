import { Bar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { CategoryCount } from "../types";

// Fixed categorical order/colors — same slots as CategoryBadge.
const CATEGORY_COLOR: Record<string, string> = {
  BUG: "var(--cat-bug)",
  SECURITY: "var(--cat-security)",
  PERFORMANCE: "var(--cat-performance)",
  QUALITY: "var(--cat-quality)",
  TEST: "var(--cat-test)",
};

export function TopCategoriesBarChart({ counts }: { counts: CategoryCount[] }) {
  if (counts.length === 0) {
    return (
      <p className="p-4 text-sm" style={{ color: "var(--text-muted)" }}>
        No active findings yet.
      </p>
    );
  }

  return (
    <div className="h-56 w-full" data-testid="top-categories-chart">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={counts} layout="vertical" margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
          <XAxis type="number" tick={{ fontSize: 11, fill: "var(--text-muted)" }} axisLine={false} tickLine={false} allowDecimals={false} />
          <YAxis
            type="category"
            dataKey="category"
            tick={{ fontSize: 12, fill: "var(--text-secondary)" }}
            axisLine={false}
            tickLine={false}
            width={90}
          />
          <Tooltip
            cursor={{ fill: "var(--seq-track)" }}
            contentStyle={{ fontSize: 12, backgroundColor: "var(--surface-1)", border: "1px solid var(--border)" }}
          />
          <Bar dataKey="count" radius={[0, 4, 4, 0]} isAnimationActive={false}>
            {counts.map((c) => (
              <Cell key={c.category} fill={CATEGORY_COLOR[c.category]} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
