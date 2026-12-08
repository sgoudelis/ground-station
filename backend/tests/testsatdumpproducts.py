"""Observation-owned SatDump products, worker lifecycle, and archive coverage."""

import asyncio
import json
import os
import tempfile
import threading
import zipfile
from queue import Empty
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote

import pytest
from fastapi import BackgroundTasks, HTTPException, Request

from handlers.entities.filebrowser import build_observation_bundle_item
from library.inventory import LibraryInventory
from observations.bundle import create_observation_bundle, finalize_observation_bundle
from server import startup
from tasks import manager as taskmanager
from tasks.satdumpprocessor import satdump_process_recording

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("outcome", ["completed", "failed", "stopped", "launch-failed"])
@pytest.mark.parametrize("origin", ["explicit", "app-url", "relative", "absolute"])
async def test_worker_lifecycle_keeps_ownership_until_exit(tmp_path, monkeypatch, outcome, origin):
    bundle = create_observation_bundle("obs-1", {}, tmp_path)
    recording = bundle / "recordings" / "capture IQ.sigmf-data"
    recording.write_bytes(b"iq")
    output = bundle / "decoded" / "capture.satdump_meteor_hrpt"
    monkeypatch.setattr(taskmanager, "__file__", str(tmp_path / "tasks" / "manager.py"))
    publish = AsyncMock()
    monkeypatch.setattr(taskmanager, "emit_file_browser_state", publish)

    class Process:
        pid = 123
        exitcode = 1 if outcome == "failed" else 0
        alive = False

        def __init__(self, **kwargs):
            _, worker_args, worker_kwargs, _ = kwargs["args"]
            assert worker_args == (str(recording), str(output), "meteor_hrpt")
            assert worker_kwargs["observation_bundle"] == str(bundle)
            if origin != "explicit":
                assert not worker_kwargs.get("delete_input_after", False)

        def start(self):
            manifest = json.loads((bundle / "manifest.json").read_text())
            assert manifest["processing_tasks"][0]["status"] == "running"
            if outcome == "launch-failed":
                raise OSError("Unable to start worker")
            self.alive = outcome == "stopped"
            if outcome == "completed":
                output.mkdir()
                (output / "image.png").write_bytes(b"image")
                if origin == "explicit":
                    recording.unlink()

        def is_alive(self):
            return self.alive

        def join(self, **kwargs):
            pass

        def terminate(self):
            self.alive = False

    class Queue:
        def get_nowait(self):
            raise Empty

        def close(self):
            pass

    monkeypatch.setattr(taskmanager.mp, "Process", Process)
    monkeypatch.setattr(taskmanager.mp, "Queue", Queue)
    manager = taskmanager.BackgroundTaskManager(type("Socket", (), {"emit": AsyncMock()})())
    arguments = dict(
        func=satdump_process_recording,
        args=(str(recording), str(output), "meteor_hrpt"),
        kwargs={
            "observation_bundle": str(bundle),
            "delete_input_after": True,
            "retain_input_on_failure": False,
        },
        name="SatDump: capture",
        task_id="job-1",
    )
    if origin != "explicit":
        source = {
            "app-url": f"/observations/{quote(bundle.name)}/recordings/{quote(recording.name)}?v=1",
            "relative": f"observations/{bundle.name}/recordings/{recording.name}",
            "absolute": str(recording),
        }[origin]
        arguments["args"] = (source, "/decoded/capture.satdump_meteor_hrpt", "meteor_hrpt")
        arguments["kwargs"] = {}
    if outcome == "launch-failed":
        with pytest.raises(RuntimeError, match="Unable to start worker"):
            await manager.start_task(**arguments)
        finalize_observation_bundle(bundle, "completed")
    else:
        await manager.start_task(**arguments)
        assert finalize_observation_bundle(bundle, "completed") is True
        assert json.loads((bundle / "manifest.json").read_text())["in_progress"] is True
        if outcome == "stopped":
            assert await manager.stop_task("job-1") is True
        else:
            await manager._monitor_tasks["job-1"]
        assert publish.await_count >= 1

    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["status"] == "completed"
    assert manifest["in_progress"] is False
    assert manifest["processing_status"] == ("completed" if outcome == "completed" else "failed")
    assert manifest["processing_tasks"][0]["status"] == (
        "failed" if outcome == "launch-failed" else outcome
    )
    assert recording.exists() is (origin != "explicit" or outcome != "completed")
    assert not (tmp_path / "data" / "decoded" / output.name).exists()


async def test_standalone_manual_processing_keeps_shared_output(tmp_path, monkeypatch):
    monkeypatch.setattr(taskmanager, "__file__", str(tmp_path / "tasks" / "manager.py"))
    process = Mock(pid=123)
    constructor = Mock(return_value=process)
    monkeypatch.setattr(taskmanager.mp, "Process", constructor)
    monkeypatch.setattr(taskmanager.mp, "Queue", Mock())
    manager = taskmanager.BackgroundTaskManager(type("Socket", (), {"emit": AsyncMock()})())
    monkeypatch.setattr(manager, "_monitor_task", AsyncMock())
    args = ("/recordings/capture.sigmf-data", "/decoded/capture.satdump_meteor_hrpt", "meteor_hrpt")

    task_id = await manager.start_task(func=satdump_process_recording, args=args)
    await manager._monitor_tasks[task_id]

    _, worker_args, worker_kwargs, _ = constructor.call_args.kwargs["args"]
    assert worker_args == args
    assert "observation_bundle" not in worker_kwargs
    assert manager.tasks[task_id].observation_bundle is None


@pytest.mark.parametrize("destination", ["outside", "decoded-root", "other-bundle", "symlink"])
async def test_manual_observation_processing_rejects_escaped_output(
    tmp_path, monkeypatch, destination
):
    bundle = create_observation_bundle("obs-1", {}, tmp_path)
    other = create_observation_bundle("obs-2", {}, tmp_path)
    recording = bundle / "recordings" / "capture.sigmf-data"
    recording.write_bytes(b"iq")
    decoded_root = tmp_path / "data" / "decoded"
    decoded_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = decoded_root / "linked-output"
    link.symlink_to(outside, target_is_directory=True)
    output = {
        "outside": outside / "product",
        "decoded-root": decoded_root,
        "other-bundle": other / "decoded" / "product",
        "symlink": link,
    }[destination]
    monkeypatch.setattr(taskmanager, "__file__", str(tmp_path / "tasks" / "manager.py"))
    constructor = Mock()
    monkeypatch.setattr(taskmanager.mp, "Process", constructor)
    manager = taskmanager.BackgroundTaskManager(type("Socket", (), {"emit": AsyncMock()})())

    with pytest.raises(RuntimeError, match="SatDump output directory"):
        await manager.start_task(
            func=satdump_process_recording,
            args=(str(recording), str(output), "meteor_hrpt"),
        )

    constructor.assert_not_called()
    assert recording.exists()
    assert not (outside / "product").exists()
    assert not json.loads((bundle / "manifest.json").read_text()).get("processing_tasks")


@pytest.mark.parametrize("pipeline", ["meteor_m2-x_lrpt", "meteor_hrpt"])
def test_nested_product_detail_and_thumbnail_are_owned_by_observation(tmp_path, pipeline):
    bundle = create_observation_bundle("obs-1", {"name": "METEOR"}, tmp_path)
    product = bundle / "decoded" / f"capture.satdump_{pipeline}"
    product.mkdir()
    (product / "image.png").write_bytes(b"image")
    (product / "thumbnail.jpg").write_bytes(b"thumbnail")
    (product / "capture.cadu").write_bytes(b"cadu")
    (product / "product.cbor").write_bytes(b"cbor")
    (product / "dataset.json").write_text(json.dumps({"products": ["MSU-MR"]}))
    (product / "telemetry.json").write_text(json.dumps([{"digital_tlm": {"voltage": 5}}]))
    finalize_observation_bundle(bundle, "completed")
    inventory = LibraryInventory(tmp_path)
    inventory.rebuild()
    page = inventory.query()
    assert page["total"] == 1
    assert "thumbnail.jpg" in page["items"][0]["thumbnail_url"]
    detail = inventory.detail(f"observation:{bundle.name}")
    legacy = build_observation_bundle_item(bundle)
    for payload in (detail, legacy):
        assert payload["decoded_products"][0]["pipeline"] == pipeline
        dataset = payload["decoded_products"][0]
        assert dataset["image_count"] == 1
        assert dataset["images"][0]["filename"] == "image.png"
        assert dataset["images"][0]["url"].startswith(f"/observations/{bundle.name}/decoded/")
        assert dataset["metadata"]["products"] == ["MSU-MR"]
        assert dataset["telemetry"]["digital_tlm"]["voltage"] == 5
        assert dataset["satellite_name"] == "METEOR"
        assert dataset["has_cadu"] is True
        assert "/api/observations/" in dataset["download_url"]
        assert all(
            artifact["product_path"] == f"decoded/{product.name}"
            for artifact in payload["artifacts"]
        )
        assert not any(artifact["name"] == "thumbnail.jpg" for artifact in payload["artifacts"])
    assert (
        inventory.resolve_download(
            f"observation:{bundle.name}", member=f"decoded/{product.name}/dataset.json"
        )
        == product / "dataset.json"
    )


def test_deletion_and_purge_recheck_processing_after_index_refresh(tmp_path):
    bundle = create_observation_bundle("obs-1", {}, tmp_path)
    (bundle / "decoded" / "image.png").write_bytes(b"image")
    finalize_observation_bundle(bundle, "completed")
    inventory = LibraryInventory(tmp_path)
    inventory.rebuild()
    # The snapshot is stale: a worker registered after the catalogue was built.
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["in_progress"] = True
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    result = inventory.delete([f"observation:{bundle.name}"])
    assert result["results"][0]["success"] is False
    assert "processing" in result["results"][0]["error"]
    assert inventory.purge("2100-01-01T00:00:00Z")["deleted"] == 0
    assert bundle.exists()


async def test_product_zip_keeps_complete_dataset_and_excludes_other_artifacts(
    tmp_path, monkeypatch
):
    bundle = create_observation_bundle("obs-1", {}, tmp_path)
    product = bundle / "decoded" / "capture.satdump_meteor_hrpt"
    product.mkdir()
    for name in ("dataset.json", "telemetry.json", "product.cbor", "image.png", "capture.cadu"):
        (product / name).write_bytes(b"product")
    (bundle / "recordings" / "capture.sigmf-data").write_bytes(b"iq")
    monkeypatch.setattr(startup, "observations_dir", str(bundle.parent))
    monkeypatch.setattr(startup, "_require_request_auth", AsyncMock())
    response = await startup.download_observation_bundle(
        bundle.name,
        Request({"type": "http"}),
        BackgroundTasks(),
        product=f"decoded/{product.name}",
    )
    try:
        with zipfile.ZipFile(response.path) as archive:
            assert set(archive.namelist()) == {
                "dataset.json",
                "telemetry.json",
                "product.cbor",
                "image.png",
                "capture.cadu",
            }
    finally:
        await response.background()


def _decoded_folder_download(tmp_path, monkeypatch):
    folder = tmp_path / "decoded" / "capture.satdump_meteor_hrpt"
    (folder / "nested").mkdir(parents=True)
    (folder / "image.png").write_bytes(b"image")
    (folder / "nested" / "product.cbor").write_bytes(b"product")
    monkeypatch.setattr(startup, "decoded_dir", str(folder.parent))
    return startup.download_decoded_folder(
        folder.name, Request({"type": "http"}), BackgroundTasks()
    )


def _observation_bundle_download(tmp_path, monkeypatch):
    bundle = create_observation_bundle("obs-1", {}, tmp_path)
    (bundle / "recordings" / "capture.sigmf-data").write_bytes(b"iq")
    monkeypatch.setattr(startup, "observations_dir", str(bundle.parent))
    return startup.download_observation_bundle(
        bundle.name, Request({"type": "http"}), BackgroundTasks()
    )


@pytest.mark.parametrize("download", [_decoded_folder_download, _observation_bundle_download])
async def test_folder_zip_is_built_off_the_event_loop(tmp_path, monkeypatch, download):
    builder_threads = []

    class _RecordingZip(zipfile.ZipFile):
        def write(self, *args, **kwargs):
            builder_threads.append(threading.get_ident())
            return super().write(*args, **kwargs)

    monkeypatch.setattr(startup, "_require_request_auth", AsyncMock())
    monkeypatch.setattr(startup.zipfile, "ZipFile", _RecordingZip)
    response = await download(tmp_path, monkeypatch)
    await response.background()

    # Compression must not run on the thread that serves sockets and audio.
    assert builder_threads
    assert threading.get_ident() not in builder_threads


@pytest.mark.parametrize("download", [_decoded_folder_download, _observation_bundle_download])
async def test_cancelled_folder_zip_leaves_no_archive(tmp_path, monkeypatch, download):
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    build_started = threading.Event()
    release_build = threading.Event()

    class _BlockingZip(zipfile.ZipFile):
        def write(self, *args, **kwargs):
            build_started.set()
            release_build.wait(timeout=10)
            return super().write(*args, **kwargs)

    monkeypatch.setattr(startup, "_require_request_auth", AsyncMock())
    monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))
    monkeypatch.setattr(startup.zipfile, "ZipFile", _BlockingZip)
    handler = asyncio.ensure_future(download(tmp_path, monkeypatch))
    assert await asyncio.to_thread(build_started.wait, 10)
    assert len(list(temp_dir.glob("*.zip"))) == 1

    # Cancel while the worker thread is still writing, then let it finish.
    handler.cancel()
    with pytest.raises(asyncio.CancelledError):
        await handler
    release_build.set()
    for _ in range(250):
        if not list(temp_dir.iterdir()):
            break
        await asyncio.sleep(0.02)

    assert list(temp_dir.iterdir()) == []


async def test_decoded_folder_zip_keeps_nested_files(tmp_path, monkeypatch):
    monkeypatch.setattr(startup, "_require_request_auth", AsyncMock())
    response = await _decoded_folder_download(tmp_path, monkeypatch)
    try:
        with zipfile.ZipFile(response.path) as archive:
            assert set(archive.namelist()) == {"image.png", "nested/product.cbor"}
    finally:
        await response.background()
    assert not os.path.exists(response.path)


async def test_failed_folder_zip_reports_error_and_removes_temp_file(tmp_path, monkeypatch):
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()

    class _FailingZip(zipfile.ZipFile):
        def write(self, *args, **kwargs):
            raise OSError("disk full")

    monkeypatch.setattr(startup, "_require_request_auth", AsyncMock())
    monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))
    monkeypatch.setattr(startup.zipfile, "ZipFile", _FailingZip)
    download = _decoded_folder_download(tmp_path, monkeypatch)
    with pytest.raises(HTTPException) as error:
        await download

    assert error.value.status_code == 500
    assert "disk full" in error.value.detail
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize(
    "product",
    [
        "../decoded/escape",
        "recordings/capture.satdump_meteor_hrpt",
        "decoded",
        "decoded/escape.satdump_meteor_hrpt",
    ],
)
async def test_product_zip_rejects_escape_and_symlink(tmp_path, monkeypatch, product):
    bundle = create_observation_bundle("obs-1", {}, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (bundle / "decoded" / "escape.satdump_meteor_hrpt").symlink_to(
        outside, target_is_directory=True
    )
    monkeypatch.setattr(startup, "observations_dir", str(bundle.parent))
    monkeypatch.setattr(startup, "_require_request_auth", AsyncMock())
    with pytest.raises(HTTPException) as error:
        await startup.download_observation_bundle(
            bundle.name, Request({"type": "http"}), BackgroundTasks(), product=product
        )
    assert error.value.status_code == 400
