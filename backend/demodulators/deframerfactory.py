#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Shared deframer factories for decoder flowgraphs.

This module centralizes framing -> GNU Radio deframer construction so new
framing protocols can be added in one place.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from satellites.components.deframers.ax25_deframer import ax25_deframer
from satellites.components.deframers.ax100_deframer import ax100_deframer
from satellites.components.deframers.ccsds_concatenated_deframer import ccsds_concatenated_deframer
from satellites.components.deframers.ccsds_rs_deframer import ccsds_rs_deframer
from satellites.components.deframers.geoscan_deframer import geoscan_deframer
from satellites.components.deframers.usp_deframer import usp_deframer

from constants import FramingType


def create_fsk_deframer(
    framing: str,
    options: Any,
    framing_params: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, str]:
    """Create FSK-family deframer block and human-readable frame info."""
    params = framing_params or {}

    if framing == FramingType.GEOSCAN:
        frame_size = int(params.get("frame_size", 66))
        syncword_thresh = int(params.get("syncword_threshold", 4))
        deframer = geoscan_deframer(
            frame_size=frame_size,
            syncword_threshold=syncword_thresh,
            options=options,
        )
        frame_info = f"GEOSCAN(sz={frame_size},sw_th={syncword_thresh},PN9,CC11xx)"
        return deframer, frame_info

    if framing == FramingType.USP:
        syncword_thresh = 20
        deframer = usp_deframer(syncword_threshold=syncword_thresh, options=options)
        frame_info = f"USP(sw_th={syncword_thresh},Vit+RS)"
        return deframer, frame_info

    if framing == FramingType.DOKA:
        deframer = ccsds_concatenated_deframer(options=options)
        return deframer, "DOKA(CCSDS)"

    # The AX100 deframer reads only its own options (verbose_fec, which the decoder's
    # options lack, and syncword_threshold, which they set for USP). Its defaults apply.
    if framing == FramingType.AX100_RS:
        deframer = ax100_deframer(mode="RS")
        return deframer, "AX100(RS)"

    if framing == FramingType.AX100_ASM:
        deframer = ax100_deframer(mode="ASM", scrambler="CCSDS")
        return deframer, "AX100(ASM+Golay)"

    if framing == FramingType.AX25_PLAIN:
        deframer = ax25_deframer(g3ruh_scrambler=False, options=options)
        return deframer, "AX25"

    deframer = ax25_deframer(g3ruh_scrambler=True, options=options)
    return deframer, "AX25(G3RUH)"


def bpsk_sign_matters(framing: str) -> bool:
    """Tell whether the BPSK deframer of a framing reads a bit from the sign of its symbol.

    The carrier loop of a BPSK receiver locks at one of two phases half a cycle apart, and
    at the second one every symbol comes out inverted. AX.25 is sent NRZI, where a bit is a
    change of level or none, so it reads the same either way. The CCSDS sync marker does not.
    """
    return framing == FramingType.DOKA


def create_bpsk_deframer(framing: str, options: Any) -> Tuple[Any, str]:
    """Create BPSK deframer block and human-readable frame info."""
    if framing == FramingType.DOKA:
        deframer = ccsds_rs_deframer(
            frame_size=223,
            precoding=None,
            rs_en=True,
            rs_basis="dual",
            rs_interleaving=1,
            scrambler="CCSDS",
            syncword_threshold=None,
            options=options,
        )
        return deframer, "CCSDS_RS(sz=223,dual)"

    if framing == FramingType.AX25_PLAIN:
        deframer = ax25_deframer(g3ruh_scrambler=False, options=options)
        return deframer, "AX25"

    deframer = ax25_deframer(g3ruh_scrambler=True, options=options)
    return deframer, "AX25(G3RUH)"
