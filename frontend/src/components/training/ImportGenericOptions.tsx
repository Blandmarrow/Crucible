import type { StepRegexPreviewResult } from "../../utils/trainingFormat";

interface ImportGenericOptionsProps {
  uid: string;
  disabled: boolean;
  sampleSubdir: string;
  onSampleSubdirChange: (value: string) => void;
  stepRegex: string;
  onStepRegexChange: (value: string) => void;
  regexPreview: StepRegexPreviewResult | null;
  usingRealFilenames: boolean;
  configPath: string;
  onConfigPathChange: (value: string) => void;
  lossCsvPath: string;
  onLossCsvPathChange: (value: string) => void;
  lossCsvText: string;
  onLossCsvTextChange: (value: string) => void;
}

export default function ImportGenericOptions(p: ImportGenericOptionsProps) {
  return (
    <div className="rounded border border-line bg-surface-2 p-3 flex flex-col gap-2.5">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <div>
          <label className="label" htmlFor={`${p.uid}-subdir`}>Sample subfolder (optional)</label>
          <input
            id={`${p.uid}-subdir`}
            className="input"
            disabled={p.disabled}
            placeholder="e.g. samples"
            value={p.sampleSubdir}
            onChange={(e) => p.onSampleSubdirChange(e.target.value)}
          />
        </div>
        <div>
          <label className="label" htmlFor={`${p.uid}-regex`}>Step regex (optional)</label>
          <input
            id={`${p.uid}-regex`}
            className="input font-mono text-xs"
            disabled={p.disabled}
            placeholder="(?i)step[_-]?(\d+)"
            value={p.stepRegex}
            onChange={(e) => p.onStepRegexChange(e.target.value)}
          />
        </div>
      </div>

      {p.regexPreview && (
        <div className="text-[11.5px] rounded border border-line bg-surface px-2.5 py-1.5 flex flex-col gap-1">
          {!p.regexPreview.valid ? (
            <span className="text-bad">{p.regexPreview.error}</span>
          ) : (
            <>
              <span className="text-[10.5px] text-fg-dim">
                {p.usingRealFilenames ? "Testing against discovered files:" : "Testing against example filenames (click Preview to scan your folder):"}
              </span>
              <div className="flex flex-wrap gap-1.5">
                {p.regexPreview.matches.map((m) => (
                  <span
                    key={m.filename}
                    className={m.step != null ? "badge good font-mono" : "badge solid font-mono"}
                  >
                    {m.filename} → {m.step != null ? `@${m.step}` : "no match"}
                  </span>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <div>
          <label className="label" htmlFor={`${p.uid}-cfg`}>Config file path (optional)</label>
          <input
            id={`${p.uid}-cfg`}
            className="input"
            disabled={p.disabled}
            placeholder="Optional YAML or JSON config path"
            value={p.configPath}
            onChange={(e) => p.onConfigPathChange(e.target.value)}
          />
        </div>
        <div>
          <label className="label" htmlFor={`${p.uid}-csv`}>Loss CSV path (optional)</label>
          <input
            id={`${p.uid}-csv`}
            className="input"
            disabled={p.disabled}
            placeholder="Optional path to loss CSV"
            value={p.lossCsvPath}
            onChange={(e) => p.onLossCsvPathChange(e.target.value)}
          />
        </div>
      </div>

      <div>
        <label className="label" htmlFor={`${p.uid}-csv-text`}>Or paste loss CSV text (optional)</label>
        <textarea
          id={`${p.uid}-csv-text`}
          className="input font-mono text-xs"
          rows={2}
          disabled={p.disabled}
          placeholder={"step,loss,lr\n100,0.42,1e-4"}
          value={p.lossCsvText}
          onChange={(e) => p.onLossCsvTextChange(e.target.value)}
        />
      </div>
    </div>
  );
}
