use std::collections::HashSet;
use std::path::Path;
use std::process::{Command, Output, Stdio};
use std::sync::{Mutex, OnceLock};

static ACTIVE_PIDS: OnceLock<Mutex<HashSet<u32>>> = OnceLock::new();

fn pid_registry() -> &'static Mutex<HashSet<u32>> {
    ACTIVE_PIDS.get_or_init(|| Mutex::new(HashSet::new()))
}

struct PidGuard {
    pid: u32,
}

impl PidGuard {
    fn register(pid: u32) -> Self {
        if let Ok(mut guard) = pid_registry().lock() {
            guard.insert(pid);
        }
        Self { pid }
    }
}

impl Drop for PidGuard {
    fn drop(&mut self) {
        if let Ok(mut guard) = pid_registry().lock() {
            guard.remove(&self.pid);
        }
    }
}

pub fn hidden_command(executable: &Path) -> Command {
    let mut command = Command::new(executable);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    command
}

pub fn run_tracked_output(mut command: Command, launch_err_prefix: &str) -> Result<Output, String> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let child = command
        .spawn()
        .map_err(|error| format!("{launch_err_prefix}: {error}"))?;
    let _pid_guard = PidGuard::register(child.id());
    child
        .wait_with_output()
        .map_err(|error| format!("{launch_err_prefix}: {error}"))
}

pub fn kill_all_active_processes() {
    let pids: Vec<u32> = match pid_registry().lock() {
        Ok(mut guard) => guard.drain().collect(),
        Err(poisoned) => poisoned.into_inner().drain().collect(),
    };
    for pid in pids {
        #[cfg(windows)]
        {
            let _ = hidden_command(Path::new("taskkill"))
                .args(["/F", "/T", "/PID", &pid.to_string()])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
        #[cfg(not(windows))]
        {
            let _ = Command::new("kill")
                .args(["-TERM", &pid.to_string()])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
    }
}
