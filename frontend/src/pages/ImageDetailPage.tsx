import { useState, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { usePaneDatasetId, usePaneImageId } from "../hooks/usePaneDatasetId";
import { usePaneNavigate } from "../hooks/usePaneNavigate";
import { usePaneContext } from "../contexts/PaneContext";
import { currentPaneView, usePaneStore } from "../store/paneStore";
import { matchPath } from "react-router";
import { useUiPrefsStore } from "../store/uiPrefsStore";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronLeft, ChevronRight, Save, Crop, AlertTriangle, Copy, Sparkles, ChevronDown, ChevronUp, Type, Eye, EyeOff, ScanSearch, Pencil, Maximize2, Palette, CheckSquare, Square, Crosshair, Combine, Focus, BoxSelect, Eraser, RotateCcw, SquareSplitHorizontal, MessageSquarePlus } from "lucide-react";
import ReactCrop, { type PercentCrop } from "react-image-crop";
import "react-image-crop/dist/ReactCrop.css";
import toast from "react-hot-toast";
import { apiErrorDetail, isNotFound } from "../utils/apiError";
import { imagesApi } from "../api/images";
import { datasetsApi } from "../api/datasets";
import { DEFAULT_CAPTION_TOKEN_LIMIT } from "../components/datasets/goalDraft";
import { videosApi } from "../api/videos";
import { captionsApi } from "../api/captions";
import { formatDuration } from "../utils/duration";
import { tagConsolidationApi } from "../api/tagConsolidation";
import { captioningApi, type DelimiterMode } from "../api/captioning";
import { CAPTIONING_WORKFLOW_PATH, appDataApi } from "../api/appData";
import { serverWritesSettled } from "../utils/serverWriter";
import { settingsApi } from "../api/settings";
import { CAPTIONING_WORKFLOW_DEFAULTS } from "../constants/captioningWorkflow";
import DelimiterControls from "../components/caption/DelimiterControls";
import { detectionApi } from "../api/detection";
import { upscalingApi, upscaleModelLabel } from "../api/upscaling";
import { lutApi } from "../api/lut";
import { jobsApi } from "../api/jobs";
import { useJobStore } from "../store/jobStore";
import { useSelectionStore } from "../store/selectionStore";
import { useOpenBeside } from "../hooks/useOpenBeside";
import { useOpenChatBeside } from "../hooks/useOpenChatBeside";
import { MAX_ATTACHED, useChatStore } from "../store/chatStore";
import { compareUrl, compareView, COMPARE_MAX } from "../utils/compare";
import MenuButton from "../components/common/MenuButton";
import HelpTip from "../components/common/HelpTip";
import PageGuide from "../components/common/PageGuide";
import QualityFlagIcon from "../components/common/QualityFlagIcon";
import type { ContextMenuAction } from "../components/common/ContextMenu";
import PromptPresetManager from "../components/caption/PromptPresetManager";
import ResolutionPicker from "../components/caption/ResolutionPicker";
import GenerationMetadata from "../components/image/GenerationMetadata";
import LabelsPanel from "../components/image/LabelsPanel";
import AttributesPanel from "../components/image/AttributesPanel";
import ProvenancePanel from "../components/image/ProvenancePanel";
import OtherCaptionsPanel from "../components/caption/OtherCaptionsPanel";
import CaptionCheckLine from "../components/caption/CaptionCheckLine";
import CaptionCheckButton from "../components/caption/CaptionCheckButton";
import CheckTagsPanel from "../components/caption/CheckTagsPanel";
import SynonymCard from "../components/caption/SynonymCard";
import { looksLikeTags } from "../utils/captionTags";
import { selectedWord, type WordSpan } from "../utils/captionWords";
import { keepScroll } from "../utils/keepScroll";
import StyleMatchPanel from "../components/image/StyleMatchPanel";
import ConfirmDialog from "../components/common/ConfirmDialog";
import ModalShell from "../components/common/ModalShell";
import ModelPicker from "../components/providers/ModelPicker";
import { STYLE_LABELS, coerceStyleForModel, modelType } from "../constants/captionStyles";
import { buildFixPrompt, captionBackend, captionModelIds, takesPrompt } from "../constants/captionModels";
import { DINO_LAYER_LABELS } from "../constants/dinoLabels";
import { ASPECT_PRESETS } from "../constants/aspectRatios";
import { DETECTION_MODELS, detectionModelFamily } from "../constants/detectionModels";
import CropToDetectionForm from "../components/crop/CropToDetectionForm";
import InpaintForm from "../components/inpaint/InpaintForm";
import ReextractFramesModal from "../components/video/ReextractFramesModal";
import DetectionsPanel from "../components/detection/DetectionsPanel";
import { detectionCropPrefill, type CropArea } from "../utils/detectionCrop";
import { percentToPixels, pixelsToPercent, reshapeToAspect, seedCrop } from "../utils/cropRect";
import NumberField from "../components/common/NumberField";
import { invalidateDetectionQueries } from "../utils/detectionQueries";
import type { CaptionData, Detection, ImageDetail } from "../types";
import { injectNavId, navIdsParams, navPageParams, readNavContext, removeNavId, serverPageContext, writeNavContext, type GalleryNavContext } from "../utils/galleryNav";
import { hasOpenModal, isInOverlay, isSelfActivationKey, isTextEntryTarget } from "../utils/keyboard";
import { useAssignImageLabels, useLabels } from "../hooks/useLabels";
import { useTokenCount } from "../utils/tokenCount";
import { imagesCountKey, invalidateDatasetContentScope, similarCaptionsScope } from "../constants/queryKeys";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import type { ImageFilterParams } from "../api/images";
import { useStyleDistribution } from "../hooks/useStyleDistribution";
import { labelColor } from "../constants/detectionColors";


function resolveModelId(base: string, providerModel: string): string {
  if (base.startsWith("openai_compat:") && providerModel) return `${base}:${providerModel}`;
  return base;
}

function parseOptionalTemp(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = parseFloat(trimmed);
  return Number.isFinite(n) ? Math.min(2, Math.max(0, n)) : null;
}


function formatSize(bytes: number | null) {
  if (!bytes) return "—";
  return bytes < 1_048_576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1_048_576).toFixed(1)} MB`;
}

/** The twelve per-layer DINOv2 cosines, on a **fixed 0–1 axis**.
 *
 *  It used to normalise each bar to the largest score *within the image*, so one
 *  bar always read 100% however poor the match — and since the low layers compress
 *  every image into a narrow band, the panel rendered twelve near-full bars for a
 *  picture that matched nothing. A fixed axis with stated end labels is the fix:
 *  the bar lengths now mean the same thing here as they do in the next image.
 *
 *  **No layer is dimmed.** An earlier version greyed out everything below layer 10
 *  on the strength of one reference set's compression, which turned out to be a
 *  property of that measurement rather than of the layers: the wider sweep in
 *  `backend/scripts/style_gate_report.md` found the middle of the stack separates
 *  *best*, and a mid layer is now what the app scores on. Dimming it would have
 *  the panel arguing against its own default.
 *
 *  `storedLayer` is which layer the dataset's run put in `style_similarity_score`,
 *  read from the run descriptor rather than hardcoded — an old row's headline
 *  genuinely was layer 12, so falling back to the current default would lie about
 *  it. Null (no descriptor, or a run scored off the final embedding) renders no
 *  badge at all, matching `StyleMatchPanel`'s "run details were not recorded".
 */
function DinoLayerBreakdown({ scores, storedLayer }: { scores: Record<string, number>; storedLayer: number | null }) {
  const [open, setOpen] = useState(true);
  const layers = Array.from({ length: 12 }, (_, i) => String(i + 1))
    .filter((k) => scores[k] !== undefined);

  return (
    <div style={{ marginTop: 10, borderTop: "1px solid var(--line)", paddingTop: 8 }}>
      <button
        className="icon-btn"
        style={{ display: "flex", alignItems: "center", gap: 6, width: "100%", justifyContent: "space-between", padding: "2px 0", background: "none", border: "none" }}
        onClick={() => setOpen((v) => !v)}
      >
        <span style={{ fontSize: 11, fontWeight: 600, color: "var(--fg-mute)", textTransform: "uppercase", letterSpacing: "0.05em" }}>
          DINOv2 layer breakdown
        </span>
        {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
      </button>
      {open && (
        <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 4 }}>
          {layers.map((k) => {
            const score = scores[k];
            // Fixed axis, not `score / maxScore`: a bar's length is the cosine
            // itself, comparable across images and across layers.
            const pct = Math.max(0, Math.min(1, score)) * 100;
            const label = DINO_LAYER_LABELS[k] ?? `Layer ${k}`;
            const stored = storedLayer != null && Number(k) === storedLayer;
            return (
              <div key={k} style={{ display: "grid", gridTemplateColumns: "20px 1fr auto", alignItems: "center", gap: 6 }}>
                <span style={{ fontSize: 10, color: "var(--fg)", textAlign: "right", fontFamily: "monospace" }}>{k}</span>
                <div style={{ position: "relative", height: 14, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden" }} title={label}>
                  <div style={{ position: "absolute", inset: "0 auto 0 0", width: `${pct}%`, background: "var(--accent)", borderRadius: 3, transition: "width .3s" }} />
                  <span style={{ position: "absolute", left: 4, top: 0, lineHeight: "14px", fontSize: 9, color: "var(--fg)", whiteSpace: "nowrap", overflow: "hidden", maxWidth: "calc(100% - 8px)" }}>
                    {label}
                    {stored && (
                      <span
                        style={{ marginLeft: 6, fontSize: 8, letterSpacing: "0.06em", textTransform: "uppercase", color: "var(--fg-dim)" }}
                        title={`Layer ${storedLayer} is the stored style score shown across the app.`}
                      >
                        stored
                      </span>
                    )}
                  </span>
                </div>
                <span style={{ fontSize: 10, color: "var(--fg)", fontFamily: "monospace", minWidth: 32, textAlign: "right" }}>
                  {(score * 100).toFixed(0)}%
                </span>
              </div>
            );
          })}
          <div style={{ display: "grid", gridTemplateColumns: "20px 1fr auto", gap: 6, fontSize: 9, color: "var(--fg-dim)", fontFamily: "monospace" }}>
            <span />
            <span style={{ display: "flex", justifyContent: "space-between" }}><span>0</span><span>1.0</span></span>
            <span style={{ minWidth: 32 }} />
          </div>
          <p style={{ fontSize: 10, color: "var(--fg-dim)", margin: "4px 0 0", lineHeight: 1.4 }}>
            Fixed 0–1 scale. Middle layers (5–7) separate styles best.
            <HelpTip label="How to read per-layer bars" title="Reading per-layer scores">
              Low layers score high on almost every image, so raw bar height does not tell you
              which layer is best. Middle layers separate visual style best, while deeper layers
              lean toward subject and framing.
            </HelpTip>
          </p>
        </div>
      )}
    </div>
  );
}

/** The jobs that add or remove `Image` rows in a dataset — the only ones whose
 *  progress can make the detail view's stored nav context describe a page that no
 *  longer exists on the server. A tick from one of these re-derives the context, so
 *  ← / → and the counter track the dataset while the job runs.
 *
 *  `video_extract` belongs here for its *deletes* as much as its writes (replace
 *  mode removes the previous frames first), and the two versioning jobs swap the
 *  row set wholesale.
 *
 *  The exclusions are deliberate — do not "complete" this set:
 *
 *  - `video_reextract` rewrites frames **in place**: every row keeps its identity,
 *    so the stored page is still correct.
 *  - `crop_upscale` / `batch_upscale` / `batch_lut` / `crop_to_detection` and the
 *    batch crop/resize jobs *do* add rows — but this page owns those paths through
 *    `injectNavId`, which splices the new id in beside its parent and walks the user
 *    onto it. A refresh would silently undo that, which is why `injectNavId` marks
 *    the context `injected` and the refresher bails on it (see `refreshNavContext`).
 *  - `caption` / `quality_score` change no row's existence, and under a
 *    `captioned: false` (or score) filter a refresh would evict the user's own open
 *    image from its own result set on every tick.
 */
const NAV_REFRESH_JOB_TYPES = new Set([
  "comfy_generate",
  "video_extract",
  "import",
  "rescan",
  "restore_snapshot",
  "checkout_branch",
]);

/** How many times `refreshNavContext` will re-run for events that arrived while it
 *  was in flight. A cap rather than a `while`, so a pathological emit rate cannot
 *  hold one invocation open indefinitely; the loop already exits early on the first
 *  pass that nothing landed during, which is the normal case. */
const MAX_NAV_REFRESH_PASSES = 4;

/** Patch the page GalleryPage will restore to, so "Back" returns to the page the
 *  arrows actually ended on. Called from both places that move the nav context
 *  across a page boundary: `goTo` crossing a boundary, and the delete that empties
 *  the last page.
 *
 *  It spreads the stored blob and overwrites two fields, so a filter GalleryPage
 *  persists needs no edit here — it rides through untouched, and the patched page
 *  number is a page of the same filtered list the arrows were walking. An
 *  *un*persisted filter is what breaks that: the page would be restored against a
 *  wider list than it was computed on. So the fix for one is to persist it in
 *  GalleryPage, never to special-case the patch here — skipping it just swaps one
 *  wrong page for another.
 *
 *  It writes GalleryPage's key, not `gallery-nav`, so it stays here rather than in
 *  `utils/galleryNav.ts`. */
function syncGalleryStatePage(datasetId: string, page: number) {
  try {
    const raw = localStorage.getItem(`gallery-state-${datasetId}`);
    if (raw) {
      const state = JSON.parse(raw);
      localStorage.setItem(`gallery-state-${datasetId}`, JSON.stringify({ ...state, page, scrollTop: 0 }));
    }
  } catch {}
}

/** What a finished upscale or LUT job did to the one image this page sent it.
 *  Both jobs catch a per-image failure and still end `completed` (PM-023), so
 *  the status alone would toast success over an image that was never touched.
 *  `null` when the job cannot be read, and the caller falls back to the status. */
async function fetchEditOutcome(
  jobId: string,
): Promise<{
  processed: number; failed: number; skipped: number; missing: number; summary: string | null;
} | null> {
  try {
    const r = (await jobsApi.get(jobId)).result_data ?? {};
    return {
      processed: Number(r.processed ?? 0),
      failed: Number(r.failed ?? 0),
      skipped: Number(r.skipped ?? 0),
      missing: Number(r.missing ?? 0),
      summary: typeof r.failure_summary === "string" ? r.failure_summary : null,
    };
  } catch {
    return null;
  }
}

/** The image the user has asked for *now*. A navigation renders as a React
 *  transition, so this render's `imageId` can lag the click for as long as the
 *  next render is held up, and an edit outcome landing in that gap would read the
 *  old one and drag the user back. The URL, or the pane store, moves at the click. */
function intendedImageId(paneId: string | undefined): string | undefined {
  if (paneId) return currentPaneView(paneId)?.imageId;
  return matchPath("/datasets/:datasetId/image/:imageId", window.location.pathname)?.params.imageId;
}

/** Why a one-image upscale or LUT that failed nothing still processed nothing.
 *  `missing` is a row deleted between enqueue and run; the rest of `skipped` is
 *  the replace-mode name collision, which copy mode never has. */
function nothingDoneReason(outcome: { skipped: number; missing: number }): string {
  if (outcome.missing > 0) return "the image was deleted before the job ran";
  if (outcome.skipped > 0) return "a file with the new name already exists";
  return "nothing was changed";
}

export default function ImageDetailPage() {
  const datasetId = usePaneDatasetId();
  const imageId = usePaneImageId();
  const { go: paneGo, back: paneBack } = usePaneNavigate();
  const openBeside = useOpenBeside();
  const openChatBeside = useOpenChatBeside();
  const attachToChat = useChatStore((s) => s.attach);
  const qc = useQueryClient();
  const paneCtx = usePaneContext();
  const activePaneId = usePaneStore((s) => s.activePaneId);
  const isImageSelected = useSelectionStore((s) => (imageId ? s.isSelected(imageId) : false));
  const toggle = useSelectionStore((s) => s.toggle);

  const captionRef = useRef<HTMLTextAreaElement>(null);
  const captionWidthRef = useRef(0);
  const [captionDragActive, setCaptionDragActive] = useState(false);
  const [cropMode, setCropMode] = useState(false);
  const [cropReplace, setCropReplace] = useState(false);
  // The crop box, in percent of the image so it keeps its place when the pane
  // resizes. The pixel rect sent to the server is derived from it and the image's
  // natural size, read in the crop `<img>`'s onLoad (EXIF orientation applied by
  // the browser, the same frame the backend crops in after `exif_transpose`).
  // The size carries the image it was read from: after an arrow-key move the
  // old size must not turn the box into a rect for the new image. Tagging it,
  // rather than clearing it in the [imageId] effect, cannot race a cached
  // image's load event that lands before that effect runs.
  const [cropPct, setCropPct] = useState<PercentCrop | undefined>(undefined);
  const [cropNaturalFor, setCropNatural] = useState<{ w: number; h: number; imageId?: string } | null>(null);
  const cropNatural = cropNaturalFor && cropNaturalFor.imageId === imageId ? cropNaturalFor : null;
  const [aspect, setAspect] = useState<number | undefined>(undefined);
  const croppedArea = cropPct && cropNatural ? percentToPixels(cropPct, cropNatural.w, cropNatural.h) : null;
  const [outputWidth, setOutputWidth] = useState("");
  const [outputHeight, setOutputHeight] = useState("");
  // Crop + upscale (atomic)
  const [cropUpscaleModel, setCropUpscaleModel] = useState("");
  const [cropUpscaleTargetW, setCropUpscaleTargetW] = useState("");
  const [cropUpscaleTargetH, setCropUpscaleTargetH] = useState("");
  const [cropUpscaleJobId, setCropUpscaleJobId] = useState<string | null>(null);
  // Standalone upscale mode
  const [upscaleMode, setUpscaleMode] = useState(false);
  const [upscaleModel, setUpscaleModel] = useState("");
  const [upscaleReplace, setUpscaleReplace] = useState(false);
  const [upscaleTargetW, setUpscaleTargetW] = useState("");
  const [upscaleTargetH, setUpscaleTargetH] = useState("");
  const [upscaleJobId, setUpscaleJobId] = useState<string | null>(null);
  // LUT mode
  const [lutMode, setLutMode] = useState(false);
  const [lutPath, setLutPath] = useState("");
  const [lutIntensity, setLutIntensity] = useState(100);
  const [lutReplace, setLutReplace] = useState(false);
  const [lutJobId, setLutJobId] = useState<string | null>(null);
  // A generation per tool, bumped when a run starts and when the page moves to
  // another image; `*RunRef` holds the generation and the image the in-flight
  // job started in. The job id is cleared before `fetchEditOutcome` returns, so
  // by then a second run or another image may own the page: a stale outcome
  // still toasts, but must not close the tool or navigate. The image is checked
  // against `intendedImageId` too, because a navigation's render can still be
  // pending when the outcome lands, with this generation not yet bumped.
  const upscaleGenRef = useRef(0);
  const upscaleRunRef = useRef<{ gen: number; imageId?: string }>({ gen: 0 });
  const lutGenRef = useRef(0);
  const lutRunRef = useRef<{ gen: number; imageId?: string }>({ gen: 0 });

  const owNum = parseInt(outputWidth);
  const ohNum = parseInt(outputHeight);
  const effectiveAspect = (owNum > 0 && ohNum > 0) ? owNum / ohNum : aspect;

  // Detection state
  const [overlayVisible, setOverlayVisible] = useState(true);
  const [hiddenLabels, setHiddenLabels] = useState<Set<string>>(new Set());
  const [showDetectModal, setShowDetectModal] = useState(false);
  const [showCropDetect, setShowCropDetect] = useState(false);
  const [showInpaint, setShowInpaint] = useState(false);
  const [showReextract, setShowReextract] = useState(false);
  // Set by CropToDetectionForm / InpaintForm while watching a running job so
  // Escape respects the same cancel lock as their disabled Cancel button.
  const [jobFormRunning, setJobFormRunning] = useState(false);
  const [detectModel, setDetectModel] = useState("florence2_large");
  const [detectTask, setDetectTask] = useState("<OD>");
  const [detectPrompt, setDetectPrompt] = useState("");
  const [detectOverwrite, setDetectOverwrite] = useState(true);
  const [detectJobIds, setDetectJobIds] = useState<string[]>([]);
  const [detectMinProb, setDetectMinProb] = useState(0.5);
  const [samPoints, setSamPoints] = useState<{x: number; y: number; label: number}[]>([]);
  const [samPointMode, setSamPointMode] = useState(false);
  // Manual bbox drawing + mask refine
  const [drawMode, setDrawMode] = useState(false);
  const [drawRect, setDrawRect] = useState<{x1: number; y1: number; x2: number; y2: number} | null>(null);
  const drawStart = useRef<{x: number; y: number} | null>(null);
  const [pendingBox, setPendingBox] = useState<{x1: number; y1: number; x2: number; y2: number} | null>(null);
  const [manualLabel, setManualLabel] = useState("");
  const [manualRefineSam, setManualRefineSam] = useState(false);
  const [manualJobId, setManualJobId] = useState<string | null>(null);
  const [refineTarget, setRefineTarget] = useState<Detection | null>(null);
  const [refineJobId, setRefineJobId] = useState<string | null>(null);
  // A Crop from Detections prefill waiting for the crop `<img>` to load, which
  // is when the natural size it needs is known. Once the size is known the
  // prefill is applied straight to `cropPct` instead, so clicking it again with
  // the tool already open still lands (that `<img>` does not reload).
  const [cropPending, setCropPending] = useState<PercentCrop | null>(null);

  // AI captioning state
  const [showAi, setShowAi] = useState(false);
  const [aiModel, setAiModel] = useState("");
  const [aiStyle, setAiStyle] = useState("detailed");
  const [aiCustomPrompt, setAiCustomPrompt] = useState("");
  const [aiTargetWidth, setAiTargetWidth] = useState<number | null>(null);
  const [aiTargetHeight, setAiTargetHeight] = useState<number | null>(null);
  // The image the job captions travels with it: the user can arrow away while it
  // runs, and the completion effect must refresh *that* image, not the one on screen.
  // `undoText` is set by Fix mode only: the caption the fix replaced, offered back by
  // "Undo fix" once the job lands (as `fixUndo`, keyed to the same image).
  const [aiJob, setAiJob] = useState<
    { jobId: string; imageId: string; datasetId: string; undoText?: string } | null
  >(null);
  // "generate" writes a fresh caption; "fix" sends the current one plus `fixNote` (#105).
  const [aiMode, setAiMode] = useState<"generate" | "fix">("generate");
  const [fixNote, setFixNote] = useState("");
  const [fixUndo, setFixUndo] = useState<{ imageId: string; text: string } | null>(null);
  const [aiProviderModel, setAiProviderModel] = useState("");
  const [aiWd14Threshold, setAiWd14Threshold] = useState(0.35);
  const [aiDelimiterMode, setAiDelimiterMode] = useState<DelimiterMode>("overwrite");
  const [aiDelimiterParts, setAiDelimiterParts] = useState<string[]>([",", " "]);
  const [aiStripRefusals, setAiStripRefusals] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripRefusals);
  const [aiStripThinking, setAiStripThinking] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripThinking);
  const [aiStripUnderscores, setAiStripUnderscores] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripUnderscores);
  const [aiStripHedges, setAiStripHedges] = useState(CAPTIONING_WORKFLOW_DEFAULTS.stripHedges);
  const [aiDedupeTags, setAiDedupeTags] = useState(CAPTIONING_WORKFLOW_DEFAULTS.dedupeTags);
  const [aiSaveBackup, setAiSaveBackup] = useState(false);
  const [aiTemperature, setAiTemperature] = useState("");
  const [aiDisableThinking, setAiDisableThinking] = useState(false);
  const [showAiPost, setShowAiPost] = useState(false);
  const aiWorkflowSeededRef = useRef(false);

  const [renameMode, setRenameMode] = useState(false);
  const [renameStem, setRenameStem] = useState("");
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [labelsOpen, setLabelsOpen] = useState(true);
  const [attributesOpen, setAttributesOpen] = useState(true);

  // ---- Live nav refresh ----------------------------------------------------
  // Bumped by `refreshNavContext` below, and read by the `navCtx` memo as its
  // second cache-buster: the refresher writes sessionStorage, which React cannot
  // see, so without this the arrows and the counter keep the mounted snapshot.
  const [navRefreshSeq, setNavRefreshSeq] = useState(0);
  // Re-entrancy guard plus bounded trailing re-runs — a job emitting faster than the
  // round trip must not stack refreshes, but must not lose the last one either.
  const navRefreshInFlight = useRef(false);
  const navRefreshPending = useRef(false);
  // High-water `done` per watched job, and the jobs whose terminal event has been
  // consumed. `done` is not monotone (`video_extract` pins it at 0 through its
  // replacing/detecting phases) and `comfy_generate` emits it twice per row — the
  // strict `>` compare below collapses the pair to the closing emit, which is the
  // one that lands after the rows are committed.
  const navJobDoneRef = useRef<Map<string, number>>(new Map());
  const navJobTerminalRef = useRef<Set<string>>(new Set());

  // Navigation context written by GalleryPage — re-read whenever imageId changes (we may have
  // updated sessionStorage just before navigating, so the fresh read gets the new page's data),
  // and whenever the live refresher has rewritten it (`navRefreshSeq`).
  const navCtx = useMemo(
    () => (datasetId ? readNavContext(datasetId) : null),
    [datasetId, imageId, navRefreshSeq] // eslint-disable-line react-hooks/exhaustive-deps
  );

  const currentIndex = navCtx ? navCtx.ids.indexOf(imageId ?? "") : -1;
  // "at end" means last slot of a full page — there may be a next page. The page
  // size comes from the context, not from `getGalleryPageSize()`: the gallery
  // captures it once at mount, so re-reading the setting here made the two
  // disagree when it was changed mid-session.
  //
  // Strict equality, not `>=`: `injectNavId` grows `ids` to `limit + 1` after a
  // crop/upscale/LUT, which disables Next until the user goes back to the gallery.
  // That is deliberate — creating an image shifts server-side paging by one, so a
  // relaxed test would land on a duplicate. It cuts the other way too: a list left
  // one *short* never satisfies this test either, which is why the delete below
  // re-fetches the page instead of splicing the id out.
  const atEnd = !!navCtx && currentIndex === navCtx.ids.length - 1 && navCtx.ids.length === navCtx.limit;
  const atStart = currentIndex === 0 && !!navCtx && navCtx.page > 1;

  // Both boundary queries replay the grid's *whole* filter set, so ← / → cannot
  // step out of the folder (or the search, quality, score, detection, license or
  // frame-lineage filter) the gallery was showing. `dataset_id` sits after the
  // spread: the URL's dataset always wins over a stale stored one.
  //
  // The keys carry `filters` and `limit` for the same reason. TanStack's `hashKey`
  // sorts plain-object keys and drops `undefined` props — the same props axios
  // omits from the query string — so the hash and the request agree by
  // construction, and an object rebuilt by `JSON.parse` hashes like the memo did.
  const { data: nextPageData, isLoading: nextPageLoading } = useQuery({
    queryKey: ["gallery-nav", datasetId, navCtx?.page, navCtx?.limit, navCtx?.sort, navCtx?.order, navCtx?.filters, "next"],
    queryFn: () => imagesApi.list(navPageParams(datasetId!, navCtx!, navCtx!.page + 1)),
    enabled: atEnd,
    staleTime: 60_000,
  });

  const { data: prevPageData, isLoading: prevPageLoading } = useQuery({
    queryKey: ["gallery-nav", datasetId, navCtx?.page, navCtx?.limit, navCtx?.sort, navCtx?.order, navCtx?.filters, "prev"],
    queryFn: () => imagesApi.list(navPageParams(datasetId!, navCtx!, navCtx!.page - 1)),
    enabled: atStart,
    staleTime: 60_000,
  });

  const prevId =
    currentIndex > 0 ? navCtx!.ids[currentIndex - 1]
    : atStart && prevPageData?.length ? prevPageData[prevPageData.length - 1].id
    : null;

  const nextId =
    navCtx && currentIndex >= 0 && currentIndex < navCtx.ids.length - 1 ? navCtx.ids[currentIndex + 1]
    : atEnd && nextPageData?.length ? nextPageData[0].id
    : null;

  const goTo = useCallback((id: string) => {
    // When crossing a page boundary, update the nav context so subsequent navigation
    // continues through the new page, and sync the gallery's saved page so Back lands correctly.
    if (navCtx && datasetId) {
      let newCtx: GalleryNavContext | null = null;
      if (atEnd && id === nextId && nextPageData?.length) {
        newCtx = serverPageContext(navCtx, nextPageData.map((i) => i.id), navCtx.page + 1);
      } else if (atStart && id === prevId && prevPageData?.length) {
        newCtx = serverPageContext(navCtx, prevPageData.map((i) => i.id), navCtx.page - 1);
      }
      if (newCtx) {
        writeNavContext(datasetId, newCtx);
        syncGalleryStatePage(datasetId, newCtx.page);
      }
    }
    paneGo(`/datasets/${datasetId}/image/${id}`, { page: "image-detail", datasetId: datasetId ?? "", imageId: id }, { replace: true });
  }, [navCtx, datasetId, atEnd, atStart, nextId, prevId, nextPageData, prevPageData, paneGo]);

  // The header's Compare menu. *With selection* puts this image first, then the
  // app-wide selection in pick order, which may span datasets as the gallery's own
  // Compare button allows. *With neighbours* is the arrow keys' order, page
  // boundaries included; while an edge page is still loading it waits rather than
  // open two images where there will be three. A failed edge query stops loading,
  // so the two in hand still compare.
  //
  // Only the selection's *count* is subscribed: the id list is read from the store
  // on click, so a toggle elsewhere (the other pane's gallery) does not re-render
  // this page.
  const selectionCount = useSelectionStore((s) => s.count);
  const otherSelected = selectionCount - (isImageSelected ? 1 : 0);
  const withSelectionIds = () => {
    const ids = [...useSelectionStore.getState().selectedIds].filter((id) => id !== imageId);
    return imageId ? [imageId, ...ids] : ids;
  };
  const neighbourIds = [prevId, imageId ?? null, nextId].filter((id): id is string => !!id);
  const neighboursLoading = (atEnd && nextPageLoading) || (atStart && prevPageLoading);
  const openCompare = (ids: string[]) => {
    openBeside(compareUrl(ids), compareView(ids));
    // In split view this page stays mounted, and MenuButton hands focus back to
    // its trigger after the entry runs; a Space aimed at the new Compare pane
    // would then press the trigger and reopen the menu here. Blur once that has
    // happened: a microtask runs after the whole click handler.
    if (paneCtx) queueMicrotask(() => (document.activeElement as HTMLElement | null)?.blur());
  };
  const compareActions: ContextMenuAction[] = [
    {
      label: otherSelected > 0 ? `With selection (${otherSelected})` : "With selection",
      onClick: () => openCompare(withSelectionIds()),
      disabled: otherSelected < 1 || otherSelected + 1 > COMPARE_MAX,
      title: otherSelected < 1 ? "Select other images in the gallery first"
        : otherSelected + 1 > COMPARE_MAX ? `Compare takes up to ${COMPARE_MAX} images, this one included`
        : "This image beside the selected ones",
    },
    {
      label: "With neighbours",
      onClick: () => openCompare(neighbourIds),
      disabled: neighbourIds.length < 2 || neighboursLoading,
      title: neighboursLoading ? `Loading the ${atStart && prevPageLoading ? "previous" : "next"} page…`
        : neighbourIds.length < 2
          ? (navCtx && currentIndex >= 0 ? "No other image in the gallery's current view"
            : "Open this image from the gallery to compare it with the ones beside it")
        : "The previous image, this one and the next, in the arrow keys' order",
    },
  ];

  // The wake-up signal for the refresher: a *scalar* over the watched jobs only.
  // `jobStore.updateJob` builds a new Map on every SSE event app-wide, so selecting
  // `activeJobs` itself would re-run this page's watcher on a captioning job in
  // another dataset. Zustand compares the selector's result with `Object.is`, so a
  // string changes only when one of these jobs actually moves. Same idiom as
  // `StatsPage`'s `hasActiveJob`. No new SSE hook: `TopBar`'s `useAllJobsSSE` is the
  // single subscriber that fills the store (see `hooks/useVideoExtractJobs.ts`).
  const navJobSignal = useJobStore((s) => {
    let sig = "";
    for (const j of s.activeJobs.values()) {
      if (j.dataset_id !== datasetId) continue;
      if (!NAV_REFRESH_JOB_TYPES.has(j.job_type)) continue;
      sig += `${j.job_id}:${j.status}:${j.done ?? 0}|`;
    }
    return sig;
  });

  /** Re-derive the stored nav context from the server, so the arrows and the
   *  counter keep describing the server's *current* page N under the stored
   *  filters while a row-adding job runs.
   *
   *  It only ever writes a server page response verbatim, never a splice: `atEnd`
   *  is a strict `ids.length === limit`, so a list one row long or one row short
   *  kills → for the rest of the session. On any failure the stale snapshot is
   *  kept — a wrong-length list is worse than an old one, the same rule the
   *  delete path's `catch` states. */
  const refreshNavContext = useCallback(async () => {
    if (!datasetId || !imageId) return;
    if (navRefreshInFlight.current) { navRefreshPending.current = true; return; }
    navRefreshInFlight.current = true;

    const runOnce = async () => {
      // Read fresh every pass: `goTo`, `injectNavId` and the delete all write this
      // key, and a closure captured at callback-creation time would be stale.
      const ctx = readNavContext(datasetId);
      if (!ctx) return;
      // A deep link carrying another view's context — the same guard the delete
      // path applies before it re-derives.
      if (ctx.ids.indexOf(imageId) < 0) return;
      // `injectNavId` is holding the list: after a crop / upscale / LUT it carries a
      // slot the server would not put there, with the user standing on it. Refreshing
      // would drop that id, take the relocate branch below and move the context — and
      // Back's target — while the user looks at a fresh crop.
      //
      // The marker is a fact the injector wrote, not an inference from the length:
      // `ids.length > ctx.limit` only detects an injection on a *full* page, and on
      // the last (partial) page the derivative grows the list to `<= limit`, where
      // the length test says nothing and this bail never fired. Every write of a
      // verbatim server page goes through `serverPageContext`, which clears it.
      if (ctx.injected) return;

      let nextIds: string[] | null = null;
      let nextPage = ctx.page;

      const rows = await imagesApi.list(navPageParams(datasetId, ctx, ctx.page));
      if (rows.some((r) => r.id === imageId)) {
        nextIds = rows.map((r) => r.id);
      } else {
        // The open image slid off its page. Probe the next page first: with a
        // prepending sort the drift is almost always exactly one page, and this
        // avoids pulling a 20k-id payload on the common relocate.
        const probe = await imagesApi.list(navPageParams(datasetId, ctx, ctx.page + 1));
        if (probe.some((r) => r.id === imageId)) {
          nextIds = probe.map((r) => r.id);
          nextPage = ctx.page + 1;
        } else {
          const res = await imagesApi.listIds(navIdsParams(datasetId, ctx));
          const idx = res.ids.indexOf(imageId);
          if (idx >= 0) {
            const page = Math.floor(idx / ctx.limit) + 1;
            // `GET /images/ids` trims at SELECT_ALL_ID_CAP (20,000), so a slice at
            // the tail of a truncated response comes back *short* — and a short
            // list makes `atEnd` false forever. Take it only when the whole page
            // is inside what the server actually sent.
            if (!res.truncated || page * ctx.limit <= res.ids.length) {
              nextIds = res.ids.slice((page - 1) * ctx.limit, page * ctx.limit);
              nextPage = page;
            }
          }
        }
      }
      // Not found anywhere: keep the old snapshot rather than blanking navigation.
      if (!nextIds) return;

      // The shared total, and it has to be invalidated *above* the no-op bail below.
      // TopBar's prefix invalidation already covers the live image jobs; this is what
      // covers the ones it does not (`rescan`, the two versioning jobs) — and a tick
      // that changes no id on this page is exactly the case where the total moved and
      // nothing else will notice it. Under a name-ascending sort with the user on
      // page 1, every row a rescan adopts sorts to the end, so the bail fires on every
      // tick and the `· N` would stay stale for the whole run and after it.
      //
      // Accepted cost: one `/images/count` per watched tick rather than one per
      // changed page. `rescan` emits every 10 files and `restore_snapshot` every 5
      // plans, so the ceiling is one extra COUNT alongside the 1–2 list requests this
      // refresher already issues per tick.
      qc.invalidateQueries({ queryKey: imagesCountKey(datasetId, { ...ctx.filters, dataset_id: datasetId }) });

      const sameIds = nextIds.length === ctx.ids.length && nextIds.every((id, i) => id === ctx.ids[i]);
      // What keeps a quiet dataset from churning: most ticks change nothing on the
      // page the user is standing on, and every write below costs a reset + refetch.
      if (sameIds && nextPage === ctx.page) return;

      // Compare-and-swap. `deleteMutation.onSuccess` writes this key from inside
      // its own `await`, and a blind write here could resurrect a page still
      // listing the row the delete just removed — → would then walk onto a 404.
      // The same guard covers two panes racing on the one sessionStorage key.
      const current = readNavContext(datasetId);
      if (
        !current ||
        current.page !== ctx.page ||
        current.ids.length !== ctx.ids.length ||
        !current.ids.every((id, i) => id === ctx.ids[i])
      ) return;

      writeNavContext(datasetId, serverPageContext(ctx, nextIds, nextPage));
      if (nextPage !== ctx.page) {
        // Back must land on the page the arrows actually ended on. Accepted cost:
        // `syncGalleryStatePage` also writes `scrollTop: 0`, so a *background*
        // relocate now discards the gallery's saved scroll offset — until now only
        // an explicit user action did that. Writing `page` without the sync is the
        // worse trade: Back would land on the wrong page entirely.
        syncGalleryStatePage(datasetId, nextPage);
      }
      // Reset, not invalidate: the boundary prefetches are a navigation target, so
      // an invalidated entry would still be *served* while it refetched and → could
      // step onto a stale id (`constants/queryKeys.ts`).
      qc.resetQueries({ queryKey: ["gallery-nav", datasetId] });
      setNavRefreshSeq((s) => s + 1);
    };

    try {
      // Trailing re-runs, bounded by construction. Each pass past the first only
      // happens because a real job event arrived mid-flight, and the seq bump
      // recomputes only `navCtx` — which is absent from the watcher's deps below —
      // so this cannot feed itself. A single trailing re-run is not enough: an event
      // landing during *that* pass would be swallowed by the `finally` below and the
      // last rows of a run would never reach the arrows.
      for (let pass = 0; pass < MAX_NAV_REFRESH_PASSES; pass++) {
        navRefreshPending.current = false;
        await runOnce();
        if (!navRefreshPending.current) break;
      }
    } catch {
      // Keep the stale snapshot.
    } finally {
      navRefreshInFlight.current = false;
      navRefreshPending.current = false;
    }
  }, [datasetId, imageId, qc]);

  // Fire the refresher when a watched job has actually advanced.
  //
  // The active-pane bail is required, not belt-and-braces: `splitPane` clones this
  // view, so both panes start on the same image and share the one sessionStorage
  // key — once one pane arrows away they would ping-pong `page` on every generated
  // row. `paneCtx &&` keeps it a no-op outside split-pane mode, the same idiom as
  // the arrow-key and Delete handlers above. `activePaneId` in the deps means
  // focusing the other pane immediately refreshes *its* context.
  //
  // `navRefreshSeq` and `navCtx` are deliberately NOT in the dep array — that
  // absence is the proof this cannot loop, and reads as an omission otherwise.
  useEffect(() => {
    if (paneCtx && paneCtx.paneId !== activePaneId) return;
    if (!datasetId || !imageId) return;
    let advanced = false;
    // Read non-reactively: `navJobSignal` above is what makes this effect run, and
    // selecting the Map here would re-run it on every SSE event app-wide.
    for (const j of useJobStore.getState().activeJobs.values()) {
      if (j.dataset_id !== datasetId || !NAV_REFRESH_JOB_TYPES.has(j.job_type)) continue;
      const done = j.done ?? 0;
      if (done > (navJobDoneRef.current.get(j.job_id) ?? -1)) {
        navJobDoneRef.current.set(j.job_id, done);
        advanced = true;
      }
      // Never on the cancel button's own optimistic write — TopBar's rule: rows can
      // still land between the click and the cooperative cancel.
      if (
        TERMINAL_JOB_STATUSES.has(j.status) &&
        !j.optimistic &&
        !navJobTerminalRef.current.has(j.job_id)
      ) {
        navJobTerminalRef.current.add(j.job_id);
        advanced = true;
      }
    }
    if (advanced) void refreshNavContext();
  }, [navJobSignal, datasetId, imageId, paneCtx, activePaneId, refreshNavContext]);

  // How many images the current filters match in total — the third number in the
  // counter, and the one that visibly climbs while a run fills the dataset. It
  // watches no job: the key nests under `["images", datasetId]`, which TopBar
  // invalidates per generated row and on every terminal image-modifying job, so
  // mounting it is enough. Shared verbatim with the gallery's pagination total
  // (`imagesCountKey`), so the two can never disagree.
  const navCountFilters = useMemo<ImageFilterParams>(
    () => ({ ...(navCtx?.filters ?? {}), dataset_id: datasetId! }),
    [navCtx, datasetId],
  );
  const { data: navTotal } = useQuery({
    queryKey: imagesCountKey(datasetId, navCountFilters),
    queryFn: () => imagesApi.count(navCountFilters).then((r) => r.count),
    enabled: !!datasetId && !!navCtx,
  });

  // Mutually-exclusive annotation modes (draw / SAM points / mask refine).
  // Entering one clears the others' points/rect; passing null exits all.
  const enterMode = useCallback((mode: "draw" | "points" | "refine" | null, det?: Detection) => {
    setDrawMode(mode === "draw");
    setSamPointMode(mode === "points");
    setRefineTarget(mode === "refine" ? (det ?? null) : null);
    setDrawRect(null);
    setPendingBox(null);
    drawStart.current = null;
    // "points" accumulates its own clicks across toggles; draw/refine/exit start fresh.
    if (mode !== "points") setSamPoints([]);
  }, []);

  useEffect(() => {
    setHiddenLabels(new Set());
    setRenameMode(false);
    setRenameStem("");
    // Reset annotation modes when navigating to another image.
    setDrawMode(false);
    setSamPointMode(false);
    setSamPoints([]);
    setDrawRect(null);
    setPendingBox(null);
    setRefineTarget(null);
    // An open crop tool reseeds from the next image's onLoad; until then the
    // size is tagged with the previous image, so there is no rect to save.
    setCropPending(null);
    // An upscale or LUT started on the previous image must not close the tool
    // or navigate away from this one when it finishes.
    upscaleGenRef.current += 1;
    lutGenRef.current += 1;
  }, [imageId]);

  // The form dialogs this page opens over the image. All are scoped to
  // `imageId`, so letting the arrow keys through would re-query the preview for a
  // *different* image while the dialog still names the old one.
  const formModalOpen = showCropDetect || showInpaint || showReextract;

  // Arrow-key navigation — skip when focus is inside a text field, a dialog is open,
  // or this pane is not the active pane in split-pane mode.
  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (paneCtx && paneCtx.paneId !== activePaneId) return;
      if (showDeleteConfirm || showDetectModal || formModalOpen || hasOpenModal() || isInOverlay(e)) return;
      const inTextField = isTextEntryTarget(e);
      // Escape exits annotation modes — but not while typing in a text field.
      // The draw-box label input has its own Escape handler (clears the pending
      // box only), and the caption editor's Escape must be left to the browser.
      if (e.key === "Escape" && !inTextField && (drawMode || refineTarget || pendingBox)) {
        setPendingBox(null);
        enterMode(null);
        return;
      }
      if (inTextField || e.defaultPrevented) return;
      if (e.key === " " && imageId) {
        // Never hijack Space when focus is on a button, link, or custom interactive control.
        const target = e.target as HTMLElement | null;
        if (target?.closest?.('button, a, summary, [role="button"], [role="radio"], [role="checkbox"], [role="option"], [role="tab"]')) {
          return;
        }
        e.preventDefault();
        toggle(imageId, datasetId ?? "");
        return;
      }
      if (e.key === "Backspace" && !e.repeat && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !renameMode) {
        e.preventDefault();
        paneBack({ page: "gallery", datasetId: datasetId ?? "" });
        return;
      }
      if (e.key === "ArrowLeft" && prevId) goTo(prevId);
      if (e.key === "ArrowRight" && nextId) goTo(nextId);
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [prevId, nextId, goTo, paneBack, datasetId, showDeleteConfirm, showDetectModal, formModalOpen, renameMode, toggle, imageId, paneCtx, activePaneId, drawMode, refineTarget, pendingBox, enterMode]);

  // Delete opens the confirm. Guarded on the active pane like the arrow keys
  // above: `splitPane` clones the current view, so without it one keypress opens
  // a confirm in every pane showing an image — or one here and one in a gallery
  // pane's VideoStrip. `paneCtx &&` is load-bearing: outside split-pane mode it
  // is null and an unconditional compare would kill the binding.
  useEffect(() => {
    const anyModalOpen = showDetectModal || showDeleteConfirm || formModalOpen;
    function onKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented || e.key !== "Delete") return;
      if (paneCtx && paneCtx.paneId !== activePaneId) return;
      if (isTextEntryTarget(e) || isInOverlay(e)) return;
      if (anyModalOpen || hasOpenModal()) return;
      e.preventDefault();
      setShowDeleteConfirm(true);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [showDetectModal, showDeleteConfirm, formModalOpen, paneCtx, activePaneId]);

  const { data: image, isLoading: imageLoading, isError: imageError } = useQuery({
    queryKey: ["image", imageId],
    queryFn: () => imagesApi.get(imageId!),
    enabled: !!imageId,
    staleTime: 0,
    // A 404 (deleted/moved image) is terminal — don't burn retries on it. Anything
    // else keeps the app-wide budget from App.tsx (retry: 1); this override exists
    // only to add the 404 short-circuit, not to retry more.
    retry: (failureCount, err) => (isNotFound(err) ? false : failureCount < 1),
  });

  // ---- Label hotkeys -------------------------------------------------------
  // A single [a-z0-9] key toggles that label on the open image.
  //
  // Conflict prevention is **structural, not a blocklist**: the vocabulary's
  // hotkey charset cannot express Escape, Space, ArrowLeft/Right or Delete — the
  // five keys the two effects above bind — so there is no reserved-key set to
  // keep in step, and none can go stale when a sixth binding is added. Adding
  // `RESERVED = new Set([...])` here is the version that rots.
  const { byHotkey } = useLabels();
  const labelHotkeysEnabled = useUiPrefsStore((s) => s.labelHotkeysEnabled);

  // Queued per image and refetched once the last one settles, which is also what
  // rolls back the optimistic flip below when an assign fails — see the hook.
  const labelToggle = useAssignImageLabels(imageId);

  useEffect(() => {
    if (!labelHotkeysEnabled || !imageId) return;
    const anyModalOpen = showDetectModal || showDeleteConfirm || formModalOpen;
    function onKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented) return;
      if (paneCtx && paneCtx.paneId !== activePaneId) return;
      if (anyModalOpen || hasOpenModal() || isInOverlay(e)) return;
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      // The one guard the two effects above do not need and this one does: a
      // held key would otherwise fire dozens of assigns.
      if (e.repeat) return;
      // Load-bearing: the caption editor is a <textarea> on this page, so
      // without this, typing "a" into a caption would label the image.
      if (isTextEntryTarget(e)) return;
      const label = byHotkey.get(e.key.toLowerCase());
      if (!label) return;
      // Read from the cache at keypress time, never from a value this effect
      // closed over: the effect re-subscribes only after React commits, so a key
      // pressed just after a refetch rendered would toggle against the previous
      // label set — an "add" of a label already attached, which does nothing.
      const current = qc.getQueryData<ImageDetail>(["image", imageId])?.label_ids;
      if (!current) return;
      e.preventDefault();
      // Toggle, so a mistyped key is undone with the same key.
      const attached = current.includes(label.id);
      labelToggle.mutate(attached ? { remove: [label.id] } : { add: [label.id] });
      // Optimistic, so the chip flips before the refetch lands. Cancel any image
      // refetch still in flight first: it was requested before this toggle and
      // would land on top of the flip with the old label set.
      void qc.cancelQueries({ queryKey: ["image", imageId] });
      qc.setQueryData(["image", imageId], (prev: ImageDetail | undefined) =>
        prev
          ? {
              ...prev,
              label_ids: attached
                ? (prev.label_ids ?? []).filter((id) => id !== label.id)
                : [...(prev.label_ids ?? []), label.id],
            }
          : prev,
      );
      // Fixed id so rapid toggles update one toast in place instead of stacking
      // up the bottom-right corner over the right rail (and its open Labels picker).
      toast(`${attached ? "−" : "+"} ${label.name}`, { id: "label-hotkey" });
    }
    // Registered on `document` (bubble) so it runs after React element handlers
    // and before `useGlobalShortcuts`'s `window` bubble listener — allowing a
    // label hotkey bound to `g` to call `e.preventDefault()` before the `g`
    // navigation chord arms, while `useGlobalShortcuts`'s capture listener still
    // resolves the second key of an already-armed chord first.
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [
    labelHotkeysEnabled, imageId, byHotkey, labelToggle, qc,
    showDetectModal, showDeleteConfirm, formModalOpen, paneCtx, activePaneId,
  ]);

  // Unconditional here, unlike the gallery card: the detail page is where a user
  // goes *to* read this score, so the block renders regardless of the gallery
  // meter preference. Same query key, so it shares the gallery's cache entry.
  const styleDistribution = useStyleDistribution(datasetId);

  const { data: captionData } = useQuery({
    queryKey: ["caption", imageId],
    queryFn: () => captionsApi.get(imageId!),
    enabled: !!imageId,
  });

  // The unsaved caption edit, stamped with the image it was typed on (GPT-027).
  // Everything else is derived, never copied: the editor shows the draft only
  // while it belongs to the image on screen, and the stored caption otherwise.
  // Navigating to a cached neighbour changes `imageId` and `captionData` in one
  // render, so the old pair of sync effects (copy-unless-dirty + reset-on-id)
  // let a draft leak onto it and Save write it there. Do not reintroduce a copy
  // of `captionData` into state, and key every async writer below on the id it
  // started with (its mutation variables) — TanStack swaps each render's options
  // onto a pending mutation, so a hook-level closure sees the *new* `imageId`.
  const [draft, setDraft] = useState<{ imageId: string; text: string } | null>(null);
  const captionDirty = !!imageId && draft?.imageId === imageId;
  const captionText = captionDirty ? draft!.text : (captionData?.caption_text ?? "");
  const captionStyle = captionData?.caption_style ?? "";   // persisted unchanged; no picker

  // The synonym card's selection (#52), stamped with its image like the draft. `word`
  // is what the user selected, which the card looks up; `span` is where the current
  // word sits, which a swap moves. It is live only while the caption still holds
  // `span.text` there, so an AI result or a navigation closes the card with no effect.
  const synonymsEnabled = useUiPrefsStore((s) => s.synonymsEnabled);
  const [synSel, setSynSel] = useState<{ imageId: string; span: WordSpan; word: string } | null>(null);
  const syn =
    synonymsEnabled &&
    synSel &&
    synSel.imageId === imageId &&
    captionText.slice(synSel.span.start, synSel.span.end) === synSel.span.text
      ? synSel
      : null;
  const closeSynonyms = useCallback(() => setSynSel(null), []);

  // Leaving an image discards its unsaved draft (as it always has). Tidiness
  // only: `captionDirty` already ignores a draft stamped with another id.
  useEffect(() => {
    setDraft((d) => (d && d.imageId !== imageId ? null : d));
  }, [imageId]);

  // GPT-2 token count from the lazily-loaded tokenizer (null until it loads).
  const tokens = useTokenCount(captionText);
  // The dataset's caption token limit (CLIP's 77 when it sets none). The same
  // ["dataset", id] query TopBar runs, so this is a cache hit.
  const { data: dataset } = useQuery({
    queryKey: ["dataset", datasetId],
    queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId,
  });
  const tokenLimit = dataset?.caption_token_limit ?? DEFAULT_CAPTION_TOKEN_LIMIT;
  const captionStats = useMemo(() => {
    const trimmed = captionText.trim();
    const words = trimmed ? trimmed.split(/\s+/).length : 0;
    const tokenColor =
      tokens === null ? "text-fg-dim"
      : tokens >= tokenLimit ? "text-bad"
      // Amber from about 90% of the limit: 70 at CLIP's 77, as before the limit was set.
      : tokens >= Math.floor(tokenLimit * 0.91) ? "text-warn"
      : "text-fg-dim";
    return { words, tokens, tokenColor };
  }, [captionText, tokens, tokenLimit]);

  // The video this frame was extracted from, for the lineage line below. Same
  // `["video", id]` key VideoDetailPage uses, so navigating there is a cache hit.
  // A frame keeps its timestamp and shot index after the video is deleted, but
  // `source_video_id` goes NULL — so this query simply stops running.
  const sourceVideoId = image?.source_video_id ?? null;
  const { data: sourceVideo } = useQuery({
    queryKey: ["video", sourceVideoId],
    queryFn: () => videosApi.get(sourceVideoId!),
    enabled: !!sourceVideoId,
    retry: false,
  });

  const { data: modelsData } = useQuery({
    queryKey: ["captioning-models"],
    queryFn: captioningApi.models,
    enabled: showAi,
  });

  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
    enabled: showAi,
  });

  const {
    data: savedCaptionWorkflow,
    isFetchedAfterMount: aiWorkflowFetchedAfterMount,
    isFetching: aiWorkflowFetching,
  } = useQuery({
    queryKey: ["app-data", "captioning-workflow", "detail-seed"],
    queryFn: async () => {
      await serverWritesSettled(CAPTIONING_WORKFLOW_PATH);
      return appDataApi.getCaptioningWorkflow().catch(() => null);
    },
    staleTime: 0,
    gcTime: 0,
    enabled: showAi,
  });

  useEffect(() => {
    if (!showAi) {
      aiWorkflowSeededRef.current = false;
      qc.removeQueries({ queryKey: ["app-data", "captioning-workflow", "detail-seed"], exact: true });
      return;
    }
    if (!aiWorkflowFetchedAfterMount || aiWorkflowFetching || aiWorkflowSeededRef.current) return;
    aiWorkflowSeededRef.current = true;
    const w = { ...CAPTIONING_WORKFLOW_DEFAULTS, ...(savedCaptionWorkflow ?? {}) };
    setAiStripRefusals(w.stripRefusals);
    setAiStripThinking(w.stripThinking);
    setAiStripUnderscores(w.stripUnderscores);
    setAiStripHedges(w.stripHedges);
    setAiDedupeTags(w.dedupeTags);
    // Keep .txt.bak backup off by default outside the Captioning page; users can
    // still tick it manually for a one-off backup on this image.
    setAiSaveBackup(false);
    setAiTemperature(w.temperature == null ? "" : String(w.temperature));
    setAiDisableThinking(Boolean(w.disableThinking));
  }, [showAi, aiWorkflowFetchedAfterMount, aiWorkflowFetching, savedCaptionWorkflow, qc]);

  const { data: upscaleModels = [] } = useQuery({
    queryKey: ["upscale-models"],
    queryFn: upscalingApi.models,
    enabled: upscaleMode || cropMode,
    staleTime: Infinity,
  });
  const upscaleModelOptions = upscaleModels.map((m) => (
    <option key={m.path} value={m.path}>{upscaleModelLabel(m)}</option>
  ));

  const { data: lutModels = [] } = useQuery({
    queryKey: ["lut-models"],
    queryFn: lutApi.models,
    staleTime: Infinity,
  });

  const localModels = modelsData?.local_models ?? [];
  const ollamaModels = modelsData?.ollama_models ?? [];
  const wd14Models = modelsData?.wd14_models ?? [];
  const providers = modelsData?.openai_compat_models ?? [];
  const aiModelType = modelType(aiModel);
  const aiStyles = aiModelType ? (STYLE_LABELS[aiModelType] ?? []) : [];
  const aiSelectedProvider = aiModel.startsWith("openai_compat:")
    ? providers.find((p) => aiModel === `openai_compat:${p.id}` || aiModel.startsWith(`openai_compat:${p.id}:`))
    : undefined;
  const aiMaxImagePx = aiModel.startsWith("openai_compat:")
    ? (aiSelectedProvider?.max_image_px ?? null)
    : aiModel.startsWith("ollama:")
      ? (thresholds?.ollama_image_max_px ?? null)
      : null;
  const aiCapSourceLabel = aiModel.startsWith("openai_compat:")
    ? (aiSelectedProvider?.name || "this provider")
    : aiModel.startsWith("ollama:")
      ? "Ollama"
      : undefined;

  // The preset loader below sets the model, so a preset saved against a model the
  // backend no longer accepts puts a 422 id into this panel. `captionBackend` — not
  // `aiModelType`, which is null for the runnable `wd14:`/`openai_compat:` — is the
  // predicate for that; membership in the offered list is informational only, since an
  // absent model may just mean Ollama is down. See `constants/captionModels.ts`.
  const aiModelBlocked = !!aiModel && captionBackend(aiModel) === null;
  const aiSendImagesBlocked = Boolean(aiSelectedProvider && !aiSelectedProvider.sends_images);
  const aiModelUnlisted = !!modelsData && !!aiModel && !aiModelBlocked
    && !captionModelIds(modelsData, providers).includes(aiModel);

  const activeJobs = useJobStore((s) => s.activeJobs);

  // Track AI job progress from the global SSE store (TopBar already subscribes to all jobs)
  const aiJobProgress = useJobStore((s) => s.activeJobs.get(aiJob?.jobId ?? ""));

  // Upscale job progress
  const upscaleJobProgress = useJobStore((s) => s.activeJobs.get(upscaleJobId ?? ""));
  const cropUpscaleJobProgress = useJobStore((s) => s.activeJobs.get(cropUpscaleJobId ?? ""));
  const lutJobProgress = useJobStore((s) => s.activeJobs.get(lutJobId ?? ""));
  const manualJobProgress = useJobStore((s) => s.activeJobs.get(manualJobId ?? ""));
  const refineJobProgress = useJobStore((s) => s.activeJobs.get(refineJobId ?? ""));

  // Track a list of detection jobs so multiple runs can be queued (the modal
  // closes and SAM points clear at job start, not here). Iterate the tracked ids
  // each time activeJobs changes; drop any that reached a terminal status.
  useEffect(() => {
    if (detectJobIds.length === 0) return;
    const done: string[] = [];
    for (const jobId of detectJobIds) {
      const progress = activeJobs.get(jobId);
      if (!progress) continue;
      if (progress.status === "completed") {
        qc.invalidateQueries({ queryKey: ["image", imageId] });
        invalidateDetectionQueries(qc, datasetId);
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
  }, [activeJobs, detectJobIds, imageId, datasetId, qc]);

  // Manual box + SAM job completion (kept separate from the detect effect, which
  // closes the detect modal).
  useEffect(() => {
    if (!manualJobId || !manualJobProgress) return;
    if (manualJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["image", imageId] });
      invalidateDetectionQueries(qc, datasetId);
      setManualJobId(null);
      setPendingBox(null);
      toast.success("Detection added");
    } else if (manualJobProgress.status === "failed") {
      setManualJobId(null);
      toast.error(manualJobProgress.message || "Failed to add detection");
    }
  }, [manualJobProgress?.status, manualJobId, imageId, datasetId, qc]);

  // Mask refine job completion.
  useEffect(() => {
    if (!refineJobId || !refineJobProgress) return;
    if (refineJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["image", imageId] });
      invalidateDetectionQueries(qc, datasetId);
      setRefineJobId(null);
      enterMode(null);
      toast.success("Mask refined");
    } else if (refineJobProgress.status === "failed") {
      setRefineJobId(null);
      toast.error(refineJobProgress.message || "Refine failed");
    }
  }, [refineJobProgress?.status, refineJobId, imageId, datasetId, qc, enterMode]);

  // When AI job completes, refresh the caption of the image it ran on — which
  // need not be the one on screen. A draft on that image is discarded so the
  // generated caption shows (as before); a draft on any other image is kept.
  useEffect(() => {
    if (!aiJob || !aiJobProgress) return;
    if (aiJobProgress.status === "completed") {
      const isFix = aiJob.undoText !== undefined;
      qc.invalidateQueries({ queryKey: ["caption", aiJob.imageId] });
      qc.invalidateQueries({ queryKey: ["images", aiJob.datasetId] });
      qc.invalidateQueries({ queryKey: similarCaptionsScope(aiJob.datasetId) });
      setAiJob(null);
      // A caption job ends `completed` even when its one image failed (a timeout, a 429,
      // a refusal stripped to nothing): the loss is carried by `caption_summary`'s
      // `failed_count`, which the store has merged by now (PM-023). Then the caption is
      // unchanged, so neither the draft nor Undo fix may act as if it had been replaced.
      if ((aiJobProgress.failed_count ?? 0) > 0 || aiJobProgress.budget_stopped || (aiJobProgress.not_sent ?? 0) > 0) {
        toast.error(aiJobProgress.failure_summary || (isFix ? "The fix failed" : "Captioning failed"));
        return;
      }
      setDraft((d) => (d?.imageId === aiJob.imageId ? null : d));
      if (isFix) setFixUndo({ imageId: aiJob.imageId, text: aiJob.undoText! });
      toast.success(isFix ? "Caption fixed" : "Caption generated");
    } else if (aiJobProgress.status === "failed") {
      setAiJob(null);
      toast.error("Captioning failed");
    }
  }, [aiJobProgress?.status, aiJob, qc]);

  // Standalone upscale job tracking
  useEffect(() => {
    if (!upscaleJobId || !upscaleJobProgress) return;
    if (upscaleJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["image", imageId] });
      qc.invalidateQueries({ queryKey: ["attributes", datasetId] });
      const finishedId = upscaleJobId;
      const newImageId = upscaleJobProgress.image_id;
      const run = upscaleRunRef.current;
      setUpscaleJobId(null);
      void fetchEditOutcome(finishedId).then((outcome) => {
        // Nothing processed: say why, and leave the tool open to try again.
        if (outcome && outcome.processed === 0) {
          if (outcome.failed > 0) {
            toast.error(outcome.summary ?? "Upscaling failed", { duration: 10000 });
          } else {
            toast(`Upscaling skipped — ${nothingDoneReason(outcome)}`, { icon: "⚠️" });
          }
          return;
        }
        // Another run or another image owns the page now: report, touch nothing.
        if (upscaleGenRef.current !== run.gen || intendedImageId(paneCtx?.paneId) !== run.imageId) {
          toast.success("Upscaling complete");
          return;
        }
        setUpscaleMode(false);
        if (!upscaleReplace && newImageId) {
          if (datasetId && imageId) injectNavId(datasetId, imageId, newImageId);
          toast.success("Upscaling complete — navigating to new image");
          paneGo(
            `/datasets/${datasetId}/image/${newImageId}`,
            { page: "image-detail", datasetId: datasetId ?? "", imageId: newImageId },
            { replace: true },
          );
        } else {
          toast.success("Upscaling complete");
        }
      });
    } else if (upscaleJobProgress.status === "failed") {
      setUpscaleJobId(null);
      toast.error("Upscaling failed");
    } else if (upscaleJobProgress.status === "cancelled") {
      // Clear it, or `upscaleRunning` holds Run once the store drops the entry.
      setUpscaleJobId(null);
    }
  }, [upscaleJobProgress?.status, upscaleJobId, datasetId, imageId, upscaleReplace, qc, paneGo, paneCtx]);

  // LUT job tracking
  useEffect(() => {
    if (!lutJobId || !lutJobProgress) return;
    if (lutJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["image", imageId] });
      qc.invalidateQueries({ queryKey: ["attributes", datasetId] });
      const finishedId = lutJobId;
      const newImageId = lutJobProgress.image_id;
      const run = lutRunRef.current;
      setLutJobId(null);
      void fetchEditOutcome(finishedId).then((outcome) => {
        // Nothing processed: say why, and leave the tool open to try again.
        if (outcome && outcome.processed === 0) {
          if (outcome.failed > 0) {
            toast.error(outcome.summary ?? "LUT grading failed", { duration: 10000 });
          } else {
            toast(`LUT skipped — ${nothingDoneReason(outcome)}`, { icon: "⚠️" });
          }
          return;
        }
        // Another run or another image owns the page now: report, touch nothing.
        if (lutGenRef.current !== run.gen || intendedImageId(paneCtx?.paneId) !== run.imageId) {
          toast.success("LUT applied");
          return;
        }
        setLutMode(false);
        if (!lutReplace && newImageId) {
          if (datasetId && imageId) injectNavId(datasetId, imageId, newImageId);
          toast.success("LUT applied — navigating to new image");
          paneGo(
            `/datasets/${datasetId}/image/${newImageId}`,
            { page: "image-detail", datasetId: datasetId ?? "", imageId: newImageId },
            { replace: true },
          );
        } else {
          toast.success("LUT applied");
        }
      });
    } else if (lutJobProgress.status === "failed") {
      setLutJobId(null);
      toast.error("LUT grading failed");
    } else if (lutJobProgress.status === "cancelled") {
      // Clear it, or `lutRunning` holds Run once the store drops the entry.
      setLutJobId(null);
    }
  }, [lutJobProgress?.status, lutJobId, datasetId, imageId, lutReplace, qc, paneGo, paneCtx]);

  // Crop+upscale job tracking
  useEffect(() => {
    if (!cropUpscaleJobId || !cropUpscaleJobProgress) return;
    if (cropUpscaleJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["attributes", datasetId] });
      setCropUpscaleJobId(null);
      setCropMode(false);
      if (cropReplace) {
        qc.invalidateQueries({ queryKey: ["image", imageId] });
        toast.success("Crop & upscale applied");
      } else if (cropUpscaleJobProgress.image_id) {
        if (datasetId && imageId) injectNavId(datasetId, imageId, cropUpscaleJobProgress.image_id);
        toast.success(`Created upscaled crop`);
        paneGo(
          `/datasets/${datasetId}/image/${cropUpscaleJobProgress.image_id}`,
          { page: "image-detail", datasetId: datasetId ?? "", imageId: cropUpscaleJobProgress.image_id },
        );
      }
    } else if (cropUpscaleJobProgress.status === "failed") {
      setCropUpscaleJobId(null);
      toast.error("Crop+upscale failed");
    }
  }, [cropUpscaleJobProgress?.status, cropUpscaleJobId, datasetId, imageId, cropReplace, qc, paneGo]);

  // Auto-size the caption box. Measuring needs `height: auto` for a moment, which lays
  // the page out shorter: a panel scrolled near its bottom had its scroll clamped there,
  // and the caption jumped on every keystroke and synonym swap. `keepScroll` puts every
  // scrolled ancestor back, and it runs before paint (a layout effect).
  const resizeCaptionBox = useCallback(() => {
    const el = captionRef.current;
    if (!el) return;
    captionWidthRef.current = el.clientWidth;
    keepScroll(el, () => {
      el.style.height = "auto";
      el.style.height = `${el.scrollHeight}px`;
    });
  }, []);

  useLayoutEffect(() => {
    resizeCaptionBox();
  }, [captionText, imageId, image?.id, resizeCaptionBox]);

  // Re-measure when the box's width changes (split-pane resize, viewport resize, or the
  // right-hand panel gaining/losing its scrollbar). Gated on `clientWidth` changing so
  // writing `style.height` never feeds back into the observer.
  const hasCaptionBox = !imageLoading && !!image;
  useEffect(() => {
    const el = captionRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      const width = el.clientWidth;
      if (width > 0 && width !== captionWidthRef.current) {
        resizeCaptionBox();
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [hasCaptionBox, resizeCaptionBox]);

  const renameMutation = useMutation({
    mutationFn: () => imagesApi.renameImage(imageId!, renameStem),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["image", imageId] });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      setRenameMode(false);
      toast.success("Renamed");
    },
    onError: () => toast.error("Rename failed"),
  });

  const deleteMutation = useMutation({
    // The single-image route, so a file open in another program is a 409 whose
    // detail the toast can show, with the image still here to navigate from.
    mutationFn: () => imagesApi.delete(imageId!),
    // Re-derives the nav context from the server rather than splicing the deleted
    // id out. A delete shifts server-side paging by one, so page N now ends with a
    // row the stored list has never seen — and a spliced list is `limit - 1` long,
    // which makes `atEnd` false forever and kills → for the rest of the session.
    //
    // Three orderings are load-bearing:
    //   1. Fetch first, mutate the cache second. Removing `["image", imageId]`
    //      before the await lets the next render rebuild that query and refetch the
    //      id just deleted; 404s are not retried, so the user gets a flash of the
    //      "Image not found" screen for the length of the refresh.
    //   2. `setShowDeleteConfirm(false)` stays *after* the await — the arrow keys are
    //      suppressed while it is true. Closing the dialog first re-arms → for a whole
    //      extra round trip, and TanStack live-swaps this closure on every commit, so a
    //      keypress in that window would feed the handler a different
    //      `imageId`/`navCtx`/`currentIndex` and the `paneGo` below would yank the user.
    //   3. The fetch is wrapped in try/catch: a throw inside `onSuccess` routes to
    //      `onError`, and a delete that succeeded would toast "Delete failed".
    //
    // Accepted consequence: a derivative `injectNavId` spliced in (crop / upscale /
    // LUT) that does not sort onto page N drops out of the arrow sequence until the
    // user revisits the gallery.
    onSuccess: async () => {
      if (!datasetId || !imageId) return;
      let newCtx: GalleryNavContext | null = null;
      let target: string | null = null;

      if (navCtx && currentIndex >= 0) {   // -1 = deep link with a foreign context: skip
        try {
          const rows = await imagesApi.list(navPageParams(datasetId, navCtx, navCtx.page));
          newCtx = serverPageContext(navCtx, rows.map((r) => r.id));
          // The row that slid into the deleted slot. `rows.length - 1` rather than
          // `currentIndex - 1`: a concurrent delete can shrink the page by more than one.
          target = rows[currentIndex]?.id ?? rows[rows.length - 1]?.id ?? null;
          if (!target && navCtx.page > 1 && prevPageData?.length) {
            // Deleted the only image of the last page. Stepping back has to move `page`
            // too, or the context describes an empty page and both arrows die.
            newCtx = serverPageContext(navCtx, prevPageData.map((i) => i.id), navCtx.page - 1);
            target = prevPageData[prevPageData.length - 1].id;
          }
        } catch {
          // Server unreachable. The splice leaves `ids.length === limit - 1`, so Next
          // dies at the end of this page until the user returns to the gallery — the
          // very bug the refresh exists to avoid, accepted only on this path. Do not
          // promote it.
          newCtx = null;
          removeNavId(datasetId, imageId);
          target = nextId ?? prevId;
        }
        if (newCtx) writeNavContext(datasetId, newCtx);
        if (newCtx && newCtx.page !== navCtx.page) syncGalleryStatePage(datasetId, newCtx.page);
      } else {
        target = nextId ?? prevId;
      }

      invalidateDatasetContentScope(qc, datasetId);   // also resets ["gallery-nav", datasetId]
      qc.removeQueries({ queryKey: ["image", imageId] });
      setShowDeleteConfirm(false);
      toast.success("Image deleted");
      if (target) {
        paneGo(`/datasets/${datasetId}/image/${target}`, { page: "image-detail", datasetId, imageId: target }, { replace: true });
      } else {
        paneGo(`/datasets/${datasetId}/gallery`, { page: "gallery", datasetId }, { replace: true });
      }
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Delete failed")),
  });

  // Seat a confirmed write in the cache before the draft goes, so the editor never
  // flashes the pre-save text while the refetch is in flight. Then drop the draft
  // only if it is still the one that was written: a draft on another image, or
  // typing that continued during the request, survives.
  const settleCaptionWrite = (id: string, text: string, result: CaptionData) => {
    qc.setQueryData(["caption", id], result);
    setDraft((d) => (d?.imageId === id && d.text === text ? null : d));
    qc.invalidateQueries({ queryKey: ["caption", id] });
    // The image row too: its caption-check verdict reads stale once the caption changes.
    qc.invalidateQueries({ queryKey: ["image", id] });
  };

  // A later write to the image supersedes the fix "Undo fix" would revert, so every
  // caption writer below drops it for its own image.
  const dropFixUndo = (id: string) => setFixUndo((u) => (u?.imageId === id ? null : u));

  // The dataset-level reads a saved caption changes.
  const invalidateCaptionReads = (datasetId: string | undefined) => {
    qc.invalidateQueries({ queryKey: ["images", datasetId] });
    qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
    qc.invalidateQueries({ queryKey: ["dataset-stats", datasetId] });
    qc.invalidateQueries({ queryKey: ["tag-stats", datasetId] });
    qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
    qc.invalidateQueries({ queryKey: ["score-values", datasetId] });
    qc.invalidateQueries({ queryKey: ["tag-cooccurrence", datasetId] });
    qc.invalidateQueries({ queryKey: similarCaptionsScope(datasetId) });
  };

  // Every id below comes from the mutation's variables, captured at click time —
  // see the `draft` comment above for why the render's `imageId` is wrong here.
  const saveMutation = useMutation({
    mutationFn: (v: { id: string; datasetId: string | undefined; text: string; style: string }) =>
      captionsApi.update(v.id, { caption_text: v.text, caption_style: v.style }),
    onSuccess: (result, v) => {
      settleCaptionWrite(v.id, v.text, result);
      dropFixUndo(v.id);
      invalidateCaptionReads(v.datasetId);
      toast.success("Saved");
    },
    onError: () => toast.error("Save failed"),
  });

  // Drag a .txt file onto the caption box to apply it as the caption.
  const handleCaptionFileDrop = (e: React.DragEvent) => {
    setCaptionDragActive(false);
    const files = Array.from(e.dataTransfer.files || []);
    if (files.length === 0) return;
    // Always consume the drop so the browser never navigates to / opens the file,
    // even when the dropped file isn't a .txt.
    e.preventDefault();
    const txt = files.find((f) => f.name.toLowerCase().endsWith(".txt"));
    if (!txt) return;
    // Captured now: `text()` and the PUT are both async, and the user can arrow
    // to another image before either settles.
    const id = imageId!;
    const dsId = datasetId;
    const style = captionStyle;
    txt.text()
      .then((text) => {
        const t = text.trim();
        // Keep the editor marked dirty until the save confirms, so a failed save
        // doesn't leave the box showing unsaved text labelled as saved.
        setDraft({ imageId: id, text: t });
        return captionsApi
          .update(id, { caption_text: t, caption_style: style })
          .then((result) => {
            settleCaptionWrite(id, t, result);
            dropFixUndo(id);
            qc.invalidateQueries({ queryKey: ["images", dsId] });
            qc.invalidateQueries({ queryKey: similarCaptionsScope(dsId) });
            toast.success("Caption applied");
          });
      })
      .catch(() => toast.error("Failed to apply caption"));
  };

  const mergeTagsMutation = useMutation({
    mutationFn: async (v: { id: string; datasetId: string; text: string; style: string; dirty: boolean }) => {
      // If the editor has unsaved edits, persist them first so subsumption runs on the
      // text the user sees (the backend operates on the stored caption).
      if (v.dirty) {
        await captionsApi.update(v.id, { caption_text: v.text, caption_style: v.style });
      }
      return tagConsolidationApi.subsume(v.datasetId, { image_ids: [v.id], dry_run: false });
    },
    onSuccess: (data, v) => {
      // Drop the draft that was merged (so the refetch shows the result), but not
      // typing that continued during the request, nor a draft on another image.
      setDraft((d) => (d?.imageId === v.id && d.text === v.text ? null : d));
      dropFixUndo(v.id);
      qc.invalidateQueries({ queryKey: ["caption", v.id] });
      qc.invalidateQueries({ queryKey: ["image", v.id] });  // the caption check's staleness
      qc.invalidateQueries({ queryKey: ["images", v.datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset-stats", v.datasetId] });
      qc.invalidateQueries({ queryKey: ["tag-stats", v.datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset-health", v.datasetId] });
      qc.invalidateQueries({ queryKey: ["tag-cooccurrence", v.datasetId] });
      qc.invalidateQueries({ queryKey: similarCaptionsScope(v.datasetId) });
      if (data.affected === 0) toast("No redundant tags found");
      else toast.success("Merged redundant tags");
    },
    onError: () => toast.error("Merge tags failed"),
  });

  const cropMutation = useMutation({
    mutationFn: () => {
      if (!croppedArea) throw new Error("No crop area");
      return imagesApi.crop(imageId!, {
        ...croppedArea,
        output_width: owNum > 0 ? owNum : undefined,
        output_height: ohNum > 0 ? ohNum : undefined,
        replace: cropReplace || undefined,
        upscale_model: cropUpscaleModel || undefined,
        upscale_target_width: cropUpscaleModel && parseInt(cropUpscaleTargetW) > 0 ? parseInt(cropUpscaleTargetW) : undefined,
        upscale_target_height: cropUpscaleModel && parseInt(cropUpscaleTargetH) > 0 ? parseInt(cropUpscaleTargetH) : undefined,
      });
    },
    onSuccess: (data) => {
      if (!datasetId) return;
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      if ("job_id" in data) {
        // Crop+upscale — async job
        setCropUpscaleJobId(data.job_id);
        toast(cropUpscaleModel ? "Upscaling crop…" : "Applying crop…");
        return;
      }
      qc.invalidateQueries({ queryKey: ["attributes", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
      if (cropReplace) {
        // Replace mode: stay on the same image
        qc.invalidateQueries({ queryKey: ["image", imageId] });
        setCropMode(false);
        toast.success(`Crop applied (${data.width}×${data.height})`);
      } else {
        setCropMode(false);
        if (datasetId && imageId) injectNavId(datasetId, imageId, data.id);
        toast.success(`Created ${data.filename} (${data.width}×${data.height})`);
        paneGo(
          `/datasets/${datasetId}/image/${data.id}`,
          { page: "image-detail", datasetId, imageId: data.id },
        );
      }
    },
    // The 409 from a crop+upscale whose PNG-fallback path is occupied names the
    // file in the way, which is the whole point of refusing rather than skipping.
    onError: (err) => toast.error(apiErrorDetail(err, "Crop failed")),
  });

  const upscaleMutation = useMutation({
    mutationFn: () =>
      upscalingApi.run({
        dataset_id: datasetId!,
        image_ids: [imageId!],
        model_path: upscaleModel,
        replace: upscaleReplace,
        target_width: parseInt(upscaleTargetW) > 0 ? parseInt(upscaleTargetW) : null,
        target_height: parseInt(upscaleTargetH) > 0 ? parseInt(upscaleTargetH) : null,
      }),
    // The generation is bumped at the click and bound to the job only once its
    // id exists, so an earlier job finishing during this POST is never mistaken
    // for this run. `onMutate` runs at the click, with the image this run is for.
    onMutate: () => ({ gen: ++upscaleGenRef.current, imageId }),
    onSuccess: (data, _vars, run) => {
      if (data.job_id) {
        if (run) upscaleRunRef.current = run;
        setUpscaleJobId(data.job_id);
        toast.success("Upscaling…");
      }
    },
    onError: () => toast.error("Failed to start upscaling"),
  });

  const lutMutation = useMutation({
    mutationFn: () =>
      lutApi.run({
        dataset_id: datasetId!,
        image_ids: [imageId!],
        lut_path: lutPath,
        intensity: lutIntensity / 100,
        replace: lutReplace,
      }),
    // Bound to the job once its id exists, as upscale does above.
    onMutate: () => ({ gen: ++lutGenRef.current, imageId }),
    onSuccess: (data, _vars, run) => {
      if (data.job_id) {
        if (run) lutRunRef.current = run;
        setLutJobId(data.job_id);
        toast.success("Applying LUT…");
      }
    },
    onError: () => toast.error("Failed to start LUT grading"),
  });

  const detectMutation = useMutation({
    mutationFn: () =>
      detectionApi.run({
        dataset_id: datasetId!,
        image_ids: [imageId!],
        model: detectModel,
        task: detectTask,
        custom_prompt: detectPrompt,
        overwrite: detectOverwrite,
        min_prob: detectMinProb,
        point_prompts: detectModel === "sam2" && detectTask === "points" && samPoints.length > 0
          ? samPoints.map((p) => [p.x, p.y])
          : undefined,
        point_labels: detectModel === "sam2" && detectTask === "points" && samPoints.length > 0
          ? samPoints.map((p) => p.label)
          : undefined,
      }),
    onSuccess: (data) => {
      if (data.job_id) {
        setDetectJobIds((prev) => [...prev, data.job_id!]);
        // Points were already sent in the payload; close the modal and clear
        // SAM point state so the user can queue another run immediately.
        setShowDetectModal(false);
        setSamPointMode(false);
        setSamPoints([]);
        toast.success("Detection queued");
      } else {
        toast("No images to process");
      }
    },
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, "Failed to start detection"));
    },
  });

  const createManualMutation = useMutation({
    mutationFn: (params: { bbox: number[]; label: string; refine_with_sam: boolean }) =>
      detectionApi.createManual({ image_id: imageId!, ...params }),
    onSuccess: (data) => {
      if ("job_id" in data) {
        // SAM segmentation queued — completion effect will refresh + clear.
        setManualJobId(data.job_id);
      } else {
        // Synchronous insert — refresh and keep drawing for multi-box annotation.
        qc.invalidateQueries({ queryKey: ["image", imageId] });
        invalidateDetectionQueries(qc, datasetId);
        setPendingBox(null);
        toast.success("Detection added");
      }
    },
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, "Failed to add detection"));
    },
  });

  const refineMutation = useMutation({
    mutationFn: (params: { id: number; point_prompts: number[][]; point_labels: number[] }) =>
      detectionApi.refine(params.id, { point_prompts: params.point_prompts, point_labels: params.point_labels }),
    onSuccess: (data) => setRefineJobId(data.job_id),
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, "Failed to start refine"));
    },
  });

  const aiMutation = useMutation({
    mutationFn: (v: { imageId: string; datasetId: string }) => {
      const isOAI = aiModel.startsWith("openai_compat:");
      const parsedTemp = parseOptionalTemp(aiTemperature);
      return captioningApi.run({
        dataset_id: v.datasetId,
        image_ids: [v.imageId],
        model: resolveModelId(aiModel, aiProviderModel),
        style: aiModel.startsWith("wd14:") ? "tags" : coerceStyleForModel(aiModel, aiStyle),
        overwrite: true,
        custom_prompt: takesPrompt(aiModel) ? aiCustomPrompt : "",
        ...(!aiModel.startsWith("wd14:") && aiTargetWidth && aiTargetHeight ? { target_width: aiTargetWidth, target_height: aiTargetHeight } : {}),
        ...(aiModel.startsWith("wd14:") ? { wd14_threshold: aiWd14Threshold } : {}),
        strip_refusals: aiStripRefusals,
        strip_thinking: aiStripThinking,
        strip_underscores: aiStripUnderscores,
        strip_hedges: aiStripHedges,
        dedupe_tags: aiDedupeTags,
        save_backup: aiSaveBackup,
        ...(isOAI ? { temperature: parsedTemp, disable_thinking: aiDisableThinking } : {}),
        delimiter_mode: aiDelimiterMode,
        delimiter: aiDelimiterParts.join(""),
      });
    },
    onSuccess: (data, v) => {
      if (data.job_id) {
        dropFixUndo(v.imageId);
        setAiJob({ jobId: data.job_id, imageId: v.imageId, datasetId: v.datasetId });
      } else {
        toast("Caption already exists — generation skipped");
      }
    },
    onError: (err: unknown) => toast.error(apiErrorDetail(err, "Failed to start captioning")),
  });

  // Fix mode (#105). Every value travels in the variables, captured at click time, for
  // the same reason as `saveMutation`. A dirty draft is saved first, as merge-tags does:
  // the backend fills `{previous_caption}` from the *stored* caption, and the model must
  // see the text the user sees.
  const fixMutation = useMutation({
    mutationFn: async (v: {
      imageId: string; datasetId: string; text: string; style: string; dirty: boolean;
      model: string; note: string; targetWidth: number | null; targetHeight: number | null;
      stripRefusals: boolean; stripThinking: boolean; stripUnderscores: boolean;
      stripHedges: boolean; dedupeTags: boolean; saveBackup: boolean;
      temperature: number | null; disableThinking: boolean;
    }) => {
      if (v.dirty) {
        const saved = await captionsApi.update(v.imageId, { caption_text: v.text, caption_style: v.style });
        settleCaptionWrite(v.imageId, v.text, saved);
        invalidateCaptionReads(v.datasetId);
      }
      const isOAI = v.model.startsWith("openai_compat:");
      return captioningApi.run({
        dataset_id: v.datasetId,
        image_ids: [v.imageId],
        model: v.model,
        style: v.style || "detailed",
        overwrite: true,
        // Spelled out although `delimiter_mode: "overwrite"` already skips the tag merge:
        // a fix replaces the caption, so the old tags never come back in.
        append_tags: false,
        delimiter_mode: "overwrite",
        custom_prompt: buildFixPrompt(v.note),
        strip_refusals: v.stripRefusals,
        strip_thinking: v.stripThinking,
        strip_underscores: v.stripUnderscores,
        strip_hedges: v.stripHedges,
        dedupe_tags: v.dedupeTags,
        save_backup: v.saveBackup,
        ...(isOAI ? { temperature: v.temperature, disable_thinking: v.disableThinking } : {}),
        ...(v.targetWidth && v.targetHeight ? { target_width: v.targetWidth, target_height: v.targetHeight } : {}),
      });
    },
    onSuccess: (data, v) => {
      if (data.job_id) {
        dropFixUndo(v.imageId);
        setAiJob({ jobId: data.job_id, imageId: v.imageId, datasetId: v.datasetId, undoText: v.text });
      } else {
        toast.error("Nothing to fix — the image was not found");
      }
    },
    // The detail names the step that failed: a refused save or a refused run.
    onError: (err: unknown) => toast.error(apiErrorDetail(err, "Failed to start the fix")),
  });

  /** Open the crop tool with a fresh box, seeded when its `<img>` loads. */
  const openCrop = (pending: PercentCrop | null = null) => {
    setCropPct(undefined);
    setCropNatural(null);
    setCropPending(pending);
    setUpscaleMode(false);
    setLutMode(false);
    enterMode(null);
    setCropMode(true);
  };

  const onCropImageLoad = (e: React.SyntheticEvent<HTMLImageElement>) => {
    const w = e.currentTarget.naturalWidth;
    const h = e.currentTarget.naturalHeight;
    if (!w || !h) return;
    // The src carries `updated_at`, so any change to the row (a caption job
    // finishing, a refetch) reloads the same picture. Keep the user's box then;
    // only a new image or a new size gets a fresh one.
    if (cropPct && !cropPending && cropNatural && cropNatural.w === w && cropNatural.h === h) return;
    setCropNatural({ w, h, imageId });
    setCropPct(seedCrop(w, h, cropPending, effectiveAspect));
    setCropPending(null);
  };

  /** Reshape the box for an aspect change; Free (undefined) keeps it as it is. */
  const reshapeCrop = (nextAspect: number | undefined) => {
    if (!nextAspect || nextAspect === effectiveAspect || !cropNatural || !croppedArea) return;
    const { w, h } = cropNatural;
    setCropPct(pixelsToPercent(reshapeToAspect(croppedArea, nextAspect, w, h), w, h));
  };

  /**
   * Reshape for the Resize-to fields, which change the aspect once per
   * keystroke: typing H "1", "10", "102", "1024" passes through extreme shapes,
   * and reshaping each from the last would shrink the box to a sliver (the fit
   * step cuts the area). So every keystroke reshapes from the box as it was
   * when the field got focus, and a shape that goes back to Free restores it.
   */
  const resizeBaseRef = useRef<CropArea | null>(null);

  // The crop stage's height, measured: the image must fit under a toolbar and a
  // Box row whose heights vary (both wrap), or the bottom handles fall off the
  // pane. A callback ref, since the stage unmounts while an image loads.
  const [cropStageH, setCropStageH] = useState(0);
  const cropStageObs = useRef<ResizeObserver | null>(null);
  const cropStageRef = useCallback((el: HTMLDivElement | null) => {
    cropStageObs.current?.disconnect();
    cropStageObs.current = null;
    if (!el) return;
    const ro = new ResizeObserver(() => setCropStageH(el.clientHeight));
    ro.observe(el);
    cropStageObs.current = ro;
  }, []);

  // 16 = the stage's padding, top and bottom; the fallback covers the first
  // frame, before the observer has measured.
  const cropMaxH = cropStageH > 16 ? cropStageH - 16 : "calc(100vh - 200px)";
  const reshapeFromBase = (nextAspect: number | undefined) => {
    const base = resizeBaseRef.current ?? croppedArea;
    if (!cropNatural || !base) return;
    const { w, h } = cropNatural;
    setCropPct(pixelsToPercent(nextAspect ? reshapeToAspect(base, nextAspect, w, h) : base, w, h));
  };

  /** Set one side of the box from its number field. With an aspect locked the
   *  other side follows; the clamp keeps both inside the image. */
  const setCropSide = (side: "x" | "y" | "width" | "height", n: number) => {
    if (!cropNatural || !croppedArea) return;
    const { w, h } = cropNatural;
    const next = { ...croppedArea, [side]: n };
    if (effectiveAspect && side === "width") next.height = Math.max(1, Math.round(n / effectiveAspect));
    if (effectiveAspect && side === "height") next.width = Math.max(1, Math.round(n * effectiveAspect));
    setCropPct(pixelsToPercent(next, w, h));
  };

  /** The largest value a side's field accepts, given where the box sits now. */
  const cropSideMax = (side: "x" | "y" | "width" | "height"): number => {
    if (!cropNatural || !croppedArea) return 1;
    const { w, h } = cropNatural;
    const { x, y, width, height } = croppedArea;
    if (side === "x") return w - width;
    if (side === "y") return h - height;
    const maxW = w - x;
    const maxH = h - y;
    if (!effectiveAspect) return side === "width" ? maxW : maxH;
    // Locked: the other side must fit too.
    return side === "width"
      ? Math.max(1, Math.min(maxW, Math.floor(maxH * effectiveAspect)))
      : Math.max(1, Math.min(maxH, Math.floor(maxW / effectiveAspect)));
  };

  if (imageError && !image) {
    return (
      <div className="p-8" style={{ color: "var(--fg-mute)" }}>
        <p style={{ color: "var(--bad)", marginBottom: 12 }}>
          Image not found — it may have been deleted or moved.
        </p>
        <button
          className="btn-ghost btn-sm flex items-center gap-1.5"
          onClick={() =>
            paneGo(`/datasets/${datasetId}/gallery`, { page: "gallery", datasetId }, { replace: true })
          }
        >
          <ArrowLeft size={14} /> Back to gallery
        </button>
      </div>
    );
  }

  if (imageLoading || !image) {
    return <div className="p-8 text-fg-dim">Loading...</div>;
  }

  const isDuplicate = image.quality_flags?.is_duplicate as boolean | undefined;
  const isBlurry = image.quality_flags?.is_blurry as boolean | undefined;
  const isUniform = image.quality_flags?.is_uniform as boolean | undefined;
  const hasWatermark = image.quality_flags?.has_watermark as boolean | undefined;
  const isNsfw = image.quality_flags?.is_nsfw as boolean | undefined;
  const hasAiArtifacts = image.quality_flags?.has_ai_artifacts as boolean | undefined;
  const hasNegations = image.quality_flags?.has_negations as boolean | undefined;
  const gateRejected = image.quality_flags?.gate_rejected as boolean | undefined;
  // Scoped to the job's own image: on a neighbour the panel is idle.
  const aiJobHere = !!aiJob && aiJob.imageId === imageId;
  const aiRunning = aiJobHere && aiJobProgress?.status === "running";
  // One AI caption job at a time, on any image, from the POST's success to a terminal
  // status (`pending` and a not-yet-seen job included), as upscale and LUT below: a
  // second click would replace `aiJob`, and the first job's completion would then never
  // refresh its caption or arm Undo fix.
  const aiBusy = !!aiJob && !TERMINAL_JOB_STATUSES.has(aiJobProgress?.status ?? "");
  // Named by the job's kind, not the mode on screen, which the user can switch mid-job.
  const aiRunningLabel = aiRunning ? (aiJob!.undoText !== undefined ? "Fixing…" : "Generating…") : null;
  // Upscale and LUT hold Run from the POST's success to a terminal status,
  // `pending` and a not-yet-seen job included: one queued behind another job
  // would otherwise let a second click start a second run on the same image.
  const upscaleRunning =
    !!upscaleJobId && !TERMINAL_JOB_STATUSES.has(upscaleJobProgress?.status ?? "");
  const cropUpscaleRunning = !!cropUpscaleJobId && cropUpscaleJobProgress?.status === "running";
  const lutRunning = !!lutJobId && !TERMINAL_JOB_STATUSES.has(lutJobProgress?.status ?? "");
  const manualRunning = !!manualJobId && manualJobProgress?.status === "running";
  const refineRunning = !!refineJobId && refineJobProgress?.status === "running";
  const detections: Detection[] = image.detections ?? [];

  const onCropFromDetections = () => {
    const prefill = detectionCropPrefill(detections, hiddenLabels, image.width ?? 0, image.height ?? 0);
    if (!prefill) {
      toast("No visible detections to crop to");
      return;
    }
    // In percent of the frame the prefill was computed in, so it maps onto the
    // loaded image's natural size whatever that turns out to be.
    const pct = pixelsToPercent(prefill, image.width!, image.height!);
    if (cropMode && cropNatural) {
      setCropPct(seedCrop(cropNatural.w, cropNatural.h, pct, effectiveAspect));
    } else {
      openCrop(pct);
    }
  };

  return (
    <div className="flex h-full">
      {/* Left: image */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Wraps rather than overflowing: past its width the buttons used to run
            under the info panel (and a positioned one, the Compare menu, over it).
            The filename takes the spare width, basis 0, so it truncates first and
            the buttons wrap only when they alone no longer fit. */}
        <div className="p-3 border-b border-line flex flex-wrap items-center gap-x-3 gap-y-2">
          <button className="btn-ghost btn-sm flex items-center gap-1.5" title="Back (Backspace)" onClick={() => paneBack({ page: "gallery", datasetId: datasetId ?? "" })}>
            <ArrowLeft size={14} /> Back
          </button>

          {navCtx && currentIndex >= 0 && (
            <div className="flex items-center gap-1">
              <button
                className="btn-ghost btn-sm p-1"
                onClick={() => prevId && goTo(prevId)}
                disabled={!prevId}
                title="Previous image (←)"
              >
                <ChevronLeft size={16} />
              </button>
              {/* The denominator is this page's length; the muted third number is
                  how many images the filters match in total, live while a job
                  fills the dataset. Hidden when it would only repeat the
                  denominator — on a partial page the two are the same number, and
                  a duplicate reads as a bug. `min-w` + `nowrap` rather than the
                  old fixed `w-20`, so the `p.N` badge cannot wrap. */}
              <span
                data-testid="detail-nav-counter"
                className="text-xs text-fg-dim tabular-nums min-w-[5rem] whitespace-nowrap text-center"
                title={
                  navTotal !== undefined && navTotal > navCtx.ids.length
                    ? `Image ${currentIndex + 1} of ${navCtx.ids.length} on this page · ${navTotal} match the current filters`
                    : `Image ${currentIndex + 1} of ${navCtx.ids.length}`
                }
              >
                {currentIndex + 1} / {navCtx.ids.length}
                {navTotal !== undefined && navTotal > navCtx.ids.length && (
                  <span className="ml-1 text-fg-soft">· {navTotal}</span>
                )}
                {navCtx.page > 1 && <span className="ml-1 text-fg-soft">p.{navCtx.page}</span>}
              </span>
              <button
                className="btn-ghost btn-sm p-1"
                onClick={() => nextId && goTo(nextId)}
                disabled={!nextId}
                title="Next image (→)"
              >
                <ChevronRight size={16} />
              </button>
            </div>
          )}

          <span className="text-sm text-fg-mute truncate flex-1 basis-0 min-w-0">{image.filename}</span>
          <button
            className={`btn-sm flex items-center gap-1.5 ${isImageSelected ? "btn-primary" : "btn-ghost"}`}
            onClick={() => toggle(imageId!, datasetId ?? "")}
            title={isImageSelected ? "Deselect (Space)" : "Select (Space)"}
          >
            {isImageSelected ? <CheckSquare size={14} /> : <Square size={14} />}
            {isImageSelected ? "Selected" : "Select"}
          </button>
          <MenuButton
            label={<><SquareSplitHorizontal size={14} /> Compare</>}
            align="right"
            className="btn-ghost btn-sm flex items-center gap-1.5"
            title="Compare this image with others (in the next pane in split view)"
            testId="detail-compare-menu"
            actions={compareActions}
          />
          {(image?.detections?.length ?? 0) > 0 && !cropMode && (
            <button
              className={`btn-sm flex items-center gap-1.5 ${overlayVisible ? "btn-primary" : "btn-ghost"}`}
              onClick={() => setOverlayVisible((v) => !v)}
              title={overlayVisible ? "Hide detection boxes" : "Show detection boxes"}
            >
              {overlayVisible ? <Eye size={14} /> : <EyeOff size={14} />}
              Boxes
            </button>
          )}
          {!cropMode && (
            <button
              className={`btn-sm flex items-center gap-1.5 ${drawMode ? "btn-primary" : "btn-ghost"}`}
              onClick={() => enterMode(drawMode ? null : "draw")}
              title={drawMode ? "Exit draw mode" : "Draw a detection box by hand"}
            >
              <BoxSelect size={14} /> {drawMode ? "Drawing" : "Draw Box"}
            </button>
          )}
          {!cropMode && detectModel === "sam2" && detectTask === "points" && (
            <button
              className={`btn-sm flex items-center gap-1.5 ${samPointMode ? "btn-primary" : "btn-ghost"}`}
              // Deactivating points mode must NOT clear the placed points — they
              // survive a plain toggle-off (invariant: points are cleared only by
              // the Clear button, switching to another mode, job completion, or
              // navigation). So toggle off with setSamPointMode(false), not
              // enterMode(null) which would wipe them.
              onClick={() => (samPointMode ? setSamPointMode(false) : enterMode("points"))}
              title={samPointMode ? "Deactivate point prompt mode (click=foreground, right-click=background)" : "Activate point prompt mode"}
            >
              <Crosshair size={14} />
              {samPointMode ? `Points (${samPoints.length})` : "SAM Points"}
            </button>
          )}
          {!cropMode && detectModel === "sam2" && detectTask === "points" && samPoints.length > 0 && (
            <button
              className="btn-sm btn-ghost"
              onClick={() => setSamPoints([])}
              title="Clear all SAM points"
              style={{ fontSize: 11 }}
            >
              Clear
            </button>
          )}
          <button
            className={`btn-sm flex items-center gap-1.5 ${cropMode ? "btn-primary" : "btn-ghost"}`}
            onClick={() => (cropMode ? setCropMode(false) : openCrop())}
          >
            <Crop size={14} /> {cropMode ? "Cancel Crop" : "Crop"}
          </button>
          {(image?.detections?.length ?? 0) > 0 && !cropMode && (
            <button
              className="btn-sm btn-ghost flex items-center gap-1.5"
              onClick={() => setShowCropDetect(true)}
              title="Crop this image to its detected subjects"
            >
              <Focus size={14} /> Crop to Subject
            </button>
          )}
          {(image?.detections?.length ?? 0) > 0 && !cropMode && (
            <button
              className="btn-sm btn-ghost flex items-center gap-1.5"
              onClick={() => setShowInpaint(true)}
              title="Paint this image's detected regions out (watermark removal)"
            >
              <Eraser size={14} /> Remove Watermark
            </button>
          )}
          <button
            className={`btn-sm flex items-center gap-1.5 ${upscaleMode ? "btn-primary" : "btn-ghost"}`}
            onClick={() => { setUpscaleMode((v) => !v); setCropMode(false); setLutMode(false); enterMode(null); }}
            disabled={upscaleRunning || cropUpscaleRunning}
          >
            <Maximize2 size={14} /> {upscaleMode ? "Cancel" : "Upscale"}
          </button>
          <button
            className={`btn-sm flex items-center gap-1.5 ${lutMode ? "btn-primary" : "btn-ghost"}`}
            onClick={() => { setLutMode((v) => !v); setCropMode(false); setUpscaleMode(false); enterMode(null); }}
            disabled={lutRunning}
          >
            <Palette size={14} /> {lutMode ? "Cancel" : "LUT"}
          </button>
          {datasetId && imageId && (
            <button
              className="btn-ghost btn-sm flex items-center gap-1.5"
              data-testid="ask-analyst-button"
              onClick={() => {
                const left = attachToChat(datasetId, [imageId]);
                if (left > 0) toast(`${MAX_ATTACHED} images fit in one message; this one was not attached.`);
                openChatBeside(datasetId);
              }}
              title="Attach this image to a message to the analyst"
            >
              <MessageSquarePlus size={14} /> Ask the analyst
            </button>
          )}
          <PageGuide page="image-detail" />
          {cropMode && (
            <>
              <select
                className="input w-28"
                value={aspect ?? ""}
                disabled={owNum > 0 && ohNum > 0}
                title={(owNum > 0 && ohNum > 0) ? "Aspect ratio set by W×H" : undefined}
                aria-label="Crop aspect ratio"
                onChange={(e) => {
                  const next = e.target.value ? Number(e.target.value) : undefined;
                  setAspect(next);
                  reshapeCrop(next);
                }}
              >
                <option value="">Free</option>
                {ASPECT_PRESETS.map(({ label, value }) => (
                  <option key={label} value={value}>{label}</option>
                ))}
              </select>
              <label className="flex items-center gap-1.5 text-sm cursor-pointer select-none">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={cropReplace}
                  onChange={(e) => setCropReplace(e.target.checked)}
                />
                Replace
              </label>
              {/* Crop + upscale toggle */}
              {upscaleModels.length > 0 && (
                <div style={{ display: "flex", alignItems: "center", gap: 6, borderLeft: "1px solid var(--line)", paddingLeft: 8 }}>
                  <select
                    className="input"
                    style={{ width: 148 }}
                    value={cropUpscaleModel}
                    onChange={(e) => setCropUpscaleModel(e.target.value)}
                  >
                    <option value="">No upscale</option>
                    {upscaleModelOptions}
                  </select>
                  {cropUpscaleModel && (
                    <>
                      <input
                        type="number"
                        min="1"
                        className="input"
                        style={{ width: 64 }}
                        placeholder="W px"
                        value={cropUpscaleTargetW}
                        onChange={(e) => setCropUpscaleTargetW(e.target.value)}
                      />
                      <span style={{ color: "var(--fg-mute)", fontSize: 13 }}>×</span>
                      <input
                        type="number"
                        min="1"
                        className="input"
                        style={{ width: 64 }}
                        placeholder="H px"
                        value={cropUpscaleTargetH}
                        onChange={(e) => setCropUpscaleTargetH(e.target.value)}
                      />
                    </>
                  )}
                </div>
              )}
              <button
                className="btn-primary btn-sm"
                onClick={() => cropMutation.mutate()}
                disabled={!croppedArea || cropMutation.isPending || cropUpscaleRunning}
              >
                {(() => {
                  if (cropUpscaleRunning) return "Upscaling…";
                  if (cropMutation.isPending) return "Saving…";
                  if (cropUpscaleModel) return "Crop & Upscale";
                  return cropReplace ? "Apply Crop" : "Save Crop";
                })()}
              </button>
            </>
          )}
          {/* Standalone upscale controls */}
          {upscaleMode && (
            <>
              <select
                className="input"
                style={{ width: 160 }}
                value={upscaleModel}
                onChange={(e) => setUpscaleModel(e.target.value)}
              >
                <option value="">— select model —</option>
                {upscaleModelOptions}
              </select>
              <label className="flex items-center gap-1.5 text-sm cursor-pointer">
                <input
                  type="checkbox"
                  checked={upscaleReplace}
                  onChange={(e) => setUpscaleReplace(e.target.checked)}
                />
                Replace
              </label>
              <input
                type="number"
                min="1"
                className="input"
                style={{ width: 68 }}
                placeholder="W px"
                value={upscaleTargetW}
                onChange={(e) => setUpscaleTargetW(e.target.value)}
              />
              <span style={{ color: "var(--fg-mute)", fontSize: 13 }}>×</span>
              <input
                type="number"
                min="1"
                className="input"
                style={{ width: 68 }}
                placeholder="H px"
                value={upscaleTargetH}
                onChange={(e) => setUpscaleTargetH(e.target.value)}
              />
              <button
                className="btn-primary btn-sm flex items-center gap-1.5"
                onClick={() => upscaleMutation.mutate()}
                disabled={!upscaleModel || upscaleRunning || upscaleMutation.isPending}
              >
                <Maximize2 size={13} />
                {upscaleRunning ? `${upscaleJobProgress?.percent?.toFixed(0) ?? 0}%` : "Run"}
              </button>
            </>
          )}
          {/* LUT controls */}
          {lutMode && (
            <>
              <select
                className="input"
                style={{ width: 160 }}
                value={lutPath}
                onChange={(e) => setLutPath(e.target.value)}
              >
                <option value="">— select LUT —</option>
                {lutModels.map((m) => (
                  <option key={m.path} value={m.path}>{m.name} ({m.format})</option>
                ))}
              </select>
              <label className="flex items-center gap-1.5 text-sm" style={{ minWidth: 80 }}>
                <input
                  type="range"
                  min={0}
                  max={100}
                  value={lutIntensity}
                  onChange={(e) => setLutIntensity(Number(e.target.value))}
                  style={{ width: 72 }}
                />
                {lutIntensity}%
              </label>
              <label className="flex items-center gap-1.5 text-sm cursor-pointer">
                <input
                  type="checkbox"
                  checked={lutReplace}
                  onChange={(e) => setLutReplace(e.target.checked)}
                />
                Replace
              </label>
              <button
                className="btn-primary btn-sm flex items-center gap-1.5"
                onClick={() => lutMutation.mutate()}
                disabled={!lutPath || lutRunning || lutMutation.isPending}
              >
                <Palette size={13} />
                {lutRunning ? `${lutJobProgress?.percent?.toFixed(0) ?? 0}%` : "Run"}
              </button>
            </>
          )}

          {/* Pending manual box → label + optional SAM segmentation */}
          {pendingBox && !cropMode && (
            <>
              <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>New box:</span>
              <input
                className="input"
                style={{ width: 160 }}
                placeholder="Label"
                value={manualLabel}
                onChange={(e) => setManualLabel(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && manualLabel.trim() && !manualRunning) {
                    createManualMutation.mutate({ bbox: [pendingBox.x1, pendingBox.y1, pendingBox.x2, pendingBox.y2], label: manualLabel.trim(), refine_with_sam: manualRefineSam });
                  }
                  if (e.key === "Escape") setPendingBox(null);
                }}
                autoFocus
              />
              <label className="flex items-center gap-1.5 text-sm cursor-pointer" title="Segment the drawn box with SAM 2 (GPU host only)">
                <input type="checkbox" checked={manualRefineSam} onChange={(e) => setManualRefineSam(e.target.checked)} />
                Refine with SAM
              </label>
              <button
                className="btn-primary btn-sm flex items-center gap-1.5"
                onClick={() => createManualMutation.mutate({ bbox: [pendingBox.x1, pendingBox.y1, pendingBox.x2, pendingBox.y2], label: manualLabel.trim(), refine_with_sam: manualRefineSam })}
                disabled={!manualLabel.trim() || manualRunning || createManualMutation.isPending}
              >
                {manualRunning ? "Segmenting…" : "Add"}
              </button>
              <button className="btn-ghost btn-sm" onClick={() => setPendingBox(null)} disabled={manualRunning}>Cancel</button>
            </>
          )}

          {/* Mask refine strip */}
          {refineTarget && !cropMode && (
            <>
              <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>
                Refining <strong style={{ color: "var(--fg)" }}>{refineTarget.label}</strong> — click fg / right-click bg ({samPoints.length})
              </span>
              <button
                className="btn-primary btn-sm"
                onClick={() => refineMutation.mutate({ id: refineTarget.id, point_prompts: samPoints.map((p) => [p.x, p.y]), point_labels: samPoints.map((p) => p.label) })}
                disabled={samPoints.length === 0 || refineRunning || refineMutation.isPending}
              >
                {refineRunning ? "Refining…" : "Apply"}
              </button>
              <button className="btn-ghost btn-sm" onClick={() => enterMode(null)} disabled={refineRunning}>Cancel</button>
            </>
          )}
        </div>

        {cropMode && (
          // The box in source pixels, editable, and the optional output size.
          // Its own row: the toolbar above is already full when crop + upscale
          // is open.
          <div
            className="px-3 py-2 border-b border-line flex items-center gap-2 flex-wrap"
            style={{ fontSize: 13, color: "var(--fg-mute)" }}
          >
            <span>Box</span>
            {(["x", "y", "width", "height"] as const).map((side) => (
              <label key={side} className="flex items-center gap-1">
                {side === "width" ? "W" : side === "height" ? "H" : side.toUpperCase()}
                <NumberField
                  className="input"
                  style={{ width: 76 }}
                  aria-label={`Crop ${side === "width" ? "w" : side === "height" ? "h" : side}`}
                  min={side === "x" || side === "y" ? 0 : 1}
                  max={cropSideMax(side)}
                  disabled={!croppedArea}
                  value={croppedArea?.[side] ?? 0}
                  clamp={(n) => Math.min(Math.max(Math.round(n), side === "x" || side === "y" ? 0 : 1), cropSideMax(side))}
                  onCommit={(n) => setCropSide(side, n)}
                />
              </label>
            ))}
            {cropNatural && (
              <span title="The image's full size">of {cropNatural.w}×{cropNatural.h}</span>
            )}
            <span style={{ borderLeft: "1px solid var(--line)", height: 18, margin: "0 4px" }} />
            <span title="Resize the cropped image to this size. Fill in both to lock the box to that shape.">
              Resize to
            </span>
            <input
              type="number"
              min="1"
              className="input"
              style={{ width: 68 }}
              placeholder="W px"
              aria-label="Resize crop to width"
              value={outputWidth}
              onFocus={() => { resizeBaseRef.current = croppedArea; }}
              onChange={(e) => {
                const newW = e.target.value;
                setOutputWidth(newW);
                const w = parseInt(newW);
                reshapeFromBase(w > 0 && ohNum > 0 ? w / ohNum : aspect);
              }}
            />
            <span>×</span>
            <input
              type="number"
              min="1"
              className="input"
              style={{ width: 68 }}
              placeholder="H px"
              aria-label="Resize crop to height"
              value={outputHeight}
              onFocus={() => { resizeBaseRef.current = croppedArea; }}
              onChange={(e) => {
                const newH = e.target.value;
                setOutputHeight(newH);
                const h = parseInt(newH);
                reshapeFromBase(owNum > 0 && h > 0 ? owNum / h : aspect);
              }}
            />
          </div>
        )}

        <div className="flex-1 relative bg-black/40">
          {cropMode ? (
            <div
              ref={cropStageRef}
              style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", padding: 8 }}
            >
              <ReactCrop
                crop={cropPct}
                onChange={(_, pct) => setCropPct(pct)}
                aspect={effectiveAspect}
                keepSelection
                ruleOfThirds
                minWidth={8}
                minHeight={8}
                style={{
                  maxHeight: cropMaxH,
                  "--rc-focus-color": "var(--focus-ring)",
                } as React.CSSProperties}
              >
                <img
                  src={imagesApi.fileUrlVersioned(imageId!, image.updated_at)}
                  alt={image.filename}
                  onLoad={onCropImageLoad}
                  style={{ display: "block", maxWidth: "100%", maxHeight: cropMaxH }}
                />
              </ReactCrop>
            </div>
          ) : (
            <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center" }}>
              <div style={{ position: "relative", maxWidth: "100%", maxHeight: "100%", lineHeight: 0 }}>
                <img
                  src={imagesApi.fileUrlVersioned(imageId!, image.updated_at)}
                  alt={image.filename}
                  style={{ display: "block", maxWidth: "100%", maxHeight: "calc(100vh - 120px)", objectFit: "contain" }}
                />
                {((overlayVisible && detections.length > 0) || samPoints.length > 0 || drawRect || pendingBox || refineTarget) && image.width && image.height && (
                  <svg
                    viewBox={`0 0 ${image.width} ${image.height}`}
                    preserveAspectRatio="xMidYMid meet"
                    style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none" }}
                  >
                    {(() => {
                      const maxDim = Math.max(image.width!, image.height!);
                      const strokeW = maxDim * 0.004;
                      const fontSize = maxDim * 0.018;
                      const ptR = maxDim * 0.012;
                      // While refining, show only the target detection (others dimmed away).
                      const detBoxes = refineTarget
                        ? detections.filter((d) => d.id === refineTarget.id)
                        : overlayVisible ? detections.filter((det) => !hiddenLabels.has(det.label)) : [];
                      const live = drawRect ?? pendingBox;
                      return (
                        <>
                          {detBoxes.map((det) => {
                            const [x1, y1, x2, y2] = det.bbox;
                            const rx = x1 * image.width!;
                            const ry = y1 * image.height!;
                            const rw = (x2 - x1) * image.width!;
                            const rh = (y2 - y1) * image.height!;
                            const color = labelColor(det.label);
                            const maskOpacity = refineTarget ? 0.5 : 0.3;
                            return (
                              <g key={det.id}>
                                {det.mask && (() => {
                                  try {
                                    const parsed: {polygons: number[][][]} = JSON.parse(det.mask);
                                    return parsed.polygons.map((poly, pi) => {
                                      const pts = poly.map(([px, py]) =>
                                        `${px * image.width!},${py * image.height!}`
                                      ).join(" ");
                                      return <polygon key={pi} points={pts} fill={color} fillOpacity={maskOpacity} stroke="none" />;
                                    });
                                  } catch { return null; }
                                })()}
                                <rect x={rx} y={ry} width={rw} height={rh} fill="none" stroke={color} strokeWidth={strokeW} />
                                <rect x={rx} y={ry - fontSize * 1.4} width={rw} height={fontSize * 1.4} fill={color} opacity={0.85} />
                                <text x={rx + 4} y={ry - fontSize * 0.3} fill="black" fontSize={fontSize} fontWeight="600" fontFamily="system-ui,sans-serif">
                                  {det.label}
                                </text>
                              </g>
                            );
                          })}
                          {live && (() => {
                            const rx = Math.min(live.x1, live.x2) * image.width!;
                            const ry = Math.min(live.y1, live.y2) * image.height!;
                            const rw = Math.abs(live.x2 - live.x1) * image.width!;
                            const rh = Math.abs(live.y2 - live.y1) * image.height!;
                            return <rect x={rx} y={ry} width={rw} height={rh} fill="none" stroke="white" strokeWidth={strokeW} strokeDasharray={`${strokeW * 3} ${strokeW * 2}`} />;
                          })()}
                          {samPoints.map((pt, idx) => (
                            <g key={`sampt-${idx}`}>
                              <circle
                                cx={pt.x * image.width!}
                                cy={pt.y * image.height!}
                                r={ptR}
                                fill={pt.label === 1 ? "#4ade80" : "#f87171"}
                                stroke="white"
                                strokeWidth={strokeW * 0.6}
                              />
                            </g>
                          ))}
                        </>
                      );
                    })()}
                  </svg>
                )}
                {(samPointMode || refineTarget) && image.width && image.height && (
                  <div
                    style={{ position: "absolute", inset: 0, cursor: "crosshair", zIndex: 10 }}
                    onClick={(e) => {
                      const rect = (e.currentTarget as HTMLDivElement).getBoundingClientRect();
                      const x = (e.clientX - rect.left) / rect.width;
                      const y = (e.clientY - rect.top) / rect.height;
                      setSamPoints((prev) => [...prev, { x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000, label: 1 }]);
                    }}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      const rect = (e.currentTarget as HTMLDivElement).getBoundingClientRect();
                      const x = (e.clientX - rect.left) / rect.width;
                      const y = (e.clientY - rect.top) / rect.height;
                      setSamPoints((prev) => [...prev, { x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000, label: 0 }]);
                    }}
                  />
                )}
                {drawMode && !pendingBox && image.width && image.height && (
                  <div
                    style={{ position: "absolute", inset: 0, cursor: "crosshair", zIndex: 10 }}
                    onMouseDown={(e) => {
                      const rect = (e.currentTarget as HTMLDivElement).getBoundingClientRect();
                      const x = (e.clientX - rect.left) / rect.width;
                      const y = (e.clientY - rect.top) / rect.height;
                      drawStart.current = { x, y };
                      setDrawRect({ x1: x, y1: y, x2: x, y2: y });
                    }}
                    onMouseMove={(e) => {
                      if (!drawStart.current) return;
                      const rect = (e.currentTarget as HTMLDivElement).getBoundingClientRect();
                      const x = Math.min(Math.max((e.clientX - rect.left) / rect.width, 0), 1);
                      const y = Math.min(Math.max((e.clientY - rect.top) / rect.height, 0), 1);
                      setDrawRect({ x1: drawStart.current.x, y1: drawStart.current.y, x2: x, y2: y });
                    }}
                    onMouseUp={() => {
                      const r = drawRect;
                      drawStart.current = null;
                      if (r && Math.abs(r.x2 - r.x1) >= 0.005 && Math.abs(r.y2 - r.y1) >= 0.005) {
                        setPendingBox({
                          x1: Math.min(r.x1, r.x2), y1: Math.min(r.y1, r.y2),
                          x2: Math.max(r.x1, r.x2), y2: Math.max(r.y1, r.y2),
                        });
                        setManualLabel("");
                      }
                      setDrawRect(null);
                    }}
                    onMouseLeave={() => { drawStart.current = null; setDrawRect(null); }}
                  />
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Right: metadata + caption panel */}
      <div className="w-80 bg-surface-card border-l border-line flex flex-col overflow-y-auto">
        {/* Meta */}
        <div className="p-4 border-b border-line space-y-2">
          <h3 className="font-medium text-sm text-fg uppercase tracking-wide">Image Info</h3>
          <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
            <span className="text-fg-dim">Dimensions</span>
            <span>{image.width}×{image.height}</span>
            <span className="text-fg-dim">Size</span>
            <span>{formatSize(image.file_size_bytes)}</span>
            <span className="text-fg-dim">Format</span>
            <span>{image.format}</span>
            <span className="text-fg-dim">Filename</span>
            <span className="min-w-0">
              {renameMode ? (
                <span className="flex items-center gap-1">
                  <input
                    className="input"
                    style={{ fontSize: 11, height: 22, padding: "0 4px", flex: 1, minWidth: 0 }}
                    value={renameStem}
                    onChange={(e) => setRenameStem(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && renameStem.trim()) renameMutation.mutate();
                      if (e.key === "Escape") setRenameMode(false);
                    }}
                    autoFocus
                  />
                  <button className="icon-btn" style={{ width: 20, height: 20 }} onClick={() => renameMutation.mutate()} disabled={!renameStem.trim() || renameMutation.isPending}>
                    <Save size={11} />
                  </button>
                  <button className="icon-btn" style={{ width: 20, height: 20 }} onClick={() => setRenameMode(false)}>✕</button>
                </span>
              ) : (
                <span className="flex items-center gap-1 min-w-0">
                  <span className="truncate font-mono" style={{ fontSize: 11 }}>{image.filename}</span>
                  {image.is_auto_named && <span className="badge dot" title="Auto-named from caption">auto</span>}
                  <button
                    className="icon-btn"
                    style={{ width: 18, height: 18, opacity: 0.5 }}
                    title="Rename"
                    onClick={() => { setRenameStem(image.filename.replace(/\.[^.]+$/, "")); setRenameMode(true); }}
                  >
                    <Pencil size={11} />
                  </button>
                </span>
              )}
            </span>
            {image.aesthetic_score !== null && (
              <>
                <span className="text-fg-dim">Aesthetic</span>
                <span className={image.aesthetic_score >= 6 ? "text-accent-text" : image.aesthetic_score >= 4 ? "text-warn" : "text-bad"}>
                  {image.aesthetic_score?.toFixed(2)}/10
                </span>
              </>
            )}
            {image.blur_score !== null && (
              <>
                <span className="text-fg-dim">Blur score</span>
                <span>{image.blur_score?.toFixed(1)}</span>
              </>
            )}
            {image.uniformity_score !== null && image.uniformity_score !== undefined && (
              <>
                <span className="text-fg-dim">Uniformity</span>
                <span className={isUniform ? "text-orange" : ""}>
                  {image.uniformity_score.toFixed(1)}{isUniform ? " (flat)" : ""}
                </span>
              </>
            )}
            {image.watermark_score !== null && image.watermark_score !== undefined && (
              <>
                <span className="text-fg-dim">Watermark</span>
                <span className={hasWatermark ? "text-info" : "text-fg"}>
                  {(image.watermark_score * 100).toFixed(0)}%
                </span>
              </>
            )}
            {image.nsfw_score !== null && image.nsfw_score !== undefined && (
              <>
                <span className="text-fg-dim">NSFW</span>
                <span className={isNsfw ? "text-bad" : "text-fg"}>
                  {(image.nsfw_score * 100).toFixed(0)}%{isNsfw ? " ⚠" : ""}
                </span>
              </>
            )}
            {image.color_score !== null && image.color_score !== undefined && (
              <>
                <span className="text-fg-dim">Colorfulness</span>
                <span>{image.color_score.toFixed(1)}</span>
              </>
            )}
            {image.saturation_score !== null && image.saturation_score !== undefined && (
              <>
                <span className="text-fg-dim">Saturation</span>
                <span>{(image.saturation_score * 100).toFixed(0)}%</span>
              </>
            )}
            {image.luminance_score !== null && image.luminance_score !== undefined && (
              <>
                <span className="text-fg-dim">Brightness</span>
                <span>{(image.luminance_score * 100).toFixed(0)}%</span>
              </>
            )}
          </div>

          {/* Style match. Below the grid rather than a row inside it: the grid is a
              two-column list of one-line facts, and a raw cosine needs a percentile,
              the run that produced it and its references before it means anything. */}
          <StyleMatchPanel
            score={image.style_similarity_score}
            stale={image.scores_stale}
            distribution={styleDistribution}
            datasetId={datasetId}
            imageId={image.id}
            onOpenImage={(refId) =>
              paneGo(`/datasets/${datasetId}/image/${refId}`, { page: "image-detail", datasetId: datasetId!, imageId: refId })
            }
          />

          {/* Frame lineage. Without it, a frame moved out of its extraction
              subfolder can no longer say where it came from. */}
          {image.source_video_id && (
            <div className="text-xs text-fg-dim flex items-center gap-1 flex-wrap mt-1">
              <span>From</span>
              <button
                className="btn-ghost btn-sm"
                style={{ padding: "0 4px", fontSize: 11 }}
                onClick={() =>
                  paneGo(`/datasets/${datasetId}/video/${image.source_video_id}`, {
                    page: "video-detail", datasetId, videoId: image.source_video_id!,
                  })
                }
              >
                <span className="font-mono">{sourceVideo?.filename ?? "source video"}</span>
              </button>
              {image.source_timestamp_ms !== null && image.source_timestamp_ms !== undefined && (
                <span>· {formatDuration(image.source_timestamp_ms)}</span>
              )}
              {image.source_shot_index !== null && image.source_shot_index !== undefined && (
                <span>· shot {image.source_shot_index}</span>
              )}
              {/* The reverse-direction affordance: from one frame to every sibling
                  this video produced, wherever curation has since filed them. */}
              <span>·</span>
              <button
                className="btn-ghost btn-sm"
                style={{ padding: "0 4px", fontSize: 11 }}
                onClick={() =>
                  paneGo(`/datasets/${datasetId}/gallery?source_video_id=${image.source_video_id}`, {
                    page: "gallery", datasetId, sourceVideoId: image.source_video_id!,
                  })
                }
              >
                all frames
              </button>
              {/* Pass 2, from the one place that already knows this image is a
                  frame. The form still asks the server what it can do — the row
                  proves lineage, not that the video is still on disk or that the
                  pixels have not since been edited in place. */}
              <span>·</span>
              <button
                className="btn-ghost btn-sm"
                style={{ padding: "0 4px", fontSize: 11 }}
                onClick={() => setShowReextract(true)}
                title="Re-cut this frame from the source video at full resolution"
              >
                re-extract
              </button>
            </div>
          )}

          {image.dino_layer_scores && Object.keys(image.dino_layer_scores).length > 0 ? (
            <DinoLayerBreakdown
              scores={image.dino_layer_scores}
              // Only an all-layers run writes `dino_layer_scores`; after a single-layer
              // run the bars are an older run's, so no bar is the stored score.
              storedLayer={styleDistribution?.run?.embedding_type?.endsWith("_all_layers")
                ? styleDistribution.run.dino_layer ?? null
                : null}
            />
          ) : image.has_dino_layer_embeddings ? (
            <p className="text-[11px] text-fg opacity-50 mt-1">
              Per-layer embeddings stored — run style similarity with "All layers" to score them.
            </p>
          ) : null}

          {/* Quality flags. `scores_stale` is not one of them — it qualifies all
              of them, so it renders here and must be in the row's condition too,
              or an image whose only marker is the stale bit shows nothing. */}
          {(isDuplicate === true || isBlurry === true || isUniform === true || hasWatermark === true || isNsfw === true || hasAiArtifacts === true || hasNegations === true || gateRejected === true || image?.scores_stale === true) && (
            <div className="flex gap-2 flex-wrap mt-2">
              {isNsfw === true && <span className="badge-red flex items-center gap-1"><EyeOff size={10} />NSFW</span>}
              {gateRejected === true && <span className="badge-red flex items-center gap-1" title="A run's quality gate rejected this image"><AlertTriangle size={10} />Rejected by gate</span>}
              {hasAiArtifacts === true && <span className="badge-yellow flex items-center gap-1" title="Caption contained thinking blocks, hedging phrases, or hit the token limit"><QualityFlagIcon flag="has_ai_artifacts" size={10} />AI artifacts</span>}
              {hasNegations === true && <span className="badge-yellow flex items-center gap-1" title="Prose caption contains negative visual-absence phrasing"><QualityFlagIcon flag="has_negations" size={10} />Negative phrasing</span>}
              {isBlurry === true && <span className="badge-yellow flex items-center gap-1"><AlertTriangle size={10} />Blurry</span>}
              {isDuplicate === true && <span className="badge-yellow flex items-center gap-1"><Copy size={10} />Duplicate</span>}
              {isUniform === true && <span className="badge-orange flex items-center gap-1"><AlertTriangle size={10} />Near-uniform</span>}
              {hasWatermark === true && <span className="badge-blue flex items-center gap-1"><Type size={10} />Watermark</span>}
              {image?.scores_stale === true && (
                <span
                  className="badge-yellow flex items-center gap-1"
                  title="Edited in place after scoring. Re-run quality scoring to refresh."
                >
                  <AlertTriangle size={10} />Scores stale
                </span>
              )}
            </div>
          )}

          {/* Detections panel */}
          <DetectionsPanel
            imageId={imageId!}
            datasetId={datasetId ?? ""}
            detections={detections}
            hiddenLabels={hiddenLabels}
            onToggleLabel={(label) => setHiddenLabels((prev) => {
              const next = new Set(prev);
              if (next.has(label)) next.delete(label); else next.add(label);
              return next;
            })}
            onOpenDetectModal={() => setShowDetectModal(true)}
            onStartRefine={(det) => enterMode("refine", det)}
            onCropFromDetections={onCropFromDetections}
            refineTargetId={refineTarget?.id ?? null}
            busy={manualRunning || refineRunning}
          />

          {/* Labels — remounted on navigation like ProvenancePanel below, so the
              "add" popover never carries a pending choice across an arrow-key
              navigation. The key is **prefixed**: `ProvenancePanel` is a sibling
              in this same children array and already uses a bare `image.id`, and
              two siblings sharing one key is a reconciliation error that renders
              the panel twice rather than warning about it. */}
          <LabelsPanel
            key={`labels-${image.id}`}
            imageId={image.id}
            labelIds={image.label_ids ?? []}
            open={labelsOpen}
            onToggleOpen={() => setLabelsOpen((v) => !v)}
          />

          <AttributesPanel
            key={`attrs-${image.id}`}
            datasetId={image.dataset_id}
            imageId={image.id}
            attributes={image.attributes}
            open={attributesOpen}
            onToggleOpen={() => setAttributesOpen((v) => !v)}
          />

          {/* AI generation metadata */}
          {image.generation_metadata && (
            <GenerationMetadata metadata={image.generation_metadata} filename={image.filename} />
          )}

          {/* Source & license provenance */}
          {/* Remount on navigation: the panel's draft state is seeded when the
              editor opens and deliberately never re-synced from props, so without
              a key an open editor would carry the previous image's draft over. */}
          <ProvenancePanel key={image.id} image={image} />
        </div>

        {/* Caption */}
        <div className="p-4 flex-1 space-y-3">
          <h3 className="font-medium text-sm text-fg uppercase tracking-wide">Caption</h3>

          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="label !mb-0">Caption Text</label>
              <span
                className={`text-xs tabular-nums ${captionStats.tokenColor}`}
                data-testid="caption-token-count"
                title={dataset?.caption_token_limit
                  ? `Limit: ${tokenLimit} tokens (set on the dataset)`
                  : `Limit: ${tokenLimit} tokens (CLIP; the dataset sets none)`}
              >
                {captionStats.words} words · {captionStats.tokens ?? "…"} tokens
              </span>
            </div>
            <textarea
              ref={captionRef}
              className="input resize-none overflow-hidden"
              style={{
                minHeight: "8rem",
                ...(captionDragActive
                  ? { borderColor: "var(--accent)", boxShadow: "0 0 0 1px var(--accent)", background: "var(--accent-glow)" }
                  : {}),
              }}
              value={captionText}
              onChange={(e) => {
                setDraft({ imageId: imageId!, text: e.target.value });
                setSynSel(null); // typing closes the synonym card
              }}
              onSelect={(e) => {
                if (!synonymsEnabled) return;
                const el = e.currentTarget;
                const span = selectedWord(el.value, el.selectionStart, el.selectionEnd);
                // Only a new word replaces the card; a collapsed caret leaves it alone.
                // A double-click's first press collapses the old selection, and closing
                // the card there made the panel shorter between the two clicks: scrolled
                // near the bottom, the scroll clamped and the second click hit another word.
                if (span) setSynSel({ imageId: imageId!, span, word: span.text });
              }}
              onKeyDown={(e) => {
                // The page's window listener leaves a text field's Escape alone, so
                // this one closes the card and nothing else.
                if (e.key === "Escape" && syn) {
                  e.preventDefault();
                  setSynSel(null);
                }
              }}
              onDragOver={(e) => {
                if (Array.from(e.dataTransfer.items || []).some((it) => it.kind === "file")) {
                  e.preventDefault();
                  if (!captionDragActive) setCaptionDragActive(true);
                }
              }}
              onDragLeave={() => setCaptionDragActive(false)}
              onDrop={handleCaptionFileDrop}
              placeholder="Natural language description... (or drop a .txt file here)"
            />
            {syn && (
              <SynonymCard
                key={`synonyms-${image.id}`}
                span={syn.span}
                word={syn.word}
                captionText={captionText}
                onSwap={(text, span) => {
                  // The card stays, on the same list, pointed at the word now in the box:
                  // closing it shrank the panel and the scroll clamped (as between the two
                  // presses of a double-click), and re-pointing the span is what stops a
                  // second swap garbling "blond" → "blonde" into "blondee".
                  setDraft({ imageId: imageId!, text });
                  setSynSel((s) => (s ? { ...s, span } : s));
                  // After React has written the new value, which moves the caret to the
                  // end. `preventScroll`: focusing must not scroll the panel either.
                  requestAnimationFrame(() => {
                    const el = captionRef.current;
                    if (!el) return;
                    // setSelectionRange scrolls the caret into view; the word is
                    // already where the user clicked it, so the panel stays put.
                    keepScroll(el, () => {
                      el.focus({ preventScroll: true });
                      el.setSelectionRange(span.end, span.end);
                    });
                  });
                }}
                onClose={closeSynonyms}
                textareaRef={captionRef}
              />
            )}
          </div>

          <button
            className="btn-primary w-full flex items-center justify-center gap-2"
            onClick={() => saveMutation.mutate({ id: imageId!, datasetId, text: captionText, style: captionStyle })}
            disabled={!captionDirty || saveMutation.isPending}
          >
            <Save size={14} /> Save
          </button>

          <CaptionCheckLine image={image} />
          <CaptionCheckButton
            datasetId={datasetId!}
            imageId={imageId!}
            hasCaption={!!captionData?.caption_text?.trim()}
            dirty={captionDirty}
            hasCurrentVerdict={!!image.caption_match_verdict && !image.caption_match_stale}
          />

          {/* After a Fix lands: put the replaced caption back into the editor, unsaved,
              so keeping the fix or the original stays the user's Save. */}
          {fixUndo && fixUndo.imageId === imageId && captionText !== fixUndo.text && (
            <button
              className="btn-ghost btn-sm w-full flex items-center justify-center gap-2"
              onClick={() => setDraft({ imageId: fixUndo.imageId, text: fixUndo.text })}
              title="Put the caption from before the fix back in the box. It is not saved until you press Save."
            >
              <RotateCcw size={14} /> Undo fix
            </button>
          )}

          <button
            className="btn-ghost btn-sm w-full flex items-center justify-center gap-2"
            onClick={() => mergeTagsMutation.mutate({ id: imageId!, datasetId: datasetId!, text: captionText, style: captionStyle, dirty: captionDirty })}
            disabled={mergeTagsMutation.isPending}
            title="Drop redundant tags (e.g. 'tail' when 'long tail' is present) and collapse duplicates"
          >
            <Combine size={14} /> Merge redundant tags
          </button>

          {/* Tag captions only: a prose caption's comma parts are not tags. */}
          {looksLikeTags(captionText) && (
            <CheckTagsPanel
              // Prefixed: OtherCaptionsPanel is a sibling keyed on the bare id.
              key={`check-tags-${image.id}`}
              captionText={captionText}
              onSetDraft={(text) => setDraft({ imageId: imageId!, text })}
            />
          )}

          <OtherCaptionsPanel
            key={image.id}
            imageId={image.id}
            datasetId={datasetId!}
            captionText={captionText}
            onSetDraft={(text) => setDraft({ imageId: imageId!, text })}
            onOpen={(id) =>
              paneGo(`/datasets/${datasetId}/image/${id}`, { page: "image-detail", datasetId: datasetId!, imageId: id })
            }
          />

          {/* AI Generate section */}
          <div className="border-t border-line pt-3">
            <button
              className="flex items-center justify-between w-full text-sm font-medium text-fg hover:text-fg-strong transition-colors"
              onClick={() => setShowAi((v) => !v)}
            >
              <span className="flex items-center gap-2">
                <Sparkles size={14} className="text-accent-text" /> Generate with AI
              </span>
              {showAi ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
            </button>

            {showAi && (
              <div className="mt-3 space-y-3">
                {/* Mode: a fresh caption, or the current one corrected (#105) */}
                <div className="flex gap-1.5" role="group" aria-label="AI caption mode">
                  {(["generate", "fix"] as const).map((m) => (
                    <button
                      key={m}
                      className={`btn btn-sm flex-1 ${aiMode === m ? "btn-primary" : "btn-secondary"}`}
                      aria-pressed={aiMode === m}
                      onClick={() => setAiMode(m)}
                    >
                      {m === "generate" ? "Generate new" : "Fix current"}
                    </button>
                  ))}
                </div>

                {/* Model picker */}
                <div className="space-y-1.5">
                  <label className="label">Model</label>
                  {!modelsData && <p className="text-xs text-fg-dim">Loading models…</p>}
                  {localModels.map(m => {
                    const isSelected = aiModel === m.id;
                    const select = () => {
                      setAiModel(m.id);
                      setAiStyle((prev) => coerceStyleForModel(m.id, prev, aiModel));
                      setAiProviderModel("");
                    };
                    return (
                      <div
                        key={m.id}
                        role="button"
                        aria-pressed={isSelected}
                        tabIndex={0}
                        title={m.description}
                        className={`flex items-center gap-2 p-2 rounded border cursor-pointer text-xs transition-colors ${
                          isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                        }`}
                        onClick={select}
                        onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                      >
                        <div className="flex-1 font-medium">{m.name}</div>
                        <span className="text-fg-dim">{m.vram_mb / 1024}GB</span>
                        {m.loaded && <span className="badge-green">Loaded</span>}
                      </div>
                    );
                  })}
                  {ollamaModels.length > 0 && (
                    <>
                      <p className="text-xs text-fg-dim pt-1">Ollama</p>
                      {ollamaModels.map(m => {
                        const isSelected = aiModel === m.id;
                        const select = () => {
                          setAiModel(m.id);
                          setAiStyle((prev) => coerceStyleForModel(m.id, prev));
                          setAiProviderModel("");
                        };
                        return (
                          <div
                            key={m.id}
                            role="button"
                            aria-pressed={isSelected}
                            tabIndex={0}
                            className={`flex items-center gap-2 p-2 rounded border cursor-pointer text-xs transition-colors ${
                              isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                            }`}
                            onClick={select}
                            onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                          >
                            <div className="flex-1 font-medium">{m.name}</div>
                          </div>
                        );
                      })}
                    </>
                  )}
                  {wd14Models.length > 0 && (
                    <>
                      <p className="text-xs text-fg-dim pt-1">Tagger</p>
                      {wd14Models.map(m => {
                        const isSelected = aiModel === m.id;
                        const select = () => { setAiModel(m.id); setAiStyle("tags"); setAiProviderModel(""); };
                        return (
                          <div
                            key={m.id}
                            role="button"
                            aria-pressed={isSelected}
                            tabIndex={0}
                            title={m.description}
                            className={`flex items-center gap-2 p-2 rounded border cursor-pointer text-xs transition-colors ${
                              isSelected ? "border-accent bg-accent/10" : "border-line-2 hover:border-fg-dim"
                            }`}
                            onClick={select}
                            onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
                          >
                            <div className="flex-1 font-medium">{m.name}</div>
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
                        const isSelected = aiModel.startsWith(baseId);
                        const blocked = !p.sends_images;
                        const select = () => {
                          if (blocked) return;
                          setAiModel(baseId);
                          setAiStyle((prev) => coerceStyleForModel(baseId, prev, aiModel));
                          setAiProviderModel(p.default_model);
                        };
                        return (
                          <div key={p.id}>
                            <div
                              role="button"
                              aria-pressed={isSelected}
                              aria-disabled={blocked ? "true" : undefined}
                              tabIndex={0}
                              title={blocked ? "Send images is off for this provider. Enable it in Settings → LLM Providers." : undefined}
                              className={`flex items-center gap-2 p-2 rounded border text-xs transition-colors ${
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
                                <div className="font-medium flex items-center gap-1.5 flex-wrap">
                                  <span>{p.name}</span>
                                  {blocked && (
                                    <span className="badge text-[10px]" style={{ color: "var(--warn)" }}>
                                      Send images off — enable in Settings
                                    </span>
                                  )}
                                </div>
                              </div>
                              <span className="text-fg-dim truncate max-w-[100px]">{p.base_url}</span>
                            </div>
                            {isSelected && (
                              <div className="mt-1 ml-2" onClick={e => e.stopPropagation()}>
                                <ModelPicker
                                  value={aiProviderModel}
                                  onChange={setAiProviderModel}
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
                        const isSelected = aiModel.startsWith(baseId);
                        const blocked = !p.sends_images;
                        const select = () => {
                          if (blocked) return;
                          setAiModel(baseId);
                          setAiStyle((prev) => coerceStyleForModel(baseId, prev, aiModel));
                          setAiProviderModel(p.default_model);
                        };
                        return (
                          <div key={p.id}>
                            <div
                              role="button"
                              aria-pressed={isSelected}
                              aria-disabled={blocked ? "true" : undefined}
                              tabIndex={0}
                              title={blocked ? "Send images is off for this provider. Enable it in Settings → LLM Providers." : undefined}
                              className={`flex items-center gap-2 p-2 rounded border text-xs transition-colors ${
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
                                <div className="font-medium flex items-center gap-1.5 flex-wrap">
                                  <span>{p.name}</span>
                                  {blocked && (
                                    <span className="badge text-[10px]" style={{ color: "var(--warn)" }}>
                                      Send images off — enable in Settings
                                    </span>
                                  )}
                                </div>
                              </div>
                              <span className="text-fg-dim truncate max-w-[100px]">{p.base_url}</span>
                            </div>
                            {isSelected && (
                              <div className="mt-1 ml-2" onClick={e => e.stopPropagation()}>
                                <ModelPicker
                                  value={aiProviderModel}
                                  onChange={setAiProviderModel}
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

                {/* WD14 threshold / style picker / custom prompt */}
                {aiMode === "generate" && aiModel && aiModel.startsWith("wd14:") && (
                  <div>
                    <label className="label">Tag Threshold</label>
                    <div className="flex items-center gap-2">
                      <input
                        type="range" min={0} max={1} step={0.05}
                        value={aiWd14Threshold}
                        onChange={e => setAiWd14Threshold(Number(e.target.value))}
                        className="flex-1"
                      />
                      <span className="text-xs text-fg-mute w-8 text-right">{aiWd14Threshold.toFixed(2)}</span>
                    </div>
                  </div>
                )}

                {/* Style picker */}
                {aiMode === "generate" && aiModel && !aiModel.startsWith("wd14:") && aiStyles.length > 0 && (
                  <div>
                    <label className="label">Style</label>
                    <div className="flex flex-wrap gap-1.5">
                      {aiStyles.map(s => (
                        <button
                          key={s}
                          className={`btn btn-sm ${aiStyle === s ? "btn-primary" : "btn-secondary"}`}
                          onClick={() => setAiStyle(s)}
                        >
                          {s}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {/* Custom prompt — only for the models that read one; Florence-2 and
                    PaliGemma-2 ignore it (`takesPrompt`). */}
                {aiMode === "generate" && takesPrompt(aiModel) && (
                  <div>
                    <label className="label">Custom Prompt (optional)</label>
                    <textarea
                      className="input h-14 resize-none text-xs"
                      value={aiCustomPrompt}
                      onChange={e => setAiCustomPrompt(e.target.value)}
                      placeholder={
                        aiModel.startsWith("ollama:") || aiModel.startsWith("openai_compat:")
                          ? "Leave blank for style preset…"
                          : "Override the default prompt for this style…"
                      }
                    />
                    <p className="text-xs text-fg-dim mt-1">
                      <span className="mono">{"{previous_caption}"}</span> inserts the saved caption, not
                      unsaved edits. To correct a caption, use Fix current.
                    </p>
                  </div>
                )}

                {aiMode === "generate" && aiModel && !aiModel.startsWith("wd14:") && (
                  <PromptPresetManager
                    currentModel={aiModel}
                    currentStyle={aiStyle}
                    currentPrompt={aiCustomPrompt}
                    onLoad={(p) => {
                      setAiModel(p.model);
                      setAiStyle(coerceStyleForModel(p.model, p.style));
                      setAiCustomPrompt(p.prompt);
                    }}
                  />
                )}

                {/* Fix mode: what is wrong with the caption */}
                {aiMode === "fix" && (
                  <div>
                    <label className="label" htmlFor="fix-note">What's wrong with the caption?</label>
                    <textarea
                      id="fix-note"
                      className="input h-20 resize-none text-xs"
                      value={fixNote}
                      onChange={e => setFixNote(e.target.value)}
                      placeholder="e.g. The broken glass is their reflection in a cracked mirror."
                    />
                    <p className="text-xs text-fg-dim mt-1">
                      The model gets the image, the caption in the box above and this note, and
                      rewrites the caption. Unsaved edits are saved first.
                    </p>
                  </div>
                )}

                {aiModel && !aiModel.startsWith("wd14:") && (aiMode === "generate" || takesPrompt(aiModel)) && (
                  <ResolutionPicker
                    targetWidth={aiTargetWidth}
                    targetHeight={aiTargetHeight}
                    onChange={(w, h) => { setAiTargetWidth(w); setAiTargetHeight(h); }}
                    maxImagePx={aiMaxImagePx}
                    capSourceLabel={aiCapSourceLabel}
                  />
                )}

                {aiMode === "generate" && aiModel && (
                  <DelimiterControls
                    mode={aiDelimiterMode}
                    delimiterParts={aiDelimiterParts}
                    onChange={(m, parts) => { setAiDelimiterMode(m); setAiDelimiterParts(parts); }}
                  />
                )}

                {aiModel && aiModel.startsWith("openai_compat:") && (
                  <div className="space-y-2 border-t border-line pt-2">
                    <div className="flex items-center gap-2">
                      <label htmlFor="detail-ai-temp" className="text-xs text-fg-mute">Temperature</label>
                      <input
                        id="detail-ai-temp"
                        type="number"
                        className="input text-xs"
                        style={{ width: 96, height: 26, padding: "0 6px" }}
                        min={0}
                        max={2}
                        step="any"
                        placeholder="Default"
                        value={aiTemperature}
                        onChange={(e) => setAiTemperature(e.target.value)}
                      />
                      <span className="text-[11px] text-fg-dim">0–2</span>
                    </div>
                    <label className="flex items-center gap-2 text-xs cursor-pointer">
                      <input
                        type="checkbox"
                        checked={aiDisableThinking}
                        onChange={(e) => setAiDisableThinking(e.target.checked)}
                      />
                      <span>Disable thinking</span>
                    </label>
                  </div>
                )}

                {aiModel && (() => {
                  const postFlags = [
                    { label: "Strip refusal phrases", val: aiStripRefusals, set: setAiStripRefusals },
                    { label: "Strip thinking blocks", val: aiStripThinking, set: setAiStripThinking },
                    { label: "Normalize underscores in prose", val: aiStripUnderscores, set: setAiStripUnderscores },
                    { label: "Strip hedging phrases", val: aiStripHedges, set: setAiStripHedges },
                    { label: "Merge redundant tags", val: aiDedupeTags, set: setAiDedupeTags },
                    { label: "Save .txt.bak backup", val: aiSaveBackup, set: setAiSaveBackup },
                  ];
                  const activeCount = postFlags.filter((f) => f.val).length;
                  return (
                    <div className="border-t border-line pt-2">
                      <button
                        type="button"
                        data-testid="detail-ai-post-toggle"
                        aria-expanded={showAiPost}
                        className="flex items-center justify-between w-full text-xs font-medium text-fg-mute hover:text-fg transition-colors"
                        onClick={() => setShowAiPost((v) => !v)}
                      >
                        <span>Post-processing ({activeCount}/{postFlags.length})</span>
                        {showAiPost ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                      </button>
                      {showAiPost && (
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

                {/* Progress */}
                {aiJobHere && aiJobProgress && (
                  <div className="space-y-1">
                    <div className="bg-line-2 rounded-full h-1.5">
                      <div
                        className="bg-accent h-1.5 rounded-full transition-all"
                        style={{ width: `${aiJobProgress.percent ?? 0}%` }}
                      />
                    </div>
                    <p className="text-xs text-fg-dim">{aiJobProgress.message || "Generating…"}</p>
                  </div>
                )}

                {aiModelBlocked && (
                  <p className="text-xs text-bad">
                    “{aiModel}” is not a valid captioning model. Pick a model above to run.
                  </p>
                )}
                {aiSendImagesBlocked && (
                  <p className="text-xs text-warn" data-testid="detail-send-images-blocked">
                    “{aiSelectedProvider!.name}” has Send images turned off. Turn on Send images for it in Settings → LLM Providers.
                  </p>
                )}
                {aiModelUnlisted && (
                  <p className="text-xs text-warn">
                    “{aiModel}” is not currently available. Check that its service is running or pick another model.
                  </p>
                )}

                {aiMode === "fix" && aiModel && !aiModelBlocked && !takesPrompt(aiModel) && (
                  <p className="text-xs text-warn">
                    Fixing needs a model that reads a prompt: an Ollama model, an LLM provider or
                    JoyCaption.
                  </p>
                )}
                {aiMode === "fix" && !captionText.trim() && (
                  <p className="text-xs text-fg-dim">There is no caption to fix yet. Generate one first.</p>
                )}

                {aiMode === "generate" ? (
                  <button
                    className="btn-primary w-full flex items-center justify-center gap-2"
                    onClick={() => aiMutation.mutate({ imageId: imageId!, datasetId: datasetId! })}
                    disabled={!aiModel || aiModelBlocked || aiSendImagesBlocked || aiMutation.isPending || fixMutation.isPending || aiBusy}
                  >
                    <Sparkles size={14} />
                    {aiRunningLabel ?? "Generate Caption"}
                  </button>
                ) : (
                  <button
                    className="btn-primary w-full flex items-center justify-center gap-2"
                    onClick={() => fixMutation.mutate({
                      imageId: imageId!,
                      datasetId: datasetId!,
                      text: captionText,
                      style: captionStyle,
                      dirty: captionDirty,
                      model: resolveModelId(aiModel, aiProviderModel),
                      note: fixNote,
                      targetWidth: aiTargetWidth,
                      targetHeight: aiTargetHeight,
                      stripRefusals: aiStripRefusals,
                      stripThinking: aiStripThinking,
                      stripUnderscores: aiStripUnderscores,
                      stripHedges: aiStripHedges,
                      dedupeTags: aiDedupeTags,
                      saveBackup: aiSaveBackup,
                      temperature: parseOptionalTemp(aiTemperature),
                      disableThinking: aiDisableThinking,
                    })}
                    disabled={
                      !takesPrompt(aiModel) || aiSendImagesBlocked || !fixNote.trim() || !captionText.trim()
                      || fixMutation.isPending || aiMutation.isPending || aiBusy
                    }
                  >
                    <Sparkles size={14} />
                    {aiRunningLabel ?? "Fix Caption"}
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {showDeleteConfirm && (
        <ConfirmDialog
          title="Delete Image"
          message="This will permanently delete this image and its caption."
          confirmLabel="Delete"
          danger
          onConfirm={() => deleteMutation.mutate()}
          onCancel={() => setShowDeleteConfirm(false)}
        />
      )}

      {/* Detection modal */}
      {showDetectModal && (
        <ModalShell
          label="Run Detection"
          onClose={() => setShowDetectModal(false)}
          closeOnBackdrop={false}
          overlayClassName="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
          className="card p-5 w-full max-w-sm space-y-4"
        >
          <h4 className="font-medium flex items-center gap-2">
            <ScanSearch size={16} /> Run Detection
          </h4>

            <div>
              <label className="label">Model</label>
              <select className="select w-full" value={detectModel} onChange={(e) => {
                const m = e.target.value;
                const familyChanged = detectionModelFamily(m) !== detectionModelFamily(detectModel);
                setDetectModel(m);
                if (familyChanged) {
                  // Reset task/prompt only across families (Florence ↔ SAM ↔ NudeNet).
                  if (m === "nudenet") setDetectTask("nudenet");
                  else if (m === "sam2" || m === "sam3") setDetectTask("text_prompt");
                  else setDetectTask("<OD>");
                  setDetectPrompt("");
                } else if (m === "sam3" && detectTask === "points") {
                  // Same family (sam2 → sam3) but sam3 has no points task — force text.
                  setDetectTask("text_prompt");
                }
              }}>
                {DETECTION_MODELS.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </select>
            </div>

            {detectModel === "nudenet" && (
              <div className="space-y-1">
                <label className="label">Min confidence: {detectMinProb.toFixed(2)}</label>
                <input
                  type="range"
                  min="0.1" max="1" step="0.05"
                  value={detectMinProb}
                  onChange={(e) => setDetectMinProb(parseFloat(e.target.value))}
                  style={{ width: "100%" }}
                />
                <p className="text-xs text-fg-dim">Only body-part regions above this confidence score are stored.</p>
              </div>
            )}

            {detectModel === "sam2" && (
              <div className="space-y-2">
                <label className="label">Mode</label>
                <div className="flex gap-3">
                  {[
                    { value: "text_prompt", label: "Text prompt" },
                    { value: "points", label: "Point prompts" },
                  ].map((opt) => (
                    <label key={opt.value} className="flex items-center gap-1.5 cursor-pointer text-sm">
                      <input
                        type="radio"
                        name="sam2-task"
                        value={opt.value}
                        checked={detectTask === opt.value}
                        onChange={() => { setDetectTask(opt.value); setDetectPrompt(""); }}
                      />
                      {opt.label}
                    </label>
                  ))}
                </div>
                {detectTask === "text_prompt" && (
                  <div className="space-y-1">
                    <label className="label">Text prompt</label>
                    <input
                      className="input"
                      placeholder="e.g. face, hand, watermark"
                      value={detectPrompt}
                      onChange={(e) => setDetectPrompt(e.target.value)}
                      autoFocus
                    />
                    <p className="text-xs text-fg-dim">Grounding DINO will locate matching regions; SAM2 will produce precise masks. Separate multiple phrases with commas.</p>
                  </div>
                )}
                {detectTask === "points" && (
                  <p className="text-xs text-fg-dim">
                    Close this dialog, use the <strong>SAM Points</strong> toolbar button to place foreground points (left-click) and background points (right-click), then open this dialog again to run.
                    {samPoints.length > 0 && <span className="text-accent-text"> {samPoints.length} point(s) placed.</span>}
                  </p>
                )}
              </div>
            )}

            {detectModel === "sam3" && (
              <div className="space-y-1">
                <label className="label">Text prompt</label>
                <input
                  className="input"
                  placeholder="e.g. face, hand, watermark"
                  value={detectPrompt}
                  onChange={(e) => setDetectPrompt(e.target.value)}
                  autoFocus
                />
                <p className="text-xs text-fg-dim">SAM 3 finds and masks every instance of each phrase in one pass. Separate multiple phrases with commas.</p>
              </div>
            )}

            {detectModel !== "nudenet" && detectModel !== "sam2" && detectModel !== "sam3" && (
              <>
                <div>
                  <label className="label">Task</label>
                  <select
                    className="select w-full"
                    value={detectTask}
                    onChange={(e) => { setDetectTask(e.target.value); setDetectPrompt(""); }}
                  >
                    <option value="<OD>">Object Detection (auto-detect everything)</option>
                    <option value="<CAPTION_TO_PHRASE_GROUNDING>">Grounded Caption (draw boxes around phrases)</option>
                  </select>
                </div>

                {detectTask === "<CAPTION_TO_PHRASE_GROUNDING>" && (
                  <div className="space-y-2">
                    {captionText && (
                      <label className="flex items-center gap-2 cursor-pointer text-sm">
                        <input
                          type="checkbox"
                          checked={detectPrompt === captionText}
                          onChange={(e) => setDetectPrompt(e.target.checked ? captionText : "")}
                        />
                        Use this image's caption
                      </label>
                    )}
                    <label className="label">Caption to ground</label>
                    <input
                      className="input"
                      placeholder="e.g. a cat sitting on a dog"
                      value={detectPrompt}
                      onChange={(e) => setDetectPrompt(e.target.value)}
                      autoFocus={!captionText}
                    />
                    <p className="text-xs text-fg-dim">
                      Florence-2 will draw boxes around the phrases from this caption.
                    </p>
                  </div>
                )}
              </>
            )}

            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input type="checkbox" checked={detectOverwrite} onChange={e => setDetectOverwrite(e.target.checked)} />
              Overwrite this model's existing detections
            </label>

            <div className="flex gap-2 justify-end">
              <button className="btn-ghost" onClick={() => setShowDetectModal(false)}>Cancel</button>
              <button
                className="btn-primary flex items-center gap-2"
                onClick={() => detectMutation.mutate()}
                disabled={
                  detectMutation.isPending ||
                  (detectTask === "<CAPTION_TO_PHRASE_GROUNDING>" && !detectPrompt.trim()) ||
                  ((detectModel === "sam2" || detectModel === "sam3") && detectTask === "text_prompt" && !detectPrompt.trim()) ||
                  (detectModel === "sam2" && detectTask === "points" && samPoints.length === 0)
                }

              >
                <ScanSearch size={14} /> Run Detection
              </button>
            </div>
        </ModalShell>
      )}

      {/* Crop-to-detection modal */}
      {showCropDetect && datasetId && imageId && (
        <ModalShell
          label="Crop to Detection"
          onClose={() => { if (!jobFormRunning) setShowCropDetect(false); }}
          closeOnBackdrop={false}
          overlayClassName="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Crop size={15} /> Crop to Detection
          </h4>
          <CropToDetectionForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={[imageId]}
            availableLabels={Object.entries(
              (image?.detections ?? []).reduce((acc, d) => {
                acc[d.label] = (acc[d.label] ?? 0) + 1;
                return acc;
              }, {} as Record<string, number>)
            )
              .sort((a, b) => b[1] - a[1])
              .map(([label, count]) => ({ label, count }))}
            onSuccess={() => {
              qc.invalidateQueries({ queryKey: ["image", imageId] });
              setShowCropDetect(false);
            }}
            onCancel={() => setShowCropDetect(false)}
          />
        </ModalShell>
      )}

      {/* Remove-watermark (inpaint) modal */}
      {showInpaint && datasetId && imageId && (
        <ModalShell
          label="Remove Watermark"
          onClose={() => { if (!jobFormRunning) setShowInpaint(false); }}
          closeOnBackdrop={false}
          overlayClassName="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
          className="card p-5 w-full max-w-md space-y-1 max-h-[80vh] overflow-y-auto"
        >
          <h4 className="font-medium flex items-center gap-2 mb-1">
            <Eraser size={15} /> Remove Watermark
          </h4>
          <InpaintForm
            onRunningChange={setJobFormRunning}
            datasetId={datasetId}
            imageIds={[imageId]}
            availableLabels={Object.entries(
              (image?.detections ?? []).reduce((acc, d) => {
                acc[d.label] = (acc[d.label] ?? 0) + 1;
                return acc;
              }, {} as Record<string, number>)
            )
              .sort((a, b) => b[1] - a[1])
              .map(([label, count]) => ({ label, count }))}
            onSuccess={() => {
              qc.invalidateQueries({ queryKey: ["image", imageId] });
              setShowInpaint(false);
            }}
            onCancel={() => setShowInpaint(false)}
          />
        </ModalShell>
      )}

      {/* Re-extract at full res modal */}
      {showReextract && datasetId && imageId && (
        <ReextractFramesModal
          datasetId={datasetId}
          imageIds={[imageId]}
          title="Re-extract at Full Resolution"
          onSuccess={() => {
            qc.invalidateQueries({ queryKey: ["image", imageId] });
            setShowReextract(false);
          }}
          onClose={() => setShowReextract(false)}
        />
      )}
    </div>
  );
}
