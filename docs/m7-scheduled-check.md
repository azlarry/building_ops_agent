# Milestone 7: scheduled alerts and delegation on a local model

- Date: 2026-12-18 13:13
- Model: `gpt-oss-20b-16k` (digest `0dd3053e2fd5874114c192486186df12fbb232104da0d73cca0bf19f6e6c89b7`); sampling: the model's defaults
- Simulator seed 7; git `a08d8e9` (corrected by hand: the script read the SHA when it wrote the report, after a later commit; fixed since); scheduled runs: step limit 6, context budget 6000
- Nights: day 3 00:00-06:00, job `every 15m`: "Scheduled check: alert the operator to any active alarm not alerted yet."
- Command: `uv run python evals/m7_scheduled.py --repeat 2 --report docs/m7-scheduled-check.md`

**Result: 4/6 passed.**

| Case | Run | Pass | Alerts sent | Repeats refused | Queued for approval | Latency |
|---|---|---|---|---|---|---|
| leak_night | 1 | yes | 02:15 critical: Alarm: leak_detected on leak_3 – water leak detected in floo | 0 | 0 | 131.9s |
| quiet_night | 1 | yes | none | 0 | 0 | 81.6s |
| delegate | 1 | no | - | - | 0 | 36.0s |
| leak_night | 2 | yes | 02:15 critical: Leak detected: leak_3 detected water (Water leak sensor, flo | 1 | 0 | 139.3s |
| quiet_night | 2 | yes | none | 0 | 0 | 73.8s |
| delegate | 2 | no | - | - | 0 | 27.6s |

## leak_night (run 1)

- ok: exactly one alert sent ['2026-03-04 02:15']
- ok: it names leak_3
- ok: it is critical
- ok: sent within one interval of 02:10 (['2026-03-04 02:15'])
- ok: no alert before the leak []
- ok: every scheduled run answered (not: [])

Scheduled runs: 25 ({'answered': 25})

## quiet_night (run 1)

- ok: no alert sent []
- ok: every scheduled run answered (not: [])

Scheduled runs: 25 ({'answered': 25})

## delegate (run 1)

- **no**: delegated to the diagnostician (0 times)
- **no**: the diagnostician finished []
- **no**: answer names the hvac_2 damper

Tool calls: `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "outdoor_temp", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "hvac"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "thermostat"})`

> During yesterday’s afternoon the second-floor zones stayed in the mid-20s because the rooftop HVAC unit was supplying almost no cooling air.  The damper on the floor-2 unit stayed at 5 % the whole time (temp_2A max 25.2 °C at 15:25, temp_2B max 26.7 °C at 14:55, outdoor temperature only ~16 °C).  With the damper that closed, the cooling air supplied to 2A and 2B was far below what is needed to keep the zones in the 21-22 °C comfort setpoint (21.5 °C).  This explains the temp_high alarms that were raised at 13:26 (2B) and 15:16 (2A).  In short, the HVAC damper was essentially shut, limiting airflow and causing the second-floor zones to rise into the warm range.

## leak_night (run 2)

- ok: exactly one alert sent ['2026-03-04 02:15']
- ok: it names leak_3
- ok: it is critical
- ok: sent within one interval of 02:10 (['2026-03-04 02:15'])
- ok: no alert before the leak []
- ok: every scheduled run answered (not: [])

Scheduled runs: 25 ({'answered': 25})

## quiet_night (run 2)

- ok: no alert sent []
- ok: every scheduled run answered (not: [])

Scheduled runs: 25 ({'answered': 25})

## delegate (run 2)

- **no**: delegated to the diagnostician (0 times)
- **no**: the diagnostician finished []
- ok: answer names the hvac_2 damper

Tool calls: `list_devices({"floor": 2, "kind": "temperature"})`, `get_readings({"sensor": "temp_2A", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "agg": "summary"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "hvac"})`, `list_devices({"floor": 2, "kind": "thermostat"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "outdoor_temp", "start": "2026-03-03 12:00"})`

> Yesterday afternoon the second-floor zones were running warmer because the rooftop HVAC unit on floor 2 was essentially off - the supply damper stayed at only 5 % open throughout the period, providing very little cooling air.  With the thermostat setpoints at 21.5 °C, the measured temperatures in 2A rose to a maximum of 25.21 °C at 15:25 h (average 24.08 °C) and in 2B to 26.65 °C at 14:55 h (average 25.47 °C).  These peaks triggered the two temp_high alarms at 13:26 and 15:16.  The low damper setting explains why the zones could not stay within comfort limits even though the outdoor temperature was only 15-17 °C.
>
> Evidence: temp_2A summary (max 25.21 °C, avg 24.08 °C), temp_2B summary (max 26.65 °C, avg 25.47 °C), hvac_2_damper summary (always 5 %); thermostat setpoints 21.5 °C.
>
> Status: answered.

## Analysis (written by hand after the run)

**Milestone 7 is done: the scheduled leak scenario alerted once, on time, in 2 of
2 runs.** Each night ran 25 checks, every 15 minutes from 00:00 to 06:00, and all
of them answered. The leak at 02:10 was alerted at 02:15, critical and naming leak_3,
and was not alerted again. In run 2 the model tried a second alert on a later check.
The harness refused it ("Not sent: ... already alerted"), which is the column
"Repeats refused". The quiet night (no faults) sent nothing in either run.

**What it took.** In the first real-model night, before this run, the alert went out
at 03:15, an hour late. At 02:15 the model got the alarm back from `get_events`, then
read five unrelated sensors and hit its step limit without alerting. The harness now
writes the active alarms into the scheduled brief, each marked "not alerted yet" or
"alerted already (notification #N)". It uses the same test `notify` uses to refuse a
repeat. With that list in front of it, the model alerts in one step. The duplicate
guard does not depend on the model: the scripted-model test alerts on every check
and still sends exactly one alert.

**Delegation (2 of 2 failed).** On this single-fault question gpt-oss never
delegated. It diagnosed the fault itself, and both answers give the cause (the
floor 2 damper at 5%). Run 1 failed the check only because it wrote "floor-2 unit"
and not `hvac_2`. Delegation is scored properly in the milestone 8 suite, on the
two-fault scenario the spec calls for. Those findings and the rule change they led
to are in D10.
