"""The local recogniser: it reads a picture however it is handed over, it gives the framework
options the framework can read, and a recognition that fails is said out loud once.

Pictures here are drawn in memory: nothing captures the screen."""
from __future__ import annotations

import io
import logging

import pytest

from backend.vision import ocr_adapter

WORDS = ["Build", "step", "7", "ready"]


def picture():
    """The words, black on white, as PNG bytes."""
    pil = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    image = pil.new("RGB", (640, 120), "white")
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 44)
    except OSError:
        pytest.skip("this machine does not have the font the picture is drawn in")
    ImageDraw.Draw(image).text((20, 30), " ".join(WORDS), fill="black", font=font)
    held = io.BytesIO()
    image.save(held, "PNG")
    return held.getvalue()


@pytest.fixture
def framework():
    if not ocr_adapter._load_vision_framework():
        pytest.skip("the Vision framework is not on this machine")


@pytest.fixture(autouse=True)
def nothing_reported_yet(monkeypatch):
    monkeypatch.setattr(ocr_adapter, "_reported", set())


# ------------------------------------------------------------------ it reads
def test_the_words_in_an_encoded_picture_are_read(framework, caplog):
    with caplog.at_level(logging.DEBUG, logger=ocr_adapter.logger.name):
        assert ocr_adapter.recognize_image_bytes(picture()).split() == WORDS
    assert not caplog.records                                        # and nothing failed on the way


def test_the_words_in_a_picture_on_disk_are_read(framework, tmp_path):
    path = tmp_path / "frame.png"
    path.write_bytes(picture())
    assert ocr_adapter.recognize_text(str(path)).split() == WORDS
    assert ocr_adapter.recognize_text(str(tmp_path / "not-there.png")) == ""


# ------------------------------------------------------------------ what the framework is handed
class Handler:
    """A stand-in request handler: it keeps what it was given, and fails if told to."""
    given = []
    fails = None

    @classmethod
    def alloc(cls):
        return cls()

    def initWithCGImage_options_(self, image, options):
        Handler.given.append(options)
        return self

    def performRequests_error_(self, requests, error):
        if Handler.fails is not None:
            raise Handler.fails


class Request:
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def setRecognitionLevel_(self, level):
        pass

    def setUsesLanguageCorrection_(self, on):
        pass

    def results(self):
        return []


@pytest.fixture
def stand_in(monkeypatch):
    """The adapter on stand-ins for the framework's classes: the same on any machine."""
    monkeypatch.setattr(Handler, "given", [])
    monkeypatch.setattr(Handler, "fails", None)
    monkeypatch.setattr(ocr_adapter, "_VISION_AVAILABLE", True)
    monkeypatch.setattr(ocr_adapter, "_vision_modules", {
        **ocr_adapter._vision_modules, "VNImageRequestHandler": Handler, "VNRecognizeTextRequest": Request,
        "VNRequestTextRecognitionLevelFast": 1, "VNRequestTextRecognitionLevelAccurate": 0,
        "NSDictionary": ocr_adapter._vision_modules.get("NSDictionary", FrameworkDictionary)})
    return Handler


class FrameworkDictionary:
    """Where Foundation is not installed: something that is not a Python dict."""
    @classmethod
    def dictionary(cls):
        return cls()

    def __len__(self):
        return 0


def test_the_handler_is_given_the_frameworks_own_empty_options_never_a_python_dict(stand_in):
    """A Python dict handed over as the options makes every request raise "key does not exist"
    on macOS 27.3.1 with PyObjC 12.2.1 (measured 2026-12-28): the recogniser read nothing."""
    assert ocr_adapter.recognize_cgimage(object()) == ""             # the stand-in recognises nothing
    (options,) = stand_in.given
    assert not isinstance(options, dict) and len(options) == 0
    assert type(options).__name__ != "dict" and options is not None  # the header's argument is not optional


# ------------------------------------------------------------------ a failure is said
def test_a_recognition_that_raises_gives_no_text_and_is_a_warning_the_first_time_only(stand_in, caplog):
    stand_in.fails = ValueError("NSInvalidArgumentException - key does not exist")
    with caplog.at_level(logging.DEBUG, logger=ocr_adapter.logger.name):
        assert [ocr_adapter.recognize_cgimage(object()) for _ in range(3)] == ["", "", ""]
    levels = [record.levelno for record in caplog.records]
    assert levels == [logging.WARNING, logging.DEBUG, logging.DEBUG]
    assert "ValueError" in caplog.records[0].getMessage() and "key does not exist" in caplog.records[0].getMessage()


def test_another_kind_of_failure_is_its_own_warning(stand_in, caplog):
    with caplog.at_level(logging.WARNING, logger=ocr_adapter.logger.name):
        stand_in.fails = ValueError("one")
        ocr_adapter.recognize_cgimage(object())
        stand_in.fails = RuntimeError("another")
        ocr_adapter.recognize_cgimage(object())
        ocr_adapter.recognize_cgimage(object())
    assert [type_name for type_name in ("ValueError", "RuntimeError")
            if sum(type_name in record.getMessage() for record in caplog.records) == 1] == ["ValueError", "RuntimeError"]
    assert len(caplog.records) == 2


def test_with_no_framework_nothing_is_read_and_nothing_is_said(monkeypatch, caplog):
    monkeypatch.setattr(ocr_adapter, "_VISION_AVAILABLE", False)
    with caplog.at_level(logging.DEBUG, logger=ocr_adapter.logger.name):
        assert ocr_adapter.recognize_image_bytes(b"\x89PNG") == "" and ocr_adapter.recognize_cgimage(object()) == ""
    assert not caplog.records


def test_every_name_the_recogniser_uses_is_loaded_by_name(framework):
    for names in ocr_adapter._NAMES.values():
        for name in names:
            assert ocr_adapter._vision_modules[name] is not None


def _raises(*args):
    raise ValueError("this step failed")


@pytest.mark.parametrize("broken, read", [
    ("CGImageSourceCreateWithURL", lambda path: ocr_adapter.recognize_text(path)),
    ("CGImageSourceCreateWithData", lambda path: ocr_adapter.recognize_image_bytes(b"\x89PNG")),
    ("CGImageSourceCreateImageAtIndex", lambda path: ocr_adapter.recognize_image_bytes(b"\x89PNG")),
])
def test_a_step_before_recognition_that_raises_is_said_the_same_way(stand_in, monkeypatch, caplog, tmp_path, broken, read):
    class Anything:
        fileURLWithPath_ = dataWithBytes_length_ = staticmethod(lambda *args: object())
    steps = {"NSURL": Anything, "NSData": Anything, "CGImageSourceCreateWithURL": lambda *a: object(),
             "CGImageSourceCreateWithData": lambda *a: object(), "CGImageSourceCreateImageAtIndex": lambda *a: object()}
    monkeypatch.setattr(ocr_adapter, "_vision_modules", {**ocr_adapter._vision_modules, **steps, broken: _raises})
    path = tmp_path / "frame.png"
    path.write_bytes(b"\x89PNG")
    with caplog.at_level(logging.DEBUG, logger=ocr_adapter.logger.name):
        assert [read(str(path)), read(str(path))] == ["", ""]
    assert [record.levelno for record in caplog.records] == [logging.WARNING, logging.DEBUG]


def test_the_same_kind_of_error_at_another_step_is_its_own_warning(stand_in, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=ocr_adapter.logger.name):
        stand_in.fails = ValueError("in recognition")
        ocr_adapter.recognize_cgimage(object())
        monkeypatch.setattr(ocr_adapter, "_vision_modules", {**ocr_adapter._vision_modules,
                                                             "CGImageSourceCreateImageAtIndex": _raises})
        ocr_adapter._recognize_source(object())
    assert len(caplog.records) == 2 and caplog.records[0].getMessage() != caplog.records[1].getMessage()


@pytest.mark.parametrize("names", [{"no_such_framework_for_this_test": ("Anything",)}, {"logging": ("NoSuchName",)}])
def test_a_framework_or_a_name_that_is_missing_means_no_recogniser_not_an_error(monkeypatch, names):
    monkeypatch.setattr(ocr_adapter, "_VISION_AVAILABLE", None)
    monkeypatch.setattr(ocr_adapter, "_vision_modules", {})
    monkeypatch.setattr(ocr_adapter, "_NAMES", names)
    assert ocr_adapter._load_vision_framework() is False and ocr_adapter._load_vision_framework() is False
    assert ocr_adapter.recognize_image_bytes(b"\x89PNG") == ""
