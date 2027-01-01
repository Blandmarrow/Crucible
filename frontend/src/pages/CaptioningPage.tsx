import { useState, useEffect, useId, useRef, useMemo, type KeyboardEvent, type ReactNode } from "react";
import { usePaneDatasetId } from "../hooks/usePaneDatasetId";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { apiErrorDetail } from "../utils/apiError";
import { captioningApi, type PipelineStep, type DelimiterMode, type CaptionPreviewParams } from "../api/captioning";
import DelimiterControls from "../components/caption/DelimiterControls";
import { detectionApi } from "../api/detection";
import { jobsApi } from "../api/jobs";
import { datasetsApi } from "../api/datasets";
import { providersApi } from "../api/providers";
import { settingsApi } from "../api/settings";
import { useJobSSE } from "../hooks/useSSE";
import { useJobStore } from "../store/jobStore";
import { useSelectionStore } from "../store/selectionStore";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { useFoldState } from "../hooks/useFoldState";
import ResolutionPicker from "../components/caption/ResolutionPicker";
import PresetChips from "../components/caption/PresetChips";
import ConfirmDialog from "../components/common/ConfirmDialog";
import FoldSection from "../components/common/FoldSection";
import CheckCaptionsMode from "../components/captioning/CheckCaptionsMode";
import CaptionLiveProgress from "../components/captioning/CaptionLiveProgress";
import LastRun from "../components/captioning/LastRun";
import PipelineStepCard from "../components/captioning/PipelineStepCard";
import SamplingReasoningFields from "../components/captioning/SamplingReasoningFields";
import StepModelPicker, { ModelNote } from "../components/captioning/StepModelPicker";
import WhichImages, { type ScopeOption } from "../components/captioning/WhichImages";
import { STYLE_LABELS, coerceStyleForModel, modelType } from "../constants/captionStyles";
import { PREVIOUS_CAPTION, captionBackend, captionModelIds, effectiveStepTemperature, modelDisplayName, resolveModelId, takesPrompt, withPreviousCaption } from "../constants/captionModels";
import { CAPTIONING_MODE_EVENT, type CaptioningIntentDetail, consumePendingCaptioningScope } from "../utils/captioningIntent";
import {
  CAPTION_DEFAULT_MODEL_KEY,
  CAPTION_DEFAULT_STYLE_KEY,
  CAPTION_DEFAULT_SCOPE_KEY,
  CAPTION_DEFAULT_DELIMITER_KEY,
  CAPTION_DEFAULT_STRIP_REFS_KEY,
  CAPTION_DEFAULT_RENAME_KEY,
  CAPTION_DEFAULT_SAVE_BACKUP_KEY,
  CAPTIONING_FILTERS_PREFIX,
  CAPTIONING_MODE_KEY,
  CAPTIONING_SECTIONS_KEY,
} from "../constants/storage";
import { loadPersisted, clearPersisted, datasetScopedKey } from "../utils/persistentState";
import { scopeSummary } from "../utils/captionScope";
import { useDebouncedPersist } from "../hooks/useDebouncedPersist";
import { CAPTIONING_WORKFLOW_DEFAULTS, type CaptioningWorkflow, type Scope, type StepConfig } from "../constants/captioningWorkflow";
import ServerStateGate from "../components/common/ServerStateGate";
import PageGuide from "../components/common/PageGuide";
import { CAPTIONING_WORKFLOW_PATH, appDataApi } from "../api/appData";
import { serverWritesSettled, writeToServer } from "../utils/serverWriter";

interface CaptioningFilters {
  activeSubfolder: string | null;
  minAestheticScore: string;
  excludeFlags: string[];
}

const CAPTIONING_FILTERS_DEFAULTS: CaptioningFilters = {
  activeSubfolder: null,
  minAestheticScore: "",
  excludeFlags: [],
};

type Mode = "write" | "check";

/** Which fold sections start open, both modes. Existing captions and Post-processing are
 *  set once and rarely revisited, so they start folded, showing their summary. */
const FOLD_DEFAULTS = {
  model: true, scope: true, existing: false, post: false, more: true, pipeline: true,
  checkModel: true, checkScope: true,
} as const satisfies Record<string, boolean>;
type FoldKey = keyof typeof FOLD_DEFAULTS;

const DELIMITER_NAMES: Record<DelimiterMode, string> = { overwrite: "Overwrite", append: "Append", prepend: "Prepend" };

function loadMode(): Mode {
  try { return localStorage.getItem(CAPTIONING_MODE_KEY) === "check" ? "check" : "write"; } catch { return "write"; }
}

function makeStepId() { return Math.random().toString(36).slice(2); }

function saveCaptioningWorkflow(path: string, value: object) {
  writeToServer(path, "PUT", { value });
}

/** The remembered workflow lives on the server, and the form reads it in its state
    initializers, so it mustn't mount until it has arrived. */
export default function CaptioningPage() {
  return (
    <ServerStateGate
      queryKey={["app-data", "captioning-workflow"]}
      load={async () => {
        await serverWritesSettled(CAPTIONING_WORKFLOW_PATH);
        return appDataApi.getCaptioningWorkflow();
      }}
      label="your saved captioning setup"
    >
      {(saved) => <CaptioningForm saved={saved} />}
    </ServerStateGate>
  );
}

/** A `.form-row` inside a fold section: a label column and its control. */
function Row({ title, help, children, className }: { title: string; help?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={`form-row${className ? ` ${className}` : ""}`}>
      <div className="lbl-col">
        <h4>{title}</h4>
        {help && <p>{help}</p>}
      </div>
      {children}
    </div>
  );
}

function CaptioningForm({ saved }: { saved: Partial<CaptioningWorkflow> | null }) {
  const datasetId = usePaneDatasetId();
  const qc = useQueryClient();
  const { selectedIds, datasetByImageId } = useSelectionStore();

  // Only include IDs that belong to the current dataset — global selections persist
  // across dataset navigation, so raw selectedIds may contain IDs from other datasets.
  const selectedIdsForDataset = useMemo(
    () => [...selectedIds].filter((id) => datasetByImageId.get(id) === datasetId),
    [selectedIds, datasetByImageId, datasetId],
  );
  const selCountForDataset = selectedIdsForDataset.length;

  // Write or Check, remembered per browser. Both modes stay mounted (one is hidden), so a
  // job either one follows keeps being followed while the other is shown.
  const [mode, setModeState] = useState<Mode>(loadMode);
  const setMode = (m: Mode) => {
    setModeState(m);
    try { localStorage.setItem(CAPTIONING_MODE_KEY, m); } catch { /* best effort */ }
  };
  useEffect(() => {
    const onIntent = (e: Event) => {
      const detail = (e as CustomEvent<CaptioningIntentDetail>).detail;
      setModeState(detail?.mode ?? loadMode());
      const nextScope = consumePendingCaptioningScope() ?? detail?.scope;
      if (nextScope) setScope(nextScope);
    };
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === CAPTIONING_MODE_KEY) setModeState(loadMode());
    };
    window.addEventListener(CAPTIONING_MODE_EVENT, onIntent);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(CAPTIONING_MODE_EVENT, onIntent);
      window.removeEventListener("storage", onStorage);
    };
  }, []);
  const fold = useFoldState<FoldKey>(CAPTIONING_SECTIONS_KEY, FOLD_DEFAULTS);

  // Remembered "workflow" config — global, shared across all datasets.
  const [workflow] = useState<CaptioningWorkflow>(() => ({ ...CAPTIONING_WORKFLOW_DEFAULTS, ...saved }));
  // True once any workflow blob has ever been saved — gates whether Settings' CAPTION_DEFAULT_*
  // values still apply. After the first debounced save, this stays true forever (until Reset).
  const [hasStoredWorkflow] = useState(saved !== null);

  const [selectedModel, setSelectedModel] = useState(hasStoredWorkflow ? workflow.selectedModel : "");
  const [providerModelInput, setProviderModelInput] = useState(workflow.providerModelInput);
  const [style, setStyle] = useState(() =>
    hasStoredWorkflow
      ? workflow.style
      : (localStorage.getItem(CAPTION_DEFAULT_STYLE_KEY) ?? CAPTIONING_WORKFLOW_DEFAULTS.style)
  );
  const [customPrompt, setCustomPrompt] = useState(workflow.customPrompt);
  const [usePreviousCaption, setUsePreviousCaption] = useState(workflow.usePreviousCaption ?? false);
  const [wd14Threshold, setWd14Threshold] = useState(workflow.wd14Threshold);
  const [targetWidth, setTargetWidth] = useState<number | null>(workflow.targetWidth);
  const [targetHeight, setTargetHeight] = useState<number | null>(workflow.targetHeight);
  const [temperature, setTemperature] = useState<number | null>(workflow.temperature ?? null);
  const [disableThinking, setDisableThinking] = useState(workflow.disableThinking ?? false);
  const [scope, setScope] = useState<Scope>(() =>
    consumePendingCaptioningScope() ?? (
      hasStoredWorkflow
        ? workflow.scope
        : ((localStorage.getItem(CAPTION_DEFAULT_SCOPE_KEY) as Scope) ?? CAPTIONING_WORKFLOW_DEFAULTS.scope)
    )
  );
  const [delimiterMode, setDelimiterMode] = useState<DelimiterMode>(() =>
    hasStoredWorkflow
      ? workflow.delimiterMode
      : ((localStorage.getItem(CAPTION_DEFAULT_DELIMITER_KEY) as DelimiterMode) ?? CAPTIONING_WORKFLOW_DEFAULTS.delimiterMode)
  );
  const [delimiterParts, setDelimiterParts] = useState<string[]>(workflow.delimiterParts);
  const [stripRefusals, setStripRefusals] = useState(() =>
    hasStoredWorkflow
      ? workflow.stripRefusals
      : localStorage.getItem(CAPTION_DEFAULT_STRIP_REFS_KEY) !== "false"
  );
  const [stripThinking, setStripThinking] = useState(workflow.stripThinking ?? false);
  const [stripUnderscores, setStripUnderscores] = useState(workflow.stripUnderscores ?? false);
  const [stripHedges, setStripHedges] = useState(workflow.stripHedges ?? false);
  const [dedupeTags, setDedupeTags] = useState(workflow.dedupeTags ?? false);
  const [saveBackup, setSaveBackup] = useState(() =>
    hasStoredWorkflow
      ? workflow.saveBackup
      : localStorage.getItem(CAPTION_DEFAULT_SAVE_BACKUP_KEY) === "true"
  );
  const [renameOnCaption, setRenameOnCaption] = useState(() =>
    hasStoredWorkflow
      ? workflow.renameOnCaption
      : localStorage.getItem(CAPTION_DEFAULT_RENAME_KEY) === "true"
  );
  const [detectTask, setDetectTask] = useState(workflow.detectTask);
  const [detectPrompt, setDetectPrompt] = useState(workflow.detectPrompt);
  const [detectUseCaptions, setDetectUseCaptions] = useState(workflow.detectUseCaptions);
  const [detectOverwrite, setDetectOverwrite] = useState(workflow.detectOverwrite);

  // Pipeline additional steps
  const [additionalSteps, setAdditionalSteps] = useState<StepConfig[]>(workflow.additionalSteps);

  // Remembered "filters" config — per-dataset, and shared by both modes' "Which images".
  const [activeSubfolder, setActiveSubfolder] = useState<string | undefined>(() => {
    if (!datasetId) return undefined;
    const f = loadPersisted(datasetScopedKey(CAPTIONING_FILTERS_PREFIX, datasetId), CAPTIONING_FILTERS_DEFAULTS);
    return f.activeSubfolder ?? undefined;
  });
  const [minAestheticScore, setMinAestheticScore] = useState(() => {
    if (!datasetId) return CAPTIONING_FILTERS_DEFAULTS.minAestheticScore;
    return loadPersisted(datasetScopedKey(CAPTIONING_FILTERS_PREFIX, datasetId), CAPTIONING_FILTERS_DEFAULTS).minAestheticScore;
  });
  const [excludeFlags, setExcludeFlags] = useState<Set<string>>(() => {
    if (!datasetId) return new Set(CAPTIONING_FILTERS_DEFAULTS.excludeFlags);
    return new Set(loadPersisted(datasetScopedKey(CAPTIONING_FILTERS_PREFIX, datasetId), CAPTIONING_FILTERS_DEFAULTS).excludeFlags);
  });

  const [jobLabel, setJobLabel] = useState("");
  const [submittedJobIds, setSubmittedJobIds] = useState<string[]>([]);
  const [detectJobId, setDetectJobId] = useState<string | null>(null);
  const [showResetConfirm, setShowResetConfirm] = useState(false);

  const allActiveJobs = useJobStore((s) => s.activeJobs);

  // Track job IDs we have confirmed as terminal so jobStore TTL eviction
  // (5-min after completion) doesn't cause them to be mistaken for "pending".
  const seenTerminalJobIds = useRef(new Set<string>());

  // Oldest submitted job that's still active (running or pending-no-events).
  // Pending jobs have no SSE events yet; once they start the worker emits events.
  // Completed jobs always emit a terminal SSE event; we record that in seenTerminalJobIds
  // so eviction from the store doesn't re-treat a completed job as pending.
  const submittedActiveJobId = submittedJobIds.find((id) => {
    // Only drop an ID once the completion effect has recorded it as terminal.
    // If we checked allActiveJobs.status here, effectiveJobId would change to null
    // in the same render as status→"completed", causing jobProgress to be undefined
    // when the completion effect runs — so the gallery invalidation would never fire.
    return !seenTerminalJobIds.current.has(id);
  })
    // Every submitted job is terminal: stay bound to the most recent one so the panel
    // can render its Done / partial-failure state. Falling to null here unmounted the
    // whole panel on the render right after completion (the effect above mutates a ref,
    // so the drop landed on whatever re-render its invalidateQueries triggered) — the
    // "✓ Captioning complete" line and the amber failed-images badge were never
    // reachable. A new submission puts a non-terminal id back at the front of `find`,
    // and `submittedJobIds` resets on remount, so nothing stale is resurrected.
    ?? submittedJobIds[submittedJobIds.length - 1]
    ?? null;

  // Fall back to any globally-observed caption job when we have no active submitted job.
  // Includes "pending" so the panel survives navigation (submittedJobIds resets on remount,
  // but allActiveJobs persists in Zustand and already holds the pending SSE event).
  const globalCaptionJob = submittedActiveJobId === null
    ? Array.from(allActiveJobs.values()).find(
        (j) => (j.job_type === "caption" || j.job_type === "caption_pipeline") &&
               (j.status === "running" || j.status === "pending")
      )
    : undefined;

  const effectiveJobId = submittedActiveJobId ?? globalCaptionJob?.job_id ?? null;

  // Other pending caption jobs from the persistent store — survives navigation because
  // allActiveJobs lives in Zustand (not component state) and backend emits pending SSE events.
  const otherPendingJobs = Array.from(allActiveJobs.values()).filter((j) =>
    (j.job_type === "caption" || j.job_type === "caption_pipeline") &&
    j.status === "pending" &&
    j.job_id !== effectiveJobId
  );
  // Current job is "pending" if it has no store entry yet, or its store status is "pending"
  const currentIsAlsoPending = !!effectiveJobId && (
    !allActiveJobs.has(effectiveJobId) || allActiveJobs.get(effectiveJobId)?.status === "pending"
  );

  useJobSSE(effectiveJobId);
  useJobSSE(detectJobId);
  const jobProgress = useJobStore((s) => s.activeJobs.get(effectiveJobId ?? ""));
  const detectJobProgress = useJobStore((s) => s.activeJobs.get(detectJobId ?? ""));

  const { data: modelsData, isLoading } = useQuery({
    queryKey: ["captioning-models"],
    queryFn: captioningApi.models,
  });
  const { data: providers = [], isFetched: providersResolved } = useQuery({
    queryKey: ["providers"],
    queryFn: providersApi.list,
    staleTime: 30_000,
  });
  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
  });
  const { data: subfolders = [] } = useQuery({
    queryKey: ["subfolders", datasetId],
    queryFn: () => datasetsApi.subfolders(datasetId!),
    enabled: !!datasetId,
  });

  const localModels = modelsData?.local_models ?? [];
  const ollamaModels = modelsData?.ollama_models ?? [];
  const wd14Models = modelsData?.wd14_models ?? [];

  // Persist the "workflow" config (model/prompt/style/toggles/pipeline) — global, debounced.
  const rebaselineWorkflow = useDebouncedPersist(CAPTIONING_WORKFLOW_PATH, {
    selectedModel, providerModelInput, style, customPrompt, usePreviousCaption, wd14Threshold,
    targetWidth, targetHeight, temperature, disableThinking,
    scope, delimiterMode, delimiterParts,
    stripRefusals, stripThinking, stripUnderscores, stripHedges, dedupeTags,
    saveBackup, renameOnCaption,
    detectTask, detectPrompt, detectUseCaptions, detectOverwrite,
    additionalSteps,
  }, undefined, saveCaptioningWorkflow);

  // Apply stored default model once after models/providers load, if no model is selected yet —
  // or if the remembered model is no longer valid (uninstalled model / removed provider).
  // Also correct the style if it's incompatible with the resolved model.
  //
  // Neither is the user's edit, so neither is saved: the workflow is shared by every browser,
  // and this browser's default model, or a provider list that failed to load here, isn't
  // theirs. It also has to wait for providers, whose empty list while loading would blank
  // a remembered provider model.
  useEffect(() => {
    if (!modelsData || !providersResolved) return;
    const allIds = captionModelIds(modelsData, providers);
    const tryApply = (candidate: string | null | undefined): boolean => {
      if (!candidate || !allIds.includes(candidate)) return false;
      rebaselineWorkflow();
      setSelectedModel(candidate);
      const coerced = coerceStyleForModel(candidate, style);
      if (coerced !== style) setStyle(coerced);
      return true;
    };
    if (selectedModel !== "") {
      if (!allIds.includes(selectedModel)) {
        rebaselineWorkflow();
        setSelectedModel("");
        tryApply(localStorage.getItem(CAPTION_DEFAULT_MODEL_KEY));
      } else {
        const coerced = coerceStyleForModel(selectedModel, style);
        if (coerced !== style) {
          rebaselineWorkflow();
          setStyle(coerced);
        }
      }
      return;
    }
    tryApply(localStorage.getItem(CAPTION_DEFAULT_MODEL_KEY));
  }, [modelsData, providers, providersResolved]); // eslint-disable-line react-hooks/exhaustive-deps

  // Persist "filters" config (subfolder/quality filters) — per-dataset, debounced.
  useDebouncedPersist(
    datasetId ? datasetScopedKey(CAPTIONING_FILTERS_PREFIX, datasetId) : null,
    {
      activeSubfolder: activeSubfolder ?? null,
      minAestheticScore,
      excludeFlags: [...excludeFlags],
    },
  );

  // Reload the "filters" blob when datasetId changes without a remount (pane mode).
  const prevDatasetId = useRef(datasetId);
  useEffect(() => {
    if (datasetId === prevDatasetId.current) return;
    prevDatasetId.current = datasetId;
    const next = datasetId
      ? loadPersisted(datasetScopedKey(CAPTIONING_FILTERS_PREFIX, datasetId), CAPTIONING_FILTERS_DEFAULTS)
      : CAPTIONING_FILTERS_DEFAULTS;
    setActiveSubfolder(next.activeSubfolder ?? undefined);
    setMinAestheticScore(next.minAestheticScore);
    setExcludeFlags(new Set(next.excludeFlags));
  }, [datasetId]);

  const isWd14 = selectedModel.startsWith("wd14:");
  const isFlorence = selectedModel.startsWith("florence2");
  const isOpenAICompat = selectedModel.startsWith("openai_compat:");
  const isOllama = selectedModel.startsWith("ollama:");
  const resolvedModel = isOpenAICompat ? resolveModelId(selectedModel, providerModelInput) : selectedModel;
  const selectedModelType = modelType(resolvedModel);
  const availableStyles = isWd14 ? [] : (selectedModelType ? (STYLE_LABELS[selectedModelType] ?? []) : []);

  const selectedProvider = isOpenAICompat
    ? providers.find((p) => selectedModel === `openai_compat:${p.id}`)
    : undefined;
  const step1MaxImagePx = isOpenAICompat
    ? (selectedProvider?.max_image_px ?? null)
    : isOllama
      ? (thresholds?.ollama_image_max_px ?? null)
      : null;
  const step1CapSourceLabel = isOpenAICompat
    ? (selectedProvider?.name || "this provider")
    : isOllama
      ? "Ollama"
      : undefined;

  const unloadMutation = useMutation({
    mutationFn: (modelId: string) => captioningApi.unloadModel(modelId),
    onSuccess: () => toast.success("Model unloaded"),
    // A model a running caption job holds answers 409 naming it — surface that
    // verbatim, since the button is reachable with a stale `isRunning` (a
    // reload, or a second pane that never saw the run start).
    onError: (e) => toast.error(apiErrorDetail(e, "Failed to unload model")),
    // Re-read residency either way: the `loaded` flag gating the button is
    // stale after a success, and a refused unload means it was stale before.
    onSettled: () => qc.invalidateQueries({ queryKey: ["captioning-models"] }),
  });

  // Step 1's "Include current caption" only applies where it can mean something: a model
  // that reads a prompt, and a scope that can hold captioned images. `/run` queues only
  // empty captions for Uncaptioned *with Overwrite*; append and prepend take every image.
  const step1CaptionsEmpty = scope === "uncaptioned" && delimiterMode === "overwrite";
  const step1IncludesCaption = usePreviousCaption && takesPrompt(resolvedModel) && !step1CaptionsEmpty;
  const step1Prompt = withPreviousCaption(customPrompt, step1IncludesCaption);
  const step1PresetTemp = effectiveStepTemperature(step1Prompt, disableThinking, null);
  const step1Temperature = effectiveStepTemperature(step1Prompt, disableThinking, temperature);

  function buildStep1(): PipelineStep {
    return {
      model: resolvedModel,
      style: isWd14 ? "tags" : coerceStyleForModel(resolvedModel, style),
      custom_prompt: step1Prompt,
      append_tags: true,
      strip_refusals: stripRefusals,
      strip_thinking: stripThinking,
      strip_underscores: stripUnderscores,
      strip_hedges: stripHedges,
      dedupe_tags: dedupeTags,
      wd14_threshold: wd14Threshold,
      target_width: isWd14 ? null : targetWidth,
      target_height: isWd14 ? null : targetHeight,
      delimiter_mode: delimiterMode,
      delimiter: delimiterParts.join(""),
      ...(isOpenAICompat ? { temperature: step1Temperature, disable_thinking: disableThinking } : {}),
    };
  }

  function buildAdditionalStep(s: StepConfig): PipelineStep {
    const isStepWd14 = s.model.startsWith("wd14:");
    const isStepOAI = s.model.startsWith("openai_compat:");
    const stepModel = isStepOAI ? resolveModelId(s.model, s.providerModelInput) : s.model;
    const custom_prompt = withPreviousCaption(s.customPrompt, s.usePreviousCaption && takesPrompt(stepModel));
    return {
      model: stepModel,
      style: isStepWd14 ? "tags" : coerceStyleForModel(stepModel, s.style),
      custom_prompt,
      append_tags: false,
      strip_refusals: s.stripRefusals,
      strip_thinking: s.stripThinking,
      strip_underscores: s.stripUnderscores,
      strip_hedges: s.stripHedges,
      dedupe_tags: s.dedupeTags,
      wd14_threshold: s.wd14Threshold,
      target_width: isStepWd14 ? null : s.targetWidth,
      target_height: isStepWd14 ? null : s.targetHeight,
      delimiter_mode: s.delimiterMode,
      delimiter: s.delimiterParts.join(""),
      ...(isStepOAI ? {
        temperature: effectiveStepTemperature(custom_prompt, Boolean(s.disableThinking), s.temperature ?? null),
        disable_thinking: Boolean(s.disableThinking),
      } : {}),
    };
  }

  const isPipeline = additionalSteps.length > 0;

  // The models Run would submit, in step order. A pipeline is a single request, so one
  // step the backend validator refuses 422s the whole thing — step 1 never runs either,
  // and the error names no step. Refuse it here instead, naming the offender. Note this
  // subsumes the old `!selectedModel` check (`captionBackend("")` is null) and so also
  // catches a step left at its empty default.
  const stepModels = [
    { stepNumber: 1, model: resolvedModel },
    ...additionalSteps.map((s, i) => ({
      stepNumber: i + 2,
      model: s.model.startsWith("openai_compat:") ? resolveModelId(s.model, s.providerModelInput) : s.model,
    })),
  ];
  const blockingStep = stepModels.find((s) => captionBackend(s.model) === null);
  const sendImagesBlockedStep = stepModels
    .map((s) => {
      if (!s.model.startsWith("openai_compat:")) return null;
      const pid = s.model.split(":")[1];
      const prov = providers.find((p) => p.id === pid);
      return prov && !prov.sends_images ? { stepNumber: s.stepNumber, provider: prov } : null;
    })
    .find((x): x is { stepNumber: number; provider: (typeof providers)[number] } => x !== null);
  const stepPrefix = (n: number) => (isPipeline ? `Step ${n}: ` : "");
  const modelBlockedReason = blockingStep
    ? blockingStep.model
      ? `${stepPrefix(blockingStep.stepNumber)}“${blockingStep.model}” is not a captioning model.`
      : `${stepPrefix(blockingStep.stepNumber)}No model selected.`
    : sendImagesBlockedStep
      ? `${stepPrefix(sendImagesBlockedStep.stepNumber)}“${sendImagesBlockedStep.provider.name}” has Send images turned off. Turn on Send images for it in Settings → LLM Providers.`
      : undefined;
  // The scope is remembered in the saved workflow but the selection lives only in
  // memory, so after a reload *Selected* can point at nothing. The page would then send
  // `image_ids: []`, which `/run` and `/pipeline` widen to the whole dataset with
  // overwrite on. Block instead — and never demote the stored scope to *All* on load,
  // which would arm exactly that recaption. The detect run below shares this check.
  const scopeBlockedReason =
    scope === "selected" && selCountForDataset === 0
      ? "Nothing selected in this dataset. Select images in the gallery, or pick another scope."
      : undefined;
  const promptBlockedReason =
    takesPrompt(resolvedModel) && step1CaptionsEmpty && customPrompt.includes(PREVIOUS_CAPTION)
      ? 'This prompt uses {previous_caption}, which needs an existing caption. Pick Answered "no", Selected, or Re-caption all, or edit the prompt.'
      : undefined;
  const detectBlockedReason =
    scopeBlockedReason
    ?? (scope === "answered_no"
      ? 'Object detection does not support the Answered "no" scope. Select those images in the gallery, or pick Selected or Re-caption all.'
      : undefined);
  const runBlockedReason = modelBlockedReason ?? scopeBlockedReason ?? promptBlockedReason;

  const offeredModelIds = captionModelIds(modelsData, providers);

  // The shared filters, as the request fields every scope sends.
  const minScoreNum = minAestheticScore !== "" ? parseFloat(minAestheticScore) : undefined;
  const filterFields = {
    min_aesthetic_score: minScoreNum !== undefined && !Number.isNaN(minScoreNum) ? minScoreNum : undefined,
    exclude_flags: excludeFlags.size > 0 ? [...excludeFlags] : undefined,
  };

  // The run rail's count: `POST /captioning/preview` runs the start's own query, so it is
  // what Run queues. One call for the dataset-wide scope (whose `images` and `uncaptioned`
  // also count the options), and one for the selection. Keyed under "caption-counts", not
  // ["images", datasetId]: a running job invalidates that on every image, and these are
  // full COUNT scans. A job's end recounts them instead (the effect below, and Check mode's).
  const datasetPreview: CaptionPreviewParams | null = datasetId ? {
    dataset_id: datasetId,
    subfolder: activeSubfolder,
    caption_match: scope === "answered_no" ? "no" : undefined,
    ...filterFields,
    // Selected is counted by the second call; this one then only feeds the option counts.
    overwrite: scope !== "uncaptioned",
    delimiter_mode: delimiterMode,
  } : null;
  const debouncedPreview = useDebouncedValue(JSON.stringify(datasetPreview), 250);
  const { data: preview } = useQuery({
    queryKey: ["caption-counts", datasetId, "write", debouncedPreview],
    queryFn: () => captioningApi.preview(JSON.parse(debouncedPreview) as CaptionPreviewParams),
    enabled: !!datasetId && debouncedPreview !== "null",
    placeholderData: (prev) => prev,
  });
  const selectedKey = selectedIdsForDataset.join(",");
  const { data: selPreview } = useQuery({
    queryKey: ["caption-counts", datasetId, "write-selected", debouncedPreview, selectedKey],
    queryFn: () => captioningApi.preview({
      ...(JSON.parse(debouncedPreview) as CaptionPreviewParams),
      subfolder: undefined, caption_match: undefined, image_ids: selectedIdsForDataset, overwrite: true,
    }),
    enabled: !!datasetId && debouncedPreview !== "null" && selCountForDataset > 0,
    placeholderData: (prev) => prev,
  });
  const runCount: number | null = scopeBlockedReason ? 0
    : scope === "selected" ? (selPreview?.queued ?? null)
    : (preview?.queued ?? null);

  const runMutation = useMutation({
    mutationFn: () => {
      if (isPipeline) {
        const steps = [buildStep1(), ...additionalSteps.map(buildAdditionalStep)];
        return captioningApi.pipeline({
          dataset_id: datasetId!,
          steps,
          // The same scope rule as the single-step `/run` below: Selected and All
          // recaption, Uncaptioned does not. Step 1 used to carry `scope === "all"`,
          // which nothing read; read as-is it would have skipped captioned *selected*
          // images (PM-038).
          overwrite: scope !== "uncaptioned",
          image_ids: scope === "selected" ? selectedIdsForDataset : undefined,
          subfolder: scope !== "selected" ? activeSubfolder : undefined,
          caption_match: scope === "answered_no" ? "no" : undefined,
          // No save_backup / rename_on_caption: the pipeline does not support
          // them yet and the backend refuses `true` (the boxes are disabled below).
          ...filterFields,
          label: jobLabel.trim() || undefined,
        });
      }
      return captioningApi.run({
        dataset_id: datasetId!,
        model: resolvedModel,
        style: isWd14 ? "tags" : coerceStyleForModel(resolvedModel, style),
        overwrite: scope !== "uncaptioned",
        custom_prompt: step1Prompt,
        image_ids: scope === "selected" ? selectedIdsForDataset : undefined,
        subfolder: scope !== "selected" ? activeSubfolder : undefined,
        caption_match: scope === "answered_no" ? "no" : undefined,
        ...(!isWd14 && targetWidth && targetHeight ? { target_width: targetWidth, target_height: targetHeight } : {}),
        strip_refusals: stripRefusals,
        strip_thinking: stripThinking,
        strip_underscores: stripUnderscores,
        strip_hedges: stripHedges,
        dedupe_tags: dedupeTags,
        save_backup: saveBackup,
        rename_on_caption: renameOnCaption,
        ...filterFields,
        wd14_threshold: isWd14 ? wd14Threshold : undefined,
        label: jobLabel.trim() || undefined,
        delimiter_mode: delimiterMode,
        delimiter: delimiterParts.join(""),
        ...(isOpenAICompat ? { temperature: step1Temperature, disable_thinking: disableThinking } : {}),
      });
    },
    onSuccess: (data) => {
      if (data.job_id) {
        setSubmittedJobIds((prev) => [...prev, data.job_id!]);
        toast.success(`${isPipeline ? "Pipeline" : "Captioning"} started — ${data.total} images queued`);
        qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
      } else {
        toast("No images to caption");
      }
    },
    onError: (err: unknown) => toast.error(apiErrorDetail(err, "Failed to start captioning")),
  });

  const cancelMutation = useMutation({
    // jobsApi.cancel never rejects (fire-and-forget), so no onError branch.
    mutationFn: () => jobsApi.cancel(effectiveJobId!),
    onSuccess: () => toast.success("Captioning stopped"),
  });

  const detectMutation = useMutation({
    mutationFn: () =>
      detectionApi.run({
        dataset_id: datasetId!,
        // The same ids the caption run sends: only this dataset's share of the selection.
        image_ids: scope === "selected" ? selectedIdsForDataset : undefined,
        subfolder: scope !== "selected" ? activeSubfolder : undefined,
        quality_flags: scope !== "selected" && excludeFlags.size > 0 ? [...excludeFlags] : undefined,
        model: selectedModel,
        task: detectTask,
        custom_prompt: detectUseCaptions ? "" : detectPrompt,
        use_caption_as_prompt: detectUseCaptions,
        overwrite: detectOverwrite,
      }),
    onSuccess: (data) => {
      if (data.job_id) {
        setDetectJobId(data.job_id);
        toast.success("Detection started");
      } else {
        toast("No images to process");
      }
    },
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, "Failed to start detection"));
    },
  });

  useEffect(() => {
    const s = jobProgress?.status;
    if (s === "completed" || s === "failed" || s === "cancelled") {
      if (effectiveJobId) seenTerminalJobIds.current.add(effectiveJobId);
      // A stopped or failed run still wrote some captions.
      qc.invalidateQueries({ queryKey: ["caption-counts", datasetId] });
    }
    if (s === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
    }
  }, [jobProgress?.status, datasetId, effectiveJobId]);

  useEffect(() => {
    if (!detectJobId || !detectJobProgress) return;
    if (detectJobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      setDetectJobId(null);
      toast.success("Detection complete");
    } else if (detectJobProgress.status === "failed") {
      setDetectJobId(null);
      toast.error(detectJobProgress.message || "Detection failed");
    }
  }, [detectJobProgress?.status, detectJobId, datasetId, qc]);

  useEffect(() => {
    if (jobProgress?.status === "running" && (jobProgress?.done ?? 0) > 0) {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      const imageId = (jobProgress as { image_id?: string }).image_id;
      if (imageId) {
        qc.invalidateQueries({ queryKey: ["caption", imageId] });
      }
    }
  }, [jobProgress?.done, datasetId]);

  const isDone = jobProgress?.status === "completed";
  const isFailed = jobProgress?.status === "failed";
  const isCancelled = jobProgress?.status === "cancelled";
  const isRunning = !!effectiveJobId && !isDone && !isFailed && !isCancelled;

  function handleResetToDefaults() {
    writeToServer(CAPTIONING_WORKFLOW_PATH, "DELETE");
    // The state set below isn't an edit either. Saved, it would turn "never saved" straight
    // back into a stored copy of the defaults, which later Settings changes couldn't reach.
    rebaselineWorkflow(true);
    if (datasetId) clearPersisted(datasetScopedKey(CAPTIONING_FILTERS_PREFIX, datasetId));

    // Fields with no Settings-configured default — reset to hardcoded defaults.
    setProviderModelInput(CAPTIONING_WORKFLOW_DEFAULTS.providerModelInput);
    setCustomPrompt(CAPTIONING_WORKFLOW_DEFAULTS.customPrompt);
    setUsePreviousCaption(CAPTIONING_WORKFLOW_DEFAULTS.usePreviousCaption);
    setWd14Threshold(CAPTIONING_WORKFLOW_DEFAULTS.wd14Threshold);
    setTargetWidth(CAPTIONING_WORKFLOW_DEFAULTS.targetWidth);
    setTargetHeight(CAPTIONING_WORKFLOW_DEFAULTS.targetHeight);
    setTemperature(CAPTIONING_WORKFLOW_DEFAULTS.temperature);
    setDisableThinking(CAPTIONING_WORKFLOW_DEFAULTS.disableThinking);
    setDelimiterParts(CAPTIONING_WORKFLOW_DEFAULTS.delimiterParts);
    setDetectTask(CAPTIONING_WORKFLOW_DEFAULTS.detectTask);
    setDetectPrompt(CAPTIONING_WORKFLOW_DEFAULTS.detectPrompt);
    setDetectUseCaptions(CAPTIONING_WORKFLOW_DEFAULTS.detectUseCaptions);
    setDetectOverwrite(CAPTIONING_WORKFLOW_DEFAULTS.detectOverwrite);
    setAdditionalSteps(CAPTIONING_WORKFLOW_DEFAULTS.additionalSteps);

    // Fields with a Settings-configured default — re-read it directly.
    const defaultStyle = localStorage.getItem(CAPTION_DEFAULT_STYLE_KEY) ?? CAPTIONING_WORKFLOW_DEFAULTS.style;
    setStyle(defaultStyle);
    setScope((localStorage.getItem(CAPTION_DEFAULT_SCOPE_KEY) as Scope) ?? CAPTIONING_WORKFLOW_DEFAULTS.scope);
    setDelimiterMode((localStorage.getItem(CAPTION_DEFAULT_DELIMITER_KEY) as DelimiterMode) ?? CAPTIONING_WORKFLOW_DEFAULTS.delimiterMode);
    setStripRefusals(localStorage.getItem(CAPTION_DEFAULT_STRIP_REFS_KEY) !== "false");
    setStripThinking(CAPTIONING_WORKFLOW_DEFAULTS.stripThinking);
    setStripUnderscores(CAPTIONING_WORKFLOW_DEFAULTS.stripUnderscores);
    setStripHedges(CAPTIONING_WORKFLOW_DEFAULTS.stripHedges);
    setDedupeTags(CAPTIONING_WORKFLOW_DEFAULTS.dedupeTags);
    setSaveBackup(localStorage.getItem(CAPTION_DEFAULT_SAVE_BACKUP_KEY) === "true");
    setRenameOnCaption(localStorage.getItem(CAPTION_DEFAULT_RENAME_KEY) === "true");

    // Model — re-check the Settings default against currently available models/providers.
    const allIds = captionModelIds(modelsData, providers);
    const defaultModel = localStorage.getItem(CAPTION_DEFAULT_MODEL_KEY);
    if (defaultModel && allIds.includes(defaultModel)) {
      setSelectedModel(defaultModel);
      setStyle(coerceStyleForModel(defaultModel, defaultStyle));
    } else {
      setSelectedModel("");
    }

    // Filters — per-dataset.
    setActiveSubfolder(CAPTIONING_FILTERS_DEFAULTS.activeSubfolder ?? undefined);
    setMinAestheticScore(CAPTIONING_FILTERS_DEFAULTS.minAestheticScore);
    setExcludeFlags(new Set(CAPTIONING_FILTERS_DEFAULTS.excludeFlags));

    setShowResetConfirm(false);
    toast.success("Configuration reset to defaults");
  }

  // ── The folded sections' one-line summaries ──
  const modelSummary = [
    modelDisplayName(selectedModel, providerModelInput, { localModels, wd14Models, providers, ollamaModels }),
    availableStyles.length > 0 ? style : null,
    takesPrompt(resolvedModel) && customPrompt.trim() ? "custom prompt" : null,
  ].filter(Boolean).join(" · ");
  const writeScopeOptions: ScopeOption<Scope>[] = [
    // Each option's count is what Run would queue with it: Uncaptioned only takes every
    // image under Append or Prepend, and Selected is filtered like the rest.
    { key: "uncaptioned", label: "Uncaptioned only", count: preview ? (delimiterMode === "overwrite" ? preview.uncaptioned : preview.images) : null },
    { key: "answered_no", label: 'Answered "no"', count: preview?.answered_no ?? null },
    { key: "selected", label: "Selected", count: selCountForDataset === 0 ? 0 : (selPreview?.queued ?? null), warn: selCountForDataset === 0 },
    { key: "all", label: "Re-caption all", count: preview?.images ?? null },
  ];
  const postOptions: { label: ReactNode; val: boolean; set: (v: boolean) => void; singleOnly?: boolean }[] = [
    { label: "Strip refusal phrases & identity guesses", val: stripRefusals, set: setStripRefusals },
    { label: "Strip thinking blocks (<think>…</think> and reasoning preambles)", val: stripThinking, set: setStripThinking },
    { label: "Normalize underscores in prose (word_word → word word)", val: stripUnderscores, set: setStripUnderscores },
    { label: "Strip hedging phrases (\"It appears to be…\" → \"…\")", val: stripHedges, set: setStripHedges },
    { label: "Merge redundant tags (drop \"tail\" when \"long tail\" present; tag styles only)", val: dedupeTags, set: setDedupeTags },
    { label: <>Save backup of previous caption to <span className="mono">.txt.bak</span></>, val: saveBackup, set: setSaveBackup, singleOnly: true },
    { label: "Rename files using subfolder name and increment", val: renameOnCaption, set: setRenameOnCaption, singleOnly: true },
  ];
  const postApplicable = postOptions.filter((o) => !(isPipeline && o.singleOnly));
  const postSummary = `${postApplicable.filter((o) => o.val).length} of ${postApplicable.length} on`;
  const moreSummary = [
    !isWd14
      ? `${isPipeline ? "Target resolution (Step 1)" : "Target resolution"}: ${targetWidth && targetHeight ? `${targetWidth} × ${targetHeight}` : "original"}`
      : null,
    isWd14 ? `tag threshold ${wd14Threshold.toFixed(2)}` : null,
    isFlorence ? "object detection" : null,
  ].filter(Boolean).join(" · ") || "Nothing for this model";
  const pipelineSummary = isPipeline
    ? `${additionalSteps.length} more step${additionalSteps.length === 1 ? "" : "s"} after this one`
    : "One model, no more steps";

  // Tabs: arrow keys, Home and End move between the two, as a tablist's do. The ids are
  // per instance, since two panes can show this page at once.
  const idBase = useId();
  const tabId = (m: Mode) => `${idBase}-tab-${m}`;
  const panelId = (m: Mode) => `${idBase}-panel-${m}`;
  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    const next: Mode | null = e.key === "ArrowLeft" || e.key === "ArrowRight" ? (mode === "write" ? "check" : "write")
      : e.key === "Home" ? "write" : e.key === "End" ? "check" : null;
    if (!next) return;
    e.preventDefault();
    setMode(next);
    document.getElementById(tabId(next))?.focus();
  };
  const writeScopeLabel = writeScopeOptions.find((o) => o.key === scope)?.label ?? scope;

  return (
    // Its own bounded scroller in both shells, as ComfyPage is: outside pane mode `main`
    // would scroll instead, and the run rail's sticky `top` would count from this div,
    // which never scrolled.
    <div style={{ padding: "24px 28px", overflowY: "auto", flex: 1, height: "100%", minHeight: 0 }}>
      <div className="page-h" style={{ flexWrap: "wrap" }}>
        <div>
          <h1>Captioning</h1>
          <p>
            {mode === "write"
              ? "Write captions and tags with a local or remote model. Long jobs run in the background; close this page anytime."
              : "Ask a vision model whether each caption describes its image."}
          </p>
        </div>
        <div className="phactions">
          {mode === "write" && (
            <button className="btn ghost sm" onClick={() => setShowResetConfirm(true)} title="Clear remembered configuration and revert to Settings defaults">
              Reset to defaults
            </button>
          )}
          <div className="seg" role="tablist" aria-label="Mode">
            {(["write", "check"] as const).map((m) => (
              <button
                key={m}
                id={tabId(m)}
                type="button"
                role="tab"
                aria-selected={mode === m}
                aria-controls={panelId(m)}
                tabIndex={mode === m ? 0 : -1}
                onClick={() => setMode(m)}
                onKeyDown={onTabKey}
              >
                {m === "write" ? "Write captions" : "Check captions"}
              </button>
            ))}
          </div>
          <PageGuide page="captioning" />
        </div>
      </div>

      <div id={panelId("write")} role="tabpanel" aria-labelledby={tabId("write")} hidden={mode !== "write"}>
        {selectedProvider && !selectedProvider.sends_images ? (
          <div style={{
            background: "color-mix(in srgb, var(--warn) 12%, transparent)",
            border: "1px solid color-mix(in srgb, var(--warn) 40%, transparent)",
            borderRadius: "var(--r)",
            padding: "10px 14px",
            fontSize: 12.5,
            color: "var(--warn)",
            marginBottom: 16,
            display: "flex",
            alignItems: "center",
            gap: 8,
          }}>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
              <path d="M8 1L15 14H1L8 1z"/>
              <path d="M8 6v4M8 11.5v.5" strokeLinecap="round"/>
            </svg>
            “{selectedProvider.name}” has Send images turned off. Turn on Send images for it in Settings → LLM Providers to caption with it.
          </div>
        ) : selectedProvider?.is_remote && (
          <div style={{
            background: "color-mix(in srgb, var(--warn) 12%, transparent)",
            border: "1px solid color-mix(in srgb, var(--warn) 40%, transparent)",
            borderRadius: "var(--r)",
            padding: "10px 14px",
            fontSize: 12.5,
            color: "var(--warn)",
            marginBottom: 16,
            display: "flex",
            alignItems: "center",
            gap: 8,
          }}>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
              <path d="M8 1L15 14H1L8 1z"/>
              <path d="M8 6v4M8 11.5v.5" strokeLinecap="round"/>
            </svg>
            Images will be sent to an external API ({selectedProvider.base_url}). Ensure you are comfortable with your data leaving this machine.
          </div>
        )}

        <div className="cap-cols">
          <div className="cap-settings">
            <FoldSection title="Model and prompt" open={fold.isOpen("model")} onToggle={() => fold.toggle("model")}
              summary={modelSummary}>
              <Row title="Model" help="Vision-language model or tagger.">
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {isLoading && <span style={{ color: "var(--fg-mute)", fontSize: 12 }}>Loading models…</span>}
                  <StepModelPicker
                    selectedModel={selectedModel}
                    setSelectedModel={(v) => { setSelectedModel(v); setStyle((prev) => coerceStyleForModel(v, prev, selectedModel)); }}
                    providerModelInput={providerModelInput}
                    setProviderModelInput={setProviderModelInput}
                    localModels={localModels}
                    wd14Models={wd14Models}
                    providers={providers}
                    ollamaModels={ollamaModels}
                  />
                  <ModelNote
                    model={resolvedModel}
                    listedId={selectedModel}
                    offeredIds={offeredModelIds}
                    modelsLoaded={!!modelsData}
                  />
                  {localModels.some((m) => m.id === selectedModel && m.loaded) && (
                    <button
                      className="btn ghost sm"
                      style={{ fontSize: 10.5, alignSelf: "flex-start" }}
                      // The job holds a lease on its model, so an unload mid-run
                      // is refused with a 409 rather than failing the run; this
                      // just stops offering a click that cannot succeed.
                      disabled={isRunning || unloadMutation.isPending}
                      onClick={() => unloadMutation.mutate(selectedModel)}
                    >
                      {unloadMutation.isPending ? "Unloading…" : "Unload model"}
                    </button>
                  )}
                </div>
              </Row>

              {availableStyles.length > 0 && (
                <Row title="Style" help="Output format for the generated caption.">
                  <div className="row-flex">
                    {availableStyles.map((s) => (
                      <button key={s} className={`btn sm${style === s ? " primary" : ""}`} onClick={() => setStyle(s)}>
                        {s}
                      </button>
                    ))}
                  </div>
                </Row>
              )}

              {(!selectedModel || takesPrompt(resolvedModel)) && (
                <Row title="Prompt" help={<>
                  Override the default model prompt. Used by JoyCaption, Ollama, and OpenAI-compatible models.
                  Use <span className="mono" style={{ fontSize: 11 }}>{"{previous_caption}"}</span> to
                  insert each image's current caption.
                </>}>
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <PresetChips
                      current={{ model: selectedModel, style, prompt: customPrompt }}
                      onLoad={(p) => { setCustomPrompt(p.prompt); setStyle(coerceStyleForModel(resolvedModel, p.style)); }}
                      onLoadBuiltIn={(p) => setCustomPrompt(p.prompt)}
                    />
                    <textarea
                      className="input"
                      style={{ height: 80 }}
                      value={customPrompt}
                      onChange={(e) => setCustomPrompt(e.target.value)}
                      placeholder="Leave blank to use the style preset prompt…"
                    />
                    {takesPrompt(resolvedModel) && (
                      <label
                        style={{
                          display: "flex", alignItems: "center", gap: 6, fontSize: 12.5,
                          cursor: step1CaptionsEmpty ? "default" : "pointer",
                          opacity: step1CaptionsEmpty ? 0.55 : 1,
                        }}
                        title={step1CaptionsEmpty
                          ? 'Requires Answered "no", Selected, or Re-caption all (or Append/Prepend mode).'
                          : "Pass each image's existing caption into the prompt."}
                      >
                        <input
                          type="checkbox"
                          checked={usePreviousCaption}
                          disabled={step1CaptionsEmpty}
                          onChange={(e) => setUsePreviousCaption(e.target.checked)}
                        />
                        Include current caption
                        {step1CaptionsEmpty ? (
                          <span style={{ color: "var(--fg-dim)", fontSize: 11 }}>— needs Answered "no", Selected, or Re-caption all</span>
                        ) : customPrompt.includes(PREVIOUS_CAPTION) ? (
                          <span style={{ color: "var(--fg-dim)", fontSize: 11 }}>— already placed in prompt</span>
                        ) : null}
                      </label>
                    )}
                  </div>
                </Row>
              )}

              {isOpenAICompat && (
                <Row
                  title="Sampling & reasoning"
                  help="Optional overrides for OpenAI-compatible providers. Leave temperature blank to use the model default."
                >
                  <SamplingReasoningFields
                    inputId={`${idBase}-temperature`}
                    temperature={temperature}
                    onTemperatureChange={setTemperature}
                    disableThinking={disableThinking}
                    onDisableThinkingChange={setDisableThinking}
                    disableThinkingLabel="Disable thinking (ask reasoning models to skip thinking blocks; falls back if unsupported)"
                    placeholder={step1PresetTemp !== null ? `${step1PresetTemp} (preset default)` : "Model default"}
                    checkboxClassName="checkbox"
                  />
                </Row>
              )}
            </FoldSection>

            <FoldSection title="Which images" open={fold.isOpen("scope")} onToggle={() => fold.toggle("scope")}
              summary={scopeSummary(writeScopeLabel, activeSubfolder, scope === "selected", minAestheticScore, excludeFlags.size)}>
              <WhichImages
                name="scope"
                options={writeScopeOptions}
                value={scope}
                onChange={setScope}
                subfolders={subfolders}
                activeSubfolder={activeSubfolder}
                setActiveSubfolder={setActiveSubfolder}
                minAestheticScore={minAestheticScore}
                setMinAestheticScore={setMinAestheticScore}
                excludeFlags={excludeFlags}
                setExcludeFlags={setExcludeFlags}
                subfolderIgnored={scope === "selected"}
                blockedReason={scopeBlockedReason}
              />
            </FoldSection>

            <FoldSection title="Existing captions" open={fold.isOpen("existing")} onToggle={() => fold.toggle("existing")}
              summary={DELIMITER_NAMES[delimiterMode]}>
              <div style={{ padding: "14px 0 8px" }}>
                <p style={{ margin: "0 0 10px", fontSize: 12, color: "var(--fg-mute)" }}>How to handle images that already have a caption.</p>
                <DelimiterControls
                  mode={delimiterMode}
                  delimiterParts={delimiterParts}
                  onChange={(m, parts) => { setDelimiterMode(m); setDelimiterParts(parts); }}
                />
              </div>
            </FoldSection>

            <FoldSection title="Post-processing" open={fold.isOpen("post")} onToggle={() => fold.toggle("post")}
              summary={postSummary}>
              <div style={{ display: "flex", flexDirection: "column", gap: 8, padding: "14px 0 8px" }}>
                {postOptions.map((opt, i) => {
                  // A pipeline does not support backup or rename yet. Shown
                  // unchecked and disabled, with the stored choice kept, so a
                  // return to a single-model run restores it.
                  const off = isPipeline && opt.singleOnly;
                  return (
                    <label
                      key={i}
                      className="row-flex"
                      style={{ gap: 8, cursor: off ? "not-allowed" : "pointer", opacity: off ? 0.5 : 1 }}
                      title={off ? "Single-model runs only" : undefined}
                    >
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={off ? false : opt.val}
                        disabled={off}
                        onChange={(e) => opt.set(e.target.checked)}
                      />
                      <span style={{ fontSize: 12.5 }}>{opt.label}</span>
                    </label>
                  );
                })}
                {isPipeline && (
                  <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: 0 }}>
                    Backup and rename work in single-model runs only, not in a pipeline yet.
                  </p>
                )}
              </div>
            </FoldSection>

            <FoldSection title="More" open={fold.isOpen("more")} onToggle={() => fold.toggle("more")}
              summary={moreSummary}>
              {!isWd14 && (
                <Row
                  title={isPipeline ? "Target resolution (Step 1)" : "Target resolution"}
                  help="Center-crop & resize before the model sees it."
                >
                  <ResolutionPicker
                    targetWidth={targetWidth}
                    targetHeight={targetHeight}
                    onChange={(w, h) => { setTargetWidth(w); setTargetHeight(h); }}
                    maxImagePx={step1MaxImagePx}
                    capSourceLabel={step1CapSourceLabel}
                  />
                </Row>
              )}

              <Row title="Tag threshold" className={isWd14 ? undefined : "dimmed"}
                help={isWd14
                  ? "Minimum confidence score (0–1) for a tag to be included. 0.35 is a good default."
                  : "WD14 taggers only. Pick a tagger to use it."}>
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="range"
                    min={0} max={1} step={0.05}
                    value={wd14Threshold}
                    disabled={!isWd14}
                    aria-label="Tag threshold"
                    onChange={(e) => setWd14Threshold(parseFloat(e.target.value))}
                    style={{ flex: 1 }}
                  />
                  <span className="mono" style={{ fontSize: 13, minWidth: 36 }}>{wd14Threshold.toFixed(2)}</span>
                </div>
              </Row>

              <Row title="Object detection" className={isFlorence ? undefined : "dimmed"}
                help={isFlorence
                  ? "Run bounding-box detection with the same Florence-2 model, as its own job."
                  : "Florence-2 only. Pick a Florence-2 model to use it."}>
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <select
                    className="select"
                    value={detectTask}
                    disabled={!isFlorence}
                    onChange={(e) => { setDetectTask(e.target.value); setDetectPrompt(""); setDetectUseCaptions(false); }}
                  >
                    <option value="<OD>">Object Detection (auto-detect everything)</option>
                    <option value="<CAPTION_TO_PHRASE_GROUNDING>">Grounded Caption (draw boxes around phrases)</option>
                  </select>
                  {isFlorence && detectTask === "<CAPTION_TO_PHRASE_GROUNDING>" && (
                    <>
                      <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer", fontSize: 12.5 }}>
                        <input type="checkbox" className="checkbox" checked={detectUseCaptions} onChange={(e) => { setDetectUseCaptions(e.target.checked); setDetectPrompt(""); }} />
                        Use each image's existing caption as prompt
                      </label>
                      {!detectUseCaptions && (
                        <input className="input" placeholder="Caption to ground…" value={detectPrompt} onChange={(e) => setDetectPrompt(e.target.value)} />
                      )}
                    </>
                  )}
                  {detectJobId && detectJobProgress && (
                    <div>
                      <div style={{ height: 4, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden" }}>
                        <div style={{ height: "100%", width: `${detectJobProgress.percent ?? 0}%`, background: "var(--accent)", transition: "width .4s" }} />
                      </div>
                      <p style={{ fontSize: 11, color: "var(--fg-mute)", marginTop: 4 }}>{detectJobProgress.message || "Detecting…"}</p>
                    </div>
                  )}
                  <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: isFlorence ? "pointer" : "default", fontSize: 12.5 }}>
                    <input type="checkbox" className="checkbox" checked={detectOverwrite} disabled={!isFlorence} onChange={(e) => setDetectOverwrite(e.target.checked)} />
                    Overwrite existing detections
                  </label>
                  {isFlorence && (
                    <p style={{ fontSize: 11.5, color: "var(--fg-mute)", margin: 0 }}>
                      Uses the current selection, or (for Uncaptioned only / Re-caption all) the whole dataset or subfolder with skipped quality flags from &ldquo;Which images&rdquo;. Answered &ldquo;no&rdquo; and min aesthetic score apply to captioning only.
                    </p>
                  )}
                  <button
                    className="btn ghost sm"
                    style={{ alignSelf: "flex-start" }}
                    onClick={() => detectMutation.mutate()}
                    disabled={!isFlorence || detectMutation.isPending || !!detectJobId || !!detectBlockedReason || (detectTask === "<CAPTION_TO_PHRASE_GROUNDING>" && !detectUseCaptions && !detectPrompt.trim())}
                    title={!isFlorence ? "Florence-2 only" : detectBlockedReason}
                  >
                    {detectJobId ? "Running…" : "Run Detection"}
                  </button>
                </div>
              </Row>
            </FoldSection>

            <FoldSection title="Pipeline" open={fold.isOpen("pipeline")} onToggle={() => fold.toggle("pipeline")}
              summary={pipelineSummary}>
              <div style={{ display: "flex", flexDirection: "column", gap: 10, padding: "14px 0 8px" }}>
                <p style={{ margin: 0, fontSize: 12, color: "var(--fg-mute)" }}>
                  Each step runs after the one before it, on the same images. The settings above are step 1.
                </p>
                {additionalSteps.map((step, idx) => (
                  <PipelineStepCard
                    key={step.id}
                    stepNumber={idx + 2}
                    step={step}
                    localModels={localModels}
                    wd14Models={wd14Models}
                    providers={providers}
                    ollamaModels={ollamaModels}
                    ollamaImageMaxPx={thresholds?.ollama_image_max_px ?? null}
                    onChange={(updated) => setAdditionalSteps((prev) => prev.map((s) => s.id === step.id ? { ...s, ...updated } : s))}
                    onRemove={() => setAdditionalSteps((prev) => prev.filter((s) => s.id !== step.id))}
                  />
                ))}
                <button
                  className="btn ghost"
                  style={{ alignSelf: "flex-start" }}
                  onClick={() => setAdditionalSteps((prev) => [...prev, {
                    id: makeStepId(),
                    model: "",
                    style: "detailed",
                    customPrompt: "",
                    wd14Threshold: 0.35,
                    providerModelInput: "",
                    delimiterMode: "overwrite",
                    delimiterParts: [",", " "],
                    usePreviousCaption: false,
                    stripRefusals: true,
                    stripThinking: false,
                    stripUnderscores: false,
                    stripHedges: false,
                    dedupeTags: false,
                    targetWidth: null,
                    targetHeight: null,
                    temperature: null,
                    disableThinking: false,
                  }])}
                >
                  + Add Pipeline Step
                </button>
              </div>
            </FoldSection>
          </div>

          <aside className="cap-rail" aria-label="Run captioning">
            <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
              <div data-testid="caption-run-count" style={{ fontSize: 13, color: "var(--fg-mute)" }}>
                {runCount === null ? "Counting…"
                  : <><span className="rail-count" style={{ color: "var(--fg)" }}>{runCount.toLocaleString()}</span> image{runCount === 1 ? "" : "s"} to caption</>}
              </div>
              <input
                className="input"
                type="text"
                placeholder="Job label (optional)"
                value={jobLabel}
                onChange={(e) => setJobLabel(e.target.value)}
                title="Optional name shown in the job queue"
              />
              <button
                className="btn primary"
                style={{ justifyContent: "center" }}
                onClick={() => runMutation.mutate()}
                disabled={!!runBlockedReason || runMutation.isPending}
                title={runBlockedReason}
              >
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6">
                  <path d="M4 3l8 5-8 5V3z"/>
                </svg>
                {runMutation.isPending ? "Starting…" : isPipeline ? `Run Pipeline (${additionalSteps.length + 1} steps)` : "Run captioning"}
              </button>
              {sendImagesBlockedStep && (
                <p data-testid="send-images-blocked-note" style={{ fontSize: 11.5, color: "var(--warn)", margin: 0 }}>
                  {modelBlockedReason}
                </p>
              )}
              {!modelBlockedReason && !scopeBlockedReason && promptBlockedReason && (
                <p data-testid="previous-caption-blocked-note" style={{ fontSize: 11.5, color: "var(--warn)", margin: 0 }}>
                  {promptBlockedReason}
                </p>
              )}
            </div>
            <CaptionLiveProgress
              jobProgress={jobProgress}
              queued={otherPendingJobs}
              currentIsAlsoPending={currentIsAlsoPending}
              onStop={() => cancelMutation.mutate()}
              stopping={cancelMutation.isPending}
            />
            {datasetId && (
              <LastRun
                datasetId={datasetId}
                jobTypes={["caption", "caption_pipeline"]}
                refreshKey={`${effectiveJobId ?? ""}:${jobProgress?.status ?? ""}`}
                testId="caption-last-run"
                describe={(job) => {
                  // A pipeline's items are images × steps; its config holds the steps.
                  const steps = Array.isArray(job.config.steps) ? Math.max(1, job.config.steps.length) : 1;
                  const name = job.label ?? (job.job_type === "caption_pipeline" ? "Pipeline" : "Captioning");
                  return `${name} · ${Math.floor(job.done_items / steps)}/${Math.round(job.total_items / steps)} images`;
                }}
              />
            )}
          </aside>
        </div>
      </div>

      <div id={panelId("check")} role="tabpanel" aria-labelledby={tabId("check")} hidden={mode !== "check"}
        data-testid="check-captions">
        {/* Keyed: a pane can switch dataset without a remount, and the mode's job is one dataset's. */}
        {datasetId && (
          <CheckCaptionsMode
            key={datasetId}
            datasetId={datasetId}
            selectedIds={selectedIdsForDataset}
            filters={{
              subfolders, activeSubfolder, setActiveSubfolder,
              minAestheticScore, setMinAestheticScore, excludeFlags, setExcludeFlags,
            }}
            fold={fold}
          />
        )}
      </div>

      {showResetConfirm && (
        <ConfirmDialog
          title="Reset to defaults"
          message={
            isPipeline
              ? "Reset all captioning fields to your Settings defaults and remove extra pipeline steps? This cannot be undone."
              : "Reset all captioning fields to your Settings defaults?"
          }
          confirmLabel="Reset"
          danger
          onConfirm={handleResetToDefaults}
          onCancel={() => setShowResetConfirm(false)}
        />
      )}
    </div>
  );
}
