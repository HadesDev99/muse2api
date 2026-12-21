fn main() {
    let attrs = tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&[
            "get_boot_status",
            "restart_backend",
            "open_data_dir",
            "desktop_check_update",
            "desktop_install_update",
        ]),
    );
    tauri_build::try_build(attrs).expect("failed to run tauri-build");
}
