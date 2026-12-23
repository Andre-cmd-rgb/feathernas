//! Code shared by `featherd` (the web page) and `feather-ctl` (the root helper).
//! Both programs check every name and command with the same functions.

pub mod cmd;
pub mod conf;
pub mod disk;
pub mod health;
pub mod json;
pub mod md;
pub mod names;
pub mod password;
pub mod settings;
pub mod shares;
pub mod util;
pub mod wire;

/// An error the user can read. Always one or two short, plain sentences.
pub type Msg = std::borrow::Cow<'static, str>;
pub type Res<T> = Result<T, Msg>;
