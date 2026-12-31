import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import { formatHyperparamsChips } from "../../utils/trainingFormat";
import { runFinalLoss, runModelLabel } from "../../utils/trainingSummary";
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
            <th className="w-[58px]">Cmp</th><th>Run &amp; Lineage</th><th>Status</th><th>Snapshot</th>
            <th>Model &amp; Params</th><th>Loss</th><th>CLIP</th><th className="text-right">Actions</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => {
            const chips = formatHyperparamsChips(run.parsed_hyperparams_json);
            const finalLoss = runFinalLoss(run);
            return (
              <tr key={run.id}>
                <td><RunComparePills runId={run.id} compareAId={compareAId} compareBId={compareBId} onSelectCompare={onSelectCompare} /></td>
                <td>
                  <div className="row-flex gap-1.5">
                    <strong className="mono">{run.name}</strong>
                    {run.parent_run_name && <span className="badge info text-[10px]">← {run.parent_run_name}</span>}
                  </div>
                </td>
                <td><RunStatusBadge status={run.status} /></td>
                <td><RunSnapshotBadges run={run} compact /></td>
                <td className="mono text-[11px] text-fg-mute whitespace-nowrap">
                  {[runModelLabel(run), ...chips.slice(0, 2)].filter(Boolean).join(" · ") || "—"}
                </td>
                <td className="mono training-tnum">{finalLoss != null ? finalLoss.toFixed(3) : "—"}</td>
                <td><RunClipBadge run={run} detail={detailById[run.id]} /></td>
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
                  <button type="button" className="btn sm ghost danger" onClick={() => onOpenDelete(run.id)}>Delete</button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
