from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reporting.schema.ids import STORE_ID_MAX_LENGTH, STORE_ID_PATTERN
from reporting.schema.model_profiles import ResolvedModelProfile, SelectableReasoningEffort
from reporting.schema.reporting_config import ScheduleSpec

# A thread is addressed by the id the report store minted for it, so the
# thread rule is just the store's id rule under a name the routes read better.
CHAT_THREAD_ID_PATTERN = STORE_ID_PATTERN
CHAT_THREAD_ID_MAX_LENGTH = STORE_ID_MAX_LENGTH


class ChatTurnRequest(BaseModel):
    # Cap the message so a single turn can't store an unbounded payload in the
    # checkpoint (and, once a model is wired in, can't blow the token budget).
    message: str = Field(default="", max_length=32000)
    resume_confirmation_id: str | None = Field(default=None, min_length=1, max_length=64)
    resume_elicitation_id: str | None = Field(default=None, min_length=1, max_length=64)
    continue_response: bool = False
    continue_message_id: str | None = Field(default=None, min_length=1, max_length=128)
    # Client-minted key making admission idempotent. A repeat of this request
    # returns the turn it already admitted rather than starting a second one,
    # which is how a lost response is resolved -- by asking again, not by
    # racing a different kind of write.
    idempotency_key: str = Field(min_length=8, max_length=64)
    # Run the turn with action confirmations bypassed. Requires the
    # chat:bypass_permissions permission (403 otherwise); every bypassed tool
    # execution is audit-logged.
    bypass_confirmations: bool = False
    # An enabled admin-curated profile. None follows the current default (or
    # the deployment environment while no database profiles exist).
    model_profile_id: str | None = Field(default=None, min_length=1, max_length=64)
    reasoning_effort: SelectableReasoningEffort | None = None

    @model_validator(mode="after")
    def require_message_or_resume(self) -> "ChatTurnRequest":
        if (
            sum(
                bool(value)
                for value in (
                    self.message,
                    self.resume_confirmation_id,
                    self.resume_elicitation_id,
                    self.continue_response,
                )
            )
            != 1
        ):
            raise ValueError("Exactly one message or resume action is required")
        return self


class ChatTurnCommand(BaseModel):
    """The immutable work and authority captured when a turn is admitted.

    A retry may be the request that successfully hands the turn to Temporal, so
    dispatch must use this stored command rather than the retry's mutable body
    or its caller's current permissions.
    """

    message: str = Field(default="", max_length=32000)
    resume_confirmation_id: str | None = Field(default=None, min_length=1, max_length=64)
    resume_elicitation_id: str | None = Field(default=None, min_length=1, max_length=64)
    continue_response: bool = False
    continue_message_id: str | None = Field(default=None, min_length=1, max_length=128)
    bypass_confirmations: bool = False
    permission_cap: list[str] = Field(default_factory=list)
    timeout_seconds: int = Field(gt=0)
    resolved_model_profile: ResolvedModelProfile | None = None


class ChatTurnAdmissionResponse(BaseModel):
    """What admission did, and the turn to attach to."""

    turn_id: str
    # "created" started a turn; "existing" resolved a repeat of the same
    # request to the turn it already made.
    status: Literal["created", "existing"]


class ChatHistoryMessage(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    text: str
    metadata: dict[str, object] | None = None


class ChatHistoryResponse(BaseModel):
    messages: list[ChatHistoryMessage]


class ChatSessionItem(BaseModel):
    thread_id: str
    title: str
    created_at: str
    updated_at: str
    # "interactive" sessions appear in the user's chat session list. Headless
    # "scheduled" and "workflow" sessions are hidden there and read-only.
    origin: Literal["interactive", "scheduled", "workflow"] = "interactive"
    scheduled_chat_id: str | None = None
    run_status: str | None = None
    run_errors: list[str] = Field(default_factory=list)
    model_profile_id: str | None = None
    model_reasoning_effort: SelectableReasoningEffort | None = None
    model_profile_locked: bool = False


class IdleChatSession(BaseModel):
    """A session the reaper may collect, with the owner needed to delete it.

    Carries ``user_id`` because every other session read is already scoped to a
    user, while a sweep starts from no user at all -- and the id is what the
    thread's checkpoint namespace and its sandbox are keyed by.
    """

    user_id: str
    thread_id: str
    updated_at: str


class ChatSessionsResponse(BaseModel):
    sessions: list[ChatSessionItem]


class CreateChatSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=200)
    model_profile_id: str | None = Field(default=None, min_length=1, max_length=64)
    reasoning_effort: SelectableReasoningEffort | None = None

    @model_validator(mode="after")
    def require_profile_for_effort(self) -> "CreateChatSessionRequest":
        if self.reasoning_effort is not None and self.model_profile_id is None:
            raise ValueError("model_profile_id is required with reasoning_effort")
        return self


class UpdateChatSessionRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    model_profile_id: str | None = Field(default=None, min_length=1, max_length=64)
    reasoning_effort: SelectableReasoningEffort | None = None

    @model_validator(mode="after")
    def require_update(self) -> "UpdateChatSessionRequest":
        selection_fields = {"model_profile_id", "reasoning_effort"} & self.model_fields_set
        if self.title is None and not selection_fields:
            raise ValueError("title, model_profile_id, or reasoning_effort is required")
        if "reasoning_effort" in self.model_fields_set and self.reasoning_effort is None:
            raise ValueError("reasoning_effort cannot be null")
        return self


# Bound each stored event batch so readers and writers never materialize an
# unbounded stream fragment. The producer splits rather than the store, so this
# is a validation bound, not a chunking hint.
CHAT_TURN_MAX_BATCH_BYTES = 320_000
# Ceiling on batches per turn, so a runaway producer cannot write without bound.
CHAT_TURN_MAX_SEQ = 5_000


class ChatTurnAdmission(BaseModel):
    """What happened when a turn was asked for, and the turn if there is one.

    An outcome rather than an exception per outcome. Admission used to raise
    four different errors, each inferred after the fact from whichever database
    constraint happened to reject the write -- so a single uniqueness collision
    could mean "duplicate request", "a stop got here first", "another turn is
    running" or "the conversation is being deleted", and both backends read
    mutable state afterwards to guess which. The store knows which it did; this
    is it saying so.
    """

    # created  -- a new turn, admitted and reserved.
    # existing -- this exact request was already admitted; here is that turn.
    #             Never a cancellation: a repeat of a request is a repeat.
    # busy     -- another turn holds the thread.
    # retired  -- the conversation is gone or being deleted.
    # profile_locked -- admission requested a different profile family after
    #                   the conversation's first turn fixed it.
    outcome: Literal["created", "existing", "busy", "retired", "expired", "profile_locked"]
    turn: "ChatTurnItem | None" = None


class ChatTurnItem(BaseModel):
    """The header of one in-flight chat turn's replayable event log.

    Ephemeral: retained only long enough for a dropped SSE connection to come
    back, then swept by ``expires_at``. ``message_id``/``text_id`` live here
    rather than being minted per delivery because a replay has to reproduce the
    ids the first delivery used -- a fresh id reads to the client as a second
    assistant message rather than the same one.
    """

    turn_id: str
    thread_id: str = Field(min_length=1, max_length=CHAT_THREAD_ID_MAX_LENGTH, pattern=CHAT_THREAD_ID_PATTERN)
    user_id: str
    message_id: str = Field(min_length=1, max_length=128)
    text_id: str = Field(min_length=1, max_length=128)
    # The key the admitting request carried. Kept so a repeat of that
    # request resolves to this turn. It is *not* a way to address the turn:
    # everything acting on a turn names its ``turn_id``, which the client has
    # from the moment admission returns.
    idempotency_key: str = Field(min_length=8, max_length=64)
    # The producer always dispatches this stored command. Repeating an
    # idempotency key can therefore resolve safely even if the retrying request
    # or the caller's permissions changed after admission.
    command: ChatTurnCommand
    # ``expired`` is a turn that was admitted but could not be handed to a
    # producer before the safe portion of its claim elapsed. It is distinct
    # from a producer failure because repeating the admission must keep
    # returning the same retryable outcome rather than replaying an empty log.
    status: Literal["running", "completed", "failed", "canceled", "expired"] = "running"
    # None until the turn finishes. A reader may stop only once the status is
    # terminal *and* it has consumed through last_seq: a terminal status on its
    # own races the visibility of the final batches.
    last_seq: int | None = None
    # Set by Stop, and by deleting the conversation. The producer may be in
    # another process, so it is asked through the record rather than signalled
    # directly; it checks on its heartbeat and stops.
    cancel_requested: bool = False
    created_at: str
    updated_at: str
    # Two meanings, one field. While the turn runs this is its claim on the
    # thread, derived from the turn's own timeout so it always outlasts every
    # way the turn can still legitimately be running -- admission retires a
    # lapsed one, and retiring a live turn would put two producers on one
    # conversation. Once the turn ends it is re-stamped as the reconnect window,
    # which is far shorter.
    expires_at: str


ChatTurnAdmission.model_rebuild()


class ChatTurnEventBatch(BaseModel):
    """One flush: the exact JSON array text the live stream sent."""

    seq: int = Field(ge=1, le=CHAT_TURN_MAX_SEQ)
    parts_json: str


class ChatTurnEventPage(BaseModel):
    """A tail read: the turn's current state plus the batches after a cursor."""

    turn: ChatTurnItem
    batches: list[ChatTurnEventBatch] = Field(default_factory=list)


#: Opens a thinking body whose beginning was dropped.
THINKING_ELISION = "[earlier thinking truncated] ..."

#: How much thinking one plan step of one run keeps, across its attempts, and how
#: much the planning of it keeps. The newest is kept.
CHAT_STEP_THINKING_MAX_CHARS = 60_000


class ChatStepThinking(BaseModel):
    """The thinking of one model call made to plan, or for a plan step."""

    # Empty for planning the turn, which belongs to no step.
    step_id: str
    detail_id: str
    title: str
    body: str


class ChatScheduleSpec(ScheduleSpec):
    """When a scheduled chat runs: a ``ScheduleSpec`` limited to hourly
    granularity (no ``interval`` type and no minute-of-hour offset)."""

    type: Literal["hourly", "daily", "monthly"]

    @model_validator(mode="after")
    def require_hourly_granularity(self) -> "ChatScheduleSpec":
        if self.minute != 0:
            raise ValueError("scheduled chats do not support minute-of-hour offsets")
        return self


class ScheduledChatItem(BaseModel):
    """A scheduled chat record: a recurring headless agent run owned by a user.

    The worker runs the prompt as the owner; each run creates a regular chat
    session in the owner's session list.
    """

    scheduled_chat_id: str
    name: str
    prompt: str
    model_profile_id: str | None = None
    # When to run (hourly/daily/monthly), or None when watch_scans is used.
    schedule: ChatScheduleSpec | None = None
    # SyncMetadata filters (same shape as scheduled query watch_scans): run
    # when a matching Cartography scan completes after the last run.
    watch_scans: list[dict[str, Any]] = Field(default_factory=list)
    enabled: bool = True
    current_version: int = 0
    created_at: str
    updated_at: str
    created_by: str
    updated_by: str | None = None
    last_run_status: str | None = None
    last_run_at: str | None = None
    last_errors: list[dict[str, str]] = Field(default_factory=list)
    last_scheduled_at: str | None = None
    # Set by "run now"; also consumed by schedule reconciliation to recover a
    # request whose immediate start failed. A run-now runs even when the
    # schedule is disabled, so owners can test before enabling.
    run_requested_at: str | None = None
    # Temporal Schedule reconciliation state, mirroring ScheduledQueryItem.
    schedule_sync_status: Literal["synced", "pending", "error"] = "pending"
    schedule_sync_error: str | None = None
    schedule_synced_at: str | None = None


class ScheduledChatVersion(BaseModel):
    """A point-in-time snapshot of a scheduled chat's configuration."""

    scheduled_chat_id: str
    version: int
    name: str
    prompt: str
    model_profile_id: str | None = None
    schedule: ChatScheduleSpec | None = None
    watch_scans: list[dict[str, Any]] = Field(default_factory=list)
    enabled: bool = True
    created_at: str
    created_by: str
    comment: str | None = None


class CreateScheduledChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=32000)
    model_profile_id: str | None = None
    schedule: ChatScheduleSpec | None = None
    watch_scans: list[dict[str, Any]] = Field(default_factory=list)
    enabled: bool = True
    # Version comment; only meaningful on update.
    comment: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def require_trigger(self) -> "CreateScheduledChatRequest":
        has_schedule = self.schedule is not None
        has_watch_scans = bool(self.watch_scans)
        if has_schedule == has_watch_scans:
            raise ValueError("exactly one of schedule or watch_scans is required")
        return self


class ScheduledChatsResponse(BaseModel):
    schedules: list[ScheduledChatItem]


class ScheduledChatRunRequestedResponse(BaseModel):
    """Acknowledgement that a manual run was requested."""

    scheduled_chat_id: str
    run_requested_at: str


class ScheduledChatVersionListResponse(BaseModel):
    versions: list[ScheduledChatVersion]
