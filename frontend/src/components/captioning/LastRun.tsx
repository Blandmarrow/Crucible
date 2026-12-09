import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { jobsApi } from "../../api/jobs";
import type { Job } from "../../types";

const ENDED: Job["status"][] = ["completed", "failed", "cancelled"];

/** "When" for a job: its finish time, else when it was made. */
function when(job: Job): string {
  return new Date(job.finished_at ?? job.created_at).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

/** The run rail's "Last run" line: the newest finished job of `jobTypes` for this dataset
 *  (`GET /jobs/?dataset_id=…&job_type=…&status=…&limit=1`). `refreshKey` changes when the
 *  job the rail follows changes status, so a run that just ended shows here. Jobs are
 *  pruned after a while (`sweep_old_jobs`), so an old dataset can honestly say none. */
export default function LastRun({ datasetId, jobTypes, refreshKey, describe, testId }: {
  datasetId: string;
  jobTypes: string[];
  refreshKey: string;
  describe: (job: Job) => ReactNode;
  testId?: string;
}) {
  const { data, isPending } = useQuery({
    queryKey: ["jobs", "last-run", datasetId, jobTypes.join(","), refreshKey],
    queryFn: () => jobsApi.list(1, { datasetId, jobTypes, status: ENDED }),
  });
  const job = data?.[0];
  return (
    <div className="panel" data-testid={testId} style={{ padding: "12px 16px", display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
      <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Last run</span>
      {isPending ? <span style={{ color: "var(--fg-dim)" }}>…</span>
        : !job ? <span style={{ color: "var(--fg-dim)" }}>No run yet.</span>
        : (
          <span>
            {when(job)}
            {" · "}
            {describe(job)}
            {job.status === "failed" && <span style={{ color: "var(--bad)" }}> · failed</span>}
            {job.status === "cancelled" && <span style={{ color: "var(--warn)" }}> · stopped</span>}
          </span>
        )}
    </div>
  );
}
