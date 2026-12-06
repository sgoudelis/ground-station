import threading
import time
from types import SimpleNamespace

from pipeline.managers.decodermanager import DecoderManager
from pipeline.registries.decoderregistry import decoder_registry


def test_restart_preserves_decoder_output_directory(monkeypatch):
    """A restart must not move an automated observation back to data/decoded."""

    class DemoDecoder:
        pass

    manager = DecoderManager(
        processes={"sdr-1": {"data_queue": object(), "decoders": {}}},
        demodulator_manager=None,
    )
    captured_kwargs = {}

    monkeypatch.setattr(decoder_registry, "list_decoders", lambda: ["demo"])
    monkeypatch.setattr(decoder_registry, "get_decoder_class", lambda _name: DemoDecoder)
    monkeypatch.setattr(
        manager,
        "start_decoder",
        lambda **kwargs: captured_kwargs.update(kwargs) or True,
    )

    restarted = manager._restart_decoder(
        "sdr-1",
        "internal:observation-1",
        1,
        {
            "decoder_type": "DemoDecoder",
            "config": object(),
            "output_dir": "/tmp/ISS_20260803_120000.gsobs/decoded",
        },
    )

    assert restarted is True
    assert captured_kwargs["output_dir"] == "/tmp/ISS_20260803_120000.gsobs/decoded"


def test_force_kill_waits_for_the_decoder_to_finish_writing(monkeypatch):
    """A decoder killed mid-write would strand the queue shared by the whole SDR."""
    manager = DecoderManager(processes={}, demodulator_manager=None)
    write_lock = threading.Lock()
    events = []
    decoder = SimpleNamespace(data_queue=SimpleNamespace(_wlock=write_lock), pid=None)

    def kill(_proc, _name):
        events.append("killed")
        # The manager must own the writer lock for the whole kill.
        assert write_lock.locked()

    monkeypatch.setattr(manager, "_kill_process_tree", kill)

    def finish_writing():
        time.sleep(0.1)
        events.append("write finished")
        write_lock.release()

    write_lock.acquire()  # The decoder is in the middle of a queue write.
    writer = threading.Thread(target=finish_writing)
    writer.start()
    manager._force_kill_process(decoder, "DemoDecoder")
    writer.join()

    assert events == ["write finished", "killed"]
    assert not write_lock.locked()


def test_force_kill_still_kills_a_decoder_stuck_in_a_write(monkeypatch):
    manager = DecoderManager(processes={}, demodulator_manager=None)
    manager.OUTPUT_QUEUE_LOCK_TIMEOUT_SECONDS = 0.05
    write_lock = threading.Lock()
    write_lock.acquire()  # Never released: the decoder hung while writing.
    killed = []
    monkeypatch.setattr(manager, "_kill_process_tree", lambda *_args: killed.append(True))

    manager._force_kill_process(
        SimpleNamespace(data_queue=SimpleNamespace(_wlock=write_lock), pid=None), "DemoDecoder"
    )

    assert killed == [True]
    # The lock belongs to the dead writer; the manager must not release it.
    assert write_lock.locked()
