"""Tests for n8n."""

import json
from collections.abc import Awaitable, Callable

import pytest
from conftest import HOME_ASSISTANT, MARIADB, MQTT, N8n, call
from pytest_homeassistant_app import App, HomeAssistant, StartApp, Supervisor
from pytest_homeassistant_app.basics import *
from yarl import URL

type SignUp = Callable[..., Awaitable[N8n]]

NO_CREDENTIALS = {
    "home_assistant_credential": False,
    "mqtt_credential": False,
    "mariadb_credential": False,
}


async def read_room(n8n: N8n) -> dict[str, str]:
    """Return the temperature of a room with the credential for Home Assistant."""
    return await n8n.run(
        "homeAssistant@1",
        HOME_ASSISTANT,
        resource="state",
        operation="get",
        entityId="sensor.room",
    )


async def test_credentials_are_ready(
    start_app: StartApp,
    sign_up: SignUp,
    supervisor: Supervisor,
    homeassistant: HomeAssistant,
) -> None:
    """Workflows can use Home Assistant, MQTT and MariaDB without a password."""
    await homeassistant.set_state("sensor.room", "21")
    await supervisor.start_service("mqtt")
    await supervisor.start_service("mysql")
    app = await start_app()
    await app.wait_until_ready()
    n8n = await sign_up(app)

    assert (await read_room(n8n))["state"] == "21"
    answer = await n8n.run(
        "mySql@2.4", MARIADB, operation="executeQuery", query="SELECT 40 + 2 AS answer"
    )
    assert answer == {"answer": 42}
    sent = await n8n.run(
        "mqtt@1", MQTT, topic="test", sendInputData=False, message="hello"
    )
    assert "webhookUrl" in sent, sent


async def test_puts_credentials_back(
    app: App, sign_up: SignUp, homeassistant: HomeAssistant
) -> None:
    """The one for Home Assistant works again after someone breaks or deletes it."""
    await homeassistant.set_state("sensor.room", "21")
    n8n = await sign_up(app)
    path = f"credentials/{HOME_ASSISTANT.id}"

    await n8n.request(
        "PATCH",
        path,
        name="Mine",
        type=HOME_ASSISTANT.type,
        data={"host": "127.0.0.1", "port": 1, "ssl": False, "accessToken": "mine"},
    )
    assert "state" not in await read_room(n8n)
    await n8n.restart()
    assert (await read_room(n8n))["state"] == "21"
    assert (await n8n.request("GET", path))["name"] == "Home Assistant"

    await n8n.request("DELETE", path)
    await n8n.restart()
    assert (await read_room(n8n))["state"] == "21"

    # That takes a while, so it's only done if there is a reason for it
    await n8n.restart()
    assert "Putting the Home Assistant credentials" not in await app.logs()


async def test_credentials_of_the_user(app: App, sign_up: SignUp) -> None:
    """Who turns these off, can change what is there without getting it back."""
    n8n = await sign_up(app)
    await app.set_options(NO_CREDENTIALS)
    await n8n.restart()
    path = f"credentials/{HOME_ASSISTANT.id}"
    mine = {"host": "nas.example", "port": 1, "ssl": False, "accessToken": "mine"}
    await n8n.request("PATCH", path, name="Mine", type=HOME_ASSISTANT.type, data=mine)
    await n8n.restart()
    assert (await n8n.request("GET", path))["name"] == "Mine"


@pytest.mark.app(options=NO_CREDENTIALS)
async def test_without_credentials(app: App, sign_up: SignUp) -> None:
    """It also works without these from the start."""
    n8n = await sign_up(app)
    assert await n8n.request("GET", "credentials") == []


@pytest.mark.parametrize("ssl", [False, True], ids=["without_ssl", "with_ssl"])
async def test_webhooks(start_app: StartApp, sign_up: SignUp, *, ssl: bool) -> None:
    """Others can only use webhooks, for which n8n gives the right address."""
    app = await start_app(options={"ssl": ssl}, ports={"80/tcp": 18000})
    await app.wait_until_ready()
    direct = app.port(80)
    n8n = await sign_up(app, direct)
    webhook = await n8n.add_workflow("code@2", jsCode="return [{json: {answer: 42}}]")
    assert await call(direct.new_session(), webhook) == {"answer": 42}
    assert (await direct.new_session().get("/rest/workflows")).status == 401

    scheme = "https" if ssl else "http"
    settings = await n8n.request("GET", "settings")
    assert settings["urlBaseWebhook"] == f"{scheme}://homeassistant.local:18000/"

    # Home Assistant and other apps use this, which never has SSL
    address = f"http://{app.config.hostname}:5678{webhook}"
    answer = await app.run("curl", "--silent", "--request", "POST", address)
    assert json.loads(answer) == {"answer": 42}


@pytest.mark.parametrize("access", ["ingress", "direct"])
@pytest.mark.app(ports={"80/tcp": 18000})
async def test_live_updates(app: App, sign_up: SignUp, access: str) -> None:
    """The editor is connected to n8n, but not when another website tries that."""
    n8n = await sign_up(app, app.ingress if access == "ingress" else app.port(80))
    path = "/rest/push?pushRef=test"

    async def connect(origin: str) -> str:
        """Return what n8n says right away to a page of this website."""
        async with n8n.client.websocket(path, origin=origin) as websocket:
            try:
                return str((await websocket.receive(timeout=2)).data)
            except TimeoutError:
                return ""

    page = URL((await n8n.client.get("/")).url)
    assert await connect(str(page.origin())) != "Invalid origin!"
    assert await connect("http://other.example") == "Invalid origin!"


@pytest.mark.app(
    options={
        "webhook_url": "https://n8n.example.com",
        "max_old_space_size": 1234,
        "env_vars": [
            {"name": "N8N_METRICS", "value": "true"},
            {"name": "N8N_PORT", "value": "1234"},
        ],
    },
    files={"/config/mine.txt": "mine"},
)
async def test_settings(app: App, sign_up: SignUp) -> None:
    """The options do what they should, and can't break the app."""
    n8n = await sign_up(app)
    settings = await n8n.request("GET", "settings")
    assert settings["urlBaseWebhook"] == "https://n8n.example.com/"
    assert (await app.ingress.get("/metrics")).ok
    options = "tr '\\0' '\\n' < /proc/$(pgrep -f 'n8n start' | head -n 1)/environ"
    assert "--max-old-space-size=1234" in await app.run("sh", "-c", options)

    # Workflows can read the files of the user, but not those of n8n
    file = {"operation": "read", "options": {}}
    mine = await n8n.run("readWriteFile@1", fileSelector="/config/mine.txt", **file)
    assert mine["fileName"] == "mine.txt"
    for path in ("/data/.n8n/config", "/etc/passwd"):
        secret = await n8n.run("readWriteFile@1", fileSelector=path, **file)
        assert secret == {"message": "Error in workflow"}


async def test_time_zone(
    start_app: StartApp, sign_up: SignUp, supervisor: Supervisor
) -> None:
    """Schedules use the time zone of Home Assistant."""
    await supervisor.respond("/info", {"timezone": "Europe/Amsterdam"})
    app = await start_app()
    await app.wait_until_ready()
    n8n = await sign_up(app)
    assert (await n8n.request("GET", "settings"))["timezone"] == "Europe/Amsterdam"
