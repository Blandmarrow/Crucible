import { useState, useEffect, useRef } from "react";
import { useSearchParams } from "react-router";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { apiErrorDetail } from "../utils/apiError";
import { settingsApi, type Thresholds, type SecretKey, type SecretsUpdate } from "../api/settings";
import { comfyApi } from "../api/comfy";
import { providersApi, PROVIDER_RUNTIME_KEY, type ProviderOut, type ProviderCreate } from "../api/providers";
import { captioningApi } from "../api/captioning";
import { captionModelOptions } from "../constants/captionModels";
import {
  CONFIRM_DEFAULT_KEY, BRANCH_SNAPSHOT_KEY, GALLERY_PAGE_SIZE_KEY, SUBFOLDER_RENAME_KEY,
  GALLERY_DEFAULT_SORT_KEY, GALLERY_DEFAULT_CAPTION_KEY, GALLERY_DEFAULT_QUALITY_KEY,
  CAPTION_DEFAULT_MODEL_KEY, CAPTION_DEFAULT_STYLE_KEY, CAPTION_DEFAULT_SCOPE_KEY,
  CAPTION_DEFAULT_DELIMITER_KEY, CAPTION_DEFAULT_STRIP_REFS_KEY, CAPTION_DEFAULT_RENAME_KEY,
  CAPTION_DEFAULT_SAVE_BACKUP_KEY, CAPTIONING_FILTERS_PREFIX,
  GALLERY_CHECKBOX_SIZE_MIN, GALLERY_CHECKBOX_SIZE_MAX,
  getGalleryPageSize, getGalleryDefaultSort,
} from "../constants/storage";
import { useUiPrefsStore } from "../store/uiPrefsStore";
import GalleryCheckbox from "../components/gallery/GalleryCheckbox";
import { CAPTIONING_WORKFLOW_PATH } from "../api/appData";
import { writeToServer } from "../utils/serverWriter";
import { SORT_OPTIONS } from "../constants/galleryOptions";
import RadioGroup from "../components/common/RadioGroup";
import { getThemePref, setThemePref, type ThemePref } from "../utils/theme";
import NumberField from "../components/common/NumberField";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import ConfirmDialog from "../components/common/ConfirmDialog";
import DirPickerModal from "../components/common/DirPickerModal";
import ModelPicker from "../components/providers/ModelPicker";
import LogprobsCheck from "../components/providers/LogprobsCheck";
import ToolCheck from "../components/providers/ToolCheck";
import VisionCheck from "../components/providers/VisionCheck";
import OtherModelsChecked from "../components/providers/OtherModelsChecked";
import { LOGPROBS_VERDICT, TOOL_VERDICT, VISION_VERDICT } from "../components/providers/probeVerdicts";
import LabelsPanel from "../components/settings/LabelsPanel";
import HelpTip from "../components/common/HelpTip";
import PageGuide from "../components/common/PageGuide";
import AnalystPanel from "../components/settings/AnalystPanel";
import SecretField from "../components/settings/SecretField";
import SynonymsSetting from "../components/settings/SynonymsSetting";
import { releaseNotesUrl, useAppVersion } from "../hooks/useAppVersion";

const DEFAULTS: Thresholds = {
  blur_threshold: 100,
  noise_threshold: 15,
  uniformity_threshold: 12,
  duplicate_threshold: 8,
  watermark_threshold: 0.6,
  nsfw_threshold: 0.5,
  gdino_threshold: 0.35,
  sam3_threshold: 0.5,
  versioning_mode: "off",
  auto_rescan_on_open: false,
  auto_unload_after_scoring: true,
  comfyui_url: "",
  comfy_workflow_dir: "",
  llm_gpu_handoff: false,
  ollama_max_concurrent: 1,
  ollama_image_max_px: 1024,
  ollama_timeout_s: 300,
  analyst_chat_budget_tokens: 200_000,
  analyst_daily_budget_tokens: 1_000_000,
  analyst_dataset_notes_chars: 4000,
  analyst_app_notes_chars: 2000,
  analyst_billed_history_chars: 24_000,
  analyst_local_history_chars: 96_000,
  analyst_local_max_tool_rounds: 12,
  analyst_local_max_calls_per_round: 10,
  analyst_local_max_images_per_reply: 16,
  analyst_billed_max_tool_rounds: 4,
  analyst_billed_max_calls_per_round: 5,
  analyst_billed_max_images_per_reply: 8,
  analyst_snapshot_before_action: true,
  analyst_plan_allow_tier1: false,
  analyst_plan_budget_tokens: 500_000,
  clip_text_on_cpu: false,
};

interface ThresholdField {
  key: keyof Thresholds;
  label: string;
  description: string;
  tip?: string;
  step: string;
  min: string;
  max?: string;
}

const FIELDS: ThresholdField[] = [
  {
    key: "blur_threshold",
    label: "Blur threshold",
    description: "Flags images below this sharpness value as blurry. Higher = stricter.",
    tip: "Measured with Laplacian variance. Higher values flag slightly softer images as blurry.",
    step: "1",
    min: "1",
  },
  {
    key: "noise_threshold",
    label: "Noise threshold",
    description: "Flags images above this grain level as noisy. Lower = stricter.",
    tip: "Measured from standard deviation in smooth regions of the image.",
    step: "0.1",
    min: "0.1",
  },
  {
    key: "uniformity_threshold",
    label: "Uniformity threshold",
    description: "Flags flat or near-blank images below this contrast value. Higher = stricter.",
    tip: "Measured from grayscale standard deviation. Useful for catching blank frames or solid-color renders.",
    step: "0.1",
    min: "0.1",
  },
  {
    key: "duplicate_threshold",
    label: "Duplicate threshold",
    description: "Groups images within this visual distance as duplicates. Lower = stricter.",
    tip: "Measured with perceptual hash (pHash) Hamming distance. Smaller values require closer matches.",
    step: "1",
    min: "1",
  },
  {
    key: "watermark_threshold",
    label: "Watermark threshold",
    description: "Flags images at or above this confidence (0–1) as watermarked. Lower = stricter.",
    tip: "Scored using CLIP zero-shot classification.",
    step: "0.01",
    min: "0.01",
    max: "1",
  },
  {
    key: "nsfw_threshold",
    label: "NSFW threshold",
    description: "Flags images at or above this confidence (0–1) as NSFW. Lower = stricter.",
    tip: "Scored using the Marqo NSFW image classifier.",
    step: "0.01",
    min: "0.01",
    max: "1",
  },
  {
    key: "gdino_threshold",
    label: "DINO box confidence",
    description: "Minimum confidence (0–1) for a Grounding DINO box sent to SAM 2. Higher = fewer, tighter boxes.",
    step: "0.01",
    min: "0.01",
    max: "1",
  },
  {
    key: "sam3_threshold",
    label: "SAM 3 confidence",
    description: "Minimum confidence (0–1) to keep a SAM 3 mask. Higher = fewer, tighter masks.",
    step: "0.01",
    min: "0.01",
    max: "1",
  },
];

/** The form after the server's row changed from `before` to `now`: each field the user
 *  has edited (it differs from what the form was filled from) is kept, the rest follow. */
function followServer(form: Thresholds, before: Thresholds, now: Thresholds): Thresholds {
  const next: Record<string, unknown> = { ...now };
  for (const key of Object.keys(form) as (keyof Thresholds)[]) {
    if (form[key] !== before[key]) next[key] = form[key];
  }
  return next as unknown as Thresholds;
}

export default function SettingsPage() {
  const qc = useQueryClient();
  const [form, setForm] = useState<Thresholds>(DEFAULTS);
  const [themePref, setThemePrefState] = useState<ThemePref>(getThemePref);
  const [confirmDefault, setConfirmDefault] = useState<"cancel" | "confirm">(
    () => (localStorage.getItem(CONFIRM_DEFAULT_KEY) === "confirm" ? "confirm" : "cancel")
  );
  const [branchSnapshot, setBranchSnapshot] = useState<"ask" | "auto">(
    () => (localStorage.getItem(BRANCH_SNAPSHOT_KEY) === "auto" ? "auto" : "ask")
  );
  const [pageSize, setPageSize] = useState<number>(getGalleryPageSize);
  const [subfolderRename, setSubfolderRename] = useState<"on" | "off">(
    () => (localStorage.getItem(SUBFOLDER_RENAME_KEY) === "off" ? "off" : "on")
  );

  // Gallery defaults
  const [galleryDefaultSort, setGalleryDefaultSort] = useState(getGalleryDefaultSort);
  const [galleryDefaultCaption, setGalleryDefaultCaption] = useState(
    () => localStorage.getItem(GALLERY_DEFAULT_CAPTION_KEY) ?? "all"
  );
  const [galleryDefaultQuality, setGalleryDefaultQuality] = useState(
    () => localStorage.getItem(GALLERY_DEFAULT_QUALITY_KEY) ?? ""
  );
  // Store-backed, not local state: a gallery pane mounted alongside this one must
  // re-render its cards the moment the toggle flips.
  const galleryLicenseBadge = useUiPrefsStore((s) => s.galleryLicenseBadge);
  const setGalleryLicenseBadge = useUiPrefsStore((s) => s.setGalleryLicenseBadge);
  const galleryStyleMeter = useUiPrefsStore((s) => s.galleryStyleMeter);
  const setGalleryStyleMeter = useUiPrefsStore((s) => s.setGalleryStyleMeter);
  const galleryCardAttributes = useUiPrefsStore((s) => s.galleryCardAttributes);
  const setGalleryCardAttributes = useUiPrefsStore((s) => s.setGalleryCardAttributes);
  const showBooruInSidebar = useUiPrefsStore((s) => s.showBooruInSidebar);
  const setShowBooruInSidebar = useUiPrefsStore((s) => s.setShowBooruInSidebar);

  // Captioning defaults
  const [captionDefaultModel, setCaptionDefaultModel] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_MODEL_KEY) ?? ""
  );
  const [captionDefaultStyle, setCaptionDefaultStyle] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_STYLE_KEY) ?? "detailed"
  );
  const [captionDefaultScope, setCaptionDefaultScope] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_SCOPE_KEY) ?? "uncaptioned"
  );
  const [captionDefaultDelimiter, setCaptionDefaultDelimiter] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_DELIMITER_KEY) ?? "overwrite"
  );
  const [captionDefaultStripRefs, setCaptionDefaultStripRefs] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_STRIP_REFS_KEY) !== "false"
  );
  const [captionDefaultRename, setCaptionDefaultRename] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_RENAME_KEY) === "true"
  );
  const [captionDefaultSaveBackup, setCaptionDefaultSaveBackup] = useState(
    () => localStorage.getItem(CAPTION_DEFAULT_SAVE_BACKUP_KEY) === "true"
  );

  const appVersion = useAppVersion();

  const { data: thresholds, isLoading } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
  });

  // The first load fills the form. After that a field follows the server only while the
  // user has not edited it. Taking the whole row each time it changed threw unsaved edits
  // away: Settings → Analyst saves into this same query from its own sections, so a budget
  // saved there emptied an unsaved threshold on another tab, with no warning.
  const filledFrom = useRef<Thresholds | null>(null);
  useEffect(() => {
    if (!thresholds) return;
    const before = filledFrom.current;
    filledFrom.current = thresholds;
    setForm((form) => (before ? followServer(form, before, thresholds) : thresholds));
  }, [thresholds]);

  const mutation = useMutation({
    mutationFn: settingsApi.updateThresholds,
    onSuccess: (saved, sent) => {
      // What was sent shows as the server stored it (a trimmed URL), not as typed.
      setForm((form) => ({ ...form, ...Object.fromEntries(Object.keys(sent).map((k) => [k, saved[k as keyof Thresholds]])) }));
      qc.setQueryData(["settings", "thresholds"], saved);
      qc.invalidateQueries({ queryKey: ["settings", "thresholds"] });
      qc.invalidateQueries({ queryKey: ["dataset-health"] });
      qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      qc.invalidateQueries({ queryKey: ["quality", "reflag-preview"] });
      qc.invalidateQueries({ queryKey: PROVIDER_RUNTIME_KEY });
      if (sent.llm_gpu_handoff === true && sent.clip_text_on_cpu === true) {
        toast.success("Local GPU Handoff saved (CPU CLIP text queries also enabled; editable in Settings → Analyst).");
      } else {
        toast.success("Thresholds saved");
      }
    },
    onError: () => {
      if (thresholds) {
        setForm((prev) => ({
          ...prev,
          llm_gpu_handoff: thresholds.llm_gpu_handoff,
          clip_text_on_cpu: thresholds.clip_text_on_cpu,
        }));
      }
      toast.error("Failed to save thresholds");
    },
  });

  function handleSaveQuality() {
    if (!thresholds) return;
    const changed: Partial<Thresholds> = {};
    for (const field of FIELDS) {
      if (form[field.key] !== thresholds[field.key]) {
        (changed as Record<string, unknown>)[field.key] = form[field.key];
      }
    }
    if (form.auto_unload_after_scoring !== thresholds.auto_unload_after_scoring) {
      changed.auto_unload_after_scoring = form.auto_unload_after_scoring;
    }
    if (Object.keys(changed).length === 0) {
      toast("No changes to save");
      return;
    }
    mutation.mutate(changed);
  }

  function handleResetQuality() {
    setForm((prev) => {
      const next: Record<string, unknown> = {
        ...prev,
        auto_unload_after_scoring: DEFAULTS.auto_unload_after_scoring,
      };
      for (const field of FIELDS) {
        next[field.key] = DEFAULTS[field.key];
      }
      return next as unknown as Thresholds;
    });
  }

  const isQualityChanged = Boolean(
    thresholds &&
      (FIELDS.some((f) => form[f.key] !== thresholds[f.key]) ||
        form.auto_unload_after_scoring !== thresholds.auto_unload_after_scoring),
  );

  function handleSaveVersioning() {
    if (!thresholds) return;
    if (form.versioning_mode === thresholds.versioning_mode) {
      toast("No changes to save");
      return;
    }
    mutation.mutate({ versioning_mode: form.versioning_mode });
  }

  function handleResetVersioning() {
    setForm((prev) => ({ ...prev, versioning_mode: DEFAULTS.versioning_mode }));
  }

  const isVersioningChanged = Boolean(
    thresholds && form.versioning_mode !== thresholds.versioning_mode,
  );

  function handleSaveOllama() {
    if (!thresholds) return;
    const changed: Partial<Thresholds> = {};
    if (form.ollama_max_concurrent !== thresholds.ollama_max_concurrent) {
      changed.ollama_max_concurrent = form.ollama_max_concurrent;
    }
    if (form.ollama_image_max_px !== thresholds.ollama_image_max_px) {
      changed.ollama_image_max_px = form.ollama_image_max_px;
    }
    if (form.ollama_timeout_s !== thresholds.ollama_timeout_s) {
      changed.ollama_timeout_s = form.ollama_timeout_s;
    }
    if (Object.keys(changed).length === 0) return;
    mutation.mutate(changed);
  }

  const isOllamaChanged = Boolean(
    thresholds &&
      (form.ollama_max_concurrent !== thresholds.ollama_max_concurrent ||
        form.ollama_image_max_px !== thresholds.ollama_image_max_px ||
        form.ollama_timeout_s !== thresholds.ollama_timeout_s),
  );

  type SettingsTab = "gallery" | "captioning" | "labels" | "ui" | "quality" | "versioning" | "providers" | "analyst" | "comfyui" | "secrets";
  const VALID_TABS: readonly SettingsTab[] = ["gallery", "captioning", "labels", "ui", "quality", "versioning", "providers", "analyst", "comfyui", "secrets"];
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get("tab") as SettingsTab | null;
  const [localTab, setLocalTab] = useState<SettingsTab>("gallery");
  const activeTab: SettingsTab = tabParam && VALID_TABS.includes(tabParam) ? tabParam : localTab;
  function setActiveTab(next: SettingsTab) {
    setLocalTab(next);
    if (searchParams.get("tab")) {
      const nextParams = new URLSearchParams(searchParams);
      nextParams.set("tab", next);
      setSearchParams(nextParams, { replace: true });
    }
  }

  // Gallery checkbox size lives in uiPrefsStore (not local state) so dragging the
  // slider re-renders gallery cards live, including a GalleryPage in another pane.
  const checkboxSize = useUiPrefsStore((s) => s.galleryCheckboxSize);
  const setGalleryCheckboxSize = useUiPrefsStore((s) => s.setGalleryCheckboxSize);

  // ComfyUI connection test
  const [pingResult, setPingResult] = useState<{ ok: boolean; error?: string } | null>(null);
  const [pinging, setPinging] = useState(false);
  const [showWorkflowDirPicker, setShowWorkflowDirPicker] = useState(false);
  async function testComfyConnection() {
    setPinging(true);
    setPingResult(null);
    try {
      setPingResult(await comfyApi.ping(form.comfyui_url || undefined));
    } catch {
      setPingResult({ ok: false, error: "Request failed" });
    } finally {
      setPinging(false);
    }
  }

  // Captioning models (loaded lazily when tab is first opened)
  const { data: captioningModels } = useQuery({
    queryKey: ["captioning-models"],
    queryFn: captioningApi.models,
    staleTime: Infinity,
    enabled: activeTab === "captioning",
  });

  // Secrets (API Keys tab). Its own query key — never ["settings","thresholds"], which six
  // other screens cache — and gated on the tab so secrets never go over the wire for anyone
  // who does not open it, following the ["captioning-models"] lazy-tab pattern above.
  const { data: secrets } = useQuery({
    queryKey: ["settings", "secrets"],
    queryFn: settingsApi.getSecrets,
    enabled: activeTab === "secrets",
  });

  const secretsMutation = useMutation({
    mutationFn: (body: SecretsUpdate) => settingsApi.updateSecrets(body),
    // Invalidate rather than write the response into the cache: the fresh GET is also a
    // client-side guard against ever holding a value that came back from a write.
    onSuccess: (data, body) => {
      qc.invalidateQueries({ queryKey: ["settings", "secrets"] });
      const key = Object.keys(body)[0] as SecretKey | undefined;
      if (key && body[key] === "") {
        // The toast comes from the *response* — only it knows whether clearing the override
        // revealed an inherited .env value or left the secret unset entirely.
        toast.success(data[key].source === "env" ? "Cleared — using the .env value" : "Cleared");
      } else {
        toast.success("Saved");
      }
    },
    onError: (e: unknown) => toast.error(apiErrorDetail(e, "Failed to save key")),
  });

  // One mutation drives all three rows, so a bare `isPending` greys out the two rows the
  // user did not touch. `variables` is the in-flight body, and every call sends exactly one
  // key — the same `Object.keys(body)[0]` idiom onSuccess uses to name the field. No state.
  const pendingSecret = secretsMutation.isPending
    ? (Object.keys(secretsMutation.variables ?? {})[0] as SecretKey | undefined)
    : undefined;

  // Providers state

  const { data: providers = [] } = useQuery({
    queryKey: ["providers"],
    queryFn: providersApi.list,
    staleTime: 30_000,
  });
  const { data: providerRuntime, isError: providerRuntimeError } = useQuery({
    queryKey: PROVIDER_RUNTIME_KEY,
    queryFn: providersApi.runtimeStatus,
    enabled: activeTab === "providers" && form.llm_gpu_handoff,
    refetchInterval: activeTab === "providers" && form.llm_gpu_handoff ? 5_000 : false,
    staleTime: 2_000,
    retry: false,
  });
  const modelOpts = captionModelOptions(captioningModels, providers);

  // Blank the <select> when the saved default is not among the offered models —
  // it went stale the day `GET /captioning/models` stopped returning the registry's
  // scorers, detectors and embedders, so a user whose default was `dino` keeps a
  // localStorage value with no matching <option>. The loading-state fallback
  // further down does not cover it: that only fires before the query resolves.
  //
  // Derived during render, and deliberately NOT written back — do not "finish
  // this" by adding a `localStorage.removeItem`. `modelOpts` is empty for a whole
  // group whenever that service is merely unavailable: the backend swallows a
  // down Ollama daemon and returns `[]`, and `providers` is a separate query
  // defaulting to `[]` that can resolve *after* `captioning-models`. Both make a
  // perfectly good `ollama:llava` / `openai_compat:{id}` default look stale for a
  // render, and deleting the key destroys a saved preference permanently and
  // silently. A blank <select> is recoverable on the next render; the delete is not.
  const staleDefaultModel =
    !!captioningModels && !!captionDefaultModel && !modelOpts.some((o) => o.id === captionDefaultModel);
  const resolvedDefaultModel = staleDefaultModel ? "" : captionDefaultModel;

  const [providerForm, setProviderForm] = useState<ProviderCreate & { id?: string }>({ name: "", base_url: "", api_key: "", default_model: "", max_image_px: 1024, max_tokens: 2048, timeout_s: 300, max_concurrent: 1 });
  const [showProviderForm, setShowProviderForm] = useState(false);
  const [editingProviderId, setEditingProviderId] = useState<string | null>(null);
  const [deletingProvider, setDeletingProvider] = useState<ProviderOut | null>(null);

  const createProviderMutation = useMutation({
    mutationFn: (body: ProviderCreate) => providersApi.create(body),
    onSuccess: (created) => {
      toast.success("Provider added");
      qc.setQueryData<ProviderOut[]>(["providers"], (old) => (old ? [...old, created] : [created]));
      void qc.invalidateQueries({ queryKey: ["providers"] });
      void qc.invalidateQueries({ queryKey: ["captioning-models"] });
      void qc.invalidateQueries({ queryKey: ["caption-check-options"] });
      void qc.invalidateQueries({ queryKey: ["attributes"] });
      void qc.invalidateQueries({ queryKey: PROVIDER_RUNTIME_KEY });
      setShowProviderForm(false); setEditingProviderId(null);
    },
    onError: (e: unknown) => toast.error(apiErrorDetail(e, "Failed to save provider")),
  });
  const updateProviderMutation = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Parameters<typeof providersApi.update>[1] }) =>
      providersApi.update(id, body),
    onSuccess: (updated) => {
      toast.success("Provider updated");
      qc.setQueryData<ProviderOut[]>(["providers"], (old) =>
        old ? old.map((p) => (p.id === updated.id ? updated : p)) : [updated],
      );
      void qc.invalidateQueries({ queryKey: ["providers"] });
      void qc.invalidateQueries({ queryKey: ["captioning-models"] });
      void qc.invalidateQueries({ queryKey: ["caption-check-options"] });
      void qc.invalidateQueries({ queryKey: ["attributes"] });
      void qc.invalidateQueries({ queryKey: PROVIDER_RUNTIME_KEY });
      // A new address or typed size changes the chat's context meter.
      void qc.invalidateQueries({ queryKey: ["provider-context-window"] });
      void qc.invalidateQueries({ queryKey: ["chat-preview"] });
      // Send images changes which models a chat's check and look-for cards may offer.
      void qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      setShowProviderForm(false); setEditingProviderId(null);
    },
    onError: () => toast.error("Failed to update provider"),
  });
  const deleteProviderMutation = useMutation({
    mutationFn: (id: string) => providersApi.delete(id),
    onSuccess: (_data, deletedId) => {
      toast.success("Provider deleted");
      qc.setQueryData<ProviderOut[]>(["providers"], (old) => old?.filter((p) => p.id !== deletedId));
      void qc.invalidateQueries({ queryKey: ["providers"] });
      void qc.invalidateQueries({ queryKey: ["captioning-models"] });
      void qc.invalidateQueries({ queryKey: ["caption-check-options"] });
      void qc.invalidateQueries({ queryKey: ["attributes"] });
      void qc.invalidateQueries({ queryKey: PROVIDER_RUNTIME_KEY });
      setDeletingProvider(null);
    },
    onError: () => toast.error("Failed to delete provider"),
  });

  function providerUrlIsRemote(url: string): boolean {
    try {
      return !["localhost", "127.0.0.1", "[::1]", "::1"].includes(new URL(url).hostname.toLowerCase());
    } catch {
      return true;
    }
  }

  /** What Send images will be after saving, when the form has not touched it: the
   *  server's rule (kept as is, unless the URL changes, which resets it to follow the URL). */
  function sendImagesShown(): boolean {
    if (providerForm.send_images !== undefined) return providerForm.send_images;
    const original = providers.find((p) => p.id === editingProviderId);
    // Trailing slashes stripped, as the server does before it compares.
    const bare = (u: string) => u.replace(/\/+$/, "");
    if (original && bare(original.base_url) === bare(providerForm.base_url)) return original.sends_images;
    return !providerUrlIsRemote(providerForm.base_url);
  }

  /** The address the provider was saved with, when the form has not changed it. */
  function savedAddressKept(): ProviderOut | undefined {
    const original = providers.find((p) => p.id === editingProviderId);
    const bare = (u: string) => u.replace(/\/+$/, "");
    return original && bare(original.base_url) === bare(providerForm.base_url) ? original : undefined;
  }

  /** What Context size will be after saving, when the form has not touched it: kept,
   *  unless the URL changes, which clears it (0 = detect), as the server does. */
  function contextTokensShown(): number {
    if (providerForm.context_tokens !== undefined) return providerForm.context_tokens;
    return savedAddressKept()?.context_tokens ?? 0;
  }

  // What the saved provider's server reports, beside Context size. Metadata only, so
  // debounced: typing a model name would otherwise ask the server for every prefix.
  const contextModel = useDebouncedValue(providerForm.default_model ?? "", 600);
  const contextWindowQuery = useQuery({
    queryKey: ["provider-context-window", editingProviderId, contextModel],
    queryFn: () => providersApi.contextWindow(editingProviderId!, contextModel || undefined),
    enabled: showProviderForm && !!editingProviderId,
    staleTime: 30_000,
    retry: false,
  });

  function openAddProvider() {
    setProviderForm({ name: "", base_url: "http://localhost:1234/v1", api_key: "", default_model: "", max_image_px: 1024, max_tokens: 2048, timeout_s: 300, max_concurrent: 1 });
    setEditingProviderId(null);
    setShowProviderForm(true);
  }

  function openEditProvider(p: ProviderOut) {
    setProviderForm({ name: p.name, base_url: p.base_url, api_key: "", default_model: p.default_model, max_image_px: p.max_image_px, max_tokens: p.max_tokens, timeout_s: p.timeout_s, max_concurrent: p.max_concurrent, billed: p.billed ?? undefined });
    setEditingProviderId(p.id);
    setShowProviderForm(true);
  }

  function handleSaveProvider() {
    if (!providerForm.name.trim() || !providerForm.base_url.trim()) { toast.error("Name and Base URL are required"); return; }
    if (editingProviderId) {
      updateProviderMutation.mutate({ id: editingProviderId, body: {
        name: providerForm.name,
        base_url: providerForm.base_url,
        ...(providerForm.api_key ? { api_key: providerForm.api_key } : {}),
        default_model: providerForm.default_model,
        max_image_px: providerForm.max_image_px,
        max_tokens: providerForm.max_tokens,
        timeout_s: providerForm.timeout_s,
        max_concurrent: providerForm.max_concurrent,
        ...(providerForm.billed !== undefined ? { billed: providerForm.billed } : {}),
        // Only when ticked or unticked in this form: sent back untouched, it would keep the
        // switch through a URL change, which the server resets it on.
        ...(providerForm.send_images !== undefined ? { send_images: providerForm.send_images } : {}),
        // The same rule: a typed size is about the old server's model, and a URL change
        // clears it unless this form set one.
        ...(providerForm.context_tokens !== undefined ? { context_tokens: providerForm.context_tokens } : {}),
      }});
    } else {
      createProviderMutation.mutate(providerForm);
    }
  }

  return (
    <div style={{ padding: "28px 32px", maxWidth: 980 }}>
      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, marginBottom: 20 }}>
        <div>
          <h1 style={{ fontSize: 18, fontWeight: 600, marginBottom: 4 }}>Settings</h1>
          <p style={{ color: "var(--fg-mute)", fontSize: 13, margin: 0 }}>
            Global configuration for this Crucible instance.
            {appVersion && (
              <>
                {" "}Crucible {appVersion} ·{" "}
                <a
                  href={releaseNotesUrl(appVersion)}
                  target="_blank"
                  rel="noreferrer"
                  style={{ color: "var(--accent-text)" }}
                >
                  Release notes
                </a>
              </>
            )}
          </p>
        </div>
        <PageGuide page="settings" />
      </div>

      <div className="tabs">
        <button className={`tab${activeTab === "gallery" ? " active" : ""}`} onClick={() => setActiveTab("gallery")}>Gallery</button>
        <button className={`tab${activeTab === "captioning" ? " active" : ""}`} onClick={() => setActiveTab("captioning")}>Captioning</button>
        <button className={`tab${activeTab === "labels" ? " active" : ""}`} onClick={() => setActiveTab("labels")}>Labels</button>
        <button className={`tab${activeTab === "ui" ? " active" : ""}`} onClick={() => setActiveTab("ui")}>UI Behavior</button>
        <button className={`tab${activeTab === "quality" ? " active" : ""}`} onClick={() => setActiveTab("quality")}>Quality Thresholds</button>
        <button className={`tab${activeTab === "versioning" ? " active" : ""}`} onClick={() => setActiveTab("versioning")}>Versioning</button>
        <button className={`tab${activeTab === "providers" ? " active" : ""}`} onClick={() => setActiveTab("providers")}>LLM Providers</button>
        <button className={`tab${activeTab === "analyst" ? " active" : ""}`} onClick={() => setActiveTab("analyst")}>Analyst</button>
        <button className={`tab${activeTab === "comfyui" ? " active" : ""}`} onClick={() => setActiveTab("comfyui")}>ComfyUI</button>
        <button className={`tab${activeTab === "secrets" ? " active" : ""}`} onClick={() => setActiveTab("secrets")}>API Keys</button>
      </div>

      {activeTab === "analyst" && (
        <div className="panel">
          <AnalystPanel />
        </div>
      )}

      {activeTab === "labels" && (
        <div className="panel">
          <LabelsPanel />
        </div>
      )}

      {activeTab === "secrets" && (
        <div className="panel">
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 20 }}>
            <p style={{ fontSize: 12.5, color: "var(--fg-mute)", margin: 0 }}>
              Keys saved here override the matching values in <code style={{ fontSize: 11 }}>.env</code>;
              clearing one goes back to the <code style={{ fontSize: 11 }}>.env</code> value. They are
              stored unencrypted in the local database, the same as LLM provider keys.
            </p>

            {!secrets && <div style={{ fontSize: 12.5, color: "var(--fg-dim)" }}>Loading…</div>}

            {secrets && (
              <>
                <SecretField
                  label="HuggingFace token"
                  help={
                    <>
                      Needed to download gated models such as PaliGemma-2. Create one at{" "}
                      <a href="https://huggingface.co/settings/tokens" target="_blank" rel="noreferrer" style={{ color: "var(--accent-text)" }}>
                        huggingface.co/settings/tokens
                      </a>
                      . A change applies to the next model download — a download already running keeps the old token.
                    </>
                  }
                  secret={secrets.hf_token}
                  envVar="HF_TOKEN"
                  busy={pendingSecret === "hf_token"}
                  onSave={(v) => secretsMutation.mutate({ hf_token: v })}
                  onClear={() => secretsMutation.mutate({ hf_token: "" })}
                />
                <SecretField
                  label="Gelbooru API key"
                  help="Raises the rate limit for Gelbooru tag lookups on the Booru page. Both this and the user ID are required — with either missing, lookups stay anonymous."
                  secret={secrets.gelbooru_api_key}
                  envVar="GELBOORU_API_KEY"
                  busy={pendingSecret === "gelbooru_api_key"}
                  onSave={(v) => secretsMutation.mutate({ gelbooru_api_key: v })}
                  onClear={() => secretsMutation.mutate({ gelbooru_api_key: "" })}
                />
                <SecretField
                  label="Gelbooru user ID"
                  help="The numeric user ID that goes with the API key above, from your Gelbooru account options page."
                  secret={secrets.gelbooru_user_id}
                  envVar="GELBOORU_USER_ID"
                  busy={pendingSecret === "gelbooru_user_id"}
                  onSave={(v) => secretsMutation.mutate({ gelbooru_user_id: v })}
                  onClear={() => secretsMutation.mutate({ gelbooru_user_id: "" })}
                />
              </>
            )}
          </div>
        </div>
      )}

      {activeTab === "comfyui" && (
        <div className="panel">
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>Server URL</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Base URL of your ComfyUI server (default port 8188). Used by the per-dataset ComfyUI
                generation page to queue workflows and import the results.
              </p>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input
                  className="input"
                  type="text"
                  placeholder="http://127.0.0.1:8188"
                  value={form.comfyui_url}
                  onChange={(e) => { setForm({ ...form, comfyui_url: e.target.value }); setPingResult(null); }}
                  style={{ flex: 1 }}
                />
                <button className="btn ghost" onClick={testComfyConnection} disabled={pinging}>
                  {pinging ? "Testing…" : "Test connection"}
                </button>
                <button
                  className="btn primary"
                  onClick={() => mutation.mutate({ comfyui_url: form.comfyui_url.trim() })}
                  disabled={!thresholds || form.comfyui_url.trim() === thresholds.comfyui_url}
                >
                  Save
                </button>
              </div>
              {pingResult && (
                <p style={{ fontSize: 12, marginTop: 8, color: pingResult.ok ? "var(--good)" : "var(--bad)" }}>
                  {pingResult.ok ? "✓ Connected to ComfyUI" : `✗ ${pingResult.error ?? "Connection failed"}`}
                </p>
              )}
            </div>
            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>Workflow folder</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Default folder scanned for exported API-format workflow .json files by the
                &ldquo;Scan folder&rdquo; button on the ComfyUI page. Must be a path on the machine
                running Crucible.
              </p>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input
                  className="input"
                  type="text"
                  placeholder="e.g. C:\ComfyUI\user\default\workflows\api"
                  value={form.comfy_workflow_dir}
                  onChange={(e) => setForm({ ...form, comfy_workflow_dir: e.target.value })}
                  style={{ flex: 1 }}
                />
                <button className="btn ghost" onClick={() => setShowWorkflowDirPicker(true)}>Browse…</button>
                <button
                  className="btn primary"
                  onClick={() => mutation.mutate({ comfy_workflow_dir: form.comfy_workflow_dir.trim() })}
                  disabled={!thresholds || form.comfy_workflow_dir.trim() === thresholds.comfy_workflow_dir}
                >
                  Save
                </button>
              </div>
            </div>
            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 4 }}>Local LLM GPU handoff</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 8px" }}>
                GPU handoff for local LLM servers (Strata, LM Studio, Ollama) now covers both ComfyUI and local ML models, and lives on the LLM Providers tab.
              </p>
              <button className="btn ghost sm" onClick={() => setActiveTab("providers")}>
                Open LLM Providers
              </button>
            </div>
          </div>
        </div>
      )}

      {showWorkflowDirPicker && (
        <DirPickerModal
          title="Select workflow folder"
          confirmLabel="Use folder"
          initialPath={form.comfy_workflow_dir}
          onConfirm={(path) => { setForm({ ...form, comfy_workflow_dir: path }); setShowWorkflowDirPicker(false); }}
          onCancel={() => setShowWorkflowDirPicker(false)}
        />
      )}

      {activeTab === "gallery" && (
        <div className="panel">
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 20 }}>
            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>Images per page</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Number of images loaded per page in the gallery. Lower values reduce memory usage with large high-resolution datasets.
              </p>
              <select
                className="select"
                value={pageSize}
                onChange={(e) => {
                  const v = parseInt(e.target.value, 10);
                  setPageSize(v);
                  localStorage.setItem(GALLERY_PAGE_SIZE_KEY, String(v));
                  toast.success("Gallery page size saved");
                }}
                style={{ width: 120 }}
              >
                <option value={25}>25</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
                <option value={200}>200</option>
              </select>
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>Selection checkbox size</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Size of the selection checkbox on gallery thumbnails. Increase it if the checkbox is
                hard to hit. Applies immediately.
              </p>
              <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                <input
                  type="range"
                  min={GALLERY_CHECKBOX_SIZE_MIN}
                  max={GALLERY_CHECKBOX_SIZE_MAX}
                  step={1}
                  value={checkboxSize}
                  onChange={(e) => setGalleryCheckboxSize(parseInt(e.target.value, 10))}
                  style={{ width: 180 }}
                />
                <span className="mono" style={{ fontSize: 12, minWidth: 44 }}>{checkboxSize}px</span>
                {/* Live preview — the actual gallery component, not a copy of it. */}
                <GalleryCheckbox size={checkboxSize} selected />
              </div>
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Subfolder rename on move</div>
              <RadioGroup
                name="subfolder_rename"
                options={[
                  { value: "on", label: "Rename to subfolder name (default)", desc: "Images are renamed to the subfolder slug when moved (e.g. moving to \"portraits\" renames files to portraits_001.jpg, portraits_002.jpg, …)." },
                  { value: "off", label: "Keep original filenames", desc: "Files keep their current names when moved to a subfolder. Only the subfolder metadata is updated." },
                ]}
                value={subfolderRename}
                onChange={(v) => {
                  setSubfolderRename(v as "on" | "off");
                  localStorage.setItem(SUBFOLDER_RENAME_KEY, v);
                  toast.success("Preference saved");
                }}
              />
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>License badge on cards</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Global display toggle. Applies right away to every open gallery.
              </p>
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5 }}>
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={galleryLicenseBadge}
                  onChange={(e) => {
                    setGalleryLicenseBadge(e.target.checked);
                    toast.success("Preference saved");
                  }}
                />
                Show each image's effective source license on its gallery card
              </label>
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>
                Style match meter on cards
                <HelpTip label="How the style match meter works" title="Style match meter">
                  Shows each image's relative rank (percentile) within this dataset's style scores.
                  Raw cosine scores depend on which embedding model was used, so a relative bar stays
                  consistent across modes. Images without a style score show no bar.
                </HelpTip>
              </div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Shows a thin bar under each thumbnail indicating its relative style-match rank within the dataset.
              </p>
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5 }} data-testid="style-meter-toggle">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={galleryStyleMeter}
                  onChange={(e) => {
                    setGalleryStyleMeter(e.target.checked);
                    toast.success("Preference saved");
                  }}
                />
                Show the style match meter on gallery cards
              </label>
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 6 }}>Attribute summary on cards</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                Shows a compact 1-line attribute summary on gallery cards when a dataset has structured attribute axes. Has no effect on datasets without axes.
              </p>
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5 }} data-testid="toggle-gallery-card-attributes">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={galleryCardAttributes}
                  onChange={(e) => {
                    setGalleryCardAttributes(e.target.checked);
                    toast.success("Preference saved");
                  }}
                />
                Show compact attribute summary on cards
              </label>
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 4 }}>Gallery defaults</div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 12px" }}>
                Applied the first time you open a dataset's gallery, before anything has been remembered for it.
                After that, your filter choices are remembered per-dataset (even across restarts) and take
                precedence — use the reset button in the gallery toolbar to clear them and fall back to these
                defaults again.
              </p>
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                  <label style={{ fontSize: 12.5, minWidth: 140 }}>Default sort</label>
                  <select
                    className="select"
                    value={galleryDefaultSort}
                    onChange={(e) => {
                      const v = parseInt(e.target.value, 10);
                      setGalleryDefaultSort(v);
                      localStorage.setItem(GALLERY_DEFAULT_SORT_KEY, String(v));
                      toast.success("Preference saved");
                    }}
                    style={{ flex: 1 }}
                  >
                    {SORT_OPTIONS.map((opt, i) => (
                      <option key={i} value={i}>{opt.label}</option>
                    ))}
                  </select>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                  <label style={{ fontSize: 12.5, minWidth: 140 }}>Default caption filter</label>
                  <select
                    className="select"
                    value={galleryDefaultCaption}
                    onChange={(e) => {
                      setGalleryDefaultCaption(e.target.value);
                      localStorage.setItem(GALLERY_DEFAULT_CAPTION_KEY, e.target.value);
                      toast.success("Preference saved");
                    }}
                    style={{ flex: 1 }}
                  >
                    <option value="all">All images</option>
                    <option value="captioned">Captioned only</option>
                    <option value="uncaptioned">Uncaptioned only</option>
                  </select>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                  <label style={{ fontSize: 12.5, minWidth: 140 }}>Default quality filter</label>
                  <select
                    className="select"
                    value={galleryDefaultQuality}
                    onChange={(e) => {
                      setGalleryDefaultQuality(e.target.value);
                      localStorage.setItem(GALLERY_DEFAULT_QUALITY_KEY, e.target.value);
                      toast.success("Preference saved");
                    }}
                    style={{ flex: 1 }}
                  >
                    <option value="">None</option>
                    <option value="is_blurry">Blurry</option>
                    <option value="is_noisy">Noisy</option>
                    <option value="is_uniform">Near-uniform</option>
                    <option value="has_watermark">Watermarked</option>
                    <option value="is_duplicate">Duplicate</option>
                    <option value="gate_rejected">Rejected by a run's gate</option>
                  </select>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {activeTab === "captioning" && (
          <div className="panel">
            <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: 0 }}>
                These fallback values apply only the first time you visit the Captioning page, or after resetting
                your remembered configuration there. Once you've used the page, your model, prompt, style, and
                other settings are remembered automatically (even across restarts) and take precedence over these
                defaults.
              </p>

              <div>
                <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 4 }}>Default model</div>
                <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                  Pre-selected when opening the Captioning page. Falls back to no selection if the model is not available.
                </p>
                <select
                  className="select"
                  value={resolvedDefaultModel}
                  onChange={(e) => {
                    setCaptionDefaultModel(e.target.value);
                    localStorage.setItem(CAPTION_DEFAULT_MODEL_KEY, e.target.value);
                    toast.success("Preference saved");
                  }}
                  style={{ width: "100%" }}
                >
                  <option value="">No default — select manually</option>
                  {["Local models", "Tagger", "Ollama", "Local providers", "Cloud providers"].map((group) => {
                    const items = modelOpts.filter((o) => o.group === group);
                    if (items.length === 0) return null;
                    return (
                      <optgroup key={group} label={group}>
                        {items.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                      </optgroup>
                    );
                  })}
                  {captioningModels === undefined && captionDefaultModel && (
                    <option value={captionDefaultModel}>{captionDefaultModel} (loading…)</option>
                  )}
                </select>
              </div>

              <div>
                <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 4 }}>Default caption style</div>
                <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                  Applied when opening the Captioning page. If the default model does not support this style, the first compatible style for that model will be used instead.
                </p>
                <select
                  className="select"
                  value={captionDefaultStyle}
                  onChange={(e) => {
                    setCaptionDefaultStyle(e.target.value);
                    localStorage.setItem(CAPTION_DEFAULT_STYLE_KEY, e.target.value);
                    toast.success("Preference saved");
                  }}
                  style={{ width: 200 }}
                >
                  <option value="detailed">Detailed</option>
                  <option value="short">Short</option>
                  <option value="tags">Tags</option>
                  <option value="promptgen">PromptGen</option>
                  <option value="booru">Booru</option>
                </select>
              </div>

              <div>
                <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Default scope</div>
                <RadioGroup
                  name="caption_default_scope"
                  options={[
                    { value: "uncaptioned", label: "Uncaptioned images only (default)", desc: "Only process images that don't have a caption yet." },
                    { value: "all", label: "All images", desc: "Process every image, overwriting or merging with existing captions depending on the delimiter mode." },
                  ]}
                  value={captionDefaultScope}
                  onChange={(v) => {
                    setCaptionDefaultScope(v);
                    localStorage.setItem(CAPTION_DEFAULT_SCOPE_KEY, v);
                    toast.success("Preference saved");
                  }}
                />
              </div>

              <div>
                <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 4 }}>Default delimiter mode</div>
                <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
                  How new captions are merged with existing ones when scope is set to "All images".
                </p>
                <select
                  className="select"
                  value={captionDefaultDelimiter}
                  onChange={(e) => {
                    setCaptionDefaultDelimiter(e.target.value);
                    localStorage.setItem(CAPTION_DEFAULT_DELIMITER_KEY, e.target.value);
                    toast.success("Preference saved");
                  }}
                  style={{ width: 200 }}
                >
                  <option value="overwrite">Overwrite</option>
                  <option value="append">Append</option>
                  <option value="prepend">Prepend</option>
                </select>
              </div>

              <div>
                <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Default options</div>
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {[
                    { state: captionDefaultStripRefs, setter: setCaptionDefaultStripRefs, key: CAPTION_DEFAULT_STRIP_REFS_KEY, label: "Strip refusals", desc: "Remove common AI refusal phrases from generated captions." },
                    { state: captionDefaultRename, setter: setCaptionDefaultRename, key: CAPTION_DEFAULT_RENAME_KEY, label: "Rename on caption", desc: "After captioning, rename each image file to the subfolder slug (e.g. portraits_001.jpg)." },
                    { state: captionDefaultSaveBackup, setter: setCaptionDefaultSaveBackup, key: CAPTION_DEFAULT_SAVE_BACKUP_KEY, label: "Save backup", desc: "Back up each image's existing .txt sidecar to .txt.bak before overwriting." },
                  ].map(({ state, setter, key, label, desc }) => (
                    <label key={key} style={{ display: "flex", alignItems: "flex-start", gap: 10, cursor: "pointer" }}>
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={state}
                        onChange={(e) => {
                          setter(e.target.checked);
                          localStorage.setItem(key, String(e.target.checked));
                          toast.success("Preference saved");
                        }}
                        style={{ marginTop: 2, flexShrink: 0 }}
                      />
                      <div>
                        <div style={{ fontSize: 13 }}>{label}</div>
                        <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>{desc}</div>
                      </div>
                    </label>
                  ))}
                </div>
              </div>

              <div>
                <button
                  className="btn ghost sm"
                  onClick={() => {
                    writeToServer(CAPTIONING_WORKFLOW_PATH, "DELETE");
                    const prefix = CAPTIONING_FILTERS_PREFIX + "-";
                    const toRemove: string[] = [];
                    for (let i = 0; i < localStorage.length; i++) {
                      const k = localStorage.key(i);
                      if (k?.startsWith(prefix)) toRemove.push(k);
                    }
                    toRemove.forEach(k => { try { localStorage.removeItem(k); } catch {} });
                    toast.success("Remembered captioning configuration cleared — defaults above will apply next visit.");
                  }}
                >
                  Reset remembered Captioning configuration
                </button>
              </div>
            </div>
          </div>
      )}

      {activeTab === "ui" && (
        <div className="panel">
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Appearance</div>
              <RadioGroup
                name="theme"
                options={[
                  { value: "dark", label: "Dark", desc: "Default dark theme." },
                  { value: "light", label: "Light", desc: "Low-glare neutral gray for bright rooms." },
                  { value: "system", label: "Match system", desc: "Follows your operating system appearance." },
                ]}
                value={themePref}
                onChange={(v) => {
                  setThemePrefState(v as ThemePref);
                  setThemePref(v as ThemePref);
                  toast.success("Preference saved");
                }}
              />
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Delete confirmation default button</div>
              <RadioGroup
                name="confirm_default"
                options={[
                  { value: "cancel", label: "Cancel (safe default)", desc: "The Cancel button is focused — pressing Enter will dismiss without deleting." },
                  { value: "confirm", label: "Confirm delete", desc: "The confirm button is focused — pressing Enter will proceed with deletion." },
                ]}
                value={confirmDefault}
                onChange={(v) => {
                  setConfirmDefault(v as "cancel" | "confirm");
                  localStorage.setItem(CONFIRM_DEFAULT_KEY, v);
                  toast.success("Preference saved");
                }}
              />
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Sidebar</div>
              <label style={{ display: "flex", alignItems: "flex-start", gap: 10, cursor: "pointer" }} data-testid="toggle-sidebar-booru">
                <input
                  type="checkbox"
                  className="checkbox"
                  style={{ marginTop: 2 }}
                  checked={showBooruInSidebar}
                  onChange={(e) => {
                    setShowBooruInSidebar(e.target.checked);
                    toast.success("Preference saved");
                  }}
                />
                <div>
                  <div style={{ fontSize: 13 }}>Show Booru Browser in sidebar</div>
                  <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                    Shows Booru in the sidebar's bottom Utility Dock (4 slots). Turn off to keep a 3-slot dock (Files, Logs, Settings).
                  </p>
                </div>
              </label>
            </div>

            <div>
              <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Folder sync</div>
              <label style={{ display: "flex", alignItems: "flex-start", gap: 10, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  className="checkbox"
                  style={{ marginTop: 2 }}
                  checked={form.auto_rescan_on_open}
                  onChange={(e) => {
                    const next = e.target.checked;
                    setForm((prev) => ({ ...prev, auto_rescan_on_open: next }));
                    mutation.mutate({ auto_rescan_on_open: next });
                  }}
                />
                <div>
                  <div style={{ fontSize: 13 }}>Auto-rescan dataset on open</div>
                  <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                    When opening a dataset gallery, scan its folder on disk for new images and
                    <code> .txt</code> captions added outside the app. Off by default.
                  </p>
                </div>
              </label>
            </div>

            <SynonymsSetting />
          </div>
        </div>
      )}

      {activeTab === "quality" && (
        <div className="panel">
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 20 }}>
            {isLoading ? (
              <div style={{ color: "var(--fg-mute)", fontSize: 13 }}>Loading…</div>
            ) : (
              <>
                {FIELDS.map((field) => (
                  <div key={field.key}>
                    <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 4 }}>
                      <div style={{ display: "inline-flex", alignItems: "center", minWidth: 180 }}>
                        <label
                          htmlFor={field.key}
                          style={{ fontWeight: 500, fontSize: 13 }}
                        >
                          {field.label}
                        </label>
                        {field.tip && (
                          <HelpTip label={`How ${field.key.replace("_threshold", "")} is measured`} title={field.label}>
                            {field.tip}
                          </HelpTip>
                        )}
                      </div>
                      <input
                        id={field.key}
                        className="input"
                        type="number"
                        step={field.step}
                        min={field.min}
                        max={field.max}
                        value={form[field.key] as number}
                        onChange={(e) =>
                          setForm((prev) => ({ ...prev, [field.key]: parseFloat(e.target.value) }))
                        }
                        style={{ width: 100 }}
                      />
                      {thresholds && form[field.key] !== thresholds[field.key] && (
                        <span style={{ fontSize: 11, color: "var(--fg-dim)", fontFamily: "Geist Mono, monospace" }}>
                          was {thresholds[field.key]}
                        </span>
                      )}
                    </div>
                    <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: 0, paddingLeft: 192 }}>
                      {field.description}
                    </p>
                  </div>
                ))}

                <div>
                  <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Model memory</div>
                  <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}>
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={form.auto_unload_after_scoring}
                        // Save-gated, unlike the Gallery tab's `auto_rescan_on_open`
                        // toggle it otherwise resembles: this tab *has* a Save button,
                        // and an inline `mutation.mutate` here invalidates
                        // ["settings","thresholds"], whose refetch re-runs `setForm`
                        // and silently discards every unsaved threshold edit beside
                        // it. Do not "restore consistency" by auto-saving this one.
                        onChange={(e) =>
                          setForm((prev) => ({
                            ...prev,
                            auto_unload_after_scoring: e.target.checked,
                          }))
                        }
                      />
                      Unload scoring models when a run finishes
                    </label>
                    <HelpTip label="About unloading scoring models" title="Unload scoring models">
                      Frees VRAM used by aesthetic (CLIP/SigLIP), watermark, DINOv2, and NSFW
                      models as soon as a scoring job ends, cancels, or fails. Captioning and
                      detection models stay loaded. Turn off if you re-score repeatedly and want
                      to skip reload time.
                    </HelpTip>
                  </div>
                  <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "4px 0 0 22px" }}>
                    Frees GPU memory used by scoring models after each run. Turn off to avoid reloading between runs.
                  </p>
                </div>

                <p style={{
                  fontSize: 12, color: "var(--fg-dim)",
                  background: "var(--surface-2)", border: "1px solid var(--line)",
                  borderRadius: "var(--r)", padding: "8px 12px", margin: 0,
                }}>
                  Changes apply to the next scoring run. Existing scored images are not re-flagged automatically — use Health → Re-flag from stored scores… to apply blur, noise, uniformity, watermark, or NSFW threshold changes without re-scoring.
                </p>

                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    className="btn primary"
                    onClick={handleSaveQuality}
                    disabled={mutation.isPending || !isQualityChanged}
                  >
                    {mutation.isPending ? "Saving…" : "Save"}
                  </button>
                  <button className="btn ghost" onClick={handleResetQuality}>
                    Reset to defaults
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {activeTab === "versioning" && (
        <div className="panel">
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            {isLoading ? (
              <div style={{ color: "var(--fg-mute)", fontSize: 13 }}>Loading…</div>
            ) : (
              <>
                <div>
                  <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Version control mode</div>
                  <RadioGroup
                    name="versioning_mode"
                    options={[
                      { value: "off", label: "Off", desc: "No version tracking. No disk space used." },
                      { value: "manual", label: "Manual snapshots", desc: "Snapshots only when you create them. All files are backed up at snapshot time (full point-in-time backup)." },
                      { value: "auto", label: "Automatic (copy-on-write)", desc: "Files are automatically backed up before any resize, upscale replace, or LUT replace. Lightweight snapshots; backups happen lazily on first overwrite." },
                    ]}
                    value={form.versioning_mode}
                    onChange={(v) => setForm((prev) => ({ ...prev, versioning_mode: v as "off" | "manual" | "auto" }))}
                  />
                  {thresholds && thresholds.versioning_mode !== "off" && form.versioning_mode === "off" && (
                    <p style={{ fontSize: 12, color: "var(--warn)", marginTop: 10, marginBottom: 0 }}>
                      Existing snapshots and backups are kept, but no new backups will be saved.
                    </p>
                  )}
                </div>

                <div>
                  <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>Branch snapshot behavior</div>
                  <RadioGroup
                    name="branch_snapshot"
                    options={[
                      { value: "ask", label: "Ask before branching (Recommended)", desc: "Show a prompt when creating a new branch or switching branches, letting you choose whether to save a snapshot." },
                      { value: "auto", label: "Auto-create snapshots", desc: "Always create snapshots automatically when branching or switching, without asking." },
                    ]}
                    value={branchSnapshot}
                    onChange={(v) => {
                      setBranchSnapshot(v as "ask" | "auto");
                      localStorage.setItem(BRANCH_SNAPSHOT_KEY, v);
                      toast.success("Preference saved");
                    }}
                  />
                </div>

                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    className="btn primary"
                    onClick={handleSaveVersioning}
                    disabled={mutation.isPending || !isVersioningChanged}
                  >
                    {mutation.isPending ? "Saving…" : "Save"}
                  </button>
                  <button className="btn ghost" onClick={handleResetVersioning}>
                    Reset to defaults
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
      {activeTab === "providers" && (
        <div className="panel">
          <div className="panel-h">
            <h3>OpenAI-Compatible Providers</h3>
            <div style={{ flex: 1 }} />
            <button className="btn ghost sm" onClick={openAddProvider}>+ Add Provider</button>
          </div>
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 0 }}>
            <p style={{ fontSize: 12.5, color: "var(--fg-mute)", margin: "0 0 12px" }}>
              Configure local servers (llama.cpp, LM Studio, kobold.cpp) or remote APIs (OpenAI, Groq, OpenRouter). All use the OpenAI-compatible API format.
            </p>
            <div style={{ fontSize: 12, color: "var(--fg-mute)", background: "var(--surface-2)", border: "1px solid var(--line)", borderRadius: "var(--r)", padding: "10px 12px", marginBottom: 16, lineHeight: 1.7 }}>
              <div style={{ fontWeight: 500, color: "var(--fg)", marginBottom: 4, fontSize: 12 }}>Quick setup</div>
              <div><strong style={{ color: "var(--fg)" }}>LM Studio</strong> — open the Local Server tab, start the server, use <code style={{ fontSize: 11 }}>http://localhost:1234/v1</code> — no API key needed</div>
              <div><strong style={{ color: "var(--fg)" }}>llama.cpp</strong> — run <code style={{ fontSize: 11 }}>llama-server -m model.gguf --port 8080</code>, use <code style={{ fontSize: 11 }}>http://localhost:8080/v1</code> — no API key needed</div>
              <div><strong style={{ color: "var(--fg)" }}>Gemini</strong> — get a free API key at <a href="https://aistudio.google.com/apikey" target="_blank" rel="noreferrer" style={{ color: "var(--accent-text)" }}>aistudio.google.com</a>, use <code style={{ fontSize: 11 }}>https://generativelanguage.googleapis.com/v1beta/openai</code></div>
              <div><strong style={{ color: "var(--fg)" }}>OpenAI</strong> — get an API key at <a href="https://platform.openai.com/api-keys" target="_blank" rel="noreferrer" style={{ color: "var(--accent-text)" }}>platform.openai.com/api-keys</a>, use <code style={{ fontSize: 11 }}>https://api.openai.com/v1</code></div>
              <div><strong style={{ color: "var(--fg)" }}>Groq</strong> — get a free API key at <a href="https://console.groq.com/keys" target="_blank" rel="noreferrer" style={{ color: "var(--accent-text)" }}>console.groq.com/keys</a>, use <code style={{ fontSize: 11 }}>https://api.groq.com/openai/v1</code></div>
            </div>

            {providers.length === 0 && !showProviderForm && (
              <div className="empty-state" style={{ padding: "32px 20px" }}>
                <span style={{ color: "var(--fg-dim)", fontSize: 12.5 }}>No providers configured. Add one to use OpenAI-compatible models in Captioning.</span>
              </div>
            )}

            {providers.map((p) => (
              <div key={p.id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "10px 0", borderBottom: "1px solid var(--line)" }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span style={{ fontWeight: 500, fontSize: 13 }}>{p.name}</span>
                    <span className={`badge dot ${p.is_remote ? "warn" : "good"}`} style={{ fontSize: 10 }}>
                      {p.is_remote ? "Remote" : "Local"}
                    </span>
                    {p.sends_images && (
                      <span
                        className="badge"
                        style={{ fontSize: 10 }}
                        title="Images may be sent to this provider (Captioning, Analyst chat, Checks, Attribute Tagger, and Visual Audit)"
                      >
                        Sends images
                      </span>
                    )}
                  </div>
                  <div style={{ fontSize: 11.5, color: "var(--fg-mute)", marginTop: 2 }}>
                    {p.base_url}
                    {p.default_model && <span style={{ marginLeft: 8, color: "var(--fg-dim)" }}>{p.default_model}</span>}
                  </div>
                  {p.api_key_masked && p.api_key_masked !== "" && (
                    <div style={{ fontSize: 11, color: "var(--fg-dim)", fontFamily: "Geist Mono, monospace", marginTop: 2 }}>
                      key: {p.api_key_masked}
                    </div>
                  )}
                  {/* Each check is for the default model; a chat or the Captioning page may
                      have checked others, which the line under it lists. */}
                  {p.default_model && (
                    <div style={{ marginTop: 6 }} data-testid={`provider-tools-${p.id}`}>
                      <ToolCheck providerId={p.id} model={p.default_model} verdict={p.tools_probe?.[p.default_model]} />
                    </div>
                  )}
                  <OtherModelsChecked probes={p.tools_probe} exclude={p.default_model} {...TOOL_VERDICT} testId={`provider-tools-others-${p.id}`} />
                  {p.sends_images && p.default_model && (
                    <div style={{ marginTop: 6 }} data-testid={`provider-logprobs-${p.id}`}>
                      <LogprobsCheck providerId={p.id} model={p.default_model} verdict={p.logprobs_probe[p.default_model]} />
                    </div>
                  )}
                  {p.sends_images && (
                    <OtherModelsChecked probes={p.logprobs_probe} exclude={p.default_model} {...LOGPROBS_VERDICT} testId={`provider-logprobs-others-${p.id}`} />
                  )}
                  {p.sends_images && p.default_model && (
                    <div style={{ marginTop: 6 }} data-testid={`provider-vision-${p.id}`}>
                      <VisionCheck providerId={p.id} model={p.default_model} verdict={p.vision_probe?.[p.default_model]} maxImagePx={p.max_image_px} />
                    </div>
                  )}
                  {p.sends_images && (
                    <OtherModelsChecked probes={p.vision_probe} exclude={p.default_model} {...VISION_VERDICT} testId={`provider-vision-others-${p.id}`} />
                  )}
                </div>
                <button className="btn ghost sm" onClick={() => openEditProvider(p)}>Edit</button>
                <button className="btn ghost sm" style={{ color: "var(--bad)" }} onClick={() => setDeletingProvider(p)}>Delete</button>
              </div>
            ))}

            {showProviderForm && (
              <div style={{ marginTop: 16, padding: "16px", background: "var(--surface-2)", borderRadius: "var(--r)", border: "1px solid var(--line)" }}>
                <h4 style={{ margin: "0 0 12px", fontSize: 13 }}>{editingProviderId ? "Edit Provider" : "New Provider"}</h4>
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  <div className="form-row" style={{ gap: 8 }}>
                    <label style={{ fontSize: 12.5, minWidth: 120 }}>Name</label>
                    <input className="input" placeholder="LM Studio" value={providerForm.name} onChange={(e) => setProviderForm((f) => ({ ...f, name: e.target.value }))} style={{ flex: 1 }} />
                  </div>
                  <div className="form-row" style={{ gap: 8 }}>
                    <label style={{ fontSize: 12.5, minWidth: 120 }}>Base URL</label>
                    <input className="input" placeholder="http://localhost:1234/v1" value={providerForm.base_url} onChange={(e) => setProviderForm((f) => ({ ...f, base_url: e.target.value }))} style={{ flex: 1 }} />
                  </div>
                  {providerForm.base_url && providerUrlIsRemote(providerForm.base_url) && (
                    <p style={{ fontSize: 11.5, color: "var(--warn)", margin: "0 0 4px" }}>
                      {sendImagesShown()
                        ? "Remote URL — images may be sent to this server when using Captioning or other vision features."
                        : "Remote URL — Send images is off by default; turn it on below to use this provider for Captioning or other image features."}
                    </p>
                  )}
                  <div className="form-row" style={{ gap: 8 }}>
                    <label style={{ fontSize: 12.5, minWidth: 120 }}>API Key</label>
                    <input
                      className="input" type="password"
                      placeholder={editingProviderId ? "Leave blank to keep existing key" : "sk-… (or leave blank for local servers)"}
                      value={providerForm.api_key}
                      onChange={(e) => setProviderForm((f) => ({ ...f, api_key: e.target.value }))}
                      style={{ flex: 1 }}
                    />
                  </div>
                  <div className="form-row" style={{ gap: 8 }}>
                    <label style={{ fontSize: 12.5, minWidth: 120 }}>Default model</label>
                    <ModelPicker
                      value={providerForm.default_model ?? ""}
                      onChange={(v) => setProviderForm((f) => ({ ...f, default_model: v }))}
                      providerId={editingProviderId ?? undefined}
                      baseUrl={providerForm.base_url}
                      placeholder="e.g. gpt-4o-mini or llava:latest"
                    />
                  </div>
                  {/* Typed, not a slider, for the same reason as Max tokens below:
                      a range input cannot express "no upper bound", and its old
                      max={2048} was itself the ceiling — a provider happy to take a
                      4K frame could not be told to. Encoding only downscales, so a
                      value above the image's long edge just sends it untouched. */}
                  <div className="form-row" style={{ gap: 8 }}>
                    <div style={{ minWidth: 120 }}>
                      <label style={{ fontSize: 12.5 }}>Max image size</label>
                      <p style={{ fontSize: 11, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                        Resizes the longest edge (JPEG) before sending. Min 128 px; no upper limit.
                      </p>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <NumberField
                        className="input"
                        min={128}
                        value={providerForm.max_image_px ?? 1024}
                        clamp={(n) => Math.min(2 ** 31 - 1, Math.max(128, Math.round(n)))}
                        onCommit={(n) => setProviderForm((f) => ({ ...f, max_image_px: n }))}
                        style={{ width: 140 }}
                      />
                      <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>px</span>
                    </div>
                  </div>
                  {/* Typed, not a slider: a range input cannot express "no upper
                      bound", and its old max={16384} was itself the ceiling
                      reasoning models hit. NumberField holds the raw string as a
                      draft and clamps on blur, so typing a long number is not
                      rewritten keystroke by keystroke — which is why Max image
                      size above is typed too. */}
                  <div className="form-row" style={{ gap: 8 }}>
                    <div style={{ minWidth: 120 }}>
                      <div style={{ display: "inline-flex", alignItems: "center" }}>
                        <label style={{ fontSize: 12.5 }}>Max tokens</label>
                        <HelpTip label="How Max tokens works" title="Max tokens">
                          Hard upper limit on output tokens across all features (Captioning, Analyst
                          chat, Checks, Attribute Tagger, Visual Audit, and ComfyUI prompts). Short
                          yes/no and JSON tasks may request fewer tokens for speed and never exceed
                          this limit.
                        </HelpTip>
                      </div>
                      <p style={{ fontSize: 11, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                        Hard upper limit per reply across all features. Short yes/no and JSON tasks may request fewer tokens for speed and never exceed this limit.
                      </p>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <NumberField
                        className="input"
                        min={1}
                        value={providerForm.max_tokens ?? 2048}
                        clamp={(n) => Math.min(2 ** 31 - 1, Math.max(1, Math.round(n)))}
                        onCommit={(n) => setProviderForm((f) => ({ ...f, max_tokens: n }))}
                        style={{ width: 140 }}
                      />
                    </div>
                  </div>
                  <div className="form-row" style={{ gap: 8 }}>
                    <div style={{ minWidth: 120 }}>
                      <div style={{ display: "inline-flex", alignItems: "center" }}>
                        <label htmlFor="provider-context-tokens" style={{ fontSize: 12.5 }}>
                          Context size
                        </label>
                        <HelpTip label="How context size detection works" title="Context size">
                          Used by the Analyst chat's context meter and to cap chat history,
                          tool-result budgets, and attached image counts. Setting 0 queries the
                          server automatically (supported by llama.cpp, Strata, vLLM, loaded LM
                          Studio models, and catalogues that report context_length). Most remote
                          APIs and Ollama do not report this, so enter the model's context size
                          manually (minimum 512).
                        </HelpTip>
                      </div>
                      <p style={{ fontSize: 11, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                        Max request tokens for the analyst context meter. Use 0 to auto-detect, or enter a size (min 512).
                      </p>
                    </div>
                    <div style={{ display: "grid", gap: 4 }}>
                      <NumberField
                        id="provider-context-tokens"
                        className="input"
                        min={0}
                        value={contextTokensShown()}
                        clamp={(n) => (n < 1 ? 0 : Math.min(2 ** 31 - 1, Math.max(512, Math.round(n))))}
                        onCommit={(n) => setProviderForm((f) => ({ ...f, context_tokens: n }))}
                        style={{ width: 140 }}
                      />
                      {editingProviderId && savedAddressKept() && contextWindowQuery.data && (
                        <span style={{ fontSize: 11, color: "var(--fg-mute)" }} data-testid="provider-context-detected">
                          {contextWindowQuery.data.source === "typed"
                            ? "Using the typed size."
                            : contextWindowQuery.data.tokens != null
                              ? `The server reports ${contextWindowQuery.data.tokens.toLocaleString()} tokens.`
                              : contextWindowQuery.data.detail}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="form-row" style={{ gap: 8 }}>
                    <div style={{ minWidth: 120 }}>
                      <div style={{ display: "inline-flex", alignItems: "center" }}>
                        <label style={{ fontSize: 12.5 }}>Timeout</label>
                        <HelpTip label="How provider timeout works" title="Request timeout">
                          Applies to a single request with no automatic retry. Raise this if a slow
                          local reasoning model needs more than 300 s on large images. Clicking Stop
                          during captioning lets in-flight requests finish up to this timeout.
                        </HelpTip>
                      </div>
                      <p style={{ fontSize: 11, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                        Max seconds to wait for a single response (10–3600).
                      </p>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <NumberField
                        className="input"
                        min={10} max={3600}
                        value={providerForm.timeout_s ?? 300}
                        clamp={(n) => Math.min(3600, Math.max(10, Math.round(n)))}
                        onCommit={(n) => setProviderForm((f) => ({ ...f, timeout_s: n }))}
                        style={{ width: 140 }}
                      />
                      <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>s</span>
                    </div>
                  </div>
                  <div className="form-row" style={{ gap: 8 }}>
                    <div style={{ minWidth: 120 }}>
                      <label style={{ fontSize: 12.5 }}>Max concurrent requests</label>
                      <p style={{ fontSize: 11, color: "var(--fg-mute)", margin: "2px 0 0" }}>
                        Images sent in parallel (1–16). Match your server's parallel slots.
                      </p>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <NumberField
                        className="input"
                        min={1} max={16}
                        value={providerForm.max_concurrent ?? 1}
                        clamp={(n) => Math.min(16, Math.max(1, Math.round(n)))}
                        onCommit={(n) => setProviderForm((f) => ({ ...f, max_concurrent: n }))}
                        style={{ width: 140 }}
                      />
                    </div>
                  </div>
                  {/* Untouched (billed undefined) follows the URL, as the server does for NULL. */}
                  <div className="form-row" style={{ gap: 8 }}>
                    <label style={{ fontSize: 12.5, display: "flex", alignItems: "center", gap: 6 }}>
                      <input
                        type="checkbox"
                        checked={providerForm.billed ?? providerUrlIsRemote(providerForm.base_url)}
                        onChange={(e) => setProviderForm((f) => ({ ...f, billed: e.target.checked }))}
                      />
                      Billed provider (applies paid-call caps and token budgets)
                    </label>
                  </div>
                  {/* Untouched (send_images undefined) is not sent: see handleSaveProvider. */}
                  <div className="form-row" style={{ gap: 8, flexDirection: "column", alignItems: "flex-start" }}>
                    <label style={{ fontSize: 12.5, display: "flex", alignItems: "center", gap: 6 }}>
                      <input
                        type="checkbox"
                        data-testid="provider-send-images"
                        checked={sendImagesShown()}
                        onChange={(e) => setProviderForm((f) => ({ ...f, send_images: e.target.checked }))}
                      />
                      Allow sending images to this provider
                    </label>
                    <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
                      On by default for local servers, off for remote APIs. Required for Captioning, Analyst chat, Checks, Attribute Tagger, and Visual Audit.
                    </span>
                  </div>
                  <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
                    <button className="btn primary sm" onClick={handleSaveProvider} disabled={createProviderMutation.isPending || updateProviderMutation.isPending}>
                      {(createProviderMutation.isPending || updateProviderMutation.isPending) ? "Saving…" : editingProviderId ? "Update" : "Add Provider"}
                    </button>
                    <button className="btn ghost sm" onClick={() => { setShowProviderForm(false); setEditingProviderId(null); }}>Cancel</button>
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {activeTab === "providers" && (
        <div className="panel" style={{ marginTop: 16 }} data-testid="ollama-settings-panel">
          <div className="panel-h">
            <h3>Ollama</h3>
          </div>
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <div>
              <label htmlFor="ollama-max-concurrent" style={{ display: "block", fontWeight: 500, fontSize: 13, marginBottom: 6 }}>
                Max concurrent requests
              </label>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 8px" }}>
                How many images a caption job sends Ollama at once. Raise it only if Ollama runs with OLLAMA_NUM_PARALLEL above 1.
              </p>
              <NumberField
                id="ollama-max-concurrent"
                className="input"
                min={1} max={16}
                value={form.ollama_max_concurrent ?? 1}
                clamp={(n) => Math.min(16, Math.max(1, Math.round(n)))}
                onCommit={(n) => setForm((prev) => ({ ...prev, ollama_max_concurrent: n }))}
                style={{ width: 140 }}
              />
            </div>

            <div>
              <label htmlFor="ollama-image-max-px" style={{ display: "block", fontWeight: 500, fontSize: 13, marginBottom: 6 }}>
                Max image size
              </label>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 8px" }}>
                Resizes the longest edge (JPEG) before sending to Ollama. Min 128 px; no upper limit. Overrides <code style={{ fontSize: 11 }}>OLLAMA_IMAGE_MAX_PX</code> in <code style={{ fontSize: 11 }}>.env</code>.
              </p>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <NumberField
                  id="ollama-image-max-px"
                  className="input"
                  min={128}
                  value={form.ollama_image_max_px ?? 1024}
                  clamp={(n) => Math.min(2 ** 31 - 1, Math.max(128, Math.round(n)))}
                  onCommit={(n) => setForm((prev) => ({ ...prev, ollama_image_max_px: n }))}
                  style={{ width: 140 }}
                />
                <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>px</span>
              </div>
            </div>

            <div>
              <label htmlFor="ollama-timeout-s" style={{ display: "block", fontWeight: 500, fontSize: 13, marginBottom: 6 }}>
                Timeout
              </label>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 8px" }}>
                Max seconds to wait for a single Ollama caption response (10–3600).
              </p>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <NumberField
                  id="ollama-timeout-s"
                  className="input"
                  min={10} max={3600}
                  value={form.ollama_timeout_s ?? 300}
                  clamp={(n) => Math.min(3600, Math.max(10, Math.round(n)))}
                  onCommit={(n) => setForm((prev) => ({ ...prev, ollama_timeout_s: n }))}
                  style={{ width: 140 }}
                />
                <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>s</span>
              </div>
            </div>

            <div>
              <button
                className="btn primary"
                onClick={handleSaveOllama}
                disabled={!thresholds || mutation.isPending || !isOllamaChanged}
              >
                {mutation.isPending ? "Saving…" : "Save"}
              </button>
            </div>
          </div>
        </div>
      )}

      {activeTab === "providers" && (
        <div className="panel" style={{ marginTop: 16 }}>
          <div className="panel-h">
            <h3>Local GPU Handoff</h3>
            <div style={{ flex: 1 }} />
            <span
              data-testid="gpu-handoff-runtime-status"
              className={`badge dot ${
                !form.llm_gpu_handoff
                  ? ""
                  : providerRuntime?.urgent_status?.kind === "gpu_busy"
                    ? "warn"
                    : providerRuntime?.urgent_status?.kind === "slot_wait"
                      ? "info"
                      : providerRuntime?.servers.some((s) => s.mode !== "full")
                        ? "info"
                        : providerRuntime?.has_local_providers
                          ? "good"
                          : ""
              }`}
            >
              {!form.llm_gpu_handoff
                ? "Off"
                : providerRuntimeError
                  ? "Unavailable"
                  : !providerRuntime
                    ? "Checking…"
                    : providerRuntime.urgent_status
                      ? providerRuntime.urgent_status.label
                      : !providerRuntime.has_local_providers && providerRuntime.servers.length === 0
                        ? "No local providers"
                        : providerRuntime.servers.some((s) => s.mode !== "full")
                          ? providerRuntime.servers
                              .filter((s) => s.mode !== "full")
                              .map((s) => `${s.label}: ${s.mode.toUpperCase()}`)
                              .join(" · ")
                          : "Idle · Ready"}
            </span>
          </div>
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                <label style={{ display: "flex", gap: 8, alignItems: "center", fontWeight: 500, fontSize: 13 }}>
                  <input
                    type="checkbox"
                    data-testid="llm-gpu-handoff-toggle"
                    checked={form.llm_gpu_handoff}
                    disabled={!thresholds || mutation.isPending}
                    onChange={(e) => {
                      const next = e.target.checked;
                      const autoEnableClipCpu = next && !form.clip_text_on_cpu;
                      const patch: Partial<Thresholds> = {
                        llm_gpu_handoff: next,
                        ...(autoEnableClipCpu ? { clip_text_on_cpu: true } : {}),
                      };
                      setForm((prev) => ({ ...prev, ...patch }));
                      mutation.mutate(patch);
                    }}
                  />
                  Share GPU between local LLMs, ComfyUI, and local ML models
                </label>
                <HelpTip label="About Local GPU Handoff" title="Local GPU Handoff">
                  Applies only to local LLM servers (Strata, LM Studio, Ollama) on the same GPU as
                  Crucible and ComfyUI. Remote APIs are never touched. Before ComfyUI generates,
                  Crucible unloads loaded local LLM models. Before a local ML model (scoring,
                  captioning, detection, upscaling) allocates VRAM, Crucible asks elastic Strata to
                  shrink its cache first and unloads local LLM models when needed, and frees idle ML
                  models before local LLM jobs start. Leave off if your GPU fits everything at once.
                </HelpTip>
              </div>
              <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "6px 0 0 24px" }}>
                Coordinates VRAM for local Strata, LM Studio, and Ollama servers when ComfyUI or local ML models run.
                Leave off if your GPU has room for both. Turning this on also defaults{" "}
                <button
                  type="button"
                  className="btn ghost sm"
                  style={{ padding: "0 4px", height: "auto", fontSize: 12, textDecoration: "underline" }}
                  onClick={() => setActiveTab("analyst")}
                >
                  CLIP text queries on CPU
                </button>{" "}
                to on (you can change it back anytime).
              </p>
            </div>
          </div>
        </div>
      )}

      {deletingProvider && (
        <ConfirmDialog
          title={`Delete "${deletingProvider.name}"?`}
          message="This provider will be removed from Crucible. Any captioning jobs using this provider will fail."
          confirmLabel="Delete"
          danger
          onConfirm={() => deleteProviderMutation.mutate(deletingProvider.id)}
          onCancel={() => setDeletingProvider(null)}
        />
      )}
    </div>
  );
}
