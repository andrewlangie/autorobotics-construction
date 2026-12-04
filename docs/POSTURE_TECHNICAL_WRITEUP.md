# Posture Risk Prediction & Feedback System — Technical Write-Up

**Summary:** A sensor measures how far a worker is bending forward; every second the system forecasts whether the next 2 seconds will be **Low**, **Medium**, or **High** risk; and the worker hears a spoken warning after **3 High forecasts in a row**.

---

## 0. The pathway (diagram)

```
  ┌──────────────┐   ┌────────────────┐   ┌──────────────┐   ┌────────────────┐
  │ 1. SENSOR    │──▶│ 2. WINDOW      │──▶│ 3. FEATURES  │──▶│ 4. PREDICT     │
  │ pitch angle, │   │ every 1s, take │   │ 15 numbers:  │   │ ML model +     │
  │ 10 readings  │   │ the last 2s    │   │ mean, max,   │   │ safety-floor   │
  │per second (s)│   │ (20 readings)  │   │ slope, speed…│   │ rule (DBR)     │
  └──────────────┘   └────────────────┘   └──────────────┘   └───────┬────────┘
                                                                     │ forecast for the
                                                                     ▼ NEXT 2 seconds
  ┌──────────────┐   ┌────────────────────────────────────┐   ┌────────────────┐
  │ 7. DASHBOARD │◀──│ 6. FEEDBACK RULE                   │◀──│ 5. RISK LEVEL  │
  │ chart, alerts│   │ Low/Medium → silent, count = 0     │   │ Low:  ≤20°     │
  │ log, voice   │   │ High → count + 1                   │   │ Medium: 20–45° │
  │              │   │ count = 3 → SPEAK the warning      │   │ High:  >45°    │
  └──────────────┘   └────────────────────────────────────┘   └────────────────┘
```

---

## 1. Demonstration

**a) Replaying a real worker the model has never seen (participant 3, with exoskeleton).**
The blue line in the chart is the bending angle and the colored strip underneath shows the forecasts. White lines mark the moments feedback was spoken: each came after 3 red (High) forecasts in a row. The Medium (orange) forecast between them reset the count to 0.

![Replay with feedback](images/posture_replay_alert.png)

**b) Manual simulator: a moderate 32° bend.** The forecast is Medium, so the system stays silent.

![Medium, no feedback](images/posture_simulator_medium.png)

**c) Manual simulator: a held 65° bend.** Three High forecasts in a row lead to the warning *"Unsafe posture detected. Stand upright and reposition."*

![High, feedback](images/posture_simulator_high.png)

**d) Live Polar H10 sensor.** The dashboard connects to the sensor over Bluetooth, the wearer does a calibration for a few seconds (stand upright, then bend forward), and their real movements go through the same model and feedback rule. The screenshot below was taken with an automated-test version of the sensor (a simulated H10), so the angle line is unnaturally flat. See the demo/video for live realistic testing example.

![Live Polar H10](images/posture_polar_live.png)

---

## 2. Input data

| Item | Details |
|---|---|
| File | `posture_cleaned` (already cleaned) |
| Sensor | **pitch angle** = how far leans forward (column `Y_Pitch`, degrees) |
| Rate | about 10 readings per second |
| People | 6 participants (1, 3, 4, 5, 6, 7), most recorded **with** and **without** an exoskeleton |
| Size | 2,969 readings in 11 recordings, each 12–50 seconds long |
| Live input | A **Polar H10** sensor streams its accelerometer (x, y, z) at 50 readings per second over Bluetooth |

## 3. Preprocessing

1. **Load & sort** the readings by participant, condition, segment, and time.
2. **Label each reading** using the decision-based rule (DBR): ≤20° Good, 20–45° Bad, >45° Critical.
3. **Cut into windows:** every 1 second, take the last **2 seconds** (20 readings).
4. **Compute 15 features per window:** mean, median, min, max, spike-filtered max, SD, range, spread (IQR), slope (°/s), movement speed (°/s), mode (most common DBR level), last angle, % of time above 20°, % of time above 45°, and exoskeleton on/off.
5. **Target:** the risk level of the **next** 2 seconds. This is a forecast (not a description of what already happened). A window with no complete "next 2 seconds" at the end of a recording is dropped.
6. **Spike filter:** before deciding the level of a 2-second window, each reading is replaced by the median of itself and its two neighbors. This is the same smoothing as the `Y_Pitch_smoothed` column. A single glitchy reading therefore can't create a High.

Result: **260 windows**, of which **144 are Low, 83 Medium, and 33 High** (all High windows come from participants 3, 1, and 6).

**Extra steps for the live Polar H10** (done in the browser, `assets/polar_h10.js`):
1. **Decode** the sensor's Bluetooth packets into x, y, z acceleration (in milli-g).
2. **Average down to 10 readings per second** (5 samples → 1 reading), the same rate as the training data. Averaging also smooths out jolts.
3. **Turn x, y, z into a bending angle**, using one of two methods:
   - **Calibrated:** the wearer stands upright (that becomes 0°), then bends forward (that tells us which way is "forward"). After that, the angle is how far gravity has tilted from upright toward forward. This works however the sensor sits on the body. Leaning back gives a negative angle, and twisting sideways barely changes it.
   - **DBR Posture formula:** Pitch = atan2(Ax, √(Ay² + Az²)), exactly as written.
4. **Send** the readings to the server twice a second. From there, everything is the same as for the recorded data.

## 4. Risk classification

| Risk level | Rule (worst spike-filtered angle reached in the 2-second window) | Posture | Feedback |
|---|---|---|---|
| **Low** | stays ≤ 20° | Good posture | none |
| **Medium** | goes past 20° but not past 45° | Poor/Bad posture | none |
| **High** | goes past 45° | Critical posture | spoken warning only after 3 High forecasts in a row |

**Why "worst angle" and not "average angle"?** In this data, workers bend down and come back up within about 2 seconds while lifting. An average hides those deep bends: only 9 of 260 windows would be High, too few to learn from. Yet the deep bends are exactly what loads the lower back.

## 5. Predictions: models compared

Tested several algorithms and kept the best one. Also included two **baselines** that use no learning at all. A model is only useful if it beats them.

Every model was tested the same way: **leave-one-participant-out**. Train on 5 people, test on the 6th person (whom the model has never seen), and repeat for all 6. Settings were fixed in advance, not tuned on the test people. All ML models use `class_weight="balanced"` where possible, so the rare High class is not ignored.

**The selected model: "Hybrid: SVM + DBR safety floor".**
- An **SVM** (support vector machine) forecasts the next 2 seconds.
- A **safety floor** then says: *never forecast a safer level than the worst angle measured in the last 2 seconds.* If the worker is already past 45°, the answer is High no matter what the SVM thinks.

**Selection rule:** highest macro-F1. Scores within 0.02 count as a tie, broken first by the number of sustained-High episodes caught, then by fewest false alarms.

## 6. Feedback logic

```
for every new forecast (once per second):
    if forecast is Low or Medium:   count = 0            (no feedback)
    if forecast is High:            count = count + 1
        if count == 3:              SPEAK "Unsafe posture detected. Stand upright and reposition."
        if it's still High 10 forecasts later (count 13, 23, …): repeat as a reminder
```

| Example forecast sequence | What happens |
|---|---|
| H, H | nothing (only 2) |
| H, H, **H** | **feedback** on the 3rd |
| H, H, M, H, H | nothing: the Medium reset the count |
| H, H, L, H, H, **H** | feedback on the last one: 3 *new* Highs in a row |
| M, M, M … (any number) | never any feedback |
| 25 × H | alert at #3, reminders at #13 and #23 (≈ every 10 s) |

- **Why a 10-forecast reminder instead of repeating every second?** To prevent alert overload / technostress. One warning per episode plus an occasional 'reminder' keeps the worker safe without nagging. Can set `REMINDER_EVERY = None` in `posture/feedback.py` to disable these 'reminders'.
- **Where the feedback goes:**
  - spoken aloud by the browser
  - a red banner on the dashboard
  - the dashboard's feedback log
  - a row in `posture_feedback_log.csv`

## 7. Testing results

### Model comparison (leave-one-participant-out, 260 windows)

Guide to the scores:
- **1.00 = perfect.**
- Guessing at random would give about **0.33** balanced accuracy (3 classes).
- *Balanced accuracy* = the average of how often each level (Low, Medium, High) is correctly recognized.
- *Macro F1* = a score that rewards being both right and complete, averaged over the 3 levels.

| Model | Balanced acc. | Macro F1 | High precision | High recall | Sustained-High episodes caught | False alarms |
|---|---|---|---|---|---|---|
| Baseline: DBR persistence (no ML: "next 2 s = last 2 s") | 0.64 | 0.64 | 0.74 | 0.76 | 3/5 | 0 |
| **Hybrid: SVM + DBR safety floor (selected)** | **0.67** | **0.64** | **0.69** | **0.76** | **3/5** | **0** |
| SVM (RBF kernel) | 0.62 | 0.63 | 0.64 | 0.48 | 2/5 | 0 |
| Random Forest | 0.60 | 0.62 | 0.74 | 0.52 | 3/5 | 0 |
| Hybrid: Random Forest + DBR safety floor | 0.62 | 0.60 | 0.74 | 0.76 | 3/5 | 0 |
| Ensemble (LogReg + RF + SVM + GB vote) | 0.57 | 0.60 | 0.70 | 0.42 | 0/5 | 0 |
| K-Nearest Neighbors | 0.56 | 0.58 | 0.54 | 0.39 | 0/5 | 1 |
| Gradient Boosting | 0.54 | 0.55 | 0.61 | 0.42 | 0/5 | 0 |
| Decision Tree | 0.54 | 0.52 | 0.55 | 0.48 | 0/5 | 0 |
| Logistic Regression | 0.50 | 0.50 | 0.42 | 0.39 | 0/5 | 1 |
| Neural Network (MLP) | 0.49 | 0.49 | 0.35 | 0.36 | 0/5 | 3 |
| Baseline: always Low | 0.33 | 0.24 | 0.00 | 0.00 | 0/5 | 0 |

![Model comparison](images/model_comparison.png)

**Confusion matrix of the selected model** (rows = what actually happened, columns = what was forecast):

|  | forecast Low | forecast Medium | forecast High |
|---|---|---|---|
| **actually Low** | 70 | 71 | 3 |
| **actually Medium** | 12 | 63 | 8 |
| **actually High** | 2 | 6 | **25** |

How to read it:
- **High is caught 76% of the time** (25 of 33).
- When it says High, it is right **69%** of the time.
- **A real High is almost never called Low** (2 of 33).
- Its main mistake is calling a calm period "Medium" (71 times). That is a cautious mistake with **no cost to the worker**, because Medium never triggers feedback.

Every model's confusion matrix and F1 score are saved in `posture/results/RESULTS.md`.

## 8. Limitations

1. **Very small dataset.** Only 6 people and 12–50 seconds each. Only 3 people ever reach High, so the High results rest on about 33 windows.
2. **ML adds only a little over the simple rule.** The no-ML baseline ("next 2 s = last 2 s") is nearly as good. The hybrid's gain is small (balanced accuracy 0.67 vs 0.64, same High recall). More recordings are needed to show what ML really adds.
3. **The ML part has never seen a long, held bend.** The training data only contains quick bend-and-lift cycles. Holding 65° in the simulator makes the SVM alone say "Medium"; the DBR safety floor is what makes the final answer High.
4. **Only forward bending.** The data has pitch only, so twisting (yaw), side bending (roll), overhead work and static posture are not detected yet.

## 9. Relevant source-code files

| File | What it does |
|---|---|
| `posture/config.py` | All the numbers: 20°/45° thresholds, 2-s window, 1-s step, 3-in-a-row, feedback text |
| `posture/features.py` | DBR level per reading, spike filter, window level, the 15 features, accelerometer → pitch |
| `posture/dataset.py` | Loads `posture_cleaned.xlsx`, builds windows and next-2-s targets, Summary table |
| `posture/models.py` | The 10 algorithms + 2 baselines, and the SVM + safety-floor hybrid |
| `posture/evaluate.py` | Leave-one-participant-out testing, scores, feedback-level test |
| `posture/train.py` | Runs everything: prints confusion matrices/F1, picks and saves the best model, writes the report and charts |
| `posture/feedback.py` | **The feedback rule** (3 High in a row; Low/Medium never) |
| `posture/monitor.py` | Live engine: readings in → forecast every second → feedback events, CSV log |
| `posture/service.py` | Input sources for the dashboard: replay, simulator, live Polar H10, external sensor |
| `assets/polar_h10.js` | **Live Polar H10**: Bluetooth connection, packet decoding, 10 Hz averaging, calibration → angle |
| `serve_dashboard.py` | Web server, now with the `/api/posture/...` endpoints |
| `psychosocial_dashboard.html`, `assets/posture_panel.js`, `assets/posture_panel.css` | The dashboard's new **Posture risk monitor** tab |
| `models/posture_risk_model.joblib`, `models/posture_risk_model_metadata.json` | The saved model and all its test results |
| `posture/results/RESULTS.md`, `model_comparison.csv`, `*.png` | Full results report and charts |
| `posture/tests/` | Some automated tests (including `polar_h10.test.js` and the simulated sensor `fake_polar_device.js`) |
