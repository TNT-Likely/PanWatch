!macro NSIS_HOOK_POSTINSTALL
  Push $0
  ExecWait '"$INSTDIR\PanWatch.exe" --prune-legacy-files' $0
  Pop $0
  ClearErrors

  ; A silent same-version replacement can leave files from the Full package.
  ; Only remove the bundled service directory, which is outside the user profile.
  IfFileExists "$INSTDIR\backend\panwatch-m0.exe" 0 lite_done
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\backend") i.r0'
  IntOp $0 $0 & 0x400
  IntCmp $0 0 lite_plain
  RMDir "$INSTDIR\backend"
  Goto lite_done
lite_plain:
  RMDir /r "$INSTDIR\backend"
lite_done:
!macroend
