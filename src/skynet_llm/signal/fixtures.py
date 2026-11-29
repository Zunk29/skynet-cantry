"""Reproducible teaching-only data. Restart reconstructs this dataset."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from ..viewer import load_examples
from . import dto
from .catalog import (
    Account,
    AssignmentRecord,
    DemoCatalog,
    DispatchRecord,
    Membership,
    TeamRecord,
)
from .domain import DialogueRecord, LocationRecord, ManagerRecord, WorkSessionRecord
from .ports import (
    ActivationEvent,
    ApplicationEvent,
    CommercialSources,
    DialogueAttributes,
    DisconnectionEvent,
    Source,
)
from .storage import MemoryRepository

RED_EXAMPLE_KEY = "long_dialog_100"
CURRENT_DISPATCH_ID = "dispatch-1-2026-11-29"
CURRENT_SESSION_IDS = ("101", "102")
PREVIOUS_SESSION_IDS = ("91", "92")
FIRST_SESSION_IDS = ("103", "104")


def bundled_red_dialogue() -> tuple[str, tuple[dto.Reply, ...]]:
    example = next(e for e in load_examples() if e["id"] == RED_EXAMPLE_KEY)
    replies = tuple(
        dto.Reply(**r) for r in example["payload"]["result"]["transcript"]["replies"]
    )
    roles = {"manager": "МЕНЕДЖЕР", "visitor": "ПОСЕТИТЕЛЬ", "unknown": "НЕИЗВЕСТНО"}
    transcript = (
        "\n".join(f"{r.id} | {roles[r.role]} | {r.text}" for r in replies) + "\n"
    )
    return transcript, replies


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def create_demo_repository() -> MemoryRepository:
    repository = MemoryRepository()
    for index, name in enumerate(("Озёрки", "Сосны", "Рощино", "Озёрки"), 1):
        repository.insert(LocationRecord(id=str(index), settlement=name))
    for index in range(1, 25):
        repository.insert(
            ManagerRecord(
                id=str(index),
                name=f"Учебный менеджер {index}",
                external_id=f"demo-manager-{index}",
                is_active=index != 24,
            )
        )
    sessions = [
        WorkSessionRecord(
            id="101",
            manager_id="1",
            location_id="1",
            mobile_office_id="office-1",
            started_at=_at(29, 7),
        ),
        WorkSessionRecord(
            id="102",
            manager_id="2",
            location_id="1",
            mobile_office_id="office-1",
            started_at=_at(29, 7),
        ),
        WorkSessionRecord(
            id="103",
            manager_id="3",
            location_id="2",
            mobile_office_id="office-2",
            started_at=_at(29, 8),
        ),
        WorkSessionRecord(
            id="104",
            manager_id="4",
            location_id="2",
            mobile_office_id="office-2",
            started_at=_at(29, 8),
        ),
        WorkSessionRecord(
            id="91",
            manager_id="1",
            location_id="1",
            mobile_office_id="office-1",
            started_at=_at(28, 7),
            ended_at=_at(28, 9),
        ),
        WorkSessionRecord(
            id="92",
            manager_id="1",
            location_id="2",
            mobile_office_id="office-2",
            started_at=_at(28, 10),
            ended_at=_at(28, 12),
        ),
        WorkSessionRecord(
            id="124",
            manager_id="24",
            location_id="3",
            mobile_office_id="office-3",
            started_at=_at(27, 7),
            ended_at=_at(27, 9),
        ),
    ]
    for session in sessions:
        repository.insert(session)
    transcript, red_replies = bundled_red_dialogue()
    for index in range(1, 23):
        green = index <= 3
        existing = index > 20
        replies = red_replies
        text = transcript
        if green:
            replies = (
                dto.Reply(
                    id="R001",
                    role=dto.ReplyRole.VISITOR,
                    text="Хочу подключить учебный дом.",
                ),
                dto.Reply(
                    id="R002",
                    role=dto.ReplyRole.MANAGER,
                    text="Учебная заявка зарегистрирована. Подтверждение отправлено.",
                ),
            )
            text = (
                "R001 | ПОСЕТИТЕЛЬ | Хочу подключить учебный дом.\n"
                "R002 | МЕНЕДЖЕР | Учебная заявка зарегистрирована. "
                "Подтверждение отправлено.\n"
            )
        occurred = _at(29, 8) + timedelta(minutes=index)
        repository.insert(
            DialogueRecord(
                id=str(index),
                work_session_id="101" if index % 2 else "102",
                source_message_id=f"demo:current:{index}",
                occurred_at=occurred,
                received_at=occurred + timedelta(seconds=1),
                category=dto.Category.GREEN if green else dto.Category.RED,
                outcome=(
                    dto.Outcome.APPLICATION_CREATED
                    if green
                    else dto.Outcome.CONTRACT_TERMINATION
                    if existing
                    else dto.Outcome.APPLICATION_DECLINED
                ),
                external_application_id=f"demo-application-{index}" if green else None,
                transcript=text,
                replies=replies,
            )
        )
    for dialogue_id, session_id, occurred in (
        ("91", "91", _at(28, 8)),
        ("92", "92", _at(28, 11)),
    ):
        repository.insert(
            DialogueRecord(
                id=dialogue_id,
                work_session_id=session_id,
                source_message_id=f"demo:history:{dialogue_id}",
                occurred_at=occurred,
                received_at=occurred,
                category=dto.Category.RED,
                outcome=dto.Outcome.APPLICATION_DECLINED,
                transcript=transcript,
                replies=red_replies,
            )
        )
    return repository


def create_demo_catalog(repository: MemoryRepository | None = None) -> DemoCatalog:
    repository = repository if repository is not None else create_demo_repository()
    teams = [TeamRecord(id=f"team-{i}", name=f"Команда {i}") for i in range(1, 7)]
    memberships = [
        Membership(
            team_id=f"team-{(i - 1) // 4 + 1}",
            manager_id=str(i),
            valid_from=date(2026, 1, 1),
        )
        for i in range(1, 25)
    ]
    dispatches: list[DispatchRecord] = []
    assignments: list[AssignmentRecord] = []

    def add(
        key: str,
        team: int,
        location: int,
        day: int,
        managers: tuple[int, int],
        session_ids: tuple[tuple[str, ...], tuple[str, ...]] = ((), ()),
    ) -> None:
        dispatches.append(
            DispatchRecord(
                id=key,
                team_id=f"team-{team}",
                location_id=str(location),
                mobile_office_id=f"office-{location}",
                work_date=date(2026, 11, day),
            )
        )
        for manager_id, ids in zip(managers, session_ids, strict=True):
            assignments.append(
                AssignmentRecord(
                    id=f"{key}-manager-{manager_id}",
                    dispatch_id=key,
                    manager_id=str(manager_id),
                    work_session_ids=ids,
                )
            )

    add(CURRENT_DISPATCH_ID, 1, 1, 29, (1, 2), (("101",), ("102",)))
    add("dispatch-1-first", 1, 2, 29, (3, 4), (("103",), ("104",)))
    add("dispatch-1-2026-11-28-a", 1, 1, 28, (1, 2), (("91",), ()))
    add("dispatch-1-2026-11-28-b", 1, 2, 28, (1, 2), (("92",), ()))
    for team in range(2, 7):
        first = (team - 1) * 4 + 1
        add(
            f"dispatch-{team}-2026-11-29",
            team,
            (team - 1) % 4 + 1,
            29,
            (first, first + 1),
        )
    add("dispatch-6-inactive", 6, 3, 27, (23, 24), ((), ("124",)))
    add("dispatch-6-inactive-today", 6, 4, 29, (23, 24))
    catalog = DemoCatalog(
        repository,
        teams=teams,
        memberships=memberships,
        dispatches=dispatches,
        assignments=assignments,
        mobile_offices={f"office-{i}": f"Мобильный офис {i}" for i in range(1, 5)},
    )
    catalog.validate(repository.snapshot(), demo_shape=True)
    return catalog


def create_demo_accounts() -> tuple[Account, ...]:
    return (
        Account(
            id="supervisor",
            name="Учебный руководитель",
            role=dto.Role.SUPERVISOR,
            allowed_location_ids=None,
        ),
        Account(
            id="supervisor-limited",
            name="Руководитель Озёрки",
            role=dto.Role.SUPERVISOR,
            allowed_location_ids=("1",),
        ),
        *(
            Account(
                id=f"manager-{i}",
                name=f"Учебный менеджер {i}",
                role=dto.Role.MANAGER,
                manager_id=str(i),
            )
            for i in range(1, 25)
        ),
    )


def create_demo_sources(repository: MemoryRepository) -> CommercialSources:
    snapshot = repository.snapshot()
    attributes = tuple(
        DialogueAttributes(
            dialogue_id=d.id,
            client_type=dto.ClientType.EXISTING
            if d.id in {"21", "22"}
            else dto.ClientType.NEW,
            reason_code="price" if 4 <= int(d.id) <= 13 else "unknown",
            topic_code="termination_request" if d.id in {"21", "22"} else "unknown",
        )
        for d in snapshot.dialogues.values()
    )
    sources = CommercialSources(
        attributes=Source(attributes),
        applications=Source(
            tuple(
                ApplicationEvent(
                    external_application_id=f"demo-application-{i}",
                    origin_dialogue_id=str(i),
                    registered_at=_at(29, 9, i),
                )
                for i in range(1, 4)
            )
        ),
        activations=Source(
            tuple(
                ActivationEvent(
                    external_application_id=f"demo-application-{i}",
                    activated_at=_at(29, 10, i),
                )
                for i in range(1, 3)
            )
        ),
        disconnections=Source(
            (
                DisconnectionEvent(
                    subscriber_id="demo-subscriber-1",
                    origin_dialogue_id="21",
                    disconnected_at=_at(29, 11),
                ),
            )
        ),
    )
    sources.validate(snapshot)
    return sources


@dataclass(frozen=True)
class DemoData:
    repository: MemoryRepository
    catalog: DemoCatalog
    sources: CommercialSources
    accounts: tuple[Account, ...]


def create_demo_data() -> DemoData:
    repository = create_demo_repository()
    return DemoData(
        repository,
        create_demo_catalog(repository),
        create_demo_sources(repository),
        create_demo_accounts(),
    )
