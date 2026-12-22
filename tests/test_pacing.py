from apps.plans.pacing import MAX_CHUNKS_PER_SESSION, cap_day, days_left, needed_per_day, todays_share

EXAM = "2026-01-12"  # study through Jan 10, revise Jan 11–12


def test_days_left_counts_through_the_last_study_day():
    assert days_left(EXAM, "2026-01-01") == 10
    assert days_left(EXAM, "2026-01-10") == 1
    assert days_left(EXAM, "2026-01-11") == 0


def test_even_spread_rounds_up():
    assert todays_share(30, 0, EXAM, "2026-01-01") == 3
    assert todays_share(31, 0, EXAM, "2026-01-01") == 4


def test_missed_days_spread_the_rest_over_days_left():
    # Covered nothing for 5 days: 30 chunks over the 5 remaining days
    assert todays_share(30, 0, EXAM, "2026-01-06") == 6


def test_done_and_capped():
    assert todays_share(30, 30, EXAM, "2026-01-05") == 0
    assert todays_share(500, 0, EXAM, "2026-01-01") == MAX_CHUNKS_PER_SESSION
    assert needed_per_day(500, 0, EXAM, "2026-01-01") == 50


def test_in_the_revision_buffer_behind_plans_still_catch_up():
    assert todays_share(5, 0, EXAM, "2026-01-11") == 5


def test_cap_day_is_the_day_before_the_exam():
    assert cap_day(EXAM) == "2026-01-11"
