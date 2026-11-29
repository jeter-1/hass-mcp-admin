"""Local recorder statistics capture against a disposable Core 2026.11.3 (HAMCP-547).

Release 2.12.0 item E1 (F9): the fixtures of ``get_statistics`` are captured
from a disposable Home Assistant Core 2026.11.3 started from its reviewed
digest, never written by hand. This file composes the HAMCP-371 lane
hardening and imports it unchanged:

- ``core_read_replay_capture_local``: the idle holder (no network at all), the
  Core verification, ``posture`` (no egress, from the holder and from inside
  Core), the configuration archive, the token scan of every stored file,
  ``SHA256SUMS`` and the owned cleanup;
- ``core_read_replay_seed``: the WebSocket client, onboarding and the two
  disposable long-lived tokens (administrator and ordinary user);
- ``upstream_catalog_capture_local``: the preflight (clean committed checkout,
  cached images by digest, host floors, new run directory) and the helper.

Two things are its own, because the HAMCP-371 versions are bound to Core
2026.11.0: the ``docker create`` argument list for Core (``TZ``) and the
readiness check. The zone is America/Chicago, whose local midnight is 05:00Z
in September (the design's worked example) and which leaves daylight saving
on 1 November 2026, so the DST-end cases hold a 25-hour day. (tzdata 2026f,
in the Core image, keeps America/Winnipeg at -05:00 from 2026 on.) The containers carry the
HAMCP-371 project label, and the disposable Core's users are named by the
seed (``hamcp371_*``).

``run`` (host) starts the holder and Core, then runs this file's ``holder``
command inside the holder. That command imports synthetic hourly statistics
with ``recorder/import_statistics``, drives one template sensor through an
``input_number`` so Core compiles 5-minute statistics, and records each read
exchange raw: the request without its id, Core's ``success`` and its
``result`` or ``error``, and the reply's size. Every value is synthetic. Only
``/api/websocket`` and the seed's onboarding routes are used (harness_send).

Standard library only outside ``holder``.
"""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import signal
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

MODEL = "hamcp547-statistics-capture-local-v1"
CORE_VERSION = "2026.11.3"
TIME_ZONE = "America/Chicago"
STEM = "hamcp547-capture"
HOLDER_SCRIPT = "/lane/scripts/hamcp547_statistics_capture_local.py"
HOLDER_OUT = "/out/capture"
HOLDER_SECONDS = 2400

TEMPERATURE = "sensor.hamcp547_synthetic_temperature"
WIND = "sensor.hamcp547_synthetic_wind_direction"
ENERGY = "sensor.hamcp547_synthetic_energy"
EXTERNAL = "hamcp547:synthetic_external"
POWER = "sensor.hamcp547_synthetic_power"
POWER_SOURCE = "input_number.hamcp547_synthetic_power_source"
ABSENT = "sensor.hamcp547_synthetic_absent"
ALL_IDS = (TEMPERATURE, WIND, ENERGY, EXTERNAL, POWER, ABSENT)

HOUR = timedelta(hours=1)
HOURLY_START = datetime(2026, 8, 1, 5, tzinfo=timezone.utc)
HOURLY_HOURS = 2545  # to 2026-11-15T06:00Z: two row commands of 2,500 and 45
EXTERNAL_START = datetime(2026, 10, 1, 5, tzinfo=timezone.utc)
EXTERNAL_HOURS = 168
IMPORT_CHUNK = 500

# No http: block. Core 2026.11.3 stages a YAML http: config that differs from
# its default as a pending trial and restarts five minutes later unless it is
# confirmed; this run outlasts that. The holder has no network, so the default
# bind reaches nothing beyond loopback.
CONFIGURATION_YAML = f"""homeassistant:
  name: HAMCP547 disposable
  time_zone: {TIME_ZONE}
  latitude: 0
  longitude: 0
  elevation: 0
  unit_system: metric
  country: US
frontend:
config:
api:
websocket_api:
history:
recorder:
  commit_interval: 1
input_number:
  hamcp547_synthetic_power_source:
    name: HAMCP547 synthetic power source
    min: 0
    max: 5000
    step: 1
    mode: box
template:
  - sensor:
      - name: hamcp547_synthetic_power
        unique_id: hamcp547_synthetic_power
        unit_of_measurement: W
        device_class: power
        state_class: measurement
        state: "{{{{ states('{POWER_SOURCE}') | float(0) }}}}"
"""


# --- Synthetic statistics (deterministic; nothing here is read from a house) ---

def _hours(start, count):
    return [start + HOUR * index for index in range(count)]


def temperature_rows():
    """Hourly mean, min and max; a gap every 97 hours, no mean every 89."""
    rows = []
    for index, start in enumerate(_hours(HOURLY_START, HOURLY_HOURS)):
        if index % 97 == 13:
            continue
        mean = round(9.0 + 7.5 * math.sin(2 * math.pi * index / 24) - index / 400, 2)
        row = {"start": start.isoformat(), "min": round(mean - 1.25, 2),
               "max": round(mean + 1.5, 2)}
        if index % 89 != 7:
            row["mean"] = mean
        rows.append(row)
    return rows


def wind_rows():
    """Hourly circular mean only, wrapping across 0/360."""
    return [{"start": start.isoformat(), "mean": float((354 + 3 * (index % 10)) % 360)}
            for index, start in enumerate(_hours(HOURLY_START, HOURLY_HOURS))]


def _sum_rows(start, count, step):
    rows, total = [], 0.0
    for index, moment in enumerate(_hours(start, count)):
        total = round(total + step + 0.125 * (index % 5), 3)
        rows.append({"start": moment.isoformat(), "state": total, "sum": total})
    return rows


def energy_rows():
    return _sum_rows(HOURLY_START, HOURLY_HOURS, 0.375)


def external_rows():
    return _sum_rows(EXTERNAL_START, EXTERNAL_HOURS, 2.0)


IMPORTS = (
    ({"mean_type": 1, "has_sum": False, "name": "HAMCP547 synthetic temperature",
      "source": "recorder", "statistic_id": TEMPERATURE, "unit_class": "temperature",
      "unit_of_measurement": "°C"}, temperature_rows),
    ({"mean_type": 2, "has_sum": False, "name": "HAMCP547 synthetic wind direction",
      "source": "recorder", "statistic_id": WIND, "unit_class": None,
      "unit_of_measurement": "°"}, wind_rows),
    ({"mean_type": 0, "has_sum": True, "name": "HAMCP547 synthetic energy",
      "source": "recorder", "statistic_id": ENERGY, "unit_class": "energy",
      "unit_of_measurement": "kWh"}, energy_rows),
    ({"mean_type": 0, "has_sum": True, "name": None, "source": "hamcp547",
      "statistic_id": EXTERNAL, "unit_class": None, "unit_of_measurement": None}, external_rows),
)


def _ms(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


# --- Holder side: runs inside the holder, talks to 127.0.0.1 only -------------

async def holder_ready(ctx, seed_step):
    """Core 2026.11.3 in America/Chicago, RUNNING, with what the capture uses."""
    for _ in range(ctx["boot_polls"]):
        status, config = await ctx["core"].rest("GET", "/api/config", token=ctx["access"])
        if status == 200 and isinstance(config, dict) and config.get("state") == "RUNNING":
            break
        await ctx["sleep"](1)
    else:
        raise seed_step.SeedError("core_not_running")
    seed_step.expect(config.get("version") == CORE_VERSION, "core_version_mismatch")
    seed_step.expect(config.get("time_zone") == TIME_ZONE, "core_time_zone_mismatch")
    wanted = {"history", "recorder", "template", "input_number", "websocket_api"}
    seed_step.expect(wanted <= set(config.get("components") or []), "core_component_not_loaded")
    return {"version": config["version"], "time_zone": config["time_zone"]}


class Recorder:
    """Raw read exchanges, one file per case; Core's replies are data only."""

    def __init__(self, out_dir):
        self.out_dir, self.cases = Path(out_dir), {}

    async def exchange(self, core, case, token_kind, payload):
        import aiohttp

        core.sequence += 1
        await core.socket.send_str(json.dumps({"id": core.sequence, **payload}))
        while True:
            message = await core.socket.receive()
            if message.type != aiohttp.WSMsgType.TEXT:
                raise ValueError("websocket_frame_unexpected")
            reply = json.loads(message.data)
            if reply.get("id") == core.sequence and reply.get("type") == "result":
                break
        record = {"case": case, "token": token_kind, "request": payload,
                  "success": reply.get("success") is True,
                  "reply_bytes": len(message.data.encode("utf-8"))}
        if record["success"]:
            record["result"] = reply.get("result")
        else:
            record["error"] = reply.get("error")
        if case in self.cases:
            raise ValueError("case_recorded_twice")
        self.cases[case] = record
        (self.out_dir / (case + ".json")).write_text(
            json.dumps(record, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n",
            encoding="ascii")
        return record


def rows_payload(contracts, statistic_id, start_ms, end_ms, period, types):
    """The reader's own row command (``StatisticsReader.rows``)."""
    return {"type": contracts.ROWS_COMMAND, "start_time": contracts.format_utc(start_ms),
            "end_time": contracts.format_utc(end_ms), "statistic_ids": [statistic_id],
            "period": period, "types": list(types)}


async def rows_cases(recorder, core, contracts, case, statistic_id, start, end, period, types,
                     token_kind="administrator"):
    """Every chunk the reader would send for one id, in order; returns the row count."""
    start_ms, end_ms = _ms(start), _ms(end)
    chunks = contracts.chunks(start_ms, end_ms, period)
    total = 0
    for index, (low, high) in enumerate(chunks):
        name = case if len(chunks) == 1 else f"{case}_chunk_{index}"
        record = await recorder.exchange(
            core, name, token_kind, rows_payload(contracts, statistic_id, low, high, period, types))
        if record["success"] and isinstance(record["result"], dict):
            total += len(record["result"].get(statistic_id) or [])
    return {"chunks": len(chunks), "rows": total,
            "planned_rows": contracts.planned_rows(start_ms, end_ms, period)}


async def wait_rows(core, statistic_id, start, end, period, expected, sleep, polls):
    for _ in range(polls):
        reply = await core.ws("recorder/statistics_during_period", start_time=start,
                              end_time=end, statistic_ids=[statistic_id], period=period,
                              types=["mean", "sum"])
        count = len((reply or {}).get(statistic_id) or [])
        if count >= expected:
            return count
        await sleep(2)
    raise ValueError("statistics_not_committed")


async def holder_capture(out_dir):
    import aiohttp
    import core_read_replay_seed as seed_step

    sys.path.insert(0, "/lane/hass_mcp_engineering_beta")
    from ha_mcp_engineering.statistics_read import contracts

    out_dir = Path(out_dir)
    out_dir.mkdir(mode=0o700)
    recorder, summary, tokens = Recorder(out_dir), {"steps": {}}, {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
        core = seed_step.AiohttpCore(session)
        ctx = {"core": core, "second_client": lambda: seed_step.AiohttpCore(session),
               "sleep": asyncio.sleep, "boot_polls": 300, "seed": {}, "tokens": tokens}
        try:
            summary["steps"]["onboard"] = await seed_step.onboard(ctx)
            summary["steps"]["ready"] = await holder_ready(ctx, seed_step)
            summary["steps"]["administrator_token"] = await seed_step.administrator_token(ctx)
            summary["steps"]["ordinary_user_token"] = await seed_step.ordinary_user_token(ctx)
            await core.disconnect()
            await core.connect(tokens["administrator"])
            summary["contracts_source"] = contracts.__file__
            await capture(recorder, core, session, seed_step, contracts, tokens, summary)
            summary["all_steps_ok"] = True
        except Exception as exc:  # noqa: BLE001 - the type name only, never Core's text.
            summary["all_steps_ok"] = False
            summary["failure_type"] = type(exc).__name__
            summary["failure"] = str(exc) if isinstance(exc, (seed_step.SeedError, ValueError)) \
                else "unexpected_error"
        finally:
            await core.disconnect()
    summary["cases"] = sorted(recorder.cases)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True, ensure_ascii=True) + "\n", encoding="ascii")
    return summary, tokens


async def capture(recorder, core, session, seed_step, contracts, tokens, summary):
    meta = {"type": contracts.METADATA_COMMAND, "statistic_ids": list(ALL_IDS)}
    inventory = {"type": contracts.INVENTORY_COMMAND}
    first_power_value = 100.0
    await core.ws("call_service", domain="input_number", service="set_value",
                  service_data={"value": first_power_value}, target={"entity_id": POWER_SOURCE})
    started = datetime.now(timezone.utc)
    await recorder.exchange(core, "metadata_before_import", "administrator", meta)
    await recorder.exchange(core, "inventory_before_import", "administrator", inventory)

    imported = {}
    for metadata, build in IMPORTS:
        rows = build()
        imported[metadata["statistic_id"]] = len(rows)
        for index in range(0, len(rows), IMPORT_CHUNK):
            await core.ws("recorder/import_statistics", metadata=metadata,
                          stats=rows[index:index + IMPORT_CHUNK])
    summary["imported_rows"] = imported
    hourly_end = (HOURLY_START + HOUR * HOURLY_HOURS).isoformat()
    for statistic_id, count in imported.items():
        start = EXTERNAL_START if statistic_id == EXTERNAL else HOURLY_START
        await wait_rows(core, statistic_id, start.isoformat(), hourly_end, "hour", count,
                        asyncio.sleep, 120)

    # 5-minute statistics: Core compiles every 5 minutes; keep the sensor moving.
    five_start = started.replace(minute=started.minute - started.minute % 5, second=0,
                                 microsecond=0) - timedelta(minutes=5)
    compiled, polls = 0, 0
    while compiled < 2 and polls < 60:
        value = 100.0 + 37.0 * (polls % 9)
        await core.ws("call_service", domain="input_number", service="set_value",
                      service_data={"value": value}, target={"entity_id": POWER_SOURCE})
        await asyncio.sleep(20)
        polls += 1
        reply = await core.ws("recorder/statistics_during_period",
                              start_time=five_start.isoformat(),
                              end_time=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                              statistic_ids=[POWER], period="5minute", types=["mean"])
        compiled = len((reply or {}).get(POWER) or [])
    if compiled < 2:
        raise ValueError("five_minute_statistics_not_compiled")
    now = datetime.now(timezone.utc)
    five_end = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
    summary["five_minute_window"] = [five_start.isoformat(), five_end.isoformat()]

    await recorder.exchange(core, "metadata_after_import", "administrator", meta)
    await recorder.exchange(core, "metadata_absent_only", "administrator",
                            {"type": contracts.METADATA_COMMAND, "statistic_ids": [ABSENT]})
    await recorder.exchange(core, "inventory_after_import", "administrator", inventory)
    await recorder.exchange(core, "inventory_statistic_type_mean", "administrator",
                            {"type": contracts.INVENTORY_COMMAND, "statistic_type": "mean"})
    await recorder.exchange(core, "inventory_statistic_type_sum", "administrator",
                            {"type": contracts.INVENTORY_COMMAND, "statistic_type": "sum"})

    full = ("2026-08-01T05:00:00Z", "2026-11-15T06:00:00Z")
    worked = ("2026-09-01T05:00:00Z", "2026-10-13T05:00:00Z")
    rows = summary["rows"] = {}
    rows["hour_temperature_full"] = await rows_cases(
        recorder, core, contracts, "hour_temperature_full", TEMPERATURE, *full, "hour",
        ("mean", "min", "max"))
    rows["hour_temperature_before_first"] = await rows_cases(
        recorder, core, contracts, "hour_temperature_before_first", TEMPERATURE,
        "2026-07-31T00:00:00Z", "2026-08-01T12:00:00Z", "hour", ("mean", "min", "max"))
    rows["hour_temperature_mean_only"] = await rows_cases(
        recorder, core, contracts, "hour_temperature_mean_only", TEMPERATURE,
        "2026-08-01T05:00:00Z", "2026-08-02T05:00:00Z", "hour", ("mean",))
    rows["day_temperature_worked"] = await rows_cases(
        recorder, core, contracts, "day_temperature_worked", TEMPERATURE, *worked, "day",
        ("mean", "min", "max"))
    rows["day_temperature_unaligned"] = await rows_cases(
        recorder, core, contracts, "day_temperature_unaligned", TEMPERATURE,
        "2026-09-01T17:30:00Z", "2026-09-05T11:00:00Z", "day", ("mean", "min", "max"))
    for period in ("week", "month", "year"):
        rows[f"{period}_energy"] = await rows_cases(
            recorder, core, contracts, f"{period}_energy", ENERGY, *full, period,
            ("sum", "state", "change"))
    rows["day_energy_change"] = await rows_cases(
        recorder, core, contracts, "day_energy_change", ENERGY, *worked, "day", ("change",))
    rows["hour_energy_dst_end"] = await rows_cases(
        recorder, core, contracts, "hour_energy_dst_end", ENERGY,
        "2026-11-01T04:00:00Z", "2026-11-02T06:00:00Z", "hour", ("sum", "state", "change"))
    rows["day_energy_dst_end"] = await rows_cases(
        recorder, core, contracts, "day_energy_dst_end", ENERGY,
        "2026-10-30T05:00:00Z", "2026-11-04T06:00:00Z", "day", ("sum", "state", "change"))
    rows["day_temperature_wrong_family"] = await rows_cases(
        recorder, core, contracts, "day_temperature_wrong_family", TEMPERATURE, *worked, "day",
        ("sum", "state", "change"))
    rows["day_wind_mean"] = await rows_cases(
        recorder, core, contracts, "day_wind_mean", WIND, *worked, "day", ("mean",))
    rows["day_wind_mean_min_max"] = await rows_cases(
        recorder, core, contracts, "day_wind_mean_min_max", WIND, *worked, "day",
        ("mean", "min", "max"))
    rows["hour_external"] = await rows_cases(
        recorder, core, contracts, "hour_external", EXTERNAL, "2026-10-01T05:00:00Z",
        "2026-10-08T05:00:00Z", "hour", ("sum", "state", "change"))
    rows["day_external"] = await rows_cases(
        recorder, core, contracts, "day_external", EXTERNAL, "2026-10-01T05:00:00Z",
        "2026-10-08T05:00:00Z", "day", ("sum", "state", "change"))
    rows["hour_absent"] = await rows_cases(
        recorder, core, contracts, "hour_absent", ABSENT, *worked, "hour", ("mean",))
    five = summary["five_minute_window"]
    rows["five_minute_power"] = await rows_cases(
        recorder, core, contracts, "five_minute_power", POWER,
        five[0].replace("+00:00", "Z"), five[1].replace("+00:00", "Z"), "5minute",
        ("mean", "min", "max"))
    rows["hour_power"] = await rows_cases(
        recorder, core, contracts, "hour_power", POWER, "2026-11-01T05:00:00Z",
        five[1].replace("+00:00", "Z"), "hour", ("mean", "min", "max"))

    # Commands the reader never sends, recorded to pin why it does not.
    await recorder.exchange(core, "rows_two_ids_mixed_families", "administrator", {
        "type": contracts.ROWS_COMMAND, "start_time": worked[0], "end_time": worked[1],
        "statistic_ids": [TEMPERATURE, ENERGY], "period": "day", "types": ["mean", "sum"]})
    await recorder.exchange(core, "metadata_empty_list_reads_all", "administrator",
                            {"type": contracts.METADATA_COMMAND, "statistic_ids": []})
    errors = {
        "error_bad_start_time": {"start_time": "not-a-time", "end_time": worked[1],
                                 "statistic_ids": [TEMPERATURE], "period": "day",
                                 "types": ["mean"]},
        "error_bad_end_time": {"start_time": worked[0], "end_time": "not-a-time",
                               "statistic_ids": [TEMPERATURE], "period": "day",
                               "types": ["mean"]},
        "error_bad_period": {"start_time": worked[0], "end_time": worked[1],
                             "statistic_ids": [TEMPERATURE], "period": "fortnight",
                             "types": ["mean"]},
        "error_bad_type": {"start_time": worked[0], "end_time": worked[1],
                           "statistic_ids": [TEMPERATURE], "period": "day",
                           "types": ["median"]},
        "rows_empty_id_list": {"start_time": worked[0], "end_time": worked[1],
                               "statistic_ids": [], "period": "day", "types": ["mean"]},
    }
    for case, fields in errors.items():
        await recorder.exchange(core, case, "administrator",
                                {"type": contracts.ROWS_COMMAND, **fields})

    ordinary = seed_step.AiohttpCore(session)
    await ordinary.connect(tokens["ordinary_user"])
    try:
        await recorder.exchange(ordinary, "ordinary_user_metadata", "ordinary_user", meta)
        await recorder.exchange(ordinary, "ordinary_user_inventory", "ordinary_user", inventory)
        rows["ordinary_user_day_temperature"] = await rows_cases(
            recorder, ordinary, contracts, "ordinary_user_day_temperature", TEMPERATURE,
            *worked, "day", ("mean", "min", "max"), token_kind="ordinary_user")
    finally:
        await ordinary.disconnect()


def holder_main(out_dir):
    summary, tokens = asyncio.run(holder_capture(out_dir))
    # The only place the tokens appear: this process's standard output.
    sys.stdout.write(json.dumps({"all_steps_ok": summary.get("all_steps_ok") is True,
                                 "tokens": tokens}, sort_keys=True) + "\n")
    return 0 if summary.get("all_steps_ok") else 1


# --- Host side ------------------------------------------------------------------

def core_binding(lane):
    bound = lane.core_lane_bindings.REVIEWED_CORE_BINDINGS.get(CORE_VERSION)
    if bound is None or not bound.lane:
        raise lane.Refusal("core_binding_missing")
    return {"version": CORE_VERSION, "index_digest": bound.image_index_digest,
            "image": f"{lane.CORE_REPOSITORY}@{bound.image_index_digest}",
            "bound_by": "scripts/core_lane_bindings.py"}


def core_labels(lane):
    return {**lane.CORE_LABELS, "io.hass.version": CORE_VERSION}


def core_argv(lane, name, run_id, holder, volume, image):
    """``lane.core_argv`` with this capture's time zone; the holder's namespace only."""
    lane.s4.host.memory_bytes(lane.CORE_MEMORY)
    return ["docker", "create", "--pull", "never", "--name", name, *lane.labels_argv(run_id),
            "--network", "container:" + holder, "--memory", lane.CORE_MEMORY,
            "--pids-limit", str(lane.CORE_PIDS), "--security-opt", "no-new-privileges",
            "--env", "TZ=" + TIME_ZONE,
            "--mount", f"type=volume,source={volume},target={lane.CONFIG_TARGET}", image]


def lane_names():
    return {"holder": STEM + "-holder", "core": STEM + "-core", "volume": STEM + "-config"}


def execute(args, launch):
    import core_read_replay_capture_local as lane

    s4, Refusal, now = lane.s4, lane.Refusal, lane.now
    if not __debug__:
        raise Refusal("assertions_required")
    core = core_binding(lane)
    if (lane.s4.host.memory_bytes(s4.HOLDER_MEMORY) + lane.s4.host.memory_bytes(lane.CORE_MEMORY)
            > lane.s4.host.memory_bytes(lane.MEMORY_CEILING)):
        raise Refusal("container_memory_above_ceiling")
    revision = s4.require_clean_checkout()
    helper = s4.cached_image(s4.HELPER_IMAGE, s4.HELPER_LABELS)
    core_image = s4.cached_image(core["image"], core_labels(lane))
    figures = s4.host_figures()
    s4.require_host_floors(figures)
    wanted = lane_names()
    s4.require_names_free(wanted)
    lane.require_volume_free(wanted["volume"])
    run_dir = s4.new_run_directory(args.run_dir)
    run_dir.mkdir(mode=0o700, parents=False)
    launch["execution_started"] = True
    out_dir = run_dir / "out"
    out_dir.mkdir(mode=0o700)
    run_id = uuid4().hex
    result = {
        "model": MODEL, "command": args.command, "result": "WITHHELD", "started": now(),
        "harness_commit": revision, "run_id": run_id, "notes": list(args.note or []),
        "bindings": {"core": core}, "pull": "never", "helper_image": helper,
        "core_image": core_image, "host_at_start": figures, "time_zone": TIME_ZONE,
        "composition": ("HAMCP-371 lane hardening imported unchanged "
                        "(scripts/core_read_replay_capture_local.py, core_read_replay_seed.py, "
                        "upstream_catalog_capture_local.py); own Core argv (time zone) and "
                        "readiness check"),
        "home_assistant": ("one disposable Core started by this run in a namespace with no "
                           "interface but loopback; removed with its volume at the end"),
        "tokens": {"kind": "two long-lived access tokens minted in this disposable Core: its "
                           "owner (administrator) and one ordinary user",
                   "held": "in the memory of the host process; written to no file; gone "
                           "with the Core"},
        "data": "synthetic statistics imported by this run; no value from a house",
        "cleanup": {"clean": False}}
    tokens = {}

    def interrupted(_signum, _frame):
        raise Refusal("lane_interrupted")
    previous = signal.signal(signal.SIGTERM, interrupted)
    started = time.monotonic()
    try:
        lane.command(*lane.idle_holder_argv(wanted["holder"], run_id, out_dir))
        data = s4.inspect_owned(wanted["holder"], run_id)
        if data is None:
            raise Refusal("holder_missing")
        holder_id = data["Id"]
        network = {"holder": s4.verify_holder(
            data, lane.namespace_probe(wanted["holder"], "python"), helper)}
        result["network_posture"] = network
        result["helper_runtime"] = s4.helper_runtime(wanted["holder"])
        lane.command("docker", "volume", "create", *lane.labels_argv(run_id), wanted["volume"])
        lane.command(*core_argv(lane, wanted["core"], run_id, wanted["holder"], wanted["volume"],
                                core_image["image"]))
        lane.stream_in(["docker", "cp", "-", f"{wanted['core']}:{lane.CONFIG_TARGET}"],
                       lane.config_archive({"configuration.yaml": CONFIGURATION_YAML}))
        lane.command("docker", "start", wanted["core"])
        result["core_container"] = lane.verify_core(
            s4.inspect_owned(wanted["core"], run_id) or {}, holder_id, core_image,
            wanted["volume"])
        network["before_capture"] = lane.posture(wanted)
        done = lane.command(*s4.exec_argv(wanted["holder"], HOLDER_SCRIPT, "holder",
                                          "--out", HOLDER_OUT),
                            check=False, timeout=HOLDER_SECONDS)
        complete, found = lane.seed_output(done.stdout)
        tokens.update(found)
        summary = s4.read_json(out_dir / "capture" / "summary.json")
        result["capture"] = {key: summary.get(key) for key in (
            "all_steps_ok", "failure", "failure_type", "imported_rows", "rows",
            "five_minute_window", "steps")}
        result["capture"]["cases"] = len(summary.get("cases") or [])
        network["after_capture"] = lane.posture(wanted)
        if done.returncode or not complete or set(tokens) != set(lane.TOKEN_NAMES):
            raise Refusal("capture_incomplete")
        result["result"] = "PASS"
    except BaseException as exc:  # WITHHELD, with a fixed token only.
        result.update(result="WITHHELD", failure_type=type(exc).__name__,
                      failure=str(exc) if isinstance(exc, Refusal) else "unexpected_error")
    finally:
        try:
            for key in ("core", "holder"):
                target = run_dir / (key + ".log")
                if not target.exists() and s4.inspect_owned(wanted[key], run_id) is not None:
                    s4.bounded_logs(wanted[key], target)
            result["cleanup"] = lane.cleanup(wanted, run_id)
        except BaseException as exc:
            result.update(result="WITHHELD",
                          cleanup={"clean": False, "failure_type": type(exc).__name__})
        try:
            scan = lane.secret_scan(run_dir, tokens)
            result["secret_scan"] = scan
            if scan["files_removed_for_a_secret"] or scan["links"]:
                result.update(result="WITHHELD", failure="secret_or_link_in_stored_files")
        except BaseException as exc:
            result.update(result="WITHHELD", failure="stored_files_not_scanned",
                          failure_type=type(exc).__name__)
        result.update(ended=now(), seconds=round(time.monotonic() - started, 1),
                      host_at_end=s4.host_figures())
        receipt = lane.canonical(result)
        if any(needle in receipt for needle in lane.secret_needles(tokens)):
            receipt = lane.canonical({"model": MODEL, "command": args.command,
                                      "result": "WITHHELD", "run_id": run_id,
                                      "failure": "secret_reached_the_receipt",
                                      "cleanup": result["cleanup"]})
            result.update(result="WITHHELD", failure="secret_reached_the_receipt")
        (run_dir / "receipt.json").write_bytes(receipt)
        lane.write_sums(run_dir)
        signal.signal(signal.SIGTERM, previous)
    launch.update(result=result["result"], failure=result.get("failure"),
                  cleanup_clean=result["cleanup"]["clean"])
    return 0 if result["result"] == "PASS" and result["cleanup"]["clean"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--run-dir", type=Path, required=True)
    run.add_argument("--launch-log", type=Path, required=True)
    run.add_argument("--note", action="append")
    holder = commands.add_parser("holder")
    holder.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "holder":
        return holder_main(args.out)
    import upstream_catalog_capture_local as s4

    launch = {"command": args.command, "run_dir": str(args.run_dir), "started": s4.now(),
              "execution_started": False, "notes": list(args.note or [])}
    try:
        code = execute(args, launch)
    except s4.Refusal as exc:
        launch.update(result="REFUSED" if not launch["execution_started"] else "WITHHELD",
                      failure=str(exc))
        code = 2 if not launch["execution_started"] else 1
    except Exception as exc:  # noqa: BLE001 - the launch log names the type only.
        launch.update(result="ERROR", failure=type(exc).__name__)
        code = 3
    launch["ended"] = s4.now()
    args.launch_log.parent.mkdir(parents=True, exist_ok=True)
    with args.launch_log.open("a", encoding="ascii") as log:
        log.write(json.dumps(launch, sort_keys=True) + "\n")
    print(json.dumps(launch, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
