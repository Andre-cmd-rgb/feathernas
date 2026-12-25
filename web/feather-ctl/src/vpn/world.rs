//! The one door through which the torrent program gets out into a network, for both ways.
//!
//! It is called as root by whoever starts the program, right before `chroot` and the change of the user, with the way that the
//! owner has chosen (see `same`). It believes nobody: it looks at everything itself, and if anything is not as it should be, the
//! program does not start. There is no way from one to the other here.

use super::{room, wall, Way};
use crate::env::Env;
use feather_common::Res;

/// Afterwards this thread is where the torrent program may be. Start it from this thread, and only after `Ok`.
pub fn enter(env: &Env, way: Way) -> Res<()> {
    match way {
        Way::Vpn => {
            room::go_in(&env.root).map_err(|e| {
                feather_common::log!("feather-ctl: the room: {e}");
                "The protected network is not there yet, so torrents wait."
            })?;
            Ok(())
        }
        Way::Open => wall::open(env, &super::names_outside(env)),
    }
}
