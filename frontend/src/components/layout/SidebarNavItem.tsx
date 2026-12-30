import { NavLink } from "react-router";

/* ── Nav item ── */
export default function NavItem({
  to,
  icon,
  label,
  tail,
  tailColor,
  pulseDot,
  rightPad,
  testId,
}: {
  to: string;
  icon: React.ReactNode;
  label: string;
  tail?: React.ReactNode;
  tailColor?: string;
  pulseDot?: boolean;
  rightPad?: number;
  testId?: string;
}) {
  return (
    <NavLink
      to={to}
      data-testid={testId}
      style={({ isActive }) => ({
        display: "flex",
        alignItems: "center",
        gap: 10,
        padding: rightPad ? `7px ${rightPad}px 7px 10px` : "7px 10px",
        borderRadius: "var(--r)",
        color: isActive ? "var(--fg)" : "var(--fg-mute)",
        background: isActive ? "var(--surface-3)" : "transparent",
        fontSize: 13,
        cursor: "pointer",
        userSelect: "none" as const,
        transition: "background .12s, color .12s",
        textDecoration: "none",
        position: "relative" as const,
        borderLeft: isActive ? "2px solid var(--accent)" : "2px solid transparent",
        marginLeft: -2,
      })}
      onMouseEnter={(e) => {
        const el = e.currentTarget as HTMLElement;
        if (!el.style.background.includes("surface-3")) {
          el.style.background = "var(--surface-2)";
          el.style.color = "var(--fg)";
        }
      }}
      onMouseLeave={(e) => {
        const el = e.currentTarget as HTMLElement;
        if (!el.classList.contains("active")) {
          el.style.background = "";
          el.style.color = "";
        }
      }}
    >
      <span style={{ opacity: 0.85, flexShrink: 0 }}>{icon}</span>
      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label}</span>
      {pulseDot && (
        <span
          className="sidebar-pulse-dot"
          data-testid="sidebar-analyst-active-dot"
          aria-label="Active"
          title="Analyst stream or plan running"
        />
      )}
      {tail !== undefined && (
        <span
          aria-hidden="true"
          style={{
            fontSize: 11, color: tailColor ?? "var(--fg-dim)",
            background: "var(--surface-2)", padding: "1px 6px",
            borderRadius: 3, border: "1px solid var(--line)",
            fontFamily: "Geist Mono, monospace", flexShrink: 0,
          }}
        >
          {tail}
        </span>
      )}
    </NavLink>
  );
}
