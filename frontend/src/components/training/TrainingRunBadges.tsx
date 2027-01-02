import { RefreshCw } from "lucide-react";
import type { TrainingRunDetail, TrainingRunStatus, TrainingRunSummary } from "../../types/training";
import {
  getRunMaxCosine,
  getTrainingStatusMeta,
  type TrainingBadgeTone,
} from "../../utils/trainingFormat";

const TONE_CLASS: Record<TrainingBadgeTone, string> = {
  good: "badge good", info: "badge info", warn: "badge warn", bad: "badge bad", solid: "badge solid",
};

export function RunStatusBadge({ status }: { status: TrainingRunStatus }) {
  const { label, tone } = getTrainingStatusMeta(status);
  return (
    <span className={TONE_CLASS[tone]}>
      {status === "running" && <span className="training-pulse-dot" aria-hidden="true" />}
      {label}
    </span>
  );
}

export function RunComparePills({
  runId,
  compareAId,
  compareBId,
  onSelectCompare,
}: {
  runId: string;
  compareAId: string | null;
  compareBId: string | null;
  onSelectCompare: (slot: "A" | "B", runId: string) => void;
}) {
  return (
    <div className="inline-flex items-center gap-1 shrink-0">
      {(["A", "B"] as const).map((slot) => {
        const active = slot === "A" ? compareAId === runId : compareBId === runId;
        return (
          <button
            key={slot}
            type="button"
            className={`training-ab-pill${active ? (slot === "A" ? " active-a" : " active-b") : ""}`}
            aria-pressed={active}
            title={`Compare as Run ${slot}`}
            onClick={() => onSelectCompare(slot, runId)}
          >
            {slot}
          </button>
        );
      })}
    </div>
  );
}

export function RunSnapshotBadges({
  run,
  compact = false,
}: {
  run: TrainingRunSummary;
  compact?: boolean;
}) {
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
}

export function RunClipBadge({
  run,
  detail,
}: {
  run: TrainingRunSummary;
  detail?: TrainingRunDetail;
}) {
  if (run.sample_count === 0) return <span className="badge solid">No samples</span>;
  if (run.memorization_checked_at == null) {
    return <span className="badge solid" title="Run CLIP check to scan samples for potential memorization">Not checked</span>;
  }
  const threshold = run.memorization_threshold ?? 0.92;
  const maxCos = getRunMaxCosine(run, detail);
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

  const tip = `Potential memorization check · Corpus: ${run.memorization_corpus_source ?? "unknown"} (${embedded}/${total} embedded${missing > 0 ? `, ${missing} missing CLIP` : ""}) · Threshold ${threshold.toFixed(2)}${run.memorization_flagged_count > 0 ? ` · ${run.memorization_flagged_count} flagged for review` : ""}${unchecked > 0 ? ` · ${unchecked} unchecked` : ""}`;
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
}

export function RunActionButtons({
  run,
  syncingRunId,
  compact = false,
  onSyncRun,
  onOpenRawConfig,
  onOpenClipCheck,
  onOpenEdit,
}: {
  run: TrainingRunSummary;
  syncingRunId: string | null;
  compact?: boolean;
  onSyncRun: (runId: string) => void;
  onOpenRawConfig: (runId: string) => void;
  onOpenClipCheck: (runId: string) => void;
  onOpenEdit: (runId: string) => void;
}) {
  const isSyncing = syncingRunId === run.id;
  const syncDisabled = syncingRunId !== null;
  const cls = compact ? "btn sm ghost" : "btn sm";
  return (
    <>
      {Boolean(run.source_dir) && run.status !== "notes_only" && (
        <button
          type="button"
          className={cls}
          disabled={syncDisabled}
          title={syncDisabled && !isSyncing ? "Another run is currently syncing…" : "Refresh checkpoints, samples & loss from source folder"}
          onClick={() => onSyncRun(run.id)}
        >
          {!compact && <RefreshCw className={`w-3 h-3${isSyncing ? " animate-spin" : ""}`} />}
          {isSyncing ? "Syncing…" : "Sync"}
        </button>
      )}
      {(run.trainer === "aitoolkit" || run.source_dir != null) && (
        <button type="button" className={cls} onClick={() => onOpenRawConfig(run.id)}>{compact ? "Config" : "Raw Config"}</button>
      )}
      {run.sample_count > 0 && (
        <button type="button" className={cls} onClick={() => onOpenClipCheck(run.id)}>{compact ? "CLIP" : "CLIP Check"}</button>
      )}
      <button type="button" className="btn sm ghost" onClick={() => onOpenEdit(run.id)}>Edit</button>
    </>
  );
}
