import { Check, FolderInput, Sparkles, Star, Download, X } from "lucide-react";
import type { Dataset } from "../../types";
import type { OnboardingStepId } from "../../utils/onboarding";

interface GettingStartedCardProps {
  datasets: Dataset[];
  manualDone: Set<OnboardingStepId>;
  onToggleStep: (step: OnboardingStepId) => void;
  onDismiss: () => void;
  onImportFolder: () => void;
  onNewDataset: () => void;
  onNavigateDataset: (datasetId: string, section: "quality" | "captioning" | "export") => void;
}

/**
 * First-run workflow checklist on DatasetsPage (Import -> Score -> Caption -> Export).
 * Auto-checks Import and Caption from live dataset counts, and Score/Export from
 * `manualDone` (updated automatically when those jobs start, or toggled by hand).
 */
export default function GettingStartedCard({
  datasets,
  manualDone,
  onToggleStep,
  onDismiss,
  onImportFolder,
  onNewDataset,
  onNavigateDataset,
}: GettingStartedCardProps) {
  const targetDataset = datasets.find((d) => d.image_count > 0) ?? datasets[0] ?? null;
  const hasImages = datasets.some((d) => d.image_count > 0);
  const hasCaptions = datasets.some((d) => d.captioned_count > 0);

  const steps: {
    id: OnboardingStepId;
    title: string;
    desc: string;
    done: boolean;
    autoDone: boolean;
    icon: React.ReactNode;
    actionLabel: string;
    secondaryLabel?: string;
    disabled?: boolean;
    onAction: () => void;
    onSecondary?: () => void;
  }[] = [
    {
      id: "import",
      title: "1. Add images",
      desc: "Import a local folder (with optional .txt captions) or create an empty dataset.",
      done: hasImages || manualDone.has("import"),
      autoDone: hasImages,
      icon: <FolderInput size={14} />,
      actionLabel: "Import images",
      secondaryLabel: "Create empty dataset",
      onAction: onImportFolder,
      onSecondary: onNewDataset,
    },
    {
      id: "score",
      title: "2. Score quality",
      desc: "Check sharpness, aesthetics, watermarks, and duplicates so you can drop weak images.",
      done: manualDone.has("score"),
      autoDone: false,
      icon: <Star size={14} />,
      actionLabel: "Score images",
      disabled: !targetDataset,
      onAction: () => targetDataset && onNavigateDataset(targetDataset.id, "quality"),
    },
    {
      id: "caption",
      title: "3. Write captions",
      desc: "Generate captions with a local vision model or an API, then review or edit them.",
      done: hasCaptions || manualDone.has("caption"),
      autoDone: hasCaptions,
      icon: <Sparkles size={14} />,
      actionLabel: "Open Captioning",
      disabled: !targetDataset,
      onAction: () => targetDataset && onNavigateDataset(targetDataset.id, "captioning"),
    },
    {
      id: "export",
      title: "4. Export for training",
      desc: "Package your filtered images and captions for Kohya, AI Toolkit, or a plain folder.",
      done: manualDone.has("export"),
      autoDone: false,
      icon: <Download size={14} />,
      actionLabel: "Open Export",
      disabled: !targetDataset,
      onAction: () => targetDataset && onNavigateDataset(targetDataset.id, "export"),
    },
  ];

  const completedCount = steps.filter((s) => s.done).length;

  return (
    <section
      aria-label="Getting started"
      data-testid="getting-started-card"
      className="panel"
      style={{ marginBottom: 20 }}
    >
      <div className="panel-h" style={{ justifyContent: "space-between", gap: 12 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <h3 style={{ margin: 0, fontSize: 13.5, fontWeight: 600 }}>Getting started</h3>
          <span className="badge" style={{ fontSize: 11 }}>
            {completedCount} of {steps.length} done
          </span>
        </div>
        <button
          type="button"
          className="btn ghost sm"
          onClick={onDismiss}
          title="Hide checklist (you can reopen it anytime from Guide)"
          style={{ gap: 4, color: "var(--fg-mute)" }}
        >
          <X size={13} /> Dismiss
        </button>
      </div>

      <div
        className="panel-b"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
          gap: 12,
        }}
      >
        {steps.map((s) => (
          <div
            key={s.id}
            style={{
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              gap: 10,
              padding: "12px 14px",
              borderRadius: "var(--r)",
              border: `1px solid ${s.done ? "color-mix(in srgb, var(--accent) 35%, var(--line))" : "var(--line)"}`,
              background: "var(--surface-2)",
            }}
          >
            <div>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, fontWeight: 600, color: s.done ? "var(--accent-text)" : "var(--fg)" }}>
                  {s.icon}
                  <span>{s.title}</span>
                </div>
                {s.autoDone ? (
                  <span
                    role="img"
                    aria-label={`${s.title} completed automatically`}
                    title="Completed automatically"
                    style={{
                      width: 20,
                      height: 20,
                      borderRadius: "999px",
                      border: "1px solid var(--accent)",
                      background: "var(--accent)",
                      color: "var(--on-accent)",
                      display: "inline-flex",
                      alignItems: "center",
                      justifyContent: "center",
                      flexShrink: 0,
                    }}
                  >
                    <Check size={12} strokeWidth={2.4} />
                  </span>
                ) : (
                  <button
                    type="button"
                    aria-label={s.done ? `Mark ${s.title} incomplete` : `Mark ${s.title} done`}
                    aria-pressed={s.done}
                    title={s.done ? "Done" : "Mark done"}
                    onClick={() => onToggleStep(s.id)}
                    style={{
                      width: 20,
                      height: 20,
                      borderRadius: "999px",
                      border: `1px solid ${s.done ? "var(--accent)" : "var(--line-2)"}`,
                      background: s.done ? "var(--accent)" : "transparent",
                      color: s.done ? "var(--on-accent)" : "transparent",
                      display: "inline-flex",
                      alignItems: "center",
                      justifyContent: "center",
                      cursor: "pointer",
                      flexShrink: 0,
                      padding: 0,
                    }}
                  >
                    <Check size={12} strokeWidth={2.4} />
                  </button>
                )}
              </div>
              <p style={{ margin: 0, fontSize: 12, lineHeight: 1.45, color: "var(--fg-mute)" }}>
                {s.desc}
              </p>
            </div>

            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <button
                type="button"
                className={s.id === "import" && !s.done ? "btn primary sm" : "btn sm"}
                disabled={s.disabled}
                onClick={s.onAction}
              >
                {s.actionLabel}
              </button>
              {s.secondaryLabel && s.onSecondary && (
                <button type="button" className="btn ghost sm" onClick={s.onSecondary}>
                  {s.secondaryLabel}
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
