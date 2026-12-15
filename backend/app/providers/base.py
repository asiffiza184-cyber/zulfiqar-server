from abc import ABC, abstractmethod
from typing import Any


class ProviderError(RuntimeError):
    pass


class SyncProvider(ABC):
    name: str

    @property
    @abstractmethod
    def configured(self) -> bool: ...

    @abstractmethod
    async def test_connection(self) -> None: ...

    @abstractmethod
    async def write_change(self, change: dict[str, Any]) -> None: ...

    async def close(self) -> None:
        return None
