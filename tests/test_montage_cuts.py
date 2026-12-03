"""Montage cut list: pure maths, no ffmpeg."""

import pytest

from climp.montage.cuts import NO_KILL_TAIL_S, CutList, Segment, cut_list


def test_single_kill_uses_defaults():
    cl = cut_list([30.0], 90.0)
    assert cl == CutList((Segment(28.0, 31.0),), False)
    assert cl.duration == 3.0


def test_segments_unpack_as_start_end():
    (start, end), = cut_list([10], 60).segments
    assert (start, end) == (8.0, 11.0)


def test_overlapping_kills_merge_into_one_cut():
    cl = cut_list([20.0, 21.5, 23.0], 90.0)
    assert cl.segments == (Segment(18.0, 24.0),)


def test_close_but_not_overlapping_kills_merge():
    # 31.0 -> 31.4 is a 0.4 s gap: under MERGE_GAP_S, so one cut.
    assert cut_list([30.0, 33.4], 90.0).segments == (Segment(28.0, 34.4),)


def test_far_apart_kills_stay_separate_and_ordered():
    cl = cut_list([70.0, 10.0], 90.0)
    assert cl.segments == (Segment(8.0, 11.0), Segment(68.0, 71.0))
    assert cl.duration == 6.0


def test_clamped_to_clip_edges():
    cl = cut_list([0.5, 89.8], 90.0)
    assert cl.segments == (Segment(0.0, 1.5), Segment(87.8, 90.0))


def test_no_kills_keeps_last_five_seconds_and_flags():
    cl = cut_list([], 90.0)
    assert cl.flagged
    assert cl.segments == (Segment(90.0 - NO_KILL_TAIL_S, 90.0),)


def test_short_clip_without_kills_keeps_all_of_it():
    assert cut_list([], 3.2).segments == (Segment(0.0, 3.2),)


def test_kills_outside_the_clip_are_ignored():
    cl = cut_list([-1.0, 120.0], 90.0)
    assert cl.flagged


def test_duplicates_collapse():
    assert cut_list([40.0, 40.0], 90.0).segments == (Segment(38.0, 41.0),)


def test_custom_slider_values():
    assert cut_list([50.0], 90.0, before=4.0, after=0.5).segments == (Segment(46.0, 50.5),)


def test_bad_inputs():
    with pytest.raises(ValueError):
        cut_list([1.0], 10.0, before=-1)
    assert cut_list([1.0], 0.0) == CutList((), True)


def test_rounding_is_stable():
    seg, = cut_list([1 / 3], 10.0).segments
    assert seg == Segment(0.0, 1.333)
