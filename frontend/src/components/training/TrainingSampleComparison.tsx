import { useMemo, useState } from "react";
import { ArrowLeftRight, AlertTriangle, Search } from "lucide-react";
import type { RunDetailFetchState } from "../../hooks/useTrainingPageState";
import type {
  TrainingCheckpoint,
  TrainingRunDetail,
  TrainingRunSummary,
  TrainingSample,
} from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import { buildPromptComparisonRows } from "../../utils/trainingFormat";
import InlineNoteEditor from "./InlineNoteEditor";
import { PromptGroupCard, SampleCard, SampleZoomModal } from "./TrainingSampleCard";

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

function CheckpointNoteCard(p: {
  runId: string;
  checkpoint: TrainingCheckpoint;
  onSave: (runId: string, checkpointId: string, notes: string) => Promise<boolean>;
}) {
  const { checkpoint } = p;
  const meta = [
    checkpoint.epoch != null ? `ep ${checkpoint.epoch}` : null,
    checkpoint.loss_mean != null ? `loss ${checkpoint.loss_mean.toFixed(4)}` : null,
  ].filter(Boolean).join(" · ");

  return (
    <div className="rounded border border-line bg-surface-2 p-2.5 flex flex-col gap-1.5 min-w-[200px]">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="font-mono font-semibold text-fg">@{checkpoint.step.toLocaleString()}</span>
        {meta && <span className="font-mono text-[11px] text-fg-mute">{meta}</span>}
      </div>
      {checkpoint.filename && (
        <div className="font-mono text-[11px] text-fg-dim truncate" title={checkpoint.filename}>{checkpoint.filename}</div>
      )}
      <InlineNoteEditor
        className="training-ck-note-input text-xs"
        testId={`checkpoint-note-${checkpoint.step}`}
        ariaLabel={`Notes for step ${checkpoint.step}`}
        placeholder="Checkpoint notes…"
        notes={checkpoint.notes}
        onSave={(val) => p.onSave(p.runId, checkpoint.id, val)}
      />
    </div>
  );
}

export default function TrainingSampleComparison(p: Props) {
  const [zoom, setZoom] = useState<{ sample: TrainingSample; label: string } | null>(null);
  const activeZoom = zoom && p.runs.some((r) => r.id === zoom.sample.run_id) ? zoom : null;
  if (zoom && !activeZoom) setZoom(null);

  const ckA = useMemo(() => p.detailA?.checkpoints.find((c) => c.step === p.stepA) ?? null, [p.detailA, p.stepA]);
  const ckB = useMemo(() => p.detailB?.checkpoints.find((c) => c.step === p.stepB) ?? null, [p.detailB, p.stepB]);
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
              <RunStepPicker side="A" runs={p.runs} run={p.runA} detail={p.detailA} step={p.stepA} onSelectRun={p.onSelectRunA} onSelectStep={p.onSelectStepA} />
              <button type="button" className="btn sm" onClick={p.onSwapRuns} title="Swap A and B" aria-label="Swap A and B"><ArrowLeftRight size={13} /></button>
              <RunStepPicker side="B" runs={p.runs} run={p.runB} detail={p.detailB} step={p.stepB} onSelectRun={p.onSelectRunB} onSelectStep={p.onSelectStepB} />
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
                        sample={row.sampleA} badgeText={`A${p.stepA != null ? ` @${p.stepA}` : ""}`}
                        promptCaption={row.promptsDiffer ? row.promptTextA : undefined}
                        deleting={isDeleting(row.sampleA)} onInspectCulprit={p.onInspectCulprit}
                        onZoom={(s) => setZoom({ sample: s, label: `${p.runA?.name ?? "Run A"} @${s.step} — #${s.prompt_index}` })}
                      />
                      <SampleCard
                        sample={row.sampleB} badgeText={`B${p.stepB != null ? ` @${p.stepB}` : ""}`}
                        promptCaption={row.promptsDiffer ? row.promptTextB : undefined}
                        deleting={isDeleting(row.sampleB)} onInspectCulprit={p.onInspectCulprit}
                        onZoom={(s) => setZoom({ sample: s, label: `${p.runB?.name ?? "Run B"} @${s.step} — #${s.prompt_index}` })}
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
                <div className="flex gap-2.5 overflow-x-auto pb-1">
                  {p.stepDetail.checkpoints.map((ck) => (
                    <CheckpointNoteCard key={ck.id} runId={p.stepDetail!.id} checkpoint={ck} onSave={p.onSaveCheckpointNotes} />
                  ))}
                </div>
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
                              onZoom={(s) => setZoom({ sample: s, label: `${p.stepRun?.name ?? "Run"} @${s.step} — #${s.prompt_index}` })}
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
          label={activeZoom.label}
          deleting={isDeleting(activeZoom.sample)}
          onClose={() => setZoom(null)}
          onInspectCulprit={p.onInspectCulprit}
        />
      )}
    </section>
  );
}
