/** The folded "Which images" header's one line, for both Captioning modes:
 *  "Uncaptioned only · all subfolders · score ≥ 5 · skips 2 flags". */
export function scopeSummary(
  optionLabel: string,
  subfolder: string | undefined,
  subfolderIgnored: boolean,
  minAestheticScore: string,
  flagCount: number,
): string {
  const parts = [optionLabel];
  if (!subfolderIgnored) parts.push(subfolder ? `subfolder ${subfolder}` : "all subfolders");
  if (minAestheticScore.trim() !== "") parts.push(`score ≥ ${minAestheticScore.trim()}`);
  if (flagCount > 0) parts.push(`skips ${flagCount} flag${flagCount === 1 ? "" : "s"}`);
  return parts.join(" · ");
}
