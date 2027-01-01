use raw_window_handle::{
    DisplayHandle, HandleError, HasDisplayHandle, HasWindowHandle, RawWindowHandle,
    Win32WindowHandle, WindowHandle,
};
use std::{
    num::NonZeroIsize,
    ptr::null_mut,
    thread,
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    System::LibraryLoader::GetModuleHandleW,
    UI::WindowsAndMessaging::{
        CreateWindowExW, DestroyWindow, DispatchMessageW, PeekMessageW, SetForegroundWindow,
        TranslateMessage, MSG, PM_REMOVE, WS_OVERLAPPEDWINDOW, WS_VISIBLE,
    },
};

struct Parent(NonZeroIsize);

impl HasWindowHandle for Parent {
    fn window_handle(&self) -> Result<WindowHandle<'_>, HandleError> {
        let handle = RawWindowHandle::Win32(Win32WindowHandle::new(self.0));
        // The main thread keeps this HWND alive until the dialog thread has finished.
        Ok(unsafe { WindowHandle::borrow_raw(handle) })
    }
}

impl HasDisplayHandle for Parent {
    fn display_handle(&self) -> Result<DisplayHandle<'_>, HandleError> {
        Ok(DisplayHandle::windows())
    }
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

fn main() {
    let mode = std::env::args().nth(1).expect("expected dialog mode");
    assert!(matches!(mode.as_str(), "parentless" | "parented"));
    let anchor = unsafe {
        CreateWindowExW(
            0,
            wide("STATIC").as_ptr(),
            wide("PanWatch dialog control").as_ptr(),
            WS_OVERLAPPEDWINDOW | WS_VISIBLE,
            100,
            100,
            740,
            490,
            null_mut(),
            null_mut(),
            GetModuleHandleW(std::ptr::null()),
            std::ptr::null(),
        )
    };
    let parent = NonZeroIsize::new(anchor as isize).expect("create control test window");
    unsafe { SetForegroundWindow(anchor) };

    let task = thread::spawn(move || {
        thread::sleep(Duration::from_secs(2));
        let dialog = rfd::FileDialog::new()
            .set_title("Export PanWatch backup")
            .set_file_name("PanWatch-backup.zip")
            .add_filter("PanWatch backup", &["zip"]);
        let dialog = if mode == "parented" {
            dialog.set_parent(&Parent(parent))
        } else {
            dialog
        };
        let result = dialog.save_file();
        println!("picker_selected={}", result.is_some());
    });

    let deadline = Instant::now() + Duration::from_secs(45);
    while !task.is_finished() && Instant::now() < deadline {
        let mut message = MSG::default();
        while unsafe { PeekMessageW(&mut message, null_mut(), 0, 0, PM_REMOVE) } != 0 {
            unsafe {
                TranslateMessage(&message);
                DispatchMessageW(&message);
            }
        }
        thread::sleep(Duration::from_millis(25));
    }
    assert!(task.is_finished(), "test dialog did not close");
    task.join().expect("test dialog thread");
    unsafe { DestroyWindow(anchor) };
}
