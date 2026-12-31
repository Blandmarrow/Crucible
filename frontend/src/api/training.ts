import client from "./client";
import type {
  MemorizationCheckRequest,
  MemorizationCheckStart,
  TrainingCheckpoint,
  TrainingCheckpointUpdate,
  TrainingImportPreview,
  TrainingImportPreviewRequest,
  TrainingImportRequest,
  TrainingRunDetail,
  TrainingRunSummary,
  TrainingRunUpdate,
  TrainingSyncRequest,
  TrainingSyncResponse,
} from "../types/training";

export const trainingRunsKey = (datasetId: string) =>
  ["training-runs", datasetId] as const;

export const trainingRunDetailKey = (runId: string, includeRawConfig = false) =>
  ["training-run", runId, includeRawConfig] as const;

/** Build the URL for serving one copied training sample image (`GET /training-runs/samples/{id}/file`). */
export function trainingSampleFileUrl(
  sampleId: string,
  cacheBust?: string | number | null,
): string {
  const base = `/api/v1/training-runs/samples/${encodeURIComponent(sampleId)}/file`;
  if (cacheBust != null && cacheBust !== "") {
    return `${base}?v=${encodeURIComponent(String(cacheBust))}`;
  }
  return base;
}

export const trainingApi = {
  previewImport: (datasetId: string, body: TrainingImportPreviewRequest) =>
    client
      .post<TrainingImportPreview>(`/datasets/${datasetId}/training-runs/preview`, body)
      .then((r) => r.data),

  createRun: (datasetId: string, body: TrainingImportRequest) =>
    client
      .post<TrainingRunDetail>(`/datasets/${datasetId}/training-runs`, body)
      .then((r) => r.data),

  listRuns: (datasetId: string) =>
    client
      .get<TrainingRunSummary[]>(`/datasets/${datasetId}/training-runs`)
      .then((r) => r.data),

  getRun: (runId: string, includeRawConfig = false) =>
    client
      .get<TrainingRunDetail>(`/training-runs/${runId}`, {
        params: includeRawConfig ? { include_raw_config: true } : undefined,
      })
      .then((r) => r.data),

  updateRun: (runId: string, body: TrainingRunUpdate) =>
    client
      .patch<TrainingRunDetail>(`/training-runs/${runId}`, body)
      .then((r) => r.data),

  updateCheckpoint: (
    runId: string,
    checkpointId: string,
    body: TrainingCheckpointUpdate,
  ) =>
    client
      .patch<TrainingCheckpoint>(
        `/training-runs/${runId}/checkpoints/${checkpointId}`,
        body,
      )
      .then((r) => r.data),

  syncRun: (runId: string, body?: TrainingSyncRequest) =>
    client
      .post<TrainingSyncResponse>(`/training-runs/${runId}/sync`, body ?? {})
      .then((r) => r.data),

  startMemorizationCheck: (runId: string, body?: MemorizationCheckRequest) =>
    client
      .post<MemorizationCheckStart>(
        `/training-runs/${runId}/memorization-check`,
        body ?? {},
      )
      .then((r) => r.data),

  deleteRun: (runId: string) =>
    client.delete<void>(`/training-runs/${runId}`).then(() => undefined),
};
