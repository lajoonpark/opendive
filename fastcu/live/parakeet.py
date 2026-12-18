"""Parakeet (NVIDIA parakeet-tdt-0.6b, MLX on Apple Silicon) as a second speech model, and the switch between models.

    rec = ParakeetRecognizer("mlx-community/parakeet-tdt-0.6b-v2").load()
    sw = SwitchRecognizer(earlybird_rec)        # what the Listener holds
    sw.switch(rec)                              # from the settings window: takes effect at the next utterance

Why Parakeet: on the owner's own recordings (12-15) it got 12.7% of words wrong where Earlybird got 50.9% (AirPods)
and it is fast enough (0.028 s of compute per second of audio on the M4 Pro). Why not the default: it is ~20x the
memory (~1.2 GB), it is not built to stream, and its words come later than Earlybird's predictive ones.

How it streams here: parakeet-mlx's own `transcribe_stream` (a local-attention encoder with a key/value cache)
gets the audio in pieces of `every` 80 ms steps; after each piece the whole hypothesis (finalized + draft tokens)
is the Recognizer's hypothesis for those steps. `every` grows when a decode takes longer than the audio it
covers, so the recogniser never falls behind the microphone. Words are built from the tokens (a token whose
text starts with a space starts a word); a word's confidence is its tokens' lowest, and a draft word's is
capped at DRAFT_CONF so the commit rule waits for it to settle (the "c0.9" path is for final words only).

Nothing heavy is imported at module load (mlx and parakeet_mlx are imported in load()).
"""
from __future__ import annotations

import os

import threading
import time

import numpy as np

from .voice import SR, STEP, STEP_S, VoiceUnavailable

INSTALL = "pip install parakeet-mlx   (Apple Silicon; it brings mlx)"
DRAFT_CONF = 0.6
CONTEXT = (256, 256)                    # encoder frames of left / right context (parakeet-mlx's default)
MIN_EVERY, MAX_EVERY = 2, 8             # steps per decode: 160 ms at least, 640 ms at most


def load_parakeet(model: str):
    try:
        import mlx.core  # noqa: F401
        from parakeet_mlx import from_pretrained
    except ImportError as e:
        raise VoiceUnavailable(f"Parakeet needs parakeet-mlx ({e}): {INSTALL}") from e
    try:
        from ..train.encoder import cached_folder      # once downloaded, no request at each load (owner 12-18)
    except Exception:  # noqa: BLE001
        cached_folder = None
    local = cached_folder(model, None) if cached_folder is not None else None
    if local and not all(os.path.exists(os.path.join(local, f)) for f in FILES):
        local = None                                     # a partial download: from_pretrained fetches the rest
    try:
        return from_pretrained(local or model)
    except Exception as e:
        raise VoiceUnavailable(f"cannot get the Parakeet weights {model!r} ({type(e).__name__}: {e})") from e


FILES = ["config.json", "model.safetensors"]     # what parakeet_mlx.from_pretrained reads from the repo


def fetch_parakeet(model: str, on_progress=None, download=None, dry_run=None) -> None:
    """Download Parakeet's files into the Hugging Face cache first, so the window can show a progress bar:
    on_progress(done_bytes, total_bytes) as bytes arrive (from the download's thread). Nothing happens for a
    local folder or when everything is cached. If the size can't be looked up (offline), from_pretrained has
    the last word (it reads the cache, or fails with its own error)."""
    from pathlib import Path
    if Path(model).is_dir():
        return
    if dry_run is None or download is None:
        try:
            from huggingface_hub import snapshot_download
        except ImportError:
            return
        dry_run = dry_run or (lambda: snapshot_download(model, allow_patterns=FILES, dry_run=True))
        download = download or (lambda b: snapshot_download(model, allow_patterns=FILES, tqdm_class=b))
    try:
        total = sum(int(f.file_size or 0) for f in dry_run() if f.will_download)
    except Exception:
        return
    if total <= 0:
        return
    bar = _byte_bar(total, on_progress or (lambda d, t: None))
    download(bar)
    (on_progress or (lambda d, t: None))(total, total)


def _byte_bar(total: int, report):
    """A tqdm class counting bytes (the larger of received and written, as in opendive.setup), written nowhere."""
    import os
    from tqdm import tqdm
    seen = {"received": 0, "written": 0}
    lock = threading.Lock()

    class Bar(tqdm):
        def __init__(self, *args, **kwargs):
            kwargs.pop("name", None)
            kwargs["file"] = open(os.devnull, "w")
            kwargs.setdefault("mininterval", 0.25)
            self._counts = kwargs.get("unit") == "B"
            self._kind = "received" if "downloading bytes" in str(kwargs.get("desc", "")).lower() else "written"
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            if self._counts:
                with lock:
                    seen[self._kind] += int(n or 0)
                    done = min(max(seen.values()), total)
                report(done, total)
            return super().update(n)

        def close(self):
            super().close()
            self.fp.close()

    return Bar


def download_text(done: int, total: int, elapsed: float) -> str:
    """'0.4 of 2.5 GB · 3 min left' (the time once there is a rate to go by), as the first-start window says it."""
    def gb(n):
        return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(n, 0) / 1e6:.0f} MB"
    a, b = gb(done), gb(total)
    text = f"{a.split()[0] if a.split()[-1] == b.split()[-1] else a} of {b}"
    if done > 0 and elapsed > 3 and total > done:
        left = (total - done) / (done / elapsed)
        text += " · " + (f"{max(round(left / 60), 1)} min left" if left >= 60 else "under a minute")
    return text


def tokens_to_words(tokens, draft_from: int) -> list[tuple[str, float]]:
    """Aligned tokens -> [(word, confidence)]. Tokens at index >= draft_from are draft (capped confidence)."""
    words: list[list] = []
    for i, t in enumerate(tokens):
        text = getattr(t, "text", "") or ""
        conf = float(getattr(t, "confidence", 1.0) or 0.0)
        if i >= draft_from:
            conf = min(conf, DRAFT_CONF)
        if not words or text.startswith(" "):
            if text.strip():
                words.append([text.strip(), conf])
            continue
        words[-1][0] += text
        words[-1][1] = min(words[-1][1], conf)
    return [(w, c) for w, c in words if w]


class ParakeetRecognizer:
    """A Recognizer (fastcu.live.voice): start() / feed(chunk) -> [hyp per 80 ms step] / finish() -> hyp."""

    name = "parakeet"

    def __init__(self, model: str, pk=None, clock=time.perf_counter):
        self.model, self.pk, self.clock = model, pk, clock
        self.stream = None
        self.pending = np.zeros(0, np.float32)
        self.every = MIN_EVERY
        self.last: list[tuple[str, float]] = []
        self.steps, self.compute_s = 0, 0.0
        self.lock = threading.Lock()

    def load(self, on_progress=None) -> "ParakeetRecognizer":
        """on_progress(done, total): bytes of a first-time download (none when the weights are cached)."""
        if self.pk is None:
            if on_progress is not None:
                try:
                    fetch_parakeet(self.model, on_progress)
                except Exception as e:
                    raise VoiceUnavailable(f"cannot download the Parakeet weights {self.model!r} "
                                           f"({type(e).__name__}: {e})") from e
            self.pk = load_parakeet(self.model)
        return self

    def warm_up(self) -> float:
        """One second of silence through a stream; returns ms per 80 ms step."""
        self.load()
        self.start()
        t = self.clock()
        self.feed(np.zeros(SR, np.float32))
        self.finish()
        return (self.clock() - t) * 1000 / (SR // STEP)

    def start(self) -> None:
        self.load()
        self._close()
        self.stream = self.pk.transcribe_stream(context_size=CONTEXT)
        self.stream.__enter__()
        self.pending = np.zeros(0, np.float32)
        self.last = []

    def _close(self) -> None:
        if self.stream is not None:
            try:
                self.stream.__exit__(None, None, None)
            except Exception:
                pass
            self.stream = None

    def _decode(self, audio: np.ndarray) -> list[tuple[str, float]]:
        import mlx.core as mx
        t = self.clock()
        self.stream.add_audio(mx.array(audio))
        fin, draft = list(self.stream.finalized_tokens), list(self.stream.draft_tokens)
        dt = self.clock() - t
        self.compute_s += dt
        covered = len(audio) / SR
        if dt > covered * 0.8 and self.every < MAX_EVERY:      # falling behind: decode less often
            self.every += 1
        elif dt < covered * 0.4 and self.every > MIN_EVERY:
            self.every -= 1
        return tokens_to_words(fin + draft, len(fin))

    def feed(self, chunk: np.ndarray) -> list[list[tuple[str, float]]]:
        if self.stream is None:
            self.start()
        self.pending = np.concatenate([self.pending, np.asarray(chunk, np.float32).reshape(-1)])
        out = []
        while len(self.pending) >= STEP * self.every:
            n = STEP * self.every
            piece, self.pending = self.pending[:n], self.pending[n:]
            self.last = self._decode(piece)
            self.steps += self.every
            out += [list(self.last) for _ in range(self.every)]      # one hypothesis per 80 ms step
        return out

    def finish(self) -> list[tuple[str, float]]:
        if self.stream is None:
            return []
        if len(self.pending):
            self._decode(self.pending)
            self.pending = np.zeros(0, np.float32)
        words = tokens_to_words(list(self.stream.finalized_tokens) + list(self.stream.draft_tokens), 10 ** 9)
        self._close()
        return words


class SwitchRecognizer:
    """The recogniser the Listener holds: one model at a time, switched between utterances.

    switch(rec) -> the new one is used from the next start(); an utterance in progress finishes on the old one.
    set_names(...) (Earlybird's known-name bias) is kept and given to every model that supports it."""

    def __init__(self, rec, name: str = "earlybird"):
        self.cur, self.cur_name = rec, name
        self.next = None
        self.names_args = None
        self.lock = threading.Lock()
        self.loaded = {name: rec}

    @property
    def model(self) -> str:
        return getattr(self.cur, "model", "")

    @property
    def name(self) -> str:
        return self.cur_name

    def switch(self, rec, name: str) -> None:
        with self.lock:
            self.loaded[name] = rec
            self.next = (rec, name)
            if self.names_args is not None and hasattr(rec, "set_names"):
                try:
                    rec.set_names(*self.names_args[0], **self.names_args[1])
                except Exception:
                    pass

    def start(self) -> None:
        with self.lock:
            if self.next is not None:
                self.cur, self.cur_name = self.next
                self.next = None
        self.cur.start()

    def feed(self, chunk):
        return self.cur.feed(chunk)

    def finish(self):
        return self.cur.finish()

    def set_names(self, *a, **k) -> int:
        self.names_args = (a, k)
        n = 0
        for r in self.loaded.values():
            if hasattr(r, "set_names"):
                n = max(n, r.set_names(*a, **k))
        return n

    def __getattr__(self, name):            # eb, warm_up, ... of the model in use
        return getattr(self.__dict__.get("cur"), name)
