import { useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { datasetExportsKey, exportApi } from "../api/export";
import { trainingApi } from "../api/training";
import { versioningApi } from "../api/versioning";
import type {
  TrainingImportPreview,
  TrainingRunDetail,
  TrainingRunSummary,
} from "../types/training";
import { apiErrorDetail } from "../utils/apiError";
import { testStepRegexOnFilenames } from "../utils/trainingFormat";
import {
  EXAMPLE_STEP_FILENAMES,
  extractPreviewFilenames,
  resolveImportVersionDirty,
  type ImportRunInitialTab,
} from "../utils/trainingSummary";
import type { RunLineageBinding } from "../components/training/ImportPreviewSection";

interface UseImportRunFormArgs {
  datasetId: string;
  initialTab: ImportRunInitialTab;
  existingRuns: TrainingRunSummary[];
  onClose: () => void;
  onImported: (run: TrainingRunDetail) => void;
}

export function useImportRunForm({
  datasetId,
  initialTab,
  existingRuns,
  onClose,
  onImported,
}: UseImportRunFormArgs) {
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
  const touchedRef = useRef({ runName: false, exportId: false, versionId: false });
  const untickedStepsRef = useRef<Set<number>>(new Set());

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

  const clearPreview = ({
    resetFiles = false,
    resetLineage = false,
  }: { resetFiles?: boolean; resetLineage?: boolean } = {}) => {
    previewReqIdRef.current += 1;
    setPreviewLoading(false);
    setPreview(null);
    setPreviewTab(null);
    if (resetFiles) setDiscoveredFilenames([]);
    if (resetLineage) {
      setExportId("");
      setVersionId("");
      setParentRunId("");
      setRunName("");
      setSelectedSteps(new Set());
      touchedRef.current = { runName: false, exportId: false, versionId: false };
      untickedStepsRef.current.clear();
    }
  };

  const handleClose = () => {
    if (!submitting) onClose();
  };

  const handleTabChange = (nextTab: ImportRunInitialTab) => {
    if (nextTab === tab) return;
    clearPreview({ resetFiles: true, resetLineage: true });
    setTab(nextTab);
    setError(null);
  };

  const handleSourceDirChange = (nextDir: string) => {
    setSourceDir(nextDir);
    clearPreview({ resetFiles: true, resetLineage: true });
  };

  const handleRunNameChange = (nextName: string) => {
    touchedRef.current.runName = true;
    setRunName(nextName);
  };

  const handleExportIdChange = (nextExportId: string) => {
    touchedRef.current.exportId = true;
    setExportId(nextExportId);
    if (!nextExportId) return;
    const ex = exports.find((item) => item.id === nextExportId);
    const linkedVersionId =
      ex?.version_id ??
      (activePreview?.sidecar_link?.export_id === nextExportId
        ? activePreview.sidecar_link.version_id
        : null);
    if (linkedVersionId) {
      touchedRef.current.versionId = true;
      setVersionId(linkedVersionId);
    }
  };

  const handleVersionIdChange = (nextVersionId: string) => {
    touchedRef.current.versionId = true;
    setVersionId(nextVersionId);
    if (exportId && nextVersionId) {
      const ex = exports.find((item) => item.id === exportId);
      const exVersion =
        ex?.version_id ??
        (activePreview?.sidecar_link?.export_id === exportId
          ? activePreview.sidecar_link.version_id
          : null);
      if (exVersion && exVersion !== nextVersionId) {
        touchedRef.current.exportId = true;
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
      const found = extractPreviewFilenames(res);
      if (found.length > 0) setDiscoveredFilenames(found);
      setSelectedSteps(
        new Set(
          res.checkpoints
            .map((c) => c.step)
            .filter((step) => !untickedStepsRef.current.has(step)),
        ),
      );
      if (!touchedRef.current.runName) {
        setRunName(res.name);
      }
      const link = res.sidecar_link;
      const sameDataset = Boolean(
        link && !link.stale && link.matched_dataset && link.dataset_id === datasetId,
      );
      if (!touchedRef.current.exportId) {
        setExportId(sameDataset && link?.matched_export && link.export_id ? link.export_id : "");
      }
      if (!touchedRef.current.versionId) {
        setVersionId(sameDataset && link?.version_id ? link.version_id : "");
      }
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
      if (next.has(step)) {
        next.delete(step);
        untickedStepsRef.current.add(step);
      } else {
        next.add(step);
        untickedStepsRef.current.delete(step);
      }
      return next;
    });
  }

  function selectAllSteps() {
    if (!activePreview) return;
    untickedStepsRef.current.clear();
    setSelectedSteps(new Set(activePreview.checkpoints.map((c) => c.step)));
  }

  function clearAllSteps() {
    if (!activePreview) return;
    untickedStepsRef.current = new Set(activePreview.checkpoints.map((c) => c.step));
    setSelectedSteps(new Set());
  }

  const lineage: RunLineageBinding = {
    parentRunId,
    onParentRunIdChange: setParentRunId,
    exportId,
    onExportIdChange: handleExportIdChange,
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

  return {
    tab, handleTabChange,
    sourceDir, handleSourceDirChange,
    pickerOpen, setPickerOpen,
    sampleSubdir, onSampleSubdirChange: (v: string) => { setSampleSubdir(v); clearPreview({ resetFiles: true }); },
    stepRegex, onStepRegexChange: (v: string) => { setStepRegex(v); clearPreview({}); },
    configPath, onConfigPathChange: (v: string) => { setConfigPath(v); clearPreview({}); },
    lossCsvPath, onLossCsvPathChange: (v: string) => { setLossCsvPath(v); clearPreview({}); },
    lossCsvText, onLossCsvTextChange: (v: string) => { setLossCsvText(v); clearPreview({}); },
    activePreview, usingRealFilenames, regexPreview,
    selectedSteps, toggleStep, selectAllSteps, clearAllSteps,
    runName, handleRunNameChange,
    notes, setNotes,
    notesName, setNotesName,
    baseModel, setBaseModel,
    baseModelArch, setBaseModelArch,
    notesText, setNotesText,
    previewLoading, submitting, error,
    lineage, inputsDisabled, canSubmit,
    handleClose, handlePreview, handleImport,
  };
}
