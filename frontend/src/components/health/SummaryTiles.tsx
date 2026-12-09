import type { Finding, HealthReport, Severity } from "../../api/health";
import { SEVERITIES, SEVERITY_COLOR, SEVERITY_GROUP } from "./severity";

export type SeverityFilter = "all" | Severity;

const worse = (f: Finding) => f.was !== null && f.count > f.was;

/** The Health page's summary strip: four tiles that filter the findings by severity
 *  (picking the active one goes back to All), and Resolved, which only counts. */
export default function SummaryTiles({ report, value, onChange }: {
  report: HealthReport;
  value: SeverityFilter;
  onChange: (v: SeverityFilter) => void;
}) {
  const open = report.findings;
  const pick = (v: SeverityFilter) => onChange(value === v && v !== "all" ? "all" : v);
  const worseCount = (list: Finding[]) => list.filter(worse).length;
  const allWorse = worseCount(open);
  const snapshot = report.baseline?.version_name ?? "the snapshot";

  return (
    <div role="group" aria-label="Findings by severity" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))", gap: 10 }}>
      <Tile
        label="All findings"
        n={open.length}
        sub={allWorse ? `${allWorse} worse` : "open"}
        color="var(--fg)"
        pressed={value === "all"}
        onClick={() => pick("all")}
      />
      {SEVERITIES.map((s) => {
        const list = open.filter((f) => f.severity === s);
        const w = worseCount(list);
        return (
          <Tile
            key={s}
            label={SEVERITY_GROUP[s]}
            n={list.length}
            sub={list.length === 0 ? "none" : w ? `${w} worse` : ""}
            color={list.length ? SEVERITY_COLOR[s] : "var(--fg-mute)"}
            pressed={value === s}
            onClick={() => pick(s)}
          />
        );
      })}
      <div
        data-testid="tile-resolved"
        title={report.resolved.length ? report.resolved.map((r) => r.id.replace(/_/g, " ")).join(", ") : undefined}
        style={{ ...tileStyle, border: "1px dashed var(--line-2)", cursor: "default" }}
      >
        <span style={labelStyle}>Resolved</span>
        <span style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
          <span className="mono" style={{ fontSize: 24, fontWeight: 500, color: report.resolved.length ? "var(--good)" : "var(--fg-mute)" }}>
            {report.resolved.length}
          </span>
          <span style={subStyle}>{report.baseline && !report.baseline.missing ? `since ${snapshot}` : "no snapshot to compare"}</span>
        </span>
      </div>
    </div>
  );
}

const tileStyle: React.CSSProperties = {
  font: "inherit", textAlign: "left", display: "flex", flexDirection: "column", gap: 4,
  padding: "10px 14px", borderRadius: "var(--r-lg)", background: "var(--surface-1)", color: "var(--fg)", minWidth: 0,
};
const labelStyle: React.CSSProperties = { fontSize: 11.5, color: "var(--fg-mute)", textTransform: "uppercase", letterSpacing: ".05em" };
const subStyle: React.CSSProperties = { fontSize: 12, color: "var(--fg-mute)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" };

function Tile({ label, n, sub, color, pressed, onClick }: {
  label: string;
  n: number;
  sub: string;
  color: string;
  pressed: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      style={{ ...tileStyle, cursor: "pointer", border: `1px solid ${pressed ? "var(--accent)" : "var(--line)"}` }}
    >
      <span style={labelStyle}>{label}</span>
      <span style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
        <span className="mono" style={{ fontSize: 24, fontWeight: 500, color }}>{n}</span>
        {sub && <span style={subStyle}>{sub}</span>}
      </span>
    </button>
  );
}
