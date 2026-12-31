"""Resolve *which* model a call runs on, and what it may spend, in one place.

Every LLM call in the chat agent used to build its model by reading
``settings.*`` at the point of use, memoized per ``(role, economy)``. That makes
the model a process-global, and it is why the only per-turn variation that
existed was a boolean: there was nowhere to put anything else.

This module inverts that. A :class:`ModelSpec` is resolved once and then passed
down, and it is layered so the layers can be reasoned about separately:

1. **Model capability** -- what the model can actually do, read from litellm's
   database (:func:`capability`). Never configured, because it is a fact about
   the model rather than a preference: ``max_output_tokens`` spans 16k to 393k
   across the models we run, and asking above a provider's ceiling is refused
   outright rather than quietly reduced.
2. **Deployment defaults** -- per-role model and reasoning effort from settings.
3. **Per-call choice** -- explicit arguments, which is where a user-selected
   model and effort will arrive.

Because the spec is frozen and hashable it is also the model cache's key, so two
different choices cannot collide in one process the way ``(role, economy)``
would.

**Only two knobs are ever sent, and LiteLLM translates them per provider**: the
output ceiling and ``reasoning_effort``. Never send a provider's own reasoning
parameter from here; that is the special-casing LiteLLM was adopted to remove.

Decisions: AGT-019 in ``docs/root/dev/decisions/chat-agent.md``.
"""

import logging
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from reporting import settings

logger = logging.getLogger(__name__)

#: LiteLLM's completion-level effort vocabulary. Individual models may support
#: only a subset; ``"default"`` and ``""`` leave the provider's default in place.
REASONING_EFFORTS = ("default", "none", "minimal", "low", "medium", "high", "xhigh")


@dataclass(frozen=True)
class ModelCapability:
    """What a model can do, as litellm reports it."""

    max_output_tokens: int = 0
    supports_reasoning: bool = False
    provider: str = ""
    #: Whether the model accepts a `temperature` at all. Reasoning models on
    #: OpenAI do not, and `litellm.drop_params` is False, so sending one raises.
    supports_temperature: bool = True
    #: Whether litellm knows what this model costs. False for a self-hosted or
    #: gateway model, where a cost budget can never accrue and so cannot bound a
    #: run (AGT-022).
    priced: bool = False


#: Stages that are not roles of their own: they run on a role's model but want
#: their own reasoning budget. A worker's ReAct loop is deciding what to do
#: next; its summary pass is writing down what it already did, and every
#: "reasoning ate the allowance" failure in this codebase is in the latter.
_STAGE_PARENT = {
    "worker_summary": "worker",
    "worker_summary_retry": "worker",
    # The sandbox sub-agent is the worker's own tool loop, one level down, so
    # configuring the worker still governs it (AGT-043).
    "sandbox_subagent": "worker",
}


@dataclass(frozen=True)
class ModelSpec:
    """One resolved decision about how a call runs.

    Frozen so it can key the model cache: a spec fully determines the model that
    is built from it, which ``(role, economy)`` did not.
    """

    model_id: str
    max_output_tokens: int
    reasoning_effort: str = ""
    #: Which stage of the loop asked for it. Diagnostics only -- two roles that
    #: resolve to the same model and limits share a cache entry, as they should.
    role: str = "default"
    # Provenance is carried into audit/telemetry and Temporal payloads, but it
    # does not change the model client. Excluding it from comparison lets two
    # profiles with identical resolved settings share the same cached client.
    profile_id: str = field(default="", compare=False)
    profile_name: str = field(default="", compare=False)
    profile_version: int = field(default=0, compare=False)

    def to_payload(self) -> dict[str, object]:
        """A plain-dict form for a Temporal payload or a stored command."""
        return {
            "model_id": self.model_id,
            "max_output_tokens": self.max_output_tokens,
            "reasoning_effort": self.reasoning_effort,
            "role": self.role,
            "profile_id": self.profile_id,
            "profile_name": self.profile_name,
            "profile_version": self.profile_version,
        }

    @classmethod
    def from_payload(cls, data: object) -> "ModelSpec":
        """Rebuild a spec another process resolved.

        A distributed plan step must run on the model the turn was *admitted*
        with, not on whatever that worker's settings resolve to now -- the same
        rule that makes ``permission_cap`` travel rather than be re-derived
        (AGT-006). An incomplete payload fails closed; silently using local
        settings would change the immutable turn configuration.
        """
        if not isinstance(data, dict) or not data.get("model_id"):
            raise ValueError("resolved model spec is missing model_id")
        max_output_tokens = int(data.get("max_output_tokens") or 0)
        if max_output_tokens <= 0:
            raise ValueError("resolved model spec is missing max_output_tokens")
        return cls(
            model_id=str(data["model_id"]),
            max_output_tokens=max_output_tokens,
            reasoning_effort=str(data.get("reasoning_effort") or ""),
            role=str(data.get("role") or "default"),
            profile_id=str(data.get("profile_id") or ""),
            profile_name=str(data.get("profile_name") or ""),
            profile_version=max(0, int(data.get("profile_version") or 0)),
        )


def warm_model_metadata() -> None:
    """Pay now, off the event loop, what the first :func:`capability` call would.

    That is importing litellm, and for an Anthropic model fetching litellm's
    beta-header config, which can block for seconds. Needs no configured model.
    Never raises.
    """
    _transform_accepts("anthropic/claude", temperature=0.2)


@lru_cache(maxsize=64)
def capability(model_id: str) -> ModelCapability:
    """What litellm knows about a model. Empty for one it does not know."""
    if not model_id:
        return ModelCapability()
    try:
        from litellm import get_model_info

        info = get_model_info(model_id) or {}
    except Exception:
        # A self-hosted or custom deployment litellm has no entry for. The
        # configured cap then stands on its own, which is the safe direction.
        logger.info("no model info for %s; using configured limits", model_id)
        return ModelCapability(provider=_provider_of(model_id))
    return ModelCapability(
        max_output_tokens=int(info.get("max_output_tokens") or 0),
        supports_reasoning=bool(info.get("supports_reasoning")),
        provider=_provider_of(model_id),
        supports_temperature=_accepts_temperature(model_id),
        priced=bool(info.get("input_cost_per_token") or info.get("output_cost_per_token")),
    )


def _provider_of(model_id: str) -> str:
    """The provider litellm will route this model to, or ``""``."""
    try:
        from litellm import get_llm_provider

        return str(get_llm_provider(model=model_id)[1] or "")
    except Exception:
        return ""


def _transform_accepts(model_id: str, **params: Any) -> bool:
    """Whether litellm's parameter transform accepts these for the model.

    The transform is the authority: ``get_supported_openai_params`` lists
    parameters and levels a model then refuses. Offline. Only an explicit
    refusal counts; an unknown provider or an import problem does not.
    """
    try:
        from litellm import get_llm_provider
        from litellm.exceptions import BadRequestError
        from litellm.utils import get_optional_params

        model, provider = get_llm_provider(model=model_id)[:2]
        try:
            get_optional_params(model=model, custom_llm_provider=provider, **params)
        except BadRequestError:
            return False
    except Exception:
        return True
    return True


def _accepts_temperature(model_id: str) -> bool:
    return _transform_accepts(model_id, temperature=0.2)


#: The levels that can be sent, weakest first.
_GRADED_EFFORTS = REASONING_EFFORTS[1:]


@lru_cache(maxsize=256)
def supported_effort(model_id: str, effort: str) -> str:
    """The level closest to ``effort`` that the model accepts, the stronger on a tie.

    Models differ in which levels they take: some cannot turn thinking off and
    refuse ``none``, others have no ``minimal`` or ``xhigh``. A refused level
    fails the call, and the router asks for ``none`` by default (AGT-067).
    """
    if effort not in _GRADED_EFFORTS:
        return effort
    wanted = _GRADED_EFFORTS.index(effort)
    nearest_first = sorted(range(len(_GRADED_EFFORTS)), key=lambda level: (abs(level - wanted), -level))
    for level in nearest_first:
        if _transform_accepts(model_id, reasoning_effort=_GRADED_EFFORTS[level]):
            return _GRADED_EFFORTS[level]
    return effort


def derive_max_output_tokens(model_id: str) -> int:
    """How many output tokens a call on this model may ask for.

    The model's own ceiling, capped by ``CHAT_LLM_MAX_OUTPUT_TOKENS_CAP`` --
    **not** a flat constant. A constant is wrong in both directions at once: at
    4,096 it silently broke the planner on a model whose real ceiling is 393,216
    (every structured call returned ``chars=0, finish_reason=length`` and fell
    back to a one-step plan), while a constant large enough for that model is
    refused outright by one whose ceiling is 16,384.

    ``CHAT_LLM_MAX_TOKENS`` still overrides it outright when set, so a
    deployment that pinned a value keeps it.
    """
    override = max(0, settings.CHAT_LLM_MAX_TOKENS)
    ceiling = capability(model_id).max_output_tokens
    if override > 0:
        # Still clamped: an override above what the provider accepts is refused
        # rather than reduced, so honouring it literally would fail every call.
        return min(override, ceiling) if ceiling > 0 else override
    cap = max(1, settings.CHAT_LLM_MAX_OUTPUT_TOKENS_CAP)
    return min(cap, ceiling) if ceiling > 0 else cap


def _role_reasoning_effort(stage: str) -> str:
    """The configured effort for one stage, falling back to its role, then global.

    Per stage because they want opposite things and one global value cannot say
    so: decomposition and judgment (planner, verifier) are what reasoning is
    for, while classification (router) and transcription (worker summaries,
    synthesis) only lose output allowance to it -- on these providers reasoning
    and answer share one budget.

    A stage that is not a role of its own (``worker_summary``) falls back to its
    parent's value, so configuring only ``CHAT_LLM_WORKER_REASONING_EFFORT``
    still governs everything the worker does.
    """
    per_stage = {
        "router": settings.CHAT_LLM_ROUTER_REASONING_EFFORT,
        "planner": settings.CHAT_LLM_PLANNER_REASONING_EFFORT,
        "worker": settings.CHAT_LLM_WORKER_REASONING_EFFORT,
        "worker_summary": settings.CHAT_LLM_WORKER_SUMMARY_REASONING_EFFORT,
        "worker_summary_retry": settings.CHAT_LLM_WORKER_SUMMARY_REASONING_EFFORT,
        "verifier": settings.CHAT_LLM_VERIFIER_REASONING_EFFORT,
        "synthesizer": settings.CHAT_LLM_SYNTHESIZER_REASONING_EFFORT,
        "sandbox_subagent": settings.CHAT_LLM_SANDBOX_REASONING_EFFORT,
        "query_generation": settings.QUERY_GENERATION_REASONING_EFFORT,
    }
    parent = _STAGE_PARENT.get(stage, "")
    return (
        per_stage.get(stage, "") or (per_stage.get(parent, "") if parent else "") or settings.CHAT_LLM_REASONING_EFFORT
    ).strip()


def reasoning_kwargs(spec: "ModelSpec") -> dict[str, object]:
    """The reasoning parameter for this spec, empty to leave the provider's default."""
    if not spec.reasoning_effort or spec.reasoning_effort == "default":
        return {}
    return {"reasoning_effort": supported_effort(spec.model_id, spec.reasoning_effort)}


def applied_reasoning_effort(model: object) -> str:
    """The reasoning level that was sent, read back off the model.

    Read rather than re-resolved on purpose: ChatLiteLLM silently ignores
    ``reasoning_effort`` as a constructor argument, and :func:`supported_effort`
    may have replaced the configured level, so what was configured and what the
    provider was told are different questions (AGT-019).
    """
    kwargs = getattr(model, "model_kwargs", None)
    return str(kwargs.get("reasoning_effort") or "") if isinstance(kwargs, dict) else ""


def temperature_for(spec: "ModelSpec") -> float | None:
    """The temperature to send, or ``None`` to send none at all.

    None for a model that refuses one, which would fail the call, and none for a
    call asked to reason: providers reject or ignore it there (AGT-067).
    """
    if not capability(spec.model_id).supports_temperature:
        return None
    effort = str(reasoning_kwargs(spec).get("reasoning_effort") or "none")
    return settings.CHAT_LLM_TEMPERATURE if effort == "none" else None


def model_id_for_role(role: str, *, economy: bool = False) -> str:
    if economy and settings.CHAT_LLM_ECONOMY_MODEL.strip():
        return settings.CHAT_LLM_ECONOMY_MODEL.strip()
    role_models = {
        "planner": settings.CHAT_LLM_PLANNER_MODEL,
        # Its own setting, falling back to the planner's: the two were one knob,
        # which made "put the planner on the strong model" silently move a
        # binary classifier there too (AGT-043).
        "router": settings.CHAT_LLM_ROUTER_MODEL or settings.CHAT_LLM_PLANNER_MODEL,
        "worker": settings.CHAT_LLM_WORKER_MODEL,
        "worker_summary": settings.CHAT_LLM_WORKER_SUMMARY_MODEL,
        "worker_summary_retry": settings.CHAT_LLM_WORKER_SUMMARY_MODEL,
        "sandbox_subagent": settings.SANDBOX_LLM_MODEL,
        "verifier": settings.CHAT_LLM_VERIFIER_MODEL,
        "synthesizer": settings.CHAT_LLM_SYNTHESIZER_MODEL,
        "query_generation": settings.QUERY_GENERATION_MODEL,
    }
    # A stage's own model wins; only then does it inherit its parent's. Checking
    # the parent first would make `SANDBOX_LLM_MODEL` unreachable, since the
    # sub-agent's parent is the worker.
    explicit = role_models.get(role, "").strip()
    if explicit:
        return explicit
    return role_models.get(_STAGE_PARENT.get(role, role), "").strip() or settings.CHAT_LLM_MODEL.strip()


def resolve_environment(
    role: str = "default",
    *,
    economy: bool = False,
    model_id: str = "",
    reasoning_effort: str | None = None,
) -> ModelSpec:
    """Expand deployment settings and explicit choices into one model spec.

    This is the configuration boundary. Runtime stages consume a captured spec
    through ``model_profiles.require_current_spec`` and do not repeat these
    fallbacks.
    """
    resolved_id = (model_id or model_id_for_role(role, economy=economy)).strip()
    effort = (reasoning_effort if reasoning_effort is not None else _role_reasoning_effort(role)).strip()
    if effort and not capability(resolved_id).supports_reasoning:
        # Sending it to a model that does not reason is at best ignored and at
        # worst rejected, and either way it describes something that is not
        # happening.
        effort = ""
    if effort and effort not in REASONING_EFFORTS:
        logger.warning("ignoring unknown reasoning effort %r for %s", effort, role)
        effort = ""
    return ModelSpec(
        model_id=resolved_id,
        max_output_tokens=derive_max_output_tokens(resolved_id),
        reasoning_effort=effort,
        role=role,
    )


def resolve(
    role: str = "default",
    *,
    economy: bool = False,
    model_id: str = "",
    reasoning_effort: str | None = None,
) -> ModelSpec:
    """Resolve deployment configuration outside an admitted run."""
    return resolve_environment(
        role,
        economy=economy,
        model_id=model_id,
        reasoning_effort=reasoning_effort,
    )
