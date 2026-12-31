import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, X } from "lucide-react";
import { datasetExportsKey, exportApi } from "../../api/export";
import { trainingApi } from "../../api/training";
import { versioningApi } from "../../api/versioning";
import type {
  TrainingRunDetail,
  TrainingRunStatus,
  TrainingRunSummary,
} from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import {
  buildTrainingRunUpdatePatch,
  type EditRunFormValues,
} from "../../utils/trainingSummary";
import ModalShell from "../common/ModalShell";

const STATUS_OPTIONS: readonly { value: TrainingRunStatus; label: string }[] = [
  { value: "running", label: "Running" },
  { value: "completed", label: "Completed" },
  { value: "stopped", label: "Stopped" },
  { value: "failed", label: "Failed" },
  { value: "notes_only", label: "Notes only" },
];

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
  // Capture mount-time initial snapshot so concurrent Sync updates to `run`
  // are never mistaken for user edits or overwritten when saving (Finding 25).
  const [initial] = useState<EditRunFormValues>(() => ({
    name: run.name,
    status: run.status,
    parentRunId: run.parent_run_id ?? "",
    exportId: run.export_id ?? "",
    versionId: run.version_id ?? "",
    baseModel: run.base_model ?? "",
    baseModelArch: run.base_model_arch ?? "",
  }));
  const [name, setName] = useState(initial.name);
  const [status, setStatus] = useState<TrainingRunStatus>(initial.status);
  const [parentRunId, setParentRunId] = useState(initial.parentRunId);
  const [exportId, setExportId] = useState(initial.exportId);
  const [versionId, setVersionId] = useState(initial.versionId);
  const [baseModel, setBaseModel] = useState(initial.baseModel);
  const [baseModelArch, setBaseModelArch] = useState(initial.baseModelArch);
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

  const handleExportChange = (nextExportId: string) => {
    setExportId(nextExportId);
    if (!nextExportId) return;
    const ex = exports.find((item) => item.id === nextExportId);
    if (ex?.version_id) {
      setVersionId(ex.version_id);
    }
  };

  const handleVersionChange = (nextVersionId: string) => {
    setVersionId(nextVersionId);
    if (exportId && nextVersionId && chosenExport?.version_id && chosenExport.version_id !== nextVersionId) {
      setExportId("");
    }
  };

  async function handleSave() {
    if (!name.trim()) return;
    const patch = buildTrainingRunUpdatePatch(
      initial,
      { name, status, parentRunId, exportId, versionId, baseModel, baseModelArch },
      chosenExport,
    );
    if (Object.keys(patch).length === 0) {
      onClose();
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const updated = await trainingApi.updateRun(run.id, patch);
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
        <div className="flex items-center justify-between gap-2">
          <h3 className="m-0 truncate">Edit Training Run</h3>
          <button type="button" className="icon-btn" aria-label="Close" disabled={saving} onClick={handleClose}>
            <X size={15} />
          </button>
        </div>

        {error && (
          <div role="alert" className="rounded border border-bad/40 bg-bad-bg px-3 py-2 text-xs text-bad flex items-start gap-2">
            <AlertCircle size={14} className="shrink-0 mt-0.5" />
            <span>{error}</span>
          </div>
        )}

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
            <select id={`${uid}-export`} className="select w-full" value={exportId} onChange={(e) => handleExportChange(e.target.value)}>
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
