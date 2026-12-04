import pytest

from app.services.login_access import LoginAccessRules


def test_empty_rules_allow_existing_login_behavior():
    assert LoginAccessRules().allows("unknown", "existing_user")


def test_blacklist_precedes_whitelist_and_both_dimensions_must_match():
    rules = LoginAccessRules(
        ip_blacklist=("2001:db8::2",),
        ip_whitelist=("2001:db8::1", "2001:db8::2"),
        account_blacklist=("blocked",),
        account_whitelist=("ADMIN", "blocked"),
    )
    assert rules.allows("2001:0db8::1", "Admin")
    assert not rules.allows("2001:db8::1", "someone_else")
    assert not rules.allows("2001:db8::2", "admin")
    assert not rules.allows("2001:db8::1", "Blocked")
    assert not rules.allows("unknown", "admin")


def test_normalizes_entries_and_rejects_invalid_rules():
    rules = LoginAccessRules(ip_blacklist=(" ::ffff:192.0.2.10 ", "192.0.2.10"))
    assert rules.ip_blacklist == ("192.0.2.10",)
    assert not rules.allows("192.0.2.10", "user_1")
    with pytest.raises(ValueError, match="IP"):
        LoginAccessRules(ip_whitelist=("192.0.2.0/24",))
    with pytest.raises(ValueError, match="账号"):
        LoginAccessRules(account_blacklist=("含无效字符",))
