//! Deletions that can be taken back. One deletion is one Undo, however many requests and files it took, and also if it
//! was stopped half way. All of it lives in memory only.

use crate::files::Name;
use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

const MAX_KEPT: usize = 16;
/// Of all of them together. Enough for some 230,000 files
const MAX_BYTES: usize = 8 << 20;
/// For one question to the file helper
const PORTION: usize = 100 * 1024;
/// How long an Undo waits for the end of its own deletion, or of an earlier Undo
pub const WAIT: Duration = Duration::from_secs(20);

/// How something is called now, how it was called before (empty: the same), and its number on the disk, so that nothing
/// else that has got this name in the meantime is taken for it (empty: nobody knows it)
pub type Thing = [Name; 3];

/// Things that were moved from one folder into another. `names` has all of each `Thing`, with a zero byte behind it
#[derive(Debug, Clone, PartialEq)]
struct Group {
    share: String,
    now: Name,
    before: Name,
    names: Vec<u8>,
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Moves(Vec<Group>);

pub struct Portion {
    pub share: String,
    /// The folder where they are now, and the one where they were
    pub now: Name,
    pub before: Name,
    pub names: Vec<Thing>,
}

fn split(path: &[u8]) -> (&[u8], &[u8]) {
    match path.iter().rposition(|b| *b == b'/') {
        Some(i) => (&path[..i], &path[i + 1..]),
        None => (b"", path),
    }
}

impl Moves {
    pub fn push(&mut self, share: &str, now: &[u8], before: &[u8], ino: &[u8]) {
        let ((now, here), (before, there)) = (split(now), split(before));
        if self.0.last().is_none_or(|g| g.share != share || g.now != now || g.before != before) {
            self.0.push(Group { share: share.into(), now: now.into(), before: before.into(), names: vec![] });
        }
        if let Some(g) = self.0.last_mut() {
            for n in [here, if here == there { b"" } else { there }, ino] {
                g.names.extend(n);
                g.names.push(0);
            }
        }
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    fn bytes(&self) -> usize {
        self.0.iter().map(|g| g.names.len() + g.now.len() + g.before.len() + 100).sum()
    }

    /// The last ones first
    pub fn portions(&self) -> impl Iterator<Item = Portion> + '_ {
        self.0.iter().rev().flat_map(|g| {
            let mut rest = g.names.split(|b| *b == 0).map(<[u8]>::to_vec);
            // `split` also gives what is behind the last zero byte, which is nothing
            let mut left = g.names.iter().filter(|b| **b == 0).count() / 3;
            std::iter::from_fn(move || {
                let (mut names, mut size) = (vec![], 0);
                while size < PORTION && left > 0 {
                    let one = [rest.next()?, rest.next()?, rest.next()?];
                    left -= 1;
                    size += one.iter().map(|n| n.len() + 2).sum::<usize>();
                    names.push(one);
                }
                (!names.is_empty()).then(|| Portion { share: g.share.clone(), now: g.now.clone(), before: g.before.clone(), names })
            })
        })
    }
}

struct Deletion {
    id: String,
    moves: Moves,
    /// There were too many. Half of them back would be worse than nothing
    lost: bool,
}

#[derive(Default)]
pub struct Undo {
    list: Mutex<VecDeque<Deletion>>,
    running: Arc<Mutex<Vec<String>>>,
    /// The last ones of which everything is back
    back: Mutex<VecDeque<String>>,
}

/// What somebody hears who wants to take a deletion back
#[derive(Debug)]
pub enum Again {
    Yours(Running),
    /// An Undo that was asked for before has brought everything back
    Back,
    /// It is still going on, or an Undo of it is
    Busy,
    Late,
}

/// A deletion, or an Undo of it, that is not over yet
#[derive(Debug)]
pub struct Running(Arc<Mutex<Vec<String>>>, pub String);

impl Drop for Running {
    fn drop(&mut self) {
        let mut r = lock(&self.0);
        if let Some(i) = r.iter().position(|id| *id == self.1) {
            r.swap_remove(i);
        }
    }
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl Undo {
    pub fn start(&self, id: String) -> Running {
        lock(&self.running).push(id.clone());
        Running(self.running.clone(), id)
    }

    /// Adds to a deletion. Returns whether there is something to undo.
    pub fn add(&self, id: &str, mut moves: Moves) -> bool {
        let mut q = lock(&self.list);
        let mut d = match q.iter().position(|d| d.id == id).and_then(|i| q.remove(i)) {
            Some(d) => d,
            None if moves.is_empty() => return false,
            None => Deletion { id: id.into(), moves: Moves::default(), lost: false },
        };
        d.moves.0.append(&mut moves.0);
        d.lost |= d.moves.bytes() > MAX_BYTES;
        if d.lost {
            d.moves = Moves::default();
        }
        let yes = !d.moves.is_empty();
        q.push_back(d);
        // The oldest ones make room
        while q.len() > 1 && (q.len() > MAX_KEPT || q.iter().map(|d| d.moves.bytes()).sum::<usize>() > MAX_BYTES) {
            q.pop_front();
        }
        yes
    }

    /// Whether this can be undone. Somebody who has just pressed Cancel has to wait until the deletion has really stopped, and who
    /// has lost the connection to an Undo, until that one is over
    pub fn again(&self, id: &str, wait: Duration) -> Again {
        let end = Instant::now() + wait;
        let on = loop {
            let mut r = lock(&self.running);
            if !r.iter().any(|r| r == id) {
                r.push(id.into());
                break Running(self.running.clone(), id.into());
            }
            drop(r);
            if Instant::now() > end {
                return Again::Busy;
            }
            std::thread::sleep(Duration::from_millis(50));
        };
        if lock(&self.list).iter().any(|d| d.id == id && !d.moves.is_empty()) {
            Again::Yours(on)
        } else if lock(&self.back).iter().any(|b| b == id) {
            Again::Back
        } else {
            Again::Late
        }
    }

    /// Everything of this deletion is where it was
    pub fn all_back(&self, id: &str) {
        let mut b = lock(&self.back);
        b.push_back(id.into());
        if b.len() > MAX_KEPT {
            b.pop_front();
        }
    }

    pub fn take(&self, id: &str) -> Moves {
        let mut q = lock(&self.list);
        q.iter().position(|d| d.id == id).and_then(|i| q.remove(i)).map_or(Moves::default(), |d| d.moves)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn can(u: &Undo, id: &str) -> bool {
        matches!(u.again(id, WAIT), Again::Yours(_))
    }

    fn moves(n: usize) -> Moves {
        let mut m = Moves::default();
        (0..n).for_each(|i| m.push("A", format!("Recycle bin/x/{i} name").as_bytes(), format!("x/{i} name").as_bytes(), b"1234567"));
        m
    }

    #[test]
    fn keeps_every_name() {
        let mut m = Moves::default();
        m.push("A", b"Recycle bin/a (2)", b"a", b"7");
        m.push("A", b"Recycle bin/\xff\n", b"\xff\n", b"");
        m.push("A", b"Recycle bin/x/b", b"x/b", b"");
        m.push("B", b"Recycle bin/x/b", b"x/b", b"8");
        let all: Vec<_> = m.portions().map(|p| (p.share, p.now, p.before, p.names)).collect();
        assert_eq!(all[0], ("B".into(), b"Recycle bin/x".to_vec(), b"x".to_vec(), vec![[b"b".to_vec(), vec![], b"8".to_vec()]]));
        assert_eq!((all.len(), &all[1].0[..]), (3, "A"));
        assert_eq!(all[2].3, [[b"a (2)".to_vec(), b"a".to_vec(), b"7".to_vec()], [b"\xff\n".to_vec(), vec![], vec![]]]);
        assert_eq!((&all[2].1[..], &all[2].2[..]), (&b"Recycle bin"[..], &b""[..]));
    }

    #[test]
    fn one_deletion_is_one_undo() {
        let u = Undo::default();
        // 100,000 files in portions of 1000, as the page sends them
        for _ in 0..100 {
            assert!(u.add("one", moves(1000)));
        }
        assert!(!u.add("nothing", Moves::default()) && !can(&u, "nothing"));
        assert!(can(&u, "one"));
        let m = u.take("one");
        assert!(m.portions().all(|p| p.names.len() < 10_000));
        assert_eq!(m.portions().map(|p| p.names.len()).sum::<usize>(), 100_000);
        assert!(!can(&u, "one") && u.take("one").is_empty(), "only once");
        for i in 0..20 {
            u.add(&i.to_string(), moves(1));
        }
        assert!(!can(&u, "3") && can(&u, "4") && can(&u, "19"));
    }

    #[test]
    fn all_or_nothing() {
        let u = Undo::default();
        u.add("old", moves(10));
        let mut yes = true;
        for _ in 0..100 {
            yes = u.add("huge", moves(10_000));
        }
        assert!(!yes && !can(&u, "huge"), "too much for the memory");
        assert!(!u.add("huge", moves(1)), "and the end of it alone is not an Undo");
        assert!(u.add("new", moves(1)));
    }

    #[test]
    fn waits_for_the_end_of_the_deletion() {
        let u = Arc::new(Undo::default());
        let running = u.start("x".into());
        let v = u.clone();
        let t = std::thread::spawn(move || can(&v, "x"));
        std::thread::sleep(Duration::from_millis(120));
        assert!(!t.is_finished());
        u.add("x", moves(1));
        drop(running);
        assert!(t.join().unwrap());
    }

    /// The connection is lost in the middle of an Undo, and the page asks again
    #[test]
    fn asked_for_twice() {
        let u = Undo::default();
        u.add("x", moves(3));
        let Again::Yours(first) = u.again("x", WAIT) else { panic!("it can be undone") };
        // Also before the first one has taken anything out of the list, and without "too late"
        assert!(matches!(u.again("x", Duration::ZERO), Again::Busy));
        u.take("x");
        assert!(matches!(u.again("x", Duration::ZERO), Again::Busy));
        u.all_back("x");
        drop(first);
        assert!(matches!(u.again("x", WAIT), Again::Back), "it is done, and not too late");
        // More was deleted with the same number
        u.add("x", moves(1));
        assert!(can(&u, "x"));
        (0..MAX_KEPT).for_each(|i| u.all_back(&i.to_string()));
        u.take("x");
        assert!(matches!(u.again("x", WAIT), Again::Late), "only the last ones");
    }
}
