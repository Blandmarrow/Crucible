import { useEffect, useMemo, useRef } from "react";
import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { jobsApi } from "../api/jobs";
import { datasetExportsKey } from "../api/export";
import { trainingRunsKey } from "../api/training";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import { invalidateAttributeScope, invalidateDatasetContentScope } from "../constants/queryKeys";
import type { JobProgress } from "../types";
import { invalidateDetectionQueries } from "../utils/detectionQueries";
import { showImportSummaryToast } from "../utils/importToast";
import { formatReflagSuccessMessage } from "../utils/reflagToast";
import { createThrottledInvalidator } from "../utils/throttledInvalidate";
import {
  createComfyQueueJobRefs,
  handleComfyQueueJobEvent,
  type ComfyQueueJobRefs,
} from "./topBarComfyJobEvents";

// Jobs that import/produce images incrementally — refresh the gallery each time
// the done-count advances, not only on completion (#39, ComfyUI queue).
const LIVE_IMAGE_JOB_TYPES = new Set(["caption", "caption_pipeline", "comfy_generate", "video_extract", "video_reextract"]);
// `run_gate`: an automated run's gate flags images and moves them to `rejects/`.
const IMAGE_MODIFYING_JOB_TYPES = new Set(["batch_upscale", "batch_lut", "crop_upscale", "crop_to_detection", "batch_inpaint", "quality_score", "quality_reflag", "caption", "caption_pipeline", "comfy_generate", "video_extract", "video_reextract", "run_gate", "analyst_action"]);
const DATASET_MODIFYING_JOB_TYPES = new Set(["duplicate", "import"]);
// The eight jobs that re-cut an image thumbnail as a best-effort post-commit
// epilogue. Each reports a `thumbnails_stale` count; the branch below is the one
// place that turns it into something the user sees. It lives here rather than in
// the forms that start these jobs (LutForm, UpscaleForm, InpaintForm,
// BulkEditPage, SelectionToolbar, ImageDetailPage's three handlers,
// ReextractFramesForm, RestoreConfirmModal, BranchSelector) because TopBar is
// always mounted — and a 400-frame re-extraction is exactly the job you walk
// away from. Restore and checkout regenerate thumbnails in Pass 3b.
const THUMBNAIL_EPILOGUE_JOB_TYPES = new Set([
  "batch_lut", "batch_upscale", "crop_upscale", "crop_to_detection", "batch_inpaint",
  "video_reextract", "restore_snapshot", "checkout_branch",
]);

export function useTopBarJobEvents(jobs: Map<string, JobProgress>) {
  const qc = useQueryClient();

  // Page-level job watchers (e.g. in ImageDetailPage) stop when the component
  // unmounts, so jobs that finish after navigation never invalidate the gallery.
  // TopBar is always mounted, making it the right place for this side effect.
  const processedJobsRef = useRef<Set<string>>(new Set());
  const captionDoneRef = useRef<Map<string, number>>(new Map());
  const probeSeqRef = useRef<Map<string, number>>(new Map());
  const comfyRefs = useRef<ComfyQueueJobRefs>(createComfyQueueJobRefs());
  // The live branch's per-dataset refetches, at most one per 2 s (M9 stage 11).
  const liveRefetch = useMemo(() => createThrottledInvalidator(qc), [qc]);
  useEffect(() => () => liveRefetch.cancelAll(), [liveRefetch]);

  useEffect(() => {
    jobs.forEach((progress, jobId) => {
      handleComfyQueueJobEvent(jobId, progress, qc, comfyRefs.current);
      // Every terminal status, not just "completed": these jobs commit per item, so
      // a cancelled or failed run has still changed real images (a ComfyUI run
      // cancelled after 3 of 10 rows imported 3 images). Only invalidating on
      // success left those changes invisible until the next full-page load.
      // But never on the cancel buttons' own optimistic status write — a row can
      // still land between the click and the cooperative cancel, and reacting at
      // click time would consume this job's one invalidation before it does. The
      // backend always emits a terminal SSE event (even for pending jobs, reaped
      // at dequeue), and useSSE clears the flag, so the real event gets through;
      // one lost to an SSE gap is synthesized by `utils/jobReconcile.ts`.
      if (
        TERMINAL_JOB_STATUSES.has(progress.status) &&
        !progress.optimistic &&
        !processedJobsRef.current.has(jobId)
      ) {
        processedJobsRef.current.add(jobId);
        captionDoneRef.current.delete(jobId);
        probeSeqRef.current.delete(jobId);
        // A stale thumbnail is the one outcome of these four jobs that leaves no
        // trace in the UI: the image is correct and committed, but the gallery
        // keeps drawing the old tile. Read after the `processedJobsRef` add, so
        // crop_upscale's two terminal events (its own, then job_queue's) toast
        // once. Transport is a fetch, not the SSE payload: a terminal status can
        // also be synthesized by `utils/jobReconcile.ts` after an SSE gap, and a
        // count piggybacked on the live event would be missing from that one.
        //
        // `cancelled` is included — every one of these workers commits its
        // counts above `raise_if_cancelled`. `failed` is not: `job_queue` fails a
        // raising job from a *separate* session and never persists the worker's
        // dict, so there is nothing to read.
        if (
          THUMBNAIL_EPILOGUE_JOB_TYPES.has(progress.job_type) &&
          progress.status !== "failed"
        ) {
          jobsApi.get(jobId).then((job) => {
            const stale = Number(job.result_data?.thumbnails_stale ?? 0);
            if (stale <= 0) return;
            toast(
              `${stale} preview${stale !== 1 ? "s are" : " is"} out of date — the image${stale !== 1 ? "s were" : " was"} ` +
              "written correctly, but the thumbnail could not be rebuilt. " +
              "Bulk Edit → Thumbnails repairs them.",
              { icon: "⚠️", duration: 10000 },
            );
          }).catch(() => { /* the outcome of the job itself is reported elsewhere */ });
        }
        // Deliberately not in IMAGE_MODIFYING_JOB_TYPES: the repair rewrites
        // thumbnails and bumps `updated_at`, so the rows carrying the `?v=`
        // cache-buster must refetch — but no count, size or score changed, and
        // the four stats queries would all come back identical.
        if (progress.job_type === "regenerate_thumbnails") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          }
          qc.invalidateQueries({ queryKey: ["image"] });
        }
        // Not in IMAGE_MODIFYING_JOB_TYPES either: a caption check writes only the
        // verdict columns (and `updated_at`), so the gallery's rows and the health
        // report refetch, and no count, tag or score query changes.
        if (progress.job_type === "caption_check" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["image"] });
          qc.invalidateQueries({ queryKey: ["dataset-health", progress.dataset_id] });
        }
        // A look-for run writes only its own answers, no image column: the gallery
        // refetches in case it shows the run's filter, and so do the run's own views.
        if (progress.job_type === "look_for" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["look-for", progress.dataset_id] });
        }
        if (progress.job_type === "attribute_tag" && progress.dataset_id) {
          invalidateAttributeScope(qc, progress.dataset_id);
          qc.invalidateQueries({ queryKey: ["plan"] });
          qc.invalidateQueries({ queryKey: ["plans"] });
          qc.invalidateQueries({ queryKey: ["chat"] });
          qc.invalidateQueries({ queryKey: ["chat-preview"] });
        }
        if (progress.job_type === "visual_audit") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["visual-audit", progress.dataset_id] });
          }
          qc.invalidateQueries({ queryKey: ["plan"] });
          qc.invalidateQueries({ queryKey: ["plans"] });
          qc.invalidateQueries({ queryKey: ["chat"] });
          qc.invalidateQueries({ queryKey: ["chat-preview"] });
        }
        if (progress.job_type === "export" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: datasetExportsKey(progress.dataset_id) });
        }
        if (progress.job_type === "training_memorization") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: trainingRunsKey(progress.dataset_id) });
          }
          qc.invalidateQueries({ queryKey: ["training-run"] });
        }
        if (progress.job_type === "prune_versions") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["versions", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: trainingRunsKey(progress.dataset_id) });
            qc.invalidateQueries({ queryKey: datasetExportsKey(progress.dataset_id) });
          }
          qc.invalidateQueries({ queryKey: ["training-run"] });
          qc.invalidateQueries({ queryKey: ["chat-preview"] });
        }
        if (progress.dataset_id && IMAGE_MODIFYING_JOB_TYPES.has(progress.job_type)) {
          // A live job's throttled refetch may still be waiting. The two keys
          // below cover its `images` and `dataset`; anything else it held (a
          // run's new subfolder) goes out now rather than after the final refetch.
          for (const key of liveRefetch.takePending(progress.dataset_id)) {
            if (key[0] !== "images" && key[0] !== "dataset") qc.invalidateQueries({ queryKey: key });
          }
          qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          // Dataset summary counts (image_count / captioned_count) live on the
          // singular ["dataset", id] query; refresh it whenever images change so
          // the sidebar and gallery "All" counter stay live (e.g. comfy_generate
          // adds images, caption jobs change captioned_count).
          qc.invalidateQueries({ queryKey: ["dataset", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["dataset-stats", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["tag-stats", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["score-values", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["tag-cooccurrence", progress.dataset_id] });
          // The health report counts these rows. The card badge follows when the
          // report is next built (HealthPage refreshes the list itself then).
          qc.invalidateQueries({ queryKey: ["dataset-health", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["attributes", progress.dataset_id] });
          if (progress.job_type === "quality_score") {
            qc.invalidateQueries({ queryKey: ["duplicates", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["plan"] });
            qc.invalidateQueries({ queryKey: ["plans"] });
            qc.invalidateQueries({ queryKey: ["chat"] });
          }
        }
        // An analyst action's card reads its outcome from the chat's own row, and its
        // snapshot is new on the Versions page. Every chat, since the event does not say
        // which one: a chat's detail is one cheap query, and few are open. Branches too:
        // the snapshot moves the branch head, and a never-branched dataset's first
        // snapshot creates main, which the sidebar's cached list would otherwise hide.
        // A pending action card's preview lists what would refuse a confirm now ("busy")
        // and the checks a score runs, and any job ending can change either: a snapshot,
        // restore or prune releases `busy`, a score job adds the scores that pick the
        // checks. Only mounted pending cards hold one, so this costs a request per card.
        qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
        if (progress.job_type === "analyst_action") {
          qc.invalidateQueries({ queryKey: ["chat"] });
          qc.invalidateQueries({ queryKey: ["plan"] });
          qc.invalidateQueries({ queryKey: ["plans"] });
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["versions", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["branches", progress.dataset_id] });
            // The event does not say which action ran, so every one gets what the two
            // that change rows themselves need: `move_to_rejects` files images under a
            // `rejects/` folder that may be new, as the gate does (`run_gate` below),
            // and `delete_duplicate_copies` removes rows and regroups the rest, as the
            // Quality page's own resolve does. Actions are rare, so the extra keys cost
            // little for the five that only queue a job.
            invalidateDatasetContentScope(qc, progress.dataset_id);
            qc.invalidateQueries({ queryKey: ["duplicates", progress.dataset_id] });
          }
        }
        // Background re-flag (`quality_reflag`): ReflagModal closes after submit, so
        // TopBar is the one place that refreshes Versions/Branches and reports outcome.
        if (progress.job_type === "quality_reflag") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["versions", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["branches", progress.dataset_id] });
          }
          qc.invalidateQueries({ queryKey: ["export-preview"] });
          qc.invalidateQueries({ queryKey: ["image"] });
          const toastId = `reflag-${jobId}`;
          const status = progress.status;
          if (status === "completed") {
            jobsApi.get(jobId).then((job) => {
              const r = job.result_data ?? {};
              toast.success(
                formatReflagSuccessMessage(
                  Number(r.updated_images ?? 0),
                  Number(r.changed_images ?? 0),
                ),
                { id: toastId },
              );
            }).catch(() => {
              toast.success("Re-flag complete", { id: toastId });
            });
          } else if (status === "failed") {
            jobsApi.get(jobId).then((job) => {
              const msg = job.error_msg || progress.message;
              toast.error(msg ? `Re-flag failed: ${msg}` : "Re-flag failed — see Logs", {
                id: toastId,
                duration: 8000,
              });
            }).catch(() => {
              toast.error(
                progress.message ? `Re-flag failed: ${progress.message}` : "Re-flag failed — see Logs",
                { id: toastId, duration: 8000 },
              );
            });
          } else {
            toast("Re-flag cancelled — already-updated images were kept", { id: toastId });
          }
        }
        // Step-0 auto-probes on vision/logprobs jobs store fresh provider verdicts.
        if (
          progress.job_type === "caption_check" ||
          progress.job_type === "look_for" ||
          progress.job_type === "attribute_tag" ||
          progress.job_type === "visual_audit"
        ) {
          qc.invalidateQueries({ queryKey: ["providers"] });
          qc.invalidateQueries({ queryKey: ["caption-check-options"] });
          qc.invalidateQueries({ queryKey: ["attributes"] });
          qc.invalidateQueries({ queryKey: ["chat-preview"] });
        }
        if (DATASET_MODIFYING_JOB_TYPES.has(progress.job_type)) {
          qc.invalidateQueries({ queryKey: ["datasets"] });
        }
        // Folder import: the one place its outcome is handled, for all three entry
        // points (the gallery's and DatasetsPage's ImportFolderModal, File
        // Browser's ImportModal). All of them close on submit and adopt the job, so
        // no page-local watcher exists to double the toast — and the user who
        // walked away from the page that started it still hears how it ended
        // (GPT-030). Every terminal status, since an import commits as it goes.
        if (progress.job_type === "import") {
          if (progress.dataset_id) {
            // Rows were added: the shared content scope (counts, subfolders,
            // stats, style meter, the detail view's boundary prefetch), plus the
            // Video rows `include_videos` creates and the `other:` licenses a
            // scraper sidecar brings in, unpickable until this refetches.
            invalidateDatasetContentScope(qc, progress.dataset_id);
            qc.invalidateQueries({ queryKey: ["videos", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["licenses-in-use", progress.dataset_id] });
          }
          const toastId = `import-${jobId}`;
          if (progress.status === "completed") {
            showImportSummaryToast(jobId, { id: toastId });
          } else if (progress.status === "failed") {
            toast.error(
              progress.message ? `Import failed: ${progress.message}` : "Import failed — see Logs",
              { id: toastId, duration: 8000 },
            );
          } else {
            toast("Import cancelled — images already imported were kept", { id: toastId });
          }
        }
        // Detection jobs (run / manual box+SAM / mask refine) change per-image
        // detections and the dataset label/model/stats rollups, but not the
        // gallery — deliberately NOT in IMAGE_MODIFYING_JOB_TYPES. Detail pages go
        // stale otherwise (bulk detect run finishing after navigation).
        // crop_to_detection is included too: replace-mode crops now remap (and can
        // drop) detection geometry, so those rollups must refresh as well — and so
        // is batch_inpaint, which *deletes* the detections it painted over. So are
        // restore_snapshot and checkout_branch: a snapshot records each image's
        // detections and a restore writes them back (GPT-026), replacing the
        // per-image rows and every dataset rollup over them.
        if (
          progress.job_type === "detection" ||
          progress.job_type === "crop_to_detection" ||
          progress.job_type === "batch_inpaint" ||
          progress.job_type === "restore_snapshot" ||
          progress.job_type === "checkout_branch"
        ) {
          qc.invalidateQueries({ queryKey: ["image"] });
          invalidateDetectionQueries(qc, progress.dataset_id);
        }
        // The gate moves rejected images into `rejects/`, a subfolder that may be new.
        if (progress.job_type === "run_gate" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: ["subfolders", progress.dataset_id] });
        }
        // video_extract writes three things the generic image invalidations above
        // do not cover: a subfolder (all three modes can create one), the Video
        // row itself (the endpoint commits the confirmed crop/deinterlace/trims),
        // and this video's extraction history.
        if (progress.job_type === "video_extract") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["subfolders", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["videos", progress.dataset_id] });
          }
          // `video_id` arrives on the worker's own emits, and a reconciled row
          // carries it from `config`; an entry with neither (only the queue's
          // events seen) falls back to every video, rather than to none.
          if (progress.video_id) {
            qc.invalidateQueries({ queryKey: ["video", progress.video_id] });
            qc.invalidateQueries({ queryKey: ["video-frames", progress.video_id] });
          } else {
            qc.invalidateQueries({ queryKey: ["video"] });
            qc.invalidateQueries({ queryKey: ["video-frames"] });
          }
        }
        // Pass 2 rewrites frames in place, changing width/height/phash and the
        // file itself. The singular ["image"] key is otherwise only invalidated
        // for detection, so an open detail pane would keep showing the triage
        // dimensions and thumbnail. No subfolder/video invalidation: it creates
        // no subfolder and touches no Video row — but the frames that row *lists*
        // are exactly what changed, and the re-extract dialog can be closed
        // mid-run, so nothing else would refresh the extraction-history panel.
        if (progress.job_type === "video_reextract") {
          qc.invalidateQueries({ queryKey: ["image"] });
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["duplicates", progress.dataset_id] });
          }
          if (progress.video_id) {
            qc.invalidateQueries({ queryKey: ["video-frames", progress.video_id] });
          } else {
            qc.invalidateQueries({ queryKey: ["video-frames"] });
          }
        }
      }
      const probeSeq = progress.probe_seq ?? 0;
      if (progress.status === "running" && probeSeq > (probeSeqRef.current.get(jobId) ?? 0)) {
        probeSeqRef.current.set(jobId, probeSeq);
        qc.invalidateQueries({ queryKey: ["providers"] });
        qc.invalidateQueries({ queryKey: ["caption-check-options"] });
        qc.invalidateQueries({ queryKey: ["attributes"] });
        qc.invalidateQueries({ queryKey: ["chat-preview"] });
        qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      }
      // Live gallery updates while a captioning or ComfyUI-generate job runs — the
      // gallery would otherwise not refresh until the job completes (#39).
      if (
        progress.status === "running" &&
        LIVE_IMAGE_JOB_TYPES.has(progress.job_type) &&
        progress.dataset_id
      ) {
        const prevDone = captionDoneRef.current.get(jobId) ?? -1;
        const currentDone = progress.done ?? 0;
        if (currentDone > prevDone) {
          captionDoneRef.current.set(jobId, currentDone);
          // Throttled per dataset: one refetch now, then at most one per 2 s.
          // Every advance used to refetch the open page, so a caption job over N
          // images refetched it up to N times (M9 stage 11). The terminal branch
          // above takes whatever is still pending.
          const keys: QueryKey[] = [["images", progress.dataset_id]];
          // Frames land in a subfolder that may not exist yet, so the sidebar
          // needs it as the run fills. Deliberately NOT ["dataset", id]: that
          // live invalidation is scoped to workers refreshing Dataset.image_count
          // per row, and video_extract's refresh_stats is terminal-only — it
          // would be one refetch per shot returning an unchanged number.
          if (progress.job_type === "video_extract") {
            keys.push(["subfolders", progress.dataset_id]);
          }
          if (progress.job_type === "comfy_generate") {
            keys.push(["subfolders", progress.dataset_id]);
            // Sidebar/gallery image counters, so they climb with the run instead of
            // jumping at the end. Scoped to comfy_generate: its worker refreshes the
            // stored Dataset.image_count per row, so there is something new to read.
            // Caption jobs are in LIVE_IMAGE_JOB_TYPES too but refresh only at the
            // end, so this would be one refetch per image returning the same number.
            keys.push(["dataset", progress.dataset_id]);
          }
          liveRefetch.invalidate(progress.dataset_id, keys);
          // Not throttled: one image's caption, a cheap and specific key.
          if (progress.image_id) {
            qc.invalidateQueries({ queryKey: ["caption", progress.image_id] });
          }
        }
      }
    });
  }, [jobs, qc, liveRefetch]);
}
