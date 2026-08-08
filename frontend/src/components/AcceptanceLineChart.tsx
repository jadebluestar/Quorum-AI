import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { AcceptancePoint } from "../types";

/** Single series (acceptance rate over time) — no legend needed, per the
 * dataviz skill, since the axis title + a single sequential-hue line
 * already name what's being shown. A day with no signals renders as a
 * gap (Recharts' default connectNulls=false), not a misleading dip to 0%.
 */
export function AcceptanceLineChart({ points }: { points: AcceptancePoint[] }) {
  const data = points.map((p) => ({ ...p, ratePercent: p.rate === null ? null : Math.round(p.rate * 100) }));

  return (
    <div className="h-56 w-full" data-testid="acceptance-line-chart">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="date"
            tick={{ fontSize: 11, fill: "var(--text-muted)" }}
            tickFormatter={(value: string) => value.slice(5)}
            interval={Math.max(Math.floor(data.length / 6), 0)}
            axisLine={{ stroke: "var(--border)" }}
            tickLine={false}
          />
          <YAxis
            domain={[0, 100]}
            tick={{ fontSize: 11, fill: "var(--text-muted)" }}
            tickFormatter={(value: number) => `${value}%`}
            axisLine={false}
            tickLine={false}
            width={36}
          />
          <Tooltip
            contentStyle={{ fontSize: 12, backgroundColor: "var(--surface-1)", border: "1px solid var(--border)" }}
            formatter={(value: number | string) => [value === null ? "no signal" : `${value}%`, "acceptance"]}
          />
          <Line
            type="monotone"
            dataKey="ratePercent"
            stroke="var(--seq-500)"
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 3 }}
            connectNulls={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
