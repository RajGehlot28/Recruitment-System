from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.interfaces import PasswordHasher
from app.core.tenancy import Role
from app.db.models import Organization, OrganizationSettings, User, UserRole


async def seed_default_organization_and_admin(
    session: AsyncSession,
    *,
    settings: Settings,
    hasher: PasswordHasher,
) -> Organization:
    """
    Idempotently seed the single active organization, default branding settings,
    and initial Admin account (admin@mail.com / admin@123 in dev).
    """
    res = await session.execute(
        select(Organization).where(Organization.slug == settings.default_org_slug)
    )
    org = res.scalar_one_or_none()
    if org is None:
        org = Organization(
            slug=settings.default_org_slug,
            name=settings.default_org_name,
            is_active=True,
        )
        session.add(org)
        await session.flush()

    settings_res = await session.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == org.id)
    )
    if settings_res.scalar_one_or_none() is None:
        session.add(
            OrganizationSettings(
                organization_id=org.id,
                branding={
                    "company_name": settings.default_org_name,
                    "tagline": (
                        "Build your career with a transparent, AI-assisted hiring experience."
                    ),
                    "primary_color": "#0F766E",
                    "accent_color": "#0284C7",
                    "logo_text": "HF",
                },
                templates={
                    "consent_future_recruitment_text": (
                        "I explicitly consent to my profile and resume being retained for "
                        "future recruitment opportunities at this organization."
                    )
                },
                integration_credentials={},
                retention_policy={"default_retention_days": 365},
                llm_config={"provider": settings.llm_provider, "model": settings.gemini_chat_model},
            )
        )

    admin_email = settings.seed_admin_email.strip().lower()
    user_res = await session.execute(
        select(User).where(
            User.organization_id == org.id,
            User.email == admin_email,
        )
    )
    admin_user = user_res.scalar_one_or_none()
    if admin_user is None:
        admin_user = User(
            organization_id=org.id,
            email=admin_email,
            password_hash=hasher.hash(settings.seed_admin_password),
            full_name=settings.seed_admin_name,
            is_active=True,
        )
        session.add(admin_user)
        await session.flush()

    role_res = await session.execute(
        select(UserRole).where(
            UserRole.organization_id == org.id,
            UserRole.user_id == admin_user.id,
            UserRole.role == Role.ADMIN.value,
        )
    )
    if role_res.scalar_one_or_none() is None:
        session.add(
            UserRole(
                organization_id=org.id,
                user_id=admin_user.id,
                role=Role.ADMIN.value,
            )
        )

    await session.flush()
    return org
