"""
Take apart the hierarchical GNU Radio blocks of a flowgraph that is done.

A hierarchical block that connects one of its blocks to a message port of its own keeps a
reference to itself. Neither Python nor the flowgraph's disconnect_all() clears it, so the
block outlives its flowgraph, together with its blocks and the buffers between them. Every
deframer in gr-satellites does this. msg_disconnect() drops one part of that reference and
the block's own disconnect_all() drops the other.
"""

from contextlib import contextmanager

from gnuradio import gr
from satellites import u482c_decode


@contextmanager
def recorded_message_edges(edges):
    """Add (block, source, sink) to ``edges`` for each msg_connect() a hier block makes inside.

    The source and the sink are (block, port) pairs, whichever way msg_connect() was called.
    gr.hier_block2 is patched for as long as this runs, so one thread at a time may build a
    flowgraph with it.
    """
    msg_connect = gr.hier_block2.msg_connect

    def recording_msg_connect(block, *args):
        msg_connect(block, *args)
        source, sink = args if len(args) == 2 else (args[:2], args[2:])
        edges.append((block, source, sink))

    gr.hier_block2.msg_connect = recording_msg_connect
    try:
        yield
    finally:
        gr.hier_block2.msg_connect = msg_connect


def release_hier_blocks(edges):
    """Take apart the hier blocks that made the recorded connections, once their run is over."""
    # gr-satellites' u482c_decode ends the process when it is deleted, if it was made without
    # Viterbi decoding: its destructor frees a Viterbi decoder that was never made. The AX100
    # deframer makes it that way for ASM+Golay. A deframer that has one is left whole, so that
    # framing still leaves its buffers behind.
    if not any(isinstance(source[0], u482c_decode) for _, source, _ in edges):
        for block, source, sink in edges:
            try:
                block.msg_disconnect(source, sink)
            except RuntimeError:
                # Raised for a connection that starts at a port of a hier block, which has
                # nothing to unsubscribe. The connection itself is gone by then.
                pass
        for block, _, _ in edges:
            block.disconnect_all()
    edges.clear()
