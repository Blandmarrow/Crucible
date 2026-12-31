import { useId } from "react";
import { AlertTriangle, CheckCircle2, FileWarning } from "lucide-react";
import type { DatasetExportRecord } from "../../api/export";
import type { Version } from "../../types";
import type {
  TrainingImportPreview,
  TrainingLossPoint,
  TrainingRunSummary,
} from "../../types/training";
import {
  formatHyperparamsChips,
  formatLossSource,
  getTrainingStatusMeta,
} from "../../utils/trainingFormat";

export interface RunLineageBinding {
  parentRunId: string;
  onParentRunIdChange: (v: string) => void;
  exportId: string;
  onExportIdChange: (v: string) => void;
  versionId: string;
  onVersionIdChange: (v: string) => void;
  existingRuns: TrainingRunSummary[];
  exports: DatasetExportRecord[];
  versions: Version[];
  exportVersionMismatch?: boolean;
}

export function RunLineageFields({ uid, lineage }: { uid: string; lineage: RunLineageBinding }) {
  const hasCurrentExport = !lineage.exportId || lineage.exports.some((e) => e.id === lineage.exportId);
  const hasCurrentVersion = !lineage.versionId || lineage.versions.some((v) => v.id === lineage.versionId);

  return (
    <div className="flex flex-col gap-2">
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
        <div>
          <label className="label" htmlFor={`${uid}-parent`}>Parent run</label>
          <select id={`${uid}-parent`} className="select w-full" value={lineage.parentRunId} onChange={(e) => lineage.onParentRunIdChange(e.target.value)}>
            <option value="">None</option>
            {lineage.existingRuns.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor={`${uid}-export`}>Export link</label>
          <select id={`${uid}-export`} className="select w-full" value={lineage.exportId} onChange={(e) => lineage.onExportIdChange(e.target.value)}>
            <option value="">None</option>
            {!hasCurrentExport && (
              <option value={lineage.exportId}>Linked export ({lineage.exportId.slice(0, 8)})</option>
            )}
            {lineage.exports.map((ex) => (
              <option key={ex.id} value={ex.id}>
                {ex.export_kind} · {ex.image_count} imgs ({ex.created_at.slice(0, 10)})
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor={`${uid}-version`}>Snapshot link</label>
          <select id={`${uid}-version`} className="select w-full" value={lineage.versionId} onChange={(e) => lineage.onVersionIdChange(e.target.value)}>
            <option value="">None</option>
            {!hasCurrentVersion && (
              <option value={lineage.versionId}>Linked snapshot ({lineage.versionId.slice(0, 8)})</option>
            )}
            {lineage.versions.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name || v.id.slice(0, 8)} ({v.image_count} imgs)
              </option>
            ))}
          </select>
        </div>
      </div>
      {lineage.exportVersionMismatch && (
        <div
          className="rounded border px-2.5 py-1.5 text-[11.5px] text-warn flex items-center gap-1.5"
          style={{
            borderColor: "color-mix(in srgb, var(--warn) 40%, transparent)",
            background: "color-mix(in srgb, var(--warn) 10%, transparent)",
          }}
        >
          <AlertTriangle size={12} className="shrink-0" />
          <span>The selected export was created from a different snapshot than the chosen Snapshot link.</span>
        </div>
      )}
    </div>
  );
}

export function NotesOnlyRunForm(p: {
  uid: string;
  disabled: boolean;
  notesName: string;
  onNotesNameChange: (v: string) => void;
  baseModel: string;
  onBaseModelChange: (v: string) => void;
  baseModelArch: string;
  onBaseModelArchChange: (v: string) => void;
  notesText: string;
  onNotesTextChange: (v: string) => void;
  lineage: RunLineageBinding;
}) {
  return (
    <div className="flex flex-col gap-3">
      <div>
        <label className="label" htmlFor={`${p.uid}-notes-name`}>Run name *</label>
        <input id={`${p.uid}-notes-name`} data-testid="notes-run-name" className="input" autoFocus disabled={p.disabled} placeholder="e.g. flux-lora-v3-experiment" value={p.notesName} onChange={(e) => p.onNotesNameChange(e.target.value)} />
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label className="label" htmlFor={`${p.uid}-bm`}>Base model (optional)</label>
          <input id={`${p.uid}-bm`} className="input" disabled={p.disabled} placeholder="e.g. black-forest-labs/FLUX.1-dev" value={p.baseModel} onChange={(e) => p.onBaseModelChange(e.target.value)} />
        </div>
        <div>
          <label className="label" htmlFor={`${p.uid}-arch`}>Architecture (optional)</label>
          <input id={`${p.uid}-arch`} className="input" disabled={p.disabled} placeholder="e.g. flux, sdxl, wan" value={p.baseModelArch} onChange={(e) => p.onBaseModelArchChange(e.target.value)} />
        </div>
      </div>
      <RunLineageFields uid={`${p.uid}-notes`} lineage={p.lineage} />
      <div>
        <label className="label" htmlFor={`${p.uid}-notes-body`}>Notes</label>
        <textarea id={`${p.uid}-notes-body`} data-testid="notes-run-notes" className="input" disabled={p.disabled} rows={4} placeholder="Record training settings, observations, or follow-up changes…" value={p.notesText} onChange={(e) => p.onNotesTextChange(e.target.value)} />
      </div>
    </div>
  );
}

function MiniLossSparkline({ points }: { points: TrainingLossPoint[] }) {
  if (points.length < 2) return null;
  const w = 140;
  const h = 28;
  const minX = points[0].step;
  const spanX = Math.max(1, points[points.length - 1].step - minX);
  let minY = Infinity;
  let maxY = -Infinity;
  for (const p of points) {
    if (p.loss < minY) minY = p.loss;
    if (p.loss > maxY) maxY = p.loss;
  }
  const spanY = Math.max(1e-9, maxY - minY);
  const path = points
    .map((p, i) => {
      const x = ((p.step - minX) / spanX) * (w - 4) + 2;
      const y = h - 3 - ((p.loss - minY) / spanY) * (h - 6);
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");

  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} className="shrink-0" aria-label="Loss curve preview">
      <path d={path} fill="none" stroke="var(--accent)" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

interface PreviewProps {
  datasetId: string;
  preview: TrainingImportPreview;
  runName: string;
  onRunNameChange: (v: string) => void;
  selectedSteps: Set<number>;
  onToggleStep: (step: number) => void;
  onSelectAllSteps: () => void;
  onClearAllSteps: () => void;
  notes: string;
  onNotesChange: (v: string) => void;
  lineage: RunLineageBinding;
}

export default function ImportPreviewSection(p: PreviewProps) {
  const uid = useId();
  const chips = formatHyperparamsChips(p.preview.parsed_hyperparams);
  const statusMeta = getTrainingStatusMeta(p.preview.status);
  const sidecar = p.preview.sidecar_link;
  const sameDataset = Boolean(sidecar?.matched_dataset && sidecar.dataset_id === p.datasetId);
  const matchedExport = sameDataset && Boolean(sidecar?.matched_export);
  const isWarn = Boolean(sidecar && (sidecar.stale || !sameDataset));

  return (
    <div className="flex flex-col gap-3 pt-3 border-t border-line">
      {sidecar ? (
        <div
          className="rounded border px-3 py-2 text-xs flex flex-col gap-1"
          style={{
            borderColor: isWarn
              ? "color-mix(in srgb, var(--warn) 45%, transparent)"
              : "color-mix(in srgb, var(--good) 40%, transparent)",
            background: isWarn
              ? "color-mix(in srgb, var(--warn) 10%, transparent)"
              : "color-mix(in srgb, var(--good) 8%, transparent)",
          }}
        >
          <div className="flex flex-wrap items-center gap-1.5">
            {isWarn ? (
              <FileWarning size={14} className="text-warn shrink-0" />
            ) : (
              <CheckCircle2 size={14} className="text-good shrink-0" />
            )}
            <span className="font-medium text-fg">.crucible-export.json receipt</span>
            {matchedExport && <span className="badge good">Matched export</span>}
            {!matchedExport && sameDataset && <span className="badge info">Matched dataset</span>}
            {!sameDataset && <span className="badge warn">Different dataset</span>}
            {sidecar.version_name && <span className="badge solid">Snapshot: {sidecar.version_name}</span>}
            {sidecar.version_dirty && <span className="badge warn">Dirty snapshot</span>}
            {sidecar.stale && <span className="badge warn">Stale sidecar</span>}
          </div>
          <div className="text-fg-mute flex flex-wrap gap-x-3 gap-y-0.5">
            {sidecar.export_kind && <span>Kind: {sidecar.export_kind}</span>}
            {sidecar.image_count != null && <span>{sidecar.image_count} images</span>}
            {sidecar.dataset_name && <span>Dataset: {sidecar.dataset_name}</span>}
          </div>
        </div>
      ) : (
        <div className="rounded border border-line bg-surface-2 px-3 py-2 text-xs text-fg-mute">
          No <code className="font-mono">.crucible-export.json</code> sidecar detected. Link an export or snapshot below if desired.
        </div>
      )}

      <div className="rounded border border-line bg-surface-2 p-3 flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className={`badge ${statusMeta.tone}`}>{statusMeta.label}</span>
          {p.preview.base_model && (
            <span className="font-mono text-fg truncate max-w-[300px]" title={p.preview.base_model}>
              {p.preview.base_model}
            </span>
          )}
          {p.preview.base_model_arch && <span className="badge solid">{p.preview.base_model_arch}</span>}
          <span className="ml-auto font-mono text-fg-mute">
            {p.preview.total_checkpoints} ckpts · {p.preview.total_samples} samples
          </span>
        </div>

        {chips.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {chips.map((c) => <span key={c} className="badge solid font-mono">{c}</span>)}
          </div>
        )}

        {p.preview.loss_summary && (
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-line text-xs">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-fg-mute">
              <span className="font-medium text-fg">Loss ({formatLossSource(p.preview.loss_summary.source)})</span>
              <span className="font-mono">{p.preview.loss_summary.total_steps.toLocaleString()} steps</span>
              {p.preview.loss_summary.min_loss != null && (
                <span className="font-mono">
                  min {p.preview.loss_summary.min_loss.toFixed(4)}
                  {p.preview.loss_summary.min_loss_step != null ? ` @${p.preview.loss_summary.min_loss_step}` : ""}
                </span>
              )}
              {p.preview.loss_summary.final_loss != null && (
                <span className="font-mono">final {p.preview.loss_summary.final_loss.toFixed(4)}</span>
              )}
            </div>
            {p.preview.loss_curve && p.preview.loss_curve.length >= 2 && (
              <MiniLossSparkline points={p.preview.loss_curve} />
            )}
          </div>
        )}
      </div>

      {p.preview.warnings.length > 0 && (
        <div
          className="rounded border px-3 py-2 text-xs text-warn flex flex-col gap-1"
          style={{
            borderColor: "color-mix(in srgb, var(--warn) 35%, transparent)",
            background: "color-mix(in srgb, var(--warn) 10%, transparent)",
          }}
        >
          <div className="font-medium flex items-center gap-1.5">
            <AlertTriangle size={13} />
            Warnings ({p.preview.warnings.length})
          </div>
          <ul className="m-0 pl-4 list-disc space-y-0.5 text-fg-mute">
            {p.preview.warnings.map((w, idx) => <li key={idx}>{w}</li>)}
          </ul>
        </div>
      )}

      {p.preview.checkpoints.length > 0 && (
        <div className="rounded border border-line bg-surface-2 p-2.5 flex flex-col gap-1.5">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="font-medium text-fg">
              Checkpoints ({p.selectedSteps.size} / {p.preview.checkpoints.length} selected)
            </span>
            <div className="flex items-center gap-2">
              <button type="button" className="link-btn text-xs" onClick={p.onSelectAllSteps}>All</button>
              <button type="button" className="link-btn text-xs" onClick={p.onClearAllSteps}>None</button>
            </div>
          </div>
          <div className="max-h-36 overflow-y-auto flex flex-col gap-0.5 pr-1">
            {p.preview.checkpoints.map((ck) => (
              <label key={ck.step} className="flex items-center gap-2 px-2 py-1 rounded hover:bg-surface-3 cursor-pointer text-xs">
                <input type="checkbox" className="checkbox" checked={p.selectedSteps.has(ck.step)} onChange={() => p.onToggleStep(ck.step)} />
                <span className="font-mono font-medium text-fg">step {ck.step.toLocaleString()}</span>
                {ck.step === 0 && <span className="badge solid">baseline</span>}
                <span className="text-fg-mute">{ck.sample_count} {ck.sample_count === 1 ? "sample" : "samples"}</span>
                {ck.loss_mean != null && <span className="font-mono text-fg-mute">loss {ck.loss_mean.toFixed(4)}</span>}
                {ck.filename && (
                  <span className="ml-auto font-mono text-[11px] text-fg-dim truncate max-w-[170px]" title={ck.filename}>
                    {ck.filename}
                  </span>
                )}
              </label>
            ))}
          </div>
        </div>
      )}

      <div>
        <label className="label" htmlFor={`${uid}-name`}>Run name</label>
        <input id={`${uid}-name`} className="input" value={p.runName} onChange={(e) => p.onRunNameChange(e.target.value)} placeholder={p.preview.name} />
      </div>

      <RunLineageFields uid={uid} lineage={p.lineage} />

      <div>
        <label className="label" htmlFor={`${uid}-notes`}>Initial notes (optional)</label>
        <textarea
          id={`${uid}-notes`}
          className="input"
          rows={2}
          value={p.notes}
          onChange={(e) => p.onNotesChange(e.target.value)}
          placeholder="Hypothesis, trigger word, observations…"
        />
      </div>
    </div>
  );
}
