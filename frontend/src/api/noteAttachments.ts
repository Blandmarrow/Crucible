import client from "./client";

/** Query keys for dataset attachments and the shared document library. */
export const datasetAttachmentsKey = (datasetId: string) => ["dataset-attachments", datasetId] as const;
export const LIBRARY_ATTACHMENTS_KEY = ["note-attachments-library"] as const;
export const datasetAttachmentDetailKey = (datasetId: string, id: string) =>
  ["dataset-attachment", datasetId, id] as const;
export const libraryAttachmentDetailKey = (id: string) =>
  ["note-attachment-library", id] as const;

/** Client-side cap matching `backend/services/note_attachments_service.py::MAX_UPLOAD_BYTES`. */
export const MAX_ATTACHMENT_UPLOAD_BYTES = 25 * 1024 * 1024;

export const ACCEPTED_ATTACHMENT_EXTENSIONS = ".md,.markdown,.txt,.pdf,.yaml,.yml,.json,.csv,.toml";

export const PASTE_ATTACHMENT_FORMATS = ["md", "txt", "yaml", "json", "csv", "toml"] as const;
export type PasteAttachmentFormat = (typeof PASTE_ATTACHMENT_FORMATS)[number];
export type AttachmentScope = "dataset" | "library";

export const PASTE_FORMAT_LABELS: Record<PasteAttachmentFormat, string> = {
  md: "Markdown (.md)",
  txt: "Plain text (.txt)",
  yaml: "YAML (.yaml)",
  json: "JSON (.json)",
  csv: "CSV (.csv)",
  toml: "TOML (.toml)",
};

export interface NoteAttachment {
  id: string;
  dataset_id: string | null;
  scope: AttachmentScope;
  slug: string;
  effective_slug: string;
  title: string;
  filename: string | null;
  format: string;
  summary: string;
  char_count: number;
  linked_dataset_count: number;
  linked: boolean;
  created_at: string;
  updated_at: string;
}

export interface NoteAttachmentDetail extends NoteAttachment {
  content: string;
}

export interface NoteAttachmentList {
  items: NoteAttachment[];
}

export interface NoteAttachmentCreate {
  title: string;
  content: string;
  format?: PasteAttachmentFormat;
  summary?: string;
}

export interface NoteAttachmentUpdate {
  title?: string;
  summary?: string;
  content?: string;
}

function buildUploadForm(file: File, title?: string, summary?: string): FormData {
  const form = new FormData();
  form.append("file", file);
  const trimmedTitle = title?.trim();
  if (trimmedTitle) form.append("title", trimmedTitle);
  const trimmedSummary = summary?.trim();
  if (trimmedSummary) form.append("summary", trimmedSummary);
  return form;
}

const MULTIPART_CONFIG = { headers: { "Content-Type": "multipart/form-data" } };

export const noteAttachmentsApi = {
  // Dataset-scoped attachments (private + linked library)
  list: (datasetId: string) =>
    client.get<NoteAttachmentList>(`/datasets/${datasetId}/attachments`).then((r) => r.data),
  get: (datasetId: string, id: string) =>
    client.get<NoteAttachmentDetail>(`/datasets/${datasetId}/attachments/${id}`).then((r) => r.data),
  createPaste: (datasetId: string, body: NoteAttachmentCreate) =>
    client.post<NoteAttachmentDetail>(`/datasets/${datasetId}/attachments`, body).then((r) => r.data),
  upload: (datasetId: string, file: File, title?: string, summary?: string) =>
    client
      .post<NoteAttachmentDetail>(
        `/datasets/${datasetId}/attachments/upload`,
        buildUploadForm(file, title, summary),
        MULTIPART_CONFIG,
      )
      .then((r) => r.data),
  update: (datasetId: string, id: string, body: NoteAttachmentUpdate) =>
    client.patch<NoteAttachmentDetail>(`/datasets/${datasetId}/attachments/${id}`, body).then((r) => r.data),
  remove: (datasetId: string, id: string) =>
    client.delete(`/datasets/${datasetId}/attachments/${id}`).then(() => undefined),
  linkLibrary: (datasetId: string, id: string) =>
    client.post<NoteAttachment>(`/datasets/${datasetId}/attachments/library/${id}`).then((r) => r.data),
  unlinkLibrary: (datasetId: string, id: string) =>
    client.delete(`/datasets/${datasetId}/attachments/library/${id}`).then(() => undefined),

  // Shared library
  listLibrary: (datasetId?: string) =>
    client
      .get<NoteAttachmentList>("/note-attachments/library", {
        params: datasetId ? { dataset_id: datasetId } : undefined,
      })
      .then((r) => r.data),
  getLibrary: (id: string) =>
    client.get<NoteAttachmentDetail>(`/note-attachments/library/${id}`).then((r) => r.data),
  createLibraryPaste: (body: NoteAttachmentCreate) =>
    client.post<NoteAttachmentDetail>("/note-attachments/library", body).then((r) => r.data),
  uploadLibrary: (file: File, title?: string, summary?: string) =>
    client
      .post<NoteAttachmentDetail>(
        "/note-attachments/library/upload",
        buildUploadForm(file, title, summary),
        MULTIPART_CONFIG,
      )
      .then((r) => r.data),
  updateLibrary: (id: string, body: NoteAttachmentUpdate) =>
    client.patch<NoteAttachmentDetail>(`/note-attachments/library/${id}`, body).then((r) => r.data),
  removeLibrary: (id: string) =>
    client.delete(`/note-attachments/library/${id}`).then(() => undefined),
};
