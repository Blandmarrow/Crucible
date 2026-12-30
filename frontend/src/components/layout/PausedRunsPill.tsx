import { useEffect, useMemo } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { datasetsApi } from "../../api/datasets";
import type { Run } from "../../api/runs";
import { usePopover } from "../../hooks/usePopover";
import { handlePopoverArrowKeys } from "./topBarConstants";

export default function PausedRunsPill({
  pausedRuns,
  onOpenRun,
}: {
  pausedRuns: Run[];
  onOpenRun: (run: Run) => void;
}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const distinctDatasetCount = useMemo(
    () => new Set(pausedRuns.map((r) => r.dataset_id)).size,
    [pausedRuns],
  );
  const isMultiDataset = pausedRuns.length > 1 && distinctDatasetCount > 1;

  const { data: datasets = [] } = useQuery({
    queryKey: ["datasets"],
    queryFn: datasetsApi.list,
    staleTime: 30_000,
    enabled: isMultiDataset,
  });

  const datasetNameById = useMemo(
    () => new Map(datasets.map((ds) => [ds.id, ds.name])),
    [datasets],
  );

  useEffect(() => {
    if (!isMultiDataset && open) setOpen(false);
  }, [isMultiDataset, open, setOpen]);

  if (pausedRuns.length === 0) return null;

  if (!isMultiDataset) {
    return (
      <Link
        to={`/datasets/${pausedRuns[0].dataset_id}/runs?tab=comfy`}
        className="badge dot warn"
        data-testid="topbar-paused-runs"
        style={{ textDecoration: "none" }}
        title={`Paused: ${pausedRuns.map((r) => r.name).join(", ")}. Open the Runs page to resume or cancel.`}
      >
        {pausedRuns.length === 1 ? "Run paused" : `${pausedRuns.length} runs paused`}
      </Link>
    );
  }

  return (
    <div ref={anchorRef} style={{ position: "relative" }}>
      <button
        ref={triggerRef}
        type="button"
        className="badge dot warn"
        data-testid="topbar-paused-runs"
        aria-expanded={open}
        aria-haspopup="dialog"
        style={{ cursor: "pointer" }}
        title={`Paused runs across ${distinctDatasetCount} datasets. Click to choose one to open.`}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (open && e.key === "ArrowDown") {
            e.preventDefault();
            e.stopPropagation();
            anchorRef.current?.querySelector<HTMLElement>(".sidebar-switcher-item")?.focus();
          }
        }}
      >
        {pausedRuns.length} runs paused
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
          aria-label="Paused runs"
          className="sidebar-switcher-popover"
          data-testid="topbar-paused-runs-popover"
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
            Paused runs ({pausedRuns.length})
          </div>
          {pausedRuns.map((run) => {
            const dsName = datasetNameById.get(run.dataset_id) || run.dataset_id.slice(0, 8);
            return (
              <button
                key={run.id}
                type="button"
                className="sidebar-switcher-item"
                style={{ flexDirection: "column", alignItems: "stretch", gap: 2, padding: "7px 9px" }}
                onClick={() => {
                  setOpen(false);
                  onOpenRun(run);
                }}
              >
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 600,
                    color: "var(--fg)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {dsName}
                </span>
                <span
                  style={{
                    fontSize: 11.5,
                    color: "var(--fg-mute)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {run.name || "Automated run"}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
