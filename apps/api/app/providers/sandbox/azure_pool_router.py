from typing import Any

from .azure_container_apps import AzureContainerAppsSessionProvider
from .provider import SandboxProvider


class AzureSessionPoolRouter(SandboxProvider):
    """Keep offline agents on an immutable no-egress pool."""

    def __init__(
        self,
        primary: AzureContainerAppsSessionProvider,
        offline: AzureContainerAppsSessionProvider,
    ) -> None:
        self.primary = primary
        self.offline = offline
        self._sessions: dict[str, AzureContainerAppsSessionProvider] = {}

    async def readiness(self) -> dict[str, Any]:
        primary = await self.primary.readiness()
        offline = await self.offline.readiness()
        return {
            **primary,
            "ready": primary["ready"] and offline["ready"],
            "pools": [primary, offline],
        }

    async def create(self, project: dict[str, Any]) -> dict[str, Any]:
        network = project.get("network_mode") or self.primary.network_mode
        provider = self.offline if network == "none" else self.primary
        created = await provider.create(project)
        self._sessions[str(created["container_id"])] = provider
        return created

    def _provider(self, session_id: str) -> AzureContainerAppsSessionProvider:
        provider = self._sessions.get(session_id)
        if provider is None:
            raise RuntimeError(f"Unknown Azure Container Apps session: {session_id}")
        return provider

    async def execute(self, session_id: str, command: str) -> dict[str, Any]:
        return await self._provider(session_id).execute(session_id, command)

    async def execute_args(
        self,
        session_id: str,
        arguments: list[str],
        *,
        network_access: bool = False,
    ) -> dict[str, Any]:
        return await self._provider(session_id).execute_args(
            session_id, arguments, network_access=network_access
        )

    async def kill(self, session_id: str) -> None:
        provider = self._sessions.pop(session_id, None)
        if provider is not None:
            await provider.kill(session_id)
