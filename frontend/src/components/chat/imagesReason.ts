import type { ContextPreview } from "../../api/chats";

/** Why images could not go to this chat's model, in words that fit after a lead-in
 *  ("Not sent: …"). Null when they can be sent. */
export function imagesReasonWords(images: ContextPreview["images"], heldOff = false): string | null {
  if (images.sendable) return null;
  switch (images.reason) {
    case "privacy": return "Images is off";
    case "send_images": return "this provider's Send images is off (Settings → LLM Providers)";
    case "unchecked":
      return heldOff
        ? "the last automatic vision check could not finish; auto-check is paused (run Check vision in What gets sent or Settings → LLM Providers)"
        : "vision has not been checked yet (will check automatically on send)";
    case "failed": return "this model failed the vision check";
    case "capped_by_probe":
      return "this model only passed Check vision at 256 px — lower Max image size in Settings → LLM Providers and check again";
    default: return "the chat has no provider";
  }
}
