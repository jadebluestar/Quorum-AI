export type Category = "BUG" | "SECURITY" | "PERFORMANCE" | "QUALITY" | "TEST";
export type Severity = "low" | "medium" | "high" | "critical";

export interface RepositorySummary {
  id: string;
  full_name: string;
  is_active: boolean;
  last_review: {
    review_job_id: string;
    pr_number: number;
    pr_title: string | null;
    status: string;
    completed_at: string | null;
    finding_count: number;
  } | null;
  recent_review_counts: number[];
  acceptance_rate: number | null;
}

export interface PRHistoryEntry {
  review_job_id: string;
  pr_number: number;
  pr_title: string | null;
  status: string;
  completed_at: string | null;
  pr_merged_at: string | null;
  finding_count: number;
  is_hidden: boolean;
}

export interface GithubRepoOption {
  github_repo_id: number;
  owner: string;
  name: string;
  full_name: string;
  private: boolean;
  already_registered: boolean;
}

export interface RegisterRepositoryResponse {
  repository: { id: string; full_name: string; is_active: boolean };
  webhook_created: boolean;
  webhook_error: string | null;
  webhook_warning: string | null;
}

export interface Finding {
  id: string;
  agent_name: string;
  category: Category;
  severity: Severity;
  confidence: number;
  cvss_score: number | null;
  cwe_id: string | null;
  impact_score: number | null;
  file_path: string;
  line_start: number;
  line_end: number;
  title: string;
  description: string;
  suggested_diff: string | null;
  reasoning: string | null;
  status: string;
}

export interface DebateTurn {
  turn?: number;
  speaker?: string;
  content?: string;
  [key: string]: unknown;
}

export type HumanOverrideChoice = "left" | "right" | "merged";

export interface Conflict {
  id: string;
  finding_a_id: string;
  finding_b_id: string;
  winning_agent: string | null;
  confidence: number;
  trade_off_summary: string | null;
  conditions: string | null;
  escalate_to_human: boolean;
  combined_suggestion: string | null;
  debate_log: DebateTurn[] | null;
  human_override_choice: HumanOverrideChoice | null;
  human_override_patch: string | null;
  resolved_by_human_at: string | null;
}

export interface LatencyBreakdown {
  ingest_seconds?: number;
  agent_seconds?: number;
  agents_wall_seconds?: number;
  per_agent_seconds?: Record<string, number>;
  conflict_seconds?: number;
  synthesis_seconds?: number;
  posting_seconds?: number;
  total_seconds?: number;
  conflict_count?: number;
  escalated_conflict_count?: number;
  duplicate_count?: number;
  posted_finding_count?: number;
}

export interface ReviewDetail {
  id: string;
  repository: { id: string; owner: string; name: string; full_name: string };
  pr_number: number;
  pr_title: string | null;
  status: string;
  head_sha: string;
  base_sha: string;
  queue_priority: string | null;
  latency_breakdown: LatencyBreakdown | null;
  raw_diff: string;
  findings: Finding[];
  conflicts: Conflict[];
}

export interface AcceptancePoint {
  date: string;
  accepted: number;
  rejected: number;
  rate: number | null;
}

export interface MergeTimePoint {
  date: string;
  reviewed_avg_hours: number | null;
  not_reviewed_avg_hours: number | null;
}

export interface SeverityCount {
  severity: Severity;
  count: number;
}

export interface CategoryCount {
  category: Category;
  count: number;
}

export interface ConflictTableRow {
  id: string;
  review_job_id: string;
  pr_number: number;
  winning_agent: string | null;
  confidence: number;
  escalate_to_human: boolean;
  trade_off_summary: string | null;
  created_at: string | null;
}

export interface RepositoryAnalytics {
  repository_id: string;
  full_name: string;
  acceptance_over_time: AcceptancePoint[];
  merge_time_over_time: MergeTimePoint[];
  severity_distribution: SeverityCount[];
  top_categories: CategoryCount[];
  conflicts: ConflictTableRow[];
}

export const CATEGORIES: Category[] = ["BUG", "SECURITY", "PERFORMANCE", "QUALITY", "TEST"];
export const SEVERITIES: Severity[] = ["low", "medium", "high", "critical"];

export interface RepositoryPreferencesData {
  full_name: string;
  category_weights: Record<Category, number>;
  severity_thresholds: Record<Category, Severity>;
  preference_summary: string | null;
  updated_at: string | null;
}
