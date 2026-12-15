import client from "./client";

/** Look-for runs (M12 batch G): a vision model asked "does this image show <phrase>?"
 *  about each image in a scope. Mirrors `backend/schemas/look_for.py`; the record is
 *  docs/dev/analyst/look-for.md. */

/** The trial's size the dialog offers (`TRIAL_SIZE`). */
export const LOOK_FOR_TRIAL = 25;
/** The phrase and "not this" cap (`PHRASE_MAX`): the chat's quoted argument holds 64. */
export const LOOK_FOR_PHRASE_MAX = 64;

export interface LookForScope {
  dataset_id: string;
  /** null: the whole dataset. An empty list is nothing, never the dataset. */
  image_ids?: string[] | null;
  /** The scope in words, kept on the run for the Recent runs list. */
  description?: string | null;
}

export interface LookForRequest extends LookForScope {
  phrase: string;
  exclude?: string | null;
  provider_id: string;
  model: string;
  /** 0 asks every image at once. */
  trial_size?: number;
}

export interface LookForPreview {
  images: number;
  /** Images with a stored CLIP vector; the rest are asked after them. */
  with_vector: number;
  clip_available: boolean;
}

export interface LookForRun {
  id: string;
  dataset_id: string;
  phrase: string;
  exclude: string | null;
  provider_id: string | null;
  model: string;
  config: string | null;
  scope_description: string | null;
  trial_size: number;
  ordered: boolean;
  created_at: string;
  total: number;
  yes: number;
  no: number;
  failed: number;
  /** Not asked yet, failures included: what Run the rest asks. */
  unasked: number;
  last_job_id: string | null;
  running: boolean;
  /** Up to 24 yes ids in the run's order. */
  sample_yes_ids: string[];
}

export interface LookForStart {
  run_id: string | null;
  job_id: string | null;
  total: number;
  message: string | null;
}

export interface LookForLabelResult {
  label_id: string;
  name: string;
  created: boolean;
  added: number;
  images: number;
}

export const lookForApi = {
  preview: (scope: LookForScope) =>
    client.post<LookForPreview>("/look-for/preview", scope).then((r) => r.data),
  start: (body: LookForRequest) =>
    client.post<LookForStart>("/look-for/runs", body).then((r) => r.data),
  list: (datasetId: string) =>
    client.get<LookForRun[]>("/look-for/runs", { params: { dataset_id: datasetId } }).then((r) => r.data),
  get: (runId: string) =>
    client.get<LookForRun>(`/look-for/runs/${runId}`).then((r) => r.data),
  rest: (runId: string) =>
    client.post<LookForStart>(`/look-for/runs/${runId}/rest`).then((r) => r.data),
  remove: (runId: string) => client.delete(`/look-for/runs/${runId}`),
  label: (runId: string, name: string) =>
    client.post<LookForLabelResult>(`/look-for/runs/${runId}/label`, { name }).then((r) => r.data),
};

/** The query keys: under `look-for`, not `images`, so an image job's end does not refetch
 *  them; a look-for job's end invalidates `["look-for", datasetId]` (TopBar). */
export const lookForKeys = {
  all: (datasetId: string) => ["look-for", datasetId] as const,
  runs: (datasetId: string) => ["look-for", datasetId, "runs"] as const,
  run: (datasetId: string, runId: string) => ["look-for", datasetId, "run", runId] as const,
  preview: (datasetId: string, scope: unknown) => ["look-for", datasetId, "preview", scope] as const,
};
