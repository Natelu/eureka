export interface Page<T> {
  items: T[];
  limit: number;
  offset: number;
}

export interface EventRow {
  classification?: string;
  task_id?: string;
  failure?: import('./diagnosis').Failure;
  event_id?: string;
  parent_event_id?: string | null;
  trace_id?: string;
  kind: string;
  name: string;
  outcome: string;
  created_at: string;
  duration_ms?: number | null;
  details?: Record<string, unknown>;
}

export interface Overview {
  business: Record<string, number>;
  requests: number;
  active_users: number;
  failed_requests: number;
  p95_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  unknown_token_attempts: number;
  last_event_at: string | null;
  last_collector_at?: string | null;
  dropped_events?: number | null;
  recent: EventRow[];
}

export interface ToolRow {
  name: string;
  calls: number;
  successes: number;
  failures: number;
  verified_writes?: number | null;
  active_users: number | null;
  p95_ms: number | null;
}

export interface UserRow {
  user_key: string;
  display_name?: string;
  requests: number;
  failed_requests: number;
  input_tokens: number | null;
  output_tokens: number | null;
  last_seen: string | null;
}

export interface Trace {
  trace_id: string;
  events: EventRow[];
  truncated?: boolean;
}

export interface EvalRun {
  run_id: string;
  suite: string;
  baseline: string;
  candidate: string;
  created_at: string;
  summary: Record<string, unknown>;
}
export interface EvalAttempt {
  score: 0 | 1 | null;
  status: string;
  duration_ms: number;
  checks: { id: string; passed: boolean }[];
}
export interface EvalSide {
  score: 0 | 1 | null;
  status: string;
  attempts: EvalAttempt[];
}
export interface EvalCase {
  id: string;
  title: string;
  critical: boolean;
  delta: string;
  baseline: EvalSide;
  candidate: EvalSide;
}
export interface EvalDetail extends EvalRun {
  cases: EvalCase[];
}
