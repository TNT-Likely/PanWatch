fn main() {
    println!("cargo:rerun-if-changed=stage/edition");
    if let Ok(edition) = std::fs::read_to_string("stage/edition") {
        let edition = edition.trim();
        assert!(
            matches!(edition, "lite" | "full"),
            "Unknown desktop edition"
        );
        println!("cargo:rustc-env=PANWATCH_DESKTOP_EDITION={edition}");
        if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
            // Pin the current inventory in the executable. Never choose it by
            // timestamps or by enumerating the user's installation directory.
            println!("cargo:rerun-if-changed=stage/ui-manifests");
            let files: Vec<_> = std::fs::read_dir("stage/ui-manifests")
                .expect("Missing staged UI inventory")
                .map(|file| file.expect("Unreadable UI inventory").file_name())
                .collect();
            assert_eq!(files.len(), 1, "Expected one staged UI inventory");
            println!(
                "cargo:rustc-env=PANWATCH_UI_MANIFEST={}",
                files[0].to_string_lossy()
            );
        }
    }
    tauri_build::build();
}
