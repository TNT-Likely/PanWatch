; Only prune retired application resources. Never follow a junction from the
; installation into another directory or touch the separate workspace profile.
!macro PanWatchCheckDirectory path skip
  System::Call 'kernel32::GetFileAttributesW(w "${path}") i.r0'
  IntOp $0 $0 & 0x410
  IntCmp $0 0x10 +2
  Goto ${skip}
!macroend

!macro NSIS_HOOK_POSTINSTALL
  Push $0
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend" full_done
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend\_internal" full_done
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend\_internal\browsers" full_static
  RMDir /r "$INSTDIR\backend\_internal\browsers"
full_static:
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend\_internal\static" full_fonts
  RMDir /r "$INSTDIR\backend\_internal\static"
full_fonts:
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend\_internal\fonts" full_driver
  Delete "$INSTDIR\backend\_internal\fonts\NotoSansCJKsc-Regular.otf"
  Delete "$INSTDIR\backend\_internal\fonts\NotoSansCJKsc-Bold.otf"
full_driver:
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend\_internal\playwright" full_done
  !insertmacro PanWatchCheckDirectory "$INSTDIR\backend\_internal\playwright\driver" full_done
  Delete "$INSTDIR\backend\_internal\playwright\driver\node.exe"
full_done:
  Pop $0
  ClearErrors
!macroend
