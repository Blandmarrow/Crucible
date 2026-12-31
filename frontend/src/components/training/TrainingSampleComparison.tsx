import { useEffect, useMemo, useState } from "react";
import { ArrowLeftRight, AlertTriangle, Search } from "lucide-react";
import type { RunDetailFetchState } from "../../hooks/useTrainingPageState";
import type {
  TrainingRunDetail,
  TrainingRunSummary,
  TrainingSample,
} from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import { buildPromptComparisonRows } from "../../utils/trainingFormat";
import CheckpointNotesPanel from "./CheckpointNotesPanel";
import { SampleZoomModal, type ZoomSampleItem } from "./SampleZoomModal";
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
}

function EmptyNote({ text }: { text: string }) {
  return <div className="py-8 text-center text-sm text-fg-mute">{text}</div>;
}

function DetailErrorNote({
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
      <span className={`badge ${p.side === "A" ? "accent-fill" : "training-badge-b"} font-mono`}>{p.side}</span>
      <select className="select max-w-[200px]" aria-label={`Run ${p.side}`} value={p.run?.id ?? ""} onChange={(e) => p.onSelectRun(e.target.value)}>
        {p.runs.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
      </select>
      <select className="select max-w-[140px] font-mono" aria-label={`Step ${p.side}`} value={p.step ?? ""} disabled={!p.detail?.checkpoints.length} onChange={(e) => p.onSelectStep(Number(e.target.value))}>
        {(p.detail?.checkpoints ?? []).map((ck) => <option key={ck.id} value={ck.step}>@{ck.step.toLocaleString()}</option>)}
      </select>
    </>
  );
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

  const stepGroups = useMemo(() => {
    const map = new Map<number, { promptIndex: number; promptText: string; seed: number | null; items: { step: number; sample: TrainingSample }[] }>();
    for (const ck of p.stepDetail?.checkpoints ?? []) {
      for (const sample of ck.samples) {
        if (p.flaggedOnly && !sample.nn_flagged) continue;
        const entry = map.get(sample.prompt_index) ?? { promptIndex: sample.prompt_index, promptText: sample.prompt_text, seed: sample.seed, items: [] };
        if (!entry.promptText && sample.prompt_text) entry.promptText = sample.prompt_text;
        if (entry.seed == null && sample.seed != null) entry.seed = sample.seed;
        entry.items.push({ step: ck.step, sample });
        map.set(sample.prompt_index, entry);
      }
    }
    return [...map.values()]
      .sort((a, b) => a.promptIndex - b.promptIndex)
      .filter((g) => !searchLower || `${g.promptText} prompt #${g.promptIndex}`.toLowerCase().includes(searchLower));
  }, [p.stepDetail, p.flaggedOnly, searchLower]);

  const zoomItems = useMemo<ZoomSampleItem[]>(() => {
    const items: ZoomSampleItem[] = [];
    if (p.compareMode === "compare") {
      const nameA = p.runA?.name ?? "Run A";
      const nameB = p.runB?.name ?? "Run B";
      for (const row of comparisonRows) {
        if (row.sampleA) {
          items.push({
            key: `A:${row.sampleA.id}`,
            sample: row.sampleA,
            checkpoint: ckA,
            label: `A · ${nameA} @${row.sampleA.step} — #${row.sampleA.prompt_index}`,
          });
        }
        if (row.sampleB) {
          items.push({
            key: `B:${row.sampleB.id}`,
            sample: row.sampleB,
            checkpoint: ckB,
            label: `B · ${nameB} @${row.sampleB.step} — #${row.sampleB.prompt_index}`,
          });
        }
      }
    } else {
      const runName = p.stepRun?.name ?? "Run";
      const ckById = new Map((p.stepDetail?.checkpoints ?? []).map((ck) => [ck.id, ck]));
      for (const g of stepGroups) {
        for (const { sample } of g.items) {
          items.push({
            key: `step:${sample.id}`,
            sample,
            checkpoint: ckById.get(sample.checkpoint_id) ?? null,
            label: `${runName} @${sample.step} — #${sample.prompt_index}`,
          });
        }
      }
    }
    return items;
  }, [
    p.compareMode,
    p.runA?.name,
    p.runB?.name,
    p.stepRun?.name,
    p.stepDetail?.checkpoints,
    ckA,
    ckB,
    comparisonRows,
    stepGroups,
  ]);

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

  useEffect(() => {
    if (zoomKey !== null && zoomIndex === -1) {
      setZoomKey(null);
      setPinnedSteps(null);
    }
  }, [zoomKey, zoomIndex]);

  const compareNotesOnly = (!p.runA || p.runA.status === "notes_only") && (!p.runB || p.runB.status === "notes_only");
  const compareErrorState =
    (p.detailAState?.isError && !p.detailA ? p.detailAState : null) ??
    (p.detailBState?.isError && !p.detailB ? p.detailBState : null);
  const compareLoading =
    (Boolean(p.detailAState?.isLoading) && !p.detailA) ||
    (Boolean(p.detailBState?.isLoading) && !p.detailB);

  const filterEmptyMsg = p.promptSearch.trim() || p.flaggedOnly
    ? "No samples match the current prompt or flagged filter."
    : "No checkpoint samples available for the selected steps.";
  const isDeleting = (sample: TrainingSample | null) => p.deletingRunId != null && sample?.run_id === p.deletingRunId;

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
          <EmptyNote text="Import a training run with sample images to compare checkpoints side by side." />
        ) : p.compareMode === "compare" ? (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <RunStepPicker side="A" runs={p.runs} run={p.runA} detail={p.detailA} step={effectiveStepA} onSelectRun={p.onSelectRunA} onSelectStep={p.onSelectStepA} />
              <button type="button" className="btn sm" onClick={p.onSwapRuns} title="Swap A and B" aria-label="Swap A and B"><ArrowLeftRight size={13} /></button>
              <RunStepPicker side="B" runs={p.runs} run={p.runB} detail={p.detailB} step={effectiveStepB} onSelectRun={p.onSelectRunB} onSelectStep={p.onSelectStepB} />
            </div>

            {compareNotesOnly ? (
              <EmptyNote text="Selected runs are notes-only and have no checkpoint sample images." />
            ) : compareErrorState ? (
              <DetailErrorNote error={compareErrorState.error} onRetry={compareErrorState.refetch} />
            ) : compareLoading ? (
              <EmptyNote text="Loading run details…" />
            ) : comparisonRows.length === 0 ? (
              <EmptyNote text={filterEmptyMsg} />
            ) : (
              <div className="flex flex-col gap-4">
                {comparisonRows.map((row) => (
                  <PromptGroupCard
                    key={row.promptIndex}
                    index={row.promptIndex}
                    text={row.promptText}
                    seed={row.seed}
                    promptsDiffer={row.promptsDiffer}
                  >
                    <div className="training-sample-grid">
                      <SampleCard
                        sample={row.sampleA} badgeText={`A${effectiveStepA != null ? ` @${effectiveStepA}` : ""}`}
                        promptCaption={row.promptsDiffer ? row.promptTextA : undefined}
                        deleting={isDeleting(row.sampleA)} onInspectCulprit={p.onInspectCulprit}
                        onZoom={(s) => openCompareZoom(`A:${s.id}`)}
                      />
                      <SampleCard
                        sample={row.sampleB} badgeText={`B${effectiveStepB != null ? ` @${effectiveStepB}` : ""}`}
                        promptCaption={row.promptsDiffer ? row.promptTextB : undefined}
                        deleting={isDeleting(row.sampleB)} onInspectCulprit={p.onInspectCulprit}
                        onZoom={(s) => openCompareZoom(`B:${s.id}`)}
                      />
                    </div>
                  </PromptGroupCard>
                ))}
              </div>
            )}
          </>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-fg-mute">Run</span>
              <select className="select max-w-[260px]" aria-label="Step progression run" value={p.stepRun?.id ?? ""} onChange={(e) => p.onSelectStepRun(e.target.value)}>
                {p.runs.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
              </select>
            </div>

            {p.stepRun?.status === "notes_only" ? (
              <EmptyNote text="This is a notes-only run with no checkpoints or sample images." />
            ) : p.stepDetailState?.isError && !p.stepDetail ? (
              <DetailErrorNote error={p.stepDetailState.error} onRetry={p.stepDetailState.refetch} />
            ) : p.stepDetailState?.isLoading && !p.stepDetail ? (
              <EmptyNote text="Loading run details…" />
            ) : !p.stepDetail?.checkpoints.length ? (
              <EmptyNote text="No checkpoints recorded for this run yet." />
            ) : (
              <>
                <CheckpointNotesPanel
                  runId={p.stepDetail.id}
                  checkpoints={p.stepDetail.checkpoints}
                  onSave={p.onSaveCheckpointNotes}
                />
                {stepGroups.length === 0 ? (
                  <EmptyNote text={filterEmptyMsg} />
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
          deleting={isDeleting(activeZoom.sample)}
          index={zoomIndex}
          total={zoomItems.length}
          onNavigate={(nextIdx) => setZoomKey(zoomItems[nextIdx]?.key ?? null)}
          onSaveCheckpointNotes={p.onSaveCheckpointNotes}
          onClose={closeZoom}
          onInspectCulprit={p.onInspectCulprit}
        />
      )}
    </section>
  );
}
