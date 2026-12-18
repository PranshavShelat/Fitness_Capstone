# AI Workout Assistant

A webcam personal trainer. It tracks your body while you exercise, counts reps, checks your form and corrects you on screen and by voice. After the session it writes a PDF report that explains each form mistake and cites its sources.

This is a team capstone project at PES University.

> **Not medical advice.** The app flags common form risks from a single camera. It does not replace a coach, doctor or physiotherapist.

## Contents

- [What it does](#what-it-does)
- [Supported exercises](#supported-exercises)
- [How it works](#how-it-works)
- [Tech stack](#tech-stack)
- [Getting started](#getting-started)
- [Environment variables](#environment-variables)
- [Server API](#server-api)
- [Project structure](#project-structure)
- [Tests](#tests)
- [Results](#results)
- [Limitations](#limitations)

## What it does

- **Live form checking for 22 exercises.** Each exercise has an ordered list of checks, and injury risks are always checked before coaching tips. Feedback is colour-coded on screen.
- **Rep counting and hold timing.** Reps are counted from joint angles. Planks are timed.
- **Private video.** MediaPipe Pose finds 33 body points per frame in the browser. Only those points go to the server, never the video.
- **Honest about what it can't see.** If a joint the exercise depends on is hidden or out of frame, the app asks you to adjust the camera instead of guessing.
- **Voice coaching.** The coach is quiet by default. It speaks after a rep about confirmed mistakes, improvements and clean streaks, and mentions each mistake at most twice per set.
- **PDF report.** Shows good reps and problem reps, the worst measured value against the safe limit, why it matters, how to fix it, and the sources.
- **Workout and meal plans.** Seven-day plans based on your height, weight, age, sex, goal and diet. Calorie targets use the Mifflin–St Jeor formula and are calculated in code, not by the language model.
- **GymBro chat.** Answers questions using your profile, plans, past reports and the knowledge base. It can also regenerate your plans.

## Supported exercises

| Group | Exercises |
|---|---|
| Legs and glutes | Squats, Romanian Deadlift, Deadlift, Hip Thrust, Leg Extension |
| Chest and triceps | Pushups, Bench Press, Incline Bench Press, Decline Bench Press, Chest Fly Machine, Tricep Dips, Tricep Pushdown |
| Back and biceps | Pullups, Lat Pulldown, T-Bar Row, Bicep Curls, Hammer Curls |
| Shoulders | Shoulder Press, Lateral Raises |
| Core | Planks (timed hold), Russian Twists, Leg Raises |

All 22 have live form checking. Every exercise except the plank counts reps.

## How it works

```mermaid
flowchart LR
    subgraph Browser
        cam[Webcam] --> mp[MediaPipe Pose]
        ui[React app]
    end
    subgraph Server["Python server, port 8000"]
        eng[Form engine]
        coach[Voice coach]
        db[(SQLite fault log)]
        rep[PDF report]
        rag[Knowledge base search]
        plan[Plans and GymBro chat]
    end
    gem[Gemini API]

    mp -- "33 body points, WebSocket" --> eng
    eng -- feedback --> ui
    eng --> coach -- voice cue --> ui
    eng -- "fault held for 5 frames" --> db --> rep --> ui
    rag --> plan --> ui
    plan <--> gem
    rep <--> gem
```

1. The browser runs MediaPipe Pose and sends the body points over a WebSocket.
2. The engine reads whichever side of the body the camera sees best. If a key joint's visibility is below 0.25, it asks you to adjust the camera. Otherwise it measures angles and applies that exercise's rules.
3. A mistake is saved only after it lasts five frames in a row, so a one-frame tracking glitch never reaches the report.
4. At the end of the session, the server turns the saved mistakes into a PDF.

**Exercises are data, not code.** Each one is a specification in `exercise_specs.py`: which joints to measure, what counts as a rep, and an ordered list of faults. One shared evaluator in `spec_framework.py` runs them all.

**Thresholds come from recordings.** `calibration.py` derives them from reference recordings of correct form in `golden_dataset/`. Each threshold is labelled with where it came from. If a recording isn't good enough, a documented standard value is used. [CALIBRATION.md](CALIBRATION.md) lists every exercise.

**Report advice is curated.** The explanations and sources live in `injury_knowledge.py`. Gemini only rewords the explanations, and a lighter backup model takes over when the main one is busy. Without Gemini, the report uses the curated text as written.

**Plans use retrieval.** The knowledge base has 323 searchable passages, 290 of them from 12 source PDFs. They are embedded with `BAAI/bge-small-en-v1.5` and filtered by goal and diet before being passed to Gemini.

## Tech stack

| Part | Technology |
|---|---|
| Web app | React 19, Vite 8, Tailwind CSS 4 |
| Pose tracking | MediaPipe Pose |
| Server | Python, `asyncio`, `websockets` |
| Language model | Google Gemini |
| Retrieval | `sentence-transformers`, NumPy |
| Storage | SQLite for mistakes, browser `localStorage` for profile and plans |
| Reports | `fpdf2`, `pypdf` |
| Desktop version and clip recorder | OpenCV, MediaPipe, gTTS, playsound |

## Getting started

### You need

- Python 3.12
- Node.js 20.19 or later in the 20.x line, or 22.12 or later
- A webcam and a modern browser
- An internet connection: the browser loads MediaPipe from a CDN, and the embedding model is downloaded on first run
- A [Gemini API key](https://aistudio.google.com/apikey) for plans and chat. Form checking, rep counting and reports work without one.

### 1. Start the server

From the repository root:

```bash
python3.12 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install numpy websockets google-genai fpdf2 python-dotenv sentence-transformers pypdf
```

> **Why not `pip install -r requirements.txt`?** It pins `mediapipe==0.10.14`, which is no longer on PyPI, so the install fails. The web version doesn't need mediapipe at all, because pose tracking runs in the browser. Only the desktop tools do (see below).

To use plans and chat, create a file named `.env` in the repository root:

```
GEMINI_API_KEY=your-key-here
```

Then start the server:

```bash
python server.py
```

It listens on `localhost:8000`. Run it from the repository root, because it finds its data files by relative path.

### 2. Start the web app

In a second terminal:

```bash
cd web_app
npm ci
npm run dev
```

Open the address Vite prints, normally <http://localhost:5173>, and allow camera access. The web app expects the server on port 8000.

### 3. Work out

1. Fill in your profile on the dashboard. Plans need it.
2. Start a workout and choose an exercise.
3. Stand where the camera can see every joint the exercise uses.
4. End the workout, then generate the report. It downloads and is also saved in `reports/`.

### Desktop tools (optional)

`python main.py` runs the same form engine in an OpenCV window, without plans, chat or reports. `python record_clip.py` records new labelled clips for evaluation (see [tests/README.md](tests/README.md)).

Both use MediaPipe's older `mp.solutions` interface. That interface was removed in mediapipe 0.10.30, so you need 0.10.21 or older:

```bash
pip install opencv-python gTTS playsound==1.2.2 "mediapipe==0.10.21"
```

mediapipe 0.10.21 needs NumPy below 2, so pip will downgrade NumPy.

## Environment variables

| Name | Required | Used for |
|---|---|---|
| `GEMINI_API_KEY` | For plans and chat | Workout plans, meal plans, GymBro, and friendlier wording in reports |

`.env` is ignored by git. Never commit it.

## Server API

One port serves both the WebSocket and these HTTP endpoints:

| Endpoint | Returns |
|---|---|
| `GET /exercises` | The exercises, and which ones count reps |
| `GET /form-guide` | Correct-form guide for every exercise |
| `GET /reports` | Saved reports |
| `GET /reports/<file>` | One report as a PDF |
| `GET /plan/workout` | A seven-day workout plan |
| `GET /plan/meal` | A seven-day meal plan |

The WebSocket carries body points in and feedback out. It also handles `generate_report` and `chat` requests.

## Project structure

```
├── server.py               WebSocket and HTTP server
├── main.py                 Desktop version
├── record_clip.py          Records labelled clips for held-out evaluation
├── engine.py               Entry point for form analysis
├── spec_framework.py       Shared evaluator: visibility, reps, rule order
├── exercise_specs.py       All 22 exercise specifications
├── pose_math.py            Angles and body-side selection
├── calibration.py          Thresholds from reference recordings
├── voice_coach.py          Decides when to speak (wording in coach_phrases.py)
├── injury_knowledge.py     Curated risks, fixes and sources
├── form_reference.py       Correct-form guide
├── report.py               PDF report
├── plan.py                 Workout and meal plans
├── coach_agent.py          GymBro chat and its tools
├── rag.py                  Knowledge base search (PDFs read by pdf_knowledge.py)
├── gemini_util.py          Gemini models, retries and backup model
├── db.py                   SQLite fault log
├── golden_dataset/         Reference recordings: 22 exercises, body points only
├── knowledge_base/         Exercise, nutrition and diet guides, and source PDFs
├── tests/                  Tests and evaluation scripts
└── web_app/                React app
```

## Tests

The tests are plain scripts and need no camera or API key. Run them from the repository root with the project's virtual environment, for example `python tests/test_parity.py`.

| Script | What it checks |
|---|---|
| `test_parity.py` | The engine still matches the original hand-written analyzers, frame for frame |
| `test_rule_order.py` | Every exercise checks injury risks before coaching tips |
| `test_cue_direction.py` | Mid-rep cues point the way you still need to move |
| `test_robustness.py` | Rep counts and false warnings under simulated camera problems |
| `test_all_exercises.py --all` | Each exercise on its own correct-form recording |
| `test_voice_coach.py` | Voice rules, pacing and replays of the recordings |
| `test_exercise_audit.py` | Each exercise mirrored, nearer, farther, at other frame rates, and with injected faults |

[tests/README.md](tests/README.md) lists the rest, including the held-out evaluation for new recordings.

## Results

Measured by replaying the 22 reference recordings through this version of the code:

- **Rep counting:** all 18 exercises with a hand-checked rep count are counted exactly.
- **False injury warnings:** every exercise flags 1% or fewer of its correct-form frames.
- **Hidden legs:** with the legs simulated as out of view, false reps fell from 48 with the original engine to 0.
- **Voice:** the coach speaks 3.5 lines a minute, down from 10.5 with the earlier timer-based coach.
- **Speed:** analysing a frame takes about 0.02 ms on the server.
- **Engine rewrite:** the legacy build matches the original analyzers across 37,610 compared frames.

False reps across all 22 exercises, original engine against this one:

| Simulated camera problem | Original | Now |
|---|---|---|
| None (clean recording) | 10 | 0 |
| Shaky tracking | 13 | 1 |
| Random one-frame glitches | 37 | 1 |
| Legs hidden | 48 | 0 |
| Body side flickering | 9 | 0 |

These figures come from the same recordings used to set the thresholds, so they are not a test on new people. `tests/eval_heldout.py` runs that test once new clips are recorded.

## Limitations

- **One reference recording per exercise,** filmed from one angle, so thresholds reflect one performance.
- **Deadlift and T-bar row** reference videos don't clearly show the movement. Those exercises use standard values, count no reps on their own recordings, and are tested on synthetic side-on reps instead.
- **Incline bench press** has no hand-checked rep count, because its clip starts mid-rep.
- **A single camera sees in 2D.** Faults that need depth, such as lower-back rounding, are given as tips, not reported as injuries.
- **Not every cited paper is in the repository.** [The source list](knowledge_base/source_pdfs/injury/README.md) shows which are missing.
- **It runs on one computer.** There are no user accounts, and the server only accepts local connections.
