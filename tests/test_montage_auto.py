"""Montage chunk 5: automatic pacing (cuts.auto_cuts) and retention (auto.build).

Kip's rules, Dec 3, 2026: every kill keeps a proper lead-in; kills about 9 s
apart or closer play as one piece unless the stretch between them is quiet;
cuts inside one clip are quicker than jumps between clips; strongest clip
first, next-strongest last; clips with no kills are left out; a long montage
is trimmed without ever losing the hook or the ending. All automatic.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from climp.montage import cuts as C
from climp.montage.auto import ClipInput, build, order_by_strength

FPS = 10


def curve(duration: float, loud=(), quiet=(), base=-35.0) -> list[float]:
    """A loudness curve: ``base`` dB, -20 dB inside ``loud`` spans, -60 inside ``quiet``."""
    out = []
    for i in range(int(duration * FPS)):
        t = i / FPS
        v = base
        if any(a <= t < b for a, b in loud):
            v = -20.0
        if any(a <= t < b for a, b in quiet):
            v = -60.0
        out.append(v)
    return out


def act(duration, loud=(), quiet=()):
    """Loud/quiet flags straight from spans (the percentile step is tested separately)."""
    n = int(duration * FPS)
    ts = [i / FPS for i in range(n)]
    return C.Activity(tuple(any(a <= t < b for a, b in loud) for t in ts),
                      tuple(any(a <= t < b for a, b in quiet) for t in ts), FPS)


def test_loud_and_quiet_are_relative_to_the_clip():
    a = C.activity_from_loudness(curve(60, loud=[(0, 20)], quiet=[(30, 60)]), FPS)
    assert a.loud[50] and not a.loud[250] and a.quiet[400] and not a.quiet[50]
    b = C.activity_from_loudness([v - 15 for v in curve(60, loud=[(0, 20)], quiet=[(30, 60)])], FPS)
    assert b.loud == a.loud and b.quiet == a.quiet       # a quieter recording, same calls


# --- pacing ---------------------------------------------------------------------


def test_a_late_kill_keeps_its_full_lead_in():
    cuts = C.auto_cuts([20.0, 45.0], 60.0)
    first, second = cuts.cuts
    assert second.start == pytest.approx(45.0 - C.BASE_LEAD_S)
    assert second.leads == (C.BASE_LEAD_S,)
    # quicker inside a clip: the earlier cut gets the short tail, the last the full one
    assert first.end == pytest.approx(20.0 + C.INNER_TAIL_S)
    assert second.end == pytest.approx(45.0 + C.TAIL_S)


def test_an_earlier_kill_never_eats_a_later_lead_in():
    # 3.5 s apart: the pads overlap, so they join, and the second kill's lead-in is inside
    cuts = C.auto_cuts([20.0, 23.5], 60.0)
    (only,) = cuts.cuts
    assert only.start <= 23.5 - C.BASE_LEAD_S
    assert only.kills == (20.0, 23.5)


def test_an_active_gap_inside_nine_seconds_joins():
    a = act(60, loud=[(10, 40)])
    cuts = C.auto_cuts([20.0, 28.0], 60.0, a)
    assert len(cuts.cuts) == 1
    assert "kept as one piece" in cuts.cuts[0].note


def test_a_quiet_gap_splits_even_inside_nine_seconds():
    a = act(60, loud=[(17, 21), (26, 29)], quiet=[(21, 26)])
    cuts = C.auto_cuts([20.0, 28.0], 60.0, a)
    assert len(cuts.cuts) == 2
    assert "split" in cuts.cuts[1].note
    assert cuts.cuts[1].start <= 28.0 - C.BASE_LEAD_S      # still a full lead-in


def test_kills_far_apart_never_join_without_audio():
    assert len(C.auto_cuts([10.0, 25.0], 60.0).cuts) == 2
    assert len(C.auto_cuts([10.0, 18.0], 60.0).cuts) == 1   # within 9 s, no signal: join


def test_a_kill_after_a_long_fight_gets_a_longer_lead_in():
    a = act(60, loud=[(26.5, 30.2)])
    (cut,) = C.auto_cuts([30.0], 60.0, a).cuts
    assert cut.leads[0] == pytest.approx(3.5, abs=0.15)
    assert "longer lead-in" in cut.note
    (cut,) = C.auto_cuts([30.0], 60.0, act(60, loud=[(5, 40)])).cuts
    assert cut.leads[0] == pytest.approx(C.MAX_LEAD_S)       # capped


def test_no_footage_from_the_respawn_screen():
    spans = [(10.0, 19.0)]
    (cut,) = C.auto_cuts([20.0], 60.0, blocked=spans).cuts
    assert cut.start >= 19.0                                 # lead-in clamped
    cuts = C.auto_cuts([8.0, 21.0], 60.0, blocked=spans).cuts
    assert cuts[0].end <= 10.0                               # tail stops before it
    cuts = C.auto_cuts([9.5, 12.0], 60.0, blocked=[(10.0, 11.0)]).cuts
    assert len(cuts) == 2                                    # never joined across it


def test_no_kills_keeps_nothing():
    cuts = C.auto_cuts([], 60.0)
    assert cuts.flagged and cuts.segments == () and cuts.duration == 0


def test_a_flat_loudness_curve_means_no_signal():
    assert C.activity_from_loudness([-30.0] * 600, FPS) is None
    assert C.activity_from_loudness(None, FPS) is None


# --- retention ------------------------------------------------------------------


def clip(name, kills, duration=60.0, **kw):
    return ClipInput(Path(name), tuple(kills), duration, **kw)


def test_no_kill_clips_are_left_out_and_say_why():
    m = build([clip("a", [10]), clip("b", []), clip("c", [], spectate_kills=2)])
    assert [c.path.name for c in m.clips] == ["a"]
    reasons = dict((p.name, why) for p, why in m.left_out)
    assert reasons["b"] == "left out: no kills found"
    assert "spectating" in reasons["c"]


def test_strongest_clip_first_next_strongest_last():
    m = build([clip("one", [10]), clip("triple", [10, 12, 14]), clip("two", [10, 20]),
               clip("one-b", [30]), clip("double", [10, 11])])
    names = [c.path.name for c in m.clips]
    assert names[0] == "triple"
    assert names[-1] == "double"                 # 2 kills within 10 s beats 2 kills 10 s apart
    assert m.clips[0].role == "hook" and m.clips[-1].role == "ending"
    assert names[1:-1] == ["one", "one-b", "two"]  # building up, weakest first


def test_order_keeps_ties_in_tick_order():
    assert order_by_strength([("a", (1, 1, 0)), ("b", (1, 1, 0))]) == ["a", "b"]


def test_trimming_never_drops_the_hook_or_the_ending():
    items = [clip("hook", [10, 12, 14, 16]), clip("end", [10, 12, 14])]
    items += [clip(f"mid{i}", [10, 40]) for i in range(8)]
    m = build(items, target_max=20)
    names = [c.path.name for c in m.clips]
    assert names[0] == "hook" and names[-1] == "end"
    assert m.clips[0].seconds > 0 and m.clips[-1].seconds > 0
    assert any("dropped" in t for t in m.trims)
    assert m.seconds <= 20 or names == ["hook", "end"]
    assert any("under 20 s" in why for _, why in m.left_out)


def test_trimming_goes_quiet_parts_then_tails_then_cuts():
    # clip a: kills 8 s apart with a 3 s lull between them. Normally one piece
    # (lull < QUIET_SPLIT_S); when trimming (>= QUIET_SPLIT_TIGHT_S) it splits.
    loud = tuple(curve(60, loud=[(0, 11), (15, 19), (40, 47)],
                       quiet=[(12, 15), (25, 40), (47, 60)]))
    items = [clip("a", [10, 18], loudness=loud), clip("b", [10, 12]), clip("c", [30])]
    full = build(items, target_max=100)
    assert not full.trims
    a_full = next(c for c in full.clips if c.path.name == "a")
    assert len(a_full.cuts.cuts) == 1
    quiet_only = build(items, target_max=full.seconds - 1.0)
    assert quiet_only.trims and quiet_only.trims[0].startswith("cut quiet stretches")
    a_trim = next(c for c in quiet_only.clips if c.path.name == "a")
    assert len(a_trim.cuts.cuts) == 2
    assert a_trim.cuts.cuts[1].leads == a_full.cuts.cuts[0].leads[1:]   # lead-in untouched
    tails = build(items, target_max=quiet_only.seconds - 0.2)
    assert [t.split(" ")[0] for t in tails.trims] == ["cut", "shortened"]
    # the montage's very last tail is never shortened
    last = tails.clips[-1].cuts.cuts[-1]
    assert last.end - last.kills[-1] == pytest.approx(C.TAIL_S)


def test_short_montage_says_so():
    m = build([clip("a", [10])])
    assert "short" in m.summary
