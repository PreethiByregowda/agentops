import { SCENARIOS, type CreateRunRequest, type Scenario } from "@/lib/api/types";

export const MAX_GOAL_CHARS = 2000;

export type ParsedWorkflow = { ok: true; body: CreateRunRequest } | { ok: false; message: string };

/**
 * Validate the "new workflow" form and build an allowlisted request body. Only the fields the
 * API accepts are ever forwarded; anything else in the form is ignored.
 */
export function parseWorkflowForm(form: FormData): ParsedWorkflow {
  const mode = form.get("mode");
  if (mode === "simulated") {
    const scenario = (form.get("scenario") ?? "approve") as string;
    if (!SCENARIOS.includes(scenario as Scenario)) {
      return { ok: false, message: "Choose one of the listed simulation scenarios." };
    }
    return { ok: true, body: { mode: "simulated", scenario: scenario as Scenario } };
  }
  if (mode === "live") {
    const goal = String(form.get("goal") ?? "").trim();
    if (!goal) return { ok: false, message: "Describe the business objective for a live workflow." };
    if (goal.length > MAX_GOAL_CHARS) {
      return { ok: false, message: `The objective must be at most ${MAX_GOAL_CHARS} characters.` };
    }
    return { ok: true, body: { mode: "live", goal } };
  }
  return { ok: false, message: "Choose an execution mode." };
}
