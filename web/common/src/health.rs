//! Turns one disk's SMART data (the JSON that `smartctl --json -i -H -A` prints) into one word.

use crate::json::Json;
use crate::obj;

fn table(j: &Json) -> &[Json] {
    j.get("ata_smart_attributes").get("table").items()
}

fn raw(j: &Json, id: u64) -> Option<u64> {
    table(j).iter().find(|a| a.get("id").as_u64() == Some(id))?.get("raw").get("value").as_u64()
}

/// `good`, `watch` (works, but has bad spots), `bad` (replace it now) or `unknown`.
fn verdict(j: &Json, moved: Option<u64>, waiting: Option<u64>) -> &'static str {
    let failing = table(j).iter().any(|a| {
        a.get("when_failed").as_str() == Some("now") && a.get("flags").get("prefailure").as_bool() == Some(true)
    });
    match j.get("smart_status").get("passed").as_bool() {
        Some(false) => "bad",
        _ if failing => "bad",
        _ if moved.unwrap_or(0) > 0 || waiting.unwrap_or(0) > 0 => "watch",
        Some(true) => "good",
        None => "unknown",
    }
}

/// The few values the page shows.
pub fn summary(j: &Json) -> Json {
    let moved = raw(j, 5);
    // 197: waiting for a decision, 198: could not be read
    let waiting = match (raw(j, 197), raw(j, 198)) {
        (None, None) => None,
        (a, b) => Some(a.unwrap_or(0).max(b.unwrap_or(0))),
    };
    let temp = j.get("temperature").get("current").as_u64().filter(|t| (1..120).contains(t));
    obj! {
        "model": Json::str(j.get("model_name").as_str().unwrap_or("")),
        "serial": Json::str(j.get("serial_number").as_str().unwrap_or("")),
        "health": Json::str(verdict(j, moved, waiting)),
        "hours": Json::opt(j.get("power_on_time").get("hours").as_u64()),
        "temp": Json::opt(temp),
        "moved": Json::opt(moved),
        "waiting": Json::opt(waiting),
    }
}

/// `/dev/sda` -> `sda`
pub fn device(j: &Json) -> Option<&str> {
    j.get("device").get("name").as_str()?.strip_prefix("/dev/")
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Written by hand after the output format of smartctl 7.4, shortened.
    fn sample(passed: bool, moved: u32, waiting: u32) -> String {
        format!(
            r#"{{"json_format_version":[1,0],"smartctl":{{"version":[7,4],"exit_status":0}},
            "device":{{"name":"/dev/sda","type":"sat","protocol":"ATA"}},"model_name":"WDC WD30EFRX-68EUZN0",
            "serial_number":"WD-WCC4N0000001","user_capacity":{{"blocks":5860533168,"bytes":3000592982016}},
            "smart_status":{{"passed":{passed}}},"ata_smart_attributes":{{"revision":16,"table":[
            {{"id":5,"name":"Reallocated_Sector_Ct","value":200,"worst":200,"thresh":140,"when_failed":"",
              "flags":{{"value":51,"prefailure":true}},"raw":{{"value":{moved},"string":"{moved}"}}}},
            {{"id":197,"name":"Current_Pending_Sector","value":200,"worst":200,"thresh":0,"when_failed":"",
              "flags":{{"value":50,"prefailure":false}},"raw":{{"value":{waiting},"string":"{waiting}"}}}}]}},
            "power_on_time":{{"hours":28114}},"temperature":{{"current":34}}}}"#
        )
    }

    #[test]
    fn plain_verdicts() {
        let v = |p, m, w| summary(&Json::parse(&sample(p, m, w)).unwrap());
        let d = v(true, 0, 0);
        assert_eq!(d.get("health").as_str(), Some("good"));
        assert_eq!(d.get("hours").as_u64(), Some(28114));
        assert_eq!(d.get("temp").as_u64(), Some(34));
        assert_eq!(v(true, 8, 0).get("health").as_str(), Some("watch"));
        assert_eq!(v(true, 0, 1).get("health").as_str(), Some("watch"));
        assert_eq!(v(false, 0, 0).get("health").as_str(), Some("bad"));
        assert_eq!(summary(&Json::Null).get("health").as_str(), Some("unknown"));
        let failing = sample(true, 0, 0).replacen("\"when_failed\":\"\"", "\"when_failed\":\"now\"", 1);
        assert_eq!(summary(&Json::parse(&failing).unwrap()).get("health").as_str(), Some("bad"));
        assert_eq!(device(&Json::parse(&sample(true, 0, 0)).unwrap()), Some("sda"));
    }
}
