import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.interfaces import PasswordHasher
from app.core.security import create_jwt_token
from app.core.tenancy import INTERNAL_ROLES, Role, TenantScope, UserContext
from app.db.models import Candidate, CandidateAccount, User
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService


class AuthService:
    """Authentication service separating internal HR/Admin/Interviewer and Candidate accounts."""

    def __init__(
        self,
        session: AsyncSession,
        scope: TenantScope,
        hasher: PasswordHasher,
        settings: Settings,
    ) -> None:
        self._session = session
        self._scope = scope
        self._hasher = hasher
        self._settings = settings
        self._user_repo = TenantScopedRepository(session, scope, User)
        self._cand_acct_repo = TenantScopedRepository(session, scope, CandidateAccount)
        self._cand_repo = TenantScopedRepository(session, scope, Candidate)
        self._audit = AuditService(session, scope)

    async def authenticate_internal(
        self, *, email: str, password: str
    ) -> tuple[UserContext, str, str] | None:
        normalized = email.strip().lower()
        stmt = select(User).where(
            User.organization_id == self._scope.organization_id,
            User.email == normalized,
            User.is_active.is_(True),
        )
        res = await self._session.execute(stmt)
        user = res.scalar_one_or_none()
        if user is None or not await asyncio.to_thread(
            self._hasher.verify, password, user.password_hash
        ):
            return None

        roles = frozenset(
            Role(r.role) for r in user.roles if r.role in {x.value for x in INTERNAL_ROLES}
        )
        ctx = UserContext(
            user_id=user.id,
            organization_id=user.organization_id,
            organization_slug=self._scope.organization_slug,
            account_type="internal",
            email=user.email,
            full_name=user.full_name,
            roles=roles,
        )
        access = create_jwt_token(
            subject=user.id,
            organization_id=user.organization_id,
            account_type="internal",
            token_kind="access",
            settings=self._settings,
        )
        refresh = create_jwt_token(
            subject=user.id,
            organization_id=user.organization_id,
            account_type="internal",
            token_kind="refresh",
            settings=self._settings,
        )
        await self._audit.log(
            actor_type="internal",
            actor_id=user.id,
            action="auth.internal_login",
            resource_type="user",
            resource_id=str(user.id),
        )
        return ctx, access, refresh

    async def register_candidate(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        phone: str | None,
        location: str | None,
    ) -> tuple[UserContext, str, str]:
        normalized = email.strip().lower()
        existing = await self._session.execute(
            select(CandidateAccount).where(
                CandidateAccount.organization_id == self._scope.organization_id,
                CandidateAccount.email == normalized,
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ValueError("An account with this email already exists")

        account = CandidateAccount(
            email=normalized,
            password_hash=await asyncio.to_thread(self._hasher.hash, password),
            full_name=full_name.strip(),
            phone=phone,
            location=location,
            is_active=True,
        )
        self._cand_acct_repo.add_scoped(account)
        await self._session.flush()

        # Link or create Candidate profile record in the same org
        cand_res = await self._session.execute(
            select(Candidate).where(
                Candidate.organization_id == self._scope.organization_id,
                Candidate.email == normalized,
            )
        )
        candidate = cand_res.scalar_one_or_none()
        if candidate is None:
            candidate = Candidate(
                account_id=account.id,
                email=normalized,
                full_name=account.full_name,
                phone=phone,
                location=location,
                parsed_profile={},
            )
            self._cand_repo.add_scoped(candidate)
        else:
            candidate.account_id = account.id
            candidate.full_name = account.full_name

        await self._session.flush()

        ctx = UserContext(
            user_id=account.id,
            organization_id=account.organization_id,
            organization_slug=self._scope.organization_slug,
            account_type="candidate",
            email=account.email,
            full_name=account.full_name,
            roles=frozenset({Role.CANDIDATE}),
        )
        access = create_jwt_token(
            subject=account.id,
            organization_id=account.organization_id,
            account_type="candidate",
            token_kind="access",
            settings=self._settings,
        )
        refresh = create_jwt_token(
            subject=account.id,
            organization_id=account.organization_id,
            account_type="candidate",
            token_kind="refresh",
            settings=self._settings,
        )
        await self._audit.log(
            actor_type="candidate",
            actor_id=account.id,
            action="auth.candidate_register",
            resource_type="candidate_account",
            resource_id=str(account.id),
        )
        return ctx, access, refresh

    async def authenticate_candidate(
        self, *, email: str, password: str
    ) -> tuple[UserContext, str, str] | None:
        normalized = email.strip().lower()
        res = await self._session.execute(
            select(CandidateAccount).where(
                CandidateAccount.organization_id == self._scope.organization_id,
                CandidateAccount.email == normalized,
                CandidateAccount.is_active.is_(True),
            )
        )
        account = res.scalar_one_or_none()
        if account is None or not await asyncio.to_thread(
            self._hasher.verify, password, account.password_hash
        ):
            return None

        ctx = UserContext(
            user_id=account.id,
            organization_id=account.organization_id,
            organization_slug=self._scope.organization_slug,
            account_type="candidate",
            email=account.email,
            full_name=account.full_name,
            roles=frozenset({Role.CANDIDATE}),
        )
        access = create_jwt_token(
            subject=account.id,
            organization_id=account.organization_id,
            account_type="candidate",
            token_kind="access",
            settings=self._settings,
        )
        refresh = create_jwt_token(
            subject=account.id,
            organization_id=account.organization_id,
            account_type="candidate",
            token_kind="refresh",
            settings=self._settings,
        )
        await self._audit.log(
            actor_type="candidate",
            actor_id=account.id,
            action="auth.candidate_login",
            resource_type="candidate_account",
            resource_id=str(account.id),
        )
        return ctx, access, refresh
