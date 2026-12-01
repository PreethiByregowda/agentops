// Types generated from the FastAPI OpenAPI snapshot (npm run gen:api). Do not hand-edit schema.d.ts.
import type { components } from "./schema";

type Schemas = components["schemas"];

export type PublicConfig = Schemas["PublicConfig"];
export type RunSummary = Schemas["RunSummary"];
export type CreateRunRequest = Schemas["CreateRunRequest"];
export type CreatedRun = Schemas["CreatedRun"];
export type RunDetail = Schemas["RunDetail"];
export type Timeline = Schemas["Timeline"];
export type TimelineItem = Schemas["TimelineItem"];
export type InFlightCall = Schemas["InFlightCall"];
export type Decision = Schemas["Decision"];
export type Sync = Schemas["Sync"];
export type ActivationAttempt = Schemas["ActivationAttempt"];
export type ApproveRequest = Schemas["ApproveRequest"];
export type RejectRequest = Schemas["RejectRequest"];
export type ExecutionMode = RunSummary["execution_mode"];
export type Scenario = NonNullable<CreateRunRequest["scenario"]>;

export const SCENARIOS: readonly Scenario[] = ["approve", "policy_block", "revise"] as const;
