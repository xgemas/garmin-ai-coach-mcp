# Optional Windows scheduled refresh

No task is installed automatically. First configure and validate your own live
Garmin access, initialize a private database, and confirm a small CLI sync works.
Then, from this project directory in PowerShell, explicitly run:

```powershell
.\scripts\install_auto_sync.ps1 -DailyAt '10:00'
```

`-DailyAt` is a 24-hour time in the Windows host's local timezone, not necessarily
`COACH_TIMEZONE`. Set the host timezone and schedule to your own needs. The task
uses the current Windows user, requires an interactive login, and does not request
administrator rights or store a Windows password. The project path and interpreter
are derived from this installation. A same-named unrelated task is not overwritten.

The task refreshes the local cache with original FIT downloads. It does not modify
the Garmin account. Existing source-byte and semantic deduplication apply. Pending
historical sync jobs are resumed before incremental work. The CLI has a 25-minute
bound and the scheduled task has a 30-minute bound; failures wait for a later run.

Credentials come from your ignored local `.env`, not task arguments. Status is
written to your private `data/auto_sync_status.json`; raw command output is not
logged. Missed runs can catch up while the host is on and the user is logged in.

```powershell
Get-ScheduledTaskInfo -TaskName 'Garmin AI Coach Auto Sync'
Disable-ScheduledTask -TaskName 'Garmin AI Coach Auto Sync'
Enable-ScheduledTask -TaskName 'Garmin AI Coach Auto Sync'
```

On other operating systems use an explicitly configured scheduler after reviewing
the relevant permissions and secret handling. This repository does not install one.
Synchronization does not start a tunnel or initiate an AI conversation.
