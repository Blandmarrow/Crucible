import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import type { AnalystPlan } from "../../api/plans";

// How long a restart may take before the overlay offers a manual way out. The
// server is still polled after this — it only changes what the overlay says.
export const RESTART_SLOW_MS = 25_000;

export const PAGE_LABELS: Record<string, string> = {
  gallery: "Gallery",
  captioning: "Captioning",
  quality: "Score images",
  stats: "Stats",
  health: "Health",
  export: "Export",
  image: "Image detail",
  video: "Video",
  comfy: "ComfyUI",
  chat: "Analyst",
  "bulk-edit": "Bulk Edit",
  consolidate: "Consolidate Tags",
  versions: "Versions",
  runs: "Runs",
  training: "Training",
};

export const PAUSED_PLAN_STATUSES = new Set([
  "paused",
  "awaiting_calibration",
  "paused_budget",
  "paused_error",
]);

export function planPauseReasonShort(plan: AnalystPlan): string {
  if (plan.status === "awaiting_calibration") return "calibration";
  if (plan.status === "paused_budget") return "budget";
  if (plan.status === "paused_error") return "error";
  const reason = (plan.pause_reason ?? "").toLowerCase();
  if (reason.includes("audit")) return "audit";
  if (reason.includes("calibration")) return "calibration";
  if (reason.includes("budget")) return "budget";
  const curStep = plan.steps[plan.current_step_index];
  if (curStep?.kind === "visual_audit") return "audit";
  return "paused";
}

export function handlePopoverArrowKeys(e: ReactKeyboardEvent<HTMLElement>) {
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
  const items = Array.from(
    e.currentTarget.querySelectorAll<HTMLElement>(".sidebar-switcher-item"),
  );
  if (items.length === 0) return;
  const active = document.activeElement as HTMLElement | null;
  const idx = active ? items.indexOf(active) : -1;
  e.preventDefault();
  e.stopPropagation();
  let next = 0;
  if (e.key === "ArrowDown") next = idx >= 0 ? (idx + 1) % items.length : 0;
  else if (e.key === "ArrowUp") next = idx >= 0 ? (idx - 1 + items.length) % items.length : items.length - 1;
  else if (e.key === "End") next = items.length - 1;
  items[next]?.focus();
}
