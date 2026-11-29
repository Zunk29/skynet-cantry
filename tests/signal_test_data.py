"""Additional identities for authorization tests."""

from dataclasses import replace

from skynet_llm.signal import dto
from skynet_llm.signal.catalog import Account
from skynet_llm.signal.fixtures import DemoData, create_demo_data


def create_access_test_data(*manager_ids: int) -> DemoData:
    data = create_demo_data()
    limited = Account(
        id="supervisor-limited",
        name="Руководитель Озёрки",
        role=dto.Role.SUPERVISOR,
        allowed_location_ids=("1",),
    )
    managers = tuple(
        Account(
            id=f"manager-{identifier}",
            name=f"Учебный менеджер {identifier}",
            role=dto.Role.MANAGER,
            manager_id=str(identifier),
        )
        for identifier in manager_ids
    )
    return replace(data, accounts=(*data.accounts, limited, *managers))
