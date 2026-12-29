import { useState, useEffect, useLayoutEffect, useMemo, useRef, useCallback, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2, X, Sparkles, Star, FolderInput, ArrowRightFromLine, ScanSearch, Pencil, Maximize2, Palette, Copy, Combine, Crop, ScrollText, Scissors, RefreshCw, Tags, Eraser, SquareSplitHorizontal, ScanEye, MessageSquarePlus, Layers, SlidersHorizontal, ChevronDown, ChevronUp } from "lucide-react";
import { useOpenBeside } from "../../hooks/useOpenBeside";
import { useOpenChatBeside } from "../../hooks/useOpenChatBeside";
import { MAX_ATTACHED, useChatStore } from "../../store/chatStore";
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
import { usePaneContext } from "../../contexts/PaneContext";
import { usePaneStore } from "../../store/paneStore";
import { handleToolbarArrowKeys, hasOpenModal, isInOverlay, isSelfActivationKey, isTextEntryTarget } from "../../utils/keyboard";
import { useJobStore } from "../../store/jobStore";
import { apiErrorDetail } from "../../utils/apiError";
import { imagesApi, keptImagesMessage, type ProvenanceEdit } from "../../api/images";
import { labelsApi } from "../../api/labels";
import { datasetsApi } from "../../api/datasets";
import { captioningApi, type DelimiterMode } from "../../api/captioning";
import { CAPTIONING_WORKFLOW_PATH, appDataApi } from "../../api/appData";
import { settingsApi } from "../../api/settings";
import { serverWritesSettled } from "../../utils/serverWriter";
import { CAPTIONING_WORKFLOW_DEFAULTS } from "../../constants/captioningWorkflow";
import { tagConsolidationApi } from "../../api/tagConsolidation";
import DelimiterControls from "../caption/DelimiterControls";
import { qualityApi } from "../../api/quality";
import { detectionApi } from "../../api/detection";
import CheckCaptionsDialog from "../captioning/CheckCaptionsDialog";
import ConfirmDialog from "../common/ConfirmDialog";
import ModalShell from "../common/ModalShell";
import MenuButton from "../common/MenuButton";
import type { ContextMenuAction } from "../common/ContextMenu";
import CustomizeBarDialog from "./CustomizeBarDialog";
import { BAR_ACTIONS, BAR_ACTION_LABELS, type BarActionId } from "./selectionBarActions";
import { useSelectionBarChoice } from "../../hooks/useSelectionBarChoice";
import MoveToDatasetModal from "../common/MoveToDatasetModal";
import AddToContentGroupModal from "./AddToContentGroupModal";
import LabelsBulkModal from "./LabelsBulkModal";
import AttributesBulkModal from "./AttributesBulkModal";
import { attributeKeys, attributesApi } from "../../api/attributes";
import SetProvenanceModal from "./SetProvenanceModal";
import { invalidateLabelScope, invalidateProvenanceScope } from "../../constants/queryKeys";
import { useCustomLicenses } from "../../hooks/useCustomLicenses";
import { useLabels } from "../../hooks/useLabels";
import PromptPresetManager from "../caption/PromptPresetManager";
import ResolutionPicker from "../caption/ResolutionPicker";
import type { ContentSummary } from "../../api/contentGroups";
import type { SubfolderInfo } from "../../types";
import ModelPicker from "../providers/ModelPicker";
import { STYLE_LABELS, coerceStyleForModel, modelType } from "../../constants/captionStyles";
import { captionBackend, captionModelIds, takesPrompt } from "../../constants/captionModels";
import { SUBFOLDER_RENAME_KEY } from "../../constants/storage";
import { DETECTION_MODELS, detectionModelFamily } from "../../constants/detectionModels";
import StyleReferencePicker from "../quality/StyleReferencePicker";
import { DINO_LAYER_LABELS } from "../../constants/dinoLabels";
import {
  STYLE_MODES, STYLE_MODE_NOTE, STYLE_MODE_TIP,
  DINO_LAYER_NOTE, DINO_LAYER_TIP, DEFAULT_DINO_LAYER, styleRunMessage,
  type StyleMode, type DinoLayerChoice,
} from "../../constants/styleModes";
import HelpTip from "../common/HelpTip";
import { invalidateDatasetContentScope } from "../../constants/queryKeys";


// The overlay every inline toolbar dialog shares. `z-50` is the tier
// `ConfirmDialog` uses too; the Delete-key guard below keeps the two from stacking.
const TOOLBAR_OVERLAY = "fixed inset-0 z-50 flex items-center justify-center bg-black/60";

// One class for the bar's buttons and for the hidden copies that measure them, so a
// measured width is the width the button will take. `inline-flex`, not `flex`: the
// measuring row is a zero-width block, where a block-level button would shrink to it.
const BAR_BTN = "btn-secondary btn-sm inline-flex items-center gap-1.5 whitespace-nowrap shrink-0";
// The gap between the bar's buttons, in px (`gap-2`), counted in the fit.
const BAR_GAP = 8;
// The More trigger's widest label, measured so its width is reserved whatever N is.
const MORE_PROBE = "More · 88";
const MORE_KEY = "__more";
const MORE_COMPACT_PROBE = "⋯ 88";
const MORE_COMPACT_KEY = "__more_compact";
// Below this bar width the bar goes compact: no dataset badges, More as "⋯ N" and an
// icon-only Delete, so the count, More, Delete and × still fit a pane at its 15%
// minimum instead of Delete and × being cut off at the pane's edge.
const COMPACT_BELOW_PX = 420;

interface BarActionDef {
  icon: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  title?: string;
}

function resolveModelId(base: string, providerModel: string): string {
  if (base.startsWith("openai_compat:") && providerModel) return `${base}:${providerModel}`;
  return base;
}

interface Props {
  datasetId: string;
  subfolders?: SubfolderInfo[];
  onContentGrouped?: (summary: ContentSummary) => void;
}

export default function SelectionToolbar({ datasetId, subfolders = [], onContentGrouped }: Props) {
  const { selectedIds, clear, count } = useSelectionStore();
  const datasetByImageId = useSelectionStore((s) => s.datasetByImageId);
  const qc = useQueryClient();
  const openBeside = useOpenBeside();
  const openChatBeside = useOpenChatBeside();
  const attachToChat = useChatStore((s) => s.attach);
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
  const [captionStripRefusals, setCaptionStripRefusals] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripRefusals);
  const [captionStripThinking, setCaptionStripThinking] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripThinking);
  const [captionStripUnderscores, setCaptionStripUnderscores] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripUnderscores);
  const [captionStripHedges, setCaptionStripHedges] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripHedges);
  const [captionDedupeTags, setCaptionDedupeTags] = useState(CAPTIONING_WORKFLOW_DEFAULTS.dedupeTags);
  const [captionSaveBackup, setCaptionSaveBackup] = useState(false);
  const [captionTemperature, setCaptionTemperature] = useState(
    CAPTIONING_WORKFLOW_DEFAULTS.temperature == null ? "" : String(CAPTIONING_WORKFLOW_DEFAULTS.temperature),
  );
  const [captionDisableThinking, setCaptionDisableThinking] = useState(
    Boolean(CAPTIONING_WORKFLOW_DEFAULTS.disableThinking),
  );
  const [showCaptionPost, setShowCaptionPost] = useState(false);
  const captionWorkflowSeededRef = useRef(false);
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
  const [showAttributes, setShowAttributes] = useState(false);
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
  const [showContentExamples, setShowContentExamples] = useState(false);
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

  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
    enabled: showCaption,
  });

  const {
    data: savedCaptionWorkflow,
    isFetchedAfterMount: captionWorkflowFetchedAfterMount,
    isFetching: captionWorkflowFetching,
  } = useQuery({
    queryKey: ["app-data", "captioning-workflow", "toolbar-seed"],
    queryFn: async () => {
      await serverWritesSettled(CAPTIONING_WORKFLOW_PATH);
      return appDataApi.getCaptioningWorkflow().catch(() => null);
    },
    staleTime: 0,
    gcTime: 0,
    enabled: showCaption,
  });

  useEffect(() => {
    if (!showCaption) {
      captionWorkflowSeededRef.current = false;
      qc.removeQueries({ queryKey: ["app-data", "captioning-workflow", "toolbar-seed"], exact: true });
      return;
    }
    if (!captionWorkflowFetchedAfterMount || captionWorkflowFetching || captionWorkflowSeededRef.current) return;
    captionWorkflowSeededRef.current = true;
    const w = { ...CAPTIONING_WORKFLOW_DEFAULTS, ...(savedCaptionWorkflow ?? {}) };
    setCaptionStripRefusals(w.stripRefusals);
    setCaptionStripThinking(w.stripThinking);
    setCaptionStripUnderscores(w.stripUnderscores);
    setCaptionStripHedges(w.stripHedges);
    setCaptionDedupeTags(w.dedupeTags);
    // Keep .txt.bak backup off by default outside the Captioning page; users can
    // still tick it manually inside Post-processing.
    setCaptionSaveBackup(false);
    setCaptionTemperature(w.temperature == null ? "" : String(w.temperature));
    setCaptionDisableThinking(Boolean(w.disableThinking));
  }, [showCaption, captionWorkflowFetchedAfterMount, captionWorkflowFetching, savedCaptionWorkflow, qc]);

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
  const captionSelectedProvider = captionModel.startsWith("openai_compat:")
    ? providers.find((p) => captionModel === `openai_compat:${p.id}` || captionModel.startsWith(`openai_compat:${p.id}:`))
    : undefined;
  const captionMaxImagePx = captionModel.startsWith("openai_compat:")
    ? (captionSelectedProvider?.max_image_px ?? null)
    : captionModel.startsWith("ollama:")
      ? (thresholds?.ollama_image_max_px ?? null)
      : null;
  const captionCapSourceLabel = captionModel.startsWith("openai_compat:")
    ? (captionSelectedProvider?.name || "this provider")
    : captionModel.startsWith("ollama:")
      ? "Ollama"
      : undefined;

  // The preset loader below sets the model, so a preset saved against a model the
  // backend no longer accepts puts a 422 id into this modal. `captionBackend` — not
  // `type`, which is null for the runnable `wd14:`/`openai_compat:` — is the predicate
  // for that; membership in `offeredIds` is informational only, since an absent model
  // may just mean Ollama is down. See `constants/captionModels.ts`.
  const captionBlocked = !!captionModel && captionBackend(captionModel) === null;
  const captionSendImagesBlocked = Boolean(captionSelectedProvider && !captionSelectedProvider.sends_images);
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

  const { data: axesData } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId),
    enabled: count > 0 && Boolean(datasetId),
  });
  const datasetAxes = axesData?.axes ?? [];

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
      if (data.attribute_conflicts?.length) {
        toast(`Attribute merge warnings: ${data.attribute_conflicts.join("; ")}`, {
          icon: "⚠️",
          duration: 6000,
        });
      }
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
      qc.invalidateQueries({ queryKey: ["attributes", data.target_dataset_id] });
      setShowCopyDataset(false);
      toast.success(`Copied ${data.copied} image${data.copied !== 1 ? "s" : ""} to dataset`);
      if (data.attribute_conflicts?.length) {
        toast(`Attribute merge warnings: ${data.attribute_conflicts.join("; ")}`, {
          icon: "⚠️",
          duration: 6000,
        });
      }
    },
    onError: () => toast.error("Copy to dataset failed"),
  });

  const captionMutation = useMutation({
    mutationFn: () =>
      captioningApi.run({
        dataset_id: datasetId,
        image_ids: ids,
        model: resolveModelId(captionModel, captionProviderModel),
        style: captionModel.startsWith("wd14:") ? "tags" : coerceStyleForModel(captionModel, captionStyle),
        overwrite: true,
        custom_prompt: takesPrompt(captionModel) ? captionCustomPrompt : "",
        ...(!captionModel.startsWith("wd14:") && captionTargetWidth && captionTargetHeight ? { target_width: captionTargetWidth, target_height: captionTargetHeight } : {}),
        ...(captionModel.startsWith("wd14:") ? { wd14_threshold: captionWd14Threshold } : {}),
        strip_refusals: captionStripRefusals,
        strip_thinking: captionStripThinking,
        strip_underscores: captionStripUnderscores,
        strip_hedges: captionStripHedges,
        dedupe_tags: captionDedupeTags,
        save_backup: captionSaveBackup,
        delimiter_mode: captionDelimiterMode,
        delimiter: captionDelimiterParts.join(""),
        ...(captionModel.startsWith("openai_compat:") ? {
          ...(captionTemperature.trim() !== "" && Number.isFinite(Number(captionTemperature))
            ? { temperature: Math.min(2, Math.max(0, Number(captionTemperature))) }
            : {}),
          disable_thinking: captionDisableThinking,
        } : {}),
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
    onError: (err) => toast.error(apiErrorDetail(err, "Failed to start captioning")),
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

  const {
    choice, loaded: barChoiceLoaded, failed: barChoiceFailed, retry: retryBarChoice,
    save: saveBarChoice, reset: resetBarChoice,
  } = useSelectionBarChoice();
  const [showCustomize, setShowCustomize] = useState(false);

  // Every modal this toolbar can open, so the window-level Delete handler below
  // cannot stack a delete confirm on top of one. `showLabels` was the omission
  // this list was written for; `showProvenance`, `showMoveDataset` and
  // `showCopyDataset` were already missing for the same reason — the list is
  // hand-maintained, so a new modal state belongs here in the same edit.
  // `showCustomize` matters more than most: its ↑/↓ are buttons, which the
  // handler's text-field check does not skip.
  const anyModalOpen = showCaption || showCheck || showScore || showDetect || showBulkEdit || showUpscale || showLut || showCropDetect || showInpaint || showReextract || showThumbnails || showMoveSubfolder || showMoveDataset || showCopyDataset || showProvenance || showLabels || showAttributes || showDeleteConfirm || showCustomize || showContentExamples;

  const paneCtx = usePaneContext();
  const activePaneId = usePaneStore((s) => s.activePaneId);

  useEffect(() => {
    if (count === 0) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key !== "Delete") return;
      if (paneCtx && paneCtx.paneId !== activePaneId) return;
      // A press inside an open menu (the bar's More) or panel (the filter row's Filters
      // and Add images), or while any modal is open, is not a request to delete.
      if (isInOverlay(e) || hasOpenModal() || isTextEntryTarget(e)) return;
      if (anyModalOpen) return;
      e.preventDefault();
      setShowDeleteConfirm(true);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [count, anyModalOpen, paneCtx, activePaneId]);

  // ── The bar's actions ────────────────────────────────────────────────────────
  // One table, so an action renders the same whether it lands on the bar or in More.
  // Only the buttons move: each action's modal and its state stay below, so an action
  // opened from More is the same dialog as one opened from the bar.
  // This pane's dataset's part of the selection goes to its analyst chat.
  const ownIds = idsByDataset.find(([dsId]) => dsId === datasetId)?.[1] ?? [];
  const askAnalystTitle =
    idsByDataset.length > 1 ? "Ask the analyst about one dataset's images at a time"
    : ownIds.length === 0 ? "These images are in another dataset: ask about them from that dataset's gallery"
    : ownIds.length > MAX_ATTACHED ? `Select up to ${MAX_ATTACHED} images to show the analyst`
    : "Attach the selected images to a message to the analyst";
  const contentExamplesTitle =
    idsByDataset.length > 1 ? "Add group examples from one dataset at a time"
    : ownIds.length === 0 ? "These images are in another dataset: add them from that dataset's gallery"
    : "Add the selected images as examples for a custom content group";
  const compareTitle =
    count < 2 ? "Select two or more images to compare"
    : count > COMPARE_MAX ? `Compare takes up to ${COMPARE_MAX} images`
    : "Compare the selection: side by side, or as a grid past four (in the next pane in split view)";
  const actionDefs: Record<BarActionId, BarActionDef> = {
    caption: { icon: <Sparkles size={14} />, onClick: () => setShowCaption(true) },
    "check-captions": {
      icon: <ScanEye size={14} />, onClick: () => setShowCheck(true),
      title: "Ask a vision model whether each caption matches its image",
    },
    score: { icon: <Star size={14} />, onClick: () => setShowScore(true) },
    edit: { icon: <Pencil size={14} />, onClick: () => setShowBulkEdit(true) },
    labels: { icon: <Tags size={14} />, onClick: () => setShowLabels(true), title: "Add or remove labels across the selection" },
    attributes: {
      icon: <SlidersHorizontal size={14} />,
      disabled: datasetAxes.length === 0 || idsByDataset.length > 1 || ownIds.length === 0,
      title:
        idsByDataset.length > 1
          ? "Attributes are dataset-scoped — select images from one dataset"
          : ownIds.length === 0
            ? "These images are in another dataset: edit their attributes from that dataset's gallery"
            : datasetAxes.length === 0
              ? "No attribute axes defined on this dataset yet (create them in Health → Attributes)"
              : "Set or update dataset attributes across the selection",
      onClick: () => setShowAttributes(true),
    },
    "move-to": { icon: <FolderInput size={14} />, onClick: () => { setShowMoveSubfolder(true); setMoveSubfolderTarget(""); } },
    compare: {
      icon: <SquareSplitHorizontal size={14} />,
      disabled: count < 2 || count > COMPARE_MAX,
      title: compareTitle,
      // Selection order, which is the order the images were picked; it may span
      // datasets, and so may the comparison.
      onClick: () => { const ids = [...selectedIds]; openBeside(compareUrl(ids), compareView(ids)); },
    },
    "ask-analyst": {
      icon: <MessageSquarePlus size={14} />,
      disabled: idsByDataset.length > 1 || ownIds.length === 0 || ownIds.length > MAX_ATTACHED,
      title: askAnalystTitle,
      onClick: () => {
        const left = attachToChat(datasetId, ownIds);
        if (left > 0) toast(`${MAX_ATTACHED} images fit in one message; ${left} were not attached.`);
        openChatBeside(datasetId);
      },
    },
    "merge-tags": {
      icon: <Combine size={14} />, onClick: () => mergeTagsMutation.mutate(),
      disabled: mergeTagsMutation.isPending,
      title: "Drop redundant tags (e.g. 'tail' when 'long tail' is present)",
    },
    upscale: { icon: <Maximize2 size={14} />, onClick: () => setShowUpscale(true) },
    lut: { icon: <Palette size={14} />, onClick: () => setShowLut(true) },
    detect: { icon: <ScanSearch size={14} />, onClick: () => setShowDetect(true) },
    crop: { icon: <Crop size={14} />, onClick: () => setShowCropDetect(true), title: "Crop to detected subjects" },
    "remove-wm": {
      icon: <Eraser size={14} />, onClick: () => setShowInpaint(true),
      title: "Paint detected regions out of the selected images (watermark removal)",
    },
    // Offered whatever the selection holds rather than gated on lineage: the store
    // holds ids only, and a selection can span pages and datasets, so any client-side
    // gate would be wrong for exactly the selections that matter. The preview endpoint
    // does the honest accounting instead.
    "re-extract": {
      icon: <Scissors size={14} />, onClick: () => setShowReextract(true),
      title: "Re-cut video frames from their source at full resolution",
    },
    thumbnails: {
      icon: <RefreshCw size={14} />, onClick: () => setShowThumbnails(true),
      title: "Re-cut the preview thumbnails for the selected images",
    },
    provenance: { icon: <ScrollText size={14} />, onClick: () => setShowProvenance(true), title: "Set source, URL, license and attribution" },
    "move-to-dataset": { icon: <ArrowRightFromLine size={14} />, onClick: () => setShowMoveDataset(true) },
    "copy-to-dataset": { icon: <Copy size={14} />, onClick: () => setShowCopyDataset(true) },
    "content-examples": {
      icon: <Layers size={14} />,
      disabled: idsByDataset.length > 1 || ownIds.length === 0,
      title: contentExamplesTitle,
      onClick: () => setShowContentExamples(true),
    },
  };

  // ── What fits ────────────────────────────────────────────────────────────────
  // The shown actions take the bar in the user's order until one does not fit; it
  // and every shown action after it go to More under "Didn't fit". A smaller action
  // further down is not squeezed in ahead of it, so the order on the bar is always a
  // prefix of the user's order. Widths come from a hidden copy of every button, read
  // once per mount and again if one resizes (a web font arriving); the space comes from
  // the middle of the bar, whose width does not depend on what it holds (`flex: 1 1 0`
  // with a fixed `min-width`, More's own width), so showing fewer buttons cannot change
  // the answer and loop. Compact mode is decided from the whole bar's width, which is
  // the column's and so independent of the bar's contents too.
  const barRef = useRef<HTMLDivElement>(null);
  const midRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLDivElement>(null);
  const widthsRef = useRef(new Map<string, number>());
  const shownRef = useRef<BarActionId[]>(choice.shown);
  // Kept current for `recompute`, which the ResizeObserver calls with no props in
  // hand. A layout effect rather than a render-time write; it runs before the ones
  // below, which read it.
  useLayoutEffect(() => { shownRef.current = choice.shown; });
  const [fit, setFit] = useState(Infinity);
  const [compact, setCompact] = useState(false);
  // The middle box never gets narrower than More, so More can never spill over Delete.
  const [moreWidths, setMoreWidths] = useState({ full: 0, compact: 0 });
  // How far the buttons move off the middle box's centre so they centre on the whole
  // bar, as the gallery's top toolbar does. The count and badges on the left are
  // usually wider than Delete and × on the right, which puts the box's own centre to
  // the right of the bar's.
  const [shift, setShift] = useState(0);

  const recompute = useCallback(() => {
    const mid = midRef.current;
    const bar = barRef.current;
    if (!mid || !bar) return;
    const isCompact = bar.clientWidth < COMPACT_BELOW_PX;
    setCompact(isCompact);
    const widths = widthsRef.current;
    let room = mid.clientWidth - (widths.get(isCompact ? MORE_COMPACT_KEY : MORE_KEY) ?? 0);
    let n = 0;
    for (const id of shownRef.current) {
      const w = (widths.get(id) ?? 0) + BAR_GAP;
      if (w > room) break;
      room -= w;
      n += 1;
    }
    setFit(n);
    // What is left of `room` is the box's free space. Half of it on either side is
    // as far as the buttons can move without leaving the box, so they never run into
    // the count or Delete; a full bar has none and stays as it was. Read from the
    // two boxes' positions, never the buttons', so the shift cannot feed back into it.
    const b = bar.getBoundingClientRect();
    const m = mid.getBoundingClientRect();
    const want = (b.left + b.width / 2) - (m.left + m.width / 2);
    const limit = Math.max(0, room) / 2;
    setShift(Math.round(Math.max(-limit, Math.min(limit, want))));
  }, []);

  const barMounted = count > 0;
  useLayoutEffect(() => {
    if (!barMounted) return;
    const bar = barRef.current;
    const mid = midRef.current;
    const measure = measureRef.current;
    if (!bar || !mid || !measure) return;
    const copies = [...measure.querySelectorAll<HTMLElement>("[data-measure]")];
    const readWidths = () => {
      for (const el of copies) widthsRef.current.set(el.dataset.measure!, el.offsetWidth);
      const w = widthsRef.current;
      setMoreWidths({ full: w.get(MORE_KEY) ?? 0, compact: w.get(MORE_COMPACT_KEY) ?? 0 });
    };
    readWidths();
    recompute();
    const ro = new ResizeObserver(() => { readWidths(); recompute(); });
    ro.observe(bar);
    ro.observe(mid);
    // Each copy, not their zero-size box: a web font arriving resizes the copies only.
    for (const el of copies) ro.observe(el);
    return () => ro.disconnect();
  }, [barMounted, recompute]);

  // A failed read leaves the defaults showing and Customize off (an edit then would
  // overwrite the saved choice unseen). The query's observer lives as long as the
  // gallery, so each new selection is the moment to try again.
  useEffect(() => {
    if (barMounted && barChoiceFailed) void retryBarChoice();
  }, [barMounted, barChoiceFailed, retryBarChoice]);

  // A change to the choice (Customize, or another pane's) re-runs the fit at once.
  const shownKey = choice.shown.join(",");
  useLayoutEffect(() => { recompute(); }, [shownKey, recompute]);

  if (count === 0) return null;

  const onBar = choice.shown.slice(0, fit);
  const didntFit = choice.shown.slice(fit);
  const shownSet = new Set(choice.shown);
  const hidden = choice.order.filter((id) => !shownSet.has(id));
  const toMenu = (id: BarActionId): ContextMenuAction => {
    const a = actionDefs[id];
    return { label: BAR_ACTION_LABELS[id], icon: a.icon, onClick: a.onClick, disabled: a.disabled, title: a.title };
  };
  const inMore = didntFit.length + hidden.length;

  return (
    <>
      {/* Docked below the grid as the gallery's last row, never over it (review pass
          ruling 6): the floating bar it replaces covered the images at the bottom of
          the pane. One row that never wraps; what does not fit goes to More. */}
      <div
        ref={barRef}
        className={`flex items-center ${compact ? "gap-2 px-3" : "gap-3 px-4"} py-2`}
        style={{ position: "relative", flexShrink: 0, background: "var(--surface-1)", borderTop: "1px solid var(--line-2)" }}
        role="region"
        aria-label="Selection actions"
        onKeyDown={(e) => handleToolbarArrowKeys(e)}
      >
        {/* The count, Delete and × never shrink, and the middle box never gets narrower
            than More; in a narrow pane the dataset badges are what give way. */}
        <span className="text-sm font-medium text-accent-text whitespace-nowrap shrink-0">{count} selected</span>
          {!compact && datasetGroups.length > 0 && (
            <div className="flex items-center gap-1 overflow-hidden" style={{ maxWidth: 240, minWidth: 0, flex: "0 1 auto" }}>
              {datasetGroups.map(({ id, name, count: cnt, isCurrent }) => (
                <span
                  key={id}
                  className={`badge ${isCurrent ? "badge-solid" : "badge-warn"}`}
                  style={{ whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", minWidth: 0 }}
                  title={isCurrent ? name : `From a different dataset: ${name}`}
                >
                  {name}{datasetGroups.length > 1 || !isCurrent ? ` ×${cnt}` : ""}
                </span>
              ))}
            </div>
          )}
        <div className="w-px h-4 bg-line-2 shrink-0" />

        <div ref={midRef} className="flex items-center justify-center" style={{ flex: "1 1 0", minWidth: compact ? moreWidths.compact : moreWidths.full }}>
          {/* `left`, not a transform: a transform would become the containing block of
              any fixed-position menu inside. */}
          <div className="flex items-center gap-2" style={{ position: "relative", left: shift, flex: "0 0 auto" }}>
          {onBar.map((id) => {
            const a = actionDefs[id];
            return (
              <button key={id} className={BAR_BTN} onClick={a.onClick} disabled={a.disabled} title={a.title}>
                {a.icon} {BAR_ACTION_LABELS[id]}
              </button>
            );
          })}
          <MenuButton
            label={compact ? (inMore > 0 ? `⋯ ${inMore}` : "⋯") : inMore > 0 ? `More · ${inMore}` : "More"}
            triggerAriaLabel={inMore > 0 ? `More · ${inMore}` : "More"}
            className={BAR_BTN}
            placement="above"
            title="More actions, and Customize bar…"
            groups={[
              { heading: "Didn't fit", actions: didntFit.map(toMenu) },
              { heading: "More actions", actions: hidden.map(toMenu) },
              {
                actions: [{
                  label: "Customize bar…",
                  onClick: () => setShowCustomize(true),
                  disabled: !barChoiceLoaded,
                  title: barChoiceLoaded ? "Choose which actions show on the bar, and their order"
                    : barChoiceFailed ? "Couldn't load your saved bar, so the defaults are showing. Select again to retry."
                    : "Loading your saved bar…",
                }],
              },
            ]}
          />
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            className="btn-danger btn-sm inline-flex items-center gap-1.5"
            onClick={() => setShowDeleteConfirm(true)}
            aria-label="Delete"
            title={compact ? "Delete the selected images" : undefined}
          >
            <Trash2 size={14} />{!compact && " Delete"}
          </button>
          <button className="btn-ghost btn-sm p-1" onClick={clear} title="Clear selection" aria-label="Clear selection">
            <X size={14} />
          </button>
        </div>

        {/* The measuring copies: hidden from sight, pointer and assistive tech alike. A
            zero-width block, so the copies keep their natural widths without widening
            anything around them. */}
        <div
          ref={measureRef}
          aria-hidden="true"
          inert
          style={{ position: "absolute", left: 0, top: 0, width: 0, height: 0, overflow: "hidden", visibility: "hidden", pointerEvents: "none", whiteSpace: "nowrap" }}
        >
          {BAR_ACTIONS.map(({ id, label }) => (
            <span key={id} data-measure={id} className={BAR_BTN}>
              {actionDefs[id].icon} {label}
            </span>
          ))}
          <span data-measure={MORE_KEY} className={BAR_BTN}>
            {MORE_PROBE}
            <svg width="10" height="10" viewBox="0 0 16 16" />
          </span>
          <span data-measure={MORE_COMPACT_KEY} className={BAR_BTN}>
            {MORE_COMPACT_PROBE}
            <svg width="10" height="10" viewBox="0 0 16 16" />
          </span>
        </div>
      </div>

      {showCustomize && (
        <CustomizeBarDialog
          choice={choice}
          overflow={new Set(didntFit)}
          onChange={saveBarChoice}
          onReset={resetBarChoice}
          onClose={() => setShowCustomize(false)}
        />
      )}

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
            {localModels.map(m => {
              const isSelected = captionModel === m.id;
              const select = () => {
                setCaptionModel(m.id);
                setCaptionStyle((prev) => coerceStyleForModel(m.id, prev, captionModel));
                setCaptionProviderModel("");
              };
              return (
                <div
                  key={m.id}
                  role="button"
                  aria-pressed={isSelected}
                  tabIndex={0}
                  className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                    isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                  }`}
                  onClick={select}
                  onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                >
                  <div className="flex-1 min-w-0">
                    <div>{m.name}</div>
                    <div className="text-xs text-fg-dim">{m.description}</div>
                  </div>
                  <span className="text-xs text-fg-dim">{m.vram_mb / 1024}GB</span>
                  {m.loaded && <span className="badge-green">Loaded</span>}
                </div>
              );
            })}
            {ollamaModels.length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Ollama</p>
                {ollamaModels.map(m => {
                  const isSelected = captionModel === m.id;
                  const select = () => {
                    setCaptionModel(m.id);
                    setCaptionStyle((prev) => coerceStyleForModel(m.id, prev));
                    setCaptionProviderModel("");
                  };
                  return (
                    <div
                      key={m.id}
                      role="button"
                      aria-pressed={isSelected}
                      tabIndex={0}
                      className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                        isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                      }`}
                      onClick={select}
                      onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                    >
                      <div className="flex-1">{m.name}</div>
                      {m.size_mb > 0 && <span className="text-xs text-fg-dim">{(m.size_mb / 1024).toFixed(1)}GB</span>}
                    </div>
                  );
                })}
              </>
            )}
            {wd14Models.length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Tagger</p>
                {wd14Models.map(m => {
                  const isSelected = captionModel === m.id;
                  const select = () => {
                    setCaptionModel(m.id);
                    setCaptionStyle("tags");
                    setCaptionProviderModel("");
                  };
                  return (
                    <div
                      key={m.id}
                      role="button"
                      aria-pressed={isSelected}
                      tabIndex={0}
                      className={`flex items-center gap-3 p-2.5 rounded border cursor-pointer transition-colors text-sm ${
                        isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                      }`}
                      onClick={select}
                      onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                    >
                      <div className="flex-1 min-w-0">
                        <div>{m.name}</div>
                        <div className="text-xs text-fg-dim">{m.description}</div>
                      </div>
                      {m.ram_mb > 0 && <span className="text-xs text-fg-dim">{(m.ram_mb / 1024).toFixed(1)} GB</span>}
                    </div>
                  );
                })}
              </>
            )}
            {providers.filter(p => !p.is_remote).length > 0 && (
              <>
                <p className="text-xs text-fg-dim pt-1">Local Providers</p>
                {providers.filter(p => !p.is_remote).map(p => {
                  const baseId = `openai_compat:${p.id}`;
                  const isSelected = captionModel.startsWith(baseId);
                  const blocked = !p.sends_images;
                  const select = () => {
                    if (blocked) return;
                    setCaptionModel(baseId);
                    setCaptionStyle((prev) => coerceStyleForModel(baseId, prev, captionModel));
                    setCaptionProviderModel(p.default_model);
                  };
                  return (
                    <div key={p.id}>
                      <div
                        role="button"
                        aria-pressed={isSelected}
                        aria-disabled={blocked ? "true" : undefined}
                        tabIndex={0}
                        title={blocked ? "Send images is off for this provider. Enable it in Settings → LLM Providers." : undefined}
                        className={`flex items-center gap-3 p-2.5 rounded border transition-colors text-sm ${
                          blocked
                            ? "border-line-2 opacity-55 cursor-not-allowed"
                            : isSelected
                              ? "border-accent bg-accent/10 cursor-pointer"
                              : "border-line-2 hover:border-fg-dim cursor-pointer"
                        }`}
                        onClick={select}
                        onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                      >
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <span>{p.name}</span>
                            {blocked && (
                              <span className="badge text-[10px]" style={{ color: "var(--warn)" }}>
                                Send images off — enable in Settings
                              </span>
                            )}
                          </div>
                        </div>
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
                  const blocked = !p.sends_images;
                  const select = () => {
                    if (blocked) return;
                    setCaptionModel(baseId);
                    setCaptionStyle((prev) => coerceStyleForModel(baseId, prev, captionModel));
                    setCaptionProviderModel(p.default_model);
                  };
                  return (
                    <div key={p.id}>
                      <div
                        role="button"
                        aria-pressed={isSelected}
                        aria-disabled={blocked ? "true" : undefined}
                        tabIndex={0}
                        title={blocked ? "Send images is off for this provider. Enable it in Settings → LLM Providers." : undefined}
                        className={`flex items-center gap-3 p-2.5 rounded border transition-colors text-sm ${
                          blocked
                            ? "border-line-2 opacity-55 cursor-not-allowed"
                            : isSelected
                              ? "border-accent bg-accent/10 cursor-pointer"
                              : "border-line-2 hover:border-fg-dim cursor-pointer"
                        }`}
                        onClick={select}
                        onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                      >
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <span>{p.name}</span>
                            {blocked && (
                              <span className="badge text-[10px]" style={{ color: "var(--warn)" }}>
                                Send images off — enable in Settings
                              </span>
                            )}
                          </div>
                        </div>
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

                  {takesPrompt(captionModel) && (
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
                      <p className="text-xs text-fg-dim mt-1">
                        Used by JoyCaption, Ollama, and OpenAI-compatible models.
                      </p>
                    </div>
                  )}

                  <PromptPresetManager
                    currentModel={captionModel}
                    currentStyle={captionStyle}
                    currentPrompt={captionCustomPrompt}
                    onLoad={(p) => {
                      setCaptionModel(p.model);
                      setCaptionStyle(coerceStyleForModel(p.model, p.style));
                      setCaptionCustomPrompt(p.prompt);
                    }}
                  />

                  <ResolutionPicker
                    targetWidth={captionTargetWidth}
                    targetHeight={captionTargetHeight}
                    onChange={(w, h) => { setCaptionTargetWidth(w); setCaptionTargetHeight(h); }}
                    maxImagePx={captionMaxImagePx}
                    capSourceLabel={captionCapSourceLabel}
                  />
                </>
              )}

              <DelimiterControls
                mode={captionDelimiterMode}
                delimiterParts={captionDelimiterParts}
                onChange={(m, parts) => { setCaptionDelimiterMode(m); setCaptionDelimiterParts(parts); }}
              />

              {captionModel.startsWith("openai_compat:") && (
                <div className="space-y-2 border-t border-line pt-2">
                  <div className="flex items-center gap-2">
                    <label htmlFor="toolbar-caption-temp" className="text-xs text-fg-mute">Temperature</label>
                    <input
                      id="toolbar-caption-temp"
                      type="number"
                      className="input text-xs"
                      style={{ width: 96, height: 26, padding: "0 6px" }}
                      min={0}
                      max={2}
                      step="any"
                      placeholder="Default"
                      value={captionTemperature}
                      onChange={(e) => setCaptionTemperature(e.target.value)}
                    />
                    <span className="text-[11px] text-fg-dim">0–2</span>
                  </div>
                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <input
                      type="checkbox"
                      checked={captionDisableThinking}
                      onChange={(e) => setCaptionDisableThinking(e.target.checked)}
                    />
                    <span>Disable thinking</span>
                  </label>
                </div>
              )}

              {(() => {
                const postFlags = [
                  { label: "Strip refusal phrases", val: captionStripRefusals, set: setCaptionStripRefusals },
                  { label: "Strip thinking blocks", val: captionStripThinking, set: setCaptionStripThinking },
                  { label: "Normalize underscores in prose", val: captionStripUnderscores, set: setCaptionStripUnderscores },
                  { label: "Strip hedging phrases", val: captionStripHedges, set: setCaptionStripHedges },
                  { label: "Merge redundant tags", val: captionDedupeTags, set: setCaptionDedupeTags },
                  { label: "Save .txt.bak backup", val: captionSaveBackup, set: setCaptionSaveBackup },
                ];
                const activeCount = postFlags.filter((f) => f.val).length;
                return (
                  <div className="border-t border-line pt-2">
                    <button
                      type="button"
                      data-testid="toolbar-caption-post-toggle"
                      aria-expanded={showCaptionPost}
                      className="flex items-center justify-between w-full text-xs font-medium text-fg-mute hover:text-fg transition-colors"
                      onClick={() => setShowCaptionPost((v) => !v)}
                    >
                      <span>Post-processing ({activeCount}/{postFlags.length})</span>
                      {showCaptionPost ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                    </button>
                    {showCaptionPost && (
                      <div className="mt-2 space-y-1.5">
                        {postFlags.map((f) => (
                          <label key={f.label} className="flex items-center gap-2 text-xs cursor-pointer">
                            <input
                              type="checkbox"
                              checked={f.val}
                              onChange={(e) => f.set(e.target.checked)}
                            />
                            <span>{f.label}</span>
                          </label>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })()}
            </>
          )}

          {captionSendImagesBlocked && (
            <p className="text-xs text-warn" data-testid="toolbar-caption-send-images-warning">
              “{captionSelectedProvider?.name}” has Send images turned off. Turn on Allow sending images to this provider in Settings → LLM Providers to caption with it.
            </p>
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
              disabled={!captionModel || captionBlocked || captionSendImagesBlocked || captionMutation.isPending}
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
                    <HelpTip label="About style similarity modes" title="Style similarity modes">
                      {STYLE_MODE_TIP}
                    </HelpTip>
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
                    <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 6 }}>
                      DINOv2 layer
                      <HelpTip label="How to pick a DINOv2 layer" title="Choosing a DINOv2 layer">
                        {DINO_LAYER_TIP}
                      </HelpTip>
                    </div>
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
                      <option value="final">Final embedding — normalized standard output</option>
                      <option value="all">{embeddingType === "combined" ? "All layers — Score CLIP + each DINOv2 layer individually" : "All layers — Score each layer individually"}</option>
                    </select>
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

      {/* Bulk attributes modal */}
      {showAttributes && datasetAxes.length > 0 && (
        <AttributesBulkModal
          datasetId={datasetId}
          imageIds={ownIds}
          axes={datasetAxes}
          onClose={() => setShowAttributes(false)}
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
      {showContentExamples && ownIds.length > 0 && (
        <AddToContentGroupModal
          datasetId={datasetId}
          imageIds={ownIds}
          overlayClassName={TOOLBAR_OVERLAY}
          onClose={() => setShowContentExamples(false)}
          onGrouped={onContentGrouped}
        />
      )}
    </>
  );
}
