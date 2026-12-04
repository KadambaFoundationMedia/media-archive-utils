# Speaker profile helper

Tells the speaker's voice (KKS) from other voices in a class, so the class trimmer can raise quiet
audience speech. Decided 2026-12-04, after a class that was more a discussion than questions and
answers: words and pauses did not show who was speaking.

Code: `mam/helpers/speaker_profile/`. Everything runs on the local computer, on macOS and Windows.

## Why not Whisper
Whisper transcribes; it does not tell speakers apart. whisper.cpp's turn marker needs a small
English-only model and only marks changes, and its stereo option needs one speaker per channel.

## Model
- NVIDIA **TitaNet-L** speaker embeddings (192 numbers per voice), licence CC-BY-4.0
  (https://huggingface.co/nvidia/speakerverification_en_titanet_large), in the ONNX form published
  with sherpa-onnx, run with onnxruntime (CPU).
- About 101 MB. It is **not** part of the repository: it is downloaded once into `~/.mam/models/`
  (on first use, or with `uv run mam speaker-model`), checked against its size and SHA-256, and
  used offline after that. `mam doctor` says whether it is there. Without it the trim works as
  before and the review says that no audience gain was possible.
- Features: the model's own log mel spectrogram (80 bands, 25 ms windows every 10 ms), computed
  with numpy (`features.py`).

- Time on the project's Mac (M1 Max), for an 86 minute class: about 3 to 3.5 minutes to find the
  voices (voice check 18 s, embeddings about 2.7 minutes, measuring 15 s), about 2 GB of memory;
  the result is kept in the work folder, so a second run is quick. CoreML was slower than the CPU.

## Who speaks when (`passages.py`)
- Windows of 1.5 s every 0.5 s over the seconds in which the voice-activity model hears speech.
- Each window gets a similarity (-1 to 1) to the speaker's profile, smoothed over 1.5 s.
- **Speaker** at or above 0.42, **audience** at or below 0.30, **unsure** in between (Settings,
  block Class trimmer). Neighbouring windows with the same label form a passage; blips under
  1.5 s join their neighbour. An unsure stretch of up to 6 s takes the voice around it: the
  same clear voice on both sides, or the one clear voice next to it when its own score leans that
  way; between the speaker and someone else it stays unsure. The transcript only gives a passage its text.

## The voice profile (`profile.py`)
- Every class gets its own profile from the dominant voice in the first 20 minutes of the class,
  because microphone and room change a voice more than the years do.
- A **stored KKS profile** (local DB, table `voice_profile`) grows with every class whose trim a
  person approves (at most the last 50 classes; approving a class again replaces its part). It
  steers the next class profile and checks it: when the dominant voice of a class does not match
  it (similarity under 0.45), every passage is switched off until a person decides.
- A video, a translator or two main speakers are not handled yet.

## Limits
- Two people talking at once, a few words, or a voice close to the speaker's can be labelled
  wrong; that is why every passage can be played and switched on or off.
- Tested (2026-12-04) on one discussion class against 28 passages labelled from the text, 14 of
  each: at the settings 12 of the speaker's passages score as speaker and 12 of the audience's as
  audience; one on each side lands clearly on the wrong side and the others are unsure. The
  thresholds rest on very little data and are to be tuned on more classes.
