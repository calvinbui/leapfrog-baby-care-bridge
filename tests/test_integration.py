"""Home Assistant against the real control server."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.camera import async_get_image, async_get_stream_source
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.leapfrog_baby_care.const import DOMAIN

from .conftest import TOKEN

PREFIX = "leapfrog_camera_1"


def config(bridge, token=TOKEN):
    return {CONF_HOST: "127.0.0.1", CONF_PORT: bridge.port, CONF_TOKEN: token}


@pytest.fixture
async def entry(hass, bridge):
    while not bridge.cameras["1"].online:
        await asyncio.sleep(0.01)
    entry = MockConfigEntry(domain=DOMAIN, data=config(bridge))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)


async def call(hass, domain, service, entity, **data):
    await hass.services.async_call(
        domain, service, {"entity_id": f"{domain}.{PREFIX}_{entity}", **data}, blocking=True
    )


def state(hass, entity_id):
    domain, name = entity_id.split(".")
    return hass.states.get(f"{domain}.{PREFIX}_{name}")


async def test_initial_state(hass, entry):
    assert state(hass, "light.night_light").state == "off"
    assert state(hass, "media_player.sounds").state == "idle"
    assert state(hass, "media_player.sounds").attributes["volume_level"] == 0.6
    assert state(hass, "select.night_vision").state == "black_white"
    assert state(hass, "select.sound_timer").state == "15_minutes"
    assert state(hass, "select.night_light_timer").state == "non_stop"
    assert state(hass, "sensor.temperature").state == "21.4"
    assert state(hass, "sensor.temperature").attributes["unit_of_measurement"] == "°C"
    assert state(hass, "sensor.humidity").state == "45"
    assert state(hass, "binary_sensor.parent_viewer").state == "on"
    assert state(hass, "select.sound").state == "off"
    assert state(hass, "switch.sleep_profile").state == "off"
    assert state(hass, "switch.parking_mode").state == "off"
    assert state(hass, "switch.night_light_auto_brightness").state == "on"


async def test_controls(hass, entry, sent):
    await call(hass, "select", "select_option", "night_vision", option="color")
    assert state(hass, "select.night_vision").state == "color"

    await call(hass, "media_player", "select_source", "sounds", source="White noise")
    assert state(hass, "media_player.sounds").state == "playing"
    assert state(hass, "media_player.sounds").attributes["source"] == "White noise"
    await call(hass, "media_player", "volume_set", "sounds", volume_level=1)
    assert state(hass, "media_player.sounds").attributes["volume_level"] == 1
    await call(hass, "media_player", "media_stop", "sounds")
    assert state(hass, "media_player.sounds").state == "idle"
    await call(hass, "media_player", "media_play", "sounds")
    assert state(hass, "media_player.sounds").attributes["source"] == "White noise"

    await call(hass, "select", "select_option", "sound", option="shh")
    assert state(hass, "select.sound").state == "shh"
    assert state(hass, "media_player.sounds").attributes["source"] == "Shh-Shh"
    await call(hass, "select", "select_option", "sound", option="off")
    assert state(hass, "select.sound").state == "off"
    assert state(hass, "media_player.sounds").state == "idle"

    await call(hass, "switch", "turn_on", "sleep_profile")
    assert state(hass, "switch.sleep_profile").state == "on"
    assert state(hass, "select.sound").state == "white_noise"
    await call(hass, "switch", "turn_off", "sleep_profile")
    assert state(hass, "switch.sleep_profile").state == "off"
    assert state(hass, "select.sound").state == "off"

    await call(hass, "select", "select_option", "sound_timer", option="60_minutes")
    assert state(hass, "select.sound_timer").state == "60_minutes"
    await call(hass, "select", "select_option", "night_light_timer", option="30_minutes")
    assert state(hass, "select.night_light_timer").state == "30_minutes"

    await call(hass, "switch", "turn_on", "parking_mode")
    assert state(hass, "switch.parking_mode").state == "on"
    await call(hass, "switch", "turn_off", "parking_mode")
    assert state(hass, "switch.parking_mode").state == "off"


async def test_camera_settings(hass, entry):
    assert state(hass, "switch.camera_leds").state == "off"
    await call(hass, "switch", "turn_on", "camera_leds")
    assert state(hass, "switch.camera_leds").state == "on"

    assert state(hass, "select.motion_detection").state == "high"
    assert state(hass, "switch.motion_recording").state == "on"
    await call(hass, "select", "select_option", "motion_detection", option="off")
    assert state(hass, "select.motion_detection").state == "off"
    assert state(hass, "switch.motion_recording").state == "off"
    await call(hass, "switch", "turn_on", "motion_recording")
    assert state(hass, "select.motion_detection").state == "medium"

    assert state(hass, "select.sound_detection").state == "low"
    await call(hass, "select", "select_option", "sound_detection", option="off")
    assert state(hass, "select.sound_detection").state == "off"
    await call(hass, "select", "select_option", "sound_detection", option="high")
    assert state(hass, "select.sound_detection").state == "high"

    assert state(hass, "switch.temperature_detection").state == "off"
    assert state(hass, "number.maximum_temperature").state == "29"
    await call(hass, "switch", "turn_on", "temperature_detection")
    await call(hass, "number", "set_value", "minimum_temperature", value=20)
    assert state(hass, "switch.temperature_detection").state == "on"
    assert state(hass, "number.maximum_temperature").state == "29"
    assert state(hass, "number.minimum_temperature").state == "20"

    with pytest.raises(HomeAssistantError, match="parent viewer"):
        await call(hass, "select", "select_option", "video_quality", option="1080p")
    assert state(hass, "select.video_quality").state == "720p"
    await call(hass, "select", "select_option", "video_quality", option="480p")
    assert state(hass, "select.video_quality").state == "480p"


async def test_ptz(hass, entry, sent):
    async def ptz(**data):
        await hass.services.async_call(
            DOMAIN, "ptz", {"entity_id": f"camera.{PREFIX}", **data}, blocking=True
        )

    sent.clear()
    await ptz(direction="up")
    assert [payload for _, payload in sent] == ["0108000000000000", "0008000000000000"]
    sent.clear()
    await asyncio.gather(ptz(direction="left", hold=True), ptz(direction="stop"))
    assert [payload for _, payload in sent] == ["0308000000000000", "0008000000000000"]


async def test_light(hass, entry):
    await call(hass, "light", "turn_on", "night_light", rgb_color=[10, 20, 30], brightness=128)
    light = state(hass, "light.night_light")
    assert light.state == "on"
    assert light.attributes["rgb_color"] == (10, 20, 30)
    assert light.attributes["brightness"] == pytest.approx(128, abs=2)
    assert state(hass, "switch.night_light_auto_brightness").state == "off"
    await call(hass, "light", "turn_on", "night_light", effect="ocean")
    assert state(hass, "light.night_light").attributes["effect"] == "ocean"
    await call(hass, "light", "turn_off", "night_light")
    assert state(hass, "light.night_light").state == "off"


async def test_camera(hass, entry, monkeypatch):
    monkeypatch.setenv("LEAPFROG_RTSP_PORT", "9554")
    monkeypatch.setenv("LEAPFROG_RTSP_USERNAME", "viewer")
    monkeypatch.setenv("LEAPFROG_RTSP_PASSWORD", "p@ss/word")
    await entry.runtime_data.async_refresh()
    source = "rtsp://viewer:p%40ss%2Fword@127.0.0.1:9554/leapfrog_1"
    assert await async_get_stream_source(hass, f"camera.{PREFIX}") == source
    with patch("custom_components.leapfrog_baby_care.camera.async_get_image", return_value=b"jpeg") as image:
        assert (await async_get_image(hass, f"camera.{PREFIX}")).content == b"jpeg"
    assert image.call_args.args[1] == source

    await call(hass, "switch", "turn_on", "parking_mode")
    with pytest.raises(HomeAssistantError, match="off"):
        await async_get_image(hass, f"camera.{PREFIX}")


async def test_offline_camera(hass, entry, bridge):
    bridge.cameras["1"]._process.kill()
    async with asyncio.timeout(5):
        while state(hass, "light.night_light").state != "unavailable":
            await asyncio.sleep(0.01)
    with pytest.raises(HomeAssistantError, match="camera offline"):
        await entry.runtime_data.async_command("1", "stop")


async def test_config_flow(hass, bridge):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], config(bridge, "wrong"))
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**config(bridge), CONF_PORT: 1}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], config(bridge))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], config(bridge))
    assert result["reason"] == "already_configured"
    for loaded in hass.config_entries.async_entries(DOMAIN):
        assert await hass.config_entries.async_unload(loaded.entry_id)


@pytest.mark.parametrize("step", ["reauth", "reconfigure"])
async def test_change_token(hass, bridge, step):
    entry = MockConfigEntry(domain=DOMAIN, data=config(bridge, "old"))
    entry.add_to_hass(hass)
    result = await getattr(entry, f"start_{step}_flow")(hass)
    data = {CONF_TOKEN: TOKEN} if step == "reauth" else config(bridge)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    assert result["reason"] == f"{step}_successful"
    assert entry.data[CONF_TOKEN] == TOKEN
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
