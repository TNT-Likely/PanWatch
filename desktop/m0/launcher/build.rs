fn main() {
    println!("cargo:rerun-if-changed=stage/edition");
    if let Ok(edition) = std::fs::read_to_string("stage/edition") {
        let edition = edition.trim();
        assert!(matches!(edition, "lite" | "full"), "Unknown desktop edition");
        println!("cargo:rustc-env=PANWATCH_DESKTOP_EDITION={edition}");
    }
    tauri_build::build();
}
