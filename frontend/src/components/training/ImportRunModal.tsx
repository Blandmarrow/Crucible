import { useId } from "react";
import { AlertCircle, FolderOpen, X } from "lucide-react";
import { useImportRunForm } from "../../hooks/useImportRunForm";
import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import { TRAINING_IMPORT_TABS, type ImportRunInitialTab } from "../../utils/trainingSummary";
import DirPickerModal from "../common/DirPickerModal";
import ModalShell from "../common/ModalShell";
import ImportGenericOptions from "./ImportGenericOptions";
import ImportPreviewSection, { NotesOnlyRunForm } from "./ImportPreviewSection";

export type { ImportRunInitialTab };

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
  const f = useImportRunForm({ datasetId, initialTab, existingRuns, onClose, onImported });

  return (
    <>
      <ModalShell label="Import training run" onClose={f.handleClose} style={{ maxWidth: 680, width: "95vw" }}>
        <div data-testid="import-run-modal" className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="m-0">Import Training Run</h3>
            <button type="button" className="icon-btn" aria-label="Close" disabled={f.submitting} onClick={f.handleClose}>
              <X size={15} />
            </button>
          </div>

          <div className="tabs mb-0" role="tablist" aria-label="Import source type">
            {TRAINING_IMPORT_TABS.map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                disabled={f.inputsDisabled}
                aria-selected={f.tab === id}
                className={f.tab === id ? "tab active bg-transparent border-x-0 border-t-0" : "tab bg-transparent border-x-0 border-t-0"}
                onClick={() => f.handleTabChange(id)}
              >
                {label}
              </button>
            ))}
          </div>

          {f.error && (
            <div role="alert" className="rounded border border-bad/40 bg-bad-bg px-3 py-2 text-xs text-bad flex items-start gap-2">
              <AlertCircle size={14} className="shrink-0 mt-0.5" />
              <span>{f.error}</span>
            </div>
          )}

          {f.tab === "notes" ? (
            <NotesOnlyRunForm
              uid={uid}
              disabled={f.submitting}
              notesName={f.notesName}
              onNotesNameChange={f.setNotesName}
              baseModel={f.baseModel}
              onBaseModelChange={f.setBaseModel}
              baseModelArch={f.baseModelArch}
              onBaseModelArchChange={f.setBaseModelArch}
              notesText={f.notesText}
              onNotesTextChange={f.setNotesText}
              lineage={f.lineage}
            />
          ) : (
            <div className="flex flex-col gap-3">
              <div>
                <label className="label" htmlFor={`${uid}-src`}>Output folder</label>
                <div className="flex items-center gap-2">
                  <input
                    id={`${uid}-src`}
                    className="input flex-1"
                    disabled={f.inputsDisabled}
                    placeholder={f.tab === "aitoolkit" ? "Path to AI-Toolkit output folder (config.yaml / samples / loss_log.db)" : "Path to external training output folder"}
                    value={f.sourceDir}
                    onChange={(e) => f.handleSourceDirChange(e.target.value)}
                  />
                  <button type="button" className="btn" disabled={f.inputsDisabled} onClick={() => f.setPickerOpen(true)}>
                    <FolderOpen size={14} /> Browse…
                  </button>
                  <button type="button" className="btn primary" data-testid="import-preview-btn" disabled={!f.sourceDir.trim() || f.inputsDisabled} onClick={f.handlePreview}>
                    {f.previewLoading ? "Scanning…" : "Preview"}
                  </button>
                </div>
              </div>

              {f.tab === "generic" && (
                <ImportGenericOptions
                  uid={uid}
                  disabled={f.inputsDisabled}
                  sampleSubdir={f.sampleSubdir}
                  onSampleSubdirChange={f.onSampleSubdirChange}
                  stepRegex={f.stepRegex}
                  onStepRegexChange={f.onStepRegexChange}
                  regexPreview={f.regexPreview}
                  usingRealFilenames={f.usingRealFilenames}
                  configPath={f.configPath}
                  onConfigPathChange={f.onConfigPathChange}
                  lossCsvPath={f.lossCsvPath}
                  onLossCsvPathChange={f.onLossCsvPathChange}
                  lossCsvText={f.lossCsvText}
                  onLossCsvTextChange={f.onLossCsvTextChange}
                />
              )}

              {f.activePreview && (
                <ImportPreviewSection
                  datasetId={datasetId}
                  preview={f.activePreview}
                  runName={f.runName}
                  onRunNameChange={f.handleRunNameChange}
                  selectedSteps={f.selectedSteps}
                  onToggleStep={f.toggleStep}
                  onSelectAllSteps={f.selectAllSteps}
                  onClearAllSteps={f.clearAllSteps}
                  notes={f.notes}
                  onNotesChange={f.setNotes}
                  lineage={f.lineage}
                />
              )}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-line">
            <button type="button" className="btn ghost" disabled={f.submitting} onClick={f.handleClose}>Cancel</button>
            <button type="button" className="btn primary" disabled={!f.canSubmit} onClick={f.handleImport}>
              {f.submitting ? "Saving…" : f.tab === "notes" ? "Create notes-only run" : "Import run"}
            </button>
          </div>
        </div>
      </ModalShell>

      {f.pickerOpen && (
        <DirPickerModal
          initialPath={f.sourceDir}
          title="Select training output folder"
          confirmLabel="Select folder"
          onCancel={() => f.setPickerOpen(false)}
          onConfirm={(path) => { f.handleSourceDirChange(path); f.setPickerOpen(false); }}
        />
      )}
    </>
  );
}
