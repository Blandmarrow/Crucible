import { useCallback, useEffect, useRef, useState, type DragEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../api/datasets";
import { imagesApi, type UploadResult } from "../api/images";
import { jobsApi } from "../api/jobs";
import { settingsApi } from "../api/settings";
import { useJobStore } from "../store/jobStore";
import { useUploadStore } from "../store/uploadStore";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import { isMediaDragItem, isMediaFile } from "../constants/mediaTypes";
import { invalidateDatasetContentScope } from "../constants/queryKeys";
import { adoptJob } from "../utils/jobReconcile";
import { apiErrorDetail } from "../utils/apiError";
import { showUploadSummaryToast, tallyUpload } from "../utils/uploadToast";

export interface UseGalleryIngestParams {
  datasetId: string | undefined;
  activeSubfolder: string | undefined;
  refetchImages: () => Promise<unknown>;
}

export function useGalleryIngest({ datasetId, activeSubfolder, refetchImages }: UseGalleryIngestParams) {
  const qc = useQueryClient();

  const { progress: globalUploadProgress, setProgress: setUploadProgress } = useUploadStore();
  // Only treat as "uploading" when the active upload is for this dataset
  const uploadProgress = globalUploadProgress?.datasetId === datasetId ? globalUploadProgress : null;
  const uploading = uploadProgress !== null;
  // The toolbar's file input, which "Add images → Upload files…" clicks.
  const uploadInputRef = useRef<HTMLInputElement>(null);
  const [uploadSubfolder, setUploadSubfolder] = useState("");
  const [isDragOver, setIsDragOver] = useState(false);
  const dragDepth = useRef(0);

  useEffect(() => {
    setUploadSubfolder(activeSubfolder ?? "");
  }, [activeSubfolder]);

  // ── Rescan from disk (manual button + auto-on-open gated by Settings) ──────
  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
  });
  // The dataset is captured with the job, not read from the render: the pane can
  // move to another dataset while the rescan runs, and the refresh belongs to the
  // one that was rescanned. `manual` = the user clicked, so the outcome toasts.
  const [rescan, setRescan] = useState<{ jobId: string; datasetId: string; manual: boolean } | null>(null);
  const rescanProgress = useJobStore((s) => s.activeJobs.get(rescan?.jobId ?? ""));
  const autoRescannedRef = useRef<Set<string>>(new Set());
  // True while a manual rescan's loading toast is up, so unmounting mid-run can
  // take it down rather than leave a spinner nothing will ever resolve.
  const rescanToastUpRef = useRef(false);

  const runRescan = useCallback((manual: boolean) => {
    if (!datasetId || rescan) return;
    const dsId = datasetId;
    if (manual) {
      rescanToastUpRef.current = true;
      toast.loading("Rescanning folder…", { id: "gallery-rescan" });
    }
    datasetsApi.rescan(dsId, true)
      .then((data) => {
        setRescan({ jobId: data.job_id, datasetId: dsId, manual });
        // Watched whatever the SSE stream sees — a fast failure in a stream gap
        // would otherwise leave the button disabled for good.
        void adoptJob(data.job_id);
      })
      .catch((err) => {
        if (!manual) return;
        rescanToastUpRef.current = false;
        toast.error(`Rescan failed: ${apiErrorDetail(err, "could not start the rescan")}`, { id: "gallery-rescan" });
      });
  }, [datasetId, rescan]);

  useEffect(() => () => {
    if (rescanToastUpRef.current) toast.dismiss("gallery-rescan");
  }, []);

  useEffect(() => {
    if (!datasetId || !thresholds?.auto_rescan_on_open) return;
    if (autoRescannedRef.current.has(datasetId)) return;
    autoRescannedRef.current.add(datasetId);
    runRescan(false);
  }, [datasetId, thresholds?.auto_rescan_on_open, runRescan]);

  // Any terminal status the server reported (never a cancel button's optimistic
  // write): a failed or cancelled rescan used to leave the button disabled until
  // a reload, since only `completed` cleared the state. A cancelled rescan still
  // commits what it registered, so every outcome refreshes the rescanned dataset.
  useEffect(() => {
    if (!rescan || !rescanProgress) return;
    if (!TERMINAL_JOB_STATUSES.has(rescanProgress.status) || rescanProgress.optimistic) return;
    invalidateDatasetContentScope(qc, rescan.datasetId);
    qc.invalidateQueries({ queryKey: ["videos", rescan.datasetId] });
    rescanToastUpRef.current = false;
    if (rescan.manual && rescanProgress.status === "failed") {
      toast.error(
        rescanProgress.message ? `Rescan failed: ${rescanProgress.message}` : "Rescan failed — see Logs",
        { id: "gallery-rescan" },
      );
    } else if (rescan.manual && rescanProgress.status === "cancelled") {
      toast("Rescan cancelled", { id: "gallery-rescan" });
    } else if (rescan.manual) {
      const jid = rescan.jobId;
      jobsApi.get(jid).then((job) => {
        const r = job.result_data as {
          added?: number; renamed?: number; captions_updated?: number; missing?: unknown[];
          videos_added?: number; videos_missing?: unknown[];
        };
        const missing = (r.missing ?? []).length + (r.videos_missing ?? []).length;
        toast.success(
          `Rescan complete — ${r.added ?? 0} added, ${r.captions_updated ?? 0} caption(s) updated` +
          (r.videos_added ? `, ${r.videos_added} video(s) added` : "") +
          (r.renamed ? `, ${r.renamed} renamed to avoid a name clash` : "") +
          (missing ? `, ${missing} missing on disk` : ""),
          { id: "gallery-rescan" },
        );
      }).catch(() => toast.success("Rescan complete", { id: "gallery-rescan" }));
    }
    setRescan(null);
  }, [rescanProgress, rescan, qc]);

  const handleUpload = useCallback(async (files: FileList | File[], sf?: string) => {
    if (!datasetId) return;
    const fileArray = Array.from(files);
    const subfolder = sf ?? uploadSubfolder;
    setUploadProgress({ datasetId, done: 0, total: fileArray.length, errors: 0, skipped: 0 });
    let errors = 0;
    const results: UploadResult[] = [];
    let skippedSoFar = 0;
    for (let i = 0; i < fileArray.length; i++) {
      try {
        const res = await imagesApi.uploadSingle(datasetId, fileArray[i], subfolder);
        results.push(res);
        skippedSoFar += res.skipped.length;
        // Invalidate after each success so images appear in the gallery live.
        qc.invalidateQueries({ queryKey: ["images", datasetId] }, { cancelRefetch: false });
      } catch {
        errors++;
      }
      setUploadProgress({ datasetId, done: i + 1, total: fileArray.length, errors, skipped: skippedSoFar });
    }
    await refetchImages();
    qc.invalidateQueries({ queryKey: ["datasets"] });
    qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
    qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
    qc.invalidateQueries({ queryKey: ["videos", datasetId] });
    showUploadSummaryToast(tallyUpload(results, errors));
    setUploadProgress(null);
  }, [datasetId, refetchImages, qc, uploadSubfolder]); // setUploadProgress omitted — Zustand setters are stable references

  // Only the upload overlay cares about *media* drags. A .txt caption drag is
  // consumed per-card (which stopPropagations, so the grid's drop never fires).
  const dragHasMedia = (dt: DataTransfer | null) =>
    !!dt && Array.from(dt.items || []).some(isMediaDragItem);

  const handleDragEnter = (e: DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    dragDepth.current += 1;
    if (dragHasMedia(e.dataTransfer)) {
      e.preventDefault();
      setIsDragOver(true);
    }
  };

  const handleDragLeave = (e: DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    dragDepth.current = Math.max(0, dragDepth.current - 1);
    if (dragDepth.current === 0) setIsDragOver(false);
  };

  const handleDrop = (e: DragEvent) => {
    e.preventDefault(); // always, so the browser never opens/navigates to a dropped file
    dragDepth.current = 0;
    setIsDragOver(false);
    const mediaFiles = Array.from(e.dataTransfer.files).filter(isMediaFile);
    if (!uploading && mediaFiles.length) handleUpload(mediaFiles);
  };

  // Safety net: capture-phase listener so a per-card caption drop calling
  // stopPropagation() never leaves dragDepth stuck non-zero.
  useEffect(() => {
    const reset = () => { dragDepth.current = 0; setIsDragOver(false); };
    window.addEventListener("drop", reset, true);
    window.addEventListener("dragend", reset, true);
    return () => {
      window.removeEventListener("drop", reset, true);
      window.removeEventListener("dragend", reset, true);
    };
  }, []);

  return {
    rescan,
    runRescan,
    uploadSubfolder,
    setUploadSubfolder,
    uploadProgress,
    uploading,
    uploadInputRef,
    handleUpload,
    isDragOver,
    handleDragEnter,
    handleDragLeave,
    handleDrop,
  };
}
