use super::*;

#[test]
fn the_digest_is_fnv_1a_64() {
    // the published test vectors of FNV-1a, 64 bits
    assert_eq!(digest(b""), 0xcbf2_9ce4_8422_2325);
    assert_eq!(digest(b"a"), 0xaf63_dc4c_8601_ec8c);
    assert_eq!(digest(b"foobar"), 0x8594_4171_f739_67e8);
}

#[test]
fn a_frame_that_repeats_the_last_one_is_no_change() {
    let mut panel = Panel::default();
    let first = panel
        .frame(2, 1, &[1, 2, 3, 4])
        .expect("the first frame is a change");
    assert_eq!((first.width, first.height), (2, 1));
    assert_eq!(first.digest, digest(&[1, 2, 3, 4]));
    assert_eq!(*first.pixels, [1, 2, 3, 4]);
    assert_eq!(panel.frame(2, 1, &[1, 2, 3, 4]), None);
    assert_eq!(panel.frame(2, 1, &[1, 2, 3, 4]), None);
    // a byte changes the picture, and the next frame is compared with it
    let second = panel
        .frame(2, 1, &[1, 2, 3, 5])
        .expect("a byte is a change");
    assert_eq!(second.digest, digest(&[1, 2, 3, 5]));
    assert_eq!(panel.frame(2, 1, &[1, 2, 3, 5]), None);
    // and so does the size, with the same bytes
    assert!(panel.frame(1, 2, &[1, 2, 3, 5]).is_some());
    // back to an earlier picture is a change too
    assert!(panel.frame(2, 1, &[1, 2, 3, 4]).is_some());
}

#[test]
fn the_first_frame_after_a_reset_is_a_change() {
    let mut panel = Panel::default();
    assert!(panel.frame(1, 1, &[7, 7]).is_some());
    assert_eq!(panel.frame(1, 1, &[7, 7]), None);
    panel.forget();
    let again = panel.frame(1, 1, &[7, 7]).expect("the boot's first frame");
    assert_eq!(again.digest, digest(&[7, 7]));
    assert_eq!(panel.frame(1, 1, &[7, 7]), None);
}
