from abc import ABC, abstractmethod
from uuid import UUID


class StorageProvider(ABC):
    """Abstract object storage interface enforcing organization-prefixed keys."""

    @staticmethod
    def scoped_key(organization_id: UUID, relative_path: str) -> str:
        cleaned = relative_path.lstrip("/").replace("..", "")
        return f"orgs/{organization_id}/{cleaned}"

    @abstractmethod
    async def put_object(
        self,
        *,
        organization_id: UUID,
        relative_path: str,
        data: bytes,
        content_type: str,
    ) -> str:
        """Store bytes under an org-scoped key and return the full storage key."""

    @abstractmethod
    async def get_object(self, *, organization_id: UUID, storage_key: str) -> bytes:
        """Retrieve bytes after validating organization prefix ownership."""

    @abstractmethod
    async def delete_object(self, *, organization_id: UUID, storage_key: str) -> None:
        """Delete an object after validating organization prefix ownership."""


class CacheProvider(ABC):
    """Abstract cache interface with automatic organization namespace prefixing."""

    @staticmethod
    def scoped_key(organization_id: UUID, key: str) -> str:
        return f"org:{organization_id}:{key}"

    @abstractmethod
    async def get(self, *, organization_id: UUID, key: str) -> str | None:
        """Fetch cached string value for an organization."""

    @abstractmethod
    async def set(
        self,
        *,
        organization_id: UUID,
        key: str,
        value: str,
        ttl_seconds: int = 300,
    ) -> None:
        """Store a cached string value with TTL."""

    @abstractmethod
    async def delete(self, *, organization_id: UUID, key: str) -> None:
        """Invalidate a cached key."""


class PasswordHasher(ABC):
    """Abstract password hashing service."""

    @abstractmethod
    def hash(self, plain_password: str) -> str:
        """Hash a plaintext password."""

    @abstractmethod
    def verify(self, plain_password: str, hashed_password: str) -> bool:
        """Verify plaintext password against stored hash."""


class DocumentParser(ABC):
    """Abstract document text extractor for untrusted uploaded resumes."""

    @abstractmethod
    def supports(self, mime_type: str, filename: str) -> bool:
        """Return True if this parser handles the given file type."""

    @abstractmethod
    def extract_text(self, data: bytes) -> str:
        """Extract plain text from raw document bytes."""
