"""A flowgraph that is done is freed, with its hier blocks and the buffers between their blocks."""

import gc
from pathlib import Path

import numpy as np
import pytest
from gnuradio import blocks, digital, gr
from satellites import hdlc_deframer

from constants import FramingType
from demodulators.aprsdecoder import APRSFlowgraph
from demodulators.bpskdecoder import BPSKFlowgraph
from demodulators.deframerfactory import create_fsk_deframer
from demodulators.fskdecoder import FSKFlowgraph
from demodulators.hierblocks import recorded_message_edges, release_hier_blocks

RUNS = 3
NO_PORTS = gr.io_signature(0, 0, 0)


def _buffers():
    """Return how many shared memory mappings this process has. GNU Radio's buffers are some."""
    return sum("SYSV" in line for line in Path("/proc/self/maps").read_text().splitlines())


def _noise(count):
    rng = np.random.default_rng(1)
    return (0.1 * (rng.standard_normal(count) + 1j * rng.standard_normal(count))).astype(
        np.complex64
    )


class Deframer(gr.hier_block2):
    """A hier block that passes on the messages of one of its blocks, like every deframer."""

    def __init__(self, message_input=False):
        gr.hier_block2.__init__(self, "deframer", gr.io_signature(1, 1, gr.sizeof_float), NO_PORTS)
        self.slicer = digital.binary_slicer_fb()
        self.inner = hdlc_deframer(True, 10000)
        self.message_port_register_hier_out("out")
        self.connect(self, self.slicer, self.inner)
        self.msg_connect((self.inner, "out"), (self, "out"))
        if message_input:
            self.debug = blocks.message_debug()
            self.message_port_register_hier_in("in")
            self.msg_connect(self, "in", self.debug, "store")


def _run(deframer):
    top_block = gr.top_block("leak test")
    top_block.connect(blocks.vector_source_f([0.0] * 20000), deframer)
    top_block.run()
    top_block.stop()
    top_block.disconnect_all()


def _alive(name="deframer"):
    """Return how many hier blocks of this name exist: a new one gets the lowest free number."""
    gc.collect()
    return int(gr.hier_block2(name, NO_PORTS, NO_PORTS).symbol_name().removeprefix(name))


@pytest.mark.parametrize("message_input", [False, True])
def test_a_released_hier_block_is_freed(message_input):
    before = _alive()
    edges = []
    with recorded_message_edges(edges):
        deframer = Deframer(message_input)
    _run(deframer)
    del deframer
    assert _alive() == before + 1

    release_hier_blocks(edges)

    assert _alive() == before
    assert edges == []


def test_connections_are_recorded_as_pairs_with_the_block_that_made_them():
    edges = []
    with recorded_message_edges(edges):
        deframer = Deframer(message_input=True)

    assert edges == [
        (deframer, (deframer.inner, "out"), (deframer, "out")),
        (deframer, (deframer, "in"), (deframer.debug, "store")),
    ]
    release_hier_blocks(edges)


def test_recording_ends_with_the_block_also_when_it_raises():
    original = gr.hier_block2.msg_connect
    edges = []
    with pytest.raises(ZeroDivisionError), recorded_message_edges(edges):
        raise ZeroDivisionError
    assert gr.hier_block2.msg_connect is original

    later = []
    with recorded_message_edges(later):
        Deframer()

    assert gr.hier_block2.msg_connect is original
    assert (len(edges), len(later)) == (0, 1)
    release_hier_blocks(later)


FLOWGRAPHS = [
    pytest.param(FSKFlowgraph, {"framing": framing, "deviation": 5000}, id=f"fsk-{framing}")
    for framing in (
        FramingType.AX25,
        FramingType.AX25_PLAIN,
        FramingType.USP,
        FramingType.GEOSCAN,
        FramingType.DOKA,
        FramingType.AX100_RS,
    )
] + [
    pytest.param(BPSKFlowgraph, {"framing": framing}, id=f"bpsk-{framing}")
    for framing in (FramingType.AX25, FramingType.AX25_PLAIN, FramingType.DOKA)
]


@pytest.mark.parametrize("flowgraph_class, settings", FLOWGRAPHS)
def test_a_batch_leaves_no_buffers_behind(flowgraph_class, settings):
    rate = 8 * 9600
    flowgraph = flowgraph_class(sample_rate=rate, callback=None, baudrate=9600, **settings)
    samples = _noise(2 * rate)
    assert flowgraph._decode(samples, "first")[1]
    before = _buffers()

    for _ in range(RUNS):
        assert flowgraph._decode(samples, "again")[1]

    assert _buffers() <= before


def test_an_aprs_batch_leaves_no_buffers_behind():
    flowgraph = APRSFlowgraph(sample_rate=48_000, callback=None)
    samples = _noise(2 * 48_000)
    assert flowgraph._decode(samples, "first", 0, 0)[1]
    before = _buffers()

    for _ in range(RUNS):
        assert flowgraph._decode(samples, "again", 0, 0)[1]

    assert _buffers() <= before


def test_the_buffers_of_a_flowgraph_are_shared_memory_mappings_here():
    # The two tests above count mappings. They would pass without the release if GNU Radio
    # kept its buffers somewhere else.
    gc.collect()
    before = _buffers()
    top_block = gr.top_block("buffers")
    top_block.connect(blocks.vector_source_f([0.0] * 100), blocks.null_sink(gr.sizeof_float))
    top_block.run()

    assert _buffers() > before


def test_a_deframer_with_a_block_that_cannot_be_deleted_is_left_whole():
    edges = []
    with recorded_message_edges(edges):
        deframer, _ = create_fsk_deframer(framing=FramingType.AX100_ASM, options=None)
    names = {block.name() for block, _, _ in edges}
    before = {name: _alive(name) for name in names}

    release_hier_blocks(edges)
    del deframer

    assert {name: _alive(name) for name in names} == before
    assert edges == []
