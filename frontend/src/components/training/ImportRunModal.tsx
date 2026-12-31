import { useId, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, FolderOpen, X } from "lucide-react";
import { datasetExportsKey, exportApi } from "../../api/export";
import { trainingApi } from "../../api/training";
import { versioningApi } from "../../api/versioning";
import type {
  TrainingImportPreview,
  TrainingRunDetail,
  TrainingRunSummary,
} from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import { testStepRegexOnFilenames } from "../../utils/trainingFormat";
import {
  EXAMPLE_STEP_FILENAMES,
  resolveImportVersionDirty,
  TRAINING_IMPORT_TABS,
} from "../../utils/trainingSummary";
import DirPickerModal from "../common/DirPickerModal";
import ModalShell from "../common/ModalShell";
import ImportGenericOptions from "./ImportGenericOptions";
import ImportPreviewSection, {
  NotesOnlyRunForm,
  type RunLineageBinding,
} from "./ImportPreviewSection";

export type ImportRunInitialTab = "aitoolkit" | "generic" | "notes";

interface Props {
  datasetId: string;
  initialTab?: ImportRunInitialTab;
  existingRuns: TrainingRunSummary[];
  onClose: () => void;
  onImported: (run: TrainingRunDetail) => void;
}

export default function ImportRunModal({
  datasetId,
  initialTab = "aitoolkit",
  existingRuns,
  onClose,
  onImported,
}: Props) {
  const uid = useId();
  const [tab, setTab] = useState<ImportRunInitialTab>(initialTab);
  const [sourceDir, setSourceDir] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);

  const [sampleSubdir, setSampleSubdir] = useState("");
  const [stepRegex, setStepRegex] = useState("");
  const [configPath, setConfigPath] = useState("");
  const [lossCsvPath, setLossCsvPath] = useState("");
  const [lossCsvText, setLossCsvText] = useState("");

  const [preview, setPreview] = useState<TrainingImportPreview | null>(null);
  const [previewTab, setPreviewTab] = useState<"aitoolkit" | "generic" | null>(null);
  const [discoveredFilenames, setDiscoveredFilenames] = useState<string[]>([]);
  const [selectedSteps, setSelectedSteps] = useState<Set<number>>(new Set());
  const [runName, setRunName] = useState("");
  const [parentRunId, setParentRunId] = useState("");
  const [exportId, setExportId] = useState("");
  const [versionId, setVersionId] = useState("");
  const [notes, setNotes] = useState("");

  const [notesName, setNotesName] = useState("");
  const [baseModel, setBaseModel] = useState("");
  const [baseModelArch, setBaseModelArch] = useState("");
  const [notesText, setNotesText] = useState("");

  const [previewLoading, setPreviewLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const previewReqIdRef = useRef(0);

  const { data: exports = [] } = useQuery({
    queryKey: [...datasetExportsKey(datasetId), 100],
    queryFn: () => exportApi.listExports(datasetId, 100),
  });
  const { data: versions = [] } = useQuery({
    queryKey: ["versions", datasetId],
    queryFn: () => versioningApi.listVersions(datasetId),
  });

  const activePreview = tab !== "notes" && previewTab === tab ? preview : null;
  const usingRealFilenames = discoveredFilenames.length > 0;
  const regexFilenames = usingRealFilenames ? discoveredFilenames : EXAMPLE_STEP_FILENAMES;

  const regexPreview = useMemo(
    () => (stepRegex.trim() ? testStepRegexOnFilenames(stepRegex, regexFilenames) : null),
    [stepRegex, regexFilenames],
  );

  const chosenExport = useMemo(
    () => exports.find((ex) => ex.id === exportId) ?? null,
    [exports, exportId],
  );
  const exportVersionMismatch = Boolean(
    chosenExport && chosenExport.version_id && chosenExport.version_id !== (versionId || null),
  );

  const genericExtras = () => ({
    sample_subdir: sampleSubdir.trim() || null,
    step_regex: stepRegex.trim() || null,
    config_path: configPath.trim() || null,
    loss_csv_path: lossCsvPath.trim() || null,
    loss_csv_text: lossCsvText.trim() || null,
  });

  const clearPreview = (resetFiles = false) => {
    previewReqIdRef.current += 1;
    setPreviewLoading(false);
    setPreview(null);
    setPreviewTab(null);
    if (resetFiles) setDiscoveredFilenames([]);
  };

  const handleClose = () => {
    if (!submitting) onClose();
  };

  const handleVersionIdChange = (nextVersionId: string) => {
    setVersionId(nextVersionId);
    if (exportId && nextVersionId) {
      const ex = exports.find((item) => item.id === exportId);
      const exVersion = ex?.version_id ?? (activePreview?.sidecar_link?.export_id === exportId ? activePreview.sidecar_link.version_id : null);
      if (exVersion && exVersion !== nextVersionId) {
        setExportId("");
      }
    }
  };

  async function handlePreview() {
    if (tab === "notes" || !sourceDir.trim() || submitting) return;
    const reqId = previewReqIdRef.current + 1;
    previewReqIdRef.current = reqId;
    setPreviewLoading(true);
    setError(null);
    try {
      const res = await trainingApi.previewImport(datasetId, {
        trainer: tab,
        source_dir: sourceDir.trim(),
        ...(tab === "generic" ? genericExtras() : {}),
      });
      if (reqId !== previewReqIdRef.current) return;
      setPreview(res);
      setPreviewTab(tab);
      const found = res.checkpoints
        .flatMap((ck) => ck.samples.map((s) => s.source_filename))
        .slice(0, 5);
      if (found.length > 0) setDiscoveredFilenames(found);
      setSelectedSteps(new Set(res.checkpoints.map((c) => c.step)));
      setRunName(res.name);
      const link = res.sidecar_link;
      const sameDataset = Boolean(link && !link.stale && link.matched_dataset && link.dataset_id === datasetId);
      setExportId(sameDataset && link?.matched_export && link.export_id ? link.export_id : "");
      setVersionId(sameDataset && link?.version_id ? link.version_id : "");
    } catch (err) {
      if (reqId !== previewReqIdRef.current) return;
      setError(apiErrorDetail(err, "Failed to preview training run folder."));
    } finally {
      if (reqId === previewReqIdRef.current) setPreviewLoading(false);
    }
  }

  async function handleImport() {
    setSubmitting(true);
    setError(null);
    try {
      const versionDirty = resolveImportVersionDirty(
        exportId,
        versionId,
        chosenExport,
        activePreview?.sidecar_link,
      );
      if (tab === "notes") {
        const created = await trainingApi.createRun(datasetId, {
          trainer: "generic",
          status: "notes_only",
          name: notesName.trim(),
          base_model: baseModel.trim() || null,
          base_model_arch: baseModelArch.trim() || null,
          parent_run_id: parentRunId || null,
          export_id: exportId || null,
          version_id: versionId || null,
          version_dirty: versionDirty,
          notes: notesText,
        });
        onImported(created);
        return;
      }
      if (!activePreview) return;
      const allSteps = activePreview.checkpoints.map((c) => c.step);
      const allSelected = allSteps.every((s) => selectedSteps.has(s));
      const orderedSteps = allSteps.filter((s) => selectedSteps.has(s));
      const excludedSteps = allSteps.filter((s) => !selectedSteps.has(s));
      const created = await trainingApi.createRun(datasetId, {
        trainer: tab,
        source_dir: sourceDir.trim(),
        name: runName.trim() || activePreview.name,
        parent_run_id: parentRunId || null,
        export_id: exportId || null,
        version_id: versionId || null,
        version_dirty: versionDirty,
        notes,
        selected_steps: allSelected ? null : orderedSteps,
        excluded_steps: allSelected ? [] : excludedSteps,
        ...(tab === "generic" ? genericExtras() : {}),
      });
      onImported(created);
    } catch (err) {
      setError(apiErrorDetail(err, "Failed to import training run."));
    } finally {
      setSubmitting(false);
    }
  }

  function toggleStep(step: number) {
    setSelectedSteps((prev) => {
      const next = new Set(prev);
      if (next.has(step)) next.delete(step);
      else next.add(step);
      return next;
    });
  }

  const lineage: RunLineageBinding = {
    parentRunId,
    onParentRunIdChange: setParentRunId,
    exportId,
    onExportIdChange: setExportId,
    versionId,
    onVersionIdChange: handleVersionIdChange,
    existingRuns,
    exports,
    versions,
    exportVersionMismatch,
  };

  const inputsDisabled = previewLoading || submitting;
  const canSubmit = tab === "notes"
    ? notesName.trim().length > 0 && !submitting
    : activePreview != null && !submitting && !previewLoading;

  return (
    <>
      <ModalShell label="Import training run" onClose={handleClose} style={{ maxWidth: 680, width: "95vw" }}>
        <div data-testid="import-run-modal" className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="m-0">Import Training Run</h3>
            <button type="button" className="icon-btn" aria-label="Close" disabled={submitting} onClick={handleClose}><X size={15} /></button>
          </div>

          <div className="tabs mb-0" role="tablist" aria-label="Import source type">
            {TRAINING_IMPORT_TABS.map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                disabled={inputsDisabled}
                aria-selected={tab === id}
                className={tab === id ? "tab active bg-transparent border-x-0 border-t-0" : "tab bg-transparent border-x-0 border-t-0"}
                onClick={() => {
                  if (id !== tab) {
                    clearPreview(true);
                    setTab(id);
                    setError(null);
                  }
                }}
              >
                {label}
              </button>
            ))}
          </div>

          {error && (
            <div role="alert" className="rounded border border-bad/40 bg-bad-bg px-3 py-2 text-xs text-bad flex items-start gap-2">
              <AlertCircle size={14} className="shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {tab === "notes" ? (
            <NotesOnlyRunForm
              uid={uid}
              disabled={submitting}
              notesName={notesName}
              onNotesNameChange={setNotesName}
              baseModel={baseModel}
              onBaseModelChange={setBaseModel}
              baseModelArch={baseModelArch}
              onBaseModelArchChange={setBaseModelArch}
              notesText={notesText}
              onNotesTextChange={setNotesText}
              lineage={lineage}
            />
          ) : (
            <div className="flex flex-col gap-3">
              <div>
                <label className="label" htmlFor={`${uid}-src`}>Output folder</label>
                <div className="flex items-center gap-2">
                  <input
                    id={`${uid}-src`}
                    className="input flex-1"
                    disabled={inputsDisabled}
                    placeholder={tab === "aitoolkit" ? "Path to AI-Toolkit output folder (config.yaml / samples / loss_log.db)" : "Path to external training output folder"}
                    value={sourceDir}
                    onChange={(e) => { setSourceDir(e.target.value); clearPreview(true); }}
                  />
                  <button type="button" className="btn" disabled={inputsDisabled} onClick={() => setPickerOpen(true)}>
                    <FolderOpen size={14} /> Browse…
                  </button>
                  <button type="button" className="btn primary" data-testid="import-preview-btn" disabled={!sourceDir.trim() || inputsDisabled} onClick={handlePreview}>
                    {previewLoading ? "Scanning…" : "Preview"}
                  </button>
                </div>
              </div>

              {tab === "generic" && (
                <ImportGenericOptions
                  uid={uid}
                  disabled={inputsDisabled}
                  sampleSubdir={sampleSubdir}
                  onSampleSubdirChange={(v) => { setSampleSubdir(v); clearPreview(true); }}
                  stepRegex={stepRegex}
                  onStepRegexChange={(v) => { setStepRegex(v); clearPreview(false); }}
                  regexPreview={regexPreview}
                  usingRealFilenames={usingRealFilenames}
                  configPath={configPath}
                  onConfigPathChange={(v) => { setConfigPath(v); clearPreview(false); }}
                  lossCsvPath={lossCsvPath}
                  onLossCsvPathChange={(v) => { setLossCsvPath(v); clearPreview(false); }}
                  lossCsvText={lossCsvText}
                  onLossCsvTextChange={(v) => { setLossCsvText(v); clearPreview(false); }}
                />
              )}

              {activePreview && (
                <ImportPreviewSection
                  datasetId={datasetId}
                  preview={activePreview}
                  runName={runName}
                  onRunNameChange={setRunName}
                  selectedSteps={selectedSteps}
                  onToggleStep={toggleStep}
                  onSelectAllSteps={() => setSelectedSteps(new Set(activePreview.checkpoints.map((c) => c.step)))}
                  onClearAllSteps={() => setSelectedSteps(new Set())}
                  notes={notes}
                  onNotesChange={setNotes}
                  lineage={lineage}
                />
              )}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-line">
            <button type="button" className="btn ghost" disabled={submitting} onClick={handleClose}>Cancel</button>
            <button type="button" className="btn primary" disabled={!canSubmit} onClick={handleImport}>
              {submitting ? "Saving…" : tab === "notes" ? "Create notes-only run" : "Import run"}
            </button>
          </div>
        </div>
      </ModalShell>

      {pickerOpen && (
        <DirPickerModal
          initialPath={sourceDir}
          title="Select training output folder"
          confirmLabel="Select folder"
          onCancel={() => setPickerOpen(false)}
          onConfirm={(path) => { setSourceDir(path); clearPreview(true); setPickerOpen(false); }}
        />
      )}
    </>
  );
}
