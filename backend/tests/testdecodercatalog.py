"""The backend tells the frontend what each decoder declares."""

import asyncio
import json
import logging
import sys
import types
from contextlib import asynccontextmanager

import pytest
import socketio
import uvicorn

from common import auth
from demodulators.decoderspec import DecoderCapabilities, Parameter, ValueLabel
from handlers.socket import register_socketio_handlers
from pipeline.registries import decoderregistry
from pipeline.registries.decoderregistry import decoder_registry, load_decoders
from tests.catalogfixture import CATALOG


def _decoder(*parameters, name="beacon", label=""):
    return DecoderCapabilities(
        name=name,
        label=label,
        decoder_class=object,
        needs_raw_iq=True,
        required_demodulator=None,
        demodulator_mode=None,
        default_bandwidth=12500,
        supports_transmitter_config=False,
        restart_on_params=["rate"],
        description="A beacon decoder",
        parameters=parameters,
    )


def _module(monkeypatch, name, **contents):
    module = types.ModuleType(name)
    vars(module).update(contents)
    monkeypatch.setitem(sys.modules, name, module)
    return name


def test_a_decoder_is_described_by_its_declaration():
    decoder = _decoder(
        Parameter("mode", str, options=("slow", "fast"), default="slow"),
        Parameter(
            "rate",
            float,
            above=0,
            maximum=9600,
            optional=True,
            setting="baudrate",
            aliases=("speed",),
            suggestions=(None, 312.5),
            shown_when=("mode", "fast"),
            label="Beacon Rate",
            help_text="Symbols per second",
            value_labels=(ValueLabel(None, "Auto", "From the mode"), ValueLabel(312.5, "312.5 Bd")),
        ),
        Parameter(
            "word",
            list,
            minimum=0,
            maximum=255,
            longest=2,
            default=[18],
            suggestions=([18], [1, 2]),
            value_labels=(ValueLabel([1, 2], "Pair"),),
        ),
        label="Beacon",
    )

    nothing = {
        "options": [],
        "suggestions": [],
        "above": None,
        "minimum": None,
        "maximum": None,
        "optional": False,
        "longest": None,
        "shown_when": None,
        "label": "",
        "help_text": "",
        "value_labels": [],
    }
    # The names are the saved ones. The decoder's own setting names stay in the backend.
    assert decoder.describe() == {
        "name": "beacon",
        "label": "Beacon",
        "description": "A beacon decoder",
        "default_bandwidth": 12500,
        "needs_raw_iq": True,
        "parameters": [
            {
                **nothing,
                "key": "beacon_mode",
                "kind": "str",
                "default": "slow",
                "options": ["slow", "fast"],
            },
            {
                **nothing,
                "key": "beacon_rate",
                "kind": "float",
                "default": None,
                "suggestions": [None, 312.5],
                "above": 0,
                "maximum": 9600,
                "optional": True,
                "shown_when": {"key": "beacon_mode", "value": "fast"},
                "label": "Beacon Rate",
                "help_text": "Symbols per second",
                "value_labels": [
                    {"value": None, "label": "Auto", "help_text": "From the mode"},
                    {"value": 312.5, "label": "312.5 Bd", "help_text": ""},
                ],
            },
            {
                **nothing,
                "key": "beacon_word",
                "kind": "list",
                "default": [18],
                "suggestions": [[18], [1, 2]],
                "minimum": 0,
                "maximum": 255,
                "longest": 2,
                "value_labels": [{"value": [1, 2], "label": "Pair", "help_text": ""}],
            },
        ],
    }


def test_the_list_has_the_loaded_decoders_and_the_reason_for_the_others(monkeypatch):
    monkeypatch.setattr(decoder_registry, "_decoders", {"beacon": _decoder()})
    monkeypatch.setattr(
        decoderregistry, "unavailable_decoder_reasons", {"wspr": "ImportError: no wspr"}
    )

    assert decoder_registry.describe_decoders() == {
        "decoders": [_decoder().describe()],
        "unavailable": [{"name": "wspr", "reason": "ImportError: no wspr"}],
    }


@pytest.mark.parametrize("default", [float("inf"), float("nan"), object()])
def test_a_decoder_that_cannot_be_described_is_left_out_with_the_reason(monkeypatch, default):
    reasons = {}
    monkeypatch.setattr(decoderregistry, "unavailable_decoder_reasons", reasons)
    good, bad = _decoder(), _decoder(Parameter("rate", float, default=default), name="bad")

    loaded = load_decoders(
        {
            "bad": _module(monkeypatch, "bad_decoder", DECODER=bad),
            "beacon": _module(monkeypatch, "good_decoder", DECODER=good),
        }
    )

    assert loaded == {"beacon": good}
    assert list(reasons) == ["bad"] and "JSON" in reasons["bad"]


@pytest.mark.parametrize(
    "message, shown",
    [
        (
            "cannot import name 'x' from 'common.auth' (/srv/app/common/auth.py)",
            "cannot import name 'x' from 'common.auth' (auth.py)",
        ),
        (
            "/usr/lib/x86_64-linux-gnu/libuhd.so.4: cannot open shared object file",
            "libuhd.so.4: cannot open shared object file",
        ),
        ("No module named 'gnuradio'", "No module named 'gnuradio'"),
        ("needs 2/3 of https://example.org/a/b", "needs 2/3 of https://example.org/a/b"),
    ],
)
def test_the_reason_names_a_file_without_its_directories(monkeypatch, caplog, message, shown):
    reasons = {}
    monkeypatch.setattr(decoderregistry, "unavailable_decoder_reasons", reasons)

    def fail(name):
        raise ImportError(message)

    monkeypatch.setattr(decoderregistry.importlib, "import_module", fail)
    with caplog.at_level(logging.WARNING, logger="decoder-registry"):
        load_decoders({"broken": "broken_decoder"})

    assert reasons == {"broken": f"ImportError: {shown}"}
    assert message in caplog.text


@asynccontextmanager
async def _connected(token=None):
    """Connect a real client to a real server that has the app's own event handlers."""
    server_side = socketio.AsyncServer(async_mode="asgi")
    register_socketio_handlers(server_side)
    server = uvicorn.Server(
        uvicorn.Config(
            socketio.ASGIApp(server_side),
            host="127.0.0.1",
            port=0,
            log_level="error",
            lifespan="off",
        )
    )
    serving = asyncio.create_task(server.serve())
    client = socketio.AsyncClient(reconnection=False)
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        await client.connect(f"http://127.0.0.1:{port}", auth={"token": token} if token else None)
        yield client
    finally:
        await client.disconnect()
        server.should_exit = True
        await serving


@pytest.fixture
def sign_in(monkeypatch):
    def use(setup_required):
        async def authenticate(token):
            return {"user_id": "1", "username": "op", "role": token} if token else None

        async def is_setup_required(force_refresh=False):
            return setup_required

        monkeypatch.setattr(auth, "authenticate_token", authenticate)
        monkeypatch.setattr(auth, "is_setup_required", is_setup_required)

    return use


@pytest.mark.parametrize("role", ["admin", "operator"])
async def test_a_signed_in_browser_gets_the_list(monkeypatch, sign_in, role):
    sign_in(setup_required=False)
    monkeypatch.setitem(decoderregistry.unavailable_decoder_reasons, "wspr", "ImportError: no")

    async with _connected(role) as client:
        reply = await client.call("api.call", {"cmd": "decoders.list"}, timeout=10)

    assert reply["success"] is True and reply["error"] is None
    assert reply["data"] == decoder_registry.describe_decoders()
    names = [decoder["name"] for decoder in reply["data"]["decoders"]]
    assert names == decoder_registry.list_decoders()
    assert {"name": "wspr", "reason": "ImportError: no"} in reply["data"]["unavailable"]


async def test_a_browser_in_setup_does_not_get_the_list(sign_in):
    sign_in(setup_required=True)

    async with _connected() as client:
        reply = await client.call("api.call", {"cmd": "decoders.list"}, timeout=10)

    assert reply["success"] is False and reply["data"] is None


@pytest.mark.parametrize("name", sorted(decoderregistry.DECODER_MODULES))
def test_the_frontend_tests_use_what_the_decoder_declares(name, needs_decoder):
    needs_decoder(name)
    used = {decoder["name"]: decoder for decoder in json.loads(CATALOG.read_text())}
    sent = {
        decoder["name"]: decoder for decoder in decoder_registry.describe_decoders()["decoders"]
    }

    assert used[name] == sent[name], "Write the fixture again, see tests/catalogfixture.py"


def test_the_frontend_tests_use_each_registered_decoder():
    names = [decoder["name"] for decoder in json.loads(CATALOG.read_text())]
    assert sorted(names) == sorted(decoderregistry.DECODER_MODULES)


@pytest.mark.parametrize("name", sorted(decoderregistry.DECODER_MODULES))
def test_each_registered_decoder_keeps_its_declared_values(name, needs_decoder):
    needs_decoder(name)
    capabilities = decoder_registry.get_capabilities(name)

    described = capabilities.describe()

    assert described == json.loads(json.dumps(described, allow_nan=False))
    keys = [parameter["key"] for parameter in described["parameters"]]
    assert keys == [f"{name}_{parameter.key}" for parameter in capabilities.parameters]
    for sent, parameter in zip(described["parameters"], capabilities.parameters):
        assert sent["default"] == parameter.default
        assert sent["options"] == list(parameter.options)
        assert sent["suggestions"] == list(parameter.suggestions)
        assert sent["shown_when"] is None or sent["shown_when"]["key"] in keys
        assert (sent["label"], sent["help_text"]) == (parameter.label, parameter.help_text)
        assert [tuple(entry.values()) for entry in sent["value_labels"]] == [
            tuple(entry) for entry in parameter.value_labels
        ]
    assert described["label"] == capabilities.label
