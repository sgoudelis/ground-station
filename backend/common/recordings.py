# Copyright (c) 2026 Efstratios Goudelis

"""Shared capture classification for observation listings and library details."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

from common.artifactdates import artifact_dates


def recording_member_paths(meta_file: Path) -> Tuple[Path, ...]:
    """Files owned by one capture, including its generated preview."""
    return (
        meta_file.with_suffix(".sigmf-data"),
        meta_file,
        meta_file.with_suffix(".png"),
        meta_file.with_name(f"{meta_file.stem}_waterfall_thumb.png"),
    )


def build_recording_info(
    meta_file: Path, metadata: Dict[str, Any], url_prefix: str
) -> Optional[Dict[str, Any]]:
    """Describe a retained IQ capture or an explicitly retained waterfall.

    Callers attach their own snapshot metadata so listing a capture never
    requires generating a thumbnail or decoding the full waterfall here.
    """
    data_file = meta_file.with_suffix(".sigmf-data")
    snapshot_file = meta_file.with_suffix(".png")
    has_iq_data = data_file.is_file()
    # Missing samples alone can mean an interrupted capture. Only the cleanup
    # marker and a nonempty waterfall establish an intentional waterfall-only capture.
    waterfall_only = (
        not has_iq_data
        and metadata.get("iq_data_deleted") is True
        and snapshot_file.is_file()
        and snapshot_file.stat().st_size > 0
    )
    if not has_iq_data and not waterfall_only:
        return None

    meta_stat = meta_file.stat()
    data_stat = data_file.stat() if has_iq_data else meta_stat
    mount = url_prefix.rstrip("/")
    return {
        "type": "recording",
        "name": meta_file.stem,
        "data_file": data_file.name if has_iq_data else None,
        "meta_file": meta_file.name,
        "data_size": data_stat.st_size if has_iq_data else 0,
        "meta_size": meta_stat.st_size,
        # A crash can leave the marker set before unlinking the samples. The
        # actual file takes precedence so available IQ remains usable.
        "iq_data_deleted": waterfall_only,
        "created": datetime.fromtimestamp(data_stat.st_ctime, timezone.utc).isoformat(),
        "modified": datetime.fromtimestamp(data_stat.st_mtime, timezone.utc).isoformat(),
        **artifact_dates("recording", data_file, metadata, mtime=data_stat.st_mtime),
        "metadata": metadata,
        "session_id": metadata.get("session_id"),
        "recording_in_progress": metadata.get("recording_in_progress", False),
        "download_urls": {
            **({"data": f"{mount}/{quote(data_file.name)}"} if has_iq_data else {}),
            "meta": f"{mount}/{quote(meta_file.name)}",
        },
    }
