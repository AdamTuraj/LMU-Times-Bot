use std::{
    env,
    path::PathBuf,
    process::Command,
};

fn main() {
    println!("cargo:rerun-if-env-changed=LMU_RECORDER_NAME");
    println!("cargo:rerun-if-env-changed=RC");
    println!("cargo:rerun-if-changed=resources/app.rc");
    println!("cargo:rerun-if-changed=resources/app.ico");

    let name = env::var("LMU_RECORDER_NAME").unwrap_or_default();
    let name = name.replace('\r', " ").replace('\n', " ");
    println!("cargo:rustc-env=LMU_RECORDER_NAME={name}");

    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }

    let manifest_dir = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").expect("manifest directory"));
    let output_dir = PathBuf::from(env::var_os("OUT_DIR").expect("build output directory"));
    let target_env = env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();
    let output = if target_env == "msvc" {
        let output = output_dir.join("recorder_icon.res");
        let status = Command::new(env::var_os("RC").unwrap_or_else(|| "rc".into()))
            .current_dir(&manifest_dir)
            .arg("/nologo")
            .arg(format!("/fo{}", output.display()))
            .arg("resources/app.rc")
            .status()
            .expect("Could not run the Windows resource compiler rc.exe");
        assert!(status.success(), "rc.exe failed to compile resources/app.rc");
        output
    } else {
        let output = output_dir.join("recorder_icon.o");
        let status = Command::new(env::var_os("RC").unwrap_or_else(|| "windres".into()))
            .current_dir(&manifest_dir)
            .arg("resources/app.rc")
            .arg("-O")
            .arg("coff")
            .arg("-o")
            .arg(&output)
            .status()
            .expect("Could not run windres to compile the Windows icon resource");
        assert!(status.success(), "windres failed to compile resources/app.rc");
        output
    };

    println!("cargo:rustc-link-arg-bins={}", output.display());
}
