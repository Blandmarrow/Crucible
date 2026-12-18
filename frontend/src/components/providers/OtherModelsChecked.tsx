/** The models on one provider that a check has a verdict for, other than the one shown above
 *  it (usually the provider's default model). A chat on its own model checks vision and tools
 *  from "What gets sent", and the Captioning page checks logprobs for the model picked there;
 *  those verdicts are saved per model, and this line is where Settings shows them. Renders
 *  nothing when there are none. */
export default function OtherModelsChecked({ probes, exclude, okText, failText, testId }: {
  probes: Record<string, { ok: boolean }> | null | undefined;
  /** The model whose verdict is shown above; "" excludes nothing. */
  exclude: string;
  okText: string;
  failText: string;
  testId?: string;
}) {
  const others = Object.entries(probes ?? {})
    .filter(([m]) => m !== exclude)
    .sort(([a], [b]) => a.localeCompare(b));
  if (others.length === 0) return null;
  return (
    <div style={{ fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4, overflowWrap: "anywhere" }} data-testid={testId}>
      Other models checked: {others.map(([m, v]) => `${m} (${v.ok ? okText : failText})`).join(", ")}.
    </div>
  );
}
