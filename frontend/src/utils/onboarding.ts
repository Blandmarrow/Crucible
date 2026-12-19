import { ONBOARDING_DISMISSED_KEY, ONBOARDING_DONE_STEPS_KEY } from "../constants/storage";

export type OnboardingStepId = "import" | "score" | "caption" | "export";

export function isOnboardingDismissed(): boolean {
  try {
    return localStorage.getItem(ONBOARDING_DISMISSED_KEY) === "true";
  } catch {
    return false;
  }
}

export function setOnboardingDismissed(dismissed: boolean): void {
  try {
    if (dismissed) localStorage.setItem(ONBOARDING_DISMISSED_KEY, "true");
    else localStorage.removeItem(ONBOARDING_DISMISSED_KEY);
  } catch {
    // ignore storage errors
  }
}

export function getOnboardingDoneSteps(): Set<OnboardingStepId> {
  try {
    const raw = localStorage.getItem(ONBOARDING_DONE_STEPS_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((s): s is OnboardingStepId => typeof s === "string"));
  } catch {
    return new Set();
  }
}

export function markOnboardingStep(step: OnboardingStepId, done = true): Set<OnboardingStepId> {
  const next = getOnboardingDoneSteps();
  if (done) next.add(step);
  else next.delete(step);
  try {
    localStorage.setItem(ONBOARDING_DONE_STEPS_KEY, JSON.stringify([...next]));
  } catch {
    // ignore storage errors
  }
  return next;
}
