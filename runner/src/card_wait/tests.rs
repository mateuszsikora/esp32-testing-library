use super::*;

const ANSWER: u64 = 1_000_000;

fn wait() -> CardWait {
    CardWait {
        limit: LIMIT,
        ..CardWait::new(true)
    }
}

#[test]
fn a_stall_follows_a_poll_at_most_the_limit_after_the_last_of_its_wait() {
    let mut w = wait();
    assert!(!w.poll(1_000, ANSWER), "the wait's first poll");
    assert_eq!(w.take(), None);
    assert!(!w.poll(1_000 + LIMIT + 1, ANSWER), "work in between");
    assert_eq!(w.take(), None);
    assert!(w.poll(1_000 + 2 * LIMIT + 1, ANSWER));
    assert_eq!(w.take(), Some(ANSWER));
    assert_eq!(w.take(), None, "one stall per poll");
}

#[test]
fn another_wait_starts_over() {
    let mut w = wait();
    w.poll(1_000, ANSWER);
    assert!(!w.poll(1_100, 2 * ANSWER));
    assert!(w.poll(1_200, 2 * ANSWER));
}

#[test]
fn a_stall_is_no_time_between_two_polls() {
    let mut w = wait();
    w.poll(1_000, ANSWER);
    assert!(w.poll(2_000, ANSWER));
    w.take();
    w.stalled(500_000);
    assert!(!w.poll(502_000 + LIMIT + 1, ANSWER));
    assert!(w.poll(502_000 + 2 * LIMIT + 1, ANSWER));
    // one that did not move the clock is none
    w.stalled(0);
    let stats = Stalls {
        count: 1,
        cycles: 500_000,
    };
    assert_eq!(w.stats, stats);
}

#[test]
fn the_limit_is_the_run_loops_and_before_it_sets_one_nothing_is_close() {
    let mut w = CardWait::new(true);
    w.poll(1_000, ANSWER);
    assert!(!w.poll(1_001, ANSWER));
    // a CPU at a third of the bus clock
    w.set_limit(3 * LIMIT);
    w.poll(2_000, ANSWER);
    assert!(w.poll(2_000 + 3 * LIMIT, ANSWER));
}

#[test]
fn a_change_of_the_cpu_clock_ends_the_wait_and_the_stall_asked_for() {
    let mut w = CardWait::new(true);
    w.set_limit(6 * LIMIT);
    w.poll(1_000, ANSWER);
    assert!(w.poll(2_000, ANSWER));
    w.set_limit(6 * LIMIT);
    assert_eq!(w.take(), Some(ANSWER), "the same clock");
    // six times as fast in the middle of a slice: these are more than the limit apart
    assert!(w.poll(2_000 + 2 * LIMIT, ANSWER));
    w.set_limit(LIMIT);
    assert_eq!(w.take(), None);
    assert!(!w.poll(2_100 + 2 * LIMIT, ANSWER), "a wait's first poll");
    assert!(w.poll(2_200 + 2 * LIMIT, ANSWER));
}

#[test]
fn a_stall_asked_for_in_a_wait_that_is_over_does_not_come() {
    let mut w = wait();
    w.poll(1_000, ANSWER);
    assert!(w.poll(1_100, ANSWER));
    w.card_answers_at(Some(ANSWER));
    assert_eq!(w.take(), Some(ANSWER), "still under way");
    for over in [None, Some(2 * ANSWER)] {
        assert!(w.poll(1_200, ANSWER));
        w.card_answers_at(over);
        assert_eq!(w.take(), None);
    }
    // nor after the first poll of the next wait
    assert!(w.poll(1_300, ANSWER));
    assert!(!w.poll(1_400, 2 * ANSWER));
    assert_eq!(w.take(), None);
}

#[test]
fn a_reset_or_another_card_ends_the_wait() {
    let mut w = wait();
    w.poll(1_000, ANSWER);
    assert!(w.poll(1_100, ANSWER));
    w.forget();
    assert_eq!(w.take(), None);
    assert!(!w.poll(1_200, ANSWER), "a wait's first poll");
}

#[test]
fn without_the_option_no_poll_asks_for_a_stall() {
    let mut w = CardWait {
        limit: LIMIT,
        ..CardWait::default()
    };
    for now in [1_000, 1_100, 1_200] {
        assert!(!w.poll(now, ANSWER));
    }
    assert_eq!(w.take(), None);
}
