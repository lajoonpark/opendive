"""First start of OpenDive.app: fetch every model before the interface starts, with byte-level progress.

`python -m opendive` fetches the same files itself, one after another, as it loads each model. The app does it
up front instead, so a progress window (opendive/setup_window.py) can say what is downloading and how long it
will take. What it fetches is exactly what the first `opendive` start would:

  Kinglet            the live pair's weight files and the slot filler (fastcu.live.weights, the weights repo)
  the 2B's base      LiquidAI/d1-2B at the revision fastcu.models.d1_2b pins
  the small's base   the bi-encoder's backbone (sentence-transformers MiniLM), from the checkpoint's config
  Earlybird          the speech model, the files fastcu.live.voice loads
The window names them plainly ("Computer-use model 2/3", "Speech model"), not by model name.

When everything is in place a small file (`models-ready.json` in the data folder) says so, and later starts
skip the check entirely (no network). Pure Python apart from Hugging Face; unit-tested without a network.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

READY_FILE = "models-ready.json"
SMALL_BASE_FILES = ["config.json", "tokenizer.json", "tokenizer_config.json", "vocab.txt",
                    "special_tokens_map.json", "model.safetensors"]


@dataclass
class Item:
    key: str                       # what it is, for models-ready.json
    label: str                     # shown in the window: "Downloading <label>"
    repo: str
    revision: str | None = None
    files: list[str] | None = None        # None: the whole snapshot
    local_dir: str | None = None          # weight files go to the data folder, not the Hugging Face cache
    sizes: dict[str, int] = field(default_factory=dict)   # file -> bytes still to download (filled by size())


def plan(root: str | None = None) -> list[Item]:
    """Everything the live system loads at start, as download items (none is checked yet)."""
    from fastcu.live import pairs as PR
    from fastcu.live import weights as WT
    from fastcu.live.voice import DEFAULT_MODEL, EARLYBIRD_FILES
    from fastcu.models.d1_2b import D1TwoBPicker
    root = root or PR.data_root()
    pair = PR.DEFAULT_PAIR
    kinglet = sorted(set(WT.files(pair)) | set(WT.files(PR.DEFAULT_SLOTS)) | set(WT.files(PR.DEFAULT_GOAL)))
    d1 = D1TwoBPicker.__init__.__defaults__                 # (repo, device, revision, max_options)
    small_repo, small_rev = small_backbone(os.path.join(root, PR.pair(pair)["small_ckpt"], "best", "config.yaml"))
    return [
        Item(f"kinglet:{pair}+{PR.DEFAULT_SLOTS}", "Computer-use model 1/3", WT.WEIGHTS_REPO, files=kinglet,
             local_dir=root),
        Item(f"base:{d1[0]}@{d1[2]}", "Computer-use model 2/3", d1[0], d1[2]),
        Item(f"small:{small_repo}@{small_rev}", "Computer-use model 3/3", small_repo, small_rev,
             files=SMALL_BASE_FILES),
        Item(f"speech:{DEFAULT_MODEL}", "Speech model", DEFAULT_MODEL, files=list(EARLYBIRD_FILES)),
    ]


def small_backbone(config_path: str) -> tuple[str, str | None]:
    """The bi-encoder checkpoint's backbone (encoder.name, encoder.revision); the training default if unreadable."""
    from fastcu.train.config import COMMON
    name, rev = COMMON["encoder"]["name"], COMMON["encoder"]["revision"]
    try:
        import yaml
        with open(config_path) as f:
            enc = (yaml.safe_load(f) or {}).get("encoder") or {}
        from fastcu.train.encoder import PINNED
        name = enc.get("name") or name
        return name, enc.get("revision") or rev or PINNED.get(name)
    except (OSError, ValueError, AttributeError):
        from fastcu.train.encoder import PINNED
        return name, rev or PINNED.get(name)


def ready_keys(items: list[Item]) -> list[str]:
    return [i.key for i in items]


def is_ready(home: str, items: list[Item]) -> bool:
    """models-ready.json names these exact items and the Kinglet files are still there (sha256 is checked at load)."""
    try:
        with open(os.path.join(home, READY_FILE)) as f:
            if json.load(f).get("items") != ready_keys(items):
                return False
    except (OSError, ValueError):
        return False
    k = items[0]
    if not all(os.path.exists(os.path.join(k.local_dir or home, rel)) for rel in k.files or []):
        return False
    return all(cached(i) for i in items[1:])      # a model deleted from the Hugging Face cache: the setup window again


def cached(item: Item) -> bool:
    """Every file of a Hugging Face item is in the local cache (no network request is made)."""
    try:
        from huggingface_hub import snapshot_download
        folder = snapshot_download(item.repo, revision=item.revision, allow_patterns=item.files, local_files_only=True)
        names = [f for f in item.files or [] if not any(c in f for c in "*?[")]
        return all(os.path.exists(os.path.join(folder, f)) for f in names)
    except Exception:  # noqa: BLE001 - missing (or a partial download): fetch it again
        return False


def mark_ready(home: str, items: list[Item]) -> None:
    with open(os.path.join(home, READY_FILE), "w") as f:
        json.dump({"items": ready_keys(items), "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, f, indent=1)


# ---------------------------------------------------------------- sizes and downloads (Hugging Face)

def size(item: Item, dry_run=None) -> int:
    """Bytes still to download for the item (cached files count 0); fills item.sizes."""
    if dry_run is None:
        dry_run = _hf_dry_run
    item.sizes = {f.filename: int(f.file_size or 0) for f in dry_run(item) if f.will_download}
    return sum(item.sizes.values())


def _hf_dry_run(item: Item):
    from huggingface_hub import snapshot_download
    from fastcu.live.weights import hf_fetch
    quiet = Progress(0).tqdm_class()
    if item.local_dir is not None:          # Kinglet: one download per file into the data folder (its repo layout)
        out = []
        for rel in item.files or []:
            if os.path.exists(os.path.join(item.local_dir, rel)):
                continue
            out.append(hf_fetch(item.repo, rel, item.local_dir, revision=item.revision, dry_run=True,
                                tqdm_class=quiet))
        return out
    return snapshot_download(item.repo, revision=item.revision, allow_patterns=item.files, dry_run=True,
                             tqdm_class=quiet)


class Progress:
    """Bytes done across every item, fed by Hugging Face's progress bars (a tqdm class) from any thread.

    Within an item, the bytes written to disk can lag and then jump (a xet file is rebuilt in large pieces),
    so the item counts the larger of bytes written and bytes received, never more than its size."""

    def __init__(self, total: int):
        self.total = max(int(total), 0)
        self._done_items = 0                 # bytes of finished items
        self._written = self._received = 0   # the item in flight
        self._cap = 0
        self.label = ""
        self.started = time.monotonic()
        self.lock = threading.Lock()

    def begin(self, label: str, item_bytes: int = 0) -> None:
        with self.lock:
            self.label, self._cap = label, max(int(item_bytes), 0)
            self._written = self._received = 0

    def finish_item(self) -> None:
        with self.lock:
            self._done_items += self._cap
            self._written = self._received = self._cap = 0

    def add(self, n: int, received: bool = False) -> None:
        with self.lock:
            if received:
                self._received += int(n or 0)
            else:
                self._written += int(n or 0)

    def snapshot(self) -> tuple[int, int]:
        with self.lock:
            cur = min(max(self._written, self._received), self._cap)
            return min(self._done_items + cur, self.total), self.total

    def tqdm_class(self):
        """A tqdm class for hf_hub_download / snapshot_download: only the byte bars ("B") count, written nowhere."""
        from tqdm import tqdm
        progress = self

        class Bar(tqdm):
            # Byte bars ("B") only: "downloading bytes" ones count bytes received from the network, the others
            # (a plain download's file-name bar, a xet file's or a snapshot's "reconstructing" bar) bytes written.
            def __init__(self, *args, **kwargs):
                kwargs.pop("name", None)
                kwargs["file"] = open(os.devnull, "w")
                kwargs.setdefault("mininterval", 0.25)
                self._counts = kwargs.get("unit") == "B"
                self._received = "downloading bytes" in str(kwargs.get("desc", "")).lower()
                super().__init__(*args, **kwargs)

            def update(self, n=1):
                if self._counts:
                    progress.add(n or 0, received=self._received)
                return super().update(n)

            def close(self):
                super().close()
                self.fp.close()

        return Bar


def installing(label: str) -> str:
    """The window's title while an item downloads: "Downloading computer-use model…" for every part of it."""
    if not label:
        return "Setting up OpenDive"
    kind = label.split(" model")[0].strip()
    return f"Downloading {kind.lower()} model…" if " model" in label else f"Downloading {label.lower()}…"


def eta_text(done: int, total: int, elapsed: float) -> str:
    """'1.4 of 4.2 GB · 3 min left' (the time once there is a rate to go by)."""
    unit_done, unit_total = gb(done), gb(total)
    same = unit_done.split()[-1] == unit_total.split()[-1]
    text = f"{unit_done.split()[0] if same else unit_done} of {unit_total}"
    if done > 0 and elapsed > 3 and total > done:
        left = (total - done) / (done / elapsed)
        text += " · " + (f"{max(round(left / 60), 1)} min left" if left >= 60 else "under a minute")
    return text


def gb(n: int) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    return f"{max(n, 0) / 1e6:.0f} MB"


def fetch(items: list[Item], progress: Progress, download=None, dry_run=None,
          cancelled: Callable[[], bool] = lambda: False) -> None:
    """Download every item's missing files, reporting bytes to `progress`. Raises on the first failure.
    Once Kinglet is in, the small model's backbone is read from its checkpoint (it can pin a revision)."""
    download = download or _hf_download
    bar = progress.tqdm_class()
    for n, item in enumerate(items):
        if cancelled():
            return
        progress.begin(item.label, sum(item.sizes.values()))
        download(item, bar)
        progress.finish_item()
        if item.key.startswith("kinglet:"):
            _refresh_small(items[n + 1:], item.local_dir, progress, dry_run)


def _refresh_small(rest: list[Item], root: str | None, progress: Progress, dry_run=None) -> None:
    from fastcu.live import pairs as PR
    small = next((i for i in rest if i.key.startswith("small:")), None)
    if small is None or root is None:
        return
    repo, rev = small_backbone(os.path.join(root, PR.pair()["small_ckpt"], "best", "config.yaml"))
    if (repo, rev) == (small.repo, small.revision):
        return
    before = sum(small.sizes.values())
    small.repo, small.revision, small.key = repo, rev, f"small:{repo}@{rev}"
    after = size(small, dry_run)
    with progress.lock:
        progress.total = max(progress.total + after - before, 0)


def _hf_download(item: Item, bar) -> None:
    from huggingface_hub import snapshot_download
    from fastcu.live.weights import hf_fetch
    if item.local_dir is not None:
        for rel in item.files or []:
            if not os.path.exists(os.path.join(item.local_dir, rel)):
                hf_fetch(item.repo, rel, item.local_dir, revision=item.revision, tqdm_class=bar)
        return
    snapshot_download(item.repo, revision=item.revision, allow_patterns=item.files, tqdm_class=bar)


def friendly_error(e: BaseException, item: Item | None = None) -> str:
    """What went wrong, in a sentence for the window."""
    text = f"{type(e).__name__}: {e}"
    low = text.lower()
    if item is not None and item.local_dir is not None and any(
            s in low for s in ("401", "403", "gated", "repositorynotfound", "not found", "unauthorized")):
        return "Couldn't download the computer-use model. Sign in with `hf auth login` in Terminal, then try again."
    if any(s in low for s in ("connection", "timed out", "timeout", "offline", "resolve", "network")):
        return "Couldn't reach Hugging Face. Check your connection and try again."
    if "no space" in low or "errno 28" in low:
        return "Not enough disk space for the models."
    return f"Download failed: {text}"
