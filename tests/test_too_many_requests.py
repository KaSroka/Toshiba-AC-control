import asyncio
import contextlib
import datetime
import email.utils
import typing as t
from unittest import mock

import pytest
from aiohttp import web

from toshiba_ac.device import ToshibaAcDevice
from toshiba_ac.device_manager import ToshibaAcDeviceManager
from toshiba_ac.utils.http_api import ToshibaAcHttpApi, ToshibaAcHttpApiTooManyRequestsError, _parse_retry_after

LOGIN = ToshibaAcHttpApi.LOGIN_PATH
STATE = ToshibaAcHttpApi.AC_STATE_PATH


@contextlib.asynccontextmanager
async def server(statuses: t.Dict[str, t.List[int]]) -> t.AsyncIterator[t.List[str]]:
    """Answers each path with its listed statuses in turn, repeating the last one. Yields the requested paths."""
    requested: t.List[str] = []

    async def handle(request: web.Request) -> web.Response:
        requested.append(request.path)
        remaining = statuses[request.path]
        status = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        res = {"access_token": "token", "token_type": "Bearer", "consumerId": "id", "ACStateData": "state"}
        return web.json_response(
            {"IsSuccess": True, "ResObj": res},
            status=status,
            headers={"Retry-After": "7 seconds"} if status == 429 else {},
        )

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        with (
            mock.patch.object(ToshibaAcHttpApi, "BASE_URL", "http://127.0.0.1:%d" % runner.addresses[0][1]),
            mock.patch.object(ToshibaAcHttpApi, "_pace_requests", mock.AsyncMock()),
        ):
            yield requested
    finally:
        await runner.cleanup()


@pytest.mark.parametrize(
    "value, expected",
    [
        ("60 seconds", 60),
        ("1 second", 1),
        ("45", 45),
        ("999999", 300),
        ("Fri, 01 Jan 2100 00:00:00 GMT", 300),
        ("Fri, 01 Jan 2100 00:00:00", 300),
        ("Sat, 01 Jan 2000 00:00:00 GMT", 0),
        ("Wed, 21 Oct 99999999999 07:28:00 GMT", 60),
        (None, 60),
        ("", 60),
        ("soon", 60),
        ("-5", 60),
    ],
)
def test_retry_after_is_parsed(value: t.Optional[str], expected: float) -> None:
    assert _parse_retry_after(value) == expected


def test_retry_after_date_is_relative_to_now() -> None:
    date = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)

    assert 25 < _parse_retry_after(email.utils.format_datetime(date, usegmt=True)) <= 30


@pytest.mark.parametrize(
    "statuses, expected_requests, expected_waits, succeeds",
    [
        ({STATE: [429, 200]}, [STATE] * 2, 1, True),
        ({STATE: [429, 429, 200]}, [STATE] * 3, 2, True),
        ({STATE: [429]}, [STATE] * 3, 2, False),
        # An expired token, with the login refused
        ({STATE: [401, 200], LOGIN: [429, 200]}, [STATE, LOGIN, LOGIN, STATE], 1, True),
        ({STATE: [401], LOGIN: [429]}, [STATE] + [LOGIN] * 3, 2, False),
        # An expired token, with the repeated request refused
        ({STATE: [401, 429], LOGIN: [200]}, [STATE, LOGIN] + [STATE] * 3, 2, False),
    ],
)
def test_request_waits_as_long_as_the_server_asks(
    statuses: t.Dict[str, t.List[int]], expected_requests: t.List[str], expected_waits: int, succeeds: bool
) -> None:
    async def run() -> None:
        async with server(statuses) as requested:
            api = ToshibaAcHttpApi("user", "password")
            api.access_token, api.access_token_type = "old", "Bearer"
            try:
                with mock.patch.object(api, "_wait_before_retry", mock.AsyncMock(return_value=True)) as wait:
                    if succeeds:
                        assert await api.get_device_state("1") == "state"
                    else:
                        with pytest.raises(ToshibaAcHttpApiTooManyRequestsError):
                            await api.get_device_state("1")
            finally:
                await api.shutdown()

            assert requested == expected_requests
            assert wait.await_args_list == [mock.call(7)] * expected_waits

    asyncio.run(run())


def test_wait_lasts_for_the_given_delay() -> None:
    async def run() -> None:
        assert await ToshibaAcHttpApi("user", "password")._wait_before_retry(0.01)

    asyncio.run(run())


def test_shutdown_during_a_request_skips_the_wait() -> None:
    async def run() -> None:
        api = ToshibaAcHttpApi("user", "password")
        api.stop_waiting()

        assert not await asyncio.wait_for(api._wait_before_retry(60), 3)

    asyncio.run(run())


def test_wait_ended_by_shutdown_can_still_be_cancelled() -> None:
    async def run() -> None:
        api = ToshibaAcHttpApi("user", "password")
        waiting = asyncio.create_task(api._wait_before_retry(60))
        await asyncio.sleep(0.01)

        # The manager's shutdown does both before the waiting task runs again
        api.stop_waiting()
        waiting.cancel()

        with pytest.raises(asyncio.CancelledError):
            await waiting

    asyncio.run(run())


def test_shutdown_ends_the_wait() -> None:
    async def run() -> None:
        async with server({LOGIN: [429]}) as requested:
            manager = ToshibaAcDeviceManager("user", "password")
            waiting = asyncio.Event()
            wait_before_retry = ToshibaAcHttpApi._wait_before_retry

            async def wait(api: ToshibaAcHttpApi, delay: float) -> bool:
                waiting.set()
                return await wait_before_retry(api, delay)

            with mock.patch.object(ToshibaAcHttpApi, "_wait_before_retry", wait):
                connecting = asyncio.create_task(manager.connect())
                await asyncio.wait_for(waiting.wait(), 3)
                await asyncio.wait_for(manager.shutdown(), 3)

                with pytest.raises(ToshibaAcHttpApiTooManyRequestsError):
                    await asyncio.wait_for(connecting, 3)

            assert requested == [LOGIN]

    asyncio.run(run())


def test_device_shutdown_stops_every_task() -> None:
    async def run() -> None:
        device = ToshibaAcDevice.__new__(ToshibaAcDevice)
        device.load_additional_device_info_task = asyncio.create_task(asyncio.sleep(60))
        device.periodic_reload_state_task = asyncio.create_task(asyncio.sleep(60))
        await asyncio.sleep(0)

        await device.shutdown()

        assert device.load_additional_device_info_task.cancelled()
        assert device.periodic_reload_state_task.cancelled()

    asyncio.run(run())
