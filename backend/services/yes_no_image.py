"""One yes/no question about one image, asked the way a job asks it: the caption check's and
the look-for job's shared per-image ask (M12 batch G, ruling 16). The call itself is
`services/yes_no_call.py`; the question and the read are `backend/ml/yes_no_logprobs.py`.

What it adds over a single call, both measured with the caption check (ruling 10 of phase 5):

- **Thinking off unless the probe found the model needs it.** A server that rejects the
  thinking-off fields is asked again without them, and only if that plain request goes
  through is the job's whole run sent plain from then on: a 400 about one image would
  otherwise turn the fields off for every image.
- **A cut-off answer is asked once more** at `RETRY_CAP_FACTOR` times the cap, clamped to
  the provider's `max_tokens` ceiling (Decision 28); if already at the ceiling or still cut
  off after retry, it is a failure with the tally `cut_off`.

`yes_no_call.ask` is reached by module attribute, so a test's patch of it applies here.
`calls` counts the requests actually sent (a stop before the slot is not one).
"""
from dataclasses import dataclass

from backend.ml import yes_no_logprobs
from backend.services import llm_limiter, yes_no_call

# An answer cut off at the cap is asked once more with this many times the cap (ruling 10).
RETRY_CAP_FACTOR = 4


@dataclass
class Answer:
    """A reading, or why there is none. `tally` names the failure count it goes in
    (`cut_off`), or is empty for a failure counted only as failed."""

    reading: yes_no_logprobs.YesNo | None
    thought: bool = False
    reason: str = ""
    tally: str = ""


class ImageAsker:
    """Asks one job's questions with one client and one provider snapshot."""

    def __init__(
        self,
        cfg,
        model: str,
        *,
        client,
        stop,
        thinking: bool,
        record_usage: bool = False,
        usage_source: str = "batch_job",
        job_id: str | None = None,
    ):
        self.cfg = cfg
        self.model = model
        self.client = client
        self.stop = stop
        self.thinking = thinking
        self.record_usage = record_usage
        self.usage_source = usage_source
        self.job_id = job_id
        self.ceiling = max(1, int(cfg.max_tokens))
        self.cap = min(
            yes_no_logprobs.CAP_THINKING if thinking else yes_no_logprobs.CAP_OFF,
            self.ceiling,
        )
        self.body_off = False
        self.calls = 0

    @property
    def retry_cap(self) -> int:
        return min(self.cap * RETRY_CAP_FACTOR, self.ceiling)

    @property
    def cut_hit_ceiling(self) -> bool:
        """True when the provider's `max_tokens` ceiling (not the internal
        non-thinking cap) bounded the final attempt."""
        return self.retry_cap >= self.ceiling

    async def _counted(self, url: str, text: str, extra: dict | None, cap: int, question: str | None):
        sent = True
        try:
            kwargs: dict = {"client": self.client, "stop": self.stop, "question": question}
            if self.record_usage:
                kwargs["record_usage"] = True
                kwargs["usage_source"] = self.usage_source
                kwargs["job_id"] = self.job_id
            return await yes_no_call.ask(self.cfg, self.model, url, text, extra, cap, **kwargs)
        except llm_limiter.SlotSkipped:
            sent = False
            raise
        finally:
            if sent:
                self.calls += 1

    async def _ask(self, url: str, text: str, cap: int, question: str | None):
        extra = None if (self.thinking or self.body_off) else yes_no_logprobs.THINKING_OFF
        try:
            return await self._counted(url, text, extra, cap, question)
        except yes_no_call.Rejected:
            if extra is None:
                raise
            choice = await self._counted(url, text, None, cap, question)
            self.body_off = True
            return choice

    async def answer(self, url: str, text: str, question: str | None = None) -> Answer:
        """Ask about the image at `url` (a data URL). Raises what `yes_no_call.ask` raises
        (`Rejected`, `CallFailed`, `SlotSkipped`); a reply with nothing to read is an
        `Answer` with no reading and a reason."""
        choice = await self._ask(url, text, self.cap, question)
        reading = yes_no_logprobs.read_yes_no(choice)
        if reading.finish == "length":
            if self.retry_cap <= self.cap:
                return Answer(
                    None,
                    tally="cut_off",
                    reason=(
                        f"The answer was cut off at the provider's {self.ceiling}-token limit. "
                        "Raise Max tokens in Settings → LLM Providers."
                    ),
                )
            choice = await self._ask(url, text, self.retry_cap, question)
            reading = yes_no_logprobs.read_yes_no(choice)
            if reading.finish == "length":
                if self.cut_hit_ceiling:
                    reason = (
                        f"The answer was still cut off at {self.ceiling} tokens "
                        "(the provider's Max tokens limit). Raise Max tokens in Settings → LLM Providers."
                    )
                else:
                    reason = (
                        f"The answer was still cut off at {self.retry_cap} tokens "
                        "(the model thinks before answering). Run Check logprobs again, "
                        "or use a model that answers without thinking."
                    )
                return Answer(None, tally="cut_off", reason=reason)
        if reading.logodds is None:
            if not getattr(getattr(choice, "logprobs", None), "content", None):
                reason = "The reply carried no logprobs to read."
            elif reading.answer:
                reason = "The model did not answer yes or no."
            else:
                reason = "The server returned no answer to read."
            return Answer(None, reason=reason)
        return Answer(reading, thought=self.thinking or reading.thought)
