import { useMemo } from "react";
import { ChevronDown, ChevronRight, RefreshCw, Search } from "lucide-react";
import type { TrainingRunDetail, TrainingRunStatus, TrainingRunSummary } from "../../types/training";
import {
  extractAttributeMix,
  formatHyperparamsChips,
  formatSyncTimestamp,
  getRunMaxCosine,
  getTrainingStatusMeta,
  type TrainingBadgeTone,
} from "../../utils/trainingFormat";
import {
  matchesTrainingRunQuery,
  runFinalLoss,
  runModelLabel,
  runNeedsClipCheck,
} from "../../utils/trainingSummary";
import InlineNoteEditor from "./InlineNoteEditor";
import { TrainingLossSparkline } from "./TrainingLossSparkline";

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
  onSelectCompare: (slot: "A" | "B", runId: string) => void;
  onSaveNotes: (runId: string, notes: string) => Promise<boolean>;
  onSyncRun: (runId: string) => void;
  onOpenRawConfig: (runId: string) => void;
  onOpenClipCheck: (runId: string) => void;
  onOpenEdit: (runId: string) => void;
  onOpenDelete: (runId: string) => void;
}

const TONE_CLASS: Record<TrainingBadgeTone, string> = {
  good: "badge good", info: "badge info", warn: "badge warn", bad: "badge bad", solid: "badge solid",
};

const STATUS_OPTIONS: Array<[TrainingStatusFilter, string]> = [
  ["all", "All statuses"], ["running", "Running"], ["completed", "Completed"], ["stopped", "Stopped"],
  ["failed", "Failed"], ["notes_only", "Notes only"], ["memorized", "Memorized"], ["unchecked", "Needs CLIP check"],
];

export default function TrainingRunsPanel(props: TrainingRunsPanelProps) {
  const models = useMemo(
    () => [...new Set(props.runs.map(runModelLabel).filter(Boolean))].sort((a, b) => a.localeCompare(b)),
    [props.runs],
  );

  const filteredRuns = useMemo(() => {
    const q = props.search.trim().toLowerCase();
    return props.runs.filter((r) => {
      if (props.modelFilter !== "all" && runModelLabel(r) !== props.modelFilter) return false;
      if (props.statusFilter === "memorized") return r.memorization_flagged_count > 0 && matchesTrainingRunQuery(r, q);
      if (props.statusFilter === "unchecked") return runNeedsClipCheck(r) && matchesTrainingRunQuery(r, q);
      return (props.statusFilter === "all" || r.status === props.statusFilter) && matchesTrainingRunQuery(r, q);
    });
  }, [props.runs, props.search, props.modelFilter, props.statusFilter]);

  const resetFilters = () => {
    props.onSearchChange("");
    props.onModelFilterChange("all");
    props.onStatusFilterChange("all");
  };

  const renderStatus = (status: TrainingRunStatus) => {
    const { label, tone } = getTrainingStatusMeta(status);
    return <span className={TONE_CLASS[tone]}>{status === "running" && <span className="training-pulse-dot" aria-hidden="true" />}{label}</span>;
  };

  const renderCompare = (runId: string) => (
    <div className="inline-flex items-center gap-1 shrink-0">
      {(["A", "B"] as const).map((slot) => {
        const active = slot === "A" ? props.compareAId === runId : props.compareBId === runId;
        return (
          <button key={slot} type="button" className={`training-ab-pill${active ? (slot === "A" ? " active-a" : " active-b") : ""}`} aria-pressed={active} title={`Compare as Run ${slot}`} onClick={() => props.onSelectCompare(slot, runId)}>
            {slot}
          </button>
        );
      })}
    </div>
  );

  const renderSnapshot = (run: TrainingRunSummary, compact = false) => {
    const sz = compact ? " text-[10px]" : "";
    return (
      <div className="row-flex gap-1">
        {run.version_name
          ? <span className={`badge solid mono${sz}`}>{run.version_name}</span>
          : !run.export_id && (compact ? <span className="text-fg-dim">—</span> : <span className="badge solid">Unlinked</span>)}
        {run.export_id && <span className={`badge solid${sz}`} title={`Export ${run.export_id}`}>Export</span>}
        {run.version_dirty != null && (
          <span className={`${run.version_dirty ? "badge warn" : "badge good"}${sz}`} title={run.version_dirty ? "Dataset had uncommitted edits when exported" : undefined}>
            {run.version_dirty ? "dirty" : "clean"}
          </span>
        )}
      </div>
    );
  };

  const renderClipBadge = (run: TrainingRunSummary) => {
    if (run.sample_count === 0) return <span className="badge solid">No samples</span>;
    if (run.memorization_checked_at == null) {
      return <span className="badge solid" title="Run CLIP memorization check to scan samples">Not checked</span>;
    }
    const threshold = run.memorization_threshold ?? 0.92;
    const maxCos = getRunMaxCosine(run, props.detailById[run.id]);
    const total = run.memorization_corpus_count ?? 0;
    const embedded = run.memorization_corpus_embedded ?? total;
    const missing = Math.max(0, total - embedded);
    const unchecked = run.unchecked_sample_count ?? 0;

    if (run.memorization_corpus_embedded === 0) {
      return (
        <span
          className="badge warn mono training-tnum"
          title="Last CLIP check found 0 embedded corpus images. Run Score images → Style embeddings · CLIP, then re-run CLIP Check."
        >
          No corpus embeddings
        </span>
      );
    }

    const tip = `Corpus: ${run.memorization_corpus_source ?? "unknown"} (${embedded}/${total} embedded${missing > 0 ? `, ${missing} missing CLIP` : ""}) · Threshold ${threshold.toFixed(2)}${run.memorization_flagged_count > 0 ? ` · ${run.memorization_flagged_count} flagged` : ""}${unchecked > 0 ? ` · ${unchecked} unchecked` : ""}`;
    const star = missing > 0 ? " *" : "";

    if (run.memorization_flagged_count > 0 || (maxCos != null && maxCos > threshold)) {
      const label = maxCos != null ? `cos ${maxCos.toFixed(2)}${star}` : `${run.memorization_flagged_count} flagged${star}`;
      return (
        <span className="inline-flex items-center gap-1">
          <span className="badge bad mono training-tnum" title={tip}>{label}</span>
          {unchecked > 0 && (
            <span className="badge warn mono training-tnum" title={`${unchecked} sample(s) added or replaced since last CLIP check`}>
              {unchecked} unchecked
            </span>
          )}
        </span>
      );
    }

    if (unchecked > 0) {
      return (
        <span className="badge warn mono training-tnum" title={tip}>
          {unchecked} unchecked
        </span>
      );
    }

    const tone: TrainingBadgeTone = maxCos != null && maxCos > 0.85 ? "warn" : "good";
    const label = maxCos != null ? `cos ${maxCos.toFixed(2)}${star}` : `Checked${star}`;
    return <span className={`${TONE_CLASS[tone]} mono training-tnum`} title={tip}>{label}</span>;
  };

  const renderDatasetMix = (run: TrainingRunSummary) => {
    const mix = extractAttributeMix(run.dataset_summary_json);
    const nums = run.dataset_summary_json?.numbers;
    const imgCount = nums?.image_count;
    const capPct = nums?.captioned_ratio != null
      ? Math.round(nums.captioned_ratio * 100)
      : imgCount && nums?.captioned_count != null ? Math.round((nums.captioned_count / imgCount) * 100) : null;
    if (!mix) {
      if (imgCount == null && capPct == null) return null;
      return (
        <div className="mono text-[11px] text-fg-dim">
          Dataset snapshot: {imgCount != null ? `${imgCount} images` : "—"}{capPct != null ? ` · ${capPct}% captioned` : ""}
        </div>
      );
    }
    return (
      <div>
        <div className="flex items-center justify-between gap-2 text-[10.5px] mb-1">
          <span className="text-fg-mute truncate">
            Frozen Attribute Mix ({mix.axisKey}{imgCount != null ? ` · ${imgCount} imgs` : ""}{capPct != null ? ` · ${capPct}% cap` : ""})
          </span>
          <span className="mono text-fg-dim truncate">
            {mix.segments.slice(0, 4).map((s) => `${s.value} ${Math.round(s.percent)}%`).join(" · ")}
          </span>
        </div>
        <div className="training-mix-bar">
          {mix.segments.map((seg) => (
            <div key={seg.value} style={{ width: `${seg.percent}%`, background: seg.color }} title={`${seg.value}: ${seg.count} (${seg.percent}%)`} />
          ))}
        </div>
      </div>
    );
  };

  const renderActionItems = (run: TrainingRunSummary, compact = false) => {
    const isSyncing = props.syncingRunId === run.id;
    const syncDisabled = props.syncingRunId !== null;
    const cls = compact ? "btn sm ghost" : "btn sm";
    return (
      <>
        {Boolean(run.source_dir) && run.status !== "notes_only" && (
          <button
            type="button"
            className={cls}
            disabled={syncDisabled}
            title={syncDisabled && !isSyncing ? "Another run is currently syncing…" : "Refresh checkpoints, samples & loss from source folder"}
            onClick={() => props.onSyncRun(run.id)}
          >
            {!compact && <RefreshCw className={`w-3 h-3${isSyncing ? " animate-spin" : ""}`} />}
            {isSyncing ? "Syncing…" : "Sync"}
          </button>
        )}
        {(run.trainer === "aitoolkit" || run.source_dir != null) && (
          <button type="button" className={cls} onClick={() => props.onOpenRawConfig(run.id)}>{compact ? "Config" : "Raw Config"}</button>
        )}
        {run.sample_count > 0 && (
          <button type="button" className={cls} onClick={() => props.onOpenClipCheck(run.id)}>{compact ? "CLIP" : "CLIP Check"}</button>
        )}
        <button type="button" className="btn sm ghost" onClick={() => props.onOpenEdit(run.id)}>Edit</button>
      </>
    );
  };

  return (
    <section className="panel" data-testid="training-runs-panel">
      <div className="panel-h justify-between flex-wrap gap-2.5">
        <div className="row-flex">
          <button type="button" className="training-panel-toggle" aria-expanded={props.open} onClick={props.onToggleOpen}>
            {props.open ? <ChevronDown className="w-3.5 h-3.5 text-fg-dim" /> : <ChevronRight className="w-3.5 h-3.5 text-fg-dim" />}
            <h3>Training Runs ({props.runs.length})</h3>
          </button>
          {filteredRuns.length !== props.runs.length && <span className="badge info">Showing {filteredRuns.length}</span>}
        </div>
        {props.open && (
          <div className="row-flex gap-1.5">
            <div className="search-wrap w-[180px]">
              <Search className="search-ico" aria-hidden="true" />
              <input type="search" className="input training-search-input" data-testid="training-runs-search" placeholder="Search runs, notes…" value={props.search} onChange={(e) => props.onSearchChange(e.target.value)} />
            </div>
            <select className="select training-select-sm" data-testid="training-model-filter" aria-label="Filter by base model" value={props.modelFilter} onChange={(e) => props.onModelFilterChange(e.target.value)}>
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
            {filteredRuns.map((run) => {
              const isBOnly = props.compareBId === run.id && props.compareAId !== run.id;
              const chips = formatHyperparamsChips(run.parsed_hyperparams_json);
              const model = runModelLabel(run);
              const missingEmbeds = Math.max(0, (run.memorization_corpus_count ?? 0) - (run.memorization_corpus_embedded ?? run.memorization_corpus_count ?? 0));
              return (
                <article key={run.id} className="training-run-card">
                  <div className="training-run-card-h">
                    <div className="row-flex gap-1.5 min-w-0">
                      <strong className="mono text-[12.5px] truncate" title={run.name}>{run.name}</strong>
                      {renderStatus(run.status)}
                      {run.parent_run_name && <span className="badge info" title="Parent run lineage">← {run.parent_run_name}</span>}
                    </div>
                    {renderCompare(run.id)}
                  </div>
                  <div className="training-run-card-b">
                    <div className="row-flex justify-between gap-1.5">
                      {renderSnapshot(run)}
                      <span className="mono text-[10.5px] text-fg-dim">
                        {run.source_dir ? (run.last_synced_at ? `Synced ${formatSyncTimestamp(run.last_synced_at)}` : "Folder linked") : "No folder linked"}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <div className="mono text-[11px] text-fg-mute flex flex-wrap gap-x-2 gap-y-0.5">
                        {model && <span>{model}</span>}
                        {chips.map((c) => <span key={c}>{c}</span>)}
                        <span>{run.checkpoint_count} {run.checkpoint_count === 1 ? "ckpt" : "ckpts"}</span>
                      </div>
                      <div className="row-flex gap-1.5">
                        <TrainingLossSparkline curve={run.loss_curve_json} color={isBOnly ? "var(--info)" : "var(--accent)"} finalLoss={run.loss_summary_json?.final_loss} />
                        {renderClipBadge(run)}
                      </div>
                    </div>
                    {missingEmbeds > 0 && (
                      <div className="text-[11px] text-warn">
                        Note: {missingEmbeds} of {run.memorization_corpus_count} corpus images lacked CLIP embeddings during last check.
                      </div>
                    )}
                    {renderDatasetMix(run)}
                    <InlineNoteEditor
                      notes={run.notes}
                      placeholder="Add run notes…"
                      ariaLabel="Run notes"
                      onSave={(val) => props.onSaveNotes(run.id, val)}
                    />
                    <div className="training-run-card-f">
                      <div className="row-flex gap-1">{renderActionItems(run)}</div>
                      <button type="button" className="btn sm danger" onClick={() => props.onOpenDelete(run.id)}>Delete</button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </div>
      ) : (
        <div className="training-tbl-scroll">
          <table className="training-tbl">
            <thead>
              <tr>
                <th className="w-[58px]">Cmp</th><th>Run &amp; Lineage</th><th>Status</th><th>Snapshot</th>
                <th>Model &amp; Params</th><th>Loss</th><th>CLIP</th><th className="text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {filteredRuns.map((run) => {
                const chips = formatHyperparamsChips(run.parsed_hyperparams_json);
                const finalLoss = runFinalLoss(run);
                return (
                  <tr key={run.id}>
                    <td>{renderCompare(run.id)}</td>
                    <td>
                      <div className="row-flex gap-1.5">
                        <strong className="mono">{run.name}</strong>
                        {run.parent_run_name && <span className="badge info text-[10px]">← {run.parent_run_name}</span>}
                      </div>
                    </td>
                    <td>{renderStatus(run.status)}</td>
                    <td>{renderSnapshot(run, true)}</td>
                    <td className="mono text-[11px] text-fg-mute whitespace-nowrap">
                      {[runModelLabel(run), ...chips.slice(0, 2)].filter(Boolean).join(" · ") || "—"}
                    </td>
                    <td className="mono training-tnum">{finalLoss != null ? finalLoss.toFixed(3) : "—"}</td>
                    <td>{renderClipBadge(run)}</td>
                    <td className="text-right whitespace-nowrap">
                      {renderActionItems(run, true)}
                      <button type="button" className="btn sm ghost danger" onClick={() => props.onOpenDelete(run.id)}>Delete</button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ))}
    </section>
  );
}
