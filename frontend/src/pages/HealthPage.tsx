import { useLayoutEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { ChevronDown, ChevronRight, MessageSquare, RefreshCw } from "lucide-react";
import { usePaneDatasetId } from "../hooks/usePaneDatasetId";
import { datasetsApi } from "../api/datasets";
import { filterSpecParams, healthApi, type Finding, type HealthReport, type OutdatedFlag } from "../api/health";
import type { ReflagCheckKey } from "../api/quality";
import { datasetNotesKey, notesApi } from "../api/notes";
import { apiErrorDetail } from "../utils/apiError";
import { formatTimeAgo } from "../utils/duration";
import FilteredImagesModal from "../components/common/FilteredImagesModal";
import ContentSection from "../components/health/ContentSection";
import AttributesTab from "../components/health/AttributesTab";
import BatchTaggerModal from "../components/health/BatchTaggerModal";
import { attributeKeys, attributesApi } from "../api/attributes";
import { contentGroupKeys } from "../api/contentGroups";
import DismissDialog from "../components/health/DismissDialog";
import FindingCard from "../components/health/FindingCard";
import GoalCard from "../components/health/GoalCard";
import NotesRail from "../components/health/NotesRail";
import ReflagModal from "../components/health/ReflagModal";
import SummaryTiles, { type SeverityFilter } from "../components/health/SummaryTiles";
import { SEVERITIES, SEVERITY_COLOR, SEVERITY_GROUP, SEVERITY_HINT } from "../components/health/severity";
import { useFindingActions } from "../components/health/useFindingActions";
import { useHealthReport } from "../components/health/useHealthReport";
import { useOpenChatBeside } from "../hooks/useOpenChatBeside";
import PageGuide from "../components/common/PageGuide";

/** The Health page (M12): what Crucible finds wrong with a dataset, with no AI.
 *  The body is keyed on the dataset so its drafts, filter, open cards and dialogs reset
 *  on a switch without the pane remounting the route. */
export default function HealthPage() {
  const datasetId = usePaneDatasetId();
  if (!datasetId) return null;
  return <HealthBody key={datasetId} datasetId={datasetId} />;
}

type HealthTab = "findings" | "attributes" | "content";

function readSavedHealthTab(datasetId: string): HealthTab {
  try {
    const saved = sessionStorage.getItem(`health-tab-${datasetId}`);
    if (saved === "attributes") return "attributes";
    if (saved === "content") return "content";
    if (saved === "findings" || saved === "health") return "findings";
    return "findings";
  } catch {
    return "findings";
  }
}

function HealthBody({ datasetId }: { datasetId: string }) {
  const qc = useQueryClient();
  const { openInGallery, openFix } = useFindingActions(datasetId);
  const openChatBeside = useOpenChatBeside();
  const [showing, setShowing] = useState<Finding | null>(null);
  const [dismissing, setDismissing] = useState<Finding | null>(null);
  const [reflagChecks, setReflagChecks] = useState<ReflagCheckKey[] | null>(null);
  const [retaggingStale, setRetaggingStale] = useState(false);
  const [activeTab, setActiveTabState] = useState<HealthTab>(() => readSavedHealthTab(datasetId));
  const setActiveTab = (tab: HealthTab) => {
    setActiveTabState(tab);
    try {
      sessionStorage.setItem(`health-tab-${datasetId}`, tab);
    } catch {
      // ignore storage errors
    }
  };
  const [severity, setSeverity] = useState<SeverityFilter>("all");
  // Cards the user opened or closed; the rest follow their default (`openByDefault`).
  const [toggled, setToggled] = useState<Record<string, boolean>>({});

  const { data: dataset } = useQuery({ queryKey: ["dataset", datasetId], queryFn: () => datasetsApi.get(datasetId) });
  const { data: report, isLoading, isFetching, error } = useHealthReport(datasetId);
  const { data: axesData } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId),
  });
  const axes = axesData?.axes ?? [];
  const staleAxisIds = axes.filter((a) => a.stale_count > 0).map((a) => a.id);
  const retagAxisIds = staleAxisIds.length > 0 ? staleAxisIds : axes.map((a) => a.id);

  const outdatedByFinding = Object.fromEntries(
    (report?.outdated_flags ?? []).map((o) => [o.finding_id, o]),
  ) as Record<string, OutdatedFlag>;

  const afterChange = () => {
    qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
    qc.invalidateQueries({ queryKey: datasetNotesKey(datasetId) });
  };

  const scrollerRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const update = () => el.style.setProperty("--health-view-h", `${el.clientHeight}px`);
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const isOpen = (f: Finding) => toggled[f.id] ?? openByDefault(f, outdatedByFinding[f.id]);
  const toggle = (f: Finding) => setToggled((t) => ({ ...t, [f.id]: !isOpen(f) }));

  return (
    // Its own bounded scroller in both shells, as CaptioningPage is: outside pane mode
    // `main` would scroll instead and `.health-notes-rail`'s sticky `top` would count
    // from a wrapper that never scrolled.
    <div
      ref={scrollerRef}
      data-testid="health-scroller"
      style={{ padding: "24px 28px", overflowY: "auto", flex: 1, height: "100%", minHeight: 0 }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
        <div className="page-h" style={{ marginBottom: 0 }}>
          <div>
            <h1>Health</h1>
            <p>Inspect deterministic quality findings, manage structured attributes and quotas, or explore CLIP content groups.</p>
          </div>
          <div className="phactions">
            <PageGuide page="health" />
            {report && (
              <span style={{ fontSize: 12, color: "var(--fg-mute)" }} title={new Date(report.computed_at).toLocaleString()}>
                Checked {formatTimeAgo(report.computed_at)}
              </span>
            )}
            <button
              className="btn sm"
              aria-label="Check again"
              disabled={isFetching}
              onClick={() => {
                qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
                qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
                qc.invalidateQueries({ queryKey: attributeKeys.all(datasetId) });
              }}
            >
              <RefreshCw size={13} /> Check again
            </button>
            <button className="btn sm primary" onClick={() => openChatBeside(datasetId)} title="Open the analyst chat beside this page">
              <MessageSquare size={13} /> Ask the analyst
            </button>
          </div>
        </div>

        <div
          className="tabs"
          role="tablist"
          aria-label="Health sections"
          style={{ marginBottom: 0 }}
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "findings"}
            className={`tab${activeTab === "findings" ? " active" : ""}`}
            onClick={() => setActiveTab("findings")}
            data-testid="health-tab-btn"
            style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
          >
            <span>Findings</span>
            {report && report.findings.length > 0 && (
              <span className="badge" style={{ fontSize: 10, padding: "0 5px" }}>
                {report.findings.length}
              </span>
            )}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "attributes"}
            className={`tab${activeTab === "attributes" ? " active" : ""}`}
            onClick={() => setActiveTab("attributes")}
            data-testid="attributes-tab-btn"
          >
            Attributes
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "content"}
            className={`tab${activeTab === "content" ? " active" : ""}`}
            onClick={() => setActiveTab("content")}
            data-testid="content-groups-tab-btn"
          >
            Content Groups
          </button>
        </div>

        {activeTab === "attributes" ? (
          <AttributesTab datasetId={datasetId} />
        ) : activeTab === "content" ? (
          <ContentSection datasetId={datasetId} />
        ) : (
          <>
        {report && <SummaryTiles report={report} value={severity} onChange={setSeverity} />}

        <GoalCard dataset={dataset} report={report} />

        <div className="health-findings-wrap">
          <div className="health-findings-layout">
            <div style={{ flex: "999 1 560px", minWidth: 0, display: "flex", flexDirection: "column", gap: 16 }}>
            {error ? (
              <div className="card" style={{ padding: 16, color: "var(--bad)" }}>{apiErrorDetail(error, "Could not build the health report")}</div>
            ) : isLoading || !report ? (
              <div style={{ color: "var(--fg-mute)", fontSize: 13, padding: "40px 0" }}>Checking the dataset…</div>
            ) : (
              <>
                {report.outdated_flags.length > 0 && (
                  <OutdatedFlagsBanner
                    items={report.outdated_flags}
                    onReflag={() => setReflagChecks(report.outdated_flags.map((o) => o.check))}
                  />
                )}
                {report.findings.length === 0 ? (
                  <div className="card" style={{ padding: 16, fontSize: 13 }}>No findings. Nothing here needs attention.</div>
                ) : (
                  <FindingGroups
                    report={report}
                    severity={severity}
                    outdatedByFinding={outdatedByFinding}
                    isOpen={isOpen}
                    onToggle={toggle}
                    onShow={setShowing}
                    onOpenGallery={openInGallery}
                    onFix={openFix}
                    onDismiss={setDismissing}
                    onReflag={(check) => setReflagChecks([check])}
                    onRetagStale={() => {
                      if (axes.length > 0) setRetaggingStale(true);
                    }}
                  />
                )}

                {report.resolved.length > 0 && (
                  <p style={{ fontSize: 12.5, color: "var(--good)", margin: 0 }}>
                    Resolved since {report.baseline?.version_name ?? "the snapshot"}:{" "}
                    {report.resolved.map((r) => `${r.id.replace(/_/g, " ")} (was ${r.was})`).join(", ")}
                  </p>
                )}

                <DismissedList report={report} datasetId={datasetId} onChange={afterChange} />
              </>
            )}
          </div>

          <NotesRail datasetId={datasetId} />
          </div>
        </div>
          </>
        )}
      </div>

      {retaggingStale && axes.length > 0 && (
        <BatchTaggerModal
          datasetId={datasetId}
          axes={axes}
          scopeSpec={{ attr_stale: true }}
          scopeLabel="Stale attributes only"
          initialAxisIds={retagAxisIds}
          onClose={() => setRetaggingStale(false)}
        />
      )}

      {showing?.filter_spec && (
        <FilteredImagesModal
          title={showing.title}
          params={filterSpecParams(showing.filter_spec)}
          datasetId={datasetId}
          onClose={() => setShowing(null)}
        />
      )}
      {dismissing && (
        <DismissDialog
          finding={dismissing}
          onClose={() => setDismissing(null)}
          onDismiss={async (reason, permanent) => {
            try {
              await healthApi.dismiss(datasetId, dismissing.id, reason, permanent);
              setDismissing(null);
              afterChange();
            } catch (err) {
              toast.error(apiErrorDetail(err, "Could not dismiss the finding"));
            }
          }}
        />
      )}
      {reflagChecks && (
        <ReflagModal
          datasetId={datasetId}
          datasetName={dataset?.name}
          checks={reflagChecks}
          onClose={() => setReflagChecks(null)}
        />
      )}
    </div>
  );
}

/** A card starts open when it carries a warning the user has to see: a resurfaced
 *  finding or one whose flags were made with an earlier threshold. */
const openByDefault = (f: Finding, outdated?: OutdatedFlag) => f.resurfaced || Boolean(outdated);

function OutdatedFlagsBanner({ items, onReflag }: { items: OutdatedFlag[]; onReflag: () => void }) {
  return (
    <div
      className="card"
      data-testid="outdated-flags-banner"
      style={{
        padding: "12px 14px",
        borderColor: "var(--warn)",
        display: "flex",
        alignItems: "center",
        gap: 12,
        flexWrap: "wrap",
      }}
    >
      <div style={{ flex: "1 1 320px", display: "flex", flexDirection: "column", gap: 4 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className="badge dot warn">Out of date</span>
          <strong style={{ fontSize: 13 }}>
            Quality flags were made with {items.length === 1 ? "another threshold" : "other thresholds"}
          </strong>
        </div>
        <div style={{ fontSize: 12, color: "var(--fg-dim)", display: "flex", gap: 12, flexWrap: "wrap" }}>
          {items.map((o) => {
            const prev =
              o.recorded_min === null || o.recorded_max === null
                ? "earlier"
                : Math.abs(o.recorded_min - o.recorded_max) <= 1e-9
                  ? `${o.recorded_min}${o.has_legacy ? "+" : ""}`
                  : `${o.recorded_min}–${o.recorded_max}`;
            return (
              <span key={o.check}>
                <strong>{o.label}:</strong>{" "}
                <span className="mono">{prev} → {o.current_threshold}</span>{" "}
                ({o.before_outside_rejects.toLocaleString()} → {o.after_outside_rejects.toLocaleString()} flagged)
              </span>
            );
          })}
        </div>
      </div>
      <button className="btn sm primary" onClick={onReflag}>
        Re-flag from stored scores…
      </button>
    </div>
  );
}

/** The findings in one section per severity, worst first. Under All, a severity with
 *  no findings is left out; picked on its own, it says so. */
function FindingGroups({ report, severity, outdatedByFinding, isOpen, onToggle, onShow, onOpenGallery, onFix, onDismiss, onReflag, onRetagStale }: {
  report: HealthReport;
  severity: SeverityFilter;
  outdatedByFinding: Record<string, OutdatedFlag>;
  isOpen: (f: Finding) => boolean;
  onToggle: (f: Finding) => void;
  onShow: (f: Finding) => void;
  onOpenGallery: (f: Finding) => void;
  onFix: (f: Finding) => void;
  onDismiss: (f: Finding) => void;
  onReflag: (check: ReflagCheckKey) => void;
  onRetagStale: () => void;
}) {
  const shown = SEVERITIES.filter((s) => severity === "all" || severity === s);
  return (
    <>
      {shown.map((s) => {
        const list = report.findings.filter((f) => f.severity === s);
        if (!list.length && severity === "all") return null;
        return (
          <section key={s} aria-label={SEVERITY_GROUP[s]} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "0 2px" }}>
              <span aria-hidden style={{ width: 8, height: 8, borderRadius: "50%", background: SEVERITY_COLOR[s] }} />
              <h2 style={{ margin: 0, fontSize: 13, fontWeight: 600 }}>{SEVERITY_GROUP[s]}</h2>
              <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>{list.length}</span>
              <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>· {list.length ? SEVERITY_HINT[s] : "nothing here"}</span>
            </div>
            {list.length > 0 && (
              <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
                {list.map((f) => {
                  const od = outdatedByFinding[f.id];
                  return (
                    <FindingCard
                      key={f.id}
                      finding={f}
                      outdated={od}
                      onReflag={od ? () => onReflag(od.check) : undefined}
                      onRetagStale={f.id === "stale_attributes" ? onRetagStale : undefined}
                      expanded={isOpen(f)}
                      onToggle={() => onToggle(f)}
                      onShow={() => onShow(f)}
                      onOpenGallery={() => onOpenGallery(f)}
                      onFix={() => onFix(f)}
                      onDismiss={() => onDismiss(f)}
                    />
                  );
                })}
              </ul>
            )}
          </section>
        );
      })}
    </>
  );
}

/** Dismissed findings, folded at the end. Restore removes the dismissal note, which is
 *  what un-dismissing is. */
function DismissedList({ report, datasetId, onChange }: { report: HealthReport; datasetId: string; onChange: () => void }) {
  const [open, setOpen] = useState(false);
  const undismiss = useMutation({
    mutationFn: (noteId: string) => notesApi.dataset(datasetId).remove(noteId),
    onSuccess: onChange,
    onError: (err) => toast.error(apiErrorDetail(err, "Could not restore the finding")),
  });
  if (report.dismissed.length === 0) return null;
  const Caret = open ? ChevronDown : ChevronRight;
  return (
    <div data-testid="dismissed" style={{ borderTop: "1px solid var(--line)", paddingTop: 10 }}>
      <button
        type="button"
        className="btn ghost sm"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        style={{ paddingLeft: 2 }}
      >
        <Caret size={13} aria-hidden /> Dismissed ({report.dismissed.length})
      </button>
      {open && (
        <ul style={{ listStyle: "none", margin: "6px 0 0", padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
          {report.dismissed.map((f) => (
            <li key={f.id} className="card" style={{ padding: "8px 12px", display: "flex", gap: 10, alignItems: "center", fontSize: 12.5 }}>
              <span style={{ flex: 1 }}>
                <strong style={{ fontWeight: 500 }}>{f.title}</strong> · {f.count.toLocaleString()}
                <span style={{ color: "var(--fg-mute)" }}>
                  {" "}— “{f.dismissal?.reason}”
                  {f.dismissal?.permanent ? " (permanent)" : ""}
                </span>
              </span>
              {f.dismissal && (
                <button className="btn sm ghost" disabled={undismiss.isPending} onClick={() => undismiss.mutate(f.dismissal!.note_id)}>Restore</button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
