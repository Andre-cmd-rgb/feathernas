//! Giving up rights and talking to the helper. Only on Linux; other systems run the demo.

use feather_common::cmd::Cmd;
use feather_common::Res;
use std::path::Path;

/// Started as root to open port 80: becomes the user `feather`, for good.
#[cfg(target_os = "linux")]
pub fn drop_rights(root: &Path) -> Result<(), String> {
    use feather_common::kernel::{become_user, only_for_us, Limits};
    only_for_us();
    become_user(root, "feather", "", &Limits::default())
}

#[cfg(not(target_os = "linux"))]
pub fn drop_rights(_: &Path) -> Result<(), String> {
    Ok(())
}

/// While this exists, the work of this thread lets everything else go first: the page, and copies from Windows
pub struct StepBack(());

impl StepBack {
    pub fn new() -> StepBack {
        #[cfg(target_os = "linux")]
        feather_common::kernel::step_back(true);
        StepBack(())
    }
}

impl Drop for StepBack {
    fn drop(&mut self) {
        #[cfg(target_os = "linux")]
        feather_common::kernel::step_back(false);
    }
}

const AWAY: &str = "The NAS cannot make changes right now. Restart it if this stays.";

/// Hands one command to `feather-ctl serve`.
pub fn ask(root: &Path, cmd: &Cmd, stdin: &str) -> Res<String> {
    ask_words(root, &cmd.args(), stdin)
}

#[cfg(unix)]
pub fn ask_words(root: &Path, words: &[String], stdin: &str) -> Res<String> {
    use feather_common::wire;
    use std::os::unix::net::UnixStream;
    use std::time::Duration;
    let talk = || -> std::io::Result<(bool, String)> {
        let mut s = UnixStream::connect(root.join("run/feather/ctl.sock"))?;
        // Looking at the disks can take a while if they have to wake up. Longer than feather-ctl waits for its scripts, or the page would say
        // that nothing works while it is being done
        s.set_read_timeout(Some(Duration::from_secs(150)))?;
        s.set_write_timeout(Some(Duration::from_secs(5)))?;
        wire::send_request(&mut s, words, stdin)?;
        wire::read_answer(&mut s)
    };
    match talk() {
        Ok((true, t)) => Ok(t),
        Ok((false, t)) => Err(t.into()),
        Err(e) => {
            feather_common::log!("featherd: feather-ctl does not answer: {e}");
            Err(AWAY.into())
        }
    }
}

#[cfg(not(unix))]
pub fn ask_words(_: &Path, _: &[String], _: &str) -> Res<String> {
    Err(AWAY.into())
}
