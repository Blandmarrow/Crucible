/** The badge words for each check's pass and fail, shared by the check itself (`ProbeCheck`)
 *  and the "Other models checked" line under it (`OtherModelsChecked`), so the two read alike. */
export const TOOL_VERDICT = { okText: "supported", failText: "not supported" } as const;
export const LOGPROBS_VERDICT = { okText: "returns logprobs", failText: "no logprobs" } as const;
export const VISION_VERDICT = { okText: "sees images", failText: "does not see images" } as const;
