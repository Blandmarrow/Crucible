/** Shared toast formatter for inline and background `quality_reflag` completions. */
export function formatReflagSuccessMessage(updatedImages: number, changedImages: number): string {
  const updatedText =
    updatedImages === 1 ? "1 image updated" : `${updatedImages.toLocaleString()} images updated`;
  const changedText =
    changedImages === 1
      ? "1 image changed flags"
      : `${changedImages.toLocaleString()} images changed flags`;
  return `Re-flagged: ${updatedText} (${changedText})`;
}
