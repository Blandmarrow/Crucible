import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Cpu, Copy, Check } from "lucide-react";
import toast from "react-hot-toast";
import { copyText } from "../../utils/clipboard";
import WorkflowDialog from "./WorkflowDialog";
import type { GenerationMetadata as GenMeta, PromptRuntimePart } from "../../types";

interface Props {
  metadata: GenMeta;
  /** The image's filename, used to name the downloaded workflow file. */
  filename?: string;
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  // `copyText` rather than `navigator.clipboard`, which is absent on an insecure
  // origin (issue #93). There was no `.catch()` here at all, so a failed copy
  // became an unhandled rejection that popped the global error console — which is
  // why a failed copy on `0.0.0.0` looked like a crash.
  const copy = () => {
    void copyText(text).then((ok) => {
      if (!ok) { toast.error("Could not copy to the clipboard"); return; }
      setCopied(true);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => setCopied(false), 1500);
    });
  };
  return (
    <button onClick={copy} className="icon-btn" title="Copy to clipboard" style={{ width: 20, height: 20 }}>
      {copied ? <Check size={12} className="text-accent-text" /> : <Copy size={12} />}
    </button>
  );
}

function hasRuntime(parts?: PromptRuntimePart[]): parts is PromptRuntimePart[] {
  return Array.isArray(parts) && parts.length > 0;
}

/** One muted line per part of a prompt that was made at run time, so the saved
 *  text above is not mistaken for the whole prompt. */
function RuntimeNotes({ parts }: { parts?: PromptRuntimePart[] }) {
  if (!hasRuntime(parts)) return null;
  return (
    <div className="mt-1 space-y-1">
      {parts.map((p, i) => (
        <div key={`${p.node_id}-${i}`} data-testid="prompt-runtime-note" className="text-fg-dim italic leading-snug">
          Part of this prompt was written at run time by {p.class_type} and isn't saved in the file.
          {p.instruction && (
            <span className="block not-italic text-fg-mute whitespace-pre-wrap break-words">
              Instruction: {p.instruction}
            </span>
          )}
        </div>
      ))}
    </div>
  );
}

export default function GenerationMetadata({ metadata, filename }: Props) {
  const [open, setOpen] = useState(true);
  const [workflowOpen, setWorkflowOpen] = useState(false);

  const hasStructured = metadata.prompt || metadata.steps || metadata.model || metadata.seed !== undefined;

  return (
    <div className="border-t border-line mt-2 pt-2">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1.5 w-full text-left text-xs font-medium text-fg uppercase tracking-wide hover:text-fg-strong transition-colors"
      >
        <Cpu size={12} className="text-accent-text" />
        GENERATION METADATA
        <span className="ml-auto">
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </span>
      </button>

      {open && (
        <div className="mt-2 space-y-2 text-xs">
          {metadata.source && (
            <span className="badge badge-info capitalize">{metadata.source === "a1111" ? "AUTOMATIC1111" : metadata.source === "comfyui" ? "ComfyUI" : metadata.source}</span>
          )}

          {/* Prompt */}
          {(metadata.prompt || hasRuntime(metadata.prompt_runtime)) && (
            <div>
              <div className="flex items-center gap-1 text-fg-dim mb-1">
                Prompt
                {metadata.prompt && <CopyButton text={metadata.prompt} />}
              </div>
              {metadata.prompt && (
                <p className="text-fg leading-relaxed bg-surface-2 rounded p-2 whitespace-pre-wrap break-words">
                  {metadata.prompt}
                </p>
              )}
              <RuntimeNotes parts={metadata.prompt_runtime} />
            </div>
          )}

          {/* Negative prompt */}
          {(metadata.negative_prompt || hasRuntime(metadata.negative_prompt_runtime)) && (
            <div>
              <div className="flex items-center gap-1 text-fg-dim mb-1">
                Negative Prompt
                {metadata.negative_prompt && <CopyButton text={metadata.negative_prompt} />}
              </div>
              {metadata.negative_prompt && (
                <p className="text-fg-mute leading-relaxed bg-surface-2 rounded p-2 whitespace-pre-wrap break-words">
                  {metadata.negative_prompt}
                </p>
              )}
              <RuntimeNotes parts={metadata.negative_prompt_runtime} />
            </div>
          )}

          {/* Structured params grid */}
          {hasStructured && (
            <div className="grid grid-cols-2 gap-x-3 gap-y-1">
              {metadata.model && (
                <>
                  <span className="text-fg-dim">Model</span>
                  <span className="truncate" title={metadata.model}>{metadata.model}</span>
                </>
              )}
              {metadata.sampler && (
                <>
                  <span className="text-fg-dim">Sampler</span>
                  <span>{metadata.sampler}</span>
                </>
              )}
              {metadata.scheduler && (
                <>
                  <span className="text-fg-dim">Scheduler</span>
                  <span>{metadata.scheduler}</span>
                </>
              )}
              {metadata.steps !== undefined && (
                <>
                  <span className="text-fg-dim">Steps</span>
                  <span>{metadata.steps}</span>
                </>
              )}
              {metadata.cfg_scale !== undefined && (
                <>
                  <span className="text-fg-dim">CFG Scale</span>
                  <span>{metadata.cfg_scale}</span>
                </>
              )}
              {metadata.seed !== undefined && (
                <>
                  <span className="text-fg-dim">Seed</span>
                  <span className="font-mono">{metadata.seed}</span>
                </>
              )}
              {metadata.size && (
                <>
                  <span className="text-fg-dim">Gen Size</span>
                  <span>{metadata.size}</span>
                </>
              )}
              {metadata.vae && (
                <>
                  <span className="text-fg-dim">VAE</span>
                  <span className="truncate" title={metadata.vae}>{metadata.vae}</span>
                </>
              )}
              {metadata.loras && metadata.loras.length > 0 && (
                <>
                  <span className="text-fg-dim">LoRAs</span>
                  <span className="break-words">
                    {metadata.loras
                      .map((l) => (l.strength !== undefined && l.strength !== null ? `${l.name} (${l.strength})` : l.name))
                      .join(", ")}
                  </span>
                </>
              )}
            </div>
          )}

          {/* ComfyUI workflow */}
          {metadata.comfyui_workflow && (
            <div>
              <button
                type="button"
                onClick={() => setWorkflowOpen(true)}
                className="btn btn-ghost"
              >
                View workflow
              </button>
              {workflowOpen && (
                <WorkflowDialog
                  workflow={metadata.comfyui_workflow}
                  trace={metadata.trace}
                  filename={filename}
                  onClose={() => setWorkflowOpen(false)}
                />
              )}
            </div>
          )}

          {/* Fallback raw text */}
          {!hasStructured && !metadata.comfyui_workflow && metadata.raw && (
            <div>
              <div className="flex items-center gap-1 text-fg-dim mb-1">
                Raw Parameters
                <CopyButton text={metadata.raw} />
              </div>
              <pre className="text-fg-mute bg-surface-2 rounded p-2 overflow-auto max-h-48 whitespace-pre-wrap break-words">
                {metadata.raw}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
