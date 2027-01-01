import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import { formatHyperparamsChips } from "../../utils/trainingFormat";
import { runFinalLoss, runModelLabel } from "../../utils/trainingSummary";
import { computeRunProgress } from "../../utils/trainingVerdicts";
import {
  RunActionButtons,
  RunClipBadge,
  RunComparePills,
  RunSnapshotBadges,
  RunStatusBadge,
} from "./TrainingRunBadges";

export interface TrainingRunsTableProps {
  runs: TrainingRunSummary[];
  detailById: Record<string, TrainingRunDetail | undefined>;
  compareAId: string | null;
  compareBId: string | null;
  syncingRunId: string | null;
  onSelectCompare: (slot: "A" | "B", runId: string) => void;
  onJumpToCheckpoint: (runId: string, step: number) => void;
  onSyncRun: (runId: string) => void;
  onOpenRawConfig: (runId: string) => void;
  onOpenClipCheck: (runId: string) => void;
  onOpenEdit: (runId: string) => void;
  onOpenDelete: (runId: string) => void;
}

export default function TrainingRunsTable({
  runs,
  detailById,
  compareAId,
  compareBId,
  syncingRunId,
  onSelectCompare,
  onJumpToCheckpoint,
  onSyncRun,
  onOpenRawConfig,
  onOpenClipCheck,
  onOpenEdit,
  onOpenDelete,
}: TrainingRunsTableProps) {
  return (
    <div className="training-tbl-scroll">
      <table className="training-tbl">
        <thead>
          <tr>
            <th className="w-[58px]">Cmp</th>
            <th>Run &amp; Lineage</th>
            <th>Status</th>
            <th>Progress</th>
            <th>Snapshot</th>
            <th>Model &amp; Params</th>
            <th>Loss</th>
            <th>CLIP</th>
            <th className="text-right">Actions</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => {
            const chips = formatHyperparamsChips(run.parsed_hyperparams_json);
            const finalLoss = runFinalLoss(run);
            const detail = detailById[run.id];
            const progress = computeRunProgress(run);
            const bestStep = run.best_checkpoint_step;
            const extraSweetSpots = Math.max(0, (run.sweet_spot_steps?.length ?? 0) - 1);
            const progressTitle = progress.elapsedLabel
              ? `Elapsed ${progress.elapsedLabel}`
              : undefined;

            const bestTitle =
              bestStep != null
                ? extraSweetSpots > 0
                  ? `Sweet spots: ${run.sweet_spot_steps
                      .map((s) => `@${s.toLocaleString()}`)
                      .join(", ")} — jump to @${bestStep.toLocaleString()}`
                  : `Jump to best checkpoint @${bestStep.toLocaleString()}`
                : undefined;

            return (
              <tr key={run.id}>
                <td>
                  <RunComparePills
                    runId={run.id}
                    compareAId={compareAId}
                    compareBId={compareBId}
                    onSelectCompare={onSelectCompare}
                  />
                </td>
                <td>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <strong className="mono">{run.name}</strong>
                    {run.parent_run_name && (
                      <span className="badge info text-[10px]">← {run.parent_run_name}</span>
                    )}
                    {bestStep != null && (
                      <button
                        type="button"
                        className="training-best-pill"
                        data-testid={`run-best-pill-${run.id}`}
                        title={bestTitle}
                        onClick={() => onJumpToCheckpoint(run.id, bestStep)}
                      >
                        <span>★ Best: @{bestStep.toLocaleString()}</span>
                        {extraSweetSpots > 0 && (
                          <span className="training-best-pill-extra">+{extraSweetSpots}</span>
                        )}
                      </button>
                    )}
                  </div>
                </td>
                <td><RunStatusBadge status={run.status} /></td>
                <td className="whitespace-nowrap" title={progressTitle}>
                  {progress.hasTelemetry ? (
                    <div className="training-progress-compact" data-testid={`run-progress-${run.id}`}>
                      {progress.hasBar && progress.percent !== null && (
                        <div className="training-progress-track">
                          <div
                            className={`training-progress-fill${
                              run.status === "stopped" || run.status === "failed" ? ` is-${run.status}` : ""
                            }`}
                            style={{ width: `${progress.percent}%` }}
                          />
                        </div>
                      )}
                      <div className="font-mono training-tnum text-[10.5px] text-fg-mute flex items-center gap-1.5">
                        {progress.hasBar &&
                          progress.currentStep !== null &&
                          progress.targetSteps !== null && (
                            <span>
                              {progress.currentStep.toLocaleString()}/
                              {progress.targetSteps.toLocaleString()}
                            </span>
                          )}
                        {progress.paceLabel && <span>{progress.paceLabel}</span>}
                        {progress.etaLabel && (
                          <span className="training-progress-eta">ETA {progress.etaLabel}</span>
                        )}
                        {!progress.hasBar &&
                          !progress.paceLabel &&
                          !progress.etaLabel &&
                          progress.elapsedLabel && <span>Elapsed {progress.elapsedLabel}</span>}
                      </div>
                    </div>
                  ) : (
                    <span className="font-mono text-fg-dim">—</span>
                  )}
                </td>
                <td><RunSnapshotBadges run={run} compact /></td>
                <td className="mono text-[11px] text-fg-mute whitespace-nowrap">
                  {[runModelLabel(run), ...chips.slice(0, 2)].filter(Boolean).join(" · ") || "—"}
                </td>
                <td className="mono training-tnum">{finalLoss != null ? finalLoss.toFixed(3) : "—"}</td>
                <td><RunClipBadge run={run} detail={detail} /></td>
                <td className="text-right whitespace-nowrap">
                  <RunActionButtons
                    run={run}
                    syncingRunId={syncingRunId}
                    compact
                    onSyncRun={onSyncRun}
                    onOpenRawConfig={onOpenRawConfig}
                    onOpenClipCheck={onOpenClipCheck}
                    onOpenEdit={onOpenEdit}
                  />
                  <button
                    type="button"
                    className="btn sm ghost danger"
                    onClick={() => onOpenDelete(run.id)}
                  >
                    Delete
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
