import { useCallback, useRef } from "react";
import { AlertTriangle, ArrowRight, MessageSquare, Plus } from "lucide-react";
import JobProgressBar from "../components/common/JobProgressBar";
import PageGuide from "../components/common/PageGuide";
import ImportRunModal from "../components/training/ImportRunModal";
import RunComparisonDiffStrip from "../components/training/RunComparisonDiffStrip";
import TrainingLossChart from "../components/training/TrainingLossChart";
import {
  ClipCheckModal,
  DeleteRunConfirmModal,
  EditRunModal,
  RawConfigModal,
} from "../components/training/TrainingRunModals";
import TrainingRunsPanel from "../components/training/TrainingRunsPanel";
import TrainingSampleComparison from "../components/training/TrainingSampleComparison";
import "../components/training/training.css";
import "../components/training/training-inspect.css";
import { useOpenBeside } from "../hooks/useOpenBeside";
import { useOpenChatBeside } from "../hooks/useOpenChatBeside";
import { usePaneDatasetId } from "../hooks/usePaneDatasetId";
import { usePaneNavigate } from "../hooks/usePaneNavigate";
import { useTrainingPageState } from "../hooks/useTrainingPageState";
import { apiErrorDetail } from "../utils/apiError";

const PAGE_SCROLL_STYLE = {
  padding: "24px 28px",
  overflowY: "auto" as const,
  flex: 1,
  height: "100%",
  minHeight: 0,
};

export default function TrainingPage() {
  const datasetId = usePaneDatasetId();
  const openChatBeside = useOpenChatBeside();
  const openBeside = useOpenBeside();
  const paneNav = usePaneNavigate();
  const pageRef = useRef<HTMLDivElement | null>(null);
  const state = useTrainingPageState(datasetId, pageRef);

  const handleInspectCulprit = useCallback(
    (imageId: string) => {
      if (!datasetId) return;
      openBeside(`/datasets/${datasetId}/image/${imageId}`, {
        page: "image-detail", datasetId, imageId,
      });
    },
    [datasetId, openBeside],
  );

  const handleInspectTopAlert = useCallback(() => {
    const alert = state.memorizationAlert;
    if (!datasetId || !alert) return;
    if (alert.topCulpritImageId) {
      handleInspectCulprit(alert.topCulpritImageId);
    } else if (!state.detailById[alert.topRunId]) {
      state.onSelectCompare("B", alert.topRunId);
      state.setFlaggedOnly(true);
    } else {
      paneNav.go(`/datasets/${datasetId}/gallery`, { page: "gallery", datasetId });
    }
  }, [datasetId, handleInspectCulprit, paneNav, state]);

  if (!datasetId) {
    return (
      <div style={PAGE_SCROLL_STYLE}>
        <div className="page-h"><h1>Training</h1></div>
        <p style={{ color: "var(--fg-mute)", fontSize: 13 }}>
          Select a dataset to view training runs.
        </p>
      </div>
    );
  }

  const subtitle = state.dataset?.name
    ? `${state.dataset.name} · Track LoRA runs, loss curves, checkpoint samples, and CLIP memorization checks.`
    : "Track LoRA runs, loss curves, checkpoint samples, and CLIP memorization checks.";
  const sync = state.syncNotice;
  const importWarn = state.importWarnings;
  const mem = state.memorizationAlert;
  const clipJob = state.activeClipJob;

  return (
    <div ref={pageRef} data-testid="training-page" style={PAGE_SCROLL_STYLE}>
      <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div className="page-h" style={{ marginBottom: 4 }}>
          <div>
            <div className="row-flex" style={{ gap: 10 }}>
              <h1 style={{ marginBottom: 0 }}>Training</h1>
              <PageGuide page="training" />
            </div>
            <p style={{ marginTop: 4 }}>{subtitle}</p>
          </div>
          <div className="phactions">
            <button type="button" className="btn" onClick={() => openChatBeside(datasetId)}>
              <MessageSquare size={13} /> Ask Analyst
            </button>
            <button
              type="button"
              className="btn primary"
              data-testid="training-import-btn"
              onClick={() => state.openImportModal("aitoolkit")}
            >
              <Plus size={14} /> Import Run
            </button>
          </div>
        </div>

        {clipJob && (
          <div
            className="panel"
            data-testid="training-clip-job-card"
            style={{ borderColor: "color-mix(in srgb, var(--accent) 45%, transparent)" }}
          >
            <div className="panel-b" style={{ padding: "10px 14px" }}>
              <div className="row-flex" style={{ justifyContent: "space-between", marginBottom: 6, fontSize: 12 }}>
                <span>
                  <strong>CLIP Memorization Check</strong>
                  {clipJob.label && <> · <span className="mono">{clipJob.label}</span></>}
                </span>
                <span className="mono" style={{ color: "var(--fg-mute)" }}>
                  {Math.round(clipJob.percent ?? 0)}%
                </span>
              </div>
              <JobProgressBar
                message={clipJob.message || "Embedding samples & scanning linked training corpus…"}
                percent={clipJob.percent ?? 0}
              />
            </div>
          </div>
        )}

        {sync && (
          <div
            className={`training-sync-banner${sync.diff.warnings.length > 0 ? " has-warnings" : ""}`}
            data-testid="training-sync-banner"
          >
            <div style={{ fontSize: 12, minWidth: 0, flex: 1 }}>
              <div>
                <strong className="mono">{sync.runName}</strong> synced: +{sync.diff.checkpoints_added} checkpoints
                {sync.diff.checkpoints_updated > 0 && ` (${sync.diff.checkpoints_updated} updated)`}, +
                {sync.diff.samples_added} samples
                {sync.diff.samples_updated > 0 && ` (${sync.diff.samples_updated} updated)`}
                {sync.diff.loss_steps_total != null &&
                  `, loss log at ${sync.diff.loss_steps_total.toLocaleString()} steps`}
                {sync.diff.loss_updated && " (updated)"}
                .
                {sync.diff.new_samples_need_clip_check && (
                  <span className="badge warn" style={{ marginLeft: 8 }}>New samples need CLIP check</span>
                )}
              </div>
              {sync.diff.warnings.length > 0 && (
                <ul className="m-0 mt-1.5 pl-4 list-disc space-y-0.5 text-[11.5px] text-warn" data-testid="training-sync-warnings">
                  {sync.diff.warnings.map((w, idx) => <li key={idx}>{w}</li>)}
                </ul>
              )}
            </div>
            <div className="row-flex" style={{ gap: 6, flexShrink: 0 }}>
              {sync.diff.new_samples_need_clip_check && (
                <button type="button" className="btn sm primary" onClick={() => state.openClipCheck(sync.runId)}>
                  Run CLIP Check
                </button>
              )}
              <button type="button" className="btn sm ghost" onClick={state.dismissSyncNotice}>Dismiss</button>
            </div>
          </div>
        )}

        {importWarn && (
          <div className="training-warn-banner" data-testid="training-import-warnings-banner">
            <div style={{ fontSize: 12, minWidth: 0, flex: 1 }}>
              <div className="row-flex" style={{ gap: 6, fontWeight: 600 }}>
                <AlertTriangle size={13} className="text-warn shrink-0" />
                <span>
                  Imported <strong className="mono">{importWarn.runName}</strong> with{" "}
                  {importWarn.warnings.length} {importWarn.warnings.length === 1 ? "warning" : "warnings"}:
                </span>
              </div>
              <ul className="m-0 mt-1 pl-4 list-disc space-y-0.5 text-[11.5px] text-fg-mute">
                {importWarn.warnings.map((w, idx) => <li key={idx}>{w}</li>)}
              </ul>
            </div>
            <button type="button" className="btn sm ghost" onClick={state.dismissImportWarnings}>Dismiss</button>
          </div>
        )}

        {mem && (
          <div
            className="training-mem-banner"
            data-testid="training-mem-alert"
            title="High CLIP cosine similarity is a warning sign of potential memorization, not proof — inspect the matched training image to confirm."
          >
            <div className="row-flex" style={{ gap: 10, minWidth: 0 }}>
              <span className="badge bad dot">Potential Memorization Alert</span>
              <span style={{ fontSize: 12.5 }}>
                {mem.flaggedRunCount === 1 ? (
                  <>
                    {mem.totalFlaggedSamples} sample{mem.totalFlaggedSamples === 1 ? "" : "s"} in{" "}
                    <strong className="mono">{mem.topRunName}</strong>
                  </>
                ) : (
                  <>
                    <strong>{mem.flaggedRunCount} runs</strong> ({mem.flaggedRunNames.slice(0, 3).join(", ")}
                    {mem.flaggedRunNames.length > 3 ? "…" : ""})
                  </>
                )}{" "}
                exceeded cosine {mem.threshold.toFixed(2)}
                {mem.topCosine != null && (
                  <> — peak <strong className="mono">cos {mem.topCosine.toFixed(2)}</strong></>
                )}. High CLIP similarity is a warning sign, not proof — inspect matched images to confirm.
              </span>
            </div>
            <button
              type="button"
              className="btn sm primary"
              data-testid="training-mem-inspect-btn"
              onClick={handleInspectTopAlert}
            >
              Inspect culprit in Gallery <ArrowRight size={12} />
            </button>
          </div>
        )}

        {state.isLoading && state.runs.length === 0 ? (
          <div className="panel" data-testid="training-loading">
            <div className="panel-b" style={{ textAlign: "center", padding: "40px 20px", color: "var(--fg-mute)" }}>
              Loading training runs…
            </div>
          </div>
        ) : state.isError && state.runs.length === 0 ? (
          <div className="panel">
            <div className="panel-b row-flex" style={{ justifyContent: "space-between" }}>
              <span style={{ color: "var(--bad)", fontSize: 12.5 }}>
                {apiErrorDetail(state.error, "Failed to load training runs")}
              </span>
              <button type="button" className="btn sm" onClick={() => state.refetchRuns()}>Retry</button>
            </div>
          </div>
        ) : state.runs.length === 0 ? (
          <div className="panel" data-testid="training-empty-state">
            <div className="panel-b" style={{ textAlign: "center", padding: "54px 24px" }}>
              <h3 style={{ margin: "0 0 8px", fontSize: 15, fontWeight: 600 }}>No training runs tracked yet</h3>
              <p style={{ color: "var(--fg-mute)", maxWidth: 520, margin: "0 auto 18px", fontSize: 12.5, lineHeight: 1.55 }}>
                Import an <strong>AI-Toolkit</strong> output folder to auto-link{" "}
                <span className="mono">.crucible-export.json</span> receipts and native{" "}
                <span className="mono">loss_log.db</span> curves, import a{" "}
                <strong>Generic Folder</strong> with a step regex and optional CSV loss log, or log a{" "}
                <strong>Notes-Only</strong> run.
              </p>
              <div className="row-flex" style={{ justifyContent: "center" }}>
                <button type="button" className="btn primary" onClick={() => state.openImportModal("aitoolkit")}>
                  <Plus size={14} /> Import Run
                </button>
                <button type="button" className="btn" onClick={() => state.openImportModal("notes")}>
                  + Notes-Only Run
                </button>
                <button
                  type="button"
                  className="btn ghost"
                  onClick={() => paneNav.go(`/datasets/${datasetId}/export`, { page: "export", datasetId })}
                >
                  Go to Export <ArrowRight size={13} />
                </button>
              </div>
            </div>
          </div>
        ) : (
          <>
            <TrainingRunsPanel {...state.runsPanelProps} />
            <RunComparisonDiffStrip runA={state.lossChartProps.runA} runB={state.lossChartProps.runB} />
            <TrainingLossChart {...state.lossChartProps} />
            <TrainingSampleComparison {...state.sampleCompareProps} onInspectCulprit={handleInspectCulprit} />
          </>
        )}
      </div>

      {state.importModalTab && (
        <ImportRunModal
          datasetId={datasetId}
          initialTab={state.importModalTab}
          existingRuns={state.runs}
          onClose={state.closeModal}
          onImported={state.handleImported}
        />
      )}
      {state.rawConfigRun && (
        <RawConfigModal runId={state.rawConfigRun.id} runName={state.rawConfigRun.name} onClose={state.closeModal} />
      )}
      {state.editRun && (
        <EditRunModal
          datasetId={datasetId}
          run={state.editRun}
          existingRuns={state.runs}
          onClose={state.closeModal}
          onSaved={state.handleRunEdited}
        />
      )}
      {state.clipCheckRun && (
        <ClipCheckModal
          key={state.clipCheckRun.id}
          run={state.clipCheckRun}
          onClose={state.closeModal}
          onStarted={state.handleClipCheckStarted}
        />
      )}
      {state.deleteRun && (
        <DeleteRunConfirmModal
          run={state.deleteRun}
          busy={state.deleteBusy}
          onCancel={state.closeModal}
          onConfirm={state.handleConfirmDelete}
        />
      )}
    </div>
  );
}
