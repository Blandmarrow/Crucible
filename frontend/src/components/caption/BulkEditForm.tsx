import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { captionsApi, type BulkEditRequest } from "../../api/captions";
import { FLAG_OPTIONS } from "../../constants/flags";
import { invalidateCaptionScope } from "../../constants/queryKeys";
import { apiErrorDetail } from "../../utils/apiError";
import ConfirmDialog from "../common/ConfirmDialog";

type Operation = BulkEditRequest["operation"];

const OPERATIONS: Operation[] = ["prepend", "append", "remove", "find_replace", "clear"];

const OP_LABEL: Record<Operation, string> = {
  prepend: "Prepend",
  append: "Append",
  remove: "Remove",
  find_replace: "Find & Replace",
  clear: "Clear",
};

interface Props {
  datasetId: string;
  imageIds?: string[];
  /** When provided, use these flags and hide the internal flag selector. */
  qualityFlags?: string[];
  subfolder?: string;
  disabled?: boolean;
  onSuccess?: (affected: number, skipped: number) => void;
  onCancel?: () => void;
}

export default function BulkEditForm({ datasetId, imageIds, qualityFlags, subfolder, disabled, onSuccess, onCancel }: Props) {
  const qc = useQueryClient();
  const [operation, setOperation] = useState<Operation>("append");
  const [text, setText] = useState("");
  const [replacement, setReplacement] = useState("");
  const [useRegex, setUseRegex] = useState(false);
  // "cat" otherwise matches inside "category"; off while a regex is on, which says its own.
  const [wholeWord, setWholeWord] = useState(false);
  const [internalFlags, setInternalFlags] = useState<Set<string>>(new Set());
  const [result, setResult] = useState<{ affected: number; skipped: number } | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const isClear = operation === "clear";

  const activeFlags = qualityFlags ?? [...internalFlags];

  const toggleFlag = (key: string) => {
    setInternalFlags(prev => {
      const next = new Set(prev);
      next.has(key) ? next.delete(key) : next.add(key);
      return next;
    });
  };

  const mutation = useMutation({
    // The operation travels as the mutation's variable, so `onSuccess` reports the one
    // that was sent even if the user switches buttons while the request is in flight.
    mutationFn: (op: Operation) => {
      const req: BulkEditRequest = {
        operation: op,
        text: op === "clear" ? "" : text,
        replacement: op === "find_replace" ? replacement : "",
        use_regex: op === "clear" ? false : useRegex,
        whole_word: (op === "remove" || op === "find_replace") && !useRegex && wholeWord,
        image_ids: imageIds,
        quality_flags: activeFlags.length > 0 ? activeFlags : undefined,
        subfolder,
      };
      return captionsApi.bulkEdit(datasetId, req);
    },
    onSuccess: (data, op) => {
      const cleared = op === "clear";
      // Captions are rewritten across many images we don't individually track, so the
      // per-image families go at their prefix too: an open detail view refreshes now.
      invalidateCaptionScope(qc, datasetId);
      setResult(data);
      onSuccess?.(data.affected, data.skipped);
      const plural = data.affected !== 1 ? "s" : "";
      if (data.affected === 0) {
        toast(cleared ? "No captions to clear — nothing was changed" : "No captions matched — nothing was changed");
      } else {
        toast.success(cleared ? `Cleared ${data.affected} caption${plural}` : `Updated ${data.affected} caption${plural}`);
      }
    },
    // The server's reason, not a fixed string: an invalid regex is a 400 reading
    // "Invalid regex: …" (it used to be a 200 toasted as "No captions matched"),
    // and a runaway one a 408. Nothing here closes or clears — the toolbar's
    // close-and-clear runs only from `onSuccess` — so the pattern and the
    // selection both survive for the user to fix the typo (GPT-031).
    onError: (err) => toast.error(apiErrorDetail(err, "Bulk edit failed")),
  });

  const canSubmit = !disabled && !mutation.isPending && (isClear || text.trim().length > 0);

  const scopeLabel = imageIds != null
    ? `${imageIds.length} selected image${imageIds.length !== 1 ? "s" : ""}`
    : subfolder
      ? `all images in subfolder "${subfolder}"`
      : "all images in dataset";

  return (
    <div className="space-y-4">
      {/* Operation selector */}
      <div>
        <label className="label">Operation</label>
        <div className="flex gap-1.5 flex-wrap">
          {OPERATIONS.map(op => (
            <button
              key={op}
              className={`btn btn-sm ${operation === op ? "btn-primary" : "btn-secondary"}`}
              onClick={() => { setOperation(op); setResult(null); }}
            >
              {OP_LABEL[op]}
            </button>
          ))}
        </div>
      </div>

      {isClear && (
        <p className="text-sm text-fg-mute">
          Empties every caption in scope and deletes its <code>.txt</code> file.
        </p>
      )}

      {/* Text inputs */}
      {(operation === "prepend" || operation === "append") && (
        <div>
          <label className="label">
            Text to {operation === "prepend" ? "add at start" : "add at end"}
          </label>
          <input
            className="input w-full"
            value={text}
            onChange={e => { setText(e.target.value); setResult(null); }}
            placeholder={operation === "prepend" ? "e.g. high quality," : "e.g. , masterpiece"}
            autoFocus
          />
        </div>
      )}

      {operation === "remove" && (
        <div className="space-y-2">
          <div>
            <label className="label">Text to remove</label>
            <input
              className="input w-full"
              value={text}
              onChange={e => { setText(e.target.value); setResult(null); }}
              placeholder="e.g. low quality,"
              autoFocus
            />
          </div>
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <input type="checkbox" checked={useRegex} onChange={e => setUseRegex(e.target.checked)} />
            Use regular expression
          </label>
          <label className={`flex items-center gap-2 text-sm ${useRegex ? "opacity-50" : "cursor-pointer"}`}>
            <input type="checkbox" checked={wholeWord && !useRegex} disabled={useRegex}
                   onChange={e => setWholeWord(e.target.checked)} />
            Whole words only
          </label>
        </div>
      )}

      {operation === "find_replace" && (
        <div className="space-y-2">
          <div>
            <label className="label">Find</label>
            <input
              className="input w-full"
              value={text}
              onChange={e => { setText(e.target.value); setResult(null); }}
              placeholder="Text to find…"
              autoFocus
            />
          </div>
          <div>
            <label className="label">Replace with</label>
            <input
              className="input w-full"
              value={replacement}
              onChange={e => { setReplacement(e.target.value); setResult(null); }}
              placeholder="Replacement text (leave empty to delete)"
            />
          </div>
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <input type="checkbox" checked={useRegex} onChange={e => setUseRegex(e.target.checked)} />
            Use regular expression
          </label>
          <label className={`flex items-center gap-2 text-sm ${useRegex ? "opacity-50" : "cursor-pointer"}`}>
            <input type="checkbox" checked={wholeWord && !useRegex} disabled={useRegex}
                   onChange={e => setWholeWord(e.target.checked)} />
            Whole words only
          </label>
        </div>
      )}

      {/* Internal flag filter — only shown when qualityFlags is not controlled externally */}
      {qualityFlags === undefined && (
        <div>
          <label className="label">Exclude images with flags (optional)</label>
          <div className="flex flex-wrap gap-1.5">
            {FLAG_OPTIONS.map(({ key, label }) => (
              <button
                key={key}
                className={`btn btn-sm ${internalFlags.has(key) ? "btn-primary" : "btn-secondary"}`}
                onClick={() => toggleFlag(key)}
              >
                {label}
              </button>
            ))}
          </div>
          {internalFlags.size > 0 && (
            <p className="text-xs text-fg-dim mt-1">
              Will skip images flagged as: {[...internalFlags].map(f => FLAG_OPTIONS.find(o => o.key === f)?.label).join(" or ")}
            </p>
          )}
        </div>
      )}

      {/* Scope info */}
      <p className="text-xs text-fg-dim">
        Scope: <span className="text-fg-mute">{scopeLabel}</span>
        {activeFlags.length > 0 && ", excluding flagged images"}
      </p>

      {/* Result */}
      {result && (
        <div className="flex items-center gap-2 text-sm">
          <span className="badge badge-good">{result.affected} updated</span>
          {result.skipped > 0 && <span className="badge">{result.skipped} skipped</span>}
        </div>
      )}

      {/* Actions */}
      <div className="flex gap-2 justify-end pt-1">
        {onCancel && (
          <button className="btn-ghost" onClick={onCancel} disabled={mutation.isPending}>
            Cancel
          </button>
        )}
        <button
          className={isClear ? "btn-danger" : "btn-primary"}
          onClick={() => (isClear ? setConfirmClear(true) : mutation.mutate(operation))}
          disabled={!canSubmit}
        >
          {mutation.isPending ? "Applying…" : "Apply"}
        </button>
      </div>

      {confirmClear && (
        <ConfirmDialog
          title="Clear captions?"
          message={
            `This empties the captions of ${scopeLabel}` +
            `${activeFlags.length > 0 ? ", excluding flagged images" : ""}, and deletes their .txt files. ` +
            "It can't be undone unless a snapshot holds them."
          }
          confirmLabel="Clear captions"
          danger
          onCancel={() => setConfirmClear(false)}
          onConfirm={() => { setConfirmClear(false); mutation.mutate("clear"); }}
        />
      )}
    </div>
  );
}
