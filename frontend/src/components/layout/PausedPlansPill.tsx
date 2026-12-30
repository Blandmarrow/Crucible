import { useEffect, useMemo } from "react";
import { Link } from "react-router";
import { ChevronDown } from "lucide-react";
import type { AnalystPlan } from "../../api/plans";
import { usePopover } from "../../hooks/usePopover";
import { handlePopoverArrowKeys, planPauseReasonShort } from "./topBarConstants";

export default function PausedPlansPill({
  pausedPlans,
  onOpenPlan,
}: {
  pausedPlans: AnalystPlan[];
  onOpenPlan: (plan: AnalystPlan) => void;
}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const distinctDatasetCount = useMemo(
    () => new Set(pausedPlans.map((p) => p.dataset_id)).size,
    [pausedPlans],
  );
  const isMultiDataset = pausedPlans.length > 1 && distinctDatasetCount > 1;

  useEffect(() => {
    if (!isMultiDataset && open) setOpen(false);
  }, [isMultiDataset, open, setOpen]);

  if (pausedPlans.length === 0) return null;

  if (pausedPlans.length === 1) {
    const plan = pausedPlans[0];
    return (
      <button
        type="button"
        className="badge dot warn"
        data-testid="topbar-paused-plans"
        onClick={() => onOpenPlan(plan)}
        style={{ cursor: "pointer" }}
        title={`Paused plan: ${plan.title || "Analyst plan"}. Click to review or resume in Analyst chat.`}
      >
        Plan paused · {planPauseReasonShort(plan)}
      </button>
    );
  }

  if (!isMultiDataset) {
    const dsId = pausedPlans[0].dataset_id;
    const dsName = pausedPlans.find((p) => p.dataset_name)?.dataset_name || dsId.slice(0, 8);
    return (
      <Link
        to={`/datasets/${dsId}/runs?tab=plans`}
        className="badge dot warn"
        data-testid="topbar-paused-plans"
        style={{ textDecoration: "none" }}
        title={`Paused plans in ${dsName}: ${pausedPlans.map((p) => p.title || "Analyst plan").join(", ")}. Open Runs → Analyst Plans.`}
      >
        {pausedPlans.length} plans paused
      </Link>
    );
  }

  return (
    <div ref={anchorRef} style={{ position: "relative" }}>
      <button
        ref={triggerRef}
        type="button"
        className="badge dot warn"
        data-testid="topbar-paused-plans"
        aria-expanded={open}
        aria-haspopup="dialog"
        style={{ cursor: "pointer" }}
        title={`Paused plans across ${distinctDatasetCount} datasets. Click to choose one to review or resume.`}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (open && e.key === "ArrowDown") {
            e.preventDefault();
            e.stopPropagation();
            anchorRef.current?.querySelector<HTMLElement>(".sidebar-switcher-item")?.focus();
          }
        }}
      >
        {pausedPlans.length} plans paused
        <ChevronDown
          size={11}
          aria-hidden="true"
          style={{
            flexShrink: 0,
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform .15s",
          }}
        />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Paused analyst plans"
          className="sidebar-switcher-popover"
          data-testid="topbar-paused-plans-popover"
          style={{
            position: "absolute",
            left: "auto",
            right: 0,
            top: "calc(100% + 4px)",
            zIndex: 60,
            minWidth: 260,
            maxWidth: 340,
          }}
          onKeyDown={handlePopoverArrowKeys}
        >
          <div
            style={{
              padding: "4px 8px 6px",
              fontSize: 10.5,
              fontWeight: 600,
              letterSpacing: ".04em",
              textTransform: "uppercase",
              color: "var(--fg-dim)",
              borderBottom: "1px solid var(--line)",
              marginBottom: 2,
            }}
          >
            Paused plans ({pausedPlans.length})
          </div>
          {pausedPlans.map((plan) => (
            <button
              key={plan.id}
              type="button"
              className="sidebar-switcher-item"
              style={{ flexDirection: "column", alignItems: "stretch", gap: 2, padding: "7px 9px" }}
              onClick={() => {
                setOpen(false);
                onOpenPlan(plan);
              }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 600,
                    color: "var(--fg)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    minWidth: 0,
                  }}
                >
                  {plan.dataset_name || plan.dataset_id.slice(0, 8)}
                </span>
                <span className="badge warn" style={{ fontSize: 10, padding: "1px 6px", flexShrink: 0 }}>
                  {planPauseReasonShort(plan)}
                </span>
              </div>
              <span
                style={{
                  fontSize: 11.5,
                  color: "var(--fg-mute)",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
              >
                {plan.title || "Analyst plan"}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
