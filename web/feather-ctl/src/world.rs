//! Stands here until the tunnel of the branch `vpn` is merged, which has the real one: the network that torrents may use.

use crate::env::Env;
use crate::torrents;
use feather_common::torrents::Way;
use feather_common::Res;

/// Whether the owner can choose how torrents go out. As long as nobody can, the page shows no downloads at all
pub const CHOICE: bool = false;

/// Called as root, right before the program loses all rights
pub fn enter(env: &Env) -> Res<()> {
    match torrents::way(env) {
        Some(Way::Open) => Ok(()),
        Some(Way::Vpn) => Err("This version has no VPN yet.".into()),
        None => Err("Choose first how torrents should go out.".into()),
    }
}
