"""opendive.setup: what OpenDive.app downloads on its first start, and the progress it reports (no network)."""
import os
import time
from types import SimpleNamespace as NS

from opendive import setup as S
from fastcu.live import pairs as PR
from fastcu.live import weights as WT


def test_the_plan_is_what_the_live_system_loads(tmp_path):
    items = S.plan(str(tmp_path))
    assert [i.key.split(":")[0] for i in items] == ["kinglet", "base", "small", "speech"]
    kinglet = items[0]
    assert kinglet.local_dir == str(tmp_path) and kinglet.repo == WT.WEIGHTS_REPO
    assert set(kinglet.files) == set(WT.files(PR.DEFAULT_PAIR)) | set(WT.files(PR.DEFAULT_SLOTS)) | set(WT.files(PR.DEFAULT_GOAL))
    assert items[1].repo == "LiquidAI/d1-2B" and len(items[1].revision) == 40 and items[1].files is None
    assert items[2].repo == "sentence-transformers/all-MiniLM-L6-v2" and "model.safetensors" in items[2].files
    assert items[3].repo == "sahilmahendrakar/Earlybird-29M" and "earlybird.safetensors" in items[3].files


def test_the_small_backbone_comes_from_the_checkpoint_config(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("family: bienc\nencoder:\n  name: org/encoder\n  revision: abc123\n")
    assert S.small_backbone(str(cfg)) == ("org/encoder", "abc123")
    assert S.small_backbone(str(tmp_path / "missing.yaml")) == ("sentence-transformers/all-MiniLM-L6-v2",
                                                                 "1110a243fdf4706b3f48f1d95db1a4f5529b4d41")


def test_ready_file_skips_the_check_until_something_changes(tmp_path):
    home = str(tmp_path)
    items = S.plan(home)
    assert not S.is_ready(home, items)
    for rel in items[0].files:
        os.makedirs(os.path.dirname(os.path.join(home, rel)), exist_ok=True)
        open(os.path.join(home, rel), "w").close()
    S.mark_ready(home, items)
    cached = S.cached
    S.cached = lambda item: True                           # the Hugging Face models are in the cache
    try:
        assert S.is_ready(home, items)
        S.cached = lambda item: item is not items[1]       # the 2B's base deleted from the cache: setup again
        assert not S.is_ready(home, items)
        S.cached = lambda item: True
    finally:
        pass
    items[1].key = "base:another@rev"                      # a new model in a new version of OpenDive
    assert not S.is_ready(home, items)
    items = S.plan(home)
    os.remove(os.path.join(home, items[0].files[0]))       # a Kinglet file deleted
    assert not S.is_ready(home, items)
    S.cached = cached


def _dry(sizes):
    return lambda item: [NS(filename=f, file_size=n, will_download=n > 0) for f, n in sizes[item.key].items()]


def test_fetch_reports_bytes_from_the_download_bars_and_finishes_at_the_total(tmp_path):
    a = S.Item("a", "A", "org/a", files=["x", "y"])
    b = S.Item("b", "B", "org/b")
    sizes = {"a": {"x": 300, "y": 0}, "b": {"w": 700, "cached": 0}}
    total = sum(S.size(i, _dry(sizes)) for i in (a, b))
    assert total == 1000 and a.sizes == {"x": 300}
    p = S.Progress(total)
    seen = []

    def download(item, bar_class):
        n = sum(item.sizes.values())
        received = bar_class(total=n, unit="B", desc="Downloading bytes")   # network bytes: ahead of the disk
        written = bar_class(total=n, unit="B", desc="Reconstructing")
        files = bar_class(total=2, desc="Fetching 2 files")                 # files, not bytes: never counted
        received.update(n // 2)
        files.update(1)
        seen.append(p.snapshot())
        written.update(n)
        received.update(n)                                                 # never past the item's size
        seen.append(p.snapshot())
        for bar in (received, written, files):
            bar.close()
    S.fetch([a, b], p, download=download)
    assert seen == [(150, 1000), (300, 1000), (650, 1000), (1000, 1000)]
    assert p.snapshot() == (1000, 1000)


def test_fetch_rereads_the_small_backbone_once_kinglet_is_in(tmp_path, monkeypatch):
    home = str(tmp_path)
    items = S.plan(home)
    cfg = os.path.join(home, PR.pair()["small_ckpt"], "best", "config.yaml")

    def download(item, bar_class):
        if item.key.startswith("kinglet:"):
            os.makedirs(os.path.dirname(cfg), exist_ok=True)
            with open(cfg, "w") as f:
                f.write("encoder:\n  name: sentence-transformers/all-MiniLM-L6-v2\n  revision: r2\n")
    p = S.Progress(0)
    S.fetch(items, p, download=download, dry_run=lambda item: [NS(filename="m", file_size=5, will_download=True)])
    small = items[2]
    assert small.revision == "r2" and small.key.endswith("@r2") and p.total == 5
    assert S.plan(home)[2].key == small.key                 # the next start plans the same item: ready stays ready


def test_eta_and_sizes_read_well():
    assert S.gb(4_200_000_000) == "4.2 GB" and S.gb(92_000_000) == "92 MB"
    assert S.eta_text(0, 4_200_000_000, 1) == "0 MB of 4.2 GB"
    assert S.eta_text(1_400_000_000, 4_200_000_000, 90) == "1.4 of 4.2 GB · 3 min left"
    assert S.eta_text(4_000_000_000, 4_200_000_000, 100).endswith("under a minute")


def test_errors_are_said_plainly():
    kinglet = S.Item("kinglet:x", "Kinglet", "o/r", local_dir="/tmp")
    assert "hf auth login" in S.friendly_error(RuntimeError("401 Client Error: Unauthorized"), kinglet)
    assert "Check your connection" in S.friendly_error(
        OSError("Connection reset by peer"), S.Item("b", "Speech model", "o/b"))
    assert "disk space" in S.friendly_error(OSError(28, "No space left on device"))


def test_the_window_names_models_by_what_they_do(tmp_path):
    labels = [i.label for i in S.plan(str(tmp_path))]
    assert labels == ["Computer-use model 1/3", "Computer-use model 2/3",
                      "Computer-use model 3/3", "Speech model"]


def test_a_fresh_install_downloads_the_whole_adapter_folder(tmp_path):
    """The 2B adapter loads from adapter_model.safetensors AND its small files (posttrain.json, adapter_config.json):
    all of them must be downloaded, or a clean install stops at start (seen on the Mac 2026-12-16)."""
    from fastcu.live import pairs as PR
    files = S.plan(str(tmp_path))[0].files
    adapter = PR.pair(PR.DEFAULT_PAIR)["adapter"]
    for name in ("adapter_model.safetensors", "adapter_config.json", "posttrain.json"):
        assert f"{adapter}/{name}" in files


def test_the_line_below_the_bar_says_what_is_downloading():
    assert S.installing("Computer-use model 2/3") == "Downloading computer-use model…"
    assert S.installing("Speech model") == "Downloading speech model…"
    assert S.installing("") == "Setting up OpenDive"


def test_a_first_start_downloads_nothing_from_a_private_repo():
    """Launch check (12-18): every file the setup window fetches comes from a public repo (Kinglet-2B, the
    bases, Earlybird), never from the private research repo."""
    import fastcu.live.weights as W
    from opendive import setup as S
    for it in S.plan("/tmp/opendive-plan-check"):
        assert it.repo != W.OLD_REPO
        if it.repo == W.KINGLET_REPO:
            assert it.files and all(W.remote(f)[0] == W.KINGLET_REPO for f in it.files), it.key
