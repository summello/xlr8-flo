from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from flo.kernel.tenancy.context import Scope
from flo.modules.identity.models import ScopeType
from flo.modules.identity.service import register_business_unit_scope


@pytest.mark.parametrize("parent_unit_id", [None, uuid4()])
def test_business_unit_wrapper_registers_under_its_parent_in_existing_transaction(
    parent_unit_id: UUID | None,
) -> None:
    scope = Scope(uuid4())
    unit_id = uuid4()
    parent = (
        (ScopeType.ORG, scope.org_id) if parent_unit_id is None else (ScopeType.BU, parent_unit_id)
    )
    with patch("flo.modules.identity.service.RoleRepository") as repository:
        connection = repository.return_value
        register_business_unit_scope(connection, scope, unit_id, parent_unit_id)
        repository.assert_called_once_with(connection, scope)
        repository.return_value.register_scope.assert_called_once_with(
            ScopeType.BU, unit_id, *parent, roll_down=True
        )
        connection.transaction.assert_not_called()
