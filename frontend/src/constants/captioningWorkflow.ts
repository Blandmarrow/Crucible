import type { DelimiterMode } from "../api/captioning";

// Shared by CaptioningPage, RunCaptionFields, and runForms so the lazily loaded page
// chunk does not need to be pulled into other bundles just for these defaults and types.

export type Scope = "uncaptioned" | "answered_no" | "selected" | "all";

export interface StepConfig {
  id: string;
  model: string;
  style: string;
  customPrompt: string;
  wd14Threshold: number;
  providerModelInput: string;
  delimiterMode: DelimiterMode;
  delimiterParts: string[];
  usePreviousCaption: boolean;
  stripRefusals: boolean;
  stripThinking: boolean;
  stripUnderscores: boolean;
  stripHedges: boolean;
  dedupeTags: boolean;
  targetWidth: number | null;
  targetHeight: number | null;
  temperature?: number | null;
  disableThinking?: boolean;
}

export interface CaptioningWorkflow {
  selectedModel: string;
  providerModelInput: string;
  style: string;
  customPrompt: string;
  /** Step 1's "Include current caption" (#105); later steps carry their own. */
  usePreviousCaption: boolean;
  wd14Threshold: number;
  targetWidth: number | null;
  targetHeight: number | null;
  temperature: number | null;
  disableThinking: boolean;
  scope: Scope;
  delimiterMode: DelimiterMode;
  delimiterParts: string[];
  stripRefusals: boolean;
  stripThinking: boolean;
  stripUnderscores: boolean;
  stripHedges: boolean;
  dedupeTags: boolean;
  saveBackup: boolean;
  renameOnCaption: boolean;
  detectTask: string;
  detectPrompt: string;
  detectUseCaptions: boolean;
  detectOverwrite: boolean;
  additionalSteps: StepConfig[];
}

export const CAPTIONING_WORKFLOW_DEFAULTS: CaptioningWorkflow = {
  selectedModel: "",
  providerModelInput: "",
  style: "detailed",
  customPrompt: "",
  usePreviousCaption: false,
  wd14Threshold: 0.35,
  targetWidth: null,
  targetHeight: null,
  temperature: null,
  disableThinking: false,
  scope: "uncaptioned",
  delimiterMode: "overwrite",
  delimiterParts: [",", " "],
  stripRefusals: true,
  stripThinking: false,
  stripUnderscores: false,
  stripHedges: false,
  dedupeTags: false,
  saveBackup: false,
  renameOnCaption: false,
  detectTask: "<OD>",
  detectPrompt: "",
  detectUseCaptions: false,
  detectOverwrite: true,
  additionalSteps: [],
};
