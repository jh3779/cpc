from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server_guard.org_read_guard import ReadBinding, read_once


@pytest.mark.parametrize("fault", ["membership", "connection", "inactive", "region", "template", "expired",
                                   "role", "revoked_during_call", "ok"])
def test_bound_read(fault):
    account = SimpleNamespace(org_ref="o", account_id="fake", template_version="v", read_role_arn="read")
    binding = ReadBinding("who", "o", 1, 1, account, frozenset({"allowed"}), "v")
    active = {"membership": replace(binding, membership_version=2),
              "connection": replace(binding, connection_version=2), "inactive": None}.get(fault, binding)
    current = Mock(side_effect=[active, None if fault == "revoked_during_call" else binding, binding])
    now = datetime.now(timezone.utc)
    issue = Mock(return_value=SimpleNamespace(expires_at=now if fault == "expired" else now + timedelta(minutes=1),
                 role_arn="other" if fault == "role" else "read", region="allowed"))
    use = Mock(return_value="read ok")

    def run():
        return read_once(replace(binding, template="old") if fault == "template" else binding,
                         region="outside" if fault == "region" else "allowed", resolve=current,
                         assume_read=issue, consume=use, now=lambda: now)

    if fault == "ok":
        assert run() == "read ok"
    else:
        with pytest.raises(PermissionError):
            run()
    assert issue.call_count == int(fault in {"expired", "role", "revoked_during_call", "ok"})
    assert use.call_count == int(fault == "ok")
