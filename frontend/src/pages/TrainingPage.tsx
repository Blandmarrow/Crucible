import { usePaneDatasetId } from "../hooks/usePaneDatasetId";

export default function TrainingPage() {
  const datasetId = usePaneDatasetId();

  return (
    <div style={{ padding: 24 }}>
      <div className="page-h">
        <h1>Training</h1>
      </div>
      <p style={{ color: "var(--fg-mute)", fontSize: 13 }}>
        {datasetId
          ? "Training runs UI loading…"
          : "Select a dataset to view training runs."}
      </p>
    </div>
  );
}
