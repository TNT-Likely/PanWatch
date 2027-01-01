use std::{
    env, fs,
    io::{self, Write},
    path::Path,
};

fn write_then_replace(destination: &Path) -> io::Result<()> {
    let temporary = destination.with_file_name("workspaces-probe.tmp");
    let result = (|| {
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)?;
        file.write_all(b"{\"mode\":\"remote\"}\n")?;
        file.sync_all()?;
        fs::rename(&temporary, destination)
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

fn main() {
    let destination = env::args_os().nth(1).expect("destination");
    match write_then_replace(Path::new(&destination)) {
        Ok(()) => println!("0"),
        Err(error) => println!("{}", error.raw_os_error().unwrap_or(-1)),
    }
}
