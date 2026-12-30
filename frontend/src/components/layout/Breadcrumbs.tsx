import { Link, useMatch } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { datasetsApi } from "../../api/datasets";
import { PAGE_LABELS } from "./topBarConstants";

export default function Breadcrumbs() {
  const dsMatch = useMatch("/datasets/:datasetId/*");
  const datasetId = dsMatch?.params?.datasetId;
  const rest = dsMatch?.params?.["*"] ?? "";
  const segment = rest.split("/")[0];
  const pageLabel = PAGE_LABELS[segment] ?? segment;
  const isBooruMatch = useMatch("/booru");
  const isDatasetsMatch = useMatch("/datasets");
  const isFileBrowserMatch = useMatch("/file-browser");
  const isSettingsMatch = useMatch("/settings");
  const isLogsMatch = useMatch("/logs");
  const isCompareMatch = useMatch("/compare");

  const { data: dataset } = useQuery({
    queryKey: ["dataset", datasetId],
    queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId,
    staleTime: 30_000,
  });

  if (isBooruMatch) {
    return (
      <div className="crumbs">
        <Link to="/datasets">Datasets</Link>
        <span className="sep">/</span>
        <span className="here">Booru Browser</span>
      </div>
    );
  }
  if (isFileBrowserMatch) {
    return <div className="crumbs"><span className="here">File Browser</span></div>;
  }
  if (isSettingsMatch) {
    return <div className="crumbs"><span className="here">Settings</span></div>;
  }
  if (isLogsMatch) {
    return <div className="crumbs"><span className="here">Logs</span></div>;
  }
  if (isCompareMatch) {
    return <div className="crumbs"><span className="here">Compare</span></div>;
  }
  if (isDatasetsMatch) {
    return <div className="crumbs"><span className="here">Datasets</span></div>;
  }
  if (datasetId) {
    return (
      <div className="crumbs" style={{ minWidth: 0, overflow: "hidden" }}>
        <Link to="/datasets">Datasets</Link>
        <span className="sep">/</span>
        <Link to={`/datasets/${datasetId}/gallery`} style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 160 }}>
          {dataset?.name ?? "…"}
        </Link>
        {pageLabel && (
          <>
            <span className="sep">/</span>
            <span className="here">{pageLabel}</span>
          </>
        )}
      </div>
    );
  }
  return <div className="crumbs"><span className="here">Crucible</span></div>;
}
