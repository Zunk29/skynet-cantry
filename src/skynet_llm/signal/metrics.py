"""Pure Signal report calculations; no repositories, clocks, HTTP or LLM calls.

Inputs are already authorized by the caller. Commercial events may be later than
the visit's period, but never later than the explicit UTC ``as_of`` snapshot.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

from . import dto


def require_utc(value: datetime) -> None:
    offset = value.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        raise ValueError("report timestamps must be UTC")


@dataclass(frozen=True)
class Quote:
    reply_id: str
    role: dto.ReplyRole
    text: str

    def to_dto(self) -> dto.Evidence:
        return dto.Evidence(reply_id=self.reply_id, role=self.role, text=self.text)


@dataclass(frozen=True)
class FindingSnapshot:
    """Detach validated DTO findings from their mutable public representation."""

    kind: dto.FindingKind
    title: str
    description: str
    guideline_item: str | None
    recommendation: str | None
    evidence_basis: dto.EvidenceBasis
    verification_state: dto.VerificationState
    evidence: tuple[Quote, ...]

    @classmethod
    def from_dto(cls, finding: dto.Finding) -> FindingSnapshot:
        return cls(
            finding.kind,
            finding.title,
            finding.description,
            finding.guideline_item,
            finding.recommendation,
            finding.evidence_basis,
            finding.verification_state,
            tuple(Quote(e.reply_id, e.role, e.text) for e in finding.evidence),
        )


@dataclass(frozen=True)
class ReplySnapshot:
    id: str
    role: dto.ReplyRole
    text: str


@dataclass(frozen=True)
class ChecklistSnapshot:
    id: str
    rubric_version: str
    label: str
    status: dto.ChecklistStatus


@dataclass(frozen=True)
class SourceState:
    coverage: dto.Coverage = dto.Coverage.COMPLETE
    reason_code: str | None = None


@dataclass(frozen=True)
class CodeEntry:
    code: str
    label: str
    priority: int = 100
    finding_titles: tuple[str, ...] = ()


@dataclass(frozen=True)
class CodeCatalog:
    version: str
    entries: tuple[CodeEntry, ...]
    unknown_label: str

    def __post_init__(self) -> None:
        if not self.version or len({e.code for e in self.entries}) != len(self.entries):
            raise ValueError("catalog requires a version and unique codes")
        if any(not e.code or not e.label for e in self.entries):
            raise ValueError("catalog codes and labels cannot be empty")

    def code(self, value: str | None) -> str:
        return value if value in {e.code for e in self.entries} else "unknown"

    def label(self, code: str) -> str:
        return next(
            (e.label for e in self.entries if e.code == code), self.unknown_label
        )

    def primary(
        self, declared: str | None, findings: tuple[dto.Finding | FindingSnapshot, ...]
    ) -> str:
        if declared is not None:
            return self.code(declared)
        titles = {
            finding.title
            for finding in findings
            if finding.kind == dto.FindingKind.CLIENT_PROBLEM
        }
        matches = [
            entry for entry in self.entries if titles.intersection(entry.finding_titles)
        ]
        return (
            min(matches, key=lambda e: (e.priority, e.code)).code
            if matches
            else "unknown"
        )


REASONS = CodeCatalog(
    version="signal-reasons-1",
    entries=(
        CodeEntry("price", "Стоимость", 10, ("Стоимость",)),
        CodeEntry("no_coverage", "Нет возможности подключения", 20, ("Нет покрытия",)),
        CodeEntry("service_quality", "Качество услуги", 30, ("Качество услуги",)),
    ),
    unknown_label="Причина не установлена",
)
TOPICS = CodeCatalog(
    version="signal-topics-1",
    entries=(
        CodeEntry("termination_request", "Запрос о расторжении", 10, ("Расторжение",)),
        CodeEntry("service_quality", "Качество услуги", 20, ("Качество услуги",)),
        CodeEntry("billing", "Расчёты и оплата", 30, ("Расчёты и оплата",)),
    ),
    unknown_label="Тема не определена",
)


@dataclass(frozen=True)
class DialogueFacts:
    """Trusted domain snapshot, not LLM/upload extraction.

    ``external_application_id`` is a verified source identity. An ID merely
    spoken in a reply must never populate this field. Registration time is
    additional evidence required for a complete historical as_of calculation.
    """

    id: str
    occurred_at: datetime
    client_type: dto.ClientType
    outcome: dto.Outcome
    external_application_id: str | None = None
    reason_code: str | None = None
    topic_code: str | None = None
    findings: tuple[dto.Finding | FindingSnapshot, ...] = ()
    replies: tuple[dto.Reply | ReplySnapshot, ...] = ()
    analysis_completed: bool = False
    source_coverage: dto.SourceCoverage = dto.SourceCoverage.UNKNOWN
    reason_source: dto.ReasonSource = dto.ReasonSource.ANALYSIS

    def __post_init__(self) -> None:
        require_utc(self.occurred_at)
        object.__setattr__(
            self,
            "findings",
            tuple(
                FindingSnapshot.from_dto(f) if isinstance(f, dto.Finding) else f
                for f in self.findings
            ),
        )
        object.__setattr__(
            self,
            "replies",
            tuple(ReplySnapshot(r.id, r.role, r.text) for r in self.replies),
        )
        replies = {reply.id: reply for reply in self.replies}
        if len(replies) != len(self.replies):
            raise ValueError("duplicate reply ID")
        for finding in self.findings:
            if (
                finding.evidence_basis == dto.EvidenceBasis.ABSENCE_IN_TRANSCRIPT
                and self.source_coverage != dto.SourceCoverage.COMPLETE
            ):
                raise ValueError("absence findings require complete transcript")
            for quote in finding.evidence:
                reply = replies.get(quote.reply_id)
                if (
                    reply is None
                    or reply.text != quote.text
                    or reply.role != quote.role
                ):
                    raise ValueError("quote must be the full exact reply of this visit")


@dataclass(frozen=True)
class ApplicationEvent:
    external_id: str
    registered_at: datetime
    origin_dialogue_id: str | None = None

    def __post_init__(self) -> None:
        require_utc(self.registered_at)


@dataclass(frozen=True)
class ActivationEvent:
    application_id: str
    activated_at: datetime
    event_id: str

    def __post_init__(self) -> None:
        require_utc(self.activated_at)


@dataclass(frozen=True)
class DisconnectionEvent:
    subscriber_id: str
    origin_dialogue_id: str
    event_at: datetime
    event_id: str
    reason_code: str | None = None

    def __post_init__(self) -> None:
        require_utc(self.event_at)


@dataclass(frozen=True)
class QualityObservation:
    dialogue_id: str
    rubric_version: str
    items: tuple[dto.ChecklistItem | ChecklistSnapshot, ...]
    snapshot_rules_confirmed: bool
    checklist_completed_count: int
    analysis_completed: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "items",
            tuple(
                ChecklistSnapshot(i.id, i.rubric_version, i.label, i.status)
                for i in self.items
            ),
        )


@dataclass(frozen=True)
class CriterionMapping:
    rubric_version: str
    criterion_id: str
    canonical_id: str


@dataclass(frozen=True)
class ReportInputs:
    dialogues: tuple[DialogueFacts, ...] = ()
    applications: tuple[ApplicationEvent, ...] = ()
    activations: tuple[ActivationEvent, ...] = ()
    disconnections: tuple[DisconnectionEvent, ...] = ()
    quality: tuple[QualityObservation, ...] = ()
    criterion_mapping: tuple[CriterionMapping, ...] = ()
    dialogue_source: SourceState = SourceState()
    application_source: SourceState = SourceState()
    activation_source: SourceState = SourceState()
    disconnection_source: SourceState = SourceState()
    reasons: CodeCatalog = REASONS
    topics: CodeCatalog = TOPICS


def combine_sources(*sources: SourceState) -> SourceState:
    rank = {
        dto.Coverage.COMPLETE: 0,
        dto.Coverage.PARTIAL: 1,
        dto.Coverage.UNAVAILABLE: 2,
    }
    return max(sources, key=lambda source: rank[source.coverage])


def count_metric(count: int, source: SourceState) -> dto.Metric:
    return dto.Metric(
        value=None if source.coverage == dto.Coverage.UNAVAILABLE else count,
        coverage=source.coverage,
        reason_code=source.reason_code
        or (
            None
            if source.coverage == dto.Coverage.COMPLETE
            else f"source_{source.coverage.value}"
        ),
    )


def conversion(
    numerator: int, denominator: int, source: SourceState
) -> dto.ConversionMetric:
    unavailable = source.coverage == dto.Coverage.UNAVAILABLE
    return dto.ConversionMetric(
        value=(
            numerator / denominator
            if denominator and source.coverage == dto.Coverage.COMPLETE
            else None
        ),
        numerator=None if unavailable else numerator,
        denominator=None if unavailable else denominator,
        coverage=source.coverage,
        reason_code=source.reason_code
        or (
            f"source_{source.coverage.value}"
            if source.coverage != dto.Coverage.COMPLETE
            else "zero_base"
            if denominator == 0
            else None
        ),
    )


def select_dialogues(
    inputs: ReportInputs, period: dto.Period, as_of: datetime
) -> tuple[DialogueFacts, ...]:
    require_utc(as_of)
    require_utc(period.start)
    require_utc(period.end)
    unique: dict[str, DialogueFacts] = {}
    for dialogue in inputs.dialogues:
        if (
            period.start <= dialogue.occurred_at < period.end
            and dialogue.occurred_at <= as_of
        ):
            if dialogue.id in unique and unique[dialogue.id] != dialogue:
                raise ValueError("conflicting duplicate dialogue ID")
            unique[dialogue.id] = dialogue
    return tuple(sorted(unique.values(), key=lambda d: (d.occurred_at, d.id)))


@dataclass(frozen=True)
class ConfirmedApplication:
    external_id: str
    dialogue_id: str
    registered_at: datetime


@dataclass(frozen=True)
class ApplicationSelection:
    # applications is a dated lower bound, not the set of all source identities.
    applications: tuple[ConfirmedApplication, ...]
    unattributed: int
    missing_registration_ids: frozenset[str] = frozenset()
    temporally_unresolved_visits: frozenset[str] = frozenset()


def attribute_applications(
    dialogues: tuple[DialogueFacts, ...],
    events: tuple[ApplicationEvent, ...],
    as_of: datetime,
    *,
    context_dialogues: tuple[DialogueFacts, ...] | None = None,
) -> ApplicationSelection:
    """Return confirmed-as-of records and explicit unresolved source identities.

    A verified visit ID confirms identity without an event, but not registration
    time. Such identities are excluded from the *dated lower bound*, never
    treated as proof of no application. Known future events are not missing data.
    """
    require_utc(as_of)
    visits = {d.id: d for d in dialogues}
    candidates: dict[str, set[str]] = defaultdict(set)
    for dialogue in context_dialogues if context_dialogues is not None else dialogues:
        if (
            dialogue.external_application_id
            and dialogue.external_application_id.strip()
            and dialogue.occurred_at <= as_of
        ):
            candidates[dialogue.external_application_id].add(dialogue.id)
    grouped: dict[str, list[ApplicationEvent]] = defaultdict(list)
    for event in events:
        if event.registered_at <= as_of:
            grouped[event.external_id].append(event)
    accepted: list[ConfirmedApplication] = []
    unattributed = 0
    for external_id, group in sorted(grouped.items()):
        origins = {e.origin_dialogue_id for e in group if e.origin_dialogue_id}
        local_candidates = candidates[external_id].intersection(visits)
        # Explicit out-of-scope origins never fall back to a local copy of the ID.
        if origins and not origins.intersection(visits) and not local_candidates:
            continue
        if not origins and candidates[external_id] and not local_candidates:
            continue
        origin = (
            next(iter(origins))
            if len(origins) == 1
            else next(iter(candidates[external_id]))
            if not origins and len(candidates[external_id]) == 1
            else None
        )
        visit = visits.get(origin) if origin is not None else None
        registered = min(e.registered_at for e in group)
        if (
            not external_id.strip()
            or visit is None
            or visit.client_type != dto.ClientType.NEW
            or registered < visit.occurred_at
        ):
            unattributed += 1
            continue
        accepted.append(ConfirmedApplication(external_id, visit.id, registered))
    # A registration event adds time to the primary verified identity; it is
    # not a prerequisite for the existence of that identity. Inspect all event
    # IDs (including future ones) so a known future time is never replaced by
    # a timeless fallback at an earlier as_of.
    event_ids = {event.external_id for event in events}
    missing_times: set[str] = set()
    unresolved_visits: set[str] = set()
    for external_id, owners in candidates.items():
        local = owners.intersection(visits)
        if external_id in event_ids or not local:
            continue
        new_owners = {
            owner for owner in local if visits[owner].client_type == dto.ClientType.NEW
        }
        if new_owners:
            missing_times.add(external_id)
            unresolved_visits.update(new_owners)
        if len(owners) != 1 or not new_owners:
            unattributed += 1
    return ApplicationSelection(
        tuple(accepted),
        unattributed,
        frozenset(missing_times),
        frozenset(unresolved_visits),
    )


@dataclass(frozen=True)
class LossCase:
    kind: dto.LossKind
    dialogue_id: str
    event_at: datetime
    reason_code: str
    reason_source: dto.ReasonSource
    quote: Quote | None

    def to_dto(self) -> dto.LossEvidence:
        return dto.LossEvidence(
            dialogue_id=self.dialogue_id,
            event_at=self.event_at,
            reason_code=self.reason_code,
            reason_source=self.reason_source,
            quote=self.quote.to_dto() if self.quote else None,
        )


def reason_quote(
    dialogue: DialogueFacts, code: str, catalog: CodeCatalog
) -> Quote | None:
    if not dialogue.analysis_completed:
        return None
    titles = next((e.finding_titles for e in catalog.entries if e.code == code), ())
    for finding in dialogue.findings:
        if finding.kind == dto.FindingKind.CLIENT_PROBLEM and (
            finding.title in titles or code == "unknown"
        ):
            if finding.evidence:
                evidence = finding.evidence[0]
                return Quote(evidence.reply_id, evidence.role, evidence.text)
    return None


@dataclass(frozen=True)
class CommercialResult:
    sales: dto.Sales
    losses: dto.Losses
    cases: tuple[LossCase, ...]
    lost_dialogue_ids: frozenset[str]


def calculate_commercial(
    dialogues: tuple[DialogueFacts, ...], inputs: ReportInputs, as_of: datetime
) -> CommercialResult:
    require_utc(as_of)
    base = inputs.dialogue_source
    unknown = sum(d.client_type == dto.ClientType.UNKNOWN for d in dialogues)
    if unknown:
        base = combine_sources(
            base, SourceState(dto.Coverage.PARTIAL, "unknown_client_type")
        )
    app_source = combine_sources(base, inputs.application_source)
    selection = attribute_applications(
        dialogues,
        inputs.applications
        if inputs.application_source.coverage != dto.Coverage.UNAVAILABLE
        else (),
        as_of,
        context_dialogues=inputs.dialogues,
    )
    apps = (
        selection.applications
        if inputs.application_source.coverage != dto.Coverage.UNAVAILABLE
        else ()
    )
    if selection.missing_registration_ids:
        app_source = combine_sources(
            app_source,
            SourceState(dto.Coverage.PARTIAL, "missing_application_registered_at"),
        )
    if selection.unattributed:
        app_source = combine_sources(
            app_source, SourceState(dto.Coverage.PARTIAL, "unattributed_applications")
        )
    new_visits = [d for d in dialogues if d.client_type == dto.ClientType.NEW]
    confirmed_visits = {app.dialogue_id for app in apps}
    registered = {app.external_id: app.registered_at for app in apps}
    connected = {
        event.application_id
        for event in inputs.activations
        if event.event_id
        and event.application_id in registered
        and registered[event.application_id] <= event.activated_at <= as_of
    }
    connected_source = combine_sources(app_source, inputs.activation_source)
    without = [
        d
        for d in new_visits
        if d.outcome == dto.Outcome.APPLICATION_DECLINED
        and d.id not in confirmed_visits
        and d.id not in selection.temporally_unresolved_visits
    ]
    cases = [
        LossCase(
            dto.LossKind.WITHOUT_APPLICATION,
            d.id,
            d.occurred_at,
            inputs.reasons.primary(
                d.reason_code, d.findings if d.analysis_completed else ()
            ),
            d.reason_source,
            None,
        )
        for d in without
        if app_source.coverage != dto.Coverage.UNAVAILABLE
    ]
    visits = {d.id: d for d in dialogues}
    disconnected: dict[str, DisconnectionEvent] = {}
    disconnect_source = combine_sources(
        inputs.dialogue_source, inputs.disconnection_source
    )
    for event in sorted(
        inputs.disconnections,
        key=lambda e: (
            e.event_at,
            e.event_id,
            e.subscriber_id,
            e.origin_dialogue_id,
            e.reason_code or "",
        ),
    ):
        visit = visits.get(event.origin_dialogue_id)
        if (
            event.subscriber_id.strip()
            and event.event_id
            and visit is not None
            and visit.occurred_at <= event.event_at <= as_of
            and disconnect_source.coverage != dto.Coverage.UNAVAILABLE
        ):
            disconnected.setdefault(event.subscriber_id, event)
    cases.extend(
        LossCase(
            dto.LossKind.DISCONNECTED,
            event.origin_dialogue_id,
            event.event_at,
            inputs.reasons.code(event.reason_code),
            dto.ReasonSource.BILLING,
            None,
        )
        for event in disconnected.values()
    )
    cases = [
        LossCase(
            c.kind,
            c.dialogue_id,
            c.event_at,
            c.reason_code,
            dto.ReasonSource.UNKNOWN if c.reason_code == "unknown" else c.reason_source,
            reason_quote(visits[c.dialogue_id], c.reason_code, inputs.reasons),
        )
        for c in cases
    ]
    no_app_counts = Counter(
        c.reason_code for c in cases if c.kind == dto.LossKind.WITHOUT_APPLICATION
    )
    disconnect_counts = Counter(
        c.reason_code for c in cases if c.kind == dto.LossKind.DISCONNECTED
    )
    rows = [
        dto.LossRow(
            reason_code=code,
            label=inputs.reasons.label(code),
            without_application=count_metric(no_app_counts[code], app_source),
            disconnected=count_metric(disconnect_counts[code], disconnect_source),
        )
        for code in sorted(no_app_counts.keys() | disconnect_counts.keys())
    ]
    return CommercialResult(
        sales=dto.Sales(
            submitted_dialogues=count_metric(
                sum(d.outcome == dto.Outcome.APPLICATION_CREATED for d in dialogues),
                inputs.dialogue_source,
            ),
            declined_dialogues=count_metric(
                sum(d.outcome == dto.Outcome.APPLICATION_DECLINED for d in dialogues),
                inputs.dialogue_source,
            ),
            termination_dialogues=count_metric(
                sum(d.outcome == dto.Outcome.CONTRACT_TERMINATION for d in dialogues),
                inputs.dialogue_source,
            ),
            submission_conversion=conversion(
                sum(d.outcome == dto.Outcome.APPLICATION_CREATED for d in dialogues),
                sum(
                    d.outcome
                    in {
                        dto.Outcome.APPLICATION_CREATED,
                        dto.Outcome.APPLICATION_DECLINED,
                    }
                    for d in dialogues
                ),
                inputs.dialogue_source,
            ),
            new_visits=count_metric(len(new_visits), base),
            applications=count_metric(len(apps), app_source),
            connected=count_metric(len(connected), connected_source),
            visit_to_application=conversion(
                len(confirmed_visits), len(new_visits), app_source
            ),
            application_to_connection=conversion(
                len(connected), len(apps), connected_source
            ),
            coverage=dto.SalesCoverage(
                unknown_client_type=unknown,
                unknown_outcome=sum(
                    d.outcome in {dto.Outcome.OTHER, dto.Outcome.UNDETERMINED}
                    for d in dialogues
                ),
                unattributed_applications=selection.unattributed,
                applications_without_external_id=sum(
                    d.outcome == dto.Outcome.APPLICATION_CREATED
                    and not d.external_application_id
                    and d.id not in confirmed_visits
                    for d in dialogues
                ),
            ),
        ),
        losses=dto.Losses(
            without_application=count_metric(len(without), app_source),
            disconnected=count_metric(len(disconnected), disconnect_source),
            rows=rows,
        ),
        cases=tuple(cases),
        lost_dialogue_ids=frozenset(
            c.dialogue_id for c in cases if c.kind == dto.LossKind.WITHOUT_APPLICATION
        ),
    )


def calculate_topics(
    dialogues: tuple[DialogueFacts, ...], inputs: ReportInputs
) -> dto.ExistingClientTopics:
    source = inputs.dialogue_source
    if any(d.client_type == dto.ClientType.UNKNOWN for d in dialogues):
        source = combine_sources(
            source, SourceState(dto.Coverage.PARTIAL, "unknown_client_type")
        )
    counts = Counter(
        inputs.topics.primary(d.topic_code, d.findings if d.analysis_completed else ())
        for d in dialogues
        if d.client_type == dto.ClientType.EXISTING
    )
    return dto.ExistingClientTopics(
        total=count_metric(sum(counts.values()), source),
        rows=[
            dto.TopicRow(
                topic_code=code,
                label=inputs.topics.label(code),
                count=count_metric(count, source),
            )
            for code, count in sorted(counts.items())
        ],
    )


def calculate_quality(
    observations: tuple[QualityObservation, ...],
    mapping: tuple[CriterionMapping, ...] = (),
) -> dto.Quality:
    seen: set[str] = set()
    counts: dict[tuple[str, str], list[int]] = {}
    labels: dict[tuple[str, str], str] = {}
    versions: set[str] = set()
    reviewed = 0
    unknown_rule = False
    for observation in observations:
        if observation.dialogue_id in seen:
            raise ValueError("duplicate quality dialogue ID")
        seen.add(observation.dialogue_id)
        ids = [item.id for item in observation.items]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate quality criterion in visit")
        if any(
            item.rubric_version != observation.rubric_version
            for item in observation.items
        ):
            raise ValueError("checklist item rubric does not match snapshot")
        if not observation.analysis_completed:
            continue
        met = sum(item.status == dto.ChecklistStatus.MET for item in observation.items)
        if met != observation.checklist_completed_count:
            raise ValueError("checklist_completed_count disagrees with met count")
        versions.add(observation.rubric_version)
        unknown_rule |= not observation.snapshot_rules_confirmed
        evaluated = 0
        for item in observation.items:
            key = (observation.rubric_version, item.id)
            if key in labels and labels[key] != item.label:
                raise ValueError("criterion label conflicts within rubric")
            labels[key] = item.label
            value = counts.setdefault(key, [0, 0])
            if item.status in {
                dto.ChecklistStatus.MET,
                dto.ChecklistStatus.PARTIAL,
                dto.ChecklistStatus.MISSED,
            }:
                value[0] += item.status == dto.ChecklistStatus.MET
                value[1] += 1
                evaluated += 1
        reviewed += bool(evaluated and observation.snapshot_rules_confirmed)
    translations: dict[tuple[str, str], str] = {}
    for entry in mapping:
        key = (entry.rubric_version, entry.criterion_id)
        if key in translations or not entry.canonical_id:
            raise ValueError("duplicate or empty criterion mapping")
        translations[key] = entry.canonical_id
    for version in versions:
        canonical = [
            translations[key]
            for key in counts
            if key[0] == version and key in translations
        ]
        if len(canonical) != len(set(canonical)):
            raise ValueError("mapping merges distinct criteria within a rubric")
    incompatible = len(versions) > 1 and not counts.keys() <= translations.keys()
    met = sum(value[0] for value in counts.values())
    evaluated = sum(value[1] for value in counts.values())
    reason = (
        "unknown_rubric_rule"
        if unknown_rule
        else "incompatible_rubrics"
        if incompatible
        else "zero_base"
        if not evaluated
        else None
    )
    return dto.Quality(
        met=met,
        evaluated=evaluated,
        ratio=met / evaluated if reason is None else None,
        reviewed_dialogs=reviewed,
        rubric_versions=sorted(versions),
        criteria=[
            dto.QualityCriterion(
                id=key[1],
                rubric_version=key[0],
                label=labels[key],
                met=value[0],
                evaluated=value[1],
            )
            for key, value in sorted(counts.items())
        ],
        reason_code=reason,
    )


def calculate_focus(
    dialogues: tuple[DialogueFacts, ...], lost_dialogue_ids: frozenset[str]
) -> dto.Focus | None:
    completed = [d for d in dialogues if d.analysis_completed]
    groups: dict[str, dict[str, dto.Finding | FindingSnapshot]] = defaultdict(dict)
    for dialogue in completed:
        for finding in dialogue.findings:
            if finding.kind == dto.FindingKind.MANAGER_ERROR and finding.guideline_item:
                previous = groups[finding.guideline_item].get(dialogue.id)
                if previous is None or (
                    finding.recommendation is not None
                    and previous.recommendation is None
                ):
                    groups[finding.guideline_item][dialogue.id] = finding
    if not groups:
        return None
    code = min(
        groups,
        key=lambda key: (
            -len(groups[key]),
            -len(groups[key].keys() & lost_dialogue_ids),
            key,
        ),
    )
    findings = groups[code]
    actions = [
        (dialogue_id, finding)
        for dialogue_id, finding in sorted(findings.items())
        if finding.recommendation
    ]
    if not actions:
        return None
    representative = actions[0][1]
    assert representative.recommendation is not None
    return dto.Focus(
        title=representative.title,
        action=representative.recommendation,
        affected_dialogues=len(findings),
        base_dialogues=len(completed),
        evidence=[
            dto.FocusEvidence(
                dialogue_id=dialogue_id,
                quote=(
                    dto.Evidence(
                        reply_id=finding.evidence[0].reply_id,
                        role=finding.evidence[0].role,
                        text=finding.evidence[0].text,
                    )
                    if finding.evidence
                    else None
                ),
                description=finding.description,
                verification_state=dto.VerificationState.UNVERIFIED,
            )
            for dialogue_id, finding in sorted(findings.items())
        ],
    )
