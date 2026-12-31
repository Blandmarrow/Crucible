import type { ContextPreview } from "../../api/chats";

/** Why images could not go to this chat's model, in words that fit after a lead-in
 *  ("Not sent: …"). Null when they can be sent. */
export function imagesReasonWords(images: ContextPreview["images"]): string | null {
  if (images.sendable) return null;
  switch (images.reason) {
    case "privacy": return "Images is off";
    case "send_images": return "this provider's Send images is off (Settings → LLM Providers)";
    case "unchecked": return "vision has not been checked yet (will check automatically on send)";
    case "failed": return "this model failed the vision check";
    default: return "the chat has no provider";
  }
}
