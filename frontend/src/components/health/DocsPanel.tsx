import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { FilePlus2, Library, Upload } from "lucide-react";
import {
  ACCEPTED_ATTACHMENT_EXTENSIONS,
  datasetAttachmentsKey,
  LIBRARY_ATTACHMENTS_KEY,
  libraryAttachmentDetailKey,
  MAX_ATTACHMENT_UPLOAD_BYTES,
  noteAttachmentsApi,
  type NoteAttachment,
} from "../../api/noteAttachments";
import { apiErrorDetail } from "../../utils/apiError";
import AttachmentLibraryModal from "./AttachmentLibraryModal";
import AttachmentModal, { type AttachmentModalMode } from "./AttachmentModal";
import { notesTokens } from "./notesShare";

/** The Docs tab of NotesRail: upload, paste, drag-and-drop, and shared library links. */
export default function DocsPanel({ datasetId }: { datasetId: string }) {
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const dragDepthRef = useRef(0);

  const [isDragging, setIsDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [modalMode, setModalMode] = useState<AttachmentModalMode | null>(null);
  const [libraryOpen, setLibraryOpen] = useState(false);

  const { data, isLoading, isError, error } = useQuery({
    queryKey: datasetAttachmentsKey(datasetId),
    queryFn: () => noteAttachmentsApi.list(datasetId),
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: datasetAttachmentsKey(datasetId) });
    qc.invalidateQueries({ queryKey: LIBRARY_ATTACHMENTS_KEY });
    qc.invalidateQueries({ queryKey: ["chat-preview"] });
  };

  const detachMutation = useMutation({
    mutationFn: (att: NoteAttachment) =>
      att.scope === "library"
        ? noteAttachmentsApi.unlinkLibrary(datasetId, att.id)
        : noteAttachmentsApi.remove(datasetId, att.id),
    onSuccess: (_data, att) => {
      invalidate();
      if (att.scope === "library") {
        qc.invalidateQueries({ queryKey: libraryAttachmentDetailKey(att.id) });
      }
      toast.success(att.scope === "library" ? "Unlinked from dataset" : "Doc removed");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not update attached docs")),
  });

  const uploadFiles = async (files: File[]) => {
    if (!files.length) return;
    const valid: File[] = [];
    for (const file of files) {
      if (file.size > MAX_ATTACHMENT_UPLOAD_BYTES) {
        toast.error(`“${file.name}” exceeds the 25 MB upload limit.`);
      } else {
        valid.push(file);
      }
    }
    if (!valid.length) return;

    setUploading(true);
    let added = 0;
    try {
      for (const file of valid) {
        try {
          await noteAttachmentsApi.upload(datasetId, file);
          added += 1;
        } catch (err) {
          toast.error(apiErrorDetail(err, `Could not upload “${file.name}”`));
        }
      }
      if (added > 0) {
        invalidate();
        toast.success(added === 1 ? "Doc attached" : `Attached ${added} docs`);
      }
    } finally {
      setUploading(false);
    }
  };

  const handleFileChange = (list: FileList | null) => {
    if (!list || list.length === 0) return;
    const files = Array.from(list);
    if (fileInputRef.current) fileInputRef.current.value = "";
    void uploadFiles(files);
  };

  const hasFiles = (e: React.DragEvent) => Array.from(e.dataTransfer.types).includes("Files");

  const onDragEnter = (e: React.DragEvent) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setIsDragging(true);
  };

  const onDragOver = (e: React.DragEvent) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  };

  const onDragLeave = (e: React.DragEvent) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setIsDragging(false);
  };

  const onDrop = (e: React.DragEvent) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepthRef.current = 0;
    setIsDragging(false);
    if (uploading) return;
    const files = Array.from(e.dataTransfer.files);
    void uploadFiles(files);
  };

  const items = data?.items ?? [];

  return (
    <div
      data-testid="docs-panel"
      onDragEnter={onDragEnter}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
      style={{
        display: "flex",
        flexDirection: "column",
        flex: "1 1 auto",
        minHeight: 0,
        outline: isDragging ? "2px dashed var(--accent)" : undefined,
        outlineOffset: isDragging ? -2 : undefined,
        background: isDragging ? "var(--accent-glow)" : undefined,
        borderRadius: "0 0 var(--r-lg) var(--r-lg)",
      }}
    >
      <div className="health-notes-controls">
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPTED_ATTACHMENT_EXTENSIONS}
            multiple
            data-testid="docs-file-input"
            style={{ display: "none" }}
            onChange={(e) => handleFileChange(e.target.files)}
          />
          <button
            type="button"
            className="btn sm"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
          >
            <Upload size={12} aria-hidden="true" />
            {uploading ? "Uploading…" : "Upload file"}
          </button>
          <button
            type="button"
            className="btn sm"
            onClick={() => setModalMode({ kind: "create", scope: "dataset", datasetId })}
          >
            <FilePlus2 size={12} aria-hidden="true" />
            Paste text
          </button>
          <button
            type="button"
            className="btn sm"
            onClick={() => setLibraryOpen(true)}
          >
            <Library size={12} aria-hidden="true" />
            Library…
          </button>
        </div>
        <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
          Read on demand by the analyst via tools — not counted against the notes character limit.
        </span>
      </div>

      <div className="health-notes-body" style={{ gap: 8 }}>
        {isDragging && (
          <div
            style={{
              padding: "10px 12px",
              borderRadius: "var(--r)",
              border: "1px dashed var(--accent)",
              background: "var(--surface-1)",
              color: "var(--accent-text)",
              fontSize: 12,
              textAlign: "center",
            }}
          >
            Drop files here to attach (.md, .txt, .pdf, .yaml, .json, .csv, .toml — max 25 MB)
          </div>
        )}

        {isLoading ? (
          <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>Loading attached docs…</div>
        ) : isError ? (
          <div role="alert" style={{ fontSize: 12, color: "var(--bad)" }}>
            {apiErrorDetail(error, "Could not load attached docs.")}
          </div>
        ) : items.length === 0 ? (
          <div
            style={{
              padding: "18px 12px",
              textAlign: "center",
              fontSize: 12,
              color: "var(--fg-mute)",
              border: "1px dashed var(--line-2)",
              borderRadius: "var(--r)",
              lineHeight: 1.5,
            }}
          >
            No reference docs attached yet. Drop a file here, upload or paste text, or link one from the shared library.
          </div>
        ) : (
          <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
            {items.map((att) => (
              <AttachmentRow
                key={att.id}
                att={att}
                busy={detachMutation.isPending}
                onOpen={() => setModalMode({ kind: "edit", attachment: att, datasetId })}
                onDetach={() => detachMutation.mutate(att)}
              />
            ))}
          </ul>
        )}
      </div>

      {modalMode && (
        <AttachmentModal
          mode={modalMode}
          onClose={() => setModalMode(null)}
        />
      )}

      {libraryOpen && (
        <AttachmentLibraryModal
          datasetId={datasetId}
          onClose={() => setLibraryOpen(false)}
        />
      )}
    </div>
  );
}

function AttachmentRow({
  att,
  busy,
  onOpen,
  onDetach,
}: {
  att: NoteAttachment;
  busy: boolean;
  onOpen: () => void;
  onDetach: () => void;
}) {
  const tokenEst = notesTokens(att.char_count);
  const isLibrary = att.scope === "library";

  return (
    <li
      data-testid="attachment-row"
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: 8,
        padding: "8px 10px",
        borderRadius: "var(--r)",
        background: "var(--surface-2)",
        border: "1px solid var(--line)",
      }}
    >
      <button
        type="button"
        onClick={onOpen}
        style={{
          flex: 1,
          minWidth: 0,
          textAlign: "left",
          background: "none",
          border: 0,
          padding: 0,
          cursor: "pointer",
          color: "var(--fg)",
          font: "inherit",
        }}
      >
        <div style={{ fontSize: 12.5, fontWeight: 500, overflowWrap: "anywhere" }}>{att.title}</div>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 4, marginTop: 4 }}>
          <span className={isLibrary ? "badge info" : "badge"}>
            {isLibrary ? "Library" : "Dataset"}
          </span>
          <span className="badge mono">.{att.format}</span>
          <span className="mono" style={{ fontSize: 10.5, color: "var(--fg-dim)" }}>
            {att.char_count.toLocaleString()} chars · ~{tokenEst.toLocaleString()} tokens
          </span>
        </div>
        {att.summary && (
          <div
            style={{
              fontSize: 11.5,
              color: "var(--fg-mute)",
              marginTop: 4,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {att.summary}
          </div>
        )}
      </button>

      <button
        type="button"
        className={isLibrary ? "btn sm ghost" : "btn sm ghost danger"}
        aria-label={isLibrary ? `Unlink ${att.title}` : `Remove ${att.title}`}
        disabled={busy}
        onClick={onDetach}
        style={{ flexShrink: 0 }}
      >
        {isLibrary ? "Unlink" : "Remove"}
      </button>
    </li>
  );
}
