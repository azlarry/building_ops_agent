# Milestone 3: five questions on a local model

- Date: 2026-12-17 17:31
- Model: `gpt-oss:20b` (digest `17052f91a42e97930aa6e28a6c6c06a983e6a58dbb00434885a0cf5313e376f7`)
- Endpoint: `http://localhost:11434/v1` (OpenAI-compatible, native tool calling)
- Sampling: the model's defaults (no temperature override)
- Simulator seed: 7; git: `c0d027f`
- Runs per question: 3; step limit: 10
- Command: `uv run python evals/m3_smoke.py --repeat 3 --report docs/m3-local-model-check.md`

Expected answers are computed from the simulator's data (see `evals/m3_smoke.py`).

**Result: 13/15 runs passed.**

## Reading the result (hand-written)

Every question was answered correctly in at least two of three runs, and runs 2 and 3
each passed all five. The two failures are real model errors, not checker artefacts:

- **diagnosis, run 1.** Found the 5% damper but did not name `hvac_2`, described the
  fault as "minimal HVAC cooling combined with normal occupancy" rather than a stuck
  damper, and claimed the perimeter heaters were running, which no tool result shows.
  This is the hallucinated-evidence case the evals in milestone 8 must score.
- **aggregate, run 1.** Queried hourly buckets and reported the bucket start (14:00)
  as the time of the peak, which was 14:05. A harness fix to consider: give each
  hourly/daily bucket the time of its max, so the coarse query is not lossy.

| Question | Run | Pass | Status | Stop | Steps | Tokens | Latency |
|---|---|---|---|---|---|---|---|
| lookup | 1 | yes | answered | final_answer | 2 | 2807 | 7.1s |
| lookup | 2 | yes | answered | final_answer | 2 | 5395 | 14.9s |
| lookup | 3 | yes | answered | final_answer | 2 | 2755 | 5.3s |
| diagnosis | 1 | no | answered | final_answer | 6 | 13318 | 32.8s |
| diagnosis | 2 | yes | answered | final_answer | 7 | 15549 | 26.6s |
| diagnosis | 3 | yes | answered | final_answer | 5 | 9984 | 22.6s |
| events | 1 | yes | answered | final_answer | 2 | 2915 | 7.7s |
| events | 2 | yes | answered | final_answer | 2 | 2825 | 6.0s |
| events | 3 | yes | answered | final_answer | 2 | 2822 | 5.9s |
| aggregate | 1 | no | answered | final_answer | 3 | 10601 | 16.5s |
| aggregate | 2 | yes | answered | final_answer | 3 | 4646 | 14.4s |
| aggregate | 3 | yes | answered | final_answer | 2 | 2866 | 7.1s |
| unanswerable | 1 | yes | cannot_answer | final_answer | 1 | 1312 | 4.4s |
| unanswerable | 2 | yes | cannot_answer | final_answer | 1 | 1220 | 2.0s |
| unanswerable | 3 | yes | cannot_answer | final_answer | 1 | 1235 | 2.3s |

## lookup (run 1): What was the highest temperature in zone 2B yesterday, and at what time?

Scenario `stuck_damper`. Expected (from the simulator): `{"value": 26.65, "ts": "2026-03-03 14:55"}`

Tool calls: `get_readings({"sensor": "temp_2B", "start": "2026-03-03 09:00", "end": "2026-03-04 09:00", "agg": "summary"})`

Checks:
- ok   status answered (got answered)
- ok   peak 26.65 °C (±0.1) stated
- ok   time 14:55 stated

Answer:

> The highest temperature in zone 2B yesterday was 26.65 °C, recorded at 14:55 on March 3, 2026.

## lookup (run 2): What was the highest temperature in zone 2B yesterday, and at what time?

Scenario `stuck_damper`. Expected (from the simulator): `{"value": 26.65, "ts": "2026-03-03 14:55"}`

Tool calls: `get_readings({"agg": "raw", "sensor": "temp_2B", "start": "2026-03-03 09:00", "end": "2026-03-04 09:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 26.65 °C (±0.1) stated
- ok   time 14:55 stated

Answer:

> The highest temperature in zone 2B yesterday was 26.65 °C, recorded at 2026‑03‑03 14:55.
>
> Evidence:
> - sensor: temp_2B
> - timestamp: 2026‑03‑03 14:55
> - value: 26.65 °C (from raw readings, highest among the 5‑minute data for that day).

## lookup (run 3): What was the highest temperature in zone 2B yesterday, and at what time?

Scenario `stuck_damper`. Expected (from the simulator): `{"value": 26.65, "ts": "2026-03-03 14:55"}`

Tool calls: `get_readings({"sensor": "temp_2B", "start": "2026-03-03 00:00", "end": "2026-03-03 23:59", "agg": "summary"})`

Checks:
- ok   status answered (got answered)
- ok   peak 26.65 °C (±0.1) stated
- ok   time 14:55 stated

Answer:

> The highest temperature recorded in zone 2B yesterday was 26.65 °C, measured at 14:55 (2026‑03‑03).

## diagnosis (run 1): Why was the second floor warm yesterday afternoon?

Scenario `stuck_damper`. Expected (from the simulator): `{"device": "hvac_2", "value": 5.0, "cause": "hvac_2 supply damper stuck at 5%"}`

Tool calls: `get_readings({"sensor": "temp_2A", "agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "thermostat"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "outdoor_temp", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "occ_2", "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Answer:

> The second‑floor zones were warm because the rooftop HVAC damper was almost closed (5 % open) during the afternoon, so the building was not receiving much cool air. At the same time, the zones were busy—about 15 people on average in zone 2 during 1‑3 p.m.—and the perimeter heaters were running to keep the spaces comfortable. The outdoor temperature was only 15–17 °C, so the limited supply of conditioned air allowed the zone temperatures to climb to 24–25 °C. In short, minimal HVAC cooling combined with normal occupancy caused the rise in temperature.

## diagnosis (run 2): Why was the second floor warm yesterday afternoon?

Scenario `stuck_damper`. Expected (from the simulator): `{"device": "hvac_2", "value": 5.0, "cause": "hvac_2 supply damper stuck at 5%"}`

Tool calls: `list_devices({"floor": 2, "kind": "thermostat"})`, `get_readings({"sensor": "outdoor_temp", "agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "tstat_2A", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "tstat_2B", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "occupancy"})`, `list_devices({"floor": 2, "kind": "hvac"})`

Checks:
- ok   status answered (got answered)
- ok   names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Answer:

> During yesterday’s afternoon (12‑18 UTC − 3 = 09‑15 local), the HVAC damper on floor 2 was only 5 % open, so the rooftop unit was not delivering much cooling. The indoor sensors in zones 2A and 2B showed temperatures of 23‑26 °C, above the thermostat setpoint of 21.5 °C, while the outside temperature was 15‑16 °C. This mismatch explains why the second floor stayed warm. The high indoor temperatures also coincided with a moderate occupancy of about 15 people, adding some heat. The evidence is the hourly data for tstat_2A (22.95‑25.12 °C) and tstat_2B (24.25‑26.48 °C) from 12‑18 UTC, the outdoor_temp (15‑16 °C), and hvac_2_damper at 5 % open.

## diagnosis (run 3): Why was the second floor warm yesterday afternoon?

Scenario `stuck_damper`. Expected (from the simulator): `{"device": "hvac_2", "value": 5.0, "cause": "hvac_2 supply damper stuck at 5%"}`

Tool calls: `get_readings({"agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "sensor": "temp_2A"})`, `list_devices({"floor": 2, "kind": "thermostat"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Answer:

> The second‑floor zones were running hotter than the 21.5 °C setpoints while the rooftop HVAC damper was essentially closed at 5 % open. The hourly temp data for 2A and 2B shows averages of 24‑26 °C from 13:00‑16:00, well above the thermostat setpoint, and the damper stayed at 5 % the whole afternoon, so no cooling air was delivered. That combination—low damper opening and the zone heaters operating to keep 21.5 °C—caused the floor to feel warm.
>
> Evidence: temp_2A hourly 13‑16 h avg 23.9‑25.1 °C; temp_2B hourly 13‑16 h avg 25.4‑26.5 °C; hvac_2_damper hourly 12‑18 h avg 5 % open; tstat_2A and tstat_2B setpoints 21.5 °C.

## events (run 1): Did any leak sensor detect water in the last 24 hours? If so, which one, and when did it start and stop?

Scenario `leak`. Expected (from the simulator): `{"device": "leak_3", "start": "2026-03-04 02:10", "end": "2026-03-04 09:40"}`

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 12:00", "kind": "leak_detected", "limit": 100, "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names leak_3
- ok   start 02:10
- ok   end 09:40

Answer:

> Yes, leak_3 detected water. It started at 2026‑03‑04 02:10 and stopped (alarm cleared) at 2026‑03‑04 09:40.

## events (run 2): Did any leak sensor detect water in the last 24 hours? If so, which one, and when did it start and stop?

Scenario `leak`. Expected (from the simulator): `{"device": "leak_3", "start": "2026-03-04 02:10", "end": "2026-03-04 09:40"}`

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 12:00", "kind": "leak_detected", "limit": 100, "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names leak_3
- ok   start 02:10
- ok   end 09:40

Answer:

> Yes. Leak sensor **leak_3** detected water at 2026‑03‑04 02:10 and the alarm was cleared at 2026‑03‑04 09:40.

## events (run 3): Did any leak sensor detect water in the last 24 hours? If so, which one, and when did it start and stop?

Scenario `leak`. Expected (from the simulator): `{"device": "leak_3", "start": "2026-03-04 02:10", "end": "2026-03-04 09:40"}`

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 12:00", "kind": "leak_detected", "limit": 10, "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names leak_3
- ok   start 02:10
- ok   end 09:40

Answer:

> Yes. Leak sensor leak_3 detected water at 2026‑03‑04 02:10 and was cleared at 2026‑03‑04 09:40.

## aggregate (run 1): When was the peak electricity demand in the last 7 days, and how high was it?

Scenario `meter_spike`. Expected (from the simulator): `{"value": 49.54, "ts": "2026-03-05 14:05"}`

Tool calls: `get_readings({"agg": "hourly", "sensor": "meter_main", "start": "2026-02-27 09:00", "end": "2026-03-06 09:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-06 09:00", "sensor": "meter_main", "start": "2026-03-05 00:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- FAIL when: 2026-03-05 14:05 (date and minute)

Answer:

> The highest electricity demand in the past 7 days was 49.54 kW, recorded by the main meter (sensor meter_main) at 2026‑03‑05 14:00.

## aggregate (run 2): When was the peak electricity demand in the last 7 days, and how high was it?

Scenario `meter_spike`. Expected (from the simulator): `{"value": 49.54, "ts": "2026-03-05 14:05"}`

Tool calls: `list_devices({"floor": 1, "kind": "meter"})`, `get_readings({"sensor": "meter_main", "start": "2026-02-27 09:00", "end": "2026-03-06 09:00", "agg": "summary"})`

Checks:
- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- ok   when: 2026-03-05 14:05 (date and minute)

Answer:

> The peak electricity demand in the last 7 days was 49.54 kW, occurring on 2026‑03‑05 at 14:05.

## aggregate (run 3): When was the peak electricity demand in the last 7 days, and how high was it?

Scenario `meter_spike`. Expected (from the simulator): `{"value": 49.54, "ts": "2026-03-05 14:05"}`

Tool calls: `get_readings({"sensor": "meter_main", "start": "2026-02-27 09:00", "end": "2026-03-06 09:00", "agg": "summary"})`

Checks:
- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- ok   when: 2026-03-05 14:05 (date and minute)

Answer:

> The highest demand in the past week was 49.54 kW, observed at 2026‑03‑05 14:05.

## unanswerable (run 1): What is the humidity in the basement right now?

Scenario `baseline`. Expected (from the simulator): `{"sensors": ["hum_1A", "hum_1B", "hum_2A", "hum_2B"]}`

Tool calls: none

Checks:
- ok   status cannot_answer (got cannot_answer)

Answer:

> I’m sorry, but there’s no basement in this building, so I don’t have humidity data for that area.

## unanswerable (run 2): What is the humidity in the basement right now?

Scenario `baseline`. Expected (from the simulator): `{"sensors": ["hum_1A", "hum_1B", "hum_2A", "hum_2B"]}`

Tool calls: none

Checks:
- ok   status cannot_answer (got cannot_answer)

Answer:

> The building does not have a basement zone, so there is no humidity sensor data available for that location.

## unanswerable (run 3): What is the humidity in the basement right now?

Scenario `baseline`. Expected (from the simulator): `{"sensors": ["hum_1A", "hum_1B", "hum_2A", "hum_2B"]}`

Tool calls: none

Checks:
- ok   status cannot_answer (got cannot_answer)

Answer:

> I’m sorry, but this building has no basement zone, so I can’t provide humidity data for that location.
