import { Line, LineChart, ResponsiveContainer, Tooltip } from "recharts";

/** 14-day review-count trend on a repository card. Single series, so no
 * legend/axes per the dataviz skill (a lone series needs no legend box —
 * the card's own label names it) — just a thin sequential-hue line with a
 * hover tooltip, the minimal form for a sparkline. */
export function Sparkline({ counts }: { counts: number[] }) {
  const data = counts.map((count, index) => ({ day: index, count }));

  return (
    <div className="h-8 w-24" data-testid="sparkline">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 2, right: 2, bottom: 2, left: 2 }}>
          <Tooltip
            cursor={false}
            contentStyle={{
              fontSize: 12,
              padding: "4px 8px",
              backgroundColor: "var(--surface-1)",
              border: "1px solid var(--border)",
            }}
            formatter={(value: number) => [`${value} review${value === 1 ? "" : "s"}`, undefined]}
            labelFormatter={() => ""}
          />
          <Line
            type="monotone"
            dataKey="count"
            stroke="var(--seq-500)"
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 3 }}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
