import { useState, type ReactNode } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ScanEye } from "lucide-react";
import toast from "react-hot-toast";
import { captioningApi } from "../../api/captioning";
import { autoCheckNotice, missingChecksMessage, useCheckChoice } from "../../hooks/useCheckChoice";
import { apiErrorDetail } from "../../utils/apiError";
import ModalShell from "../common/ModalShell";
import CheckModelPicker from "./CheckModelPicker";

interface Props {
  datasetId: string;
  /** The selected ids that belong to `datasetId`: a check runs on one dataset at a time. */
  imageIds: string[];
  overlayClassName: string;
  /** The toolbar's per-dataset badges, shown under the heading as its other dialogs do. */
  datasetBreakdown?: ReactNode;
  onClose: () => void;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** "Check captions" from the gallery's selection toolbar: asks the remembered vision model
 *  whether each selected caption matches its image. See docs/dev/analyst/caption-check-panel.md. */
export default function CheckCaptionsDialog({ datasetId, imageIds, overlayClassName, datasetBreakdown, onClose }: Props) {
  const choice = useCheckChoice();
  const { options, providers, provider, model, canRun } = choice;
  const [changing, setChanging] = useState(false);
  const [again, setAgain] = useState(false);

  const { data: preview, isError } = useQuery({
    queryKey: ["images", datasetId, "caption-check-preview", imageIds],
    queryFn: () => captioningApi.checkPreview({ dataset_id: datasetId, image_ids: imageIds }),
  });
  const captioned = preview?.captioned ?? 0;
  const needs = preview?.needs_check ?? 0;
  const already = captioned - needs;
  const willAsk = again && already > 0 ? captioned : needs;
  const uncaptioned = imageIds.length - captioned;

  const start = useMutation({
    mutationFn: () => captioningApi.startCheck({
      dataset_id: datasetId, provider_id: provider!.id, model, image_ids: imageIds,
      recheck_all: again && already > 0,
    }),
    onSuccess: (data) => {
      if (data.job_id === null) {
        toast(data.message);
        return;
      }
      toast.success(`Checking ${plural(data.total, "caption")}…`);
      onClose();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "The check could not start.")),
  });

  const noProvider = !!options && providers.length === 0;
  const canStart = canRun && !!preview && willAsk > 0 && !start.isPending;
  const autoNotice = autoCheckNotice(choice);

  return (
    <ModalShell
      label={`Check ${plural(imageIds.length, "caption")}`}
      onClose={onClose}
      overlayClassName={overlayClassName}
      className="card p-5 w-full max-w-md space-y-4 max-h-[80vh] overflow-y-auto"
    >
      <h4 className="font-medium flex items-center gap-2">
        <ScanEye size={16} /> Check {plural(imageIds.length, "caption")}
      </h4>
      {datasetBreakdown}
      <p className="text-sm text-fg-dim" style={{ margin: 0 }}>
        Asks a vision model whether each caption describes its image.
      </p>

      {noProvider ? (
        <p className="text-sm" style={{ color: "var(--warn)", margin: 0 }} data-testid="check-dialog-none">
          {options.images_off > 0
            ? "No provider is set to receive images. Turn on Send images for one in Settings → LLM Providers."
            : "Add an LLM provider with a vision model in Settings → LLM Providers first."}
        </p>
      ) : (
        <div className="space-y-2 text-sm" data-testid="check-dialog-model">
          <div className="flex items-center justify-between gap-2">
            <span data-testid="check-dialog-summary">
              {provider ? `${provider.name} · ${model || "no model"}` : "Loading…"}
            </span>
            <button type="button" className="btn-ghost btn-sm" onClick={() => setChanging((v) => !v)}>
              {changing ? "Done" : "Change"}
            </button>
          </div>
          {provider && (
            <p className="text-xs text-fg-dim" style={{ margin: 0 }} data-testid="check-dialog-resolution">
              Sending images at {provider.side} px
            </p>
          )}
          {provider && !canRun && model && !changing && (
            <p style={{ margin: 0, color: "var(--warn)" }}>
              {missingChecksMessage(choice, "banner")}
            </p>
          )}
          {provider && autoNotice && model && !changing && (
            <p className="text-xs text-fg-dim" style={{ margin: 0 }}>
              {autoNotice}
            </p>
          )}
          {changing && (
            <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 12.5 }}>
              <CheckModelPicker choice={choice} />
            </div>
          )}
        </div>
      )}

      {preview && already > 0 && (
        <div className="text-sm space-y-1">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} data-testid="check-dialog-again" />
            Ask again about the {already} that already {already === 1 ? "has" : "have"} a current answer
          </label>
          <p className="text-xs text-fg-dim" style={{ margin: 0 }}>
            {again
              ? `On: all ${captioned} are asked.`
              : `Off: those ${already} are skipped, ${needs} ${needs === 1 ? "is" : "are"} asked.`}
          </p>
        </div>
      )}

      {preview && uncaptioned > 0 && (
        <p className="text-xs text-fg-dim" style={{ margin: 0 }} data-testid="check-dialog-uncaptioned">
          {uncaptioned} {uncaptioned === 1 ? "has" : "have"} no caption and {uncaptioned === 1 ? "is" : "are"} not checked.
        </p>
      )}
      {preview && willAsk === 0 && (
        <p className="text-sm text-fg-dim" style={{ margin: 0 }} data-testid="check-dialog-nothing">No captions to check</p>
      )}
      {isError && <p className="text-sm" style={{ color: "var(--bad)", margin: 0 }}>The counts could not be loaded.</p>}

      <div className="flex justify-end gap-2">
        <button className="btn-secondary" onClick={onClose}>Cancel</button>
        <button className="btn-primary" disabled={!canStart} onClick={() => start.mutate()} data-testid="check-dialog-start"
          title={!canRun && model ? missingChecksMessage(choice, "run") : undefined}>
          {start.isPending ? "Starting…" : `Check ${plural(willAsk, "caption")}`}
        </button>
      </div>
    </ModalShell>
  );
}
