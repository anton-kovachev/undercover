import { policyWordingCategory } from "../lib/format";
import type { ClaimSummary, Decision } from "../lib/types";

interface CategoryCount {
  category: string;
  count: number;
}

interface ChartSlice {
  category: CategoryCount;
  color: string;
  startAngle: number;
  endAngle: number;
  title: string;
}

const CHART_COLORS = [
  "var(--sea-green)",
  "var(--marigold)",
  "var(--coral)",
  "var(--cerulean)",
  "var(--raspberry)",
  "var(--indigo)",
];

const CHART_CENTER = 50;
const CHART_RADIUS = 50;
const percentage = new Intl.NumberFormat("en-US", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function categoryCounts(
  claims: ClaimSummary[],
  decision: Decision,
): CategoryCount[] {
  const counts = new Map<string, number>();

  for (const claim of claims) {
    if (claim.decision === decision) {
      const category = policyWordingCategory(claim.claim_type);
      counts.set(category, (counts.get(category) ?? 0) + 1);
    }
  }

  return [...counts.entries()]
    .map(([category, count]) => ({ category, count }))
    .sort((left, right) => left.category.localeCompare(right.category));
}

function pointAt(angle: number): { x: number; y: number } {
  const radians = ((angle - 90) * Math.PI) / 180;
  return {
    x: CHART_CENTER + CHART_RADIUS * Math.cos(radians),
    y: CHART_CENTER + CHART_RADIUS * Math.sin(radians),
  };
}

function slicePath(startAngle: number, endAngle: number): string {
  const start = pointAt(startAngle);
  const end = pointAt(endAngle);
  const largeArc = endAngle - startAngle > 180 ? 1 : 0;

  return [
    `M ${String(CHART_CENTER)} ${String(CHART_CENTER)}`,
    `L ${String(start.x)} ${String(start.y)}`,
    `A ${String(CHART_RADIUS)} ${String(CHART_RADIUS)} 0 ${String(largeArc)} 1 ${String(end.x)} ${String(end.y)}`,
    "Z",
  ].join(" ");
}

function chartSlices(
  categories: CategoryCount[],
  total: number,
  label: string,
): ChartSlice[] {
  return categories.map((category, index) => {
    const previousCount = categories
      .slice(0, index)
      .reduce((sum, previous) => sum + previous.count, 0);
    const startAngle = (previousCount / total) * 360;
    const endAngle = startAngle + (category.count / total) * 360;

    return {
      category,
      color: CHART_COLORS[index % CHART_COLORS.length],
      startAngle,
      endAngle,
      title: `${category.category}: ${String(category.count)} of ${String(total)} ${label.toLowerCase()} claims (${percentage.format((category.count / total) * 100)}%)`,
    };
  });
}

function DecisionCategoryChart({
  claims,
  decision,
  label,
}: Readonly<{
  claims: ClaimSummary[];
  decision: Decision;
  label: string;
}>) {
  const categories = categoryCounts(claims, decision);
  const total = categories.reduce((sum, category) => sum + category.count, 0);
  const slices = chartSlices(categories, total, label);

  return (
    <article className="decision-chart">
      <h3>{label} claims</h3>
      {total === 0 ? (
        <p>No {label.toLowerCase()} claims.</p>
      ) : (
        <div className="decision-chart-content">
          <svg
            aria-label={`${label} claims by policy wording category`}
            className="decision-pie"
            role="img"
            viewBox="0 0 100 100"
          >
            {slices.map((slice) =>
              categories.length === 1 ? (
                <circle
                  cx={CHART_CENTER}
                  cy={CHART_CENTER}
                  fill={slice.color}
                  key={slice.category.category}
                  r={CHART_RADIUS}
                >
                  <title>{slice.title}</title>
                </circle>
              ) : (
                <path
                  d={slicePath(slice.startAngle, slice.endAngle)}
                  fill={slice.color}
                  key={slice.category.category}
                >
                  <title>{slice.title}</title>
                </path>
              ),
            )}
          </svg>
          <ul className="decision-chart-legend">
            {categories.map((category, index) => (
              <li key={category.category}>
                <span
                  aria-hidden="true"
                  className="decision-chart-swatch"
                  style={{
                    backgroundColor: CHART_COLORS[index % CHART_COLORS.length],
                  }}
                />
                {category.category}: {category.count}
              </li>
            ))}
          </ul>
        </div>
      )}
    </article>
  );
}

export function DecisionCategoryCharts({
  claims,
}: Readonly<{ claims: ClaimSummary[] }>) {
  return (
    <section aria-labelledby="decision-category-heading" className="panel">
      <h2 id="decision-category-heading">
        Decisions by policy wording category
      </h2>
      <div className="decision-charts">
        <DecisionCategoryChart
          claims={claims}
          decision="approve"
          label="Approved"
        />
        <DecisionCategoryChart
          claims={claims}
          decision="decline"
          label="Declined"
        />
        <DecisionCategoryChart
          claims={claims}
          decision="refer"
          label="Referred"
        />
      </div>
    </section>
  );
}
