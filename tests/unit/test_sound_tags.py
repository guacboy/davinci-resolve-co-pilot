"""Suggested tags for sound files. The model is always a fake."""

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from test_library import write_sound

from roughcut.errors import PlanError
from roughcut.ingest.library import scan_library
from roughcut.schemas.sound_library import LibrarySound, SoundLibrary

torch = pytest.importorskip("torch")
pytest.importorskip("transformers")

from roughcut.ingest import sound_tags  # noqa: E402 (needs the optional packages)


class FakeListener:
    """Suggests a tag by length, so a mixed up order is noticed. Sounds under 0.3 s are not recognized."""

    def __init__(self, meanwhile=lambda: None):
        self.meanwhile = meanwhile
        self.heard = []

    def suggest(self, sounds, kind):
        self.meanwhile()
        lengths = [round(len(samples) / sound_tags.SAMPLE_RATE, 2) for samples in sounds]
        self.heard += lengths
        return [f"{kind} {length}" if length >= 0.3 else None for length in lengths]


class Shelf:
    """A folder of sounds with its list."""

    def __init__(self, root):
        self.folder, self.path = root / "sfx", root / "work" / "sfx_library.json"
        self.folder.mkdir()

    def add(self, name, seconds):
        return write_sound(self.folder / name, seconds)

    def scan(self):
        return scan_library(self.folder, self.path)

    def listen(self, listener=None):
        """Scan and listen, the way the library command does. Returns the lengths that were heard and the problems."""
        self.scan()
        listener = listener or FakeListener()
        problems = sound_tags.add_suggestions(self.path, self.folder, "sfx", lambda: listener)
        return sorted(listener.heard), problems

    def write(self, change):
        """Change the file the way a user does."""
        content = json.loads(self.path.read_text(encoding="utf-8"))
        change(content)
        self.path.write_text(json.dumps(content), encoding="utf-8")

    def tag(self, name, tag):
        self.write(lambda content: [sound.update(tag=tag) for sound in content["sounds"] if sound["name"] == name])

    def listed(self):
        return {sound.name: (sound.tag, sound.suggestion) for sound in SoundLibrary.load(self.path).sounds}


@pytest.fixture
def shelf(tmp_path):
    return Shelf(tmp_path)


def test_every_file_is_heard_once_and_keeps_its_own_suggestion(shelf):
    """More files than fit in one batch, with one the model does not recognize."""
    lengths = {f"{number:02d} \u6620.wav": 0.3 + number / 100 for number in range(sound_tags.BATCH + 4)} | {"short.wav": 0.01}
    for name, seconds in lengths.items():
        shelf.add(name, seconds)
    assert shelf.listen() == (sorted(round(seconds, 2) for seconds in lengths.values()), [])
    assert shelf.listed() == {
        name: (None, f"sfx {round(seconds, 2)}" if seconds >= 0.3 else None) for name, seconds in lengths.items()
    }
    # Not being sure is an answer too, so nothing is heard again and no model is loaded.
    shelf.scan()
    assert sound_tags.add_suggestions(shelf.path, shelf.folder, "sfx", lambda: pytest.fail("the model was loaded")) == []


@pytest.mark.parametrize("kind", ["sfx", "music"])
def test_music_is_decoded_in_smaller_groups(shelf, monkeypatch, kind):
    """Sixteen songs of one hour would need several GB of memory."""
    for number in range(5):
        shelf.add(f"{number}.wav", 0.5)
    shelf.scan()
    monkeypatch.setattr(sound_tags, "LONG_BATCH", 2)
    sizes = []
    listener = SimpleNamespace(suggest=lambda sounds, kind: sizes.append(len(sounds)) or [kind] * len(sounds))
    sound_tags.add_suggestions(shelf.path, shelf.folder, kind, lambda: listener)
    assert sizes == {"sfx": [5], "music": [2, 2, 1]}[kind]
    assert set(shelf.listed().values()) == {(None, kind)}


def test_renamed_and_replaced_files(shelf):
    shelf.add("a.wav", 0.5)
    shelf.add("b.wav", 0.6)
    shelf.listen()
    shelf.tag("b.wav", "mine")
    (shelf.folder / "a.wav").rename(shelf.folder / "renamed.wav")
    shelf.add("b.wav", 0.7)
    shelf.scan()
    assert shelf.listed() == {"renamed.wav": (None, "sfx 0.5"), "b.wav": ("mine", None)}
    assert shelf.listen() == ([0.7], [])
    assert shelf.listed() == {"renamed.wav": (None, "sfx 0.5"), "b.wav": ("mine", "sfx 0.7")}


def test_copies_are_both_tagged(shelf):
    for name in ("a.wav", "copy.wav"):
        shelf.add(name, 0.5)
    assert shelf.listen() == ([0.5, 0.5], [])
    assert set(shelf.listed().values()) == {(None, "sfx 0.5")}


def test_new_limits_hear_everything_again_and_keep_the_tags(shelf, monkeypatch):
    shelf.add("a.wav", 0.5)
    shelf.add("b.wav", 0.1)
    shelf.listen()
    shelf.tag("a.wav", "mine")
    shelf.write(lambda content: content["sounds"][1].update(suggestion="old guess"))
    monkeypatch.setattr(sound_tags, "SOURCE", "clap 2")
    assert shelf.listen() == ([0.1, 0.5], [])
    assert shelf.listed() == {"a.wav": ("mine", "sfx 0.5"), "b.wav": (None, None)}


def test_list_from_before_the_suggestions(shelf):
    shelf.add("a.wav", 0.5)
    shelf.scan()
    shelf.tag("a.wav", "mine")
    shelf.write(lambda content: [sound.pop(key) for sound in content["sounds"] for key in ("suggestion", "suggested_by")])
    assert shelf.listen() == ([0.5], [])
    assert shelf.listed() == {"a.wav": ("mine", "sfx 0.5")}


def test_list_that_changes_while_the_model_listens(shelf):
    for name, seconds in {"a.wav": 0.4, "gone.wav": 0.5, "replaced.wav": 0.6}.items():
        shelf.add(name, seconds)

    def meanwhile():
        shelf.tag("a.wav", "mine")
        (shelf.folder / "gone.wav").unlink()
        shelf.add("replaced.wav", 0.7)
        shelf.add("new.wav", 0.8)
        shelf.scan()

    shelf.listen(FakeListener(meanwhile))
    assert shelf.listed() == {"a.wav": ("mine", "sfx 0.4"), "new.wav": (None, None), "replaced.wav": (None, None)}
    assert shelf.listen() == ([0.7, 0.8], [])


def test_list_that_is_damaged_while_the_model_listens_stays_as_it_is(shelf):
    shelf.add("a.wav", 0.5)
    with pytest.raises(PlanError, match="sfx_library.json"):
        shelf.listen(FakeListener(lambda: shelf.path.write_text("{", encoding="utf-8")))
    assert shelf.path.read_text(encoding="utf-8") == "{"


@pytest.mark.parametrize("damage", ["cannot be decoded", "decodes to nothing"])
def test_file_that_cannot_be_decoded_is_named_and_tried_again(shelf, monkeypatch, damage):
    shelf.add("a.wav", 0.5)
    shelf.add("bad.wav", 0.6)
    real = sound_tags.decode_sound

    def decode(path, rate):
        if path.name != "bad.wav":
            return real(path, rate)
        if damage == "decodes to nothing":
            return np.array([], dtype=np.int16)
        return real(path.with_name("missing.wav"), rate)

    with monkeypatch.context() as patch:
        patch.setattr(sound_tags, "decode_sound", decode)
        assert shelf.listen() == ([0.5], ["bad.wav: cannot be decoded"])
        assert shelf.listen() == ([], ["bad.wav: cannot be decoded"])
    assert shelf.listed() == {"a.wav": (None, "sfx 0.5"), "bad.wav": (None, None)}
    assert shelf.listen() == ([0.6], [])


@pytest.mark.parametrize(("tag", "suggestion", "description"), [
    (None, None, ""), (None, "pop", "pop?"), ("mine", "pop", "mine"), ("", "pop", ""), ("mine", None, "mine"),
])
def test_what_the_director_reads(tag, suggestion, description):
    sound = LibrarySound(name="a.wav", duration=1.0, tag=tag, file_size=1, modified_ns=1, suggestion=suggestion)
    assert sound.description == description


class Inputs(dict):
    def to(self, _device):
        return self


@pytest.fixture
def judge():
    """The real decision, with similarities chosen by the test. Returns the suggestion and the lengths of the pieces."""
    def run(similar: dict[str, float], kind="sfx", samples=48000):
        tags = list(sound_tags.SENTENCES[kind])
        # One axis per tag, and one more that takes up the rest of the length.
        sound = torch.zeros(len(tags) + 1, dtype=torch.float64)
        for tag, value in similar.items():
            sound[tags.index(tag)] = value
        sound[-1] = (1 - (sound**2).sum()).sqrt()
        lengths = []

        def process(text=None, audio=None, **_):
            if audio is not None:
                lengths.extend(len(piece) for piece in audio)
            return Inputs()

        listener = sound_tags.Listener.__new__(sound_tags.Listener)
        listener.device, listener.processor = "cpu", process
        listener.model = SimpleNamespace(
            get_text_features=lambda: SimpleNamespace(pooler_output=torch.eye(len(tags), len(tags) + 1, dtype=torch.float64)),
            get_audio_features=lambda: SimpleNamespace(pooler_output=sound.repeat(len(lengths), 1)),
            logit_scale_a=torch.tensor(20.0).log(),
        )
        return listener.suggest([np.zeros(samples, dtype=np.int16)], kind)[0], lengths

    return run


@pytest.mark.parametrize(("similar", "suggestion"), [
    pytest.param({"pop": 0.41}, "pop", id="clear"),
    pytest.param({"pop": 0.39}, None, id="too weak"),
    pytest.param({"pop": 0.6, "click": 0.59}, None, id="two tags fit"),
    pytest.param({"pop": 0.6, "click": 0.5}, "pop", id="clearly ahead"),
    pytest.param({"cartoon boing": 0.7}, None, id="never suggested"),
    pytest.param({"cartoon boing": 0.6, "pop": 0.59}, None, id="competes"),
    pytest.param({}, None, id="nothing fits"),
])
def test_only_a_sure_tag_is_suggested(judge, similar, suggestion):
    assert judge(similar)[0] == suggestion


@pytest.mark.parametrize(("kind", "seconds", "pieces"), [
    ("sfx", 0.00003, [1]), ("sfx", 10.5, [480000]), ("sfx", 65, [480000]),
    ("music", 9, [432000]), ("music", 25, [480000] * 2), ("music", 300, [480000] * 5),
])
def test_length_of_what_the_model_hears(judge, kind, seconds, pieces):
    assert judge({}, kind, max(round(seconds * sound_tags.SAMPLE_RATE), 1))[1] == pieces


@pytest.mark.parametrize("is_cached", [True, False])
def test_the_internet_is_only_used_for_the_first_download(monkeypatch, capsys, is_cached):
    """For a .bin model, transformers also asks a website to convert it, on every run, unless it is told not to."""
    loads = []

    def from_pretrained(*_, **options):
        is_local = options.get("local_files_only", False)
        may_convert = os.environ.get("DISABLE_SAFETENSORS_CONVERSION", "").lower() not in ("1", "true", "yes", "on")
        loads.append((is_local, may_convert))
        if is_local and not is_cached:
            raise OSError("not in the cache")
        return MagicMock()

    monkeypatch.delenv("DISABLE_SAFETENSORS_CONVERSION", raising=False)
    for name in ("ClapModel", "ClapProcessor"):
        monkeypatch.setattr(sound_tags, name, SimpleNamespace(from_pretrained=from_pretrained))
    sound_tags.Listener()
    assert loads == ([(True, False)] * 2 if is_cached else [(True, False)] + [(False, False)] * 2)
    assert ("downloading" in capsys.readouterr().out) != is_cached
