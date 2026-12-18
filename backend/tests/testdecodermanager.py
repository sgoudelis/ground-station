import multiprocessing
import queue
import threading
import time
from types import SimpleNamespace

from pipeline.managers.decodermanager import DecoderManager
from pipeline.registries.decoderregistry import decoder_registry
from pipeline.streaming.iqbroadcaster import IQBroadcaster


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


def test_restart_preserves_the_decoder_settings(needs_decoder, tmp_path):
    """A retune restarts the decoders, and they must not go back to their defaults."""
    needs_decoder("sstv")
    broadcaster = IQBroadcaster(queue.Queue(), "sdr-1")
    process_info = {
        "data_queue": multiprocessing.Queue(),
        "decoders": {},
        "iq_broadcaster": broadcaster,
    }
    manager = DecoderManager(processes={"sdr-1": process_info}, demodulator_manager=None)
    decoders = []

    def running():
        entry = process_info["decoders"]["session-1"][1]
        decoders.append(entry["instance"])
        return entry

    try:
        assert manager.start_decoder(
            "sdr-1",
            "session-1",
            decoder_registry.get_decoder_class("sstv"),
            process_info["data_queue"],
            vfo=1,
            output_dir=str(tmp_path),
            transmitter={"description": "SSTV downlink"},
            decoder_param_overrides={"sstv_mode": "robot36"},
        )
        first = running()["config"]
        assert first.sstv_mode == "robot36"

        # The second restart starts from what the first one stored.
        for _ in range(2):
            assert manager._restart_decoder("sdr-1", "session-1", 1, running())
            assert vars(running()["config"]) == vars(first)
        assert len(set(decoders)) == 3
    finally:
        broadcaster.stop()
        for decoder in decoders:
            if decoder.is_alive():
                decoder.kill()
            decoder.join(timeout=5)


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


def test_force_kill_is_deferred_while_the_decoder_is_writing(monkeypatch):
    manager = DecoderManager(processes={}, demodulator_manager=None)
    manager.OUTPUT_QUEUE_LOCK_TIMEOUT_SECONDS = 0.05
    write_lock = threading.Lock()
    write_lock.acquire()  # Never released: the decoder is blocked in a write.
    killed = []
    monkeypatch.setattr(manager, "_kill_process_tree", lambda *_args: killed.append(True))
    decoder = SimpleNamespace(data_queue=SimpleNamespace(_wlock=write_lock), pid=None)

    assert manager._force_kill_process(decoder, "DemoDecoder") is False
    assert killed == []

    # Teardown: nothing reads the queue any more, so the lock is not needed.
    assert manager._force_kill_process(decoder, "DemoDecoder", defer_if_writer_busy=False) is True
    assert killed == [True]
    # The lock belongs to the writer; the manager must not release it.
    assert write_lock.locked()


class _FakeDecoder:
    """A decoder process whose liveness the test controls."""

    def __init__(self, write_lock):
        self.data_queue = SimpleNamespace(_wlock=write_lock)
        self.pid = None
        self.alive = True

    def is_alive(self):
        return self.alive

    def stop(self):
        pass  # Ignored: the decoder is stuck in a queue write.

    def join(self, timeout=None):
        pass


def test_kill_is_retried_until_the_write_completes(monkeypatch):
    process_info = {}
    manager = DecoderManager(processes={"sdr": process_info}, demodulator_manager=None)
    manager.OUTPUT_QUEUE_LOCK_TIMEOUT_SECONDS = 0.02
    write_lock = threading.Lock()
    decoder = _FakeDecoder(write_lock)
    kills = []

    def kill(proc, _name):
        kills.append(write_lock.locked())
        proc.alive = False

    monkeypatch.setattr(manager, "_kill_process_tree", kill)

    write_lock.acquire()  # The decoder is blocked in a queue write.
    releaser = threading.Timer(0.3, write_lock.release)  # The reader drains the pipe.
    releaser.start()
    started = time.monotonic()
    manager._kill_decoder_when_idle(decoder, "DemoDecoder", "sdr", process_info)
    releaser.join()

    # Several lock timeouts passed without a kill; the one kill held the lock.
    assert time.monotonic() - started >= 0.3
    assert kills == [True]
    assert not write_lock.locked()


def test_kill_does_not_wait_for_the_lock_after_sdr_teardown(monkeypatch):
    process_info = {}
    processes = {"sdr": process_info}
    manager = DecoderManager(processes=processes, demodulator_manager=None)
    manager.OUTPUT_QUEUE_LOCK_TIMEOUT_SECONDS = 0.02
    write_lock = threading.Lock()
    write_lock.acquire()  # Blocked forever: the queue reader is gone.
    decoder = _FakeDecoder(write_lock)
    kills = []

    def kill(proc, _name):
        kills.append(True)
        proc.alive = False

    monkeypatch.setattr(manager, "_kill_process_tree", kill)
    # Teardown unregisters the SDR while the kill is pending.
    threading.Timer(0.1, processes.clear).start()

    manager._kill_decoder_when_idle(decoder, "DemoDecoder", "sdr", process_info)

    assert kills == [True]


def _write_oversized_message(queue, payload_size):
    """Child process: one message far larger than the pipe buffer, then idle."""
    queue.put(b"x" * payload_size)
    time.sleep(60)


def test_queue_stays_readable_when_a_kill_times_out_mid_write():
    """Uses a real queue: a kill deferred on timeout must leave the pipe intact."""
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    payload_size = 8 * 1024 * 1024
    decoder = context.Process(target=_write_oversized_message, args=(queue, payload_size))
    decoder.start()
    process_info = {}
    manager = DecoderManager(processes={"sdr": process_info}, demodulator_manager=None)
    manager.OUTPUT_QUEUE_LOCK_TIMEOUT_SECONDS = 0.2
    try:
        decoder.data_queue = queue
        # Nobody reads yet, so the child fills the pipe and blocks holding the lock.
        deadline = time.monotonic() + 30
        while queue._wlock.acquire(block=False):
            queue._wlock.release()
            assert time.monotonic() < deadline, "the child never started writing"
            time.sleep(0.05)

        assert manager._force_kill_process(decoder, "DemoDecoder") is False
        assert decoder.is_alive()

        # The interrupted message arrives whole, and so does one sent after it.
        assert len(queue.get(timeout=30)) == payload_size
        queue.put("after the timeout")
        assert queue.get(timeout=10) == "after the timeout"

        # With the write finished the pending kill goes through.
        manager._kill_decoder_when_idle(decoder, "DemoDecoder", "sdr", process_info)
        assert not decoder.is_alive()
        queue.put("after the kill")
        assert queue.get(timeout=10) == "after the kill"
    finally:
        if decoder.is_alive():
            decoder.kill()
        decoder.join(timeout=5)


def _pending_restart(monkeypatch, kill):
    """A manager whose decoder is blocked in a queue write, plus a restart running in a thread."""

    class DemoDecoder(_FakeDecoder):
        pass

    write_lock = threading.Lock()
    write_lock.acquire()  # The decoder is blocked in a queue write.
    decoder = DemoDecoder(write_lock)
    entry = {"instance": decoder, "decoder_type": "DemoDecoder", "config": object()}
    process_info = {"data_queue": object(), "decoders": {"session": {1: entry}}}
    manager = DecoderManager(processes={"sdr": process_info}, demodulator_manager=None)
    manager.OUTPUT_QUEUE_LOCK_TIMEOUT_SECONDS = 0.02
    started = []
    deferred = threading.Event()

    def deferred_kill(proc, name, **kwargs):
        if not original_force_kill(proc, name, **kwargs):
            deferred.set()
            return False
        return True

    original_force_kill = manager._force_kill_process
    monkeypatch.setattr(manager, "_force_kill_process", deferred_kill)
    monkeypatch.setattr(manager, "_kill_process_tree", kill)
    monkeypatch.setattr(manager, "start_decoder", lambda **kwargs: started.append(kwargs) or True)
    monkeypatch.setattr(decoder_registry, "list_decoders", lambda: ["demo"])
    monkeypatch.setattr(decoder_registry, "get_decoder_class", lambda _name: DemoDecoder)

    result = []
    restart = threading.Thread(
        target=lambda: result.append(manager._restart_decoder("sdr", "session", 1, entry))
    )
    restart.start()
    assert deferred.wait(timeout=5), "the kill was never deferred"
    return manager, process_info, write_lock, restart, result, started


def _exit_on_kill(proc, _name):
    proc.alive = False


def test_stop_while_the_kill_is_deferred_cancels_the_restart(monkeypatch):
    manager, _info, write_lock, restart, result, started = _pending_restart(
        monkeypatch, _exit_on_kill
    )

    # The user stops the decoder while the restart waits for the writer lock.
    assert manager.stop_decoder("sdr", "session", 1) is True
    write_lock.release()  # The reader drains the pipe; the pending kill goes through.
    restart.join(timeout=5)

    assert result == [False]
    assert started == []


def test_replacement_while_the_kill_is_deferred_cancels_the_restart(monkeypatch):
    manager, process_info, write_lock, restart, result, started = _pending_restart(
        monkeypatch, _exit_on_kill
    )

    # Another start took over the VFO while the restart was waiting.
    newer_entry = {"instance": _FakeDecoder(threading.Lock())}
    process_info["decoders"]["session"][1] = newer_entry
    write_lock.release()
    restart.join(timeout=5)

    assert result == [False]
    assert started == []
    assert process_info["decoders"]["session"][1] is newer_entry


def test_restart_does_not_start_a_replacement_while_the_original_is_alive(monkeypatch):
    # The kill is attempted but the process survives it.
    _manager, _info, write_lock, restart, result, started = _pending_restart(
        monkeypatch, lambda _proc, _name: None
    )

    write_lock.release()
    restart.join(timeout=5)

    assert result == [False]
    assert started == []


def test_restart_starts_the_replacement_once_the_original_has_exited(monkeypatch):
    _manager, process_info, write_lock, restart, result, started = _pending_restart(
        monkeypatch, _exit_on_kill
    )

    write_lock.release()
    restart.join(timeout=5)

    assert result == [True]
    assert len(started) == 1
    assert process_info["decoders"] == {}
