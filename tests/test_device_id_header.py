import asyncio
import typing as t
from unittest import mock

import pytest
from aiohttp import web

from toshiba_ac.device_manager import ToshibaAcDeviceManager
from toshiba_ac.utils.http_api import ToshibaAcHttpApi


@pytest.mark.parametrize("device_id, expected", [("a1b2c3d4e5f60718", "a1b2c3d4e5f60718"), (None, "3e6e4eb5f0e5aa46")])
def test_login_and_registration_send_the_registered_device_id(device_id: t.Optional[str], expected: str) -> None:
    requests: t.List[t.Tuple[str, t.Optional[str], t.Any]] = []

    async def handle(request: web.Request) -> web.Response:
        requests.append((request.path, request.headers.get("Device-ID"), await request.json()))
        res = {"access_token": "token", "token_type": "Bearer", "consumerId": "id", "SasToken": "sas"}
        return web.json_response({"IsSuccess": True, "ResObj": res})

    async def run() -> None:
        app = web.Application()
        app.router.add_post("/{path:.*}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        try:
            url = "http://127.0.0.1:%d" % runner.addresses[0][1]
            with (
                mock.patch.object(ToshibaAcHttpApi, "BASE_URL", url),
                mock.patch("toshiba_ac.device_manager.ToshibaAcAmqpApi") as amqp_api,
            ):
                amqp_api.return_value = mock.Mock(connect=mock.AsyncMock(), shutdown=mock.AsyncMock())
                manager = ToshibaAcDeviceManager("user", "password", device_id)
                await manager.connect()
                await manager.shutdown()
        finally:
            await runner.cleanup()

    asyncio.run(run())

    assert [(path, header) for path, header, _ in requests] == [
        (ToshibaAcHttpApi.LOGIN_PATH, expected),
        (ToshibaAcHttpApi.REGISTER_PATH, expected),
    ]
    assert requests[1][2]["DeviceID"] == f"user_{expected}"
