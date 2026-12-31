import { ArrowLeftRight } from "lucide-react";
import type { RunDetailFetchState } from "../../hooks/useTrainingPageState";
import type {
  TrainingRunDetail,
  TrainingRunSummary,
  TrainingSample,
} from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import type { HotCulpritEntry } from "../../utils/trainingDiff";
import type { PromptComparisonRow } from "../../utils/trainingSampleGroups";
import HotCulpritsStrip from "./HotCulpritsStrip";
import { PromptGroupCard, SampleCard } from "./TrainingSampleCard";

export function SampleEmptyNote({ text }: { text: string }) {
  return <div className="py-8 text-center text-sm text-fg-mute">{text}</div>;
}

export function SampleDetailErrorNote({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry: () => void;
}) {
  return (
    <div
      role="alert"
      data-testid="training-detail-error"
      className="rounded border border-bad/40 bg-bad-bg px-3 py-2.5 text-xs text-bad flex items-center justify-between gap-3"
    >
      <span>{apiErrorDetail(error, "Failed to load run details.")}</span>
      <button type="button" className="btn sm" onClick={onRetry}>Retry</button>
    </div>
  );
}

function RunStepPicker(p: {
  side: "A" | "B";
  runs: TrainingRunSummary[];
  run: TrainingRunSummary | null;
  detail: TrainingRunDetail | null;
  step: number | null;
  onSelectRun: (id: string) => void;
  onSelectStep: (step: number) => void;
}) {
  return (
    <>
      <span className={`badge ${p.side === "A" ? "accent-fill" : "training-badge-b"} font-mono`}>
        {p.side}
      </span>
      <select
        className="select max-w-[200px]"
        aria-label={`Run ${p.side}`}
        value={p.run?.id ?? ""}
        onChange={(e) => p.onSelectRun(e.target.value)}
      >
        {p.runs.map((r) => (
          <option key={r.id} value={r.id}>{r.name}</option>
        ))}
      </select>
      <select
        className="select max-w-[140px] font-mono"
        aria-label={`Step ${p.side}`}
        value={p.step ?? ""}
        disabled={!p.detail?.checkpoints.length}
        onChange={(e) => p.onSelectStep(Number(e.target.value))}
      >
        {(p.detail?.checkpoints ?? []).map((ck) => (
          <option key={ck.id} value={ck.step}>@{ck.step.toLocaleString()}</option>
        ))}
      </select>
    </>
  );
}

export interface SampleCompareViewProps {
  runs: TrainingRunSummary[];
  runA: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  detailAState: RunDetailFetchState | null;
  stepA: number | null;
  onSelectRunA: (id: string) => void;
  onSelectStepA: (step: number) => void;
  runB: TrainingRunSummary | null;
  detailB: TrainingRunDetail | null;
  detailBState: RunDetailFetchState | null;
  stepB: number | null;
  onSelectRunB: (id: string) => void;
  onSelectStepB: (step: number) => void;
  onSwapRuns: () => void;
  hotCulprits: HotCulpritEntry[];
  comparisonRows: PromptComparisonRow[];
  filterEmptyMsg: string;
  isDeleting: (sample: TrainingSample | null) => boolean;
  onInspectCulprit: (imageId: string) => void;
  onOpenZoom: (key: string) => void;
}

export default function SampleCompareView(p: SampleCompareViewProps) {
  const compareNotesOnly =
    (!p.runA || p.runA.status === "notes_only") &&
    (!p.runB || p.runB.status === "notes_only");
  const compareErrorState =
    (p.detailAState?.isError && !p.detailA ? p.detailAState : null) ??
    (p.detailBState?.isError && !p.detailB ? p.detailBState : null);
  const compareLoading =
    (Boolean(p.detailAState?.isLoading) && !p.detailA) ||
    (Boolean(p.detailBState?.isLoading) && !p.detailB);

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <RunStepPicker
          side="A"
          runs={p.runs}
          run={p.runA}
          detail={p.detailA}
          step={p.stepA}
          onSelectRun={p.onSelectRunA}
          onSelectStep={p.onSelectStepA}
        />
        <button
          type="button"
          className="btn sm"
          onClick={p.onSwapRuns}
          title="Swap A and B"
          aria-label="Swap A and B"
        >
          <ArrowLeftRight size={13} />
        </button>
        <RunStepPicker
          side="B"
          runs={p.runs}
          run={p.runB}
          detail={p.detailB}
          step={p.stepB}
          onSelectRun={p.onSelectRunB}
          onSelectStep={p.onSelectStepB}
        />
      </div>

      {compareNotesOnly ? (
        <SampleEmptyNote text="Selected runs are notes-only and have no checkpoint sample images." />
      ) : compareErrorState ? (
        <SampleDetailErrorNote error={compareErrorState.error} onRetry={compareErrorState.refetch} />
      ) : compareLoading ? (
        <SampleEmptyNote text="Loading run details…" />
      ) : (
        <>
          <HotCulpritsStrip culprits={p.hotCulprits} onInspectCulprit={p.onInspectCulprit} />
          {p.comparisonRows.length === 0 ? (
            <SampleEmptyNote text={p.filterEmptyMsg} />
          ) : (
            <div className="flex flex-col gap-4">
              {p.comparisonRows.map((row) => (
                <PromptGroupCard
                  key={row.promptIndex}
                  index={row.promptIndex}
                  text={row.promptText}
                  seed={row.seed}
                  promptsDiffer={row.promptsDiffer}
                >
                  <div className="training-sample-grid">
                    <SampleCard
                      sample={row.sampleA}
                      badgeText={`A${p.stepA != null ? ` @${p.stepA}` : ""}`}
                      promptCaption={row.promptsDiffer ? row.promptTextA : undefined}
                      deleting={p.isDeleting(row.sampleA)}
                      onInspectCulprit={p.onInspectCulprit}
                      onZoom={(s) => p.onOpenZoom(`A:${s.id}`)}
                    />
                    <SampleCard
                      sample={row.sampleB}
                      badgeText={`B${p.stepB != null ? ` @${p.stepB}` : ""}`}
                      promptCaption={row.promptsDiffer ? row.promptTextB : undefined}
                      deleting={p.isDeleting(row.sampleB)}
                      onInspectCulprit={p.onInspectCulprit}
                      onZoom={(s) => p.onOpenZoom(`B:${s.id}`)}
                    />
                  </div>
                </PromptGroupCard>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}
