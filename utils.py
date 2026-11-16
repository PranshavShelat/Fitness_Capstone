"""Voice feedback for the desktop (OpenCV) app.

calculate_angle now lives in pose_math.py alongside the rest of the pose
geometry and is re-exported here so existing imports keep working. The gTTS and
playsound imports are deliberately INSIDE the playback function: server.py and
the test suite import this module's maths but have no use for audio, and a
missing audio backend should not stop the form engine from running.
"""
import os
import threading
import time

from pose_math import calculate_angle  # noqa: F401  (re-exported for compatibility)

# Set once if the audio backend turns out to be unavailable, so a missing gTTS
# or playsound install fails quietly the first time instead of printing a thread
# traceback every few seconds for the whole workout.
_audio_disabled = False


def _play_audio(text):
    """Synthesise and play one sentence. BLOCKS until playback has finished -
    that is how the speaker below knows when the sentence is over."""
    global _audio_disabled
    filename = None
    try:
        from gtts import gTTS
        from playsound import playsound

        os.makedirs("voice_files", exist_ok=True)
        filename = f"voice_files/voice_{int(time.time() * 1000)}.mp3"
        gTTS(text=text, lang="en").save(filename)
        playsound(filename)
    except ImportError:
        _audio_disabled = True
        print("Voice coaching is off: install gTTS and playsound to enable it.")
    except Exception:
        # A single failed clip (no network for gTTS, busy audio device) should
        # never interrupt the workout - drop it and carry on.
        pass
    finally:
        if filename and os.path.exists(filename):
            try:
                os.remove(filename)
            except OSError:
                pass


class _PacedSpeaker:
    """Plays one sentence at a time on a background thread, with the same
    pacing rules as the browser (voice_coach.SpeechQueue): finish the current
    line, pause ~1 s, keep at most one line waiting, and drop a line that has
    waited too long instead of playing it late.

    One difference from the browser: playsound cannot be stopped part-way, so
    an urgent (injury) line does not cut the current sentence off - it skips
    the pause and plays the moment the current sentence ends.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._queue = None
        self._thread = None

    def say(self, text, urgent=False):
        with self._lock:
            if self._queue is None:
                # Imported here, not at module level: the test suite and
                # server.py import this module for its maths only.
                from voice_coach import SpeechQueue
                self._queue = SpeechQueue()
            self._queue.offer({"text": text, "urgent": urgent})
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()

    def _run(self):
        while not _audio_disabled:
            with self._lock:
                cue = self._queue.poll()
            if cue is None:
                time.sleep(0.05)
                continue
            _play_audio(cue["text"])
            with self._lock:
                self._queue.finished()


_speaker = _PacedSpeaker()


def speak(text, urgent=False):
    """Say one coaching line. voice_coach.VoiceCoach decides WHAT and WHEN;
    this only makes sure lines never talk over each other."""
    if not text or _audio_disabled:
        return
    _speaker.say(text, urgent=urgent)
