import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import {
  extractAttributeMix,
  formatHyperparamsChips,
  formatSyncTimestamp,
} from "../../utils/trainingFormat";
import { runModelLabel } from "../../utils/trainingSummary";
import { computeRunProgress } from "../../utils/trainingVerdicts";
import InlineNoteEditor from "./InlineNoteEditor";
import { TrainingLossSparkline } from "./TrainingLossSparkline";
import {
  RunActionButtons,
  RunClipBadge,
  RunComparePills,
  RunSnapshotBadges,
  RunStatusBadge,
} from "./TrainingRunBadges";

export interface TrainingRunCardProps {
  run: TrainingRunSummary;
  detail?: TrainingRunDetail;
  compareAId: string | null;
  compareBId: string | null;
  syncingRunId: string | null;
  onSelectCompare: (slot: "A" | "B", runId: string) => void;
  onJumpToCheckpoint: (runId: string, step: number) => void;
  onSaveNotes: (runId: string, notes: string) => Promise<boolean>;
  onSyncRun: (runId: string) => void;
  onOpenRawConfig: (runId: string) => void;
  onOpenClipCheck: (runId: string) => void;
  onOpenEdit: (runId: string) => void;
  onOpenDelete: (runId: string) => void;
}

function RunProgressStrip({
  run,
  detail,
}: {
  run: TrainingRunSummary;
  detail?: TrainingRunDetail;
}) {
  const progress = computeRunProgress(run, detail?.checkpoints);
  if (!progress.hasTelemetry) return null;

  const paceParts = [
    progress.paceLabel,
    progress.elapsedLabel ? `Elapsed ${progress.elapsedLabel}` : null,
  ].filter(Boolean);

  return (
    <div className="training-progress-wrap" data-testid={`run-progress-${run.id}`}>
      {progress.hasBar && progress.percent !== null && (
        <div
          className="training-progress-track"
          role="progressbar"
          aria-label={`Training progress for ${run.name}`}
          aria-valuemin={0}
          aria-valuemax={progress.targetSteps ?? 100}
          aria-valuenow={progress.currentStep ?? 0}
        >
          <div
            className={`training-progress-fill${
              run.status === "stopped" || run.status === "failed" ? ` is-${run.status}` : ""
            }`}
            style={{ width: `${progress.percent}%` }}
          />
        </div>
      )}
      <div className="training-progress-meta font-mono training-tnum">
        {progress.hasBar && progress.currentStep !== null && progress.targetSteps !== null ? (
          <span>
            {progress.currentStep.toLocaleString()} / {progress.targetSteps.toLocaleString()}
            {progress.percent !== null ? ` (${Math.round(progress.percent)}%)` : ""}
          </span>
        ) : (
          <span />
        )}
        <span className="flex items-center gap-1.5 flex-wrap">
          {paceParts.length > 0 && <span>{paceParts.join(" · ")}</span>}
          {progress.etaLabel && (
            <span className="training-progress-eta">
              {paceParts.length > 0 ? "· " : ""}ETA {progress.etaLabel}
            </span>
          )}
        </span>
      </div>
    </div>
  );
}

function DatasetMixBar({ run }: { run: TrainingRunSummary }) {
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
}

export default function TrainingRunCard({
  run,
  detail,
  compareAId,
  compareBId,
  syncingRunId,
  onSelectCompare,
  onJumpToCheckpoint,
  onSaveNotes,
  onSyncRun,
  onOpenRawConfig,
  onOpenClipCheck,
  onOpenEdit,
  onOpenDelete,
}: TrainingRunCardProps) {
  const isBOnly = compareBId === run.id && compareAId !== run.id;
  const chips = formatHyperparamsChips(run.parsed_hyperparams_json);
  const model = runModelLabel(run);
  const missingEmbeds = Math.max(0, (run.memorization_corpus_count ?? 0) - (run.memorization_corpus_embedded ?? run.memorization_corpus_count ?? 0));
  const bestStep = run.best_checkpoint_step;
  const extraSweetSpots = Math.max(0, (run.sweet_spot_steps?.length ?? 0) - 1);

  return (
    <article className="training-run-card">
      <div className="training-run-card-h">
        <div className="row-flex gap-1.5 min-w-0">
          <strong className="mono text-[12.5px] truncate" title={run.name}>{run.name}</strong>
          <RunStatusBadge status={run.status} />
          {run.parent_run_name && <span className="badge info" title="Parent run lineage">← {run.parent_run_name}</span>}
        </div>
        <RunComparePills runId={run.id} compareAId={compareAId} compareBId={compareBId} onSelectCompare={onSelectCompare} />
      </div>
      <div className="training-run-card-b">
        <div className="row-flex justify-between gap-1.5 flex-wrap">
          <div className="row-flex gap-1.5 flex-wrap min-w-0">
            <RunSnapshotBadges run={run} />
            {bestStep != null && (
              <button
                type="button"
                className="training-best-pill"
                data-testid={`run-best-pill-${run.id}`}
                title={
                  extraSweetSpots > 0
                    ? `Sweet spots: ${run.sweet_spot_steps.map((s) => `@${s.toLocaleString()}`).join(", ")} — jump to @${bestStep.toLocaleString()}`
                    : `Jump to best checkpoint @${bestStep.toLocaleString()}`
                }
                onClick={() => onJumpToCheckpoint(run.id, bestStep)}
              >
                <span>★ Best: @{bestStep.toLocaleString()}</span>
                {extraSweetSpots > 0 && (
                  <span className="training-best-pill-extra">+{extraSweetSpots}</span>
                )}
              </button>
            )}
          </div>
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
            <RunClipBadge run={run} detail={detail} />
          </div>
        </div>
        <RunProgressStrip run={run} detail={detail} />
        {missingEmbeds > 0 && (
          <div className="text-[11px] text-warn">
            Note: {missingEmbeds} of {run.memorization_corpus_count} corpus images lacked CLIP embeddings during last check.
          </div>
        )}
        <DatasetMixBar run={run} />
        <InlineNoteEditor
          notes={run.notes}
          placeholder="Add run notes…"
          ariaLabel="Run notes"
          onSave={(val) => onSaveNotes(run.id, val)}
        />
        <div className="training-run-card-f">
          <div className="row-flex gap-1">
            <RunActionButtons
              run={run}
              syncingRunId={syncingRunId}
              onSyncRun={onSyncRun}
              onOpenRawConfig={onOpenRawConfig}
              onOpenClipCheck={onOpenClipCheck}
              onOpenEdit={onOpenEdit}
            />
          </div>
          <button type="button" className="btn sm danger" onClick={() => onOpenDelete(run.id)}>Delete</button>
        </div>
      </div>
    </article>
  );
}
