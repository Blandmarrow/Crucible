import { useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowLeftRight, AlertTriangle, Maximize2, Search, X } from "lucide-react";
import { trainingSampleFileUrl } from "../../api/training";
import type {
  TrainingCheckpoint,
  TrainingRunDetail,
  TrainingRunSummary,
  TrainingSample,
} from "../../types/training";
import { buildPromptComparisonRows } from "../../utils/trainingFormat";
import ModalShell from "../common/ModalShell";

export type TrainingCompareMode = "compare" | "steps";

interface Props {
  runs: TrainingRunSummary[];
  compareMode: TrainingCompareMode;
  onCompareModeChange: (m: TrainingCompareMode) => void;
  runA: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  stepA: number | null;
  onSelectRunA: (id: string) => void;
  onSelectStepA: (step: number) => void;
  runB: TrainingRunSummary | null;
  detailB: TrainingRunDetail | null;
  stepB: number | null;
  onSelectRunB: (id: string) => void;
  onSelectStepB: (step: number) => void;
  onSwapRuns: () => void;
  stepRun: TrainingRunSummary | null;
  stepDetail: TrainingRunDetail | null;
  onSelectStepRun: (id: string) => void;
  promptSearch: string;
  onPromptSearchChange: (v: string) => void;
  flaggedOnly: boolean;
  onFlaggedOnlyChange: (v: boolean) => void;
  deletingRunId: string | null;
  onInspectCulprit: (imageId: string) => void;
  onSaveCheckpointNotes: (runId: string, checkpointId: string, notes: string) => void;
}

const SCRIM_BG = { background: "rgba(0, 0, 0, 0.72)" };

function EmptyNote({ text }: { text: string }) {
  return <div className="py-8 text-center text-sm text-fg-mute">{text}</div>;
}

function PromptGroupCard(p: { index: number; text: string; seed: number | null; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-line bg-surface p-3 flex flex-col gap-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
        <span className="font-medium text-fg">
          <span className="font-mono text-fg-dim mr-2">#{p.index}</span>
          {p.text || "(no prompt text)"}
        </span>
        {p.seed != null && <span className="font-mono text-fg-dim shrink-0">seed {p.seed}</span>}
      </div>
      {p.children}
    </div>
  );
}

function sampleMetaLine(s: TrainingSample, includeCosine = false): string {
  return [
    s.seed != null ? `seed ${s.seed}` : "no seed",
    s.width && s.height ? `${s.width}×${s.height}` : null,
    includeCosine ? (s.nn_cosine != null ? `cos ${s.nn_cosine.toFixed(3)}` : "unchecked") : null,
  ].filter(Boolean).join(" · ");
}

function SampleCard(p: {
  sample: TrainingSample | null;
  badgeText: string;
  deleting: boolean;
  onZoom: (s: TrainingSample) => void;
  onInspectCulprit: (imageId: string) => void;
  compact?: boolean;
}) {
  const { sample } = p;
  if (!sample) {
    return (
      <div className="flex items-center justify-center rounded border border-dashed border-line bg-surface-2 text-fg-dim text-xs" style={{ minHeight: p.compact ? 160 : 220 }}>
        No sample for {p.badgeText}
      </div>
    );
  }

  const cosLabel = sample.nn_cosine != null ? `cos ${sample.nn_cosine.toFixed(2)}` : "unchecked";
  const cosColor = sample.nn_flagged ? "var(--warn)" : sample.nn_cosine != null ? "var(--fg)" : "var(--fg-mute)";

  return (
    <div className="flex flex-col rounded border border-line bg-surface-2 overflow-hidden">
      <div className="relative flex items-center justify-center bg-bg overflow-hidden" style={{ aspectRatio: p.compact ? "1 / 1" : "4 / 3", maxHeight: p.compact ? 240 : 340 }}>
        {p.deleting ? (
          <div className="flex items-center justify-center w-full h-full text-xs text-fg-mute">Removing…</div>
        ) : (
          <button type="button" onClick={() => p.onZoom(sample)} className="w-full h-full flex items-center justify-center bg-transparent border-0 p-0 cursor-zoom-in group" title="Click to zoom">
            <img src={trainingSampleFileUrl(sample.id, sample.rel_path)} alt={sample.prompt_text || `Step ${sample.step} prompt ${sample.prompt_index}`} loading="lazy" className="max-w-full max-h-full object-contain" />
            <span className="on-media absolute bottom-2 right-2 opacity-0 group-hover:opacity-100 transition-opacity rounded px-1.5 py-1 text-fg" style={SCRIM_BG}>
              <Maximize2 size={12} />
            </span>
          </button>
        )}

        <div className="on-media pointer-events-none absolute top-2 left-2 right-2 flex items-center justify-between gap-1.5">
          <span className="rounded px-1.5 py-0.5 text-[11px] font-mono font-medium text-fg" style={SCRIM_BG}>{p.badgeText}</span>
          <span className="rounded px-1.5 py-0.5 text-[11px] font-mono font-medium flex items-center gap-1" style={{ ...SCRIM_BG, color: cosColor }}>
            {sample.nn_flagged && <AlertTriangle size={11} />}
            {cosLabel}
          </span>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 border-t border-line text-[11.5px] text-fg-mute">
        <span className="font-mono truncate">{sampleMetaLine(sample)}</span>
        {sample.nn_image_id && (
          <button type="button" className="link-btn text-[11.5px] shrink-0" onClick={() => p.onInspectCulprit(sample.nn_image_id!)}>Inspect culprit</button>
        )}
      </div>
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
  onSave: (runId: string, checkpointId: string, notes: string) => void;
}) {
  const { checkpoint } = p;
  const [draft, setDraft] = useState<string | null>(null);
  const skipBlur = useRef(false);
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
      <input
        type="text"
        className="input text-xs"
        data-testid={`checkpoint-note-${checkpoint.step}`}
        aria-label={`Notes for step ${checkpoint.step}`}
        placeholder="Checkpoint notes…"
        value={draft ?? checkpoint.notes}
        onFocus={() => { skipBlur.current = false; setDraft(checkpoint.notes); }}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => {
          if (!skipBlur.current && draft !== null && draft !== checkpoint.notes) p.onSave(p.runId, checkpoint.id, draft);
          skipBlur.current = false;
          setDraft(null);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") skipBlur.current = true;
          if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur();
        }}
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
          (!searchLower || `${row.promptText} prompt #${row.promptIndex}`.toLowerCase().includes(searchLower)),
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
            ) : comparisonRows.length === 0 ? (
              <EmptyNote text={filterEmptyMsg} />
            ) : (
              <div className="flex flex-col gap-4">
                {comparisonRows.map((row) => (
                  <PromptGroupCard key={row.promptIndex} index={row.promptIndex} text={row.promptText} seed={row.seed}>
                    <div className="training-sample-grid">
                      <SampleCard
                        sample={row.sampleA} badgeText={`A${p.stepA != null ? ` @${p.stepA}` : ""}`}
                        deleting={isDeleting(row.sampleA)} onInspectCulprit={p.onInspectCulprit}
                        onZoom={(s) => setZoom({ sample: s, label: `${p.runA?.name ?? "Run A"} @${s.step} — #${s.prompt_index}` })}
                      />
                      <SampleCard
                        sample={row.sampleB} badgeText={`B${p.stepB != null ? ` @${p.stepB}` : ""}`}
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
        <ModalShell label={activeZoom.label} onClose={() => setZoom(null)} closeOnBackdrop style={{ maxWidth: 920, width: "92vw" }}>
          <div className="flex items-center justify-between gap-3 mb-3">
            <h3 className="m-0 truncate">{activeZoom.label}</h3>
            <button type="button" className="icon-btn" aria-label="Close zoom" onClick={() => setZoom(null)}><X size={16} /></button>
          </div>
          <div className="flex items-center justify-center bg-bg rounded border border-line overflow-hidden mb-3 min-h-[240px]">
            {isDeleting(activeZoom.sample) ? (
              <div className="py-16 text-sm text-fg-mute">Removing…</div>
            ) : (
              <img src={trainingSampleFileUrl(activeZoom.sample.id, activeZoom.sample.rel_path)} alt={activeZoom.sample.prompt_text || activeZoom.label} className="max-w-full max-h-[70vh] object-contain" />
            )}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-fg-mute">
            <div className="min-w-0 flex-1">
              {activeZoom.sample.prompt_text && <div className="text-fg mb-1">{activeZoom.sample.prompt_text}</div>}
              <div className="font-mono">{sampleMetaLine(activeZoom.sample, true)}</div>
            </div>
            {activeZoom.sample.nn_image_id && (
              <button type="button" className="btn sm" onClick={() => { const id = activeZoom.sample.nn_image_id!; setZoom(null); p.onInspectCulprit(id); }}>
                Inspect culprit
              </button>
            )}
          </div>
        </ModalShell>
      )}
    </section>
  );
}
