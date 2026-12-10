"""Generates dashboards/crazyflie_bridge.json.

    python3 build_dashboard.py              # writes next to this script
    python3 build_dashboard.py other.json   # or to the given path

The provisioned JSON is the output of this script: to add a panel (e.g. when
the bridge telemetry grows) edit it here and regenerate. Changes made by hand
in the Grafana UI are lost when regenerating.
"""
import json
import sys
from pathlib import Path

DS = {"type": "influxdb", "uid": "influx-drones"}
# Validated categorical palette (dark theme), in fixed order: blue, orange, aqua, yellow.
C = ["#3987e5", "#d95926", "#199e70", "#c98500"]
MUTED = "#898781"

# dfm tags every point with `drone`. Older flights do not have it and show up as UNTAGGED.
UNTAGGED = "(untagged)"
DRONE = '(if exists r.drone then r.drone else "' + UNTAGGED + '")'
DRONE_FILTER = "  |> filter(fn: (r) => contains(value: " + DRONE + ", set: ${drone:json}))\n"
# `r with`: a record with only `_value` drops the untagged points.
WITH_DRONE = "  |> map(fn: (r) => ({r with drone: " + DRONE + "}))\n"


def series_q(field, measurement="bridge_cycle", fn="mean"):
    return (
        "from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        f'  |> filter(fn: (r) => r._measurement == "{measurement}" and r._field == "{field}")\n'
        + DRONE_FILTER +
        f"  |> aggregateWindow(every: v.windowPeriod, fn: {fn}, createEmpty: false)\n"
        + WITH_DRONE +
        '  |> group(columns: ["_field", "drone"])\n'
        '  |> sort(columns: ["_time"])\n'
        '  |> keep(columns: ["_time", "_value", "_field", "drone"])'
    )


def cmp_q(field, scale=None, relative=False):
    """Like series_q, for the "Firmware vs reality" panels: optionally scaled (scale is a Flux operation such as
    "* 1000.0" or "/ 65535.0", to put the firmware's and Webots' values in the same unit or sign convention;
    Flux has no exponent notation, so no Python floats here) and/or relative to the first value of each session
    in the range (difference + cumulativeSum = value − first value)."""
    q = ("from(bucket: v.defaultBucket)\n"
         "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
         f'  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field == "{field}")\n'
         + DRONE_FILTER +
         "  |> aggregateWindow(every: v.windowPeriod, fn: mean, createEmpty: false)\n")
    if scale is not None:
        q += f"  |> map(fn: (r) => ({{r with _value: r._value {scale}}}))\n"
    if relative:
        q += "  |> difference()\n  |> cumulativeSum()\n"
    return q + (WITH_DRONE +
                '  |> group(columns: ["_field", "drone"])\n'
                '  |> sort(columns: ["_time"])\n'
                '  |> keep(columns: ["_time", "_value", "_field", "drone"])')


def alt_fw_q():
    """Firmware altitude estimate shifted by its mean difference from Webots' altitude over the firmware reads in the
    range (per drone). The firmware measures height above a fixed 1015.7 hPa reference, ~21 m above Webots' zero."""
    return (
        "data = from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and (r._field == "alt" or r._field == "log_stateEstimate.z"))\n'
        + DRONE_FILTER + WITH_DRONE +
        '  |> group(columns: ["drone"])\n'
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
        '  |> filter(fn: (r) => exists r["log_stateEstimate.z"] and exists r.alt)\n'
        'off = data |> map(fn: (r) => ({drone: r.drone, _value: r["log_stateEstimate.z"] - r.alt})) |> mean()\n'
        'join(tables: {d: data, o: off}, on: ["drone"])\n'
        '  |> map(fn: (r) => ({_time: r._time, drone: r.drone, _field: "log_stateEstimate.z",'
        ' _value: r["log_stateEstimate.z"] - r._value}))\n'
        '  |> group(columns: ["_field", "drone"])\n'
        '  |> sort(columns: ["_time"])'
    )


def clock_offset_q():
    """Firmware clock (fw_t, Renode virtual time) minus Webots' simulation clock, per step and drone. In lockstep
    both advance by exactly the same amount every step, so this is a flat line."""
    return (
        "from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and (r._field == "fw_t" or r._field == "sim"))\n'
        + DRONE_FILTER + WITH_DRONE +
        '  |> group(columns: ["drone"])\n'
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
        "  |> filter(fn: (r) => exists r.fw_t and exists r.sim)\n"
        '  |> map(fn: (r) => ({_time: r._time, drone: r.drone, _field: "clock", _value: r.fw_t - r.sim}))\n'
        '  |> group(columns: ["_field", "drone"])\n'
        "  |> aggregateWindow(every: v.windowPeriod, fn: mean, createEmpty: false)\n"
        '  |> sort(columns: ["_time"])'
    )


# Bits of the firmware supervisor's infoBitfield (supervisor.c, log supervisor.info).
SUPERVISOR_BITS = [("Armed", 1, C[2]), ("Can fly", 3, C[2]), ("Flying", 4, C[2]),
                   ("Tumbled", 5, C[1]), ("Locked", 6, C[1]), ("Crashed", 7, C[1])]


def supervisor_bit_q(bit):
    return (
        "from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field == "log_supervisor.info")\n'
        + DRONE_FILTER +
        "  |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)\n"
        f"  |> map(fn: (r) => ({{r with _value: float(v: (int(v: r._value) / {1 << bit}) % 2)}}))\n"
        + WITH_DRONE +
        '  |> group(columns: ["_field", "drone"])\n'
        '  |> sort(columns: ["_time"])\n'
        '  |> keep(columns: ["_time", "_value", "_field", "drone"])'
    )


def motor_gap_q():
    """Largest |firmware motor output − value applied in Webots| over the firmware log reads, in PWM counts."""
    g = [f'math.abs(x: r["log_motor.m{i}"] - r.m{i} * 65535.0)' for i in range(1, 5)]
    return (
        'import "math"\n'
        "from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field =~ /^(m[1-4]|log_motor\\.m[1-4])$/)\n'
        + DRONE_FILTER + WITH_DRONE +
        '  |> group(columns: ["drone"])\n'
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
        '  |> filter(fn: (r) => exists r["log_motor.m1"] and exists r.m1)\n'
        f"  |> map(fn: (r) => ({{drone: r.drone, _value: math.mMax(x: math.mMax(x: {g[0]}, y: {g[1]}),"
        f" y: math.mMax(x: {g[2]}, y: {g[3]}))}}))\n" +
        "  |> max()\n"
        '  |> keep(columns: ["_value", "drone"])'
    )


def stat_q(field, reducer):
    tail = {
        "last": '  |> group(columns: ["drone"])\n  |> sort(columns: ["_time"])\n  |> last()',
        "mean": '  |> group(columns: ["drone"])\n  |> mean()',
        "count": '  |> group(columns: ["drone"])\n  |> count()',
        "max": '  |> group(columns: ["drone"])\n  |> max()',
        "min": '  |> group(columns: ["drone"])\n  |> min()',
    }[reducer]
    return (
        "from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        f'  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field == "{field}")\n'
        + DRONE_FILTER + WITH_DRONE + tail + '\n  |> keep(columns: ["_value", "drone"])'
    )


def overall_q(kind):
    """Whole-range rate per drone, from the per-step times the ingester derives (gaps between flights are
    not counted): 'loop' = steps / Σdt_wall; 'speed' = Σdt_sim / Σdt_wall."""
    q = ("from(bucket: v.defaultBucket)\n"
         "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
         '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and (r._field == "dt_wall" or r._field == "dt_sim"))\n'
         + DRONE_FILTER + WITH_DRONE +
         '  |> group(columns: ["drone"])\n'
         '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
         "  |> filter(fn: (r) => exists r.dt_wall and exists r.dt_sim)\n"
         "  |> reduce(fn: (r, accumulator) => ({n: accumulator.n + 1.0, s: accumulator.s + r.dt_sim,"
         " w: accumulator.w + r.dt_wall}), identity: {n: 0.0, s: 0.0, w: 0.0})\n")
    value = "r.n / r.w" if kind == "loop" else "r.s / r.w"
    return q + f"  |> map(fn: (r) => ({{drone: r.drone, _value: {value}}}))\n" + '  |> group(columns: ["drone"])'


EVENTS_Q = (
    "from(bucket: v.defaultBucket)\n"
    "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
    '  |> filter(fn: (r) => r._measurement == "bridge_event" and r._field == "detail")\n'
    + DRONE_FILTER + WITH_DRONE +
    "  |> group()\n"
    '  |> sort(columns: ["_time"])\n'
    '  |> keep(columns: ["_time", "drone", "session", "kind", "_value"])\n'
    '  |> rename(columns: {_value: "detail", kind: "event"})'
)


DRONE_VAR_Q = (
    "from(bucket: v.defaultBucket)\n"
    "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
    '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field == "cycle")\n'
    "  |> map(fn: (r) => ({r with _value: " + DRONE + "}))\n"
    "  |> group()\n"
    '  |> distinct(column: "_value")'
)


# ---------------------------------------------------------------- Firmware resources (queries)
# The bridge reads them from the firmware's RAM with Renode paused (`resources_ms`), so reading them
# does not change the flight. Fields: res_task_<TASK>_share_pct / _stack_free_b / _cpu_us, and
# res_cpu_load_pct, res_ins_mps, res_stack_free_min_b, res_heap_free_b, res_heap_min_free_b.
TASK_OF = ('  |> map(fn: (r) => ({r with _field: strings.trimSuffix(v: strings.trimPrefix(v: r._field, '
           'prefix: "res_task_"), suffix: "%s")}))\n')


# FreeRTOS keeps only the first 9 characters of a task name; these are the full names in the firmware.
FULL_TASK = {"RATE_SUPE": "RATE_SUPERVISOR", "STABILIZE": "STABILIZER", "SUPERVISO": "SUPERVISOR",
             "PASSTHROU": "PASSTHROUGH", "PLATFORM_": "PLATFORM-SRV"}
FULL_NAME = ("  |> map(fn: (r) => ({r with _field: "
             + "".join(f'if r._field == "{k}" then "{v}" else ' for k, v in FULL_TASK.items())
             + "r._field}))\n")


def tasks_range_q():
    """Fewest and most FreeRTOS tasks in the range, as text ("21", or "20–21" if it changed)."""
    return (
        "data = from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field == "res_tasks_found")\n'
        + DRONE_FILTER + WITH_DRONE +
        '  |> group(columns: ["drone"])\n'
        'lo = data |> min() |> keep(columns: ["_value", "drone"])\n'
        'hi = data |> max() |> keep(columns: ["_value", "drone"])\n'
        'join(tables: {lo: lo, hi: hi}, on: ["drone"])\n'
        "  |> map(fn: (r) => ({drone: r.drone, _value: if r._value_lo == r._value_hi"
        " then string(v: int(v: r._value_lo))"
        ' else string(v: int(v: r._value_lo)) + "–" + string(v: int(v: r._value_hi))}))\n'
        '  |> group(columns: ["drone"])'
    )


def task_series_q(suffix, exclude_idle=False, only_used=False, fn="mean"):
    """One series per FreeRTOS task (and drone) of res_task_<TASK><suffix>. only_used leaves out
    the tasks whose value stays at 0 in the range."""
    idle = f' and r._field != "res_task_IDLE{suffix}"' if exclude_idle else ""
    q = (
        'import "strings"\n'
        "data = from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        f'  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field =~ /^res_task_.+{suffix}$/{idle})\n'
        + DRONE_FILTER +
        f"  |> aggregateWindow(every: v.windowPeriod, fn: {fn}, createEmpty: false)\n"
        + WITH_DRONE + TASK_OF % suffix + FULL_NAME +
        '  |> group(columns: ["_field", "drone"])\n'
    )
    if only_used:
        q += ("used = data |> max() |> filter(fn: (r) => r._value > 0.01) |> keep(columns: [\"_field\", \"drone\"])\n"
              'join(tables: {d: data, u: used}, on: ["_field", "drone"])\n'
              '  |> group(columns: ["_field", "drone"])\n')
    else:
        q += "data\n"
    return q + '  |> sort(columns: ["_time"])\n  |> keep(columns: ["_time", "_value", "_field", "drone"])'


def stack_table_q():
    """Smallest unused stack of each task in the range (bytes), the tightest first."""
    return (
        'import "strings"\n'
        "from(bucket: v.defaultBucket)\n"
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field =~ /^res_task_.+_stack_free_b$/)\n'
        + DRONE_FILTER + WITH_DRONE +
        '  |> group(columns: ["_field", "drone"])\n'
        "  |> min()\n"
        + TASK_OF % "_stack_free_b" + FULL_NAME +
        "  |> group()\n"
        '  |> sort(columns: ["_value"])\n'
        '  |> keep(columns: ["drone", "_field", "_value"])\n'
        '  |> rename(columns: {drone: "Drone", _field: "Task", _value: "Unused stack"})'
    )


_ids = iter(range(1, 1000))
panels = []
y = 0


def row(title):
    global y
    panels.append({"type": "row", "id": next(_ids), "title": title, "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})
    y += 1


def timeseries(title, desc, series, unit, x, w, h=8, decimals=None, threshold_line=None,
               soft_min=None, soft_max=None):
    """series: list of (field or ready-made Flux query, display name, color, style)."""
    refs = "ABCDEFGH"
    targets, overrides = [], []
    for i, (field, name, color, style) in enumerate(series):
        query = field if field.startswith(("from(", "import ", "data = ")) else series_q(field)
        targets.append({"refId": refs[i], "datasource": DS, "query": query})
        if len(series) == 1:
            # A single quantity: one color per drone and its name in the legend.
            props = [{"id": "displayName", "value": "${__field.labels.drone}"}]
        else:
            # Several quantities: the usual color per quantity; the legend says which drone it is.
            props = [
                {"id": "displayName", "value": name + " · ${__field.labels.drone}"},
                {"id": "color", "value": {"mode": "fixed", "fixedColor": color}},
            ]
        if style == "dash":
            props.append({"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}})
            props.append({"id": "custom.lineWidth", "value": 1})
        overrides.append({"matcher": {"id": "byFrameRefID", "options": refs[i]}, "properties": props})
    custom = {
        "drawStyle": "line", "lineWidth": 2, "fillOpacity": 0, "showPoints": "never",
        "lineInterpolation": "linear", "spanNulls": False, "insertNulls": 10000,
        "axisPlacement": "auto", "axisBorderShow": False, "gradientMode": "none",
        "thresholdsStyle": {"mode": "line" if threshold_line is not None else "off"},
    }
    if soft_min is not None:
        custom["axisSoftMin"] = soft_min
    if soft_max is not None:
        custom["axisSoftMax"] = soft_max
    steps = [{"color": "transparent", "value": None}]
    if threshold_line is not None:
        steps.append({"color": MUTED, "value": threshold_line})
    color = {"mode": "palette-classic-by-name"} if len(series) == 1 else {"mode": "fixed", "fixedColor": C[0]}
    defaults = {"unit": unit, "custom": custom, "color": color,
                "thresholds": {"mode": "absolute", "steps": steps}}
    if decimals is not None:
        defaults["decimals"] = decimals
    panels.append({
        "type": "timeseries", "id": next(_ids), "title": title, "description": desc,
        "datasource": DS, "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": overrides},
        "options": {
            "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom", "calcs": []},
            "tooltip": {"mode": "multi", "sort": "none"},
        },
    })


def stat(title, desc, field, reducer, unit, x, w, decimals, suffix=None, query=None, h=5, fields=""):
    defaults = {"unit": unit, "decimals": decimals, "color": {"mode": "fixed", "fixedColor": C[0]},
                "displayName": "${__field.labels.drone}",
                "thresholds": {"mode": "absolute", "steps": [{"color": C[0], "value": None}]}}
    if suffix:
        defaults["unit"] = f"suffix:{suffix}"
    panels.append({
        "type": "stat", "id": next(_ids), "title": title, "description": desc, "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [{"refId": "A", "datasource": DS, "query": query or stat_q(field, reducer)}],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": fields, "values": False},
                    "colorMode": "none", "graphMode": "none", "textMode": "value_and_name",
                    "justifyMode": "auto", "orientation": "horizontal", "wideLayout": True,
                    "text": {"titleSize": 13, "valueSize": 20},
                    "showPercentChange": False},
    })



def task_panel(title, desc, query, unit, x, w, h=8, decimals=None, calcs=(), sort_by=None, sort_desc=True):
    """Time series whose series (one per task and drone) come from the query itself."""
    defaults = {
        "unit": unit, "color": {"mode": "palette-classic-by-name"},
        "displayName": "${__field.name} · ${__field.labels.drone}",
        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 0, "showPoints": "never",
                   "lineInterpolation": "linear", "spanNulls": False, "insertNulls": 10000,
                   "axisPlacement": "auto", "axisBorderShow": False, "gradientMode": "none",
                   "axisSoftMin": 0, "thresholdsStyle": {"mode": "off"}},
        "thresholds": {"mode": "absolute", "steps": [{"color": "transparent", "value": None}]}}
    if decimals is not None:
        defaults["decimals"] = decimals
    legend = {"showLegend": True, "displayMode": "table", "placement": "right", "calcs": list(calcs)}
    if sort_by:
        legend.update(sortBy=sort_by, sortDesc=sort_desc)
    panels.append({
        "type": "timeseries", "id": next(_ids), "title": title, "description": desc,
        "datasource": DS, "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [{"refId": "A", "datasource": DS, "query": query}],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": legend, "tooltip": {"mode": "multi", "sort": "desc"}},
    })


# ---------------------------------------------------------------- Firmware resources
RES_NOTE = (" Read from the emulated microcontroller's RAM with Renode paused between lockstep steps: it does not"
            " change the flight (checked: a flight with these reads is bit-identical to one without).")
row("Firmware resources · emulated STM32F405")
# Top: one figure per resource with its worst value in the range (a peak is not missed even if nobody
# was watching), and right below it, in the same column, how it evolved.
WORST = (" The figure is the worst value in the selected time range, so a peak shows up even if nobody was"
         " watching; the chart below shows when it happened.")
COLS = [(0, 4), (4, 4), (8, 4), (12, 4), (16, 4), (20, 4)]
LATENCY_DESC = (
    "Time from the IMU's data-ready interrupt to the end of the stabilizer step that set the motors, measured by"
    " the firmware itself with its own microsecond clock (log stabilizer.intToOut; stabilizer.c,"
    " calcSensorToOutputLatency). It covers reading the sensors over I2C, the estimator, the controller and the"
    " motor PWM: the firmware's sensor-to-actuator latency, which a SITL build running on the PC cannot measure."
    " Uncalibrated, in firmware microseconds ('fw µs'): in Renode that clock (TIM7) runs at ~12 % of emulated"
    " time, so in emulated time the latency is about 8.5× longer; it also includes Renode's spurious I2C"
    " interrupts, and Renode assumes 100 MIPS. Valid to compare flights with each other, not as the real chip's"
    " latency.")
stat("CPU load (peak, uncalibrated)",
     "100 − share of the IDLE task: the part of the CPU time the firmware spends working, from FreeRTOS's own"
     " run-time counters. Time in interrupts counts for the task they interrupt." + WORST + RES_NOTE,
     "res_cpu_load_pct", "max", "percent", *COLS[0], 1)
stat("Instructions per second (peak)",
     "Instructions the emulated CPU executes per second of firmware time, counted by Renode. Caution: most"
     " of them are spurious I2C interrupts of Renode's peripheral model, which a real STM32 would not take."
     + WORST + RES_NOTE,
     "res_ins_mps", "max", "none", *COLS[1], 1, suffix=" M/s")
stat("Tightest stack (lowest)",
     "Smallest unused stack of any FreeRTOS task: the least RAM margin before a stack overflow (0 = overflow)."
     " Exact (the memory is emulated byte for byte)." + WORST + RES_NOTE,
     "res_stack_free_min_b", "min", "none", *COLS[2], 0, suffix=" B")
stat("Heap: lowest free",
     "Lowest free heap since boot (FreeRTOS xMinimumEverFreeBytesRemaining). Exact." + WORST + RES_NOTE,
     "res_heap_min_free_b", "min", "none", *COLS[3], 0, suffix=" B")
stat("FreeRTOS tasks (fewest–most)",
     "Tasks found in the kernel's lists (they always match its own count). One number if it never changed in"
     " the range; 'fewest–most' if a task was created or deleted." + RES_NOTE,
     None, None, "none", *COLS[4], 0, query=tasks_range_q(), fields="/.*/")
stat("Sensor-to-motor latency (peak, uncalibrated)", LATENCY_DESC + WORST + RES_NOTE,
     "log_stabilizer.intToOut", "max", "none", *COLS[5], 0, suffix=" fw µs")
y += 5
timeseries("CPU load over time (uncalibrated)",
           "Total CPU load of the firmware at each read, from FreeRTOS's counters (100 − IDLE). Uncalibrated: valid"
           " to compare flights with each other, not as the real chip's load (Renode assumes 100 MIPS, two of the"
           " platform's clocks are off, and interrupts count for the task they interrupt, mostly IDLE)." + RES_NOTE,
           [(series_q("res_cpu_load_pct", fn="max"), "Load", C[0], "solid")], "percent", *COLS[0], h=7,
           decimals=1, soft_min=0)
timeseries("Instructions per second over time",
           "Instructions per second of firmware time at each read, counted by Renode. Includes the spurious I2C"
           " interrupts of Renode's peripheral model (most of them)." + RES_NOTE,
           [(series_q("res_ins_mps", fn="max"), "Instructions", C[0], "solid")], "suffix: M/s", *COLS[1], h=7,
           decimals=2, soft_min=0)
timeseries("Tightest stack over time",
           "Smallest unused stack of any task at each read (bytes). It can only go down: a drop is the moment some"
           " task used more stack than ever before. Which task: see 'Unused stack per task' below." + RES_NOTE,
           [(series_q("res_stack_free_min_b", fn="min"), "Tightest stack", C[0], "solid")], "suffix: B",
           *COLS[2], h=7, decimals=0, soft_min=0)
timeseries("Heap over time",
           "Free heap now (solid) and the lowest it has been since boot (dashed), in bytes (FreeRTOS heap_4)."
           " Flat lines: the firmware reserves its memory at boot and allocates nothing in flight." + RES_NOTE,
           [(series_q("res_heap_free_b", fn="min"), "Free", C[0], "solid"),
            (series_q("res_heap_min_free_b", fn="min"), "Lowest free", C[1], "dash")],
           "suffix: B", *COLS[3], h=7, decimals=0)
timeseries("FreeRTOS tasks over time", "Number of tasks in the kernel's lists at each read." + RES_NOTE,
           [(series_q("res_tasks_found", fn="last"), "Tasks", C[0], "solid")], "none", *COLS[4], h=7,
           decimals=0, soft_min=0)
timeseries("Sensor-to-motor latency over time (uncalibrated)",
           LATENCY_DESC + " One value per firmware read (every 100 ms of simulated time); the firmware keeps only the"
           " latest step's latency, so this is a sample of steps, not every step." + RES_NOTE,
           [(series_q("log_stabilizer.intToOut", fn="max"), "Latency", C[0], "solid")], "suffix: fw µs",
           *COLS[5], h=7, decimals=0, soft_min=0)
y += 7
SHARE_DESC = ("Share of the firmware's CPU time taken by each FreeRTOS task between consecutive reads: one line"
              " per task and drone (IDLE, the rest of the time, is left out, and so are tasks that used none)."
              " The table on the right is the legend: Mean and Max of each line over the time range; click a row"
              " to show only that line. Shares are valid; the firmware's own clock for them runs slow in Renode"
              " (TIM7 at 10 MHz), so absolute times are not shown. Tasks timed by the FreeRTOS tick get less"
              " than on the real chip, because Renode's SysTick runs at 72 MHz instead of 168." + RES_NOTE)
task_panel("CPU share per task (IDLE left out; uncalibrated)", SHARE_DESC,
           task_series_q("_share_pct", exclude_idle=True, only_used=True), "percent", 0, 12, h=9, decimals=2,
           calcs=["mean", "max"], sort_by="Mean", sort_desc=True)
task_panel("Unused stack per task over time",
           "Bytes of each task's stack never used so far: one line per task and drone (FreeRTOS fills stacks"
           " with 0xA5 and the bridge counts the untouched words). It can only go down: a drop shows the moment"
           " a task used more stack than ever before. The table on the right is the legend, with the lowest"
           " value of each line (Min), tightest first. Exact." + RES_NOTE,
           task_series_q("_stack_free_b", fn="min"), "suffix: B", 12, 12, h=9, decimals=0,
           calcs=["min"], sort_by="Min", sort_desc=False)
y += 9
panels.append({
    "type": "table", "id": next(_ids), "title": "Unused stack per task (lowest in the range)",
    "description": "Bytes of each task's stack never used so far: the RAM margin of every task, tightest first."
                   " Exact." + RES_NOTE,
    "datasource": DS, "gridPos": {"h": 9, "w": 12, "x": 0, "y": y},
    "targets": [{"refId": "A", "datasource": DS, "query": stack_table_q()}],
    "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
                    "overrides": [{"matcher": {"id": "byName", "options": "Unused stack"},
                                   "properties": [{"id": "unit", "value": "suffix: B"},
                                                  {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                                  {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                                                      {"color": C[1], "value": None},
                                                      {"color": C[3], "value": 256},
                                                      {"color": C[2], "value": 512}]}}]}]},
    "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
})
timeseries("Cost of each read (host)",
           "Wall-clock time the bridge spends on each read of the firmware's resources and of its ~530 log variables (ms). It is the only cost"
           " of measuring: the firmware is paused meanwhile, so for the firmware the cost is zero. One read every"
           " 100 ms of simulated time adds about 1 % to the run.",
           [("t_res_ms", "Resources", C[0], "solid"), ("t_log_ms", "Log variables", C[1], "solid")], "ms", 12, 12, h=9,
           decimals=1, soft_min=0)
y += 9

# ---------------------------------------------------------------- Firmware vs reality
# Each panel pairs what the firmware sees or believes (its own log variables, read from RAM with Renode
# paused every resources_ms) with the truth: what the bridge sent it, or what Webots says happened.
# The two lines should overlap; where they part, there is something to explain.
TILT_NOTE = (" In hover the real angle can creep up slowly (tenths of a degree) while the estimate stays near 0."
             " The firmware's complementary filter keeps pulling its estimate towards what the accelerometer says,"
             " and the simulated accelerometer sends exactly 1 g straight down while the drone is almost still, so"
             " the estimate settles at about (tilt rate) / 0.4. Part of this gap comes from that simplified"
             " accelerometer, not from the firmware.")
FW_NOTE = (" The firmware values are its own log variables, read from the emulated chip's RAM with Renode paused"
           " (one read every 100 ms of simulated time by default); reading them does not change the flight.")
row("Firmware vs reality · what the firmware sees and believes")
timeseries("Gyroscope: sent vs read by the firmware",
           "Solid: angular rate the bridge sends to the emulated BMI088 (°/s, z already mirrored for the firmware)."
           " Dashed: what the firmware reads through its own driver and I2C bus, after removing the bias it"
           " calibrated at boot and its own 80 Hz low-pass filter, which is what its controller uses (log gyro.x/y/z)."
           " Slow motions overlap; fast wobbles (the ~60 Hz tremor in hover) show smaller and a little later on the"
           " firmware side because of that filter. The emulated sensor has no noise; its reading moves in steps of"
           " 0.061 °/s, like the real BMI088 register." + FW_NOTE,
           [("gyro_x", "x sent", C[0], "solid"), ("log_gyro.x", "x firmware", C[0], "dash"),
            ("gyro_y", "y sent", C[1], "solid"), ("log_gyro.y", "y firmware", C[1], "dash"),
            ("gyro_z", "z sent", C[2], "solid"), ("log_gyro.z", "z firmware", C[2], "dash")],
           "suffix: °/s", 0, 8, decimals=2)
timeseries("Accelerometer: sent vs read by the firmware",
           "Solid: acceleration the bridge sends to the emulated BMI088, in mg (1000 = 1 g); the Webots model has"
           " no accelerometer, so the bridge derives it from the GPS. Dashed: what the firmware reads after its own"
           " 30 Hz low-pass filter (log acc.x/y/z, in g, shown ×1000); sharp spikes show smoothed." + FW_NOTE,
           [("accel_x", "x sent", C[0], "solid"), (cmp_q("log_acc.x", "* 1000.0"), "x firmware", C[0], "dash"),
            ("accel_y", "y sent", C[1], "solid"), (cmp_q("log_acc.y", "* 1000.0"), "y firmware", C[1], "dash"),
            ("accel_z", "z sent", C[2], "solid"), (cmp_q("log_acc.z", "* 1000.0"), "z firmware", C[2], "dash")],
           "suffix: mg", 8, 8, decimals=1)
timeseries("Barometer: sent vs read by the firmware",
           "Solid: pressure the bridge sends to the emulated BMP388 (Pa), from the Webots altitude. Dashed: the"
           " pressure the firmware computes from the chip's raw readings with its own driver (log baro.pressure,"
           " in hPa, shown ×100). Since 0.2.2 they match; before, the firmware read 137 580 Pa because Renode's"
           " model took Pa as raw readings." + FW_NOTE,
           [("pressure", "Sent", C[0], "solid"), (cmp_q("log_baro.pressure", "* 100.0"), "Firmware", C[1], "dash")],
           "suffix: Pa", 16, 8, decimals=1)
y += 8
timeseries("Roll: firmware estimate vs Webots",
           "Solid: roll angle in Webots (InertialUnit). Dashed: the firmware's attitude estimate (log"
           " stateEstimate.roll), which it computes only from the gyroscope and accelerometer it reads. Same sign"
           " convention (checked with roll doublets: correlation +0.994)." + TILT_NOTE + FW_NOTE,
           [("truth_roll", "Webots", C[0], "solid"), ("log_stateEstimate.roll", "Firmware estimate", C[1], "dash")],
           "degree", 0, 8, decimals=2)
timeseries("Pitch: firmware estimate vs Webots",
           "Solid: pitch angle in Webots (right-hand rule: positive = nose down). Dashed: the firmware's estimate"
           " with its sign flipped (shown −stateEstimate.pitch): the firmware keeps the legacy Crazyflie"
           " convention, positive = nose up (sensfusion6.c, 'Pitch seems to be inverted'; checked with pitch"
           " doublets: correlation −0.994 before the flip)." + TILT_NOTE + FW_NOTE,
           [("truth_pitch", "Webots", C[0], "solid"),
            (cmp_q("log_stateEstimate.pitch", "* -1.0"), "Firmware estimate (sign flipped)", C[1], "dash")],
           "degree", 8, 8, decimals=2)
timeseries("Yaw: firmware estimate vs Webots",
           "Solid: yaw angle in Webots. Dashed: the firmware's estimate with its sign flipped (shown"
           " −stateEstimate.yaw): the bridge mirrors the yaw rate it sends, because the Webots model spins its"
           " propellers the opposite way to the real Crazyflie (measured correlation −0.995 before the flip)."
           " The firmware has no compass, so its yaw drifts with any gyro error." + FW_NOTE,
           [("truth_yaw", "Webots", C[0], "solid"),
            (cmp_q("log_stateEstimate.yaw", "* -1.0"), "Firmware estimate (sign flipped)", C[1], "dash")],
           "degree", 16, 8, decimals=2)
y += 8
timeseries("Altitude: firmware estimate vs Webots",
           "Solid: Webots altitude (GPS). Dashed: the firmware's altitude estimate (log stateEstimate.z), from its"
           " barometer and accelerometer, shifted down by its mean difference from Webots in the range: the"
           " firmware measures height above a fixed 1015.7 hPa reference (sensors_bmi088_bmp3xx.c), about 21 m"
           " above the Webots zero. Compare shape and timing." + FW_NOTE,
           [("alt", "Webots", C[0], "solid"), (alt_fw_q(), "Firmware estimate (shifted)", C[1], "dash")],
           "suffix: m", 0, 7, decimals=2)
timeseries("Vertical speed: firmware estimate vs Webots",
           "Solid: vertical speed in Webots (Δalt/Δt in simulated time). Dashed: the firmware's estimate (log"
           " stateEstimate.vz)." + FW_NOTE,
           [("vz", "Webots", C[0], "solid"), ("log_stateEstimate.vz", "Firmware estimate", C[1], "dash")],
           "velocityms", 7, 7, decimals=2)
timeseries("Motors: firmware output vs applied in Webots",
           "Solid: motor command the bridge applies to the Webots propellers (0–1). Dashed: the firmware's own"
           " motor outputs (log motor.m1–m4, 0–65535, shown ÷65535). They should overlap exactly: the box on"
           " the right gives the largest gap." + FW_NOTE,
           [("m1", "M1 applied", C[0], "solid"), (cmp_q("log_motor.m1", "/ 65535.0"), "M1 firmware", C[0], "dash"),
            ("m2", "M2 applied", C[1], "solid"), (cmp_q("log_motor.m2", "/ 65535.0"), "M2 firmware", C[1], "dash"),
            ("m3", "M3 applied", C[2], "solid"), (cmp_q("log_motor.m3", "/ 65535.0"), "M3 firmware", C[2], "dash"),
            ("m4", "M4 applied", C[3], "solid"), (cmp_q("log_motor.m4", "/ 65535.0"), "M4 firmware", C[3], "dash")],
           "percentunit", 14, 6, decimals=1)
stat("Motor chain: largest gap",
     "Largest difference, over every firmware log read in the range, between a motor output of the firmware"
     " (log motor.m1–m4) and the value Webots applies, in PWM counts (0–65535). 0 = nothing is lost or changed"
     " between the firmware's mixer and the propellers." + FW_NOTE,
     None, None, "none", 20, 4, 0, suffix=" counts", query=motor_gap_q(), h=8)
y += 8
timeseries("Firmware clock − simulation clock",
           "Firmware time (Renode's virtual clock, fw_t) minus Webots' simulation time, at every step. In lockstep"
           " both advance by exactly the same amount every step, so the line must be flat: the firmware lives in the"
           " same time as the physics. Its value is the firmware's age when the flight starts: its boot (decks,"
           " self-tests, calibration) runs for real, in emulated time, before the bridge starts stepping.",
           [(clock_offset_q(), "Firmware − simulation", C[0], "solid")], "s", 0, 8, decimals=6)
timeseries("Command chain: thrust sent vs received by the firmware",
           "Solid: the thrust of the setpoint the bridge writes into the firmware's setpoint queue (0–65535)."
           " Dashed: the thrust the firmware's controller ends up using (log ctrltarget.thrust), after its commander."
           " They should overlap: the command enters the firmware unchanged. (Roll and pitch setpoints are 0 in a"
           " plain hover; with doublets the firmware's ctrltarget.roll/pitch follow them.)" + FW_NOTE,
           [("thrust", "Sent", C[0], "solid"), ("log_ctrltarget.thrust", "Firmware", C[1], "dash")],
           "none", 8, 8, decimals=0)
timeseries("Where the time of each step goes (host)",
           "Wall-clock ms per lockstep step. Whole step; the call to Renode (sensor sample, setpoint, run, motors);"
           " inside it, RunFor alone (emulating exactly one step of firmware time); and Webots' physics step. Almost"
           " all of it is Renode emulating the chip, which is why a flight runs at ~0.02× real time. Steps with a"
           " firmware read (resources, log variables) are longer; see 'Cost of each read'. With several drones,"
           " Webots advances only when every drone has finished its step, so 'Webots step' also includes waiting"
           " for the slowest one.",
           [("t_step_prev_ms", "Whole step", MUTED, "solid"), ("t_renode_ms", "Renode call", C[0], "solid"),
            ("rn_run_ms", "of which RunFor", C[0], "dash"), ("t_webots_ms", "Webots step", C[1], "solid")],
           "ms", 16, 8, decimals=1, soft_min=0)
y += 8
panels.append({
    "type": "state-timeline", "id": next(_ids), "title": "Firmware state (supervisor)",
    "description": "The firmware's own supervisor, the logic that decides whether the drone may arm and fly and that"
                   " cuts the motors if it tumbles or crashes (log supervisor.info, one bit per state). Green ="
                   " yes for Armed / Can fly / Flying; orange = yes for Tumbled / Locked / Crashed; grey = no."
                   + FW_NOTE,
    "datasource": DS, "gridPos": {"h": 8, "w": 24, "x": 0, "y": y},
    "targets": [{"refId": "ABCDEF"[i], "datasource": DS, "query": supervisor_bit_q(bit)}
                for i, (_, bit, _) in enumerate(SUPERVISOR_BITS)],
    "fieldConfig": {
        "defaults": {"color": {"mode": "thresholds"}, "custom": {"fillOpacity": 80, "lineWidth": 0},
                     "thresholds": {"mode": "absolute", "steps": [{"color": MUTED, "value": None}]}},
        "overrides": [{"matcher": {"id": "byFrameRefID", "options": "ABCDEF"[i]},
                       "properties": [{"id": "displayName", "value": name + " · ${__field.labels.drone}"},
                                      {"id": "mappings", "value": [{"type": "value", "options": {
                                          "0": {"text": "no", "color": "#3b3b3b", "index": 0},
                                          "1": {"text": "yes", "color": color, "index": 1}}}]}]}
                      for i, (name, _, color) in enumerate(SUPERVISOR_BITS)]},
    "options": {"showValue": "never", "mergeValues": True, "alignValue": "left", "rowHeight": 0.8,
                "legend": {"showLegend": False}, "tooltip": {"mode": "single", "sort": "none"}},
})
y += 8

# ---------------------------------------------------------------- Firmware internals
# More of the firmware's own log variables: its sensor driver, its attitude controller and its supervisor.
SNAP = (" One snapshot per firmware read (every 100 ms of simulated time by default): a fast oscillation such as the"
        " ~60 Hz hover tremor shows as scattered points, not as the wave itself; read how big the values get.")
row("Firmware internals · sensor driver, controller and supervisor")
timeseries("Gyroscope: raw register counts (BMI088)",
           "The raw 16-bit readings the firmware's driver takes from the emulated BMI088 over I2C, before removing"
           " the bias and filtering (log gyro.xRaw/yRaw/zRaw). One count = 0.061 °/s (±2000 °/s range). In hover z"
           " sits at 3–5 counts: the 0.3 °/s offset the bridge adds on purpose, like a real chip's bias, which the"
           " firmware calibrated at boot and subtracts. A SITL build that injects rates straight into the firmware's"
           " variables skips this register and its quantization." + SNAP + FW_NOTE,
           [(series_q("log_gyro.xRaw", fn="last"), "x", C[0], "solid"),
            (series_q("log_gyro.yRaw", fn="last"), "y", C[1], "solid"),
            (series_q("log_gyro.zRaw", fn="last"), "z", C[2], "solid")],
           "suffix: counts", 0, 10, decimals=0)
stat("Gyroscope noise seen at calibration",
     "Largest of the three variances (x, y, z) of the gyroscope readings the firmware measured at boot while"
     " looking for the gyro bias, in counts² (log gyro.xVariance/yVariance/zVariance; sensors_bmi088_bmp3xx.c). The"
     " firmware accepts the bias when every axis is below 100 counts², and then stops updating it, so the value is"
     " fixed for the whole flight. 0 means the calibration saw no noise at all: the emulated sensor is noise-free,"
     " which a real BMI088 never is." + FW_NOTE,
     None, None, "none", 10, 4, 0, suffix=" counts²", h=8, query=(
         "from(bucket: v.defaultBucket)\n"
         "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
         '  |> filter(fn: (r) => r._measurement == "bridge_cycle" and r._field =~ /^log_gyro\\.[xyz]Variance$/)\n'
         + DRONE_FILTER + WITH_DRONE +
         '  |> group(columns: ["drone"])\n  |> max()\n  |> keep(columns: ["_value", "drone"])'))
timeseries("Supervisor: acceleration norm",
           "Magnitude of the acceleration the firmware reads, in g (log supervisor.accNorm): its supervisor computes"
           " it for its crash check (supervisor.c: a crash is |norm − 1 g| above a limit; free fall is every axis"
           " below 0.1 g). It should sit at 1 g in hover; dips and peaks are the moments the supervisor watches."
           " Lowest value in each time bucket." + FW_NOTE,
           [(series_q("log_supervisor.accNorm", fn="min"), "Acceleration norm", C[0], "solid")],
           "suffix: g", 14, 10, decimals=3, threshold_line=1.0)
y += 8
RATE_DESC = ("The firmware's inner (angular-rate) PID for {axis}: its proportional, integral and derivative terms"
             " (log pid_rate.{axis}_outP/outI/outD). Their sum (plus a feed-forward that is 0 here) is the {axis}"
             " command it hands to the motor mixer (see 'Controller output to the mixer'), in the mixer's command"
             " units.")
for i, axis in enumerate(("roll", "pitch", "yaw")):
    timeseries(f"Rate PID · {axis}: P, I and D terms",
               RATE_DESC.format(axis=axis) + SNAP + FW_NOTE,
               [(series_q(f"log_pid_rate.{axis}_out{t}", fn="last"), t, C[j], "solid")
                for j, t in enumerate("PID")],
               "none", 8 * i, 8, decimals=1)
y += 8
timeseries("Attitude PID (outer loop): P and I terms",
           "The firmware's outer PID: it turns the attitude error (setpoint − its own estimate) into the angular"
           " rate the inner loop must reach, in °/s (log pid_attitude.*_outP/outI, and outD for yaw, the only axis"
           " where it is not 0). Solid = P, dashed = I; one color per axis. The sum per axis is the rate setpoint of"
           " the inner loop." + SNAP + FW_NOTE,
           [(series_q("log_pid_attitude.roll_outP", fn="last"), "Roll P", C[0], "solid"),
            (series_q("log_pid_attitude.roll_outI", fn="last"), "Roll I", C[0], "dash"),
            (series_q("log_pid_attitude.pitch_outP", fn="last"), "Pitch P", C[1], "solid"),
            (series_q("log_pid_attitude.pitch_outI", fn="last"), "Pitch I", C[1], "dash"),
            (series_q("log_pid_attitude.yaw_outP", fn="last"), "Yaw P", C[2], "solid"),
            (series_q("log_pid_attitude.yaw_outI", fn="last"), "Yaw I", C[2], "dash"),
            (series_q("log_pid_attitude.yaw_outD", fn="last"), "Yaw D", C[3], "solid")],
           "suffix: °/s", 0, 12, decimals=3)
timeseries("Controller output to the mixer",
           "What the firmware's attitude controller hands to the power distribution (the mixer): roll, pitch and yaw"
           " commands (log controller.cmd_roll/cmd_pitch/cmd_yaw), the output of the rate PIDs above. The mixer adds"
           " them to the thrust to get the four motor outputs (see 'Motors: firmware output vs applied')."
           + SNAP + FW_NOTE,
           [(series_q("log_controller.cmd_roll", fn="last"), "Roll", C[0], "solid"),
            (series_q("log_controller.cmd_pitch", fn="last"), "Pitch", C[1], "solid"),
            (series_q("log_controller.cmd_yaw", fn="last"), "Yaw", C[2], "solid")],
           "none", 12, 12, decimals=0)
y += 8

# ---------------------------------------------------------------- Summary
row("Summary of the time range")
stat("Altitude (last value)", "Last plant altitude (Webots GPS) in the selected time range and drones.",
     "alt", "last", "suffix: m", 0, 5, 3)
stat("Altitude error (last)", "alt − target. Positive = above the session_start target.",
     "alt_error", "last", "suffix: m", 5, 5, 3)
stat("Mean loop rate", "Bridge steps per wall-clock second over the whole range (steps / total time between steps). In lockstep each step is one physics step (2 ms of"
     " simulated time in the example worlds), so this is how fast the co-simulation runs. (In the old clock mode the"
     " bridge asked for --loop-hz.)",
     None, None, "suffix: Hz", 10, 5, 2, query=overall_q("loop"))
stat("Mean simulation speed", "Simulated seconds per real second over the whole range (total Δsim / total Δwall; 1 = real time). In lockstep the firmware's clock"
     " advances exactly as much as Webots' (see 'Firmware clock − simulation clock'), so it is also the speed of"
     " the emulated firmware: about 0.02× with 2 ms steps.",
     None, None, "none", 15, 5, 3, suffix="×", query=overall_q("speed"))
stat("Cycles in the range", "Number of bridge steps logged in the range (one per physics step in lockstep).",
     "cycle", "count", "none", 20, 4, 0)
y += 5

# ---------------------------------------------------------------- Flight
row("Flight")
timeseries("Altitude and target",
           "Plant altitude (Webots GPS) and the alt_target set in session_start.",
           [("alt", "Altitude", C[0], "solid"), ("alt_target", "Target", MUTED, "dash")],
           "suffix: m", 0, 12)
timeseries("Altitude error",
           "alt − target. A steady error points to a HOVER_THRUST bias or to the integrator of the bridge's PD+I being saturated.",
           [("alt_error", "Altitude error", C[0], "solid")], "suffix: m", 12, 12, threshold_line=0)
y += 8
timeseries("Vertical speed",
           "Bridge vz: the Δalt/Δt its PD+I uses, in simulated time with Webots (wall time with FakePlant). Physical vz: Δalt/Δsim, computed by the ingester from the logged samples. With Webots both should match; a gap means the controller and the log see different clocks.",
           [("vz", "Bridge vz", C[0], "solid"), ("vz_sim", "Physical vz (simulated time)", C[1], "solid")],
           "velocityms", 0, 8)
timeseries("Commanded thrust",
           "Thrust of the RPYT setpoint the bridge writes into the firmware (Crazyflie scale 0–65535). The bridge"
           " controls the altitude; the firmware controls the attitude and mixes the motors.",
           [("thrust", "Thrust", C[0], "solid")], "none", 8, 8, decimals=0)
timeseries("Altitude controller output (u)",
           "Dimensionless output of the bridge's altitude PD+I: thrust = HOVER_THRUST + u·14000.",
           [("u", "u", C[0], "solid")], "none", 16, 8)
y += 8

# ---------------------------------------------------------------- Actuators
row("Actuators · firmware → plant")
timeseries("Motor ratios",
           "Motor outputs of the firmware's mixer (motor_ratios), read from Renode at every step and applied to Webots, 0–1.",
           [("m1", "M1", C[0], "solid"), ("m2", "M2", C[1], "solid"),
            ("m3", "M3", C[2], "solid"), ("m4", "M4", C[3], "solid")], "percentunit", 0, 8, decimals=1,
           soft_min=0)
timeseries("Propeller speed ω",
           "ω applied in Webots: ratio × 100 rad/s with Bitcraze's spin signs (−, +, −, +).",
           [("omega1", "ω1", C[0], "solid"), ("omega2", "ω2", C[1], "solid"),
            ("omega3", "ω3", C[2], "solid"), ("omega4", "ω4", C[3], "solid")], "rotrads", 8, 8, decimals=1)
timeseries("Motor spread",
           "max − min of the four ratios. Zero = symmetric thrust (no attitude correction).",
           [("motor_spread", "max − min", C[0], "solid")], "percentunit", 16, 8, decimals=2,
           soft_min=0, soft_max=0.05)
y += 8

# ---------------------------------------------------------------- Fidelity
row("Co-simulation fidelity")
timeseries("Bridge loop rate",
           "Steps per wall-clock second (1/Δt between consecutive steps), computed by the ingester. Steps with a firmware"
           " read (resources, log variables) take longer: see 'Cost of each read' and 'Where the time of each step goes'.",
           [("loop_hz", "Rate", C[0], "solid")], "suffix: Hz", 0, 8, decimals=2)
timeseries("Simulation speed",
           "Δsim/Δwall between steps, computed by the ingester. The grey line marks 1 (real time). In lockstep it is also"
           " the emulated firmware's speed, since both clocks advance together.",
           [("sim_speed", "Δsim/Δwall", C[0], "solid")], "none", 8, 8, threshold_line=1)
timeseries("Simulation advance per cycle",
           "Simulated seconds between steps. In lockstep it is the fixed step (the world's basicTimeStep, 2 ms in the"
           " example worlds): a flat line means every step advanced exactly the same. (In the old clock mode the"
           " bridge's catch-up allowed up to ~0.25 s per cycle.)",
           [("dt_sim", "Δsim per cycle", C[0], "solid")], "s", 16, 8)
y += 8

# ---------------------------------------------------------------- Events
row("Session events")
panels.append({
    "type": "table", "id": next(_ids), "title": "session_start / session_end",
    "description": "Events from the JSONL with their parameters, as the bridge writes them.",
    "datasource": DS, "gridPos": {"h": 7, "w": 24, "x": 0, "y": y},
    "targets": [{"refId": "A", "datasource": DS, "query": EVENTS_Q}],
    "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
                    "overrides": [{"matcher": {"id": "byName", "options": "_time"},
                                   "properties": [{"id": "displayName", "value": "Time"}]}]},
    "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
})

dashboard = {
    "uid": "crazyflie-bridge",
    "title": "Crazyflie · Webots↔Renode bridge",
    "description": "JSONL telemetry of the drone_firm_monitoring bridge, ingested with bridge_to_influx.py",
    "tags": ["drones", "crazyflie", "bridge"],
    "timezone": "browser",
    "editable": True,
    "graphTooltip": 1,
    "schemaVersion": 39,
    "version": 1,
    "refresh": "5s",
    "time": {"from": "now-15m", "to": "now"},
    "timepicker": {"refresh_intervals": ["1s", "5s", "10s", "30s", "1m"]},
    "fiscalYearStartMonth": 0,
    "liveNow": False,
    "links": [],
    "annotations": {"list": [{
        "builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
        "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
        "name": "Annotations & Alerts", "type": "dashboard"}]},
    "templating": {"list": [{
        "name": "drone", "label": "Drone", "type": "query", "datasource": DS,
        "query": DRONE_VAR_Q, "definition": DRONE_VAR_Q,
        "refresh": 2, "sort": 1, "multi": True, "includeAll": True,
        "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
        "options": [], "hide": 0, "regex": "", "skipUrlSync": False,
    }]},
    "panels": panels,
}

out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("dashboards") / "crazyflie_bridge.json"
with open(out, "w", encoding="utf-8", newline="\n") as fh:
    json.dump(dashboard, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
print(f"{len(panels)} panels -> {out}")
