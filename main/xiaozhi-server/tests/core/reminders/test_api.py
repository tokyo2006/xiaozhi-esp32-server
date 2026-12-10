import time

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from core.reminders.api import register_reminder_routes
from core.reminders.store import ReminderStore


async def test_due_and_ack(tmp_path):
    store = ReminderStore(str(tmp_path / "r.db"))
    app = web.Application()
    register_reminder_routes(app, {}, store=store)
    rid = store.add("dev1", "关火", time.time() + 0.2)
    time.sleep(0.4)
    async with TestClient(TestServer(app)) as c:
        data = await (await c.get("/api/reminders/due?device_id=dev1")).json()
        assert [r["id"] for r in data["reminders"]] == [rid]
        assert (await c.post("/api/reminders/ack", json={"id": rid})).status == 200
        data = await (await c.get("/api/reminders/due?device_id=dev1")).json()
        assert data["reminders"] == []


async def test_due_requires_device(tmp_path):
    app = web.Application()
    register_reminder_routes(app, {}, store=ReminderStore(str(tmp_path / "r.db")))
    async with TestClient(TestServer(app)) as c:
        assert (await c.get("/api/reminders/due")).status == 400


async def test_due_records_the_reported_client_id(tmp_path):
    store = ReminderStore(str(tmp_path / "r.db"))
    app = web.Application()
    register_reminder_routes(app, {}, store=store)
    async with TestClient(TestServer(app)) as c:
        await c.get("/api/reminders/due?device_id=dev1&client_id=GID_X@@@14_b5@@@14_b5")
    assert store.client_id("dev1") == "GID_X@@@14_b5@@@14_b5"
