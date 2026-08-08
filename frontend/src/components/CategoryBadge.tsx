import type { Category } from "../types";

// Fixed categorical order (never cycled/reassigned) — see src/index.css's
// --cat-* custom properties, which mirror the dataviz skill's palette
// slots 1-5 in this same declaration order.
const CATEGORY_VAR: Record<Category, string> = {
  BUG: "var(--cat-bug)",
  SECURITY: "var(--cat-security)",
  PERFORMANCE: "var(--cat-performance)",
  QUALITY: "var(--cat-quality)",
  TEST: "var(--cat-test)",
};

export function CategoryBadge({ category }: { category: Category }) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium text-white"
      style={{ backgroundColor: CATEGORY_VAR[category] }}
    >
      {category}
    </span>
  );
}
