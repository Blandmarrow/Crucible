import { useMemo, useState } from "react";
import { AlertTriangle, Search } from "lucide-react";
import type { RunDetailFetchState } from "../../hooks/useTrainingPageState";
import type { CheckpointVerdict, TrainingRunDetail, TrainingRunSummary, TrainingSample } from "../../types/training";
import { aggregateHotCulprits } from "../../utils/trainingDiff";
import {
  buildPromptComparisonRows,
  buildStepPromptGroups,
  buildZoomSampleItems,
} from "../../utils/trainingSampleGroups";
import CheckpointNotesPanel from "./CheckpointNotesPanel";
import HotCulpritsStrip from "./HotCulpritsStrip";
import SampleCompareView, { SampleDetailErrorNote, SampleEmptyNote } from "./SampleCompareView";
import { SampleZoomModal } from "./SampleZoomModal";
import { PromptGroupCard, SampleCard } from "./TrainingSampleCard";

export type TrainingCompareMode = "compare" | "steps";

interface Props {
  runs: TrainingRunSummary[];
  compareMode: TrainingCompareMode;
  onCompareModeChange: (m: TrainingCompareMode) => void;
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
  stepRun: TrainingRunSummary | null;
  stepDetail: TrainingRunDetail | null;
  stepDetailState: RunDetailFetchState | null;
  onSelectStepRun: (id: string) => void;
  promptSearch: string;
  onPromptSearchChange: (v: string) => void;
  flaggedOnly: boolean;
  onFlaggedOnlyChange: (v: boolean) => void;
  deletingRunId: string | null;
  onInspectCulprit: (imageId: string) => void;
  onSaveCheckpointNotes: (runId: string, checkpointId: string, notes: string) => Promise<boolean>;
  onUpdateCheckpointVerdict: (runId: string, checkpointId: string, verdict: CheckpointVerdict | null) => Promise<boolean>;
}

export default function TrainingSampleComparison(p: Props) {
  const [zoomKey, setZoomKey] = useState<string | null>(null);
  const [pinnedSteps, setPinnedSteps] = useState<{ stepA: number | null; stepB: number | null } | null>(null);

  const effectiveStepA =
    pinnedSteps?.stepA != null && p.detailA?.checkpoints.some((c) => c.step === pinnedSteps.stepA)
      ? pinnedSteps.stepA
      : p.stepA;
  const effectiveStepB =
    pinnedSteps?.stepB != null && p.detailB?.checkpoints.some((c) => c.step === pinnedSteps.stepB)
      ? pinnedSteps.stepB
      : p.stepB;

  const ckA = useMemo(
    () => p.detailA?.checkpoints.find((c) => c.step === effectiveStepA) ?? null,
    [p.detailA, effectiveStepA],
  );
  const ckB = useMemo(
    () => p.detailB?.checkpoints.find((c) => c.step === effectiveStepB) ?? null,
    [p.detailB, effectiveStepB],
  );
  const searchLower = p.promptSearch.trim().toLowerCase();

  const comparisonRows = useMemo(
    () =>
      buildPromptComparisonRows(ckA, ckB).filter(
        (row) =>
          (!p.flaggedOnly || row.sampleA?.nn_flagged || row.sampleB?.nn_flagged) &&
          (!searchLower ||
            `${row.promptTextA} ${row.promptTextB} prompt #${row.promptIndex}`
              .toLowerCase()
              .includes(searchLower)),
      ),
    [ckA, ckB, p.flaggedOnly, searchLower],
  );

  const stepGroups = useMemo(
    () => buildStepPromptGroups(p.stepDetail?.checkpoints ?? [], p.flaggedOnly, searchLower),
    [p.stepDetail, p.flaggedOnly, searchLower],
  );

  const activeNotesSteps = useMemo(() => {
    const steps: number[] = [];
    if (p.stepDetail && p.runA?.id === p.stepDetail.id && effectiveStepA != null) steps.push(effectiveStepA);
    if (p.stepDetail && p.runB?.id === p.stepDetail.id && effectiveStepB != null) steps.push(effectiveStepB);
    return steps;
  }, [p.stepDetail, p.runA, p.runB, effectiveStepA, effectiveStepB]);

  const hotCulprits = useMemo(() => {
    if (p.compareMode === "compare") {
      const entries: { detail: TrainingRunDetail | null; runId: string; runName: string }[] = [];
      if (p.runA) entries.push({ detail: p.detailA, runId: p.runA.id, runName: p.runA.name });
      if (p.runB && p.runB.id !== p.runA?.id) entries.push({ detail: p.detailB, runId: p.runB.id, runName: p.runB.name });
      return aggregateHotCulprits(entries, p.deletingRunId);
    }
    if (!p.stepRun) return [];
    return aggregateHotCulprits(
      [{ detail: p.stepDetail, runId: p.stepRun.id, runName: p.stepRun.name }],
      p.deletingRunId,
    );
  }, [p.compareMode, p.runA, p.detailA, p.runB, p.detailB, p.stepRun, p.stepDetail, p.deletingRunId]);

  const zoomItems = useMemo(
    () =>
      buildZoomSampleItems({
        mode: p.compareMode,
        runAName: p.runA?.name,
        runBName: p.runB?.name,
        ckA,
        ckB,
        comparisonRows,
        stepRunName: p.stepRun?.name,
        stepCheckpoints: p.stepDetail?.checkpoints,
        stepGroups,
      }),
    [
      p.compareMode,
      p.runA?.name,
      p.runB?.name,
      p.stepRun?.name,
      p.stepDetail?.checkpoints,
      ckA,
      ckB,
      comparisonRows,
      stepGroups,
    ],
  );

  const zoomIndex = zoomKey ? zoomItems.findIndex((item) => item.key === zoomKey) : -1;
  const activeZoom = zoomIndex >= 0 ? zoomItems[zoomIndex] : null;
  const openCompareZoom = (key: string) => {
    setPinnedSteps({ stepA: p.stepA, stepB: p.stepB });
    setZoomKey(key);
  };
  const closeZoom = () => {
    setZoomKey(null);
    setPinnedSteps(null);
  };

  if (zoomKey !== null && zoomIndex === -1) {
    setZoomKey(null);
    setPinnedSteps(null);
  }

  const filterEmptyMsg = p.promptSearch.trim() || p.flaggedOnly
    ? "No samples match the current prompt or flagged filter."
    : "No checkpoint samples available for the selected steps.";
  const isDeleting = (sample: TrainingSample | null) =>
    p.deletingRunId != null && sample?.run_id === p.deletingRunId;

  return (
    <section className="panel" data-testid="training-sample-comparison">
      <div className="panel-h flex-wrap gap-3">
        <h3>Sample Comparison</h3>
        <div className="seg" role="tablist" aria-label="Sample comparison mode">
          <button type="button" role="tab" aria-selected={p.compareMode === "compare"} onClick={() => p.onCompareModeChange("compare")}>Compare A vs B</button>
          <button type="button" role="tab" aria-selected={p.compareMode === "steps"} onClick={() => p.onCompareModeChange("steps")}>Step progression</button>
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div className="relative flex items-center">
            <Search size={13} className="absolute left-2.5 text-fg-dim pointer-events-none" />
            <input type="search" className="input pl-7 w-48" placeholder="Filter prompts…" aria-label="Filter prompts" value={p.promptSearch} onChange={(e) => p.onPromptSearchChange(e.target.value)} />
          </div>
          <button type="button" className={p.flaggedOnly ? "chip on" : "chip"} aria-pressed={p.flaggedOnly} onClick={() => p.onFlaggedOnlyChange(!p.flaggedOnly)}>
            <AlertTriangle size={12} /> Flagged only
          </button>
        </div>
      </div>

      <div className="panel-b flex flex-col gap-4">
        {p.runs.length === 0 ? (
          <SampleEmptyNote text="Import a training run with sample images to compare checkpoints side by side." />
        ) : p.compareMode === "compare" ? (
          <SampleCompareView
            runs={p.runs} runA={p.runA} detailA={p.detailA} detailAState={p.detailAState} stepA={effectiveStepA}
            onSelectRunA={p.onSelectRunA} onSelectStepA={p.onSelectStepA}
            runB={p.runB} detailB={p.detailB} detailBState={p.detailBState} stepB={effectiveStepB}
            onSelectRunB={p.onSelectRunB} onSelectStepB={p.onSelectStepB}
            onSwapRuns={p.onSwapRuns} hotCulprits={hotCulprits} comparisonRows={comparisonRows}
            filterEmptyMsg={filterEmptyMsg} isDeleting={isDeleting}
            onInspectCulprit={p.onInspectCulprit} onOpenZoom={openCompareZoom}
          />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-fg-mute">Run</span>
              <select className="select max-w-[260px]" aria-label="Step progression run" value={p.stepRun?.id ?? ""} onChange={(e) => p.onSelectStepRun(e.target.value)}>
                {p.runs.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
              </select>
            </div>

            {p.stepRun?.status === "notes_only" ? (
              <SampleEmptyNote text="This is a notes-only run with no checkpoints or sample images." />
            ) : p.stepDetailState?.isError && !p.stepDetail ? (
              <SampleDetailErrorNote error={p.stepDetailState.error} onRetry={p.stepDetailState.refetch} />
            ) : p.stepDetailState?.isLoading && !p.stepDetail ? (
              <SampleEmptyNote text="Loading run details…" />
            ) : !p.stepDetail?.checkpoints.length ? (
              <SampleEmptyNote text="No checkpoints recorded for this run yet." />
            ) : (
              <>
                <CheckpointNotesPanel
                  runId={p.stepDetail.id}
                  checkpoints={p.stepDetail.checkpoints}
                  activeSteps={activeNotesSteps}
                  onSave={p.onSaveCheckpointNotes}
                  onUpdateVerdict={p.onUpdateCheckpointVerdict}
                />
                <HotCulpritsStrip culprits={hotCulprits} onInspectCulprit={p.onInspectCulprit} />
                {stepGroups.length === 0 ? (
                  <SampleEmptyNote text={filterEmptyMsg} />
                ) : (
                  <div className="flex flex-col gap-4">
                    {stepGroups.map((g) => (
                      <PromptGroupCard key={g.promptIndex} index={g.promptIndex} text={g.promptText} seed={g.seed}>
                        <div className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))" }}>
                          {g.items.map(({ step, sample }) => (
                            <SampleCard
                              key={sample.id} sample={sample} badgeText={`@${step}`} compact
                              deleting={isDeleting(sample)} onInspectCulprit={p.onInspectCulprit}
                              onZoom={(s) => { setPinnedSteps(null); setZoomKey(`step:${s.id}`); }}
                            />
                          ))}
                        </div>
                      </PromptGroupCard>
                    ))}
                  </div>
                )}
              </>
            )}
          </>
        )}
      </div>

      {activeZoom && (
        <SampleZoomModal
          sample={activeZoom.sample}
          checkpoint={activeZoom.checkpoint}
          label={activeZoom.label}
          badge={activeZoom.badge}
          pairedSample={activeZoom.pairedSample}
          pairedBadge={activeZoom.pairedBadge}
          pairedDeleting={isDeleting(activeZoom.pairedSample ?? null)}
          deleting={isDeleting(activeZoom.sample)}
          index={zoomIndex}
          total={zoomItems.length}
          onNavigate={(nextIdx) => setZoomKey(zoomItems[nextIdx]?.key ?? null)}
          onSaveCheckpointNotes={p.onSaveCheckpointNotes}
          onUpdateCheckpointVerdict={p.onUpdateCheckpointVerdict}
          onClose={closeZoom}
          onInspectCulprit={p.onInspectCulprit}
        />
      )}
    </section>
  );
}
