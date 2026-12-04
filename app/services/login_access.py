"""Normalized account and IP rules for issuing new platform sessions."""

from dataclasses import dataclass, fields
from ipaddress import IPv6Address, ip_address
import re

MAX_RULES_PER_LIST = 100
_USERNAME_KEY = re.compile(r"^[A-Za-z0-9_]{3,32}$")


def normalize_username(username: object) -> str:
    if not isinstance(username, str) or not _USERNAME_KEY.fullmatch(username.strip()):
        raise ValueError("invalid username")
    return username.strip().lower()


def _normalize_ip(value: str) -> str:
    if "%" in value:
        raise ValueError("invalid IP address")
    address = ip_address(value.strip())
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


@dataclass(frozen=True)
class LoginAccessRules:
    ip_blacklist: tuple[str, ...] = ()
    ip_whitelist: tuple[str, ...] = ()
    account_blacklist: tuple[str, ...] = ()
    account_whitelist: tuple[str, ...] = ()

    def __post_init__(self):
        for field in fields(self):
            values = getattr(self, field.name)
            is_ip = field.name.startswith("ip_")
            normalize = _normalize_ip if is_ip else normalize_username
            kind = "IP 地址" if is_ip else "账号"
            if not isinstance(values, (list, tuple)) or len(values) > MAX_RULES_PER_LIST:
                raise ValueError(f"每份{kind}名单最多 {MAX_RULES_PER_LIST} 条")
            if any(not isinstance(value, str) or len(value) > 64 for value in values):
                raise ValueError(f"名单含无效{kind}")
            try:
                normalized = tuple(dict.fromkeys(normalize(value) for value in values))
            except ValueError:
                raise ValueError(f"名单含无效{kind}") from None
            object.__setattr__(self, field.name, normalized)

    def allows(self, ip: str, username: str) -> bool:
        try:
            ip_key = _normalize_ip(ip)
        except ValueError:
            ip_key = None
        try:
            account_key = normalize_username(username)
        except ValueError:
            account_key = None
        return (
            ip_key not in self.ip_blacklist
            and account_key not in self.account_blacklist
            and (not self.ip_whitelist or ip_key in self.ip_whitelist)
            and (not self.account_whitelist or account_key in self.account_whitelist)
        )


EMPTY_LOGIN_ACCESS_RULES = LoginAccessRules()
