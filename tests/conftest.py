"""What the tests of n8n need."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from pytest_homeassistant_app import App, Client

LOGIN = {"email": "me@example.com", "password": "Secret123"}


@dataclass
class Credential:
    """One of the credentials that the app makes."""

    type: str
    id: str


HOME_ASSISTANT = Credential("homeAssistantApi", "HomeAssistantApp")
MQTT = Credential("mqtt", "HomeAssistantMqtt")
MARIADB = Credential("mySql", "HomeAssistantMariaDb")


class N8n:
    """What a user does in n8n, with its own API."""

    def __init__(self, app: App, client: Client) -> None:
        """Use n8n in a browser of its own."""
        self.app = app
        self.client = client.new_session()

    async def request(self, method: str, path: str, **data: Any) -> Any:
        """Ask n8n something that has to work."""
        response = await self.client.request(
            method, f"/rest/{path}", json=data if method != "GET" else None
        )
        assert response.ok, response.text
        return response.json()["data"]

    async def wait_until_ready(self) -> None:
        """Wait a moment longer than the app, as n8n first says it's starting up."""
        async with asyncio.timeout(60):
            while not (await self.client.get("/healthz/readiness")).ok:
                await asyncio.sleep(0.2)

    async def restart(self) -> None:
        """Restart the app. The user stays logged in."""
        await self.app.restart()
        await self.wait_until_ready()

    async def sign_up(self) -> None:
        """Make the account of the owner, which n8n asks for the first time."""
        await self.wait_until_ready()
        await self.request(
            "POST", "owner/setup", **LOGIN, firstName="Me", lastName="Me"
        )

    async def add_workflow(
        self, name: str, credential: Credential | None = None, **parameters: Any
    ) -> str:
        """Add a workflow with one node and turn it on, and return its webhook."""
        kind, _, version = name.partition("@")
        path = f"test-{uuid4()}"
        node: dict[str, Any] = {"position": [0, 0], "parameters": parameters}
        if credential:
            node["credentials"] = {credential.type: {"id": credential.id, "name": ""}}
        webhook = {"httpMethod": "POST", "path": path, "responseMode": "lastNode"}
        workflow = await self.request(
            "POST",
            "workflows",
            name=path,
            nodes=[
                {
                    "id": str(uuid4()),
                    "name": "Start",
                    "type": "n8n-nodes-base.webhook",
                    "typeVersion": 2,
                    "webhookId": str(uuid4()),
                    "position": [0, 0],
                    "parameters": webhook,
                },
                {
                    "id": str(uuid4()),
                    "name": "Node",
                    "type": f"n8n-nodes-base.{kind}",
                    "typeVersion": float(version),
                }
                | node,
            ],
            connections={
                "Start": {"main": [[{"node": "Node", "type": "main", "index": 0}]]}
            },
            settings={},
        )
        await self.request(
            "POST",
            f"workflows/{workflow['id']}/activate",
            versionId=workflow["versionId"],
        )
        return f"/webhook/{path}"

    async def run(
        self, name: str, credential: Credential | None = None, **parameters: Any
    ) -> dict[str, Any]:
        """Return what a node gives, or the `message` of n8n if that fails."""
        return await call(
            self.client, await self.add_workflow(name, credential, **parameters)
        )


async def call(client: Client, webhook: str) -> dict[str, Any]:
    """Call a webhook, which n8n only knows a moment after it's turned on."""
    async with asyncio.timeout(20):
        while (response := await client.post(webhook)).status == 404:
            await asyncio.sleep(0.2)
    return response.json()


@pytest.fixture
def sign_up() -> Callable[..., Awaitable[N8n]]:
    """Return a function to start using n8n, by default in Home Assistant."""

    async def sign_up(app: App, client: Client | None = None) -> N8n:
        n8n = N8n(app, client or app.ingress)
        await n8n.sign_up()
        return n8n

    return sign_up
