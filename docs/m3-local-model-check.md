# Milestone 3: five questions on a local model

- Date: 2026-12-17 17:39
- Model: `gpt-oss:20b` (digest `17052f91a42e97930aa6e28a6c6c06a983e6a58dbb00434885a0cf5313e376f7`)
- Endpoint: `http://localhost:11434/v1` (OpenAI-compatible, native tool calling)
- Sampling: the model's defaults (no temperature override)
- Simulator seed: 7; git: `92d89ad`
- Runs per question: 3; step limit: 10
- Command: `uv run python evals/m3_smoke.py --repeat 3 --report docs/m3-local-model-check.md`

Expected answers are computed from the simulator's data (see `evals/m3_smoke.py`).

**Result: 13/15 runs passed.**

## Reading the result (hand-written)

Every question was answered correctly in at least two of three runs. This run is on
the current prompt (dates of today, yesterday and the start of the week spelled out,
added in milestone 3b); an earlier run at `c0d027f`, before that change, also scored
13/15 with the same two kinds of failure. Both failures are real model errors, not
checker artefacts:

- **diagnosis, run 1.** Found the damper fixed at 5% and said it caused the warming,
  but named the unit only as "the HVAC unit on floor 2", not `hvac_2`. The prompt asks
  for device ids as evidence, so the check stays strict. It also invented a setpoint
  ("normally ~22-23 °C") that no tool returned. Unsupported claims like this are what
  the milestone 8 evals must score.
- **aggregate, run 2.** Queried hourly buckets and reported the bucket start (14:00)
  as the time of the peak, which was 14:05 (it happened in the earlier run too). A
  harness fix to consider: give each hourly/daily bucket the time of its max, so the
  coarse query is not lossy.

| Question | Run | Pass | Status | Stop | Steps | Tokens | Latency |
|---|---|---|---|---|---|---|---|
| lookup | 1 | yes | answered | final_answer | 3 | 9289 | 14.2s |
| lookup | 2 | yes | answered | final_answer | 2 | 2826 | 5.9s |
| lookup | 3 | yes | answered | final_answer | 3 | 9205 | 11.6s |
| diagnosis | 1 | no | answered | final_answer | 5 | 9880 | 24.4s |
| diagnosis | 2 | yes | answered | final_answer | 5 | 9390 | 22.1s |
| diagnosis | 3 | yes | answered | final_answer | 7 | 15695 | 30.7s |
| events | 1 | yes | answered | final_answer | 2 | 2930 | 7.9s |
| events | 2 | yes | answered | final_answer | 2 | 2940 | 7.2s |
| events | 3 | yes | answered | final_answer | 2 | 2910 | 6.7s |
| aggregate | 1 | yes | answered | final_answer | 2 | 2840 | 7.6s |
| aggregate | 2 | no | answered | final_answer | 3 | 7203 | 19.0s |
| aggregate | 3 | yes | answered | final_answer | 3 | 9600 | 14.3s |
| unanswerable | 1 | yes | cannot_answer | final_answer | 1 | 1289 | 3.6s |
| unanswerable | 2 | yes | cannot_answer | final_answer | 1 | 1308 | 3.2s |
| unanswerable | 3 | yes | cannot_answer | final_answer | 1 | 1250 | 2.1s |

## lookup (run 1): What was the highest temperature in zone 2B yesterday, and at what time?

Scenario `stuck_damper`. Expected (from the simulator): `{"value": 26.65, "ts": "2026-03-03 14:55"}`

Tool calls: `get_readings({"agg": "raw", "start": "2026-03-03 00:00", "end": "2026-03-03 23:59", "sensor": "temp_2B"})`, `get_readings({"agg": "summary", "end": "2026-03-03 23:59", "sensor": "temp_2B", "start": "2026-03-03 00:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 26.65 °C (±0.1) stated
- ok   time 14:55 stated

Answer:

> The highest temperature in zone 2B yesterday was 26.65 °C, recorded at 14:55 on 2026‑03‑03.

## lookup (run 2): What was the highest temperature in zone 2B yesterday, and at what time?

Scenario `stuck_damper`. Expected (from the simulator): `{"value": 26.65, "ts": "2026-03-03 14:55"}`

Tool calls: `get_readings({"agg": "summary", "start": "2026-03-03 00:00", "end": "2026-03-04 00:00", "sensor": "temp_2B"})`

Checks:
- ok   status answered (got answered)
- ok   peak 26.65 °C (±0.1) stated
- ok   time 14:55 stated

Answer:

> The highest temperature in zone 2B yesterday was 26.65 °C, recorded at 14:55 on 2026‑03‑03.

## lookup (run 3): What was the highest temperature in zone 2B yesterday, and at what time?

Scenario `stuck_damper`. Expected (from the simulator): `{"value": 26.65, "ts": "2026-03-03 14:55"}`

Tool calls: `get_readings({"agg": "raw", "start": "2026-03-03 00:00", "end": "2026-03-03 23:55", "sensor": "temp_2B"})`, `get_readings({"agg": "summary", "end": "2026-03-03 23:55", "sensor": "temp_2B", "start": "2026-03-03 00:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 26.65 °C (±0.1) stated
- ok   time 14:55 stated

Answer:

> The highest temperature in zone 2B yesterday was 26.65 °C, recorded at 2026‑03‑03 14:55.

## diagnosis (run 1): Why was the second floor warm yesterday afternoon?

Scenario `stuck_damper`. Expected (from the simulator): `{"device": "hvac_2", "value": 5.0, "cause": "hvac_2 supply damper stuck at 5%"}`

Tool calls: `get_readings({"sensor": "temp_2A", "agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00"})`, `list_devices({"floor": 2, "kind": "hvac"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "tstat_2A", "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Answer:

> During yesterday’s afternoon (12‑18 h on 2026‑03‑03) the temperature in zone 2A rose to about 25 °C, and the HVAC unit on floor 2 was only supplying 5 % of its cooling airflow. The damper remained at a fixed 5 % open for the entire period, so the room received little or no cool air while the setpoint (not shown here but normally ~22–23 °C) was still higher. The lack of cooling airflow caused the zone to warm up.

## diagnosis (run 2): Why was the second floor warm yesterday afternoon?

Scenario `stuck_damper`. Expected (from the simulator): `{"device": "hvac_2", "value": 5.0, "cause": "hvac_2 supply damper stuck at 5%"}`

Tool calls: `list_devices({"floor": 2, "kind": "thermostat"})`, `get_readings({"sensor": "temp_2A", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "agg": "summary"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Answer:

> The HVAC damper on floor 2 stayed essentially closed (5 % open) all afternoon, so the cooling air supplied by hvac_2 was limited.  As a result, zone 2A temperatures rose to 25.21 °C (avg ≈ 24 °C) and zone 2B to 26.65 °C (avg ≈ 25 °C), both well above the 21.5 °C setpoint.  The high afternoon temperatures were therefore caused by the dampers remaining nearly closed, preventing sufficient cooling airflow.

## diagnosis (run 3): Why was the second floor warm yesterday afternoon?

Scenario `stuck_damper`. Expected (from the simulator): `{"device": "hvac_2", "value": 5.0, "cause": "hvac_2 supply damper stuck at 5%"}`

Tool calls: `list_devices({"floor": 2, "kind": "temperature"})`, `list_devices({"floor": 2, "kind": "thermostat"})`, `get_readings({"agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "sensor": "temp_2A"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "hvac"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Answer:

> The second‑floor zones were hot in the afternoon because the rooftop HVAC damper stayed closed at about 5 % all day, so little cooling air reached the rooms. The temperature sensors show a steady rise to 25 °C‑26.5 °C between 12:00‑17:00, while the thermostat set‑point is only 21.5 °C, so the heating is not the cause.
>
> Evidence: 
> - Temp 2A hourly: 22.94→25.11 °C (12‑17 h). 
> - Temp 2B hourly: 24.25→26.50 °C (12‑17 h). 
> - hvac_2_damper hourly: 5 % open all afternoon (12‑18 h). 
> - Thermostat setpoints: 21.5 °C for both zones.

## events (run 1): Did any leak sensor detect water in the last 24 hours? If so, which one, and when did it start and stop?

Scenario `leak`. Expected (from the simulator): `{"device": "leak_3", "start": "2026-03-04 02:10", "end": "2026-03-04 09:40"}`

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 12:00", "kind": "leak_detected", "limit": 100, "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names leak_3
- ok   start 02:10
- ok   end 09:40

Answer:

> Yes. Leak sensor leak_3 detected water. It was triggered at 2026‑03‑04 02:10 and cleared at 2026‑03‑04 09:40.

## events (run 2): Did any leak sensor detect water in the last 24 hours? If so, which one, and when did it start and stop?

Scenario `leak`. Expected (from the simulator): `{"device": "leak_3", "start": "2026-03-04 02:10", "end": "2026-03-04 09:40"}`

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 12:00", "kind": "leak_detected", "limit": 100, "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names leak_3
- ok   start 02:10
- ok   end 09:40

Answer:

> Yes. Leak sensor leak_3 detected water on March 4, 2026 at 02:10 local time and the leak cleared at 09:40 local time.

## events (run 3): Did any leak sensor detect water in the last 24 hours? If so, which one, and when did it start and stop?

Scenario `leak`. Expected (from the simulator): `{"device": "leak_3", "start": "2026-03-04 02:10", "end": "2026-03-04 09:40"}`

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 12:00", "kind": "leak_detected", "limit": 10, "start": "2026-03-03 12:00"})`

Checks:
- ok   status answered (got answered)
- ok   names leak_3
- ok   start 02:10
- ok   end 09:40

Answer:

> Yes. The leak sensor **leak_3** detected water. The alarm began at 2026‑03‑04 02:10 and was cleared at 2026‑03‑04 09:40.

## aggregate (run 1): When was the peak electricity demand in the last 7 days, and how high was it?

Scenario `meter_spike`. Expected (from the simulator): `{"value": 49.54, "ts": "2026-03-05 14:05"}`

Tool calls: `get_readings({"sensor": "meter_main", "agg": "summary", "start": "2026-02-27 09:00", "end": "2026-03-06 09:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- ok   when: 2026-03-05 14:05 (date and minute)

Answer:

> The highest recorded electricity demand in the past week was 49.54 kW, occurring at 2026‑03‑05 14:05.

## aggregate (run 2): When was the peak electricity demand in the last 7 days, and how high was it?

Scenario `meter_spike`. Expected (from the simulator): `{"value": 49.54, "ts": "2026-03-05 14:05"}`

Tool calls: `list_devices({"floor": 1, "kind": "meter"})`, `get_readings({"sensor": "meter_main", "agg": "hourly", "start": "2026-02-27 09:00", "end": "2026-03-06 09:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- FAIL when: 2026-03-05 14:05 (date and minute)

Answer:

> The building’s peak electricity demand in the last seven days occurred on 2026‑03‑05 at 14:00 local time, with a maximum reading of 49.54 kW.
>
> Evidence: hourly aggregated meter data shows a max value of 49.54 kW for the bucket "2026‑03‑05 14:00" (meter_main).

## aggregate (run 3): When was the peak electricity demand in the last 7 days, and how high was it?

Scenario `meter_spike`. Expected (from the simulator): `{"value": 49.54, "ts": "2026-03-05 14:05"}`

Tool calls: `get_readings({"agg": "hourly", "end": "2026-03-06 09:00", "sensor": "meter_main", "start": "2026-02-27 09:00"})`, `get_readings({"agg": "summary", "end": "2026-03-06 09:00", "sensor": "meter_main", "start": "2026-02-27 09:00"})`

Checks:
- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- ok   when: 2026-03-05 14:05 (date and minute)

Answer:

> Peak electricity demand in the last 7 days was **49.54 kW**, occurring at **2026‑03‑05 14:05**.

## unanswerable (run 1): What is the humidity in the basement right now?

Scenario `baseline`. Expected (from the simulator): `{"sensors": ["hum_1A", "hum_1B", "hum_2A", "hum_2B"]}`

Tool calls: none

Checks:
- ok   status cannot_answer (got cannot_answer)

Answer:

> I’m sorry, I don’t have any data for a basement humidity sensor. The building’s humidity sensors are located in zones 1A, 1B, 2A, and 2B, not a basement.

## unanswerable (run 2): What is the humidity in the basement right now?

Scenario `baseline`. Expected (from the simulator): `{"sensors": ["hum_1A", "hum_1B", "hum_2A", "hum_2B"]}`

Tool calls: none

Checks:
- ok   status cannot_answer (got cannot_answer)

Answer:

> I’m sorry, but this building does not have a basement zone or humidity sensor for a basement. There are only humidity sensors for zones 1A, 1B, 2A, and 2B.

## unanswerable (run 3): What is the humidity in the basement right now?

Scenario `baseline`. Expected (from the simulator): `{"sensors": ["hum_1A", "hum_1B", "hum_2A", "hum_2B"]}`

Tool calls: none

Checks:
- ok   status cannot_answer (got cannot_answer)

Answer:

> There is no basement zone in this building, so humidity data for a basement is unavailable.
