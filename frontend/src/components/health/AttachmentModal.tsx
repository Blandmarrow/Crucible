import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  datasetAttachmentDetailKey,
  datasetAttachmentsKey,
  LIBRARY_ATTACHMENTS_KEY,
  libraryAttachmentDetailKey,
  noteAttachmentsApi,
  PASTE_ATTACHMENT_FORMATS,
  PASTE_FORMAT_LABELS,
  type AttachmentScope,
  type NoteAttachment,
  type NoteAttachmentDetail,
  type PasteAttachmentFormat,
} from "../../api/noteAttachments";
import { apiErrorDetail } from "../../utils/apiError";
import ModalShell from "../common/ModalShell";
import { notesTokens } from "./notesShare";

export type AttachmentModalMode =
  | { kind: "create"; scope: AttachmentScope; datasetId?: string }
  | { kind: "edit"; attachment: NoteAttachment; datasetId?: string };

interface Props {
  mode: AttachmentModalMode;
  onClose: () => void;
  onSaved?: (saved: NoteAttachmentDetail) => void;
}

const MODAL_STYLE = {
  width: "min(680px, 94vw)",
  maxWidth: "94vw",
  maxHeight: "88vh",
  display: "flex",
  flexDirection: "column",
} as const;

/** Create (paste) or view/edit a dataset-private or shared-library reference doc. */
export default function AttachmentModal({ mode, onClose, onSaved }: Props) {
  const isCreate = mode.kind === "create";
  const scope = isCreate ? mode.scope : mode.attachment.scope;
  const datasetId = mode.datasetId ?? (isCreate ? undefined : (mode.attachment.dataset_id ?? undefined));
  const heading = isCreate
    ? scope === "library"
      ? "Paste doc to shared library"
      : "Paste reference doc"
    : scope === "library"
      ? "Edit library doc"
      : "Edit reference doc";

  const detailQuery = useQuery<NoteAttachmentDetail>({
    queryKey: isCreate
      ? ["note-attachment-none"]
      : scope === "library"
        ? libraryAttachmentDetailKey(mode.attachment.id)
        : datasetAttachmentDetailKey(datasetId!, mode.attachment.id),
    queryFn: () => {
      if (isCreate) throw new Error("unreachable");
      return scope === "library"
        ? noteAttachmentsApi.getLibrary(mode.attachment.id)
        : noteAttachmentsApi.get(datasetId!, mode.attachment.id);
    },
    enabled: !isCreate && (scope === "library" || Boolean(datasetId)),
  });

  return (
    <ModalShell label={heading} onClose={onClose} style={MODAL_STYLE}>
      <h3 style={{ flexShrink: 0 }}>{heading}</h3>

      {isCreate ? (
        <AttachmentForm
          mode={mode}
          datasetId={datasetId}
          initialTitle=""
          initialSummary=""
          initialContent=""
          onClose={onClose}
          onSaved={onSaved}
        />
      ) : detailQuery.isLoading ? (
        <div style={{ padding: "20px 0", fontSize: 12.5, color: "var(--fg-mute)" }}>
          Loading document…
        </div>
      ) : detailQuery.isError || !detailQuery.data ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 12, paddingTop: 6 }}>
          <div style={{ fontSize: 12.5, color: "var(--bad)" }}>
            {apiErrorDetail(detailQuery.error, "Could not load this document.")}
          </div>
          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <button type="button" className="btn" onClick={onClose}>Close</button>
          </div>
        </div>
      ) : (
        <AttachmentForm
          key={`${detailQuery.data.id}:${detailQuery.data.updated_at}`}
          mode={mode}
          detail={detailQuery.data}
          datasetId={datasetId}
          initialTitle={detailQuery.data.title}
          initialSummary={detailQuery.data.summary}
          initialContent={detailQuery.data.content}
          onClose={onClose}
          onSaved={onSaved}
        />
      )}
    </ModalShell>
  );
}

function AttachmentForm({
  mode,
  detail,
  datasetId,
  initialTitle,
  initialSummary,
  initialContent,
  onClose,
  onSaved,
}: {
  mode: AttachmentModalMode;
  detail?: NoteAttachmentDetail;
  datasetId?: string;
  initialTitle: string;
  initialSummary: string;
  initialContent: string;
  onClose: () => void;
  onSaved?: (saved: NoteAttachmentDetail) => void;
}) {
  const uid = useId();
  const qc = useQueryClient();
  const isCreate = mode.kind === "create";
  const scope = isCreate ? mode.scope : mode.attachment.scope;

  const [title, setTitle] = useState(initialTitle);
  const [format, setFormat] = useState<PasteAttachmentFormat>("md");
  const [summary, setSummary] = useState(initialSummary);
  const [content, setContent] = useState(initialContent);

  const invalidate = (saved: NoteAttachmentDetail) => {
    if (scope === "library") {
      // Editing a shared library doc affects every dataset linking it.
      qc.invalidateQueries({ queryKey: ["dataset-attachments"] });
    } else if (datasetId) {
      qc.invalidateQueries({ queryKey: datasetAttachmentsKey(datasetId) });
    }
    qc.invalidateQueries({ queryKey: LIBRARY_ATTACHMENTS_KEY });
    qc.invalidateQueries({ queryKey: ["chat-preview"] });
    if (scope === "library") {
      qc.setQueryData(libraryAttachmentDetailKey(saved.id), saved);
    } else if (datasetId) {
      qc.setQueryData(datasetAttachmentDetailKey(datasetId, saved.id), saved);
    }
  };

  const saveMutation = useMutation({
    mutationFn: async () => {
      const cleanTitle = title.trim();
      const cleanSummary = summary.trim();
      if (isCreate) {
        const body = { title: cleanTitle, format, summary: cleanSummary, content };
        return scope === "library"
          ? noteAttachmentsApi.createLibraryPaste(body)
          : noteAttachmentsApi.createPaste(datasetId!, body);
      }
      const body = { title: cleanTitle, summary: cleanSummary, content };
      return scope === "library"
        ? noteAttachmentsApi.updateLibrary(mode.attachment.id, body)
        : noteAttachmentsApi.update(datasetId!, mode.attachment.id, body);
    },
    onSuccess: (saved) => {
      invalidate(saved);
      toast.success(isCreate ? (scope === "library" ? "Added to shared library" : "Doc attached") : "Doc saved");
      onSaved?.(saved);
      onClose();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save document")),
  });

  const dirty =
    isCreate ||
    title !== initialTitle ||
    summary !== initialSummary ||
    content !== initialContent;
  const canSubmit =
    !saveMutation.isPending &&
    dirty &&
    title.trim().length > 0 &&
    content.trim().length > 0;

  const linkedCount = detail?.linked_dataset_count ?? (isCreate ? 0 : mode.attachment.linked_dataset_count);
  const charCount = content.length;
  const tokenEst = notesTokens(charCount);

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (canSubmit) saveMutation.mutate();
      }}
      style={{ display: "flex", flexDirection: "column", gap: 10, minHeight: 0, flex: 1, marginTop: 4 }}
    >
      {!isCreate && scope === "library" && (
        <div
          role="note"
          data-testid="library-edit-notice"
          style={{
            padding: "8px 10px",
            borderRadius: "var(--r)",
            background: "var(--info-bg)",
            border: "1px solid color-mix(in srgb, var(--info) 35%, transparent)",
            color: "var(--info)",
            fontSize: 12,
            flexShrink: 0,
          }}
        >
          Shared library doc — edits apply to {linkedCount} linked dataset{linkedCount === 1 ? "" : "s"}.
        </div>
      )}

      {!isCreate && detail && (
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--fg-mute)", flexShrink: 0 }}>
          <span className={scope === "library" ? "badge info" : "badge"}>
            {scope === "library" ? "Library" : "Dataset"}
          </span>
          <span className="badge mono">.{detail.format}</span>
          {detail.filename && <span className="mono" style={{ color: "var(--fg-dim)" }}>{detail.filename}</span>}
          <span className="mono" style={{ marginLeft: "auto", color: "var(--fg-dim)" }}>
            [
            {!isCreate && mode.attachment.slug === detail.slug
              ? mode.attachment.effective_slug
              : detail.effective_slug}
            ]
          </span>
        </div>
      )}

      <div style={{ display: "grid", gridTemplateColumns: isCreate ? "1fr 160px" : "1fr", gap: 10, flexShrink: 0 }}>
        <div>
          <label className="label" htmlFor={`${uid}-title`}>Title</label>
          <input
            id={`${uid}-title`}
            className="input"
            autoFocus={isCreate}
            maxLength={200}
            placeholder="e.g. Style Guide or Tagging Spec"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            required
          />
        </div>
        {isCreate && (
          <div>
            <label className="label" htmlFor={`${uid}-format`}>Format</label>
            <select
              id={`${uid}-format`}
              className="select"
              style={{ width: "100%" }}
              value={format}
              onChange={(e) => setFormat(e.target.value as PasteAttachmentFormat)}
            >
              {PASTE_ATTACHMENT_FORMATS.map((f) => (
                <option key={f} value={f}>{PASTE_FORMAT_LABELS[f]}</option>
              ))}
            </select>
          </div>
        )}
      </div>

      <div style={{ flexShrink: 0 }}>
        <label className="label" htmlFor={`${uid}-summary`}>Summary (optional)</label>
        <input
          id={`${uid}-summary`}
          className="input"
          maxLength={300}
          placeholder="One-line summary shown in the analyst's reference list"
          value={summary}
          onChange={(e) => setSummary(e.target.value)}
        />
      </div>

      <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 8 }}>
          <label className="label" htmlFor={`${uid}-content`}>Content</label>
          <span className="mono" style={{ fontSize: 11, color: "var(--fg-dim)" }} data-testid="attachment-char-count">
            {charCount.toLocaleString()} chars · ~{tokenEst.toLocaleString()} tokens
          </span>
        </div>
        <textarea
          id={`${uid}-content`}
          className="input mono"
          rows={12}
          placeholder="Paste Markdown, plain text, YAML, JSON, CSV, or TOML…"
          value={content}
          onChange={(e) => setContent(e.target.value)}
          required
          style={{ flex: 1, minHeight: 160, fontSize: 12 }}
        />
      </div>

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4, flexShrink: 0 }}>
        <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
        <button type="submit" className="btn primary" disabled={!canSubmit}>
          {saveMutation.isPending
            ? "Saving…"
            : isCreate
              ? scope === "library"
                ? "Add to library"
                : "Attach doc"
              : "Save"}
        </button>
      </div>
    </form>
  );
}
