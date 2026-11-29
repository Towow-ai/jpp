//! The pre-change synthetic ledger retains its original source libraries.
use serde_json::Value;
use std::{fs, path::PathBuf, process::Command};

#[test]
fn old_derivation_ledger_replays_with_its_original_library() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    let replay = root.join("tests/replay/derive-pre-20261129");
    for name in [
        "derive-chain",
        "derive-elicit",
        "modules-fill",
        "purpose-run",
    ] {
        let purpose = name == "purpose-run";
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_jpp"));
        cmd.current_dir(&root)
            .arg("run")
            .arg(replay.join(format!("src/examples/{name}.jpp")));
        if purpose {
            cmd.args([
                "--purpose",
                "在这些供应商里找出最可能按期交付我们这份订单的，排好先后，并说出每家最大的风险。",
            ]);
        }
        let ledger = if purpose {
            "ledger.jsonl".to_string()
        } else {
            format!("ledger-{name}.jsonl")
        };
        let projection = if purpose {
            "projection.json".to_string()
        } else {
            format!("projection-{name}.json")
        };
        let output = cmd
            .arg("--replay")
            .arg(replay.join(ledger))
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{name}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        let report: Value = serde_json::from_slice(&output.stdout).unwrap();
        let expected: Value =
            serde_json::from_slice(&fs::read(replay.join(projection)).unwrap()).unwrap();
        assert_eq!(report["value"], expected["value"], "{name}");
        assert_eq!(report["cost"]["calls"], 0, "{name}");
        assert!(report["cost"]["replayed"].as_u64().unwrap() > 0, "{name}");
    }
}
