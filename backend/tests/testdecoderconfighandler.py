"""The decoder config handler accepts the decoders the registry knows."""

import logging

import pytest

from handlers.entities.decoderconfig import get_decoder_config
from pipeline.registries.decoderregistry import DECODER_MODULES

LOGGER = logging.getLogger(__name__)


async def _ask(decoder_type):
    return await get_decoder_config(None, {"decoder_type": decoder_type}, LOGGER, "sid")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(DECODER_MODULES))
async def test_every_registered_decoder_is_a_valid_type(name):
    reply = await _ask(name)

    assert "Invalid decoder_type" not in reply.get("error", "")


@pytest.mark.asyncio
async def test_the_adsb_configuration_is_resolved():
    reply = await _ask("adsb")

    assert reply["success"] is True
    assert reply["data"]["framing"] == "adsb"


@pytest.mark.asyncio
async def test_a_decoder_the_registry_does_not_know_is_refused_with_the_list():
    reply = await _ask("apt")

    assert reply["success"] is False
    assert reply["error"].startswith("Invalid decoder_type 'apt'")
    for name in DECODER_MODULES:
        assert name in reply["error"]


@pytest.mark.asyncio
async def test_the_geoscan_image_decoder_is_refused():
    reply = await _ask("geoscanimage")

    assert reply["success"] is False
    assert reply["error"].startswith("Invalid decoder_type 'geoscanimage'")
