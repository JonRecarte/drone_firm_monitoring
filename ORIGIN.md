# Where the code comes from

`drone_firm_monitoring` includes copies of two projects. This page lists where each part
comes from and what was changed, so it can be compared with the original.

| Folder | Origin | Version copied |
|---|---|---|
| `engine/bridge/`, `engine/scripts/renode_monitor.py`, `engine/scripts/monitor_cf.py` | [CF_renode_emulator](https://github.com/danielalaez/CF_renode_emulator) (Dani, `danielalaez`) | commit `fdb018b` (2026-10-23) |
| `examples/protos/` (`Crazyflie.proto` and `meshes/`) | Same repository; official Cyberbotics/Bitcraze model, "licensed for use only with Webots" | commit `fdb018b` |
| `examples/worlds/` | Based on `webots/worlds/cf_hover.wbt` from the same repository | commit `fdb018b` |
| `monitoring/` | [drone-monitoring](https://github.com/JonRecarte/drone-monitoring) (Jon, `JonRecarte`) | commit `e8dcd06` |
| `monitoring/tests/data/cf_bridge_smoke_jsonl_example.txt` | Example flight log by Dani (2026-10-23) | — |

## Changes from the original

In `engine/` (compared with `CF_renode_emulator@fdb018b`):

- `scripts/monitor_cf.py`: RAM addresses updated to `crazyflie-firmware@b48aba18`. At run
  time they are replaced by those in the firmware profile (`scripts/firmware_profile.py`).
  Struct offsets are unchanged (checked with `gdb ptype /o`).
- `bridge/webots_renode_bridge.py`:
  - `--gate-timeout` option (how long to wait for the firmware to boot; default 180 s, as
    before).
  - The altitude PD+I runs in simulated time (Webots `robot.getTime()`) instead of wall
    time, so its gains no longer depend on how fast the machine is (agreed with Dani,
    2026-11-02). The gains were converted so the drone behaves as before on the machine
    where the original ones were tuned (0.31 simulated seconds per wall second): `kd`
    1.10 → 0.341, `ki` 0.04 → 0.129, integrator limit 1 → 0.31 m·s, vz clamp
    2.5 → 8.06 m/s. New options `--alt-i-limit` and `--alt-vz-limit`. The first cycle no
    longer takes the boot wait as its `dt`, which used to start the integrator saturated.
    With FakePlant (no Webots clock) the controller still uses wall time, but with the new
    gains, so FakePlant flights are not comparable with older ones. `dfm` does not use
    FakePlant.
- `bridge/webots_io.py`: `unstick_for_takeoff` keeps the drone's own `x, y`. It used to move
  it to `(0, 0)`, which piled up several drones in the same spot.

Since version 0.2 (lockstep):

- **Sensor values reach the firmware.** The bridge used to send them with Python's default
  formatting, which writes small values in scientific notation (`-1.2e-18`). Renode's
  monitor splits that into two arguments, the command fails, and the bridge ignored the
  reply, so the firmware only ever saw the resting sample from boot. All numbers now go
  with fixed decimals (`bridge/renode_io.py`).
- **Lockstep** (`--sync lockstep`, the default in `dfm`): on every step Webots advances one
  physics step with the current motors, and one monitor command (`lockstep_step` in
  `scripts/monitor_cf.py`) sets the sensor sample and the setpoint, runs exactly that much
  firmware time with `Emulation.RunFor`, and returns the motors. No take-off teleport in
  this mode. The original free-running mode remains as `--sync clock`.
- **Sensor queues.** Renode's BMI088 and BMP388 models queue every sample; during boot the
  queue reached 11.4 s of delay. Each new sample now replaces the queued ones.
- **Gyro offset.** The firmware's gyro self-test fails on exactly (0, 0, 0), so every gyro
  sample carries a small constant offset, like a real BMI088; the firmware calibrates it.
- **Yaw sign.** The Webots model and the firmware disagree on the sign of yaw (roll and
  pitch agree); the bridge mirrors the yaw rate and the yaw setpoint.
- **Monitor client** (`scripts/renode_monitor.py`): an optional fast mode that returns at
  the prompt (used in lockstep), and each query no longer re-reads the whole session.
- **Renode configuration** (`scripts/renode.config`, mounted by `dfm`): the monitor history
  goes to `/dev/null`, because Renode rewrote the whole history file after every command.
- **Timing fields** in the telemetry (`t_*_ms`, `rn_*`): where the time of each step goes.
- **Firmware resources** (`resources` in `scripts/monitor_cf.py`, `--resources-ms` in the bridge,
  on by default in `dfm`): with Renode paused between steps, the bridge reads from the firmware's
  RAM the instructions executed, every FreeRTOS task with its CPU time (`ulRunTimeCounter`, which
  the stock firmware already keeps) and unused stack, and the heap. It only reads RAM, so the
  flight is bit-identical with or without it (checked over 15 000 steps).
- **Firmware log variables** (`engine/firmware/log_<version>.tsv`, `logvars` in
  `scripts/monitor_cf.py`, `--logvars` in the bridge, on by default in `dfm`): the ~530 log
  variables of the firmware that live in RAM (attitude estimate, controller and PID terms, sensors as
  the firmware sees them, supervisor…), taken from the ELF's log table with gdb and read the same
  way, with Renode paused. `dfm` only reads them if the table belongs to the exact firmware in the
  image (same sha256).
- **Barometer units** (`scripts/monitor_cf.py`): Renode's BMP388 model copies whatever it is fed
  straight into its data registers ("FIXME add conversion"), i.e. it expects the chip's raw ADC
  readings, but the bridge fed Pa and °C. The firmware read 1375.8 hPa and −123 °C for 101 318 Pa
  and 25 °C, and estimated −2573 m. Every sample is now converted to the raw readings a real chip
  would give, inverting Bosch's compensation (the firmware's `bmp3.c`) with the calibration the
  model exposes (error below 0.03 Pa from 90 to 110 kPa and 0 to 40 °C).
- **Ground truth** (`bridge/webots_io.py`): in lockstep every step stores Webots' position and
  attitude (`truth_x`, `truth_y`, `truth_roll`, `truth_pitch`, `truth_yaw`, in Webots' frame) to
  compare with the firmware's estimate. It only reads devices the world already has.
- **Attitude doublets** (`--doublet-deg` and friends; `doublet_deg` in `dfm`, off by default):
  +A degrees of roll (then pitch) for half a second and −A for the next half, to see how the drone
  and its estimate respond.
- **World checks**: in lockstep the bridge warns if the physics step is above 4 ms or the
  propeller motors are too slow (`maxTorque` below 100).
- `image/entrypoint.py` is mounted by `dfm` from the repo; with `DFM_START_PAUSED=1` it
  does not start the machine, so in lockstep the firmware only runs when the bridge
  advances it.
- `examples/protos/Crazyflie.proto`: `torqueConstants` 2.4e-06 → 2.386e-07 (the real yaw
  torque per thrust, from CrazyS / Förster 2015) and `maxTorque` 30 → 300 (rotors respond
  in ~24 ms instead of ~200 ms). The example worlds use `basicTimeStep 2`.

In `monitoring/` (compared with `drone-monitoring@e8dcd06`):

- Everything translated to English: messages and help of `bridge_to_influx.py` (the
  summary line now reads `lines=… cycles=… invalid=… non_finite_values=…`), comments,
  and the dashboard's titles, descriptions and column names. The code, the InfluxDB
  schema and the dashboard layout are unchanged.
- `tests/test_bridge_to_influx.py`: the example log is read from `tests/data/`.
- `grafana/build_dashboard.py`: **Drone** selector (`drone` tag), one line per drone in
  every chart and one value per drone in the summary; points without the tag show up as
  `(untagged)`. The **Session** selector was removed. Time-series panels that used three
  fixed decimals now use automatic ones, so an axis reads `12.5 m` instead of `12.500 m`.
- Since version 0.2.2, three new sections at the top of the dashboard:
  - **Firmware resources**: CPU load and instructions (marked *uncalibrated*), tightest stack,
    heap, number of tasks and the firmware's own sensor-to-motor latency (log
    `stabilizer.intToOut`, in firmware microseconds, *uncalibrated*), each as a figure with its
    worst value in the range and its chart right below; then the CPU share and the unused stack of each FreeRTOS task (with the task's
    full name), and the cost of each read.
  - **Firmware vs reality**: each panel pairs what the firmware reads or estimates (its own log
    variables) with the truth (what the bridge sent, or what Webots says): gyroscope,
    accelerometer, barometer, roll, pitch, yaw, altitude, vertical speed, and motors, with the
    largest gap of the motor chain. Pitch and yaw are shown with the firmware's sign flipped
    (legacy pitch convention; mirrored yaw), and the altitude estimate shifted by its mean
    difference from Webots (the firmware uses a fixed 1015.7 hPa reference). It ends with the
    firmware clock minus the simulation clock (constant in lockstep), the thrust command sent
    against the one the firmware received, where the time of each step goes on the host, and
    the firmware supervisor's state (armed, can fly, flying, tumbled, locked, crashed).
  - **Firmware internals**: more of the firmware's log variables, without a truth to compare
    with: the gyroscope's raw register counts, the largest variance the firmware measured while
    calibrating the gyro bias (0 = the emulated sensor has no noise), the supervisor's
    acceleration norm, the P, I and D terms of the rate PID per axis, the attitude PID's P and
    I terms, and the commands the controller hands to the motor mixer. They are snapshots
    taken every 100 ms of simulated time, so a fast tremor shows as scattered points.
- Since version 0.2.2, the **Sensors · plant → firmware** section is gone: its gyroscope,
  accelerometer and pressure charts are now part of *Firmware vs reality*, next to what the
  firmware read. Descriptions that still explained the old clock mode now describe lockstep.

## Not copied

- `dfm`, `config.example.toml`, `image/` (`Dockerfile` and `entrypoint.py`) and
  `engine/scripts/firmware_profile.py` are new in this project.
- The image builds, unmodified and at the versions pinned in `image/Dockerfile`:
  [crazyflie-firmware](https://github.com/bitcraze/crazyflie-firmware) `2026.08`
  (`54f31e24`; `cf2.elf` sha256 `7c27a4cc…`),
  [Bitcraze's Renode](https://github.com/bitcraze/renode) `975de43`,
  `renode-infrastructure` `c9c51b2d` and `renode-resources` `7b7d316`.
- The `.resc` in `image/entrypoint.py` is the one `scripts/run_first_test.sh` generated in
  CF_renode_emulator.

## Licence

This repository is MIT-licensed (`LICENSE`). The image also contains the Crazyflie
firmware (GPL-3.0) and Renode (MIT); see the third-party section of `LICENSE`.
