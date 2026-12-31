import { useMemo } from "react";
import { ChevronDown, ChevronRight, RefreshCw, Search } from "lucide-react";
import type { TrainingRunDetail, TrainingRunStatus, TrainingRunSummary } from "../../types/training";
import {
  matchesTrainingRunQuery,
  runModelLabel,
  runNeedsClipCheck,
} from "../../utils/trainingSummary";
import TrainingRunCard from "./TrainingRunCard";
import TrainingRunsTable from "./TrainingRunsTable";

export type TrainingStatusFilter = "all" | TrainingRunStatus | "memorized" | "unchecked";
export type TrainingRunsViewMode = "cards" | "table";

export interface TrainingRunsPanelProps {
  runs: TrainingRunSummary[];
  detailById: Record<string, TrainingRunDetail | undefined>;
  compareAId: string | null;
  compareBId: string | null;
  open: boolean;
  onToggleOpen: () => void;
  viewMode: TrainingRunsViewMode;
  onViewModeChange: (v: TrainingRunsViewMode) => void;
  search: string;
  onSearchChange: (v: string) => void;
  modelFilter: string;
  onModelFilterChange: (v: string) => void;
  statusFilter: TrainingStatusFilter;
  onStatusFilterChange: (v: TrainingStatusFilter) => void;
  syncingRunId: string | null;
  autoSyncEnabled: boolean;
  canAutoSync: boolean;
  onToggleAutoSync: () => void;
  onSelectCompare: (slot: "A" | "B", runId: string) => void;
  onJumpToCheckpoint: (runId: string, step: number) => void;
  onSaveNotes: (runId: string, notes: string) => Promise<boolean>;
  onSyncRun: (runId: string) => void;
  onOpenRawConfig: (runId: string) => void;
  onOpenClipCheck: (runId: string) => void;
  onOpenEdit: (runId: string) => void;
  onOpenDelete: (runId: string) => void;
}

const STATUS_OPTIONS: Array<[TrainingStatusFilter, string]> = [
  ["all", "All statuses"], ["running", "Running"], ["completed", "Completed"], ["stopped", "Stopped"],
  ["failed", "Failed"], ["notes_only", "Notes only"], ["memorized", "Memorized"], ["unchecked", "Needs CLIP check"],
];

export default function TrainingRunsPanel(props: TrainingRunsPanelProps) {
  const models = useMemo(
    () => [...new Set(props.runs.map(runModelLabel).filter(Boolean))].sort((a, b) => a.localeCompare(b)),
    [props.runs],
  );

  const effectiveModelFilter =
    props.modelFilter !== "all" && models.includes(props.modelFilter)
      ? props.modelFilter
      : "all";

  const filteredRuns = useMemo(() => {
    const q = props.search.trim().toLowerCase();
    return props.runs.filter((r) => {
      if (effectiveModelFilter !== "all" && runModelLabel(r) !== effectiveModelFilter) return false;
      if (props.statusFilter === "memorized") return r.memorization_flagged_count > 0 && matchesTrainingRunQuery(r, q);
      if (props.statusFilter === "unchecked") return runNeedsClipCheck(r) && matchesTrainingRunQuery(r, q);
      return (props.statusFilter === "all" || r.status === props.statusFilter) && matchesTrainingRunQuery(r, q);
    });
  }, [props.runs, props.search, effectiveModelFilter, props.statusFilter]);

  const resetFilters = () => {
    props.onSearchChange("");
    props.onModelFilterChange("all");
    props.onStatusFilterChange("all");
  };

  return (
    <section className="panel" data-testid="training-runs-panel">
      <div className="panel-h justify-between flex-wrap gap-2.5">
        <div className="row-flex gap-2">
          <button type="button" className="training-panel-toggle" aria-expanded={props.open} onClick={props.onToggleOpen}>
            {props.open ? <ChevronDown className="w-3.5 h-3.5 text-fg-dim" /> : <ChevronRight className="w-3.5 h-3.5 text-fg-dim" />}
            <h3>Training Runs ({props.runs.length})</h3>
          </button>
          {filteredRuns.length !== props.runs.length && <span className="badge info">Showing {filteredRuns.length}</span>}
          {props.canAutoSync && (
            <button
              type="button"
              className={props.autoSyncEnabled ? "chip on training-autosync-chip" : "chip training-autosync-chip"}
              data-testid="training-autosync-toggle"
              aria-pressed={props.autoSyncEnabled}
              title="Automatically sync running training runs every 60s (pauses when tab is hidden or a dialog is open)"
              onClick={props.onToggleAutoSync}
            >
              <RefreshCw size={11} aria-hidden="true" />
              Auto-sync (60s)
            </button>
          )}
        </div>
        {props.open && (
          <div className="row-flex gap-1.5">
            <div className="search-wrap w-[180px]">
              <Search className="search-ico" aria-hidden="true" />
              <input type="search" className="input training-search-input" data-testid="training-runs-search" placeholder="Search runs, notes…" value={props.search} onChange={(e) => props.onSearchChange(e.target.value)} />
            </div>
            <select className="select training-select-sm" data-testid="training-model-filter" aria-label="Filter by base model" value={effectiveModelFilter} onChange={(e) => props.onModelFilterChange(e.target.value)}>
              <option value="all">All models</option>
              {models.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
            <select className="select training-select-sm" data-testid="training-status-filter" aria-label="Filter by run status" value={props.statusFilter} onChange={(e) => props.onStatusFilterChange(e.target.value as TrainingStatusFilter)}>
              {STATUS_OPTIONS.map(([val, label]) => <option key={val} value={val}>{label}</option>)}
            </select>
            <div className="seg training-seg-sm" role="tablist" aria-label="Runs view mode">
              <button type="button" role="tab" aria-selected={props.viewMode === "cards"} onClick={() => props.onViewModeChange("cards")}>Cards</button>
              <button type="button" role="tab" aria-selected={props.viewMode === "table"} onClick={() => props.onViewModeChange("table")}>Compact table</button>
            </div>
          </div>
        )}
      </div>

      {props.open && (filteredRuns.length === 0 ? (
        <div className="panel-b text-center py-6 text-fg-mute text-[12.5px]">
          No runs match the current filters.{" "}
          <button type="button" className="link-btn" onClick={resetFilters}>Reset filters</button>
        </div>
      ) : props.viewMode === "cards" ? (
        <div className="panel-b training-cards-scroll">
          <div className="training-run-grid">
            {filteredRuns.map((run) => (
              <TrainingRunCard
                key={run.id}
                run={run}
                detail={props.detailById[run.id]}
                compareAId={props.compareAId}
                compareBId={props.compareBId}
                syncingRunId={props.syncingRunId}
                onSelectCompare={props.onSelectCompare}
                onJumpToCheckpoint={props.onJumpToCheckpoint}
                onSaveNotes={props.onSaveNotes}
                onSyncRun={props.onSyncRun}
                onOpenRawConfig={props.onOpenRawConfig}
                onOpenClipCheck={props.onOpenClipCheck}
                onOpenEdit={props.onOpenEdit}
                onOpenDelete={props.onOpenDelete}
              />
            ))}
          </div>
        </div>
      ) : (
        <TrainingRunsTable
          runs={filteredRuns}
          detailById={props.detailById}
          compareAId={props.compareAId}
          compareBId={props.compareBId}
          syncingRunId={props.syncingRunId}
          onSelectCompare={props.onSelectCompare}
          onJumpToCheckpoint={props.onJumpToCheckpoint}
          onSyncRun={props.onSyncRun}
          onOpenRawConfig={props.onOpenRawConfig}
          onOpenClipCheck={props.onOpenClipCheck}
          onOpenEdit={props.onOpenEdit}
          onOpenDelete={props.onOpenDelete}
        />
      ))}
    </section>
  );
}
