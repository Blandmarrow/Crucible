import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { FilePlus2, Trash2, Upload } from "lucide-react";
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
import ModalShell from "../common/ModalShell";
import AttachmentModal, { type AttachmentModalMode } from "./AttachmentModal";
import { notesTokens } from "./notesShare";

interface Props {
  datasetId: string;
  onClose: () => void;
}

const MODAL_STYLE = {
  width: "min(680px, 94vw)",
  maxHeight: "88vh",
  display: "flex",
  flexDirection: "column",
} as const;

/** Manage the app-wide shared document library and link/unlink docs for this dataset. */
export default function AttachmentLibraryModal({ datasetId, onClose }: Props) {
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [modalMode, setModalMode] = useState<AttachmentModalMode | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [pendingLinks, setPendingLinks] = useState<Record<string, boolean>>({});
  const [uploading, setUploading] = useState(false);

  const { data, isLoading, isError, error } = useQuery({
    queryKey: [...LIBRARY_ATTACHMENTS_KEY, datasetId],
    queryFn: () => noteAttachmentsApi.listLibrary(datasetId),
  });

  const invalidate = (libraryId?: string) =>
    Promise.all([
      qc.invalidateQueries({ queryKey: datasetAttachmentsKey(datasetId) }),
      qc.invalidateQueries({ queryKey: LIBRARY_ATTACHMENTS_KEY }),
      qc.invalidateQueries({ queryKey: ["chat-preview"] }),
      ...(libraryId ? [qc.invalidateQueries({ queryKey: libraryAttachmentDetailKey(libraryId) })] : []),
    ]);

  const clearPendingLink = (id: string) => {
    setPendingLinks((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
  };

  const toggleLink = useMutation({
    mutationFn: async ({ id, nextLinked }: { id: string; nextLinked: boolean }) => {
      if (nextLinked) {
        await noteAttachmentsApi.linkLibrary(datasetId, id);
      } else {
        await noteAttachmentsApi.unlinkLibrary(datasetId, id);
      }
      await invalidate(id);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not update library link")),
    onSettled: (_data, _err, { id }) => {
      clearPendingLink(id);
    },
  });

  const handleToggleLink = (id: string, nextLinked: boolean) => {
    // Keep the controlled checkbox in its clicked state until the save and refetches settle.
    setPendingLinks((prev) => ({ ...prev, [id]: nextLinked }));
    toggleLink.mutate({ id, nextLinked });
  };

  const deleteDoc = useMutation({
    mutationFn: (id: string) => noteAttachmentsApi.removeLibrary(id),
    onSuccess: (_data, id) => {
      setConfirmDeleteId(null);
      qc.removeQueries({ queryKey: libraryAttachmentDetailKey(id) });
      void invalidate();
      toast.success("Deleted from shared library");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not delete library doc")),
  });

  const handleUploadFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList);
    if (fileInputRef.current) fileInputRef.current.value = "";

    const valid: File[] = [];
    for (const f of files) {
      if (f.size > MAX_ATTACHMENT_UPLOAD_BYTES) {
        toast.error(`“${f.name}” exceeds the 25 MB upload limit.`);
      } else {
        valid.push(f);
      }
    }
    if (!valid.length) return;

    setUploading(true);
    let added = 0;
    try {
      for (const file of valid) {
        try {
          await noteAttachmentsApi.uploadLibrary(file);
          added += 1;
        } catch (err) {
          toast.error(apiErrorDetail(err, `Could not upload “${file.name}”`));
        }
      }
      if (added > 0) {
        invalidate();
        toast.success(added === 1 ? "Uploaded to shared library" : `Uploaded ${added} docs to shared library`);
      }
    } finally {
      setUploading(false);
    }
  };

  const items = data?.items ?? [];

  return (
    <>
      <ModalShell label="Shared doc library" onClose={onClose} style={MODAL_STYLE}>
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, flexShrink: 0 }}>
          <div>
            <h3>Shared doc library</h3>
            <p style={{ marginBottom: 10 }}>
              Link shared reference docs into this dataset. Edits to a library doc apply everywhere it is linked.
            </p>
          </div>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 12, flexShrink: 0 }}>
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPTED_ATTACHMENT_EXTENSIONS}
            multiple
            style={{ display: "none" }}
            onChange={(e) => { void handleUploadFiles(e.target.files); }}
          />
          <button
            type="button"
            className="btn sm"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
          >
            <Upload size={12} aria-hidden="true" />
            {uploading ? "Uploading…" : "Upload to library"}
          </button>
          <button
            type="button"
            className="btn sm"
            onClick={() => setModalMode({ kind: "create", scope: "library", datasetId })}
          >
            <FilePlus2 size={12} aria-hidden="true" />
            Paste to library
          </button>
        </div>

        <div style={{ flex: 1, minHeight: 140, overflowY: "auto", display: "flex", flexDirection: "column", gap: 6 }}>
          {isLoading ? (
            <div style={{ fontSize: 12.5, color: "var(--fg-mute)", padding: "16px 0" }}>
              Loading shared library…
            </div>
          ) : isError ? (
            <div role="alert" style={{ fontSize: 12.5, color: "var(--bad)", padding: "16px 0" }}>
              {apiErrorDetail(error, "Could not load shared library.")}
            </div>
          ) : items.length === 0 ? (
            <div
              style={{
                padding: "24px 16px",
                textAlign: "center",
                fontSize: 12.5,
                color: "var(--fg-mute)",
                border: "1px dashed var(--line-2)",
                borderRadius: "var(--r)",
              }}
            >
              No shared library docs yet. Upload or paste a guide to reuse it across datasets.
            </div>
          ) : (
            items.map((att) => (
              <LibraryRow
                key={att.id}
                att={att}
                checked={pendingLinks[att.id] ?? att.linked}
                busy={toggleLink.isPending || deleteDoc.isPending}
                confirmingDelete={confirmDeleteId === att.id}
                onToggleLink={(nextLinked) => handleToggleLink(att.id, nextLinked)}
                onOpen={() => setModalMode({ kind: "edit", attachment: att, datasetId })}
                onRequestDelete={() => setConfirmDeleteId(att.id)}
                onCancelDelete={() => setConfirmDeleteId(null)}
                onConfirmDelete={() => deleteDoc.mutate(att.id)}
              />
            ))
          )}
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 14, flexShrink: 0 }}>
          <button type="button" className="btn" onClick={onClose}>Close</button>
        </div>
      </ModalShell>

      {modalMode && (
        <AttachmentModal
          mode={modalMode}
          onClose={() => setModalMode(null)}
        />
      )}
    </>
  );
}

function LibraryRow({
  att,
  checked,
  busy,
  confirmingDelete,
  onToggleLink,
  onOpen,
  onRequestDelete,
  onCancelDelete,
  onConfirmDelete,
}: {
  att: NoteAttachment;
  checked: boolean;
  busy: boolean;
  confirmingDelete: boolean;
  onToggleLink: (nextLinked: boolean) => void;
  onOpen: () => void;
  onRequestDelete: () => void;
  onCancelDelete: () => void;
  onConfirmDelete: () => void;
}) {
  const tokenEst = notesTokens(att.char_count);

  return (
    <div
      data-testid="library-attachment-row"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 6,
        padding: "8px 10px",
        borderRadius: "var(--r)",
        background: "var(--surface-2)",
        border: "1px solid var(--line)",
      }}
    >
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10 }}>
        <input
          type="checkbox"
          className="checkbox"
          aria-label={`Link ${att.title} to this dataset`}
          checked={checked}
          disabled={busy}
          onChange={(e) => onToggleLink(e.target.checked)}
          style={{ marginTop: 3 }}
        />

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
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 5, marginTop: 3 }}>
            <span className="badge mono">.{att.format}</span>
            <span className="mono" style={{ fontSize: 10.5, color: "var(--fg-dim)" }}>
              {att.char_count.toLocaleString()} chars · ~{tokenEst.toLocaleString()} tokens
            </span>
            <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>
              · Linked to {att.linked_dataset_count} dataset{att.linked_dataset_count === 1 ? "" : "s"}
            </span>
          </div>
          {att.summary && (
            <div
              style={{
                fontSize: 11.5,
                color: "var(--fg-mute)",
                marginTop: 3,
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {att.summary}
            </div>
          )}
        </button>

        {!confirmingDelete && (
          <button
            type="button"
            className="btn sm ghost danger"
            aria-label={`Delete ${att.title}`}
            disabled={busy}
            onClick={onRequestDelete}
          >
            <Trash2 size={12} aria-hidden="true" />
            Delete
          </button>
        )}
      </div>

      {confirmingDelete && (
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            paddingTop: 6,
            borderTop: "1px solid var(--line)",
            fontSize: 12,
          }}
        >
          <span style={{ color: "var(--bad)" }}>
            Delete from library? Currently linked to {att.linked_dataset_count} dataset
            {att.linked_dataset_count === 1 ? "" : "s"}.
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" className="btn sm ghost" disabled={busy} onClick={onCancelDelete}>
              Cancel
            </button>
            <button type="button" className="btn sm danger" disabled={busy} onClick={onConfirmDelete}>
              Confirm delete
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
