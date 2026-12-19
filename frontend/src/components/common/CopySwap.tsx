import type { ReactNode } from "react";
import { useCopyMode } from "../../utils/copyReview";

interface CopySwapProps {
  after: ReactNode;
  before: ReactNode;
}

/**
 * TEMPORARY review helper: renders `after` in normal/review-after mode and
 * `before` when the TopBar review toggle is set to Before.
 */
export default function CopySwap({ after, before }: CopySwapProps) {
  const mode = useCopyMode();
  return <>{mode === "before" ? before : after}</>;
}
