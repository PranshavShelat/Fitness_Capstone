"""What the voice coach actually says - a static phrase book, no LLM at runtime.

voice_coach.py decides WHEN to speak and about WHICH engine message; this file
only holds the words. Every message the engine can emit as a fault or coaching
cue (injury_knowledge.MISHAP_EXPLANATIONS plus the rule messages in
exercise_specs.py) has an entry in FAULT_PHRASES:

    "first"  2-3 ways to say it the first time it is mentioned in a set
    "again"  1-2 differently-worded ways for the second (and last) mention -
             not sterner, just phrased another way

House rules for every sentence (tests/test_voice_coach.py enforces them):
at most ~10 words, second person, plain language, no anatomy jargon, no
exclamation marks - a calm trainer standing next to you, not a drill sergeant.
"""

MAX_WORDS = 10

FAULT_PHRASES = {
    # ------------------------------------------------------------------
    # Injury risks (injury_knowledge.MISHAP_EXPLANATIONS)
    # ------------------------------------------------------------------
    "KNEES CAVING IN! (PUSH OUT)": {
        "first": ["Push your knees out over your toes.",
                  "Don't let your knees fall inward.",
                  "Keep your knees pointing the same way as your toes."],
        "again": ["Knees out, in line with your toes.",
                  "Think about spreading the floor with your feet."],
    },
    "DANGER: FORWARD LEAN": {
        "first": ["Keep your chest up as you squat.",
                  "Lift your chest, you're leaning forward.",
                  "Stay more upright on the way down."],
        "again": ["Chest up, back tall.",
                  "Try to keep your chest lifted."],
    },
    "LOWER YOUR HIPS": {
        "first": ["Lower your hips into a straight line.",
                  "Bring your hips down a little.",
                  "Hips down, flat like a table."],
        "again": ["Hips down a touch.",
                  "Flatten out, hips lower."],
    },
    "STRAIGHTEN HIPS": {
        "first": ["Bring your hips in line with your shoulders.",
                  "Level out your hips, one straight line.",
                  "Keep your body straight from head to heels."],
        "again": ["Hips level, long straight body.",
                  "Flatten out through your hips."],
    },
    "TOO DEEP (SHOULDER RISK)": {
        "first": ["Don't go quite so low on the dip.",
                  "Stop when your upper arms are level with the floor.",
                  "Ease off the depth to look after your shoulders."],
        "again": ["A little less depth at the bottom.",
                  "Stop a touch higher this time."],
    },
    "HIPS SAGGING": {
        "first": ["Lift your hips and keep your body straight.",
                  "Don't let your hips drop.",
                  "Tighten your stomach to hold your hips up."],
        "again": ["Hips up, one straight line.",
                  "Keep your middle tight and level."],
    },
    "TUCK ELBOWS (DON'T FLARE)": {
        "first": ["Keep your elbows closer to your body.",
                  "Tuck your elbows in as you lower.",
                  "Don't let your elbows flare out wide."],
        "again": ["Elbows in a little tighter.",
                  "Angle your elbows back toward your hips."],
    },
    "TUCK ELBOWS IN": {
        "first": ["Keep your elbows pinned to your sides.",
                  "Don't let your elbows drift forward.",
                  "Elbows stay still, just move your forearms."],
        "again": ["Elbows tucked in by your sides.",
                  "Keep your upper arms still."],
    },
    "TOO HIGH (LOWER ARMS)": {
        "first": ["Stop when your arms reach shoulder height.",
                  "Don't lift above your shoulders.",
                  "Shoulder height is far enough."],
        "again": ["No higher than your shoulders.",
                  "Stop the raise a little lower."],
    },
    "UNEVEN PRESS (BALANCE ARMS)": {
        "first": ["Press both arms up evenly.",
                  "Keep both sides moving together.",
                  "One arm is getting ahead, keep them level."],
        "again": ["Match both arms on the way up.",
                  "Keep the weights level with each other."],
    },
    "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)": {
        "first": ["Press straight up, elbows under the weights.",
                  "Don't let your elbows flare out.",
                  "Bring your elbows in slightly and press up."],
        "again": ["Elbows under your hands as you press.",
                  "Straight up, elbows in a little."],
    },
    "ELBOWS TOO FAR FORWARD (ROTATE BACK)": {
        "first": ["Bring your elbows back a little.",
                  "Your elbows are too far in front.",
                  "Open your elbows slightly out to the side."],
        "again": ["Elbows back a touch.",
                  "Let your elbows sit a bit wider."],
    },
    "ELBOWS TOO FAR BACK (BRING FORWARD SLIGHTLY)": {
        "first": ["Bring your elbows forward slightly.",
                  "Your elbows are a bit too far back.",
                  "Move your elbows a little in front of you."],
        "again": ["Elbows forward just a little.",
                  "Ease your elbows slightly forward."],
    },
    "KEEP TORSO UPRIGHT (DON'T LEAN)": {
        "first": ["Stay upright, don't lean back as you press.",
                  "Keep your back tall through the press.",
                  "Tighten your stomach and stay upright."],
        "again": ["Stand tall, no leaning back.",
                  "Keep your ribs down and stay upright."],
    },
    "KEEP WRISTS ABOVE ELBOWS": {
        "first": ["Keep your wrists right above your elbows.",
                  "Stack your hands over your elbows.",
                  "Line your wrists up over your elbows."],
        "again": ["Wrists over elbows the whole way.",
                  "Keep your forearms pointing straight up."],
    },
    "TOO LOW (LOWER BACK ROUNDING)": {
        "first": ["Stop a little higher and keep your back flat.",
                  "Don't go so low that your back rounds.",
                  "Lower only as far as your back stays flat."],
        "again": ["Back flat, stop a bit higher.",
                  "Shorten the range just a little."],
    },
    "STAND TALL - DON'T LEAN AT LOCKOUT": {
        "first": ["At the top, just stand tall.",
                  "Don't lean back at the top.",
                  "Finish standing straight, no leaning back."],
        "again": ["Standing straight at the top is enough.",
                  "Hips through, then stop tall."],
    },
    "STOP LEANING BACK (LOWER BACK STRAIN)": {
        "first": ["Sit tall, don't lean back to pull.",
                  "Keep your back more upright as you pull.",
                  "Less lean back, let your arms do the work."],
        "again": ["Stay upright as you pull down.",
                  "Sit tall through the whole pull."],
    },
    "EXTEND FULLY": {
        "first": ["Straighten your legs all the way at the top.",
                  "Lift a little higher, legs nearly straight.",
                  "Finish the rep with straight legs."],
        "again": ["All the way up.",
                  "A little higher at the top."],
    },

    # ------------------------------------------------------------------
    # Technique faults (posture that is wrong, but not an injury risk)
    # ------------------------------------------------------------------
    # Squat depth: a technique cue, not an injury claim (see
    # exercise_specs.SQUAT_TOO_DEEP_CUE) - the wording only asks for less depth.
    "TOO DEEP - COME UP A LITTLE": {
        "first": ["Stop a little higher at the bottom.",
                  "That's a bit too deep, ease off the depth.",
                  "Don't sink quite so low."],
        "again": ["Come up a touch before the bottom.",
                  "Keep the depth just above that point."],
    },
    "STRAIGHTEN ARMS (TOO BENT)": {
        "first": ["Keep your arms a little straighter.",
                  "Try not to bend your elbows so much.",
                  "Arms nearly straight as you raise them."],
        "again": ["A bit straighter through the arms.",
                  "Just a soft bend in your elbows."],
    },
    "STRAIGHTEN KNEES": {
        "first": ["Straighten your legs.",
                  "Keep your knees straight.",
                  "Push your heels back and straighten your legs."],
        "again": ["Legs long and straight.",
                  "Keep pushing back through your heels."],
    },
    "SITTING TOO FAR BACK": {
        "first": ["Sit up a little, you're leaning too far back.",
                  "Come forward slightly.",
                  "Bring your chest up a touch."],
        "again": ["Sit up just a little.",
                  "Ease forward a bit."],
    },
    "KNEES BENDING - HINGE, DON'T SQUAT": {
        "first": ["Keep your knees soft and push your hips back.",
                  "Less knee bend, more hips back.",
                  "Fold at the hips, not the knees."],
        "again": ["Hips back, knees almost straight.",
                  "Think hips back, not down."],
    },
    "MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)": {
        "first": ["Move your feet so your shins point straight up.",
                  "Adjust your feet a little.",
                  "Set your feet under your knees at the top."],
        "again": ["Check your foot position.",
                  "Feet under your knees at the top."],
    },
    "HIPS LIFTING OFF THE SEAT": {
        "first": ["Keep your hips down on the seat.",
                  "Stay seated, don't lift your hips.",
                  "Hold the handles and keep your hips down."],
        "again": ["Hips stay on the seat.",
                  "Keep sitting back into the seat."],
    },
    "KEEP LOWER BACK PRESSED DOWN": {
        "first": ["Keep your lower back pressed into the floor.",
                  "Don't let your back arch off the floor.",
                  "Tighten your stomach, back stays down."],
        "again": ["Back flat on the floor.",
                  "Press your lower back down."],
    },
    "STRAIGHTEN YOUR LEGS": {
        "first": ["Keep your legs straight as you lift.",
                  "Try to straighten your legs a bit more.",
                  "Straight legs on the way up."],
        "again": ["Legs a little straighter.",
                  "Try not to bend your knees."],
    },
    "PIN ELBOWS TO YOUR SIDES": {
        "first": ["Keep your elbows by your sides.",
                  "Hold your elbows still against your body.",
                  "Elbows in, just move your forearms."],
        "again": ["Elbows stay by your sides.",
                  "Keep your upper arms still."],
    },
    "HINGE FORWARD MORE": {
        "first": ["Lean forward a little more from your hips.",
                  "Tip your chest further forward.",
                  "Fold forward a bit more at the hips."],
        "again": ["A little more forward lean.",
                  "Chest a touch further forward."],
    },
    "FIX FORWARD LEAN": {
        "first": ["Try to keep your chest a little higher.",
                  "Lift your chest slightly as you squat.",
                  "Stay a touch more upright."],
        "again": ["Chest up a little.",
                  "A bit more upright."],
    },

    # ------------------------------------------------------------------
    # Range of motion (only spoken when a rep never reached its target)
    # ------------------------------------------------------------------
    "HALF REP - GO DEEPER": {
        "first": ["That one was too shallow to count.",
                  "Go down until your thighs are level.",
                  "Sink lower next time so it counts."],
        "again": ["Hips down to knee height on this one.",
                  "A deeper squat this time, please."],
    },
    "HALF REP - CHIN OVER THE BAR": {
        "first": ["That one stopped short of the bar.",
                  "Pull until your chin clears the bar.",
                  "Get your chin over the bar so it counts."],
        "again": ["Chin over the bar on this one.",
                  "All the way up to the bar this time."],
    },
    "HALF REP - HIPS ALL THE WAY UP": {
        "first": ["That one stopped short of the top.",
                  "Drive your hips all the way up.",
                  "Lift until your body is flat so it counts."],
        "again": ["Hips all the way up on this one.",
                  "Finish flat at the top this time."],
    },
    "GO LOWER": {
        "first": ["Go a little deeper on the next one.",
                  "Try to sink a bit lower.",
                  "A little more depth if you can."],
        "again": ["A bit lower this time.",
                  "See if you can go a touch deeper."],
    },
    "CURL HIGHER": {
        "first": ["Curl the weight all the way up.",
                  "Bring the weight a bit higher.",
                  "Finish the curl up near your shoulders."],
        "again": ["All the way up this time.",
                  "A little higher on the curl."],
    },
    "RAISE ARMS HIGHER": {
        "first": ["Raise your arms up to shoulder height.",
                  "Lift a little higher, up to your shoulders.",
                  "Bring your arms level with your shoulders."],
        "again": ["A bit higher on the raise.",
                  "All the way up to shoulder height."],
    },
    "LOWER ALL THE WAY DOWN": {
        "first": ["Bring the weights all the way down to your shoulders.",
                  "Lower a bit further before you press.",
                  "Full range, down to your shoulders."],
        "again": ["All the way down this time.",
                  "A little lower before pressing."],
    },
    "PUSH HIPS BACK FURTHER": {
        "first": ["Push your hips back a little further.",
                  "Reach your hips further back.",
                  "Sit your hips back more as you lower."],
        "again": ["Hips back a bit more.",
                  "A little further back with your hips."],
    },
    "DRIVE HIPS HIGHER": {
        "first": ["Push your hips up a little higher.",
                  "Lift your hips until your body is flat.",
                  "Squeeze and lift your hips higher."],
        "again": ["Hips a bit higher at the top.",
                  "Finish with your hips up high."],
    },
    "PULL TO YOUR CHEST": {
        "first": ["Pull the bar down to your chest.",
                  "Bring the bar a little lower.",
                  "Pull all the way to your upper chest."],
        "again": ["Bar down to your chest.",
                  "A little lower on the pull."],
    },
    "EXTEND HIGHER": {
        "first": ["Straighten your legs fully at the top.",
                  "Lift a little higher.",
                  "Bring your legs all the way up."],
        "again": ["A bit higher at the top.",
                  "Fully straight legs this time."],
    },
    "RAISE LEGS HIGHER": {
        "first": ["Lift your legs a little higher.",
                  "Bring your legs up further.",
                  "Raise your legs toward the ceiling."],
        "again": ["A bit higher with your legs.",
                  "Up a little further."],
    },
    "PULL HIGHER": {
        "first": ["Pull until your chin clears the bar.",
                  "Try to get a little higher.",
                  "Chin over the bar if you can."],
        "again": ["A little higher on the pull.",
                  "Get your chin up over the bar."],
    },
    "LEAN BACK MORE": {
        "first": ["Lean back a little more.",
                  "Tilt back slightly and keep your chest up.",
                  "Ease back a touch further."],
        "again": ["A bit more lean back.",
                  "Lean back just slightly."],
    },

    # ------------------------------------------------------------------
    # Tempo / phase cues. These appear on every good rep (they describe the
    # part of the rep you are in), so the coach does not treat them as faults
    # in rep exercises - they are here so every engine message has words.
    # ------------------------------------------------------------------
    "PUSH BACK UP": {
        "first": ["Now push back up.",
                  "Press the floor away.",
                  "Drive back up to the top."],
        "again": ["And push up.",
                  "Back up to the top."],
    },
    "LOWER WEIGHT SLOWLY": {
        "first": ["Lower the weight slowly.",
                  "Take your time on the way down.",
                  "Control the weight as you lower it."],
        "again": ["Slow on the way down.",
                  "Ease the weight down."],
    },
    "LOWER DOWN": {
        "first": ["Lower back down with control.",
                  "Bring the weight down slowly.",
                  "Ease it back down."],
        "again": ["Slow on the way down.",
                  "Down under control."],
    },
    "LOWER ARMS": {
        "first": ["Lower your arms with control.",
                  "Bring your arms down slowly.",
                  "Ease your arms back down."],
        "again": ["Arms down slowly.",
                  "Control the way down."],
    },
    "PRESS HIGHER (LOCKOUT)": {
        "first": ["Press all the way up.",
                  "Finish the press with your arms straight.",
                  "Reach a little higher at the top."],
        "again": ["All the way to the top.",
                  "Straighten your arms at the top."],
    },
    "SQUEEZE GLUTES, STAND UP": {
        "first": ["Squeeze and stand up tall.",
                  "Push your hips forward to stand.",
                  "Drive up through your heels."],
        "again": ["Stand up tall.",
                  "Hips forward and up."],
    },
    "LOWER UNDER CONTROL": {
        "first": ["Lower your hips slowly.",
                  "Take your time on the way down.",
                  "Come down with control."],
        "again": ["Slow on the way down.",
                  "Ease your hips down."],
    },
    "CONTROL THE RETURN": {
        "first": ["Let the bar up slowly.",
                  "Control the bar on the way back.",
                  "Don't let the weight pull you up."],
        "again": ["Slow on the way up.",
                  "Ease the bar back up."],
    },
    "LOWER SLOWLY": {
        "first": ["Lower slowly.",
                  "Take your time on the way down.",
                  "Come down with control."],
        "again": ["Slow on the way down.",
                  "Ease it back down."],
    },
    "LOWER SLOWLY, KEEP BACK FLAT": {
        "first": ["Lower your legs slowly, back stays flat.",
                  "Come down slowly and keep your back down.",
                  "Control your legs on the way down."],
        "again": ["Slow on the way down, back flat.",
                  "Ease your legs down."],
    },

    # ------------------------------------------------------------------
    # Bench variations, chest fly, deadlift, T-bar row, tricep pushdown.
    # ------------------------------------------------------------------
    "TUCK ELBOWS (SHOULDER RISK)": {
        "first": ["Tuck your elbows in a little as you lower.",
                  "Don't let your elbows flare out wide.",
                  "Keep your elbows closer to your sides."],
        "again": ["Elbows in a touch more.",
                  "Angle your elbows toward your hips."],
    },
    "STACK WRISTS OVER ELBOWS": {
        "first": ["Keep your wrists right above your elbows.",
                  "Stack your hands over your elbows.",
                  "Line your wrists up over your elbows."],
        "again": ["Wrists over elbows the whole way.",
                  "Keep your forearms pointing straight up."],
    },
    "LOWER TO CHEST": {
        "first": ["Bring the bar all the way down to your chest.",
                  "Lower a little further.",
                  "Full range, down to your chest."],
        "again": ["All the way down this time.",
                  "A little lower before you press."],
    },
    "PRESS UP": {
        "first": ["Now press back up.",
                  "Drive the weight up.",
                  "Push up to straight arms."],
        "again": ["And press.",
                  "Back up to the top."],
    },
    "TOO WIDE (SHOULDER CAPSULE STRAIN)": {
        "first": ["Don't open your arms quite so wide.",
                  "Stop the stretch a little earlier.",
                  "Keep your hands in front of your shoulders."],
        "again": ["A slightly shorter stretch.",
                  "Stop before your arms go that far back."],
    },
    "DON'T BEND ARMS (HOLD THE ARC)": {
        "first": ["Keep the same soft bend in your arms.",
                  "Don't bend your elbows more as you close.",
                  "Hold your arms in a wide arc."],
        "again": ["Same arm shape the whole way.",
                  "Keep your arms long and rounded."],
    },
    "SQUEEZE CHEST TOGETHER": {
        "first": ["Bring your hands all the way together.",
                  "Squeeze in a little further.",
                  "Close the handles right in front of you."],
        "again": ["All the way together this time.",
                  "A little more squeeze at the end."],
    },
    "OPEN SLOWLY, CONTROL THE STRETCH": {
        "first": ["Open your arms slowly.",
                  "Take your time on the way back.",
                  "Control the stretch as you open."],
        "again": ["Slow on the way out.",
                  "Ease your arms back open."],
    },
    "HIPS TOO HIGH (BACK IS DOING THE LIFT)": {
        "first": ["Start with your hips a little lower.",
                  "Don't let your hips shoot up first.",
                  "Push with your legs as you lift."],
        "again": ["Hips and chest rise together.",
                  "Hips a bit lower at the start."],
    },
    "HINGE LOWER TO THE BAR": {
        "first": ["Bend down a little further to the bar.",
                  "Lower the bar a bit more.",
                  "Push your hips back and reach lower."],
        "again": ["A little lower this time.",
                  "Hips back, bar a bit lower."],
    },
    "DRIVE HIPS THROUGH": {
        "first": ["Push your hips forward to stand.",
                  "Stand up tall to finish.",
                  "Drive up through your heels."],
        "again": ["Hips forward and up.",
                  "Finish standing tall."],
    },
    "TORSO RISING - HOLD YOUR HINGE": {
        "first": ["Keep your chest down as you row.",
                  "Hold your lean, don't stand up.",
                  "Stay bent over through the whole pull."],
        "again": ["Hold that forward lean.",
                  "Chest stays low as you pull."],
    },
    "ROW HIGHER, ELBOWS BACK": {
        "first": ["Pull a little higher, elbows back.",
                  "Bring the bar closer to your body.",
                  "Row all the way up."],
        "again": ["A bit higher on the pull.",
                  "Elbows back a little further."],
    },
    "STOP LEANING ON THE BAR (USE YOUR TRICEPS)": {
        "first": ["Stand tall, don't lean on the bar.",
                  "Let your arms do the pushing.",
                  "Stay upright and push with your arms."],
        "again": ["Less lean over the bar.",
                  "Upright, just your arms moving."],
    },
    "PUSH ALL THE WAY DOWN": {
        "first": ["Push the bar all the way down.",
                  "Straighten your arms fully at the bottom.",
                  "Finish with your arms straight."],
        "again": ["All the way down this time.",
                  "Straight arms at the bottom."],
    },
    "RETURN SLOWLY": {
        "first": ["Let the bar come up slowly.",
                  "Take your time on the way back.",
                  "Control the bar as it rises."],
        "again": ["Slow on the way up.",
                  "Ease the bar back up."],
    },
}

# "You fixed it" - only after a spoken fault is followed by two clean reps.
FIXED_PHRASES = [
    "That's better, keep going.",
    "Nice, that's the one.",
    "Good, that looks right now.",
    "Better. Keep it just like that.",
]

# Brief praise for a streak of clean reps.
PRAISE_REP_PHRASES = [
    "Nice and steady.",
    "Good reps, keep that going.",
    "That looks solid.",
    "Smooth reps, well done.",
    "Good control, keep it up.",
    "Looking good, same again.",
]

# Praise for hold exercises (plank, V-hold) - no reps to count.
PRAISE_HOLD_PHRASES = [
    "Good position, keep breathing.",
    "Steady, you're holding well.",
    "Looking solid, stay tight.",
    "Nice hold, keep it there.",
]

# Rep milestones; {n} is the rep count IN THIS SET (the coach does not know the
# on-screen session total, so the wording says "this set" to avoid a mismatch).
# Used in place of a praise line, never in addition to one.
MILESTONE_PHRASES = [
    "That's {n} this set, nice work.",
    "{n} reps this set, keep it steady.",
    "{n} this set, looking good.",
]

# Last-reps encouragement - only used when the caller gives a target rep count.
LAST_REPS_PHRASES = [
    "Last couple now, stay smooth.",
    "Nearly there, keep the form.",
    "Final reps, nice and controlled.",
]

# Camera prompts, keyed by which part of the body is out of view.
CAMERA_PHRASES = {
    "legs": ["Step back a little, I can't see your legs.",
             "Move back a bit so I can see your feet."],
    "arms": ["Step back a little, I can't see your arms.",
             "Move so your arms stay in the picture."],
    "hips": ["Step back a little, I can't see your hips.",
             "Move back so your hips are in view."],
    "upper": ["Step back a little, I can't see your shoulders.",
              "Move so your upper body is in the picture."],
    "body": ["Step back a little so I can see you.",
             "Adjust the camera so your whole body shows."],
}

# Engine joint words (see spec_framework._PRETTY_JOINT and the raw landmark
# names in the visibility-gate message) -> CAMERA_PHRASES key.
_CAMERA_AREAS = (
    ("legs", ("FEET", "FOOT", "KNEE", "ANKLE", "HEEL", "LEG")),
    ("arms", ("HAND", "ELBOW", "WRIST", "ARM")),
    ("hips", ("HIP",)),
    ("upper", ("SHOULDER",)),
)


def camera_area(message):
    """Which CAMERA_PHRASES pool fits an engine camera message such as
    "STEP BACK - CAN'T SEE YOUR KNEES / FEET" or
    "ADJUST CAMERA - BODY NOT FULLY VISIBLE (r knee / r ankle)"."""
    up = message.upper()
    detail = up.split("YOUR", 1)[1] if "CAN'T SEE YOUR" in up else \
        (up.split("(", 1)[1] if "(" in up else "")
    for area, words in _CAMERA_AREAS:
        if any(w in detail for w in words):
            return area
    return "body"


def all_sentences():
    """Every sentence the coach can say - used by the tests to enforce the
    house rules above."""
    out = []
    for entry in FAULT_PHRASES.values():
        out += entry["first"] + entry["again"]
    out += FIXED_PHRASES + PRAISE_REP_PHRASES + PRAISE_HOLD_PHRASES + LAST_REPS_PHRASES
    out += [p.format(n=10) for p in MILESTONE_PHRASES]
    for pool in CAMERA_PHRASES.values():
        out += pool
    return out
