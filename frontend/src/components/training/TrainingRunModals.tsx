import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Check, Copy, ShieldAlert, X } from "lucide-react";
import { trainingApi, trainingRunDetailKey } from "../../api/training";
import type { TrainingRunSummary } from "../../types/training";
import { apiErrorDetail } from "../../utils/apiError";
import { copyText } from "../../utils/clipboard";
import ConfirmDialog from "../common/ConfirmDialog";
import ModalShell from "../common/ModalShell";
import NumberField from "../common/NumberField";

export { EditRunModal } from "./EditRunModal";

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
  const dsNums = run.dataset_summary_json?.numbers;
  const hasRecordedScorer = Boolean(dsNums && Object.prototype.hasOwnProperty.call(dsNums, "aesthetic_model"));
  const hasAestheticMean = typeof dsNums?.score_means?.aesthetic === "number";
  const datasetUsesV25 = hasRecordedScorer && dsNums?.aesthetic_model === "v2_5";
  const defaultThreshold = run.memorization_threshold ?? 0.92;
  const [threshold, setThreshold] = useState<number>(defaultThreshold);
  const [forceReembed, setForceReembed] = useState(false);
  const [scoreAestheticV25, setScoreAestheticV25] = useState(datasetUsesV25);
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
        score_aesthetic_v2_5: scoreAestheticV25,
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
          training images using CLIP cosine similarity to flag{" "}
          <strong className="text-fg">potential memorization</strong>. Corpus resolution follows{" "}
          <span className="font-mono text-fg">export → version → live</span>: this run will check
          against <strong className="text-fg">{corpusSourceHint}</strong>. High CLIP cosine
          similarity is a useful warning sign, not proof of memorization — inspect the matched
          training image to confirm.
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
            Samples with nearest-neighbor cosine &gt; {threshold.toFixed(2)} are flagged for
            potential memorization review.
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

        <label className="flex items-start gap-2 cursor-pointer text-xs">
          <input
            type="checkbox"
            className="checkbox mt-0.5"
            data-testid="clip-check-v25-checkbox"
            checked={scoreAestheticV25}
            onChange={(e) => setScoreAestheticV25(e.target.checked)}
          />
          <span>
            <span className="font-medium text-fg">Also score samples with Aesthetic V2.5 (GPU)</span>
            <span className="block text-fg-mute text-[11px]">
              CPU LAION aesthetic scoring runs automatically (0 MB VRAM). Enable V2.5 for a second GPU pass
              {datasetUsesV25
                ? " — pre-checked to match this run's V2.5-scored dataset."
                : !hasRecordedScorer && hasAestheticMean
                  ? " — run was imported before the dataset scorer was recorded; tick manually if your dataset uses V2.5."
                  : " to compare checkpoints on the Aesthetic V2.5 scale."}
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
