import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Check, Copy, ShieldAlert, X } from "lucide-react";
import { datasetExportsKey, exportApi } from "../../api/export";
import { trainingApi, trainingRunDetailKey } from "../../api/training";
import { versioningApi } from "../../api/versioning";
import type {
  TrainingRunDetail,
  TrainingRunStatus,
  TrainingRunSummary,
} from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import { copyText } from "../../utils/clipboard";
import ConfirmDialog from "../common/ConfirmDialog";
import ModalShell from "../common/ModalShell";
import NumberField from "../common/NumberField";

const STATUS_OPTIONS: readonly { value: TrainingRunStatus; label: string }[] = [
  { value: "running", label: "Running" },
  { value: "completed", label: "Completed" },
  { value: "stopped", label: "Stopped" },
  { value: "failed", label: "Failed" },
  { value: "notes_only", label: "Notes only" },
];

function ModalHeader({
  title,
  onClose,
  disabled = false,
}: {
  title: string;
  onClose: () => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <h3 className="m-0 truncate">{title}</h3>
      <button type="button" className="icon-btn" aria-label="Close" disabled={disabled} onClick={onClose}>
        <X size={15} />
      </button>
    </div>
  );
}

function ErrorBanner({ message }: { message: string }) {
  return (
    <div role="alert" className="rounded border border-bad/40 bg-bad-bg px-3 py-2 text-xs text-bad flex items-start gap-2">
      <AlertCircle size={14} className="shrink-0 mt-0.5" />
      <span>{message}</span>
    </div>
  );
}

export function RawConfigModal({
  runId,
  runName,
  onClose,
}: {
  runId: string;
  runName: string;
  onClose: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const { data, isLoading, error } = useQuery({
    queryKey: trainingRunDetailKey(runId, true),
    queryFn: () => trainingApi.getRun(runId, true),
  });
  const rawText = data?.raw_config_text ?? "";

  async function handleCopy() {
    if (!rawText) return;
    if (await copyText(rawText)) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  }

  return (
    <ModalShell label={`Raw config — ${runName}`} onClose={onClose} closeOnBackdrop style={{ maxWidth: 740, width: "95vw" }}>
      <div className="flex flex-col gap-3">
        <ModalHeader title={`Raw Config — ${runName}`} onClose={onClose} />

        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="badge warn" data-testid="raw-config-privacy-badge">
            <ShieldAlert size={12} /> Local UI only — never sent to Analyst
          </span>
          <button type="button" className="btn sm" disabled={!rawText} onClick={handleCopy}>
            {copied ? <Check size={12} /> : <Copy size={12} />}
            {copied ? "Copied" : "Copy"}
          </button>
        </div>

        {isLoading ? (
          <div className="py-10 text-center text-xs text-fg-mute">Loading raw config…</div>
        ) : error ? (
          <ErrorBanner message={apiErrorDetail(error, "Failed to load raw config.")} />
        ) : !rawText ? (
          <div className="py-10 text-center text-xs text-fg-mute">No raw configuration file was captured for this run.</div>
        ) : (
          <pre className="m-0 font-mono text-xs bg-surface-2 border border-line rounded p-3 overflow-auto max-h-[60vh] whitespace-pre text-fg">
            {rawText}
          </pre>
        )}

        <div className="flex justify-end pt-1">
          <button type="button" className="btn" onClick={onClose}>Close</button>
        </div>
      </div>
    </ModalShell>
  );
}

export function EditRunModal({
  datasetId,
  run,
  existingRuns,
  onClose,
  onSaved,
}: {
  datasetId: string;
  run: TrainingRunSummary;
  existingRuns: TrainingRunSummary[];
  onClose: () => void;
  onSaved: (updated: TrainingRunDetail) => void;
}) {
  const uid = useId();
  const [name, setName] = useState(run.name);
  const [status, setStatus] = useState<TrainingRunStatus>(run.status);
  const [parentRunId, setParentRunId] = useState(run.parent_run_id ?? "");
  const [exportId, setExportId] = useState(run.export_id ?? "");
  const [versionId, setVersionId] = useState(run.version_id ?? "");
  const [baseModel, setBaseModel] = useState(run.base_model ?? "");
  const [baseModelArch, setBaseModelArch] = useState(run.base_model_arch ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { data: exports = [] } = useQuery({
    queryKey: [...datasetExportsKey(datasetId), 100],
    queryFn: () => exportApi.listExports(datasetId, 100),
  });
  const { data: versions = [] } = useQuery({
    queryKey: ["versions", datasetId],
    queryFn: () => versioningApi.listVersions(datasetId),
  });

  const parentChoices = existingRuns.filter((r) => r.id !== run.id);
  const hasCurrentExport = !exportId || exports.some((e) => e.id === exportId);
  const hasCurrentVersion = !versionId || versions.some((v) => v.id === versionId);
  const chosenExport = exports.find((e) => e.id === exportId) ?? null;

  const handleClose = () => {
    if (!saving) onClose();
  };

  const handleVersionChange = (nextVersionId: string) => {
    setVersionId(nextVersionId);
    if (exportId && nextVersionId && chosenExport?.version_id && chosenExport.version_id !== nextVersionId) {
      setExportId("");
    }
  };

  async function handleSave() {
    if (!name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      const linkChanged =
        exportId !== (run.export_id ?? "") || versionId !== (run.version_id ?? "");
      const nextVersionDirty = linkChanged
        ? (chosenExport && (versionId || null) === (chosenExport.version_id ?? null)
            ? chosenExport.version_dirty
            : null)
        : undefined;
      const updated = await trainingApi.updateRun(run.id, {
        name: name.trim(),
        status,
        parent_run_id: parentRunId || null,
        export_id: exportId || null,
        version_id: versionId || null,
        ...(linkChanged ? { version_dirty: nextVersionDirty } : {}),
        base_model: baseModel.trim() || null,
        base_model_arch: baseModelArch.trim() || null,
      });
      onSaved(updated);
    } catch (err) {
      setError(apiErrorDetail(err, "Failed to update training run."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <ModalShell label={`Edit run — ${run.name}`} onClose={handleClose} style={{ maxWidth: 520, width: "95vw" }}>
      <div className="flex flex-col gap-3">
        <ModalHeader title="Edit Training Run" onClose={handleClose} disabled={saving} />
        {error && <ErrorBanner message={error} />}

        <div>
          <label className="label" htmlFor={`${uid}-name`}>Run name *</label>
          <input id={`${uid}-name`} className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor={`${uid}-status`}>Status</label>
            <select id={`${uid}-status`} className="select w-full" value={status} onChange={(e) => setStatus(e.target.value as TrainingRunStatus)}>
              {STATUS_OPTIONS.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
            </select>
          </div>
          <div>
            <label className="label" htmlFor={`${uid}-parent`}>Parent run</label>
            <select id={`${uid}-parent`} className="select w-full" value={parentRunId} onChange={(e) => setParentRunId(e.target.value)}>
              <option value="">None</option>
              {parentChoices.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </div>
          <div>
            <label className="label" htmlFor={`${uid}-export`}>Export link</label>
            <select id={`${uid}-export`} className="select w-full" value={exportId} onChange={(e) => setExportId(e.target.value)}>
              <option value="">None</option>
              {!hasCurrentExport && <option value={exportId}>Linked export ({exportId.slice(0, 8)})</option>}
              {exports.map((ex) => (
                <option key={ex.id} value={ex.id}>{ex.export_kind} · {ex.image_count} imgs ({ex.created_at.slice(0, 10)})</option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor={`${uid}-version`}>Snapshot link</label>
            <select id={`${uid}-version`} className="select w-full" value={versionId} onChange={(e) => handleVersionChange(e.target.value)}>
              <option value="">None</option>
              {!hasCurrentVersion && <option value={versionId}>{run.version_name || `Snapshot (${versionId.slice(0, 8)})`}</option>}
              {versions.map((v) => (
                <option key={v.id} value={v.id}>{v.name || v.id.slice(0, 8)} ({v.image_count} imgs)</option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor={`${uid}-bm`}>Base model</label>
            <input id={`${uid}-bm`} className="input" value={baseModel} onChange={(e) => setBaseModel(e.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor={`${uid}-arch`}>Architecture</label>
            <input id={`${uid}-arch`} className="input" value={baseModelArch} onChange={(e) => setBaseModelArch(e.target.value)} />
          </div>
        </div>

        <div className="flex justify-end gap-2 pt-2 border-t border-line">
          <button type="button" className="btn ghost" disabled={saving} onClick={handleClose}>Cancel</button>
          <button type="button" className="btn primary" disabled={!name.trim() || saving} onClick={handleSave}>
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </ModalShell>
  );
}

export function ClipCheckModal({
  run,
  onClose,
  onStarted,
}: {
  run: TrainingRunSummary;
  onClose: () => void;
  onStarted: (jobId: string, runName: string) => void;
}) {
  const uid = useId();
  const [threshold, setThreshold] = useState<number>(run.memorization_threshold ?? 0.92);
  const [forceReembed, setForceReembed] = useState(false);
  const [label, setLabel] = useState("");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const corpusSourceHint = run.export_id
    ? "Export corpus (frozen export image set)"
    : run.version_id
      ? `Snapshot corpus (${run.version_name || run.version_id.slice(0, 8)})`
      : "Live dataset corpus (no export or snapshot linked)";

  async function handleStart() {
    setStarting(true);
    setError(null);
    try {
      const res = await trainingApi.startMemorizationCheck(run.id, {
        threshold,
        force_reembed: forceReembed,
        label: label.trim() || null,
      });
      onStarted(res.job_id, run.name);
    } catch (err) {
      setError(apiErrorDetail(err, "Failed to start CLIP memorization check."));
    } finally {
      setStarting(false);
    }
  }

  const handleClose = () => {
    if (!starting) onClose();
  };

  return (
    <ModalShell label={`CLIP memorization check — ${run.name}`} onClose={handleClose} style={{ maxWidth: 480, width: "95vw" }}>
      <div className="flex flex-col gap-3">
        <ModalHeader title="CLIP Memorization Check" onClose={handleClose} disabled={starting} />

        <p className="m-0 text-xs text-fg-mute leading-relaxed">
          Compares every copied sample in <strong className="text-fg">{run.name}</strong> against
          training images using CLIP cosine similarity. Corpus resolution follows{" "}
          <span className="font-mono text-fg">export → version → live</span>: this run will check
          against <strong className="text-fg">{corpusSourceHint}</strong>.
        </p>

        {error && <ErrorBanner message={error} />}

        <div>
          <label className="label" htmlFor={`${uid}-threshold`}>Flag threshold (0.01 – 1.00)</label>
          <NumberField
            id={`${uid}-threshold`}
            className="input font-mono"
            min={0.01}
            max={1}
            step={0.01}
            value={threshold}
            clamp={(n) => Math.round(Math.min(1, Math.max(0.01, n)) * 100) / 100}
            onCommit={setThreshold}
          />
          <div className="text-[11px] text-fg-dim mt-1">
            Samples with nearest-neighbor cosine &gt; {threshold.toFixed(2)} are flagged.
          </div>
        </div>

        <label className="flex items-start gap-2 cursor-pointer text-xs">
          <input type="checkbox" className="checkbox mt-0.5" checked={forceReembed} onChange={(e) => setForceReembed(e.target.checked)} />
          <span>
            <span className="font-medium text-fg">Force re-embed training samples (ignore cached sample CLIP vectors)</span>
            <span className="block text-fg-mute text-[11px]">
              Recompute CLIP embeddings for training samples instead of reusing stored sample vectors.
            </span>
          </span>
        </label>

        <div>
          <label className="label" htmlFor={`${uid}-label`}>Job label (optional)</label>
          <input id={`${uid}-label`} className="input" placeholder={`CLIP check: ${run.name}`} value={label} onChange={(e) => setLabel(e.target.value)} />
        </div>

        <div className="flex justify-end gap-2 pt-2 border-t border-line">
          <button type="button" className="btn ghost" disabled={starting} onClick={handleClose}>Cancel</button>
          <button type="button" className="btn primary" disabled={starting} onClick={handleStart}>
            {starting ? "Starting…" : "Run CLIP check"}
          </button>
        </div>
      </div>
    </ModalShell>
  );
}

export function DeleteRunConfirmModal({
  run,
  busy,
  onCancel,
  onConfirm,
}: {
  run: TrainingRunSummary;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const ckText = `${run.checkpoint_count} ${run.checkpoint_count === 1 ? "checkpoint" : "checkpoints"}`;
  const sampleText = `${run.sample_count} copied ${run.sample_count === 1 ? "sample" : "samples"}`;

  return (
    <ConfirmDialog
      title={`Delete "${run.name}"?`}
      message={`This will permanently remove the training run record, ${ckText}, and ${sampleText} stored inside Crucible. Original trainer output files on disk will not be touched.`}
      confirmLabel={busy ? "Deleting…" : "Delete run"}
      danger
      onCancel={() => { if (!busy) onCancel(); }}
      onConfirm={() => { if (!busy) onConfirm(); }}
    />
  );
}
