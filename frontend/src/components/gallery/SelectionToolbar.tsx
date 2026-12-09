import { useState, useEffect, useMemo, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2, X, Sparkles, Star, FolderInput, ArrowRightFromLine, ScanSearch, Pencil, Maximize2, Palette, Copy, Combine, Crop, ScrollText, Scissors, RefreshCw, Tags, Eraser, SquareSplitHorizontal, ScanEye } from "lucide-react";
import { useOpenBeside } from "../../hooks/useOpenBeside";
import { COMPARE_MAX, compareUrl, compareView } from "../../utils/compare";
import toast from "react-hot-toast";
import BulkEditForm from "../caption/BulkEditForm";
import UpscaleForm from "../upscale/UpscaleForm";
import LutForm from "../lut/LutForm";
import CropToDetectionForm from "../crop/CropToDetectionForm";
import InpaintForm from "../inpaint/InpaintForm";
import RegenerateThumbnailsForm from "../image/RegenerateThumbnailsForm";
import ReextractFramesModal from "../video/ReextractFramesModal";
import { useSelectionStore } from "../../store/selectionStore";
import { useJobStore } from "../../store/jobStore";
import { apiErrorDetail } from "../../utils/apiError";
import { imagesApi, keptImagesMessage, type ProvenanceEdit } from "../../api/images";
import { labelsApi } from "../../api/labels";
import { datasetsApi } from "../../api/datasets";
import { captioningApi, type DelimiterMode } from "../../api/captioning";
import { tagConsolidationApi } from "../../api/tagConsolidation";
import DelimiterControls from "../caption/DelimiterControls";
import { qualityApi } from "../../api/quality";
import { detectionApi } from "../../api/detection";
import CheckCaptionsDialog from "../captioning/CheckCaptionsDialog";
import ConfirmDialog from "../common/ConfirmDialog";
import ModalShell from "../common/ModalShell";
import MoveToDatasetModal from "../common/MoveToDatasetModal";
import LabelsBulkModal from "./LabelsBulkModal";
import SetProvenanceModal from "./SetProvenanceModal";
import { invalidateLabelScope, invalidateProvenanceScope } from "../../constants/queryKeys";
import { useCustomLicenses } from "../../hooks/useCustomLicenses";
import { useLabels } from "../../hooks/useLabels";
import PromptPresetManager from "../caption/PromptPresetManager";
import ResolutionPicker from "../caption/ResolutionPicker";
import type { SubfolderInfo } from "../../types";
import ModelPicker from "../providers/ModelPicker";
import { STYLE_LABELS, modelType } from "../../constants/captionStyles";
import { captionBackend, captionModelIds } from "../../constants/captionModels";
import { SUBFOLDER_RENAME_KEY } from "../../constants/storage";
import { DETECTION_MODELS, detectionModelFamily } from "../../constants/detectionModels";
import StyleReferencePicker from "../quality/StyleReferencePicker";
import { DINO_LAYER_LABELS } from "../../constants/dinoLabels";
import {
  STYLE_MODES, STYLE_MODE_NOTE, DINO_LAYER_NOTE, DEFAULT_DINO_LAYER, styleRunMessage,
  type StyleMode, type DinoLayerChoice,
} from "../../constants/styleModes";
import { invalidateDatasetContentScope } from "../../constants/queryKeys";


// The overlay every inline toolbar dialog shares. `z-50` is the tier
// `ConfirmDialog` uses too; the Delete-key guard below keeps the two from stacking.
const TOOLBAR_OVERLAY = "fixed inset-0 z-50 flex items-center justify-center bg-black/60";

function resolveModelId(base: string, providerModel: string): string {
  if (base.startsWith("openai_compat:") && providerModel) return `${base}:${providerModel}`;
  return base;
}

interface Props {
  datasetId: string;
  subfolders?: SubfolderInfo[];
}

export default function SelectionToolbar({ datasetId, subfolders = [] }: Props) {
  const { selectedIds, clear, count } = useSelectionStore();
  const datasetByImageId = useSelectionStore((s) => s.datasetByImageId);
  const qc = useQueryClient();
  const openBeside = useOpenBeside();
  // Offered by the Set source/license modal so an in-use free-text license is a
  // pick rather than a retype.
  const customLicenses = useCustomLicenses(datasetId);
  const { labels } = useLabels();
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [showCaption, setShowCaption] = useState(false);
  const [showScore, setShowScore] = useState(false);
  const [showCheck, setShowCheck] = useState(false);
  const [captionModel, setCaptionModel] = useState("");
  const [captionStyle, setCaptionStyle] = useState("detailed");
  const [captionDelimiterMode, setCaptionDelimiterMode] = useState<DelimiterMode>("overwrite");
  const [captionDelimiterParts, setCaptionDelimiterParts] = useState<string[]>([",", " "]);
  const [captionCustomPrompt, setCaptionCustomPrompt] = useState("");
  const [captionProviderModel, setCaptionProviderModel] = useState("");
  const [captionWd14Threshold, setCaptionWd14Threshold] = useState(0.35);
  const [captionTargetWidth, setCaptionTargetWidth] = useState<number | null>(null);
  const [captionTargetHeight, setCaptionTargetHeight] = useState<number | null>(null);
  const [runAesthetic, setRunAesthetic] = useState(true);
  const [runTechnical, setRunTechnical] = useState(true);
  const [runWatermark, setRunWatermark] = useState(false);
  const [runEmbeddings, setRunEmbeddings] = useState(false);
  const [runDino, setRunDino] = useState(false);
  const [runDinoLayers, setRunDinoLayers] = useState(false);
  const [showStyleSection, setShowStyleSection] = useState(false);
  const [selectedRefIds, setSelectedRefIds] = useState<Set<string>>(new Set());
  const [externalRefFiles, setExternalRefFiles] = useState<File[]>([]);
  const [embeddingType, setEmbeddingType] = useState<StyleMode>("clip");
  // No persistence here (unlike QualityPage), so this takes the measured default
  // immediately rather than inheriting a stored one.
  const [dinoLayer, setDinoLayer] = useState<DinoLayerChoice>(DEFAULT_DINO_LAYER);
  const [scoreJobLabel, setScoreJobLabel] = useState("");
  const [scoreJobId, setScoreJobId] = useState<string | null>(null);
  const [captionJobId, setCaptionJobId] = useState<string | null>(null);
  const [showMoveSubfolder, setShowMoveSubfolder] = useState(false);
  const [moveSubfolderTarget, setMoveSubfolderTarget] = useState("");
  const [showMoveDataset, setShowMoveDataset] = useState(false);
  const [showProvenance, setShowProvenance] = useState(false);
  const [showLabels, setShowLabels] = useState(false);
  const [showCopyDataset, setShowCopyDataset] = useState(false);
  const [showDetect, setShowDetect] = useState(false);
  const [detectModel, setDetectModel] = useState("florence2_large");
  const [detectTask, setDetectTask] = useState("<OD>");
  const [detectPrompt, setDetectPrompt] = useState("");
  const [detectUseCaptions, setDetectUseCaptions] = useState(false);
  const [detectOverwrite, setDetectOverwrite] = useState(true);
  const [detectMinProb, setDetectMinProb] = useState(0.5);
  const [detectSyncWatermark, setDetectSyncWatermark] = useState(false);
  const [detectJobLabel, setDetectJobLabel] = useState("");
  const [detectJobIds, setDetectJobIds] = useState<string[]>([]);
  const [showBulkEdit, setShowBulkEdit] = useState(false);
  const [showUpscale, setShowUpscale] = useState(false);
  const [showLut, setShowLut] = useState(false);
  const [showCropDetect, setShowCropDetect] = useState(false);
  const [showInpaint, setShowInpaint] = useState(false);
  const [showReextract, setShowReextract] = useState(false);
  const [showThumbnails, setShowThumbnails] = useState(false);
  // Set by whichever job form (upscale, LUT, crop, remove-WM, thumbnails) is
  // watching a running job. Those forms disable Cancel while one runs, because
  // closing them unmounts the watcher and loses its result toast and refresh;
  // Escape has to honour the same rule.
  const [jobFormRunning, setJobFormRunning] = useState(false);

  const scoreJobProgress = useJobStore((s) => s.activeJobs.get(scoreJobId ?? ""));
  const captionJobProgress = useJobStore((s) => s.activeJobs.get(captionJobId ?? ""));
  const activeJobs = useJobStore((s) => s.activeJobs);

  useEffect(() => {
    if (!scoreJobId || !scoreJobProgress) return;
    if (scoreJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      setScoreJobId(null);
    } else if (scoreJobProgress.status === "failed") {
      setScoreJobId(null);
      toast.error("Scoring failed");
    }
  }, [scoreJobProgress?.status, scoreJobId, datasetId, qc]);

  useEffect(() => {
    if (!captionJobId || !captionJobProgress) return;
    if (captionJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      setCaptionJobId(null);
    } else if (captionJobProgress.status === "failed") {
      setCaptionJobId(null);
      toast.error("Captioning failed");
    }
  }, [captionJobProgress?.status, captionJobId, datasetId, qc]);

  // Track a list of detection jobs so multiple runs can be queued. Iterate the
  // tracked ids each time activeJobs changes; drop any that reached a terminal
  // status (toasting completed/failed, silent on cancelled).
  useEffect(() => {
    if (detectJobIds.length === 0) return;
    const done: string[] = [];
    for (const jobId of detectJobIds) {
      const progress = activeJobs.get(jobId);
      if (!progress) continue;
      if (progress.status === "completed") {
        qc.invalidateQueries({ queryKey: ["images", datasetId] });
        toast.success("Detection complete");
        done.push(jobId);
      } else if (progress.status === "failed") {
        toast.error(progress.message || "Detection failed");
        done.push(jobId);
      } else if (progress.status === "cancelled") {
        done.push(jobId);
      }
    }
    if (done.length > 0) {
      setDetectJobIds((prev) => prev.filter((id) => !done.includes(id)));
    }
  }, [activeJobs, detectJobIds, datasetId, qc]);

  const embeddingTypeInitialized = useRef(false);
  useEffect(() => {
    if (!embeddingTypeInitialized.current) { embeddingTypeInitialized.current = true; return; }
    // As on QualityPage: CLIP hides the layer picker, so switching back to a
    // DINOv2 mode should show the measured default, not "all".
    if (embeddingType === "clip") setDinoLayer(DEFAULT_DINO_LAYER);
  }, [embeddingType]);

  useEffect(() => {
    if (!showScore) {
      setShowStyleSection(false);
      setSelectedRefIds(new Set());
      setExternalRefFiles([]);
    }
  }, [showScore]);

  const toggleRef = (id: string) => {
    setSelectedRefIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  const ids = [...selectedIds];
  const imagesNoun = `${count} Image${count !== 1 ? "s" : ""}`;

  const { data: modelsData } = useQuery({
    queryKey: ["captioning-models"],
    queryFn: captioningApi.models,
    enabled: showCaption,
  });

  const { data: allDatasets } = useQuery({
    queryKey: ["datasets"],
    queryFn: datasetsApi.list,
    staleTime: 30_000,
  });

  const datasetGroups = useMemo(() => {
    const counts = new Map<string, number>();
    for (const id of selectedIds) {
      const dsId = datasetByImageId.get(id);
      if (dsId) counts.set(dsId, (counts.get(dsId) ?? 0) + 1);
    }
    return Array.from(counts.entries()).map(([id, cnt]) => ({
      id,
      name: allDatasets?.find((d) => d.id === id)?.name ?? id,
      count: cnt,
      isCurrent: id === datasetId,
    }));
  }, [selectedIds, datasetByImageId, allDatasets, datasetId]);

  // Every dataset the selection touches, plus this pane's own. A selection spans
  // split-view panes, and the backends of delete, move-to-dataset and the four
  // image-rewriting jobs act on any dataset's ids — so invalidating only
  // `datasetId` left the other pane showing rows that were gone (GPT-028).
  // Callers pass this as mutation *variables*, which fixes it at submit time:
  // `clear()` empties `datasetByImageId`, and a recomputed list read after it
  // would hold this pane alone.
  const selectionDatasetIds = useMemo(() => {
    const out = new Set<string>([datasetId]);
    for (const id of selectedIds) {
      const dsId = datasetByImageId.get(id);
      if (dsId) out.add(dsId);
    }
    return [...out];
  }, [selectedIds, datasetByImageId, datasetId]);

  // The selection split by dataset, for the one endpoint that takes a single
  // dataset's ids per request (move to subfolder). An id with no recorded dataset
  // is attributed to this pane, the same fallback `selectionDatasetIds` uses.
  const idsByDataset = useMemo(() => {
    const groups = new Map<string, string[]>();
    for (const id of selectedIds) {
      const dsId = datasetByImageId.get(id) ?? datasetId;
      const group = groups.get(dsId);
      if (group) group.push(id); else groups.set(dsId, [id]);
    }
    return [...groups.entries()];
  }, [selectedIds, datasetByImageId, datasetId]);

  const datasetBreakdown = datasetGroups.length > 0 ? (
    <div className="flex flex-wrap gap-1 mt-1.5">
      {datasetGroups.map(({ id, name, count: cnt, isCurrent }) => (
        <span key={id} className={`badge ${isCurrent ? "badge-solid" : "badge-warn"}`}>
          {name} ×{cnt}
        </span>
      ))}
    </div>
  ) : null;

  const localModels = modelsData?.local_models ?? [];
  const ollamaModels = modelsData?.ollama_models ?? [];
  const wd14Models = modelsData?.wd14_models ?? [];
  const providers = modelsData?.openai_compat_models ?? [];
  const type = modelType(captionModel);
  const availableStyles = type ? (STYLE_LABELS[type] ?? []) : [];

  // The preset loader below sets the model, so a preset saved against a model the
  // backend no longer accepts puts a 422 id into this modal. `captionBackend` — not
  // `type`, which is null for the runnable `wd14:`/`openai_compat:` — is the predicate
  // for that; membership in `offeredIds` is informational only, since an absent model
  // may just mean Ollama is down. See `constants/captionModels.ts`.
  const captionBlocked = !!captionModel && captionBackend(captionModel) === null;
  const captionOfferedIds = captionModelIds(modelsData, providers);
  const captionUnlisted = !!modelsData && !!captionModel && !captionBlocked
    && !captionOfferedIds.includes(captionModel);

  const mergeTagsMutation = useMutation({
    mutationFn: () => tagConsolidationApi.subsume(datasetId, { image_ids: ids, dry_run: false }),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset-stats", datasetId] });
      qc.invalidateQueries({ queryKey: ["tag-stats", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
      qc.invalidateQueries({ queryKey: ["tag-cooccurrence", datasetId] });
      qc.invalidateQueries({ queryKey: ["caption"] });
      qc.invalidateQueries({ queryKey: ["image"] });
      clear();
      if (data.affected === 0) toast("No redundant tags found");
      else toast.success(`Merged tags in ${data.affected} image${data.affected !== 1 ? "s" : ""}`);
    },
    onError: () => toast.error("Merge tags failed"),
  });

  const deleteMutation = useMutation({
    mutationFn: (vars: { ids: string[]; datasetIds: string[] }) => imagesApi.batchDelete(vars.ids),
    onSuccess: (data, vars) => {
      for (const dsId of vars.datasetIds) invalidateDatasetContentScope(qc, dsId);
      clear();
      setShowDeleteConfirm(false);
      if (data.deleted > 0) toast.success(`Deleted ${data.deleted} image${data.deleted !== 1 ? "s" : ""}`);
      const kept = keptImagesMessage(data);
      if (kept) toast.error(kept);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Delete failed")),
  });

  // One request per dataset: the endpoint refuses a selection spanning several,
  // because a subfolder is a per-dataset label and it used to rename every file
  // into the first row's dataset folder. Sequential, so a failure stops before
  // the next dataset rather than racing it; each dataset is refreshed either way.
  const moveSubfolderMutation = useMutation({
    mutationFn: async (vars: { byDataset: [string, string[]][]; target: string }) => {
      const rename = localStorage.getItem(SUBFOLDER_RENAME_KEY) !== "off";
      const total = { moved: 0, failed: 0, subfolder: vars.target };
      for (const [, groupIds] of vars.byDataset) {
        const r = await imagesApi.batchMoveSubfolder(groupIds, vars.target, rename);
        total.moved += r.moved;
        total.failed += r.failed;
        total.subfolder = r.subfolder;
      }
      return total;
    },
    onSuccess: (data, vars) => {
      for (const [dsId] of vars.byDataset) {
        qc.invalidateQueries({ queryKey: ["images", dsId] });
        qc.invalidateQueries({ queryKey: ["subfolders", dsId] });
      }
      setShowMoveSubfolder(false);
      clear();
      if (data.moved > 0) {
        toast.success(`Moved ${data.moved} image${data.moved !== 1 ? "s" : ""} to "${data.subfolder || "(root)"}"`);
      }
      if (data.failed > 0) {
        toast.error(`${data.failed} image${data.failed !== 1 ? "s" : ""} could not be renamed and stayed where they were`);
      }
    },
    // The server commits per image, so a request that failed partway (a DB error
    // mid-loop) still moved the images before it — and an earlier dataset's
    // request may have completed: refresh on error too.
    onError: (err, vars) => {
      for (const [dsId] of vars.byDataset) {
        qc.invalidateQueries({ queryKey: ["images", dsId] });
        qc.invalidateQueries({ queryKey: ["subfolders", dsId] });
      }
      toast.error(apiErrorDetail(err, "Move failed"));
    },
  });

  const provenanceMutation = useMutation({
    mutationFn: (edit: ProvenanceEdit) =>
      imagesApi.bulkProvenance(datasetId, { imageIds: ids, ...edit }),
    onSuccess: (data) => {
      // The whole provenance scope, not just this dataset: the selection can span
      // datasets, and an open Export page previews license counts of its own.
      invalidateProvenanceScope(qc);
      setShowProvenance(false);
      clear();
      toast.success(`Updated ${data.updated} image${data.updated !== 1 ? "s" : ""}`);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Setting source/license failed")),
  });

  const labelsMutation = useMutation({
    mutationFn: (edit: { add: string[]; remove: string[] }) =>
      labelsApi.assign({ image_ids: ids, add: edit.add, remove: edit.remove }),
    onSuccess: (data) => {
      // The whole label scope: `usage_count` on every vocabulary row moved, and
      // the selection can span datasets.
      invalidateLabelScope(qc);
      setShowLabels(false);
      clear();
      toast.success(
        `Labels updated on ${data.images} image${data.images !== 1 ? "s" : ""}` +
        ` (+${data.added} / −${data.removed})`,
      );
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Updating labels failed")),
  });

  const moveDatasetMutation = useMutation({
    mutationFn: (params: { targetId: string; subfolder: string; sourceDatasetIds: string[] }) =>
      imagesApi.batchMoveDataset({ image_ids: ids }, params.targetId, params.subfolder),
    onSuccess: (data, params) => {
      // Rows left every source dataset (the selection can span several) and
      // arrived in the target: both ends of the move change counts and listings.
      for (const dsId of new Set([...params.sourceDatasetIds, data.target_dataset_id])) {
        invalidateDatasetContentScope(qc, dsId);
      }
      setShowMoveDataset(false);
      clear();
      toast.success(`Moved ${data.moved} image${data.moved !== 1 ? "s" : ""} to dataset`);
    },
    onError: () => toast.error("Move to dataset failed"),
  });

  const copyDatasetMutation = useMutation({
    mutationFn: (params: { targetId: string; subfolder: string }) =>
      imagesApi.batchCopyDataset({ image_ids: ids }, params.targetId, params.subfolder),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["images", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["subfolders", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["datasets"] });
      qc.invalidateQueries({ queryKey: ["dataset", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["dataset-stats", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["tag-stats", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["dataset-health", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["score-values", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["tag-cooccurrence", data.target_dataset_id] });
      setShowCopyDataset(false);
      toast.success(`Copied ${data.copied} image${data.copied !== 1 ? "s" : ""} to dataset`);
    },
    onError: () => toast.error("Copy to dataset failed"),
  });

  const captionMutation = useMutation({
    mutationFn: () =>
      captioningApi.run({
        dataset_id: datasetId,
        image_ids: ids,
        model: resolveModelId(captionModel, captionProviderModel),
        style: captionStyle,
        overwrite: true,
        custom_prompt: captionCustomPrompt,
        ...(captionTargetWidth && captionTargetHeight ? { target_width: captionTargetWidth, target_height: captionTargetHeight } : {}),
        ...(captionModel.startsWith("wd14:") ? { wd14_threshold: captionWd14Threshold } : {}),
        delimiter_mode: captionDelimiterMode,
        delimiter: captionDelimiterParts.join(""),
      }),
    onSuccess: (data) => {
      setShowCaption(false);
      if (data.total > 0) {
        if (data.job_id) setCaptionJobId(data.job_id);
        toast.success(`Captioning ${data.total} image${data.total !== 1 ? "s" : ""}…`);
      } else {
        toast("All images already captioned — enable overwrite to re-caption");
      }
    },
    onError: () => toast.error("Failed to start captioning"),
  });

  const scoreMutation = useMutation({
    mutationFn: () =>
      qualityApi.score({
        dataset_id: datasetId,
        image_ids: ids,
        run_aesthetic: runAesthetic,
        run_technical: runTechnical,
        run_watermark: runWatermark,
        run_embeddings: runEmbeddings,
        run_dino: runDino,
        run_dino_layers: runDino && runDinoLayers,
        label: scoreJobLabel.trim() || undefined,
      }),
    onSuccess: (data) => {
      setShowScore(false);
      if (data.job_id) setScoreJobId(data.job_id);
      toast.success(`Scoring ${count} image${count !== 1 ? "s" : ""}…`);
    },
    onError: () => toast.error("Failed to start scoring"),
  });

  const similarityMutation = useMutation({
    mutationFn: async () => {
      let reference_embeddings: string[] = [];
      if (externalRefFiles.length > 0) {
        const result = await qualityApi.embedReferences(externalRefFiles);
        reference_embeddings = result.embeddings;
      }
      const effectiveType = externalRefFiles.length > 0 ? "clip" : embeddingType;
      let apiType: "clip" | "dino" | "combined" | "dino_all_layers" | "combined_all_layers" = effectiveType as typeof apiType;
      if (effectiveType === "dino" && dinoLayer === "all") apiType = "dino_all_layers";
      else if (effectiveType === "combined" && dinoLayer === "all") apiType = "combined_all_layers";
      const effectiveDinoLayer = (["dino", "combined"].includes(effectiveType) && typeof dinoLayer === "number") ? dinoLayer : undefined;
      return qualityApi.styleSimilarity({
        dataset_id: datasetId,
        image_ids: ids,
        reference_image_ids: Array.from(selectedRefIds),
        reference_embeddings,
        embedding_type: apiType,
        dino_layer: effectiveDinoLayer,
      });
    },
    onSuccess: (data) => {
      toast.success(styleRunMessage(data));
      // Same widening as QualityPage's copy: `["score-values"]` (the Stats style
      // histogram) was never invalidated by a style run, and the distribution the
      // card meter reads rides the shared scope. See the note there.
      invalidateDatasetContentScope(qc, datasetId);
      qc.invalidateQueries({ queryKey: ["image"] });
    },
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, err instanceof Error ? err.message : "Style similarity scoring failed"));
    },
  });

  // Watermark-flag sync is only meaningful for text-prompt grounding tasks.
  const detectSyncEligible =
    detectModel === "sam2" || detectModel === "sam3" || detectTask === "<CAPTION_TO_PHRASE_GROUNDING>";

  const detectMutation = useMutation({
    mutationFn: () =>
      detectionApi.run({
        dataset_id: datasetId,
        image_ids: ids,
        model: detectModel,
        task: detectTask,
        custom_prompt: detectUseCaptions ? "" : detectPrompt,
        use_caption_as_prompt: detectUseCaptions,
        overwrite: detectOverwrite,
        min_prob: detectMinProb,
        sync_watermark_flag: detectSyncEligible && detectSyncWatermark,
        label: detectJobLabel.trim() || undefined,
      }),
    onSuccess: (data) => {
      setShowDetect(false);
      if (data.job_id) {
        setDetectJobIds((prev) => [...prev, data.job_id!]);
        toast.success("Detection queued");
      } else {
        toast("No images to process");
      }
    },
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, "Failed to start detection"));
    },
  });

  // Every modal this toolbar can open, so the window-level Delete handler below
  // cannot stack a delete confirm on top of one. `showLabels` was the omission
  // this list was written for; `showProvenance`, `showMoveDataset` and
  // `showCopyDataset` were already missing for the same reason — the list is
  // hand-maintained, so a new modal state belongs here in the same edit.
  const anyModalOpen = showCaption || showCheck || showScore || showDetect || showBulkEdit || showUpscale || showLut || showCropDetect || showInpaint || showReextract || showThumbnails || showMoveSubfolder || showMoveDataset || showCopyDataset || showProvenance || showLabels || showDeleteConfirm;

  useEffect(() => {
    if (count === 0) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key !== "Delete") return;
      const target = e.target as HTMLElement;
      if (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable) return;
      if (anyModalOpen) return;
      e.preventDefault();
      setShowDeleteConfirm(true);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [count, anyModalOpen]);

  if (count === 0) return null;

  return (
    <>
      {/* Sticky inside the gallery's scroll area, not `fixed` to the window —
          which is what the call site's comment always claimed. `fixed` covered
          whatever sat in the bottom ~90 px of the pane, and with a short grid
          that is the pagination row: the bar floated over "Next →" and swallowed
          the click. Sticky drops into the flow *below* the content when there is
          little of it and pins to the bottom once there is enough to scroll, so
          it can never cover either. It also centres on the pane rather than on
          the window, which is the split-view behaviour anyone would expect. */}
      {/* Wraps onto more rows rather than running past the pane: twenty-odd
          actions in one unbreakable row made `w-fit` wider than the pane, and the
          scroll container then scrolled sideways to reach the end of the bar. */}
      <div className="sticky bottom-6 z-40 mx-auto mt-6 w-fit max-w-full card flex flex-wrap items-center justify-center gap-x-3 gap-y-2 px-4 py-3 shadow-xl">
        <span className="text-sm font-medium text-accent-text">{count} selected</span>
        {datasetGroups.length > 0 && (
          <div className="flex items-center gap-1">
            {datasetGroups.map(({ id, name, count: cnt, isCurrent }) => (
              <span
                key={id}
                className={`badge ${isCurrent ? "badge-solid" : "badge-warn"}`}
                title={isCurrent ? name : `From a different dataset: ${name}`}
              >
                {name}{datasetGroups.length > 1 || !isCurrent ? ` ×${cnt}` : ""}
              </span>
            ))}
          </div>
        )}
        <div className="w-px h-4 bg-line-2" />

        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          disabled={count < 2 || count > COMPARE_MAX}
          title={
            count < 2 ? "Select two or more images to compare"
            : count > COMPARE_MAX ? `Compare takes up to ${COMPARE_MAX} images`
            : "Compare the selection: side by side, or as a grid past four (in the next pane in split view)"
          }
          // Selection order, which is the order the images were picked; it may
          // span datasets, and so may the comparison.
          onClick={() => { const ids = [...selectedIds]; openBeside(compareUrl(ids), compareView(ids)); }}
        >
          <SquareSplitHorizontal size={14} /> Compare
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowBulkEdit(true)}>
          <Pencil size={14} /> Edit
        </button>
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => mergeTagsMutation.mutate()}
          disabled={mergeTagsMutation.isPending}
          title="Drop redundant tags (e.g. 'tail' when 'long tail' is present)"
        >
          <Combine size={14} /> Merge tags
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowUpscale(true)}>
          <Maximize2 size={14} /> Upscale
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowLut(true)}>
          <Palette size={14} /> LUT
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowCaption(true)}>
          <Sparkles size={14} /> Caption
        </button>
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => setShowCheck(true)}
          title="Ask a vision model whether each caption matches its image"
        >
          <ScanEye size={14} /> Check captions
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowScore(true)}>
          <Star size={14} /> Score
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowDetect(true)}>
          <ScanSearch size={14} /> Detect
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowCropDetect(true)} title="Crop to detected subjects">
          <Crop size={14} /> Crop
        </button>
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => setShowInpaint(true)}
          title="Paint detected regions out of the selected images (watermark removal)"
        >
          <Eraser size={14} /> Remove WM
        </button>
        {/* Rendered unconditionally like the other fourteen actions rather than
            gated on lineage: the store holds ids only, and a selection can span
            pages and datasets, so any client-side gate would be wrong for exactly
            the selections that matter. The preview endpoint does the honest
            accounting instead. */}
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => setShowReextract(true)}
          title="Re-cut video frames from their source at full resolution"
        >
          <Scissors size={14} /> Re-extract
        </button>
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => setShowThumbnails(true)}
          title="Re-cut the preview thumbnails for the selected images"
        >
          <RefreshCw size={14} /> Thumbnails
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => { setShowMoveSubfolder(true); setMoveSubfolderTarget(""); }}>
          <FolderInput size={14} /> Move to
        </button>
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => setShowLabels(true)}
          title="Add or remove labels across the selection"
        >
          <Tags size={14} /> Labels
        </button>
        <button
          className="btn-secondary btn-sm flex items-center gap-1.5"
          onClick={() => setShowProvenance(true)}
          title="Set source, URL, license and attribution"
        >
          <ScrollText size={14} /> Set source/license
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowMoveDataset(true)}>
          <ArrowRightFromLine size={14} /> Move to Dataset
        </button>
        <button className="btn-secondary btn-sm flex items-center gap-1.5" onClick={() => setShowCopyDataset(true)}>
          <Copy size={14} /> Copy to Dataset
        </button>
        <button className="btn-danger btn-sm flex items-center gap-1.5" onClick={() => setShowDeleteConfirm(true)}>
          <Trash2 size={14} /> Delete
        </button>
        <button className="btn-ghost btn-sm p-1" onClick={clear} title="Clear selection">
          <X size={14} />
        </button>
      </div>

      {/* Check captions dialog: this pane's dataset only, like Caption/Score. */}
      {showCheck && (
        <CheckCaptionsDialog
          datasetId={datasetId}
          imageIds={idsByDataset.find(([id]) => id === datasetId)?.[1] ?? []}
          overlayClassName={TOOLBAR_OVERLAY}
          datasetBreakdown={datasetBreakdown}
          onClose={() => setShowCheck(false)}
        />
      )}

      {/* Caption modal */}
      {showCaption && (
        <ModalShell
          label={`Caption ${imagesNoun}`}
          onClose={() => setShowCaption(false)}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-4 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2">
            <Sparkles size={16} /> Caption {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}

          <div className="space-y-2">
            <label className="label">Model</label>
            {!modelsData && (
              <p className="text-sm text-fg-dim">Loading models…</p>
            )}
            {localModels.map(m => (
              <div
                key={m.id}
                className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                  captionModel === m.id ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                }`}
                onClick={() => { setCaptionModel(m.id); setCaptionStyle("detailed"); setCaptionProviderModel(""); }}
              >
                <div className="flex-1 min-w-0">
                  <div>{m.name}</div>
                  <div className="text-xs text-fg-dim">{m.description}</div>
                </div>
                <span className="text-xs text-fg-dim">{m.vram_mb / 1024}GB</span>
                {m.loaded && <span className="badge-green">Loaded</span>}
              </div>
            ))}
            {ollamaModels.length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Ollama</p>
                {ollamaModels.map(m => (
                  <div
                    key={m.id}
                    className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                      captionModel === m.id ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                    }`}
                    onClick={() => { setCaptionModel(m.id); setCaptionStyle("detailed"); setCaptionProviderModel(""); }}
                  >
                    <div className="flex-1">{m.name}</div>
                    {m.size_mb > 0 && <span className="text-xs text-fg-dim">{(m.size_mb / 1024).toFixed(1)}GB</span>}
                  </div>
                ))}
              </>
            )}
            {wd14Models.length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Tagger</p>
                {wd14Models.map(m => (
                  <div
                    key={m.id}
                    className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                      captionModel === m.id ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                    }`}
                    onClick={() => { setCaptionModel(m.id); setCaptionStyle("detailed"); setCaptionProviderModel(""); }}
                  >
                    <div className="flex-1 min-w-0">
                      <div>{m.name}</div>
                      <div className="text-xs text-fg-dim">{m.description}</div>
                    </div>
                    {m.ram_mb > 0 && <span className="text-xs text-fg-dim">{(m.ram_mb / 1024).toFixed(1)} GB</span>}
                  </div>
                ))}
              </>
            )}
            {providers.filter(p => !p.is_remote).length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Local Providers</p>
                {providers.filter(p => !p.is_remote).map(p => {
                  const baseId = `openai_compat:${p.id}`;
                  const isSelected = captionModel.startsWith(baseId);
                  return (
                    <div key={p.id}>
                      <div
                        className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                          isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                        }`}
                        onClick={() => { setCaptionModel(baseId); setCaptionProviderModel(p.default_model); }}
                      >
                        <div className="flex-1">{p.name}</div>
                        <span className="text-xs text-fg-dim truncate max-w-[120px]">{p.base_url}</span>
                      </div>
                      {isSelected && (
                        <div className="mt-1 ml-2" onClick={e => e.stopPropagation()}>
                          <ModelPicker
                            value={captionProviderModel}
                            onChange={setCaptionProviderModel}
                            providerId={p.id}
                            baseUrl={p.base_url}
                            placeholder={`Model (default: ${p.default_model || "none"})`}
                          />
                        </div>
                      )}
                    </div>
                  );
                })}
              </>
            )}
            {providers.filter(p => p.is_remote).length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Cloud Providers</p>
                {providers.filter(p => p.is_remote).map(p => {
                  const baseId = `openai_compat:${p.id}`;
                  const isSelected = captionModel.startsWith(baseId);
                  return (
                    <div key={p.id}>
                      <div
                        className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                          isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                        }`}
                        onClick={() => { setCaptionModel(baseId); setCaptionProviderModel(p.default_model); }}
                      >
                        <div className="flex-1">{p.name}</div>
                        <span className="text-xs text-fg-dim truncate max-w-[120px]">{p.base_url}</span>
                      </div>
                      {isSelected && (
                        <div className="mt-1 ml-2" onClick={e => e.stopPropagation()}>
                          <ModelPicker
                            value={captionProviderModel}
                            onChange={setCaptionProviderModel}
                            providerId={p.id}
                            baseUrl={p.base_url}
                            placeholder={`Model (default: ${p.default_model || "none"})`}
                          />
                        </div>
                      )}
                    </div>
                  );
                })}
              </>
            )}
          </div>

          {captionModel && (
            <>
              {captionModel.startsWith("wd14:") ? (
                <div>
                  <label className="label">Tag Threshold</label>
                  <div className="flex items-center gap-2">
                    <input
                      type="range" min={0} max={1} step={0.05}
                      value={captionWd14Threshold}
                      onChange={e => setCaptionWd14Threshold(Number(e.target.value))}
                      className="flex-1"
                    />
                    <span className="text-xs text-fg-mute w-8 text-right">{captionWd14Threshold.toFixed(2)}</span>
                  </div>
                </div>
              ) : (
                <>
                  {availableStyles.length > 0 && (
                    <div>
                      <label className="label">Style</label>
                      <div className="flex flex-wrap gap-2">
                        {availableStyles.map(s => (
                          <button
                            key={s}
                            className={`btn btn-sm ${captionStyle === s ? "btn-primary" : "btn-secondary"}`}
                            onClick={() => setCaptionStyle(s)}
                          >
                            {s}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  <div>
                    <label className="label">Custom Prompt (optional)</label>
                    <textarea
                      className="input h-16 resize-none"
                      value={captionCustomPrompt}
                      onChange={e => setCaptionCustomPrompt(e.target.value)}
                      placeholder={
                        captionModel.startsWith("ollama:") || captionModel.startsWith("openai_compat:")
                          ? "Leave blank for style preset…"
                          : "Override the default prompt for this style…"
                      }
                    />
                  </div>

                  <PromptPresetManager
                    currentModel={captionModel}
                    currentStyle={captionStyle}
                    currentPrompt={captionCustomPrompt}
                    onLoad={(p) => {
                      setCaptionModel(p.model);
                      setCaptionStyle(p.style);
                      setCaptionCustomPrompt(p.prompt);
                    }}
                  />

                  <ResolutionPicker
                    targetWidth={captionTargetWidth}
                    targetHeight={captionTargetHeight}
                    onChange={(w, h) => { setCaptionTargetWidth(w); setCaptionTargetHeight(h); }}
                  />
                </>
              )}

              <DelimiterControls
                mode={captionDelimiterMode}
                delimiterParts={captionDelimiterParts}
                onChange={(m, parts) => { setCaptionDelimiterMode(m); setCaptionDelimiterParts(parts); }}
              />
            </>
          )}

          {captionBlocked && (
            <p className="text-xs text-bad">
              “{captionModel}” is not a captioning model — captioning cannot run while it is selected.
              A saved preset can carry one in; pick a model above.
            </p>
          )}
          {captionUnlisted && (
            <p className="text-xs text-warn">
              “{captionModel}” is not in the current model list — the service may be offline, or the
              model may have been removed.
            </p>
          )}

          <div className="flex gap-2 justify-end">
            <button className="btn-ghost" onClick={() => setShowCaption(false)}>Cancel</button>
            <button
              className="btn-primary flex items-center gap-2"
              onClick={() => captionMutation.mutate()}
              disabled={!captionModel || captionBlocked || captionMutation.isPending}
            >
              <Sparkles size={14} /> Start Captioning
            </button>
          </div>
        </ModalShell>
      )}

      {/* Score modal */}
      {showScore && (
        <ModalShell
          label={`Score ${imagesNoun}`}
          onClose={() => setShowScore(false)}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-lg space-y-4"
          style={{ maxHeight: "90vh", overflowY: "auto" }}
        >
          <h4 className="font-medium flex items-center gap-2">
            <Star size={16} /> Score {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <div className="space-y-2">
            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input type="checkbox" checked={runAesthetic} onChange={e => setRunAesthetic(e.target.checked)} />
              Aesthetic Score (LAION predictor)
            </label>
            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input type="checkbox" checked={runTechnical} onChange={e => setRunTechnical(e.target.checked)} />
              Technical (blur, noise, brightness, duplicates)
            </label>
            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input type="checkbox" checked={runWatermark} onChange={e => setRunWatermark(e.target.checked)} />
              Watermark detection (CLIP zero-shot)
            </label>
            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input type="checkbox" checked={runEmbeddings} onChange={e => setRunEmbeddings(e.target.checked)} />
              Style embeddings · CLIP
            </label>
            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input type="checkbox" checked={runDino} onChange={e => setRunDino(e.target.checked)} />
              DINOv2 embeddings
            </label>
            {runDino && (
              <label className="flex items-center gap-2 cursor-pointer text-sm" style={{ paddingLeft: 20 }}>
                <input type="checkbox" checked={runDinoLayers} onChange={e => setRunDinoLayers(e.target.checked)} />
                DINOv2 per-layer embeds
              </label>
            )}
          </div>
          <input
            className="input w-full"
            type="text"
            placeholder="Job label (optional)"
            value={scoreJobLabel}
            onChange={(e) => setScoreJobLabel(e.target.value)}
            style={{ fontSize: 12 }}
            title="Optional name shown in the job queue"
          />

          {/* Style similarity section */}
          <div style={{ borderTop: "1px solid var(--line)", paddingTop: 12 }}>
            <button
              className="flex items-center gap-2 w-full text-sm font-medium"
              style={{ background: "none", border: "none", cursor: "pointer", color: "var(--fg)", padding: 0, textAlign: "left" }}
              onClick={() => setShowStyleSection((v) => !v)}
            >
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
                <path d={showStyleSection ? "M3 10l5-5 5 5" : "M3 6l5 5 5-5"}/>
              </svg>
              Style similarity
              <span style={{ marginLeft: "auto", fontSize: 11, color: "var(--fg-dim)", fontWeight: 400 }}>Cosine similarity to reference embeddings</span>
            </button>

            {showStyleSection && (
              <div style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 12 }}>
                <div>
                  <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 6 }}>
                    {STYLE_MODES.find((m) => m.value === embeddingType)?.desc} {STYLE_MODE_NOTE}
                  </div>
                  <div className="row-flex">
                    {STYLE_MODES.map((m) => (
                      <button
                        key={m.value}
                        className={`btn sm${embeddingType === m.value ? " primary" : ""}`}
                        onClick={() => setEmbeddingType(m.value)}
                        disabled={m.value !== "clip" && externalRefFiles.length > 0}
                        title={m.desc}
                      >
                        {m.label}
                      </button>
                    ))}
                  </div>
                </div>

                {(embeddingType === "dino" || embeddingType === "combined") && externalRefFiles.length === 0 && (
                  <div>
                    <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 6 }}>DINOv2 layer</div>
                    <select
                      className="select w-full"
                      value={String(dinoLayer)}
                      onChange={(e) => {
                        const v = e.target.value;
                        setDinoLayer(v === "all" || v === "final" ? v : Number(v));
                      }}
                      style={{ fontSize: 12 }}
                    >
                      {Array.from({ length: 12 }, (_, i) => i + 1).map((n) => (
                        <option key={n} value={n}>Layer {n} — {DINO_LAYER_LABELS[String(n)]}</option>
                      ))}
                      {/* Not a relabelling of "Layer 12": this is the post-layernorm
                          `dino_embedding` column, layer 12 is `hidden_states[12]`. */}
                      <option value="final">Final embedding — post-layernorm CLS token</option>
                      <option value="all">{embeddingType === "combined" ? "All layers — Score CLIP + each DINOv2 layer individually" : "All layers — Score each layer individually"}</option>
                    </select>
                    {/* Visible copy, not a `title=`. QualityPage has always shown
                        this note in full; carrying it only as a tooltip here made
                        it invisible on touch and to keyboard users, for the one
                        control where the choice is least obvious. */}
                    <p style={{ fontSize: 11, color: "var(--fg-mute)", margin: "6px 0 0", lineHeight: 1.45 }}>
                      {DINO_LAYER_NOTE}
                    </p>
                  </div>
                )}

                <div>
                  <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 6 }}>Reference images — pick from the dataset, or drag in local files (always embedded with CLIP).</div>
                  <StyleReferencePicker
                    datasetId={datasetId}
                    selectedIds={selectedRefIds}
                    onToggle={toggleRef}
                    externalFiles={externalRefFiles}
                    onExternalFilesChange={setExternalRefFiles}
                  />
                </div>

                <div className="flex justify-end">
                  <button
                    className="btn primary"
                    onClick={() => similarityMutation.mutate()}
                    disabled={(selectedRefIds.size === 0 && externalRefFiles.length === 0) || similarityMutation.isPending}
                  >
                    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6">
                      <path d="M2.5 8a5.5 5.5 0 1010-2"/><path d="M11 3.5l1.5 2.5L10 7"/>
                    </svg>
                    Score similarity{(selectedRefIds.size + externalRefFiles.length) > 0 ? ` · ${selectedRefIds.size + externalRefFiles.length} refs` : ""}
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="flex gap-2 justify-end">
            <button className="btn-ghost" onClick={() => setShowScore(false)}>Cancel</button>
            <button
              className="btn-primary flex items-center gap-2"
              onClick={() => scoreMutation.mutate()}
              disabled={(!runAesthetic && !runTechnical && !runWatermark && !runEmbeddings && !runDino) || scoreMutation.isPending}
            >
              <Star size={14} /> Run Scoring
            </button>
          </div>
        </ModalShell>
      )}

      {/* Detection modal */}
      {showDetect && (
        <ModalShell
          label={`Detect Objects in ${imagesNoun}`}
          onClose={() => setShowDetect(false)}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-sm space-y-4"
        >
          <h4 className="font-medium flex items-center gap-2">
            <ScanSearch size={16} /> Detect Objects in {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}

          <div>
            <label className="label">Model</label>
            <select
              className="select w-full"
              value={detectModel}
              onChange={(e) => {
                const m = e.target.value;
                const familyChanged = detectionModelFamily(m) !== detectionModelFamily(detectModel);
                setDetectModel(m);
                // Only reset task/prompt/use-captions when the model family changes;
                // switching within a family (e.g. Florence Large ↔ PromptGen) keeps them.
                if (familyChanged) {
                  // NudeNet is the one model with a fixed task the backend
                  // enforces (`task='nudenet'`), so the family switch picks it.
                  const family = detectionModelFamily(m);
                  setDetectTask(family === "nudenet" ? "nudenet" : family === "sam" ? "text_prompt" : "<OD>");
                  setDetectPrompt("");
                  setDetectUseCaptions(false);
                }
              }}
            >
              {DETECTION_MODELS.map((m) => (
                <option key={m.value} value={m.value}>{m.label}</option>
              ))}
            </select>
          </div>

          {detectModel === "nudenet" && (
            <div>
              <label className="label">Min confidence: {detectMinProb.toFixed(2)}</label>
              <input
                type="range"
                min={0.1}
                max={1}
                step={0.05}
                value={detectMinProb}
                onChange={(e) => setDetectMinProb(Number(e.target.value))}
                className="w-full"
              />
              <p className="text-xs text-fg-dim">Only body-part regions above this confidence score are stored.</p>
            </div>
          )}

          {detectionModelFamily(detectModel) === "florence" && (
            <div>
              <label className="label">Task</label>
              <select
                className="select w-full"
                value={detectTask}
                onChange={(e) => { setDetectTask(e.target.value); setDetectPrompt(""); setDetectUseCaptions(false); }}
              >
                <option value="<OD>">Object Detection (auto-detect everything)</option>
                <option value="<CAPTION_TO_PHRASE_GROUNDING>">Grounded Caption (draw boxes around phrases)</option>
              </select>
            </div>
          )}

          {(detectTask === "<CAPTION_TO_PHRASE_GROUNDING>" || detectModel === "sam2" || detectModel === "sam3") && (
            <div className="space-y-2">
              {detectModel !== "sam2" && detectModel !== "sam3" && (
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    checked={detectUseCaptions}
                    onChange={(e) => { setDetectUseCaptions(e.target.checked); setDetectPrompt(""); }}
                  />
                  Use each image's existing caption as prompt
                </label>
              )}
              {!detectUseCaptions && (
                <>
                  <label className="label">
                    {detectModel === "sam2" || detectModel === "sam3" ? "Text prompt" : "Caption to ground"}
                  </label>
                  <input
                    className="input"
                    placeholder={detectModel === "sam2" || detectModel === "sam3" ? "e.g. face, hand, watermark" : "e.g. a cat sitting on a dog"}
                    value={detectPrompt}
                    onChange={(e) => setDetectPrompt(e.target.value)}
                    autoFocus
                  />
                  <p className="text-xs text-fg-dim">
                    {detectModel === "sam2" || detectModel === "sam3"
                      ? "Every instance of each phrase gets a segmentation mask. Separate multiple phrases with commas."
                      : "Florence-2 will draw boxes around the phrases from this caption."}
                  </p>
                </>
              )}
              {detectUseCaptions && (
                <p className="text-xs text-fg-dim">
                  Images without a caption will be skipped.
                </p>
              )}
            </div>
          )}

          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <input type="checkbox" checked={detectOverwrite} onChange={e => setDetectOverwrite(e.target.checked)} />
            Overwrite this model's existing detections
          </label>

          {detectSyncEligible && (
            <label
              className="flex items-center gap-2 cursor-pointer text-sm"
              title="After the run, set the watermark flag on images where a region was found and clear it on images scanned clean. Only images actually scanned are updated."
            >
              <input type="checkbox" checked={detectSyncWatermark} onChange={e => setDetectSyncWatermark(e.target.checked)} />
              Sync watermark flag from results
            </label>
          )}

          <input
            className="input w-full"
            type="text"
            placeholder="Job label (optional)"
            value={detectJobLabel}
            onChange={(e) => setDetectJobLabel(e.target.value)}
            style={{ fontSize: 12 }}
            title="Optional name shown in the job queue"
          />

          <div className="flex gap-2 justify-end">
            <button className="btn-ghost" onClick={() => setShowDetect(false)}>Cancel</button>
            <button
              className="btn-primary flex items-center gap-2"
              onClick={() => detectMutation.mutate()}
              disabled={
                detectMutation.isPending ||
                (detectTask === "<CAPTION_TO_PHRASE_GROUNDING>" && !detectUseCaptions && !detectPrompt.trim()) ||
                ((detectModel === "sam2" || detectModel === "sam3") && !detectPrompt.trim())
              }
            >
              <ScanSearch size={14} /> Run Detection
            </button>
          </div>
        </ModalShell>
      )}

      {/* Bulk edit caption modal */}
      {showBulkEdit && (
        <ModalShell
          label={`Edit Captions — ${imagesNoun}`}
          onClose={() => setShowBulkEdit(false)}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Pencil size={15} /> Edit Captions — {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <BulkEditForm
            datasetId={datasetId}
            imageIds={ids}
            onSuccess={() => { setShowBulkEdit(false); clear(); }}
            onCancel={() => setShowBulkEdit(false)}
          />
        </ModalShell>
      )}

      {/* Upscale modal */}
      {showUpscale && (
        <ModalShell
          label={`Upscale ${imagesNoun}`}
          onClose={() => { if (!jobFormRunning) setShowUpscale(false); }}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Maximize2 size={15} /> Upscale {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <UpscaleForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={ids}
            selectionDatasetIds={selectionDatasetIds}
            onSuccess={() => setShowUpscale(false)}
            onCancel={() => setShowUpscale(false)}
          />
        </ModalShell>
      )}

      {/* Crop-to-detection modal */}
      {showCropDetect && (
        <ModalShell
          label={`Crop to Detection — ${imagesNoun}`}
          onClose={() => { if (!jobFormRunning) setShowCropDetect(false); }}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Crop size={15} /> Crop to Detection — {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <CropToDetectionForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={ids}
            selectionDatasetIds={selectionDatasetIds}
            onSuccess={() => setShowCropDetect(false)}
            onCancel={() => setShowCropDetect(false)}
          />
        </ModalShell>
      )}

      {/* Remove-watermark (inpaint) modal */}
      {showInpaint && (
        <ModalShell
          label={`Remove Watermark — ${imagesNoun}`}
          onClose={() => { if (!jobFormRunning) setShowInpaint(false); }}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Eraser size={15} /> Remove Watermark — {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <InpaintForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={ids}
            selectionDatasetIds={selectionDatasetIds}
            onSuccess={() => setShowInpaint(false)}
            onCancel={() => setShowInpaint(false)}
          />
        </ModalShell>
      )}

      {/* Re-extract at full res modal */}
      {showReextract && (
        <ReextractFramesModal
          datasetId={datasetId}
          imageIds={ids}
          title={`Re-extract at Full Resolution — ${count} Selected`}
          headerExtra={datasetBreakdown}
          onSuccess={() => setShowReextract(false)}
          onClose={() => setShowReextract(false)}
        />
      )}

      {/* Rebuild thumbnails modal */}
      {showThumbnails && (
        <ModalShell
          label={`Rebuild Thumbnails — ${imagesNoun}`}
          onClose={() => { if (!jobFormRunning) setShowThumbnails(false); }}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <RefreshCw size={15} /> Rebuild Thumbnails — {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <RegenerateThumbnailsForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={ids}
            onSuccess={() => setShowThumbnails(false)}
            onCancel={() => setShowThumbnails(false)}
          />
        </ModalShell>
      )}

      {/* LUT modal */}
      {showLut && (
        <ModalShell
          label={`Apply LUT — ${imagesNoun}`}
          onClose={() => { if (!jobFormRunning) setShowLut(false); }}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Palette size={15} /> Apply LUT — {count} Image{count !== 1 ? "s" : ""}
          </h4>
          {datasetBreakdown}
          <LutForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={ids}
            selectionDatasetIds={selectionDatasetIds}
            onSuccess={() => setShowLut(false)}
            onCancel={() => setShowLut(false)}
          />
        </ModalShell>
      )}

      {showDeleteConfirm && (
        <ConfirmDialog
          title={`Delete ${count} Images`}
          message="This will permanently delete the selected images and their captions."
          confirmLabel="Delete All"
          danger
          onConfirm={() => deleteMutation.mutate({ ids, datasetIds: selectionDatasetIds })}
          onCancel={() => setShowDeleteConfirm(false)}
        />
      )}

      {/* Bulk labels modal */}
      {showLabels && (
        <LabelsBulkModal
          count={count}
          labels={labels}
          isPending={labelsMutation.isPending}
          onConfirm={(edit) => labelsMutation.mutate(edit)}
          onClose={() => setShowLabels(false)}
          sourceInfo={datasetBreakdown}
        />
      )}

      {/* Set source/license modal */}
      {showProvenance && (
        <SetProvenanceModal
          count={count}
          isPending={provenanceMutation.isPending}
          onConfirm={(edit) => provenanceMutation.mutate(edit)}
          onClose={() => setShowProvenance(false)}
          sourceInfo={datasetBreakdown}
          customLicenses={customLicenses}
        />
      )}

      {/* Move to dataset modal */}
      {showMoveDataset && (
        <MoveToDatasetModal
          count={count}
          currentDatasetId={datasetId}
          isPending={moveDatasetMutation.isPending}
          onConfirm={(targetId, subfolder) =>
            moveDatasetMutation.mutate({ targetId, subfolder, sourceDatasetIds: selectionDatasetIds })}
          onClose={() => setShowMoveDataset(false)}
          sourceInfo={datasetBreakdown}
        />
      )}

      {/* Copy to dataset modal */}
      {showCopyDataset && (
        <MoveToDatasetModal
          mode="copy"
          count={count}
          currentDatasetId={datasetId}
          isPending={copyDatasetMutation.isPending}
          onConfirm={(targetId, subfolder) => copyDatasetMutation.mutate({ targetId, subfolder })}
          onClose={() => setShowCopyDataset(false)}
          sourceInfo={datasetBreakdown}
        />
      )}

      {/* Move to subfolder modal */}
      {showMoveSubfolder && (
        <ModalShell
          label={`Move ${imagesNoun} to Subfolder`}
          onClose={() => setShowMoveSubfolder(false)}
          overlayClassName={TOOLBAR_OVERLAY}
          className="card p-5 w-full max-w-sm space-y-3"
          style={{ maxHeight: "85vh", overflowY: "auto" }}
        >
          <h4 className="font-medium flex items-center gap-2">
            <FolderInput size={15} /> Move {count} Image{count !== 1 ? "s" : ""} to Subfolder
          </h4>
          {datasetBreakdown}
          {subfolders.length > 0 && (
            /* A chip is a `.btn` — inline-flex + white-space: nowrap, and as a flex item it
               inherits min-width: auto — so a long path can neither wrap nor shrink and runs
               past the card. maxWidth/minWidth on the chip plus the ellipsis span inside are
               all three load-bearing; see MoveToDatasetModal, which uses the same pattern. */
            <div className="flex flex-wrap gap-1.5" style={{ maxHeight: 180, overflowY: "auto" }}>
              <button
                className={`btn btn-sm ${moveSubfolderTarget === "" ? "btn-primary" : "btn-secondary"}`}
                style={{ maxWidth: "100%", minWidth: 0 }}
                title="(root)"
                onClick={() => setMoveSubfolderTarget("")}
              >
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>(root)</span>
              </button>
              {subfolders.filter(sf => sf.path !== "").map(sf => (
                <button
                  key={sf.path}
                  className={`btn btn-sm ${moveSubfolderTarget === sf.path ? "btn-primary" : "btn-secondary"}`}
                  style={{ maxWidth: "100%", minWidth: 0 }}
                  title={sf.path}
                  onClick={() => setMoveSubfolderTarget(sf.path)}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{sf.path}</span>
                </button>
              ))}
            </div>
          )}
          <input
            className="input"
            placeholder={subfolders.length > 0 ? "Or type a new path: characters/poses" : "Subfolder path: characters/poses"}
            value={moveSubfolderTarget}
            onChange={e => setMoveSubfolderTarget(e.target.value)}
            autoFocus={subfolders.length === 0}
          />
          <div className="flex gap-2 justify-end">
            <button className="btn-ghost" onClick={() => setShowMoveSubfolder(false)}>Cancel</button>
            <button
              className="btn-primary"
              onClick={() => moveSubfolderMutation.mutate({ byDataset: idsByDataset, target: moveSubfolderTarget })}
              disabled={moveSubfolderMutation.isPending}
            >
              Move
            </button>
          </div>
        </ModalShell>
      )}
    </>
  );
}
