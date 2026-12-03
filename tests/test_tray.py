"""Tray behaviour.

The tray is a view, so the things worth testing are what it says and the one
thing it writes. Rendering is pystray's problem, not ours.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from climp.db import CANDIDATE, DONE, FAILED, READY, UPLOADING, Db
from climp.tray import (
    ANIMATION_PERIOD_SECONDS,
    FRAME_COUNT,
    RED,
    REFRESH_SECONDS,
    Tray,
    _frames,
    _icon_image,
)

CLIP = r"C:\clips\Marvel Rivals\clip.mp4"


@pytest.fixture
def db(tmp_path: Path) -> Db:
    d = Db(tmp_path / "clips.db")
    d.init_schema()
    return d


@pytest.fixture
def tray(db: Db) -> Tray:
    return Tray(db, threading.Event(), quota_provider=lambda: {"free": 13 * 1024**3, "limit": 15 * 1024**3})


def ready_clip(db: Db, path: str = CLIP) -> int:
    db.insert_candidate(path)
    clip = [c for c in db.by_state(CANDIDATE) if str(c.path) == path][0]
    db.mark_ready(clip.id)
    return clip.id


# --- what it says ---------------------------------------------------------


def test_idle_summary(tray: Tray):
    tray.refresh()
    assert "idle" in tray._summary()


def test_failures_take_priority_in_the_summary(db: Db, tray: Tray):
    """A failure is the only state needing action, so it must not be buried."""
    clip_id = ready_clip(db)
    db.claim_ready()
    db.mark_failed(clip_id, "Google Drive is full")
    ready_clip(db, r"C:\clips\G\other.mp4")
    tray.refresh()

    assert "failed" in tray._summary()


def test_quota_is_expressed_in_clips_not_just_bytes(tray: Tray):
    tray.refresh()
    text = tray._quota_text()
    assert "GB free" in text
    assert "clips" in text, "bytes alone do not answer 'how many more can I record'"


def test_quota_handles_an_account_with_no_stated_limit(db: Db):
    t = Tray(db, threading.Event(), quota_provider=lambda: {"free": None, "limit": None})
    t.refresh()
    assert "no stated limit" in t._quota_text()


def test_a_broken_quota_provider_does_not_break_the_tray(db: Db):
    def boom():
        raise RuntimeError("network down")

    t = Tray(db, threading.Event(), quota_provider=boom)
    t.refresh()  # must not raise
    assert "checking" in t._quota_text()


# --- the icon colour ------------------------------------------------------


def test_counts_track_the_queue(db: Db, tray: Tray):
    tray.refresh()
    assert tray._counts[DONE] == 0

    db.insert_candidate(CLIP)
    tray.refresh()
    assert tray._counts[CANDIDATE] == 1

    clip_id = db.by_state(CANDIDATE)[0].id
    db.mark_ready(clip_id)
    db.claim_ready()
    db.mark_failed(clip_id, "nope")
    tray.refresh()
    assert tray._counts[FAILED] == 1


# --- the icon -------------------------------------------------------------


def centre(img):
    return img.getpixel((32, 32))


def test_idle_icon_is_a_solid_red_circle(tray: Tray):
    img = _icon_image(1.0)
    assert centre(img)[:3] == RED
    # A corner stays transparent, so it is a circle rather than a square.
    assert img.getpixel((1, 1))[3] == 0


def test_brightness_zero_is_black_not_transparent():
    px = centre(_icon_image(0.0))
    assert px[:3] == (0, 0, 0)
    assert px[3] == 255, "fading to transparent would make the icon vanish, not darken"


def test_the_pulse_runs_red_to_black_to_red():
    frames = _frames()
    px = [centre(f)[0] for f in frames]

    assert px[0] == 255, "starts at full red"
    assert px[len(px) // 2] == 0, "reaches black halfway"
    assert px[-1] < 255 and px[-1] > 200, "on its way back to red as it loops"


def test_the_fade_has_no_sudden_jumps():
    """A visible step would read as a flicker rather than a fade."""
    px = [centre(f)[0] for f in _frames()]
    steps = [abs(px[i] - px[i - 1]) for i in range(len(px))]  # includes the wrap
    assert max(steps) < 40, f"largest single-frame change was {max(steps)} of 255"


def test_the_loop_joins_up_smoothly():
    """The wrap from last frame to first must be no harsher than any other step."""
    px = [centre(f)[0] for f in _frames()]
    wrap = abs(px[0] - px[-1])
    typical = max(abs(px[i] - px[i - 1]) for i in range(1, len(px)))
    assert wrap <= typical, "the loop point would be visible as a jolt"


def test_animation_period_matches_the_existing_refresh_cadence():
    """The only timing the icon previously had; kept so the change is visual only."""
    assert ANIMATION_PERIOD_SECONDS == REFRESH_SECONDS
    assert FRAME_COUNT >= 20, "too few frames to read as a fade"


# --- when it animates -----------------------------------------------------


def test_idle_does_not_animate(db: Db, tray: Tray):
    tray.refresh()
    assert tray._animating is False


def test_work_in_the_queue_animates(db: Db, tray: Tray):
    db.insert_candidate(CLIP)
    tray.refresh()
    assert tray._animating is True


def test_animation_stops_when_the_work_finishes(db: Db, tray: Tray):
    db.insert_candidate(CLIP)
    tray.refresh()
    assert tray._animating is True

    clip_id = db.by_state(CANDIDATE)[0].id
    db.mark_ready(clip_id)
    db.claim_ready()
    db.mark_done(clip_id, "fileid", "link")
    tray.refresh()

    assert tray._animating is False
    assert centre(tray.current_image)[:3] == RED, "must settle on solid red, not mid-fade"


def test_a_finished_queue_with_failures_does_not_animate(db: Db, tray: Tray):
    """Failed is terminal -- nothing is running, so nothing should pulse."""
    db.insert_candidate(CLIP)
    clip_id = db.by_state(CANDIDATE)[0].id
    db.mark_ready(clip_id)
    db.claim_ready()
    db.mark_failed(clip_id, "nope")
    tray.refresh()

    assert tray._animating is False


# --- the one thing it writes ---------------------------------------------


def test_retry_resets_a_failed_row_to_candidate(db: Db, tray: Tray):
    """D4. The tray's only write."""
    clip_id = ready_clip(db)
    db.claim_ready()
    db.save_session_uri(clip_id, "https://upload/session/abc")
    db.mark_failed(clip_id, "connection died")

    tray._make_retry(clip_id)()

    clip = db.get(clip_id)
    assert clip.state == CANDIDATE
    assert clip.attempts == 0
    assert clip.session_uri == "https://upload/session/abc", "a retry should resume, not restart"


def test_retry_menu_lists_failures_with_their_error(db: Db, tray: Tray):
    clip_id = ready_clip(db)
    db.claim_ready()
    db.mark_failed(clip_id, "Google Drive is full - free up space, then press Retry")
    tray.refresh()

    labels = [item.text for item in tray._failure_items()]
    assert len(labels) == 1
    assert "full" in labels[0]


def test_tray_never_writes_anything_but_a_retry(db: Db, tray: Tray):
    """Guards the blueprint's rule that the tray stays dumb."""
    db.insert_candidate(CLIP)
    before = db.counts_by_state()
    for _ in range(3):
        tray.refresh()
    assert db.counts_by_state() == before


# --- auth prompt, D13 -----------------------------------------------------


def test_auth_message_surfaces_and_flags_attention(db: Db, tray: Tray):
    tray.auth_needed("refresh failed; sign in required")
    assert tray._auth_message
    assert "Not signed in" in tray._summary()


def test_not_signed_in_takes_priority_over_the_queue(db: Db, tray: Tray):
    """Clips piling up with no explanation looks exactly like it working."""
    db.insert_candidate(CLIP)
    tray.refresh()
    assert "in progress" in tray._summary()

    tray.auth_needed("token expired")
    assert "Not signed in" in tray._summary(), "the real problem must not be buried"


class FakeAuth:
    def __init__(self, problem=None, succeeds=True):
        self.auth_problem = problem
        self.succeeds = succeeds
        self.attempts = 0

    def sign_in(self):
        self.attempts += 1
        if self.succeeds:
            self.auth_problem = None
        return self.succeeds


def test_a_signin_problem_from_the_app_reaches_the_menu(db: Db):
    auth = FakeAuth(problem="The Google client secret is missing from C:/x/client_secret.json")
    t = Tray(db, threading.Event(), auth=auth)
    t.refresh()

    labels = " ".join(i.text for i in t._menu() if getattr(i, "text", None))
    assert "client secret is missing" in labels, "the actual cause, not a generic message"
    assert "Sign in to Google" in labels, "and a way to act on it"


def test_no_signin_item_when_there_is_nothing_wrong(db: Db):
    t = Tray(db, threading.Event(), auth=FakeAuth(problem=None))
    t.refresh()
    labels = " ".join(i.text for i in t._menu() if getattr(i, "text", None))
    assert "Sign in to Google" not in labels


def test_signing_in_from_the_menu_clears_the_problem(db: Db):
    auth = FakeAuth(problem="token expired", succeeds=True)
    t = Tray(db, threading.Event(), auth=auth)
    t.auth_needed("token expired")

    t._sign_in_blocking()

    assert auth.attempts == 1
    assert t._auth_problem() is None


def test_a_failed_signin_leaves_the_problem_visible(db: Db):
    auth = FakeAuth(problem="token expired", succeeds=False)
    t = Tray(db, threading.Event(), auth=auth)

    t._sign_in_blocking()  # must not raise

    assert t._auth_problem() == "token expired"


# --- quit -----------------------------------------------------------------


def test_quit_sets_the_stop_event(db: Db):
    stop = threading.Event()
    t = Tray(db, stop)
    t._quit()
    assert stop.is_set(), "quit must stop every other loop, not just the icon"


# --- the animation must not run when nothing can progress ----------------


def test_no_pulse_while_uploads_are_paused(db: Db):
    """A pulsing icon implies work is happening. Paused work is not happening,
    and animating regardless cost a tray-icon update 10x a second forever."""
    t = Tray(db, threading.Event(), deferring_provider=lambda: True)
    db.insert_candidate(CLIP)
    t.refresh()

    assert t._counts[CANDIDATE] == 1, "there is queued work"
    assert t._animating is False, "but it cannot progress, so it must not pulse"


def test_no_pulse_while_not_signed_in(db: Db):
    t = Tray(db, threading.Event())
    db.insert_candidate(CLIP)
    t.auth_needed("token expired")
    t.refresh()

    assert t._animating is False


def test_pulse_resumes_once_the_pause_lifts(db: Db):
    paused = {"now": True}
    t = Tray(db, threading.Event(), deferring_provider=lambda: paused["now"])
    db.insert_candidate(CLIP)

    t.refresh()
    assert t._animating is False

    paused["now"] = False
    t.refresh()
    assert t._animating is True


def test_the_menu_is_not_rebuilt_when_nothing_changed(db: Db):
    """Rebuilding queries failures, retention and the clips folder."""
    t = Tray(db, threading.Event())
    t.refresh()
    first = t._menu_signature()
    t.refresh()
    assert t._menu_signature() == first

    db.insert_candidate(CLIP)
    t.refresh()
    assert t._menu_signature() != first, "a real change must still rebuild it"


# --- montage ------------------------------------------------------------------


def menu_texts(tray: Tray) -> list[str]:
    return [item.text for item in tray._menu().items if item is not pystray_separator()]


def pystray_separator():
    import pystray

    return pystray.Menu.SEPARATOR


def test_make_a_montage_is_in_the_menu(tray: Tray):
    assert "Make a montage..." in menu_texts(tray)


def test_the_montage_item_opens_one_window_only(db: Db, tmp_path: Path):
    opened, release = [], threading.Event()

    def window(controller, root):
        opened.append(root)
        release.wait(5)

    source = type("Src", (), {"clips_root": tmp_path, "exists": lambda self: True,
                              "clip_count": lambda self: 0})()
    t = Tray(db, threading.Event(), source=source, montage_window=window)
    t._open_montage()
    t._open_montage()
    for _ in range(100):
        if opened:
            break
        import time

        time.sleep(0.01)
    assert opened == [tmp_path]
    assert t._montage.raise_requested.is_set()
    release.set()


class FakeJob:
    def __init__(self, state="rendering", done=2, total=7):
        self.state, self.done_pieces, self.total_pieces = state, done, total


def test_the_tray_shows_render_progress(db: Db, tray: Tray):
    assert not any(t.startswith("Montage:") for t in menu_texts(tray))
    tray._montage.job = FakeJob()
    assert "Montage: rendering 2/7" in menu_texts(tray)


def test_render_progress_rebuilds_the_menu(db: Db, tray: Tray):
    tray._montage.job = FakeJob(done=1)
    first = tray._menu_signature()
    tray._montage.job = FakeJob(done=2)
    assert tray._menu_signature() != first


# --- montage chunk 4: final file, Drive upload, montages folder -----------------------


class FinishedJob:
    def __init__(self, upload_state=None, error=None):
        self.state, self.done_pieces, self.total_pieces = "done", 3, 3
        self.result = Path("AppData", "Local", "climp", "montages", "Montage 2026-12-03 0150.mp4")
        self.upload_state, self.upload_error = upload_state, error
        self.upload_done = self.upload_total = 0


class FakeIcon:
    def __init__(self):
        self.notes = []

    def notify(self, message, title):
        self.notes.append((title, message))

    def update_menu(self):
        pass


def finisher_tray(db: Db, opened: list) -> Tray:
    from climp.montage.finish import MontageFinisher
    from climp.montage.picker import MontageController

    fin = MontageFinisher(opener=opened.append)
    return Tray(db, threading.Event(), montage=MontageController(finisher=fin))


def test_open_montages_folder_is_in_the_menu_and_selects_the_file(db: Db, tmp_path: Path):
    opened = []
    t = finisher_tray(db, opened)
    t._montage.finisher.out_dir = tmp_path
    assert "Open montages folder" in menu_texts(t)
    t._open_montages()
    assert opened == [tmp_path]
    job = FinishedJob()
    job.result = tmp_path / "Montage 2026-12-03 0150.mp4"
    job.result.write_bytes(b"x")
    t._montage.job = job
    t._open_montages()
    assert opened[-1] == job.result


def test_the_tray_names_the_final_path_and_the_upload(db: Db):
    t = finisher_tray(db, [])
    t.icon = FakeIcon()
    job = FinishedJob(upload_state="uploading")
    t._montage.job = job
    t._montage_finished(job)
    title, message = t.icon.notes[-1]
    assert "Montage ready: " in message and "Montage 2026-12-03 0150.mp4" in message
    assert "Uploading it to Drive" in message
    assert "Montage: uploading to Drive 0%" in menu_texts(t)

    job.upload_state = "uploaded"
    t._montage_uploaded(job)
    assert t.icon.notes[-1] == ("Montage uploaded", "Montage 2026-12-03 0150.mp4 is in your Drive folder.")
    assert "Montage: done, in Drive" in menu_texts(t)
    assert "Retry montage upload" not in menu_texts(t)


def test_a_failed_montage_upload_offers_a_retry(db: Db):
    t = finisher_tray(db, [])
    t.icon = FakeIcon()
    job = FinishedJob(upload_state="failed", error="not signed in to Google")
    t._montage.job = job
    t._montage_uploaded(job)
    assert "not signed in to Google" in t.icon.notes[-1][1]
    assert "Retry montage upload" in menu_texts(t)
    assert "Montage: done, Drive upload failed" in menu_texts(t)
