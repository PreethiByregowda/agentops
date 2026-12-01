import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { DecisionActionState } from "@/app/run-actions";
import type { RunDetail } from "@/lib/api/types";
import activated from "@/test/recorded/approve-activated.json";
import revise from "@/test/recorded/revise-awaiting-approval.json";

import { GovernancePanel, type GovernanceActions } from "./GovernancePanel";

const awaiting = revise.detail as unknown as RunDetail;
const done = activated.detail as unknown as RunDetail;
const approved: RunDetail = {
  ...awaiting, status: "approved",
  approval: { decision: "approved", decided_by: "access:tester", note: null, decided_at: "2026-11-30T20:00:00Z",
    content_hash_prefix: awaiting.content_hash!.slice(0, 12), matches_current_content: true },
  decisions: [{ decision: "approved", decided_by: "access:tester", note: null, decided_at: "2026-11-30T20:00:00Z",
    content_hash_prefix: awaiting.content_hash!.slice(0, 12), matches_current_content: true, state: "current" }],
};

function actions(overrides: Partial<GovernanceActions> = {}): GovernanceActions {
  const ok = vi.fn(async (): Promise<DecisionActionState> => ({ status: "done", message: "ok", run: awaiting }));
  return { approve: ok, reject: ok, activate: ok, ...overrides };
}
function panel(detail: RunDetail, a: GovernanceActions | null = actions(), onRunUpdated = vi.fn()) {
  return render(<GovernancePanel detail={detail} principal={a ? "access:tester" : null} actions={a} onRunUpdated={onRunUpdated} />);
}

describe("policy review", () => {
  it("lists each rule with its result", () => {
    panel(awaiting);
    expect(screen.getByText("Passed the policy gate")).toBeInTheDocument();
    const rules = screen.getByRole("list", { name: "Policy rules" });
    expect(within(rules).getByText(/Marketing consent/)).toHaveTextContent("pass");
    expect(within(rules).getByText(/Unsubscribes excluded \(email\)/)).toHaveTextContent("pass");
  });

  it("shows violations when the gate blocked the run, with no decision forms", () => {
    const blocked: RunDetail = { ...awaiting, status: "blocked",
      policy: { ...awaiting.policy!, members_without_marketing_opt_in: 12, violations: ["12 audience members lack marketing consent"] } };
    panel(blocked);
    expect(screen.getByText("Blocked by the policy gate")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Violations" })).getByText(/lack marketing consent/)).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.getByText(/stopped before reaching approval/)).toBeInTheDocument();
    expect(screen.getByText("Not available: the run stopped before approval.")).toBeInTheDocument();
    expect(screen.queryByText("Locked until a human approves.")).not.toBeInTheDocument();
  });
});

describe("human approval", () => {
  it("approves exactly the reviewed content and reports the updated run", async () => {
    const approve = vi.fn(async (_p: DecisionActionState, f: FormData): Promise<DecisionActionState> => {
      expect(f.get("expected_content_hash")).toBe(awaiting.content_hash);
      expect(f.get("run_id")).toBe(awaiting.run_id);
      expect(f.get("note")).toBe("Looks right");
      return { status: "done", message: "Approved. Activation is now available.", run: approved };
    });
    const onRunUpdated = vi.fn();
    panel(awaiting, actions({ approve }), onRunUpdated);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Note (optional)"), "Looks right");
    await user.click(screen.getByRole("button", { name: "Approve as access:tester" }));
    expect(await screen.findByText("Approved. Activation is now available.")).toBeInTheDocument();
    expect(approve).toHaveBeenCalledTimes(1);
    expect(onRunUpdated).toHaveBeenCalledWith(approved);
  });

  it("requires a reason before rejecting and keeps it on error", async () => {
    const reject = vi.fn(async (): Promise<DecisionActionState> =>
      ({ status: "error", message: "Run is approved, not awaiting_approval", run: null, retryAfter: null }));
    panel(awaiting, actions({ reject }));
    const button = screen.getByRole("button", { name: "Reject" });
    expect(button).toBeDisabled();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Reason for rejecting (required)"), "Wrong segment");
    expect(button).toBeEnabled();
    await user.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("Run is approved, not awaiting_approval");
    expect(screen.getByLabelText("Reason for rejecting (required)")).toHaveValue("Wrong segment");
  });

  it("is read-only when signed out", () => {
    panel(awaiting, null);
    expect(screen.getByRole("link", { name: "Sign in on the dashboard" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve|Reject/ })).not.toBeInTheDocument();
  });

  it("shows the full decision history, including invalidated approvals", () => {
    const history: RunDetail = { ...done, decisions: [
      { ...done.decisions[0], state: "invalidated", matches_current_content: false, note: "first look" },
      { ...done.decisions[0], decided_by: "access:reviewer-2", state: "current", note: "re-reviewed" },
    ] };
    panel(history);
    const items = within(screen.getByRole("list", { name: "Decision history" })).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("access:reviewer-2");
    expect(items[0]).toHaveTextContent("In force");
    expect(items[1]).toHaveTextContent("Invalidated: content changed");
  });
});

describe("activation", () => {
  it("needs an explicit confirmation naming the count, audience and mock destination", async () => {
    const activate = vi.fn(async (_p: DecisionActionState, f: FormData): Promise<DecisionActionState> => {
      expect([...f.keys()]).toEqual(["run_id"]);
      return { status: "done", message: "Activated. The audience was synced to mock_crm.", run: done };
    });
    panel(approved, actions({ activate }));
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Activate…" }));
    const confirm = screen.getByRole("form", { name: "Confirm activation" });
    const size = approved.audience!.size.toLocaleString("en-US");
    expect(confirm).toHaveTextContent(`Sync ${size} customers (${approved.audience!.name}) to mock_crm.`);
    expect(confirm).toHaveTextContent("No external system will be contacted.");
    expect(activate).not.toHaveBeenCalled();
    await user.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: "Confirm activation" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Activate…" }));
    await user.click(screen.getByRole("button", { name: "Confirm activation" }));
    expect(await screen.findByText("Activated. The audience was synced to mock_crm.")).toBeInTheDocument();
    expect(activate).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("form", { name: "Confirm activation" })).not.toBeInTheDocument();
  });

  it("is never offered without an approval matching the current content", () => {
    for (const detail of [
      awaiting,
      { ...approved, approval: { ...approved.approval!, matches_current_content: false } },
      { ...awaiting, status: "rejected" },
    ] as RunDetail[]) {
      const { unmount } = panel(detail);
      expect(screen.queryByRole("button", { name: "Activate…" })).not.toBeInTheDocument();
      unmount();
    }
  });

  it("shows actual sync results, activator and attempts", () => {
    const withAudit: RunDetail = { ...done,
      syncs: [{ ...done.syncs[0], activated_by: "access:tester" }], sync: { ...done.syncs[0], activated_by: "access:tester" },
      activation_attempts: [
        { attempted_by: "access:tester", outcome: "failed", reason: "OperationalError", attempted_at: "2026-11-30T20:01:00Z" },
        { attempted_by: "access:tester", outcome: "succeeded", reason: null, attempted_at: "2026-11-30T20:02:00Z" },
      ] };
    panel(withAudit);
    const result = screen.getByRole("region", { name: "Sync result" });
    expect(result).toHaveTextContent(`Added${done.syncs[0].added.toLocaleString("en-US")}`);
    expect(result).toHaveTextContent("by access:tester");
    const attempts = within(screen.getByRole("list", { name: "Activation attempts" })).getAllByRole("listitem");
    expect(attempts[0]).toHaveTextContent("succeeded");
    expect(attempts[1]).toHaveTextContent("failed");
    expect(attempts[1]).toHaveTextContent("OperationalError");
    expect(screen.queryByRole("button", { name: "Activate…" })).not.toBeInTheDocument();
  });
});
