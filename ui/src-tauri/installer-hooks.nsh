; Tauri NSIS hooks: after the files are in place, set up ah-core (Python environment, one-time import of your
; settings and data, Start with Windows). Output goes to the installer's details and logs\setup.log.

!macro NSIS_HOOK_POSTINSTALL
  DetailPrint "Setting up the Python runtime, your settings and Start with Windows. This takes a few minutes the first time..."
  nsExec::ExecToLog 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\app\deploy\post-install.ps1" -App "$INSTDIR\app"'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_ICONEXCLAMATION|MB_OK "Augmented Human was installed, but its setup step failed (code $0).$\r$\n$\r$\nDetails: %LOCALAPPDATA%\AugmentedHuman\logs\setup.log$\r$\nThe app tries again when it starts." /SD IDOK
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  ; Start with Windows goes with the app. Your data in the install folder's app\data stays unless you delete it.
  nsExec::ExecToLog 'schtasks.exe /Delete /F /TN "Augmented Human"'
  Pop $0
!macroend
