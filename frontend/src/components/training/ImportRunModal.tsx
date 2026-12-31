import { useId, useMemo, useState } from "react";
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
import DirPickerModal from "../common/DirPickerModal";
import ModalShell from "../common/ModalShell";
import ImportPreviewSection, {
  RunLineageFields,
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

const EXAMPLE_FILENAMES = [
  "sample_step_000500_00.png",
  "step-1000_prompt0.jpg",
  "001500__00_1710000000.png",
  "epoch_02_step2000.webp",
];

const IMPORT_TABS: readonly [ImportRunInitialTab, string][] = [
  ["aitoolkit", "AI-Toolkit"],
  ["generic", "Generic Folder"],
  ["notes", "Notes-Only Run"],
];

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

  const { data: exports = [] } = useQuery({
    queryKey: datasetExportsKey(datasetId),
    queryFn: () => exportApi.listExports(datasetId),
  });
  const { data: versions = [] } = useQuery({
    queryKey: ["versions", datasetId],
    queryFn: () => versioningApi.listVersions(datasetId),
  });

  const activePreview = tab !== "notes" && previewTab === tab ? preview : null;

  const regexFilenames = useMemo(() => {
    const discovered = activePreview?.checkpoints
      .flatMap((ck) => ck.samples.map((s) => s.source_filename))
      .slice(0, 5);
    return discovered && discovered.length > 0 ? discovered : EXAMPLE_FILENAMES;
  }, [activePreview]);

  const regexPreview = useMemo(
    () => (stepRegex.trim() ? testStepRegexOnFilenames(stepRegex, regexFilenames) : null),
    [stepRegex, regexFilenames],
  );

  const genericExtras = () => ({
    sample_subdir: sampleSubdir.trim() || null,
    step_regex: stepRegex.trim() || null,
    config_path: configPath.trim() || null,
    loss_csv_path: lossCsvPath.trim() || null,
    loss_csv_text: lossCsvText.trim() || null,
  });

  const clearPreview = () => {
    setPreview(null);
    setPreviewTab(null);
  };

  async function handlePreview() {
    if (tab === "notes" || !sourceDir.trim()) return;
    setPreviewLoading(true);
    setError(null);
    try {
      const res = await trainingApi.previewImport(datasetId, {
        trainer: tab,
        source_dir: sourceDir.trim(),
        ...(tab === "generic" ? genericExtras() : {}),
      });
      setPreview(res);
      setPreviewTab(tab);
      setSelectedSteps(new Set(res.checkpoints.map((c) => c.step)));
      setRunName(res.name);
      const link = res.sidecar_link;
      const sameDataset = Boolean(link && !link.stale && link.matched_dataset && link.dataset_id === datasetId);
      setExportId(sameDataset && link?.matched_export && link.export_id ? link.export_id : "");
      setVersionId(sameDataset && link?.version_id ? link.version_id : "");
    } catch (err) {
      setError(apiErrorDetail(err, "Failed to preview training run folder."));
    } finally {
      setPreviewLoading(false);
    }
  }

  async function handleImport() {
    setSubmitting(true);
    setError(null);
    try {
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
          notes: notesText,
        });
        onImported(created);
        return;
      }
      if (!activePreview) return;
      const orderedSteps = activePreview.checkpoints
        .map((c) => c.step)
        .filter((s) => selectedSteps.has(s));
      const created = await trainingApi.createRun(datasetId, {
        trainer: tab,
        source_dir: sourceDir.trim(),
        name: runName.trim() || activePreview.name,
        parent_run_id: parentRunId || null,
        export_id: exportId || null,
        version_id: versionId || null,
        notes,
        selected_steps: orderedSteps,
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
    onVersionIdChange: setVersionId,
    existingRuns,
    exports,
    versions,
  };

  const canSubmit = tab === "notes"
    ? notesName.trim().length > 0 && !submitting
    : activePreview != null && !submitting && !previewLoading;

  return (
    <>
      <ModalShell label="Import training run" onClose={onClose} style={{ maxWidth: 680, width: "95vw" }}>
        <div data-testid="import-run-modal" className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="m-0">Import Training Run</h3>
            <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}><X size={15} /></button>
          </div>

          <div className="tabs mb-0" role="tablist" aria-label="Import source type">
            {IMPORT_TABS.map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                className={tab === id ? "tab active bg-transparent border-x-0 border-t-0" : "tab bg-transparent border-x-0 border-t-0"}
                onClick={() => { setTab(id); setError(null); }}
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
            <div className="flex flex-col gap-3">
              <div>
                <label className="label" htmlFor={`${uid}-notes-name`}>Run name *</label>
                <input id={`${uid}-notes-name`} data-testid="notes-run-name" className="input" autoFocus placeholder="e.g. flux-lora-v3-experiment" value={notesName} onChange={(e) => setNotesName(e.target.value)} />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="label" htmlFor={`${uid}-bm`}>Base model (optional)</label>
                  <input id={`${uid}-bm`} className="input" placeholder="e.g. black-forest-labs/FLUX.1-dev" value={baseModel} onChange={(e) => setBaseModel(e.target.value)} />
                </div>
                <div>
                  <label className="label" htmlFor={`${uid}-arch`}>Architecture (optional)</label>
                  <input id={`${uid}-arch`} className="input" placeholder="e.g. flux, sdxl, wan" value={baseModelArch} onChange={(e) => setBaseModelArch(e.target.value)} />
                </div>
              </div>

              <RunLineageFields uid={`${uid}-notes`} lineage={lineage} />

              <div>
                <label className="label" htmlFor={`${uid}-notes-body`}>Notes</label>
                <textarea id={`${uid}-notes-body`} data-testid="notes-run-notes" className="input" rows={4} placeholder="Record training settings, observations, or follow-up changes…" value={notesText} onChange={(e) => setNotesText(e.target.value)} />
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              <div>
                <label className="label" htmlFor={`${uid}-src`}>Output folder</label>
                <div className="flex items-center gap-2">
                  <input
                    id={`${uid}-src`}
                    className="input flex-1"
                    placeholder={tab === "aitoolkit" ? "Path to AI-Toolkit output folder (config.yaml / samples / loss_log.db)" : "Path to external training output folder"}
                    value={sourceDir}
                    onChange={(e) => { setSourceDir(e.target.value); clearPreview(); }}
                  />
                  <button type="button" className="btn" onClick={() => setPickerOpen(true)}>
                    <FolderOpen size={14} /> Browse…
                  </button>
                  <button type="button" className="btn primary" data-testid="import-preview-btn" disabled={!sourceDir.trim() || previewLoading} onClick={handlePreview}>
                    {previewLoading ? "Scanning…" : "Preview"}
                  </button>
                </div>
              </div>

              {tab === "generic" && (
                <div className="rounded border border-line bg-surface-2 p-3 flex flex-col gap-2.5">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <div>
                      <label className="label" htmlFor={`${uid}-subdir`}>Sample subfolder (optional)</label>
                      <input id={`${uid}-subdir`} className="input" placeholder="e.g. samples" value={sampleSubdir} onChange={(e) => { setSampleSubdir(e.target.value); clearPreview(); }} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${uid}-regex`}>Step regex (optional)</label>
                      <input id={`${uid}-regex`} className="input font-mono text-xs" placeholder="(?i)step[_-]?(\d+)" value={stepRegex} onChange={(e) => { setStepRegex(e.target.value); clearPreview(); }} />
                    </div>
                  </div>

                  {regexPreview && (
                    <div className="text-[11.5px] rounded border border-line bg-surface px-2.5 py-1.5">
                      {!regexPreview.valid ? (
                        <span className="text-bad">{regexPreview.error}</span>
                      ) : (
                        <div className="flex flex-wrap gap-1.5">
                          {regexPreview.matches.map((m) => (
                            <span key={m.filename} className={m.step != null ? "badge good font-mono" : "badge solid font-mono"}>
                              {m.filename} → {m.step != null ? `@${m.step}` : "no match"}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <div>
                      <label className="label" htmlFor={`${uid}-cfg`}>Config file path (optional)</label>
                      <input id={`${uid}-cfg`} className="input" placeholder="Optional YAML or JSON config path" value={configPath} onChange={(e) => { setConfigPath(e.target.value); clearPreview(); }} />
                    </div>
                    <div>
                      <label className="label" htmlFor={`${uid}-csv`}>Loss CSV path (optional)</label>
                      <input id={`${uid}-csv`} className="input" placeholder="Optional path to loss CSV" value={lossCsvPath} onChange={(e) => { setLossCsvPath(e.target.value); clearPreview(); }} />
                    </div>
                  </div>

                  <div>
                    <label className="label" htmlFor={`${uid}-csv-text`}>Or paste loss CSV text (optional)</label>
                    <textarea id={`${uid}-csv-text`} className="input font-mono text-xs" rows={2} placeholder={"step,loss,lr\n100,0.42,1e-4"} value={lossCsvText} onChange={(e) => { setLossCsvText(e.target.value); clearPreview(); }} />
                  </div>
                </div>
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
            <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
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
          onConfirm={(path) => { setSourceDir(path); clearPreview(); setPickerOpen(false); }}
        />
      )}
    </>
  );
}
