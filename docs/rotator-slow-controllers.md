# Rotators behind slow or unreliable controllers

Ground Station talks to antenna rotators through Hamlib `rotctld`. Most controllers
answer every position query promptly, but some low-cost GS-232 interfaces do not.
Two behaviours have been observed in the field, for example with an RTC-200
interface driving a Yaesu G-5500:

1. **Occasional garbled or late position replies.** The controller sometimes answers a
   `C2` position query late, and Hamlib reports `RPRT -8` (protocol error) or
   `RPRT -5` (timeout) for that single read. The next read succeeds.
2. **Move commands dropped after a query.** A `W` (Hamlib `P`) move command that
   reaches the controller within roughly one second of a `C2` query is silently
   discarded. The same command sent after a short silence is always executed.

Before this change, the first behaviour made Ground Station close the rotator
connection on a single failed read, so tracking stopped until the operator pressed
CONNECT again. The second behaviour meant that during tracking the rotator never moved,
although `rotctld` received and accepted every move command.

## What Ground Station can do

All of the following is **opt-in**. With none of the variables below set, the rotator
code behaves exactly as before: same commands, same timing, same errors and log messages.

- **Retry transient position errors.** When `GS_ROTATOR_POSITION_RETRIES` is greater
  than zero, a position read that returns `RPRT -8` or `RPRT -5` is repeated up to that
  many times, with a pause of `GS_ROTATOR_POSITION_RETRY_DELAY` seconds. An `RPRT`
  line is a complete reply, so the TCP stream stays in sync and retrying is safe. The
  last attempt uses the original error handling, so a persistent failure is reported
  exactly as before. With retries enabled, the connect-time ping also accepts these two
  codes, because they prove that `rotctld` is answering.
- **Quiet period before move commands.** When
  `GS_ROTATOR_MOVE_QUIET_SECONDS` is greater than zero, the controller waits until that
  many seconds have passed since the previous command before sending `P` (tracking
  moves, manual moves and coordinate parking). The wait happens while the device lock
  is held, so no position poll can slip in between.
- **Slower position polling.** The station hardware worker polls the rotator position
  every `GS_ROTATOR_POLL_SECONDS` seconds (minimum and default 1, as before).

## Environment variables

| Variable | Default | Effect |
|---|---|---|
| `GS_ROTATOR_POSITION_RETRIES` | `0` | Extra attempts for a position read that fails with `RPRT -8` or `RPRT -5`. `0` disables retries. |
| `GS_ROTATOR_POSITION_RETRY_DELAY` | `0.3` | Seconds between those attempts. |
| `GS_ROTATOR_MOVE_QUIET_SECONDS` | `0` | Minimum silence on the rotator connection before a move command. `0` disables the wait. |
| `GS_ROTATOR_POLL_SECONDS` | `1` | Position polling interval of the hardware worker. Values below 1 are raised to 1. |

Invalid values are ignored and the default is used. The variables are read when the
rotator controller or hardware worker starts, so restart the container after changing
them. With Docker, pass them with `-e`:

```bash
docker run ... \
  -e GS_ROTATOR_POSITION_RETRIES=3 \
  -e GS_ROTATOR_MOVE_QUIET_SECONDS=1.5 \
  ghcr.io/sgoudelis/ground-station:<version>
```

## Recommended settings for an RTC-200 (GS-232B)

- Start `rotctld` with Hamlib defaults: `rotctld -m 603 -r <serial port> -s 9600 -t 4533`.
  Custom `-C timeout=...,post_write_delay=...` values made the RTC-200 lose its first
  reply on every query, so each read took about 2 s instead of 0.2 s.
- `GS_ROTATOR_POSITION_RETRIES=3`. Transient `RPRT -8` reads then recover on the
  first retry instead of dropping the rotator connection.
- `GS_ROTATOR_MOVE_QUIET_SECONDS=1.5`. In tests, gaps of 1 s and more were always
  executed, while shorter gaps were dropped unpredictably.
- In the rotator settings: disable **Controller supports Stop** (the RTC-200 ignores
  `S`), enable **Override native park position** with explicit coordinates (it ignores
  `K`), set the azimuth and elevation deadband to 2–3° (readings jitter by 1° at rest)
  and use a few seconds of tracking lead to absorb the extra latency.

## Diagnosing a similar controller

With `rotctld` running, these two commands distinguish the cases:

```bash
# Move only: should always work
echo "P 160 15" | rotctl -m 2 -r 127.0.0.1:4533

# Moves sent right after queries, as during tracking
(for az in 160 150 160 150; do echo p; echo "P $az 15"; sleep 8; echo p; done) \
  | rotctl -m 2 -r 127.0.0.1:4533
```

If the first command moves the rotator but the second sequence does not, the controller
drops moves that follow a query, and `GS_ROTATOR_MOVE_QUIET_SECONDS` should be set.
