/** What notes cost in a model's context, shared by Settings → Analyst's notes limits
 *  and the Health page's notes rail. */

/** The chat's own estimate, characters ÷ 4: backend/services/analyst_context/contracts.py's
 *  CHARS_PER_TOKEN. Change both together. */
export const CHARS_PER_TOKEN = 4;
/** Past this share of a window, full notes crowd out the findings (the review pass's default). */
export const NOTES_WARN_SHARE = 0.25;

export const notesTokens = (chars: number) => Math.ceil(chars / CHARS_PER_TOKEN);
