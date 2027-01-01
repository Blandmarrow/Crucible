import type { ReactNode } from "react";
import { X } from "lucide-react";
import { useModalBehavior } from "../../hooks/useModalBehavior";

export interface ChartExpandModalProps {
  activeTab: "loss" | "clip";
  onSelectTab: (tab: "loss" | "clip") => void;
  runAName: string | null;
  runBName: string | null;
  onClose: () => void;
  children: ReactNode;
}

export default function ChartExpandModal({
  activeTab,
  onSelectTab,
  runAName,
  runBName,
  onClose,
  children,
}: ChartExpandModalProps) {
  const title =
    activeTab === "loss" ? "Loss Curve Comparison" : "CLIP Trajectory";
  const { overlayProps, panelProps } = useModalBehavior({
    onClose,
    label: `${title} — expanded`,
    closeOnBackdrop: true,
  });

  return (
    <div className="dialog-bg" {...overlayProps}>
      <div
        className="dialog training-chart-modal"
        data-testid="training-chart-expand-modal"
        data-allow-training-autosync="true"
        {...panelProps}
      >
        <div className="training-chart-modal-header flex items-center justify-between flex-wrap gap-2.5 mb-2.5">
          <div className="row-flex gap-2.5 flex-wrap">
            <h3 className="m-0">{title}</h3>
            <div
              className="seg training-seg-sm"
              role="tablist"
              aria-label="Training chart mode"
              data-testid="training-chart-tabs"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "loss"}
                data-testid="training-chart-tab-loss"
                onClick={() => onSelectTab("loss")}
              >
                Loss
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "clip"}
                data-testid="training-chart-tab-clip"
                onClick={() => onSelectTab("clip")}
              >
                CLIP Trajectory
              </button>
            </div>
          </div>

          <div className="row-flex gap-2 flex-wrap">
            <div className="row-flex gap-1.5">
              <span className="badge accent-fill">A</span>
              <span
                className="mono text-[11.5px] text-fg max-w-[180px] truncate"
                title={runAName ?? undefined}
              >
                {runAName ?? "—"}
              </span>
              <span className="text-fg-dim text-[11px]">vs</span>
              <span className="badge training-badge-b">B</span>
              <span
                className="mono text-[11.5px] text-fg max-w-[180px] truncate"
                title={runBName ?? undefined}
              >
                {runBName ?? "—"}
              </span>
            </div>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close expanded chart"
              title="Close (Esc)"
              data-testid="training-chart-modal-close"
              onClick={onClose}
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div
          className="training-chart-modal-body"
          data-testid="training-chart-modal-body"
        >
          {children}
        </div>
      </div>
    </div>
  );
}
