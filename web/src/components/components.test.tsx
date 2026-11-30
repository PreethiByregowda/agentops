import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { CreateWorkflowState, SignInState } from "@/app/actions";
import { configFixture, runFixture } from "@/test/fixtures";

import { NewWorkflowForm } from "./NewWorkflowForm";
import { RunsPanel, WORKFLOW_CREATED_EVENT } from "./RunsPanel";
import { RunsTable, stageLabel } from "./RunsTable";
import { SignInForm } from "./SignInForm";
import { ModeBadge, StatusBadge } from "./badges";

const okResponse = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

describe("badges", () => {
  it("labels every execution mode, explaining that simulated output is not Claude", () => {
    render(<><ModeBadge mode="simulated" /><ModeBadge mode="live" /><ModeBadge mode="unknown" /></>);
    expect(screen.getByText("Simulated")).toHaveAttribute("title", expect.stringMatching(/Not Claude output/));
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.getByText("Unknown mode")).toHaveAttribute("title", expect.stringMatching(/outside the API/));
  });

  it("renders unrecognised statuses as plain text", () => {
    render(<StatusBadge status="paused_for_maintenance" />);
    expect(screen.getByText("paused_for_maintenance")).toBeInTheDocument();
  });
});

describe("RunsTable", () => {
  it("qualifies synthetic and unverified costs and labels stages", () => {
    render(<RunsTable now={null} runs={[
      runFixture({ run_id: "a".repeat(36), execution_mode: "simulated", billed_usd: 0.05 }),
      runFixture({ run_id: "b".repeat(36), execution_mode: "live", simulated: false, billed_usd: 0.31 }),
      runFixture({ run_id: "c".repeat(36), execution_mode: "unknown", simulated: false, billed_usd: 0 }),
    ]} />);
    const rows = screen.getAllByRole("row").slice(1);
    expect(within(rows[0]).getByText("synthetic")).toBeInTheDocument();
    expect(within(rows[1]).queryByText("synthetic")).not.toBeInTheDocument();
    expect(within(rows[2]).getByText("unverified")).toBeInTheDocument();
    expect(stageLabel("campaign.r1")).toBe("Campaign agent (revision 1)");
    expect(stageLabel(null)).toBe("—");
  });

  it("shows deterministic UTC time before mount and relative time after", () => {
    const { rerender } = render(<RunsTable now={null} runs={[runFixture()]} />);
    expect(screen.getByText("2026-11-30 12:00 UTC")).toBeInTheDocument();
    rerender(<RunsTable now={new Date("2026-11-30T12:10:00Z")} runs={[runFixture()]} />);
    expect(screen.getByText("10 min ago")).toBeInTheDocument();
  });
});

describe("RunsPanel", () => {
  afterEach(() => vi.useRealTimers());

  it("shows an empty state", () => {
    render(<RunsPanel initialRuns={[]} initialError={null} fetchRuns={vi.fn()} />);
    expect(screen.getByText("No workflows yet")).toBeInTheDocument();
  });

  it("shows an error state when nothing could be loaded", () => {
    render(<RunsPanel initialRuns={null} initialError="Can't reach the AgentOps API." fetchRuns={vi.fn()} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Can't reach the AgentOps API.");
  });

  it("refreshes on demand and keeps the last data with a warning if a refresh fails", async () => {
    const fetchRuns = vi.fn()
      .mockResolvedValueOnce(okResponse([runFixture({ goal: "Fresh goal", status: "activated" })]))
      .mockResolvedValueOnce(new Response("{}", { status: 502 }));
    render(<RunsPanel initialRuns={[runFixture({ goal: "Old goal", status: "activated" })]} initialError={null} fetchRuns={fetchRuns} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("Fresh goal")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("Showing the last loaded data")).toBeInTheDocument();
    expect(screen.getByText("Fresh goal")).toBeInTheDocument();
  });

  it("polls only while a workflow is active", async () => {
    vi.useFakeTimers();
    const idle = vi.fn();
    render(<RunsPanel initialRuns={[runFixture({ status: "awaiting_approval" })]} initialError={null} fetchRuns={idle} />);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(idle).not.toHaveBeenCalled();

    const active = vi.fn().mockResolvedValue(okResponse([runFixture({ status: "awaiting_approval" })]));
    render(<RunsPanel initialRuns={[runFixture({ status: "running" })]} initialError={null} fetchRuns={active} />);
    await act(() => vi.advanceTimersByTimeAsync(3_100));
    expect(active).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(active).toHaveBeenCalledTimes(1); // stopped once nothing was active
  });

  it("refreshes immediately when a workflow is created", async () => {
    const fetchRuns = vi.fn().mockResolvedValue(okResponse([runFixture({ goal: "Just created", status: "activated" })]));
    render(<RunsPanel initialRuns={[]} initialError={null} fetchRuns={fetchRuns} />);
    act(() => { window.dispatchEvent(new Event(WORKFLOW_CREATED_EVENT)); });
    expect(await screen.findByText("Just created")).toBeInTheDocument();
  });
});

describe("NewWorkflowForm", () => {
  it("disables live mode when the server has it off and shows the fixed demo objective", () => {
    render(<NewWorkflowForm config={configFixture({ live_enabled: false })} action={vi.fn()} />);
    expect(screen.getByRole("radio", { name: /Live/ })).toBeDisabled();
    expect(screen.getByText("Disabled on this server.")).toBeInTheDocument();
    const goal = screen.getByLabelText("Business objective");
    expect(goal).toHaveAttribute("readonly");
    expect(goal).toHaveValue("Demo goal for tests");
    expect(goal).not.toHaveAttribute("name"); // the simulated goal is never submitted
  });

  it("submits a simulated workflow, then announces it and labels it as scripted", async () => {
    let submitted: FormData | null = null;
    const action = vi.fn(async (_p: CreateWorkflowState, form: FormData): Promise<CreateWorkflowState> => {
      submitted = form;
      return { status: "created", run: { run_id: "12345678-aaaa", execution_mode: "simulated", status: "queued" } };
    });
    const created = vi.fn();
    window.addEventListener(WORKFLOW_CREATED_EVENT, created);
    render(<NewWorkflowForm config={configFixture()} action={action} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /Revise scenario/ }));
    await user.click(screen.getByRole("button", { name: "Run simulated workflow" }));
    expect(await screen.findByText("Workflow created")).toBeInTheDocument();
    expect(screen.getByText(/Outputs are fixtures, not Claude responses/)).toBeInTheDocument();
    expect(submitted!.get("mode")).toBe("simulated");
    expect(submitted!.get("scenario")).toBe("revise");
    expect(submitted!.get("goal")).toBeNull();
    expect(created).toHaveBeenCalledTimes(1);
    // The choice survives React's post-action form reset (controlled input).
    expect(screen.getByRole("radio", { name: /Revise scenario/ })).toBeChecked();
    window.removeEventListener(WORKFLOW_CREATED_EVENT, created);
  });

  it("lets live mode take a custom objective when enabled, and shows errors with retry hints", async () => {
    const action = vi.fn(async (): Promise<CreateWorkflowState> =>
      ({ status: "error", message: "daily live budget cap $5.00 reached", retryAfter: 30 }));
    render(<NewWorkflowForm config={configFixture({ live_enabled: true })} action={action} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /Live/ }));
    await user.type(screen.getByLabelText("Business objective"), "Win back churners");
    expect(screen.getByText("17/2000")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Run live workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("daily live budget cap $5.00 reached Retry in about 30s.");
    // After the post-action reset the user keeps their mode and their text.
    expect(screen.getByRole("radio", { name: /Live/ })).toBeChecked();
    expect(screen.getByLabelText("Business objective")).toHaveValue("Win back churners");
  });
});

describe("SignInForm", () => {
  it("uses a password field and shows sign-in errors", async () => {
    const action = vi.fn(async (): Promise<SignInState> => ({ error: "That access code isn't valid." }));
    render(<SignInForm action={action} />);
    const input = screen.getByLabelText("Access code");
    expect(input).toHaveAttribute("type", "password");
    const user = userEvent.setup();
    await user.type(input, "nope");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That access code isn't valid.");
  });

  it("explains when sign-in is unavailable", () => {
    render(<SignInForm action={vi.fn()} disabledReason="Set AGENTOPS_SESSION_SECRET." />);
    expect(screen.queryByLabelText("Access code")).not.toBeInTheDocument();
    expect(screen.getByText("Set AGENTOPS_SESSION_SECRET.")).toBeInTheDocument();
  });
});
