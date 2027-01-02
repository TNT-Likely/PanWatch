!macro NSIS_HOOK_POSTINSTALL
  ; The new launcher knows which unchanged legacy resources it can discard.
  ; A locked or inaccessible file must never block an otherwise valid install.
  Push $0
  ExecWait '"$INSTDIR\PanWatch.exe" --prune-legacy-files' $0
  Pop $0
  ClearErrors
!macroend
