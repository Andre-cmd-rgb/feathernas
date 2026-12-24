//! The one door through which the torrent program gets out into a network, for both ways.
//!
//! It is called as root by whoever starts the program, right before `chroot` and the change of the user. It believes nobody: it
//! reads which way the owner has chosen, looks at everything itself, and if anything is not as it should be, the program does
//! not start. There is no way from one to the other here.

use super::{room, wall, way, Way};
use crate::env::Env;
use feather_common::Res;

/// Afterwards this thread is where the torrent program may be. Start it from this thread, and only after `Ok`.
pub fn enter(env: &Env) -> Res<Way> {
    match way(env) {
        None => Err("Choose first how torrents go out: through a VPN or through your normal network.".into()),
        Some(Way::Vpn) => {
            room::go_in(&env.root).map_err(|e| {
                feather_common::log!("feather-ctl: the room: {e}");
                "The protected network is not there yet, so torrents wait."
            })?;
            Ok(Way::Vpn)
        }
        Some(Way::Open) => {
            wall::open(env, &super::names_outside(env))?;
            Ok(Way::Open)
        }
    }
}
