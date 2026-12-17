import client from "./client";
import type { ComfyGenSettings } from "./comfy";
import type { CaptioningWorkflow } from "../constants/captioningWorkflow";

export interface PromptPreset {
  id: string;
  name: string;
  model: string;
  style: string;
  prompt: string;
}

export type PromptPresetCreate = Omit<PromptPreset, "id">;

/** A saved "Instructions" text for the ComfyUI Generate prompts window. A list of its
 *  own: caption presets carry a caption model and style that mean nothing there. */
export interface PromptGenPreset {
  id: string;
  name: string;
  instructions: string;
}

export type PromptGenPresetCreate = Omit<PromptGenPreset, "id">;

export interface LegacyImportBody {
  presets?: unknown[];
  comfy_gen_settings?: Record<string, ComfyGenSettings>;
  captioning_workflow?: Partial<CaptioningWorkflow>;
  categories?: unknown[];
}

export type LegacyImportStatus = "stored" | "same" | "conflict" | "rejected" | "discarded";

export interface LegacyImportReport {
  presets?: { created: number; skipped: number; rejected: number[] };
  comfy_gen_settings?: Record<string, LegacyImportStatus>;
  captioning_workflow?: LegacyImportStatus;
  categories?: { created: number; rejected: number[] };
}

/** Under `/api/v1`, for `writeToServer`: this page saves as the user types. */
export const CAPTIONING_WORKFLOW_PATH = "/app-data/captioning-workflow";

/** Under `/api/v1`, for `writeToServer`: the Runs page saves its form as it changes. */
export const RUN_FORM_PATH = "/app-data/run-form";

/** Under `/api/v1`, for `writeToServer`: the gallery selection bar's chosen actions. */
export const SELECTION_BAR_PATH = "/app-data/selection-bar";

/** The one-time carry-over waits at most this long. The shared axios client sets no
 *  timeout, and every query for this data waits on the import. */
const LEGACY_IMPORT_TIMEOUT_MS = 15_000;

export const appDataApi = {
  listPresets: () =>
    client.get<PromptPreset[]>("/app-data/presets").then((r) => {
      // A server older than the frontend answers with the SPA's 200 HTML, and every
      // surface maps over this.
      if (!Array.isArray(r.data)) throw new Error("Unexpected presets response");
      return r.data;
    }),
  createPreset: (body: PromptPresetCreate) =>
    client.post<PromptPreset>("/app-data/presets", body).then((r) => r.data),
  deletePreset: (id: string) =>
    client.delete(`/app-data/presets/${id}`).then((r) => r.data),
  listPromptGenPresets: () =>
    client.get<PromptGenPreset[]>("/app-data/prompt-gen-presets").then((r) => {
      // A server older than the frontend answers with the SPA's 200 HTML.
      if (!Array.isArray(r.data)) throw new Error("Unexpected prompt presets response");
      return r.data;
    }),
  createPromptGenPreset: (body: PromptGenPresetCreate) =>
    client.post<PromptGenPreset>("/app-data/prompt-gen-presets", body).then((r) => r.data),
  deletePromptGenPreset: (id: string) =>
    client.delete(`/app-data/prompt-gen-presets/${id}`).then((r) => r.data),
  listCategories: () =>
    client.get<string[]>("/app-data/categories").then((r) => {
      // A server older than the frontend answers with the SPA's 200 HTML.
      if (!Array.isArray(r.data)) throw new Error("Unexpected categories response");
      return r.data;
    }),
  createCategory: (name: string) =>
    client.post("/app-data/categories", { name }).then((r) => r.data),
  renameCategory: (oldName: string, newName: string) =>
    client.post("/app-data/categories/rename", { old_name: oldName, new_name: newName }).then((r) => r.data),
  deleteCategory: (name: string) =>
    client.delete("/app-data/categories", { params: { name } }).then((r) => r.data),
  /** `null` means never saved, which is what lets Settings' caption defaults apply. */
  getCaptioningWorkflow: () =>
    client.get<{ value: Partial<CaptioningWorkflow> | null }>(CAPTIONING_WORKFLOW_PATH).then((r) => {
      // The SPA catch-all can answer with 200 HTML, which must not read as "never saved".
      if (typeof r.data !== "object" || r.data === null || !("value" in r.data)) {
        throw new Error("Unexpected captioning workflow response");
      }
      return r.data.value;
    }),
  putCaptioningWorkflow: (value: Partial<CaptioningWorkflow>) =>
    client.put(CAPTIONING_WORKFLOW_PATH, { value }).then((r) => r.data),
  /** The Runs page's start form as last left (M6 §6); `null` means never saved. */
  getRunForm: () =>
    client.get<{ value: unknown }>(RUN_FORM_PATH).then((r) => {
      // The SPA catch-all can answer with 200 HTML, which must not read as "never saved".
      if (typeof r.data !== "object" || r.data === null || !("value" in r.data)) {
        throw new Error("Unexpected run form response");
      }
      return r.data.value;
    }),
  /** The gallery selection bar's choice; `null` means never saved, so the defaults show.
   *  Left `unknown`: `hydrateSelectionBar` is what makes sense of it. */
  getSelectionBar: () =>
    client.get<{ value: unknown }>(SELECTION_BAR_PATH).then((r) => {
      // The SPA catch-all can answer with 200 HTML, which must not read as "never saved".
      if (typeof r.data !== "object" || r.data === null || !("value" in r.data)) {
        throw new Error("Unexpected selection bar response");
      }
      return r.data.value;
    }),
  legacyImport: (body: LegacyImportBody) =>
    client
      .post<LegacyImportReport>("/app-data/legacy-import", body, { timeout: LEGACY_IMPORT_TIMEOUT_MS })
      .then((r) => r.data),
};
