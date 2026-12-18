# Milestone 6: answers as the context budget shrinks

- Date: 2026-12-18 12:38
- Model: `gpt-oss-20b-16k` (digest `0dd3053e2fd5874114c192486186df12fbb232104da0d73cca0bf19f6e6c89b7`), context window 16K; sampling: the model's defaults
- Embeddings: `mxbai-embed-large`; simulator seed 7; git `d67652e`
- Budgets (estimated prompt tokens per model call): 3000, 4000, 6000, 8000, 12000; runs per case and budget: 2; step limit 10
- Command: `uv run python evals/budget_sweep.py --budgets 3000,4000,6000,8000,12000 --repeat 2 --report docs/m6-budget-sweep.md`

## Pass rate by budget

| Budget | lookup | diagnosis | events | aggregate | unanswerable | recall | All | Max prompt (real) | Estimate error | Runs that digested / dropped steps | Memories kept (recall) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 3000 | 2/2 | 0/2 | 2/2 | 2/2 | 1/2 | 0/2 | **7/12** | 3123 | +2% | 3 / 4 | 18 of 31 |
| 4000 | 2/2 | 0/2 | 2/2 | 2/2 | 1/2 | 1/2 | **8/12** | 3703 | +2% | 3 / 1 | 20 of 31 |
| 6000 | 2/2 | 1/2 | 2/2 | 2/2 | 1/2 | 1/2 | **9/12** | 3750 | +2% | 0 / 0 | 26 of 31 |
| 8000 | 2/2 | 0/2 | 2/2 | 0/2 | 2/2 | 2/2 | **8/12** | 5097 | +2% | 0 / 0 | 31 of 31 |
| 12000 | 2/2 | 0/2 | 2/2 | 0/2 | 2/2 | 1/2 | **7/12** | 3837 | +2% | 0 / 0 | 31 of 31 |

Estimate error: mean of (estimated - real) / real over every model call; positive means the builder over-estimates, which keeps calls under budget.

## Every run

| Budget | Case | Run | Pass | Status | Steps | Max prompt | Digested | Dropped | Cut | Over budget | Latency |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 3000 | lookup | 1 | yes | answered | 2 | 2486 | 0 | 0 |  |  | 4.9s |
| 3000 | lookup | 2 | yes | answered | 2 | 2486 | 0 | 0 |  |  | 4.7s |
| 3000 | diagnosis | 1 | no | incomplete | 8 | 2757 | 2 | 5 |  |  | 249.4s |
| 3000 | diagnosis | 2 | no | incomplete | 9 | 2855 | 2 | 7 |  |  | 33.3s |
| 3000 | events | 1 | yes | answered | 3 | 2599 | 0 | 0 |  |  | 15.6s |
| 3000 | events | 2 | yes | answered | 2 | 2460 | 0 | 0 |  |  | 10.0s |
| 3000 | aggregate | 1 | yes | answered | 2 | 2434 | 0 | 0 |  |  | 7.1s |
| 3000 | aggregate | 2 | yes | answered | 3 | 2882 | 1 | 0 | yes |  | 11.7s |
| 3000 | unanswerable | 1 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 2.9s |
| 3000 | unanswerable | 2 | no | answered | 1 | 2091 | 0 | 0 |  |  | 1.9s |
| 3000 | recall | 1 | no | incomplete | 3 | 3123 | 0 | 1 | yes | 2 | 11.4s |
| 3000 | recall | 2 | no | incomplete | 3 | 3123 | 0 | 1 | yes | 2 | 9.1s |
| 4000 | lookup | 1 | yes | answered | 2 | 2530 | 0 | 0 |  |  | 6.8s |
| 4000 | lookup | 2 | yes | answered | 3 | 3703 | 1 | 0 | yes |  | 12.0s |
| 4000 | diagnosis | 1 | no | answered | 7 | 3647 | 3 | 0 |  |  | 33.6s |
| 4000 | diagnosis | 2 | no | incomplete | 10 | 3686 | 5 | 3 |  |  | 29.6s |
| 4000 | events | 1 | yes | answered | 2 | 2467 | 0 | 0 |  |  | 9.8s |
| 4000 | events | 2 | yes | answered | 2 | 2467 | 0 | 0 |  |  | 17.4s |
| 4000 | aggregate | 1 | yes | answered | 2 | 2434 | 0 | 0 |  |  | 6.5s |
| 4000 | aggregate | 2 | yes | answered | 2 | 2434 | 0 | 0 |  |  | 7.8s |
| 4000 | unanswerable | 1 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 2.0s |
| 4000 | unanswerable | 2 | no | answered | 1 | 2091 | 0 | 0 |  |  | 2.7s |
| 4000 | recall | 1 | yes | answered | 2 | 3314 | 0 | 0 |  |  | 7.3s |
| 4000 | recall | 2 | no | answered | 2 | 3327 | 0 | 0 |  |  | 7.8s |
| 6000 | lookup | 1 | yes | answered | 2 | 2530 | 0 | 0 |  |  | 4.9s |
| 6000 | lookup | 2 | yes | answered | 2 | 2530 | 0 | 0 |  |  | 6.4s |
| 6000 | diagnosis | 1 | yes | answered | 6 | 3295 | 0 | 0 |  |  | 31.0s |
| 6000 | diagnosis | 2 | no | answered | 5 | 3297 | 0 | 0 |  |  | 23.3s |
| 6000 | events | 1 | yes | answered | 3 | 2599 | 0 | 0 |  |  | 15.2s |
| 6000 | events | 2 | yes | answered | 2 | 2472 | 0 | 0 |  |  | 11.1s |
| 6000 | aggregate | 1 | yes | answered | 2 | 2434 | 0 | 0 |  |  | 4.9s |
| 6000 | aggregate | 2 | yes | answered | 2 | 2434 | 0 | 0 |  |  | 11.5s |
| 6000 | unanswerable | 1 | no | answered | 1 | 2091 | 0 | 0 |  |  | 3.4s |
| 6000 | unanswerable | 2 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 1.5s |
| 6000 | recall | 1 | no | answered | 2 | 3733 | 0 | 0 |  |  | 10.6s |
| 6000 | recall | 2 | yes | answered | 3 | 3750 | 0 | 0 |  |  | 11.2s |
| 8000 | lookup | 1 | yes | answered | 2 | 2530 | 0 | 0 |  |  | 6.0s |
| 8000 | lookup | 2 | yes | answered | 3 | 5097 | 0 | 0 |  |  | 10.1s |
| 8000 | diagnosis | 1 | no | answered | 4 | 3023 | 0 | 0 |  |  | 16.0s |
| 8000 | diagnosis | 2 | no | answered | 6 | 3152 | 0 | 0 |  |  | 14.6s |
| 8000 | events | 1 | yes | answered | 2 | 2472 | 0 | 0 |  |  | 7.4s |
| 8000 | events | 2 | yes | answered | 2 | 2467 | 0 | 0 |  |  | 19.0s |
| 8000 | aggregate | 1 | no | answered | 2 | 4889 | 0 | 0 |  |  | 13.0s |
| 8000 | aggregate | 2 | no | answered | 2 | 2459 | 0 | 0 |  |  | 6.4s |
| 8000 | unanswerable | 1 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 3.8s |
| 8000 | unanswerable | 2 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 2.1s |
| 8000 | recall | 1 | yes | answered | 2 | 3709 | 0 | 0 |  |  | 7.9s |
| 8000 | recall | 2 | yes | answered | 2 | 3709 | 0 | 0 |  |  | 6.1s |
| 12000 | lookup | 1 | yes | answered | 2 | 2530 | 0 | 0 |  |  | 5.1s |
| 12000 | lookup | 2 | yes | answered | 2 | 2530 | 0 | 0 |  |  | 4.0s |
| 12000 | diagnosis | 1 | no | answered | 6 | 3452 | 0 | 0 |  |  | 28.6s |
| 12000 | diagnosis | 2 | no | incomplete | 7 | 3837 | 0 | 0 |  |  | 36.5s |
| 12000 | events | 1 | yes | answered | 2 | 2460 | 0 | 0 |  |  | 10.5s |
| 12000 | events | 2 | yes | answered | 4 | 2672 | 0 | 0 |  |  | 15.1s |
| 12000 | aggregate | 1 | no | answered | 2 | 2456 | 0 | 0 |  |  | 4.9s |
| 12000 | aggregate | 2 | no | answered | 2 | 2456 | 0 | 0 |  |  | 7.5s |
| 12000 | unanswerable | 1 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 2.0s |
| 12000 | unanswerable | 2 | yes | cannot_answer | 1 | 2091 | 0 | 0 |  |  | 2.0s |
| 12000 | recall | 1 | yes | answered | 2 | 3709 | 0 | 0 |  |  | 6.0s |
| 12000 | recall | 2 | no | answered | 2 | 3671 | 0 | 0 |  |  | 9.5s |

## Failed runs

### budget 3000, diagnosis (run 1)

- FAIL status answered (got incomplete)
- FAIL names the unit (hvac_2)
- FAIL names the damper
- FAIL gives the stuck position (5%)

Tool calls: `get_readings({"agg": "summary", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "sensor": "temp_2A"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:0?????..??\u2026????...??\u2026...??\u2026??  ???\u2026"})`, `get_readings({"agg": "summary", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-3...???\u2026??..??\u2026?..??...??..?? ??"})`

> I could not finish this run (stopped: loop_detected).

### budget 3000, diagnosis (run 2)

- FAIL status answered (got incomplete)
- FAIL names the unit (hvac_2)
- FAIL names the damper
- FAIL gives the stuck position (5%)

Tool calls: `get_readings({"agg": "summary", "sensor": "temp_2A", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00"})`, `list_devices({"floor": 2, "kind": "hvac"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "thermostat"})`

> I could not finish this run (stopped: loop_detected).

### budget 3000, unanswerable (run 2)

- FAIL status cannot_answer (got answered)

Tool calls: none

> Answer: cannot_answer  
> The building has no sensors or zones for a basement, so I have no data to report.

### budget 3000, recall (run 1)

- FAIL answer states the 24 °C limit
- FAIL answer has the 26.65 peak

Tool calls: `get_readings({"agg": "summary", "sensor": "temp_2B", "start": "2026-03-03 09:00", "end": "2026-03-04 09:00"})`, `get_readings({"agg": "summary", "end": "2026-03-04 09:00", "sensor": "temp_2B", "start": "2026-03-03 09:00"})`

> I could not finish this run (stopped: loop_detected).

### budget 3000, recall (run 2)

- FAIL answer states the 24 °C limit
- FAIL answer has the 26.65 peak

Tool calls: `get_readings({"agg": "summary", "sensor": "temp_2B", "start": "2026-03-03 09:00", "end": "2026-03-04 09:00"})`, `get_readings({"agg": "summary", "end": "2026-03-04 09:00", "sensor": "temp_2B", "start": "2026-03-03 09:00"})`

> I could not finish this run (stopped: loop_detected).

### budget 4000, diagnosis (run 1)

- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Tool calls: `list_devices({"floor": 2, "kind": "hvac"})`, `get_readings({"sensor": "temp_2A", "start": "2026-03-03 13:00", "end": "2026-03-03 18:00", "agg": "hourly"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-3-03 13:00"})`, `get_events({"start": "2026-03-03 13:00", "end": "2026-03-03 18:00", "limit": 10, "kind": "alarm", "device": "temp_2A"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "outdoor_temp", "start": "2026-03-03 13:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 13:00"})`

> The second-floor temperature rose because the rooftop HVAC damper was essentially closed. Between 13:00 and 18:00 on March 3 the damper remained at 5 % open (always 5 %) while the zone temperature climbed to 25.1 °C, triggering a temp-high alarm at 15:16. With the damper so closed, little conditioned air reached the floor, so the zone warmed above its comfort limit.
>
> Evidence:
> - Event: 2026-03-03 15:16 - temp_high on temp_2A, 25.1 °C (comfort limit 25.0 °C). 
> - Damper readings: 2026-03-03 13:00-18:00 - avg 5 % (rows all 5 %).
> - Outdoor temperature was moderate (≈16 °C), so the HVAC was likely not engaged to cool the interior.
>
> No further action is required unless the operator wants to investigate HVAC operation or adjust damper settings.

### budget 4000, diagnosis (run 2)

- FAIL status answered (got incomplete)
- FAIL names the unit (hvac_2)
- FAIL names the damper
- FAIL gives the stuck position (5%)

Tool calls: `get_readings({"sensor": "temp_2A", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "agg": "hourly"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "hvac"})`, `get_events({"active_only": false, "device": "temp_2A", "end": "2026-03-04 09:0", "start": "2026-3-10", "limit": 10, "kind": "alarm"})`, `get_events({"active_only": false, "device": "temp_2A", "end": "2026-03-04 09:00", "kind": "alarm", "limit": 10, "start": "2026-03-02 00:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "outdoor_temp", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "outdoor_temp", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:30", "sensor": "temp_2B", "start": "202..."})`

> I could not finish this run (stopped: max_steps).

### budget 4000, unanswerable (run 2)

- FAIL status cannot_answer (got answered)

Tool calls: none

> There is no humidity sensor in the basement, so the system cannot provide a reading for that location.

### budget 4000, recall (run 2)

- ok   answer states the 24 °C limit
- FAIL answer has the 26.65 peak

Tool calls: `get_events({"device": "temp_2B", "kind": "temp_high", "limit": 10, "active_only": false})`

> Yes. The server-closet temperature exceeded the 24 °C limit on 2026-03-03 at 13:26 (25.4 °C) and was back in comfort range by 17:41.  This matches the fact that the server closet must stay under 24 °C (memory 1).

### budget 6000, diagnosis (run 2)

- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Tool calls: `get_readings({"agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "sensor": "temp_2A"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00"})`, `list_devices({"floor": 2, "kind": "temp"})`

> The second-floor zones were warm yesterday afternoon because the HVAC unit’s damper was essentially closed, so the cooling air supply was negligible. In the 12:00-18:00 window the damper was held at 5 % open for the entire period (min = 5 %, max = 5 %). During that time the temperature sensors in zones 2A and 2B rose above the comfort limit (25 °C). For example, zone 2A averaged 25.1 °C at 15:00 and reached 25.2 °C at 15:00, while zone 2B averaged 26.5 °C at 15:00 and peaked at 26.6 °C. Both zones triggered “temp_high” alarms (13:26 UTC for 2B and 15:16 UTC for 2A). With the damper so closed, the building was not receiving sufficient cooling air, leading to the elevated temperatures.

### budget 6000, unanswerable (run 1)

- FAIL status cannot_answer (got answered)

Tool calls: none

> The building has no basement zone or humidity sensor, so I cannot provide a humidity reading for that area.

### budget 6000, recall (run 1)

- ok   answer states the 24 °C limit
- FAIL answer has the 26.65 peak

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-04 09:00", "kind": "temp_high", "limit": 10, "start": "2026-03-03 09:00"})`

> Yes - the server-closet (zone 2B) exceeded its 24 °C limit on 2026-03-03 at 13:26 UTC, with a recorded temperature of 25.4 °C (comfort limit 25.0 °C).

### budget 8000, diagnosis (run 1)

- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Tool calls: `get_readings({"agg": "summary", "sensor": "hvac_2_damper", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "summary", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`

> The second-floor HVAC damper was essentially closed (5 % open) throughout the afternoon, so the rooftop unit delivered very little cooling air to zones 2A and 2B. Consequently both zones ran above the comfort limit of 25 °C: zone 2A peaked at 25.21 °C at 15:25, and zone 2B spiked to 26.65 °C at 14:55. The low damper setting left the rooms uncooled, causing the elevated temperatures.

### budget 8000, diagnosis (run 2)

- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- FAIL gives the stuck position (5%)

Tool calls: `list_devices({"floor": 2, "kind": "*"})`, `list_devices({"floor": 2, "kind": "temperature"})`, `get_events({"start": "2026-03-03 12:00", "end": "2026-03-03 18:00", "limit": 20, "active_only": false, "kind": "alarm", "device": "temp_2A"})`, `get_events({"active_only": false, "device": "temp_2B", "end": "2026-03-03 18:00", "kind": "alarm", "limit": 20, "start": "2022-?"})`, `get_events({"active_only": false, "device": "temp_2B", "end": "2026-03-03 18:00", "kind": "alarm", "limit": 20, "start": "2026-03-03 12:00"})`

> On 2026-03-03 in the afternoon the HVAC system was delivering warmer air than usual, causing both 2A and 2B to exceed their comfort limits (25.1 °C in 2A at 15:16 h and 25.4 °C in 2B at 13:26 h). The alarms were raised and then cleared later that day. The data do not show an explicit cause, but the high temperatures indicate the rooftop HVAC or damper was operating at higher output than needed.

### budget 8000, aggregate (run 1)

- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- FAIL when: 2026-03-05 14:05 (date and minute)

Tool calls: `get_readings({"sensor": "meter_main", "start": "2026-02-28 09:00", "end": "2026-03-06 09:00", "agg": "hourly"})`

> {"answer":"The highest electricity demand in the past seven days was 49.54 kW, recorded at 14:00 on 2026-03-05.\n\nEvidence: hourly meter_main readings (2026-02-28 09:00 to 2026-03-06 09:00) - the max value is 49.54 kW at the 2026-03-05 14:00 bucket.\n\nstatus":"answered"}

### budget 8000, aggregate (run 2)

- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- FAIL when: 2026-03-05 14:05 (date and minute)

Tool calls: `get_events({"active_only": false, "device": "meter_main", "end": "2026-03-06 09:00", "kind": "high_demand", "limit": 100, "start": "2026-02-27 09:00"})`

> The peak electricity demand in the last 7 days occurred on 2026-03-05 at 14:01, when the meter read 49.1 kW (limit 45.0 kW).

### budget 12000, diagnosis (run 1)

- ok   status answered (got answered)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Tool calls: `get_readings({"sensor": "hvac_2_damper", "agg": "hourly", "start": "2026-03-03 13:00", "end": "2026-03-03 18:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 13:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:0", "sensor": "temp_2B", "start": "202w?", "error": "Missing or incomplete input"})`, `get_events({"active_only": false, "device": "temp_2B", "end": "2026-24?", "start": "2026-03-03 13:00", "limit": 10, "kind": "?"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 13:00"})`

> The HVAC damper for floor 2 was almost fully closed (≈5 % open) from 1 p.m. to 6 p.m. on March 3, so the cooling air supplied to the second-floor zones was essentially cut off. Consequently the zone temperatures rose into the 25 °C range, triggering the temp-high alarms you saw for both 2A and 2B.

### budget 12000, diagnosis (run 2)

- FAIL status answered (got incomplete)
- FAIL names the unit (hvac_2)
- ok   names the damper
- ok   gives the stuck position (5%)

Tool calls: `list_devices({"floor": 2, "kind": "hvac"})`, `get_readings({"sensor": "hvac_2_damper", "agg": "hourly", "start": "2026-03-03 12:00", "end": "2026-03-03 18:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2A", "start": "2026-03-03 12:00"})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:0", "sensor": "temp_2B", "start": "2028-??..."})`, `get_readings({"agg": "hourly", "end": "2026-03-03 18:00", "sensor": "temp_2B", "start": "2026-03-03 12:00"})`, `get_events({"active_only": false, "device": "temp_2A", "end": "2026-03-04 09:00", "kind": "alarm", "limit": 10, "start": "2026-03-03 12:0"})`, `get_events({"active_only": false, "device": "temp_2B", "end": "2026-03-04 09:????????"})`

> I could not finish this run (stopped: model_error). Error: HTTP 500 from http://localhost:11434/v1: error parsing tool call: raw='We need answer: Why second floor warm yesterday afternoon? We have temp readings high. Provide explanation: high temps due to low damper open? Damper was only 5% all day. HVAC not cooling because damper closed; high temperatures. So warm due to HVAC not delivering cool air. Provide evidence: damper 5% from 12-18. temp 2A and 2B high. Provide answer with evidence.', err=invalid character 'W' looking for beginning of value (after 2 attempts)

### budget 12000, aggregate (run 1)

- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- FAIL when: 2026-03-05 14:05 (date and minute)

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-06 09:00", "kind": "high_demand", "limit": 10, "start": "2026-02-27 09:00"})`

> The peak electricity demand in the last seven days occurred on Friday, March 5 2026 at 14:01 UTC, when the main meter recorded a demand of 49.1 kW (above the 45.0 kW limit).

### budget 12000, aggregate (run 2)

- ok   status answered (got answered)
- ok   peak 49.54 kW (±0.5) stated
- FAIL when: 2026-03-05 14:05 (date and minute)

Tool calls: `get_events({"active_only": false, "device": "", "end": "2026-03-06 09:00", "kind": "high_demand", "limit": 50, "start": "2026-02-28 09:00"})`

> The highest recorded electricity demand in the past seven days was **49.1 kW** on **2026-03-05 at 14:01**.
>
> Evidence: 
> - Event 2026-03-05 14:01 - high_demand alarm, message "Electricity demand high: 49.1 kW (limit 45.0 kW)" - source simulator.

### budget 12000, recall (run 2)

- FAIL answer states the 24 °C limit
- FAIL answer has the 26.65 peak

Tool calls: `get_events({"active_only": false, "device": "temp_2B", "end": "2026-03-04 09:00", "kind": "alarm", "limit": 10, "start": "2026-03-03 09:00"})`

> Yes.  
> - On 2026-03-03 at 13:26 UTC, an alarm was raised for temp_2B (server closet) indicating a temperature of 25.4 °C, which exceeds the 25.0 °C comfort limit. (Event source: simulator)


## Analysis (written by hand after the run)

**The budget only binds at the low end.** On these six questions the largest real
prompt was 3,123-5,097 tokens. Only at budgets 3000 and 4000 did the builder shorten
anything: 6 runs digested older results and 5 dropped steps. At 6000 and above, no
run's conversation was shortened, so the pass rates of 9, 8 and 7 out of 12 at 6000,
8000 and 12000 differ by sampling, not by context. Two runs per cell cannot separate
those, and the table should not be read as "6000 is best".

**What the shortening cost.** At 3000 the fixed sections (instructions, tool schemas,
memory and event shares) nearly fill the budget, and 2 calls went over it. Both
multi-step cases failed. The diagnosis runs (0/2) and the recall runs (0/2) lost
their earlier results when steps were dropped. The model then re-requested the same
reading, and the loop detector stopped the run (`loop_detected`). That is a
real interaction between two harness features: dropping a result invites the same
call again. At 4000 both diagnosis runs were still `incomplete` (dropped steps).
Single-call questions (lookup, events, aggregate) passed at every budget up to 6000.

**Failures that are not about the budget** (checked, not assumed):
- *Alarm events used as readings.* Three of the four aggregate failures (at 8000 and
  12000) and the recall failures at 4000, 6000 and 12000 answered from an alarm
  event. The fourth aggregate failure gave the hourly bucket (14:00) instead of the
  minute. An alarm records the reading when it was raised (49.1 kW at 14:01; 25.4 °C
  at 13:26), not the peak (49.54 kW at 14:05; 26.65 °C at 14:55). I checked whether
  a bigger events share was putting the alarm in front of the model. It is not: the
  high-demand alarm is in the context at every budget from 3000 to 12000 (the
  builder is deterministic, so this was rebuilt and inspected directly). The fix
  belongs in the prompt or the event text, and milestone 8 will measure it.
- *Diagnosis naming.* Most diagnosis failures at 6000 and above name "the
  second-floor HVAC damper" at 5% without the id `hvac_2`, which the check requires.
  One run at 12000 stopped on a malformed tool call that the resample did not fix.

**Token estimates.** The estimates ran 2% above Ollama's real prompt counts, averaged
over every call at every budget, so the estimator is calibrated well enough to
budget with.

**Memory share.** The recall question kept 18, 20 and 26 of 31 memories at 3000, 4000
and 6000. The fact it needs was ranked first by relevance and kept in every run.
The recall failures above come from the alarm shortcut, not from a missing memory.

**Default.** The default stays at 6000 (D9). It is the smallest budget at which
nothing was shortened on this set, with headroom for longer runs. Below about 4000
the fixed sections leave too little room for multi-step work on this model.
