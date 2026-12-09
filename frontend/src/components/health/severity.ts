import type { Severity } from "../../api/health";

/** Worst first: the order of the Health page's groups and tiles. */
export const SEVERITIES: readonly Severity[] = ["error", "warn", "info"];

/** One finding's badge. "Info", not "Note": the page's notes rail is "Notes". */
export const SEVERITY_LABEL: Record<Severity, string> = { error: "Error", warn: "Warning", info: "Info" };
/** A group heading and its tile on the Health page. */
export const SEVERITY_GROUP: Record<Severity, string> = { error: "Errors", warn: "Warnings", info: "Info" };
/** The line beside a group heading. */
export const SEVERITY_HINT: Record<Severity, string> = {
  error: "fix before training",
  warn: "likely to hurt training",
  info: "worth a look",
};
export const SEVERITY_CLASS: Record<Severity, string> = { error: "bad", warn: "warn", info: "info" };
/** The colour token behind each class, for the group dot and the tile's number. */
export const SEVERITY_COLOR: Record<Severity, string> = { error: "var(--bad)", warn: "var(--warn)", info: "var(--info)" };
