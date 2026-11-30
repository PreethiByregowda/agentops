import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RunDetail, Timeline } from "@/lib/api/types";
import cli from "@/test/recorded/cli-failed-no-events.json";
import revise from "@/test/recorded/revise-awaiting-approval.json";

import { RunExecutionView } from "./RunExecutionView";
import { estimatedDuration, utcTime } from "./TimelineView";

const detail = revise.detail as unknown as RunDetail;
const timeline = revise.timeline as unknown as Timeline;
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe("RunExecutionView (recorded simulated revision run)", () => {
  it("shows the simulated banner, the stage rail above the timeline and the approval gate", () => {
    render(<RunExecutionView initialDetail={detail} initialTimeline={timeline} fetcher={vi.fn()} />);
    expect(screen.getByText("Simulated execution")).toBeInTheDocument();
    expect(screen.getByText(/not Claude output/)).toBeInTheDocument();
    const rail = screen.getByRole("navigation", { name: "Workflow stages" });
    const timelineList = screen.getByRole("list", { name: "Execution timeline" });
    expect(rail.compareDocumentPosition(timelineList) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(rail).getByText("Required: awaiting a human decision")).toBeInTheDocument();
    expect(within(rail).getByText("Locked until a human approves")).toBeInTheDocument();
    // No approval/activation controls in F2.
    expect(screen.queryByRole("button", { name: /approve|reject|activate/i })).not.toBeInTheDocument();
  });

  it("separates agent outputs from activity, and never names a Claude model for scripted calls", () => {
    const { container } = render(<RunExecutionView initialDetail={detail} initialTimeline={timeline} fetcher={vi.fn()} />);
    expect(screen.getAllByRole("region", { name: "Agent output" }).length).toBe(6);
    expect(screen.getByRole("region", { name: "Reviewer · revision 1" })).toBeInTheDocument();
    expect(screen.getAllByText("Scripted model reply").length).toBeGreaterThan(0);
    expect(container.textContent).not.toMatch(/claude-opus|claude-sonnet|claude-haiku/i);
    expect(screen.getAllByText(/\(estimated\)/).length).toBeGreaterThan(0);
  });

  it("expands and collapses activity details", async () => {
    render(<RunExecutionView initialDetail={detail} initialTimeline={timeline} fetcher={vi.fn()} />);
    const user = userEvent.setup();
    const sqlRow = screen.getByText("Ran a read-only SQL query").closest("li")!;
    const toggle = within(sqlRow).getByRole("button", { name: "Show details" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(within(sqlRow).getByText("SQL")).toBeInTheDocument();
    expect(within(sqlRow).getByText("Rows matched")).toBeInTheDocument();
    await user.click(within(sqlRow).getByRole("button", { name: "Hide details" }));
    expect(within(sqlRow).queryByText("Rows matched")).not.toBeInTheDocument();
  });
});

describe("RunExecutionView polling", () => {
  afterEach(() => vi.useRealTimers());

  it("does not poll a terminal run", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn();
    render(<RunExecutionView initialDetail={detail} initialTimeline={timeline} fetcher={fetcher} />);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("polls while running and stops once the run reaches a terminal status", async () => {
    vi.useFakeTimers();
    const running = { ...detail, status: "running", executing: true };
    const fetcher = vi.fn((url: string) => Promise.resolve(url.endsWith("/timeline") ? json(timeline) : json(detail)));
    render(<RunExecutionView initialDetail={running} initialTimeline={timeline} fetcher={fetcher} />);
    expect(screen.getByText("Live updates on")).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(fetcher.mock.calls.map((c) => c[0]).sort()).toEqual([`/api/runs/${detail.run_id}`, `/api/runs/${detail.run_id}/timeline`]);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(fetcher).toHaveBeenCalledTimes(2); // stopped: the refreshed run is awaiting_approval
    expect(screen.queryByText("Live updates on")).not.toBeInTheDocument();
  });

  it("keeps the last state and shows a reconnecting notice when polling fails", async () => {
    vi.useFakeTimers();
    const running = { ...detail, status: "running", executing: true };
    const fetcher = vi.fn(() => Promise.resolve(json({ error: "api_unreachable" }, 502)));
    render(<RunExecutionView initialDetail={running} initialTimeline={timeline} fetcher={fetcher} />);
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(screen.getByText("Reconnecting")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Execution timeline" })).toBeInTheDocument();
  });
});

describe("RunExecutionView incomplete history", () => {
  it("explains a run with no recorded activity instead of inventing events", () => {
    render(<RunExecutionView initialDetail={cli.detail as unknown as RunDetail} initialTimeline={cli.timeline as unknown as Timeline} fetcher={vi.fn()} />);
    expect(screen.getByText("No recorded activity")).toBeInTheDocument();
    expect(screen.getByText(/Missing history is never reconstructed/)).toBeInTheDocument();
    expect(screen.getByText("Execution mode not recorded")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("credit balance is too low");
  });
});

describe("time helpers", () => {
  it("formats deterministic UTC times and estimated durations", () => {
    expect(utcTime("2026-11-30T19:24:08.115Z")).toBe("19:24:08 UTC");
    expect(utcTime(null)).toBe("—");
    expect(estimatedDuration("2026-11-30T19:24:08.000Z", "2026-11-30T19:24:09.500Z")).toBe("≈ 1.5 s");
    expect(estimatedDuration("2026-11-30T19:24:08.000Z", "2026-11-30T19:24:08.250Z")).toBe("≈ 250 ms");
    expect(estimatedDuration(null, "x")).toBeNull();
  });
});
