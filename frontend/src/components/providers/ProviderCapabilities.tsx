import { useState } from "react";
import { useIsMutating, useMutation, useQueryClient } from "@tanstack/react-query";
import { providersApi, type ProbeAllOut, type ProviderOut } from "../../api/providers";
import { apiErrorDetail } from "../../utils/apiError";
import LogprobsCheck from "./LogprobsCheck";
import OtherModelsChecked from "./OtherModelsChecked";
import ToolCheck from "./ToolCheck";
import VisionCheck from "./VisionCheck";
import { isVisionResolutionStale, LOGPROBS_VERDICT, TOOL_VERDICT, VISION_VERDICT } from "./probeVerdicts";

const PROBE_ALL_INVALIDATES = [
  ["providers"],
  ["caption-check-options"],
  ["attributes"],
  ["chat-preview"],
  ["chat-action-preview"],
] as const;

function collectNotes(res: ProbeAllOut): string[] {
  const notes: string[] = [];
  const entries: [string, ProbeAllOut["tools"]][] = [
    ["Tools", res.tools],
    ["Vision", res.vision],
    ["Logprobs", res.logprobs],
  ];
  for (const [label, out] of entries) {
    if (!out) continue;
    if ((out.status === "inconclusive" || out.status === "skipped") && out.error) {
      notes.push(`${label}: ${out.error}`);
    }
  }
  return notes;
}

/** Per-provider capability block on Settings → LLM Providers: a single "Check all" /
 *  "Re-check all" trigger above the individual Tools, Logprobs, and Vision rows. */
export default function ProviderCapabilities({ provider: p }: { provider: ProviderOut }) {
  const qc = useQueryClient();
  const model = p.default_model;
  const mutationKey = ["probe-all", p.id, model] as const;
  const runningAll = useIsMutating({ mutationKey }) > 0;
  const runningAnySingle =
    useIsMutating({ mutationKey: ["probe-tools", p.id, model] })
    + useIsMutating({ mutationKey: ["probe-logprobs", p.id, model] })
    + useIsMutating({ mutationKey: ["probe-vision", p.id, model] })
    > 0;
  const running = runningAll || runningAnySingle;
  const [notice, setNotice] = useState<string | null>(null);

  const toolsVerdict = model ? p.tools_probe?.[model] : undefined;
  const logprobsVerdict = model ? p.logprobs_probe?.[model] : undefined;
  const visionVerdict = model ? p.vision_probe?.[model] : undefined;
  const visionStale = isVisionResolutionStale(visionVerdict, p.max_image_px);
  const logprobsMissing = !logprobsVerdict && visionVerdict?.ok !== false;
  const hasMissing = Boolean(model) && (
    !toolsVerdict
    || (p.sends_images && (!visionVerdict || visionStale || logprobsMissing))
  );

  const probeAll = useMutation({
    mutationKey,
    mutationFn: (force: boolean) => providersApi.probeAll(p.id, { model, force }),
    onMutate: () => setNotice(null),
    onSuccess: (res) => {
      qc.setQueryData<ProviderOut[]>(["providers"], (prev) =>
        prev ? prev.map((item) => (item.id === res.provider.id ? res.provider : item)) : prev,
      );
      void Promise.all(PROBE_ALL_INVALIDATES.map((queryKey) => qc.invalidateQueries({ queryKey })));
      const notes = collectNotes(res);
      if (notes.length > 0) setNotice(notes.join(" · "));
    },
    onError: (err) => setNotice(apiErrorDetail(err, "Capability check could not finish.")),
  });

  return (
    <>
      {model && (
        <div style={{ marginTop: 8, display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <button
            type="button"
            className="btn sm"
            disabled={running}
            onClick={() => probeAll.mutate(!hasMissing)}
            data-testid={`provider-probe-all-${p.id}`}
            title={
              hasMissing
                ? "Run all missing capability checks for the default model"
                : "Re-run all applicable capability checks for the default model"
            }
          >
            {running ? "Checking all…" : hasMissing ? "Check all" : "Re-check all"}
          </button>
          <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
            Checks also run automatically the first time you use a model.
          </span>
        </div>
      )}
      {notice && (
        <div role="alert" style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 4 }} data-testid={`provider-probe-all-notice-${p.id}`}>
          {notice}
        </div>
      )}
      {model && (
        <div style={{ marginTop: 6 }} data-testid={`provider-tools-${p.id}`}>
          <ToolCheck providerId={p.id} model={model} verdict={toolsVerdict} />
        </div>
      )}
      <OtherModelsChecked probes={p.tools_probe} exclude={model} {...TOOL_VERDICT} testId={`provider-tools-others-${p.id}`} />
      {p.sends_images && model && (
        <div style={{ marginTop: 6 }} data-testid={`provider-logprobs-${p.id}`}>
          <LogprobsCheck providerId={p.id} model={model} verdict={logprobsVerdict} />
        </div>
      )}
      {p.sends_images && (
        <OtherModelsChecked probes={p.logprobs_probe} exclude={model} {...LOGPROBS_VERDICT} testId={`provider-logprobs-others-${p.id}`} />
      )}
      {p.sends_images && model && (
        <div style={{ marginTop: 6 }} data-testid={`provider-vision-${p.id}`}>
          <VisionCheck providerId={p.id} model={model} verdict={visionVerdict} maxImagePx={p.max_image_px} />
        </div>
      )}
      {p.sends_images && (
        <OtherModelsChecked probes={p.vision_probe} exclude={model} {...VISION_VERDICT} testId={`provider-vision-others-${p.id}`} />
      )}
    </>
  );
}
