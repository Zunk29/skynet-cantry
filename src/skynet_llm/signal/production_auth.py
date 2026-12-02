"""Individual production credentials and revocable database-backed sessions."""

import hashlib
import hmac
import os
import re
from datetime import datetime, timedelta
from secrets import token_bytes, token_urlsafe
from uuid import uuid4

from . import dto
from .catalog import Account
from .errors import AppError, forbidden, not_found

MANAGER_LOGIN = re.compile(r"manager-([1-9][0-9]{0,18})", re.ASCII)
FAILURE_WINDOW = timedelta(minutes=15)
LOGIN_LIMIT = 5
ADDRESS_LIMIT = 30


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def password_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8", "surrogatepass"),
        bytes.fromhex(salt),
        600_000,
    ).hex()


def unauthorized(message="Требуется вход"):
    return AppError(401, dto.ErrorCode.UNAUTHENTICATED, message)


class ProductionAuth:
    def __init__(self, repository, clock):
        self.repository = repository
        self.clock = clock
        login = os.getenv("SIGNAL_ADMIN_LOGIN", "supervisor").strip()
        password = os.environ["SIGNAL_ADMIN_PASSWORD"]
        if (
            not login
            or len(login) > 128
            or MANAGER_LOGIN.fullmatch(login)
            or not password
        ):
            raise ValueError(
                "Configure a non-empty Signal supervisor login and password"
            )
        self.admin = Account(
            id=login,
            name="Руководитель",
            role=dto.Role.SUPERVISOR,
            allowed_location_ids=None,
        )
        self._admin = self._credential(password)

    @staticmethod
    def _me(account):
        return dto.Me(
            account_id=account.id,
            name=account.name,
            role=account.role,
            manager_id=account.manager_id,
            source="production",
        )

    def me(self, token: str | None) -> dto.Me:
        return self._me(self.resolve(token))

    @staticmethod
    def _credential(password):
        salt = token_bytes(16).hex()
        return {
            "version": uuid4().hex,
            "salt": salt,
            "hash": password_hash(password, salt),
        }

    def _account(self, login):
        if login == self.admin.id:
            return self.admin, self._admin
        match = MANAGER_LOGIN.fullmatch(login)
        manager = self.repository.snapshot().managers.get(match[1]) if match else None
        if manager is None or not manager.is_active:
            return None, None
        credential = self.repository.state("credential:" + manager.id)
        if not credential:
            return None, None
        return (
            Account(
                id=login,
                name=manager.name,
                role=dto.Role.MANAGER,
                manager_id=manager.id,
            ),
            credential,
        )

    def _attempt_count(self, key, now):
        previous = self.repository.state(key)
        if previous and datetime.fromisoformat(previous["expires"]) > now:
            return previous
        return {"count": 0, "expires": (now + FAILURE_WINDOW).isoformat()}

    def create(self, account_id, password=None, *, address="unknown"):
        login = account_id.strip()
        now = self.clock.now()
        ip_key = "login-address:" + digest(address)
        login_key = "login-account:" + digest(login)
        with self.repository.atomic():
            ip = self._attempt_count(ip_key, now)
            attempts = self._attempt_count(login_key, now)
            if ip["count"] >= ADDRESS_LIMIT or attempts["count"] >= LOGIN_LIMIT:
                raise AppError(
                    429, dto.ErrorCode.RATE_LIMITED, "Слишком много попыток входа"
                )
            account, credential = self._account(login)
            reference = credential or self._admin
            verified = hmac.compare_digest(
                password_hash(password or "", reference["salt"]), reference["hash"]
            )
            if account is not None and verified:
                token = token_urlsafe(32)
                state = {
                    "account_id": account.id,
                    "role": account.role.value,
                    "expires": (now + timedelta(hours=12)).isoformat(),
                }
                if account.role == dto.Role.MANAGER:
                    state["credential_version"] = reference["version"]
                self.repository.set_state("session:" + digest(token), state)
                self.repository.set_state(login_key, {})
                return token, self._me(account)
            for key, bucket in ((ip_key, ip), (login_key, attempts)):
                self.repository.set_state(key, {**bucket, "count": bucket["count"] + 1})
        raise unauthorized("Неверная учётная запись или пароль")

    def resolve(self, token):
        if not token:
            raise unauthorized()
        with self.repository.atomic():
            state = self.repository.state("session:" + digest(token), {})
            if (
                not state.get("role")
                or datetime.fromisoformat(state["expires"]) <= self.clock.now()
            ):
                raise unauthorized()
            account, credential = self._account(state["account_id"])
            if (
                account is None
                or account.role != state["role"]
                or (
                    account.role == dto.Role.MANAGER
                    and state.get("credential_version") != credential["version"]
                )
            ):
                raise unauthorized()
            return account

    def revoke(self, token):
        if token:
            self.repository.set_state("session:" + digest(token), {})

    def _manage(self, actor, manager_id):
        if not actor.global_supervisor:
            raise forbidden()
        manager = self.repository.snapshot().managers.get(manager_id)
        if manager is None:
            raise not_found()
        return manager

    def _audit(self, actor, manager_id, action):
        self.repository.set_state(
            "credential-audit:" + uuid4().hex,
            {
                "actor": actor.id,
                "manager_id": manager_id,
                "action": action,
                "at": self.clock.now().isoformat(),
            },
        )

    def issue(self, actor, manager_id):
        with self.repository.atomic():
            manager = self._manage(actor, manager_id)
            if not manager.is_active:
                raise AppError(409, dto.ErrorCode.CONFLICT, "Менеджер неактивен")
            password = token_urlsafe(18)
            login = f"manager-{manager_id}"
            key = "credential:" + manager_id
            action = (
                "password_reset" if self.repository.state(key) else "password_issued"
            )
            self.repository.set_state(key, self._credential(password))
            self.repository.set_state("login-account:" + digest(login), {})
            self._audit(actor, manager_id, action)
        return dto.IssuedPassword(login=login, password=password)

    def deactivate(self, actor, manager_id):
        with self.repository.atomic():
            manager = self._manage(actor, manager_id)
            if manager.is_active:
                self.repository.update_manager(
                    manager.model_copy(update={"is_active": False})
                )
                self.repository.set_state("credential:" + manager_id, {})
                self._audit(actor, manager_id, "deactivated")
        return dto.Manager(id=manager.id, name=manager.name, is_active=False)
