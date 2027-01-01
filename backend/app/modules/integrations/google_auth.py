"""Access tokens for a Google service account."""

import asyncio


class IntegrationError(RuntimeError):
    """An outside service could not complete a request."""


async def google_token(service_account_file: str, scope: str) -> str:
    def fetch() -> str:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        credentials = service_account.Credentials.from_service_account_file(
            service_account_file, scopes=[scope]
        )
        credentials.refresh(Request())
        return credentials.token

    try:
        return await asyncio.to_thread(fetch)
    except Exception as exc:  # file, key and network errors all mean "not connected"
        raise IntegrationError(f"Google sign-in failed: {type(exc).__name__}") from exc
